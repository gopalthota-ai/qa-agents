from app.auth import hash_password, load_session


def test_login_ok(client):
    r = client.post("/auth/login", json={"email": "admin@acme.test", "password": "pw-admin"})
    assert r.status_code == 200
    assert r.json()["expires_in"] == 3600


def test_login_bad_password(client):
    r = client.post("/auth/login", json={"email": "admin@acme.test", "password": "nope"})
    assert r.status_code == 401


def test_refresh_rotates_token(client, admin_headers):
    old = admin_headers["Authorization"].split()[1]
    r = client.post("/auth/refresh", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["token"] != old
    assert load_session(old) is None


def test_hash_password_is_deterministic():
    assert hash_password("x") == hash_password("x")
