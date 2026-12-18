import pytest


@pytest.fixture(scope="session", autouse=True)
def isolated_index(tmp_path_factory):
    """Run the suite against the original sources and a disposable Chroma index."""
    import dotenv
    from backend import build_index, rag_index

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dotenv, "load_dotenv", lambda: False)
        patch.setenv("GIGACHAT_CREDENTIALS", "")
        patch.setenv("ANONYMIZED_TELEMETRY", "False")
        patch.delenv("SYSTEM_PROMPT", raising=False)
        directory = str(tmp_path_factory.mktemp("knowledge") / "chroma_db")
        patch.setattr(rag_index, "CHROMA_DIR", directory)
        patch.setattr(build_index, "CHROMA_DIR", directory)
        yield
