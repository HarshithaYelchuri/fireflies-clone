from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import get_db, init_db, make_engine
from app.main import app
from app.seed import seed_database
from app.seed.data import DEMO_ACCOUNT


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # Tests must not depend on the developer's backend/.env: Google sign-in and Gemini start unconfigured,
    # so no test ever calls a real Google API.
    unconfigured = replace(settings, google_client_id=None, gemini_api_key=None)
    monkeypatch.setattr("app.auth.settings", unconfigured)
    monkeypatch.setattr("app.routers.auth.settings", unconfigured)
    monkeypatch.setattr("app.gemini.settings", unconfigured)

    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with TestSession() as db:
        seed_database(db)

    def override_get_db():
        with TestSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)  # not used as a context manager, so the real lifespan never runs
    token = client.post("/api/auth/login", json={"email": DEMO_ACCOUNT["email"], "password": DEMO_ACCOUNT["password"]}).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    yield client
    app.dependency_overrides.clear()
    engine.dispose()
