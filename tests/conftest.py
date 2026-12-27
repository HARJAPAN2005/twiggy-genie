import pytest
from fastapi.testclient import TestClient
from main import app, attempts


@pytest.fixture(scope="session")
def client(tmp_path_factory):
    import os

    assert not os.getenv("DATABASE_URL"), "Run tests against an isolated local database"
    os.environ["DB_FILE"] = str(tmp_path_factory.mktemp("twiggy") / "test.db")
    attempts.clear()
    with TestClient(app) as c:
        yield c
