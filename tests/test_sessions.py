import asyncio
import sqlite3
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from backend import history_store as store
from backend.rate_limit import SlidingWindowLimiter


@pytest.fixture
def api(monkeypatch, tmp_path):
    from backend import app

    monkeypatch.setattr(store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "sessions.db"))
    monkeypatch.setattr(store, "_connection", None)
    monkeypatch.setattr(store, "_last_cleanup", 0.0)
    monkeypatch.setattr(app, "_rate_limiter", SlidingWindowLimiter(limit=20, window_seconds=60))
    monkeypatch.setattr(app, "giga", None)
    yield app
    if store._connection is not None:
        store._connection.close()
    assert not store._session_locks


class ControlledProvider:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.payloads = {}

    def chat(self, payload):
        question = payload.messages[-1].content.split("\n", 1)[0].split(": ", 1)[1]
        self.payloads[question] = payload
        if question == "A":
            self.started.set()
            if not self.release.wait(10):
                raise TimeoutError("test provider was not released")
        message = SimpleNamespace(content=f"reply {question}")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_concurrent_chats_history_order_isolation_and_availability(api, monkeypatch):
    provider = ControlledProvider()
    monkeypatch.setattr(api, "giga", provider)

    async def scenario():
        transport = httpx.ASGITransport(app=api.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            def post(question, session="one"):
                return client.post("/chat", json={"message": question, "session_id": session})

            first = asyncio.create_task(post("A"))
            try:
                assert await asyncio.to_thread(provider.started.wait, 5)
                second = asyncio.create_task(post("B"))
                third = asyncio.create_task(post("C"))
                independent, health, static = await asyncio.wait_for(asyncio.gather(
                    post("D", "two"), client.get("/health"), client.get("/style.css")
                ), timeout=5)
                assert independent.json()["answer"] == "reply D"
                assert health.json()["status"] == "ok" and static.status_code == 200
                assert set(provider.payloads) == {"A", "D"}
                assert not store._connection.in_transaction
                with sqlite3.connect(store.DB_PATH, timeout=0) as writer:
                    writer.execute("BEGIN IMMEDIATE")
            finally:
                provider.release.set()
            results = await asyncio.gather(first, second, third)
            assert [r.json()["answer"] for r in results] == ["reply A", "reply B", "reply C"]

    asyncio.run(scenario())
    expected = ["A", "reply A", "B", "reply B", "C", "reply C"]
    assert [m["content"] for m in store.load_history("one")] == expected
    assert [m["content"] for m in store.load_history("two")] == ["D", "reply D"]
    for question, length in [("A", 0), ("B", 2), ("C", 4), ("D", 0)]:
        assert [m.content for m in provider.payloads[question].messages[1:-1]] == expected[:length]


def test_cancellation_of_waiter_and_owner(api, monkeypatch):
    provider = ControlledProvider()
    monkeypatch.setattr(api, "giga", provider)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            def post(message):
                return client.post("/chat", json={"session_id": "cancel", "message": message})

            owner = asyncio.create_task(post("A"))
            try:
                assert await asyncio.to_thread(provider.started.wait, 5)
                waiter = asyncio.create_task(post("B"))
                await asyncio.sleep(0)
                assert store._session_locks["cancel"].users == 2
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                assert store._session_locks["cancel"].users == 1
                successor = asyncio.create_task(post("C"))
                await asyncio.sleep(0)
                owner.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await owner
                assert (await asyncio.wait_for(successor, 5)).json()["answer"] == "reply C"
            finally:
                provider.release.set()

    asyncio.run(scenario())
    assert [m["content"] for m in store.load_history("cancel")] == ["C", "reply C"]


def test_write_failure_rolls_back_and_next_chat_succeeds(api):
    conn = store._get_connection()
    conn.execute("PRAGMA query_only=ON")
    with TestClient(api.app, raise_server_exceptions=False) as client:
        request = {"session_id": "write-test", "message": "Python"}
        assert client.post("/chat", json=request).status_code == 500
        assert not conn.in_transaction and not store._session_locks
        conn.execute("PRAGMA query_only=OFF")
        assert client.post("/chat", json=request).status_code == 200
        assert len(store.load_history("write-test")) == 2


def test_history_window_and_reopen(api, monkeypatch):
    sizes = []
    fallback = api._fallback_answer_and_context

    def observe(req, items, history):
        sizes.append(len(history))
        return fallback(req, items, history)

    monkeypatch.setattr(api, "_fallback_answer_and_context", observe)
    store.save_history("window", [{"role": "user", "content": "old"},
                                  {"role": "assistant", "content": "old"}])
    with TestClient(api.app) as client:
        for i in range(2, 22):
            assert client.post("/chat", json={"session_id": "window", "message": f"Python {i}"}).is_success
    store._connection.close()
    store._connection = None
    history = store.load_history("window")
    assert len(history) == 40
    assert max(sizes) == sizes[-1] == 12
    assert all(item["timestamp"] for item in history)
    assert history[-1]["source"] == "fallback"
    assert history[-1]["fallback_reason"] == "gigachat_unavailable"
    assert [item["content"] for item in history[::2]] == [f"Python {i}" for i in range(2, 22)]
    assert store._connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert store._connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_export_active_sessions(api):
    from backend.export_dialogues import export

    for key in ("expired", "private-key", "second"):
        store.save_history(key, [
            {"role": "user", "content": "me@example.org +7 (999) 123-45-67 @visitor"},
            {"role": "assistant", "content": "Ответ", "source": "fallback",
             "fallback_reason": "gigachat_error", "timestamp": "2026-01-01T10:00:00Z"},
        ])
    with store._connection as db:
        db.execute("UPDATE sessions SET updated_at=0 WHERE session_id='expired'")
    result = export(store.DB_PATH)
    assert len(result["sessions"]) == 2
    assert "private-key" not in str(result)
    for session in result["sessions"]:
        user, reply = session["messages"]
        assert user["content"] == "[скрыто] [скрыто] [скрыто]"
        assert reply["fallback_reason"] == "gigachat_error"


def test_expiry_before_physical_cleanup(api, monkeypatch):
    now = 4_000_000.0
    monkeypatch.setattr(store, "time", SimpleNamespace(time=lambda: now))
    pair = [{"role": "user", "content": "Python"}]
    store.save_history("old", pair)
    now += 7 * 86400
    store.save_history("current", pair)
    assert store.load_history("old") == pair
    now += 1
    assert store.load_history("old") == []
    conn = store._get_connection()
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone() == (2,)
    now += 6 * 3600
    store.save_history("current", pair)
    assert conn.execute("SELECT session_id FROM sessions").fetchall() == [("current",)]


@pytest.mark.parametrize(("peer", "headers", "expected"), [
    ("127.0.0.1", {}, "127.0.0.1"),
    ("192.0.2.10", {"X-Forwarded-For": "198.51.100.9"}, "192.0.2.10"),
    ("192.0.2.2", {"X-Forwarded-For": "2001:db8::17"}, "2001:db8::17"),
])
def test_client_address_at_proxy_boundary(api, monkeypatch, peer, headers, expected):
    keys = []
    monkeypatch.setattr(api._rate_limiter, "allow", lambda key: keys.append(key) or True)

    async def scenario():
        ingress = ProxyHeadersMiddleware(api.app, trusted_hosts=["192.0.2.2"])
        transport = httpx.ASGITransport(app=ingress, client=(peer, 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/chat", headers=headers, json={"message":"Python"})
            assert response.is_success

    asyncio.run(scenario())
    assert keys == [expected]


def test_default_rate_limit_under_load(api):
    from backend.rate_limit import DEFAULT_RATE_LIMIT_REQUESTS, DEFAULT_RATE_LIMIT_WINDOW_SECONDS, create_limiter

    assert (DEFAULT_RATE_LIMIT_REQUESTS, DEFAULT_RATE_LIMIT_WINDOW_SECONDS) == (20, 60)
    api._rate_limiter = create_limiter()

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            results = await asyncio.gather(*(client.post("/chat", json={"message":"Python"}) for _ in range(24)))
            assert sorted(r.status_code for r in results) == [200] * 20 + [429] * 4

    asyncio.run(scenario())
