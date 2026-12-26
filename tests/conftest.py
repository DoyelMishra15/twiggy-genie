import pytest

from app.db import init_db

@pytest.fixture(autouse=True)
def prepare_db(monkeypatch, tmp_path):
    import app.db as db_module
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "test.db")
    init_db()
    yield
