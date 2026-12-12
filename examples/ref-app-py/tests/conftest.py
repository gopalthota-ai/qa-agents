import pytest
from app import db as dbmod
from app.main import app
from app.seed import seed
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def fresh_db():
    seed(dbmod.reset_db())
    yield


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def admin_headers(client):
    r = client.post("/auth/login", json={"email": "admin@acme.test", "password": "pw-admin"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture
def member_headers(client):
    r = client.post("/auth/login", json={"email": "member@acme.test", "password": "pw-member"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture
def beta_headers(client):
    r = client.post("/auth/login", json={"email": "admin@beta.test", "password": "pw-beta"})
    return {"Authorization": f"Bearer {r.json()['token']}"}
