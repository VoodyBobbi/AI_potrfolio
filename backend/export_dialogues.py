"""Read active sessions without exposing session keys or connection details."""
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .history_store import DB_PATH, SESSION_TTL_DAYS, STORED_MESSAGES

PRIVATE = re.compile(
    r"https?://\S+|(?:www\.|t\.me/)\S+|[\w.+-]*@[\w.-]+|"
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\+?\d(?:[\s().-]*\d){6,}|"
    r"\b(?:меня зовут|мо[её] имя|фио|мой адрес|адрес проживания|my name is)"
    r"[\s:–-]+[^\n,.!?]+", re.I
)


def export(path=DB_PATH):
    cutoff = time.time() - SESSION_TTL_DAYS * 86400
    sessions = []
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT history_json FROM sessions WHERE updated_at >= ? "
                          "ORDER BY updated_at, session_id", (cutoff,))
        for (raw,) in rows:
            messages = []
            for item in json.loads(raw)[-STORED_MESSAGES:]:
                entry = {key: item[key] for key in ("role", "timestamp", "source", "fallback_reason")
                         if key in item}
                entry["content"] = PRIVATE.sub("[скрыто]", item["content"])
                messages.append(entry)
            sessions.append({"session": len(sessions) + 1, "messages": messages})
    return {"sessions": sessions}


if __name__ == "__main__":
    print(json.dumps(export(), indent=2))
