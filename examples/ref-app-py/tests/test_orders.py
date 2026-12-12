from app.orders import VALID_TRANSITIONS


def test_create_and_list_orders(client, admin_headers):
    r = client.post("/orders", json={"customer_id": "c1", "amount_cents": 1000}, headers=admin_headers)
    assert r.status_code == 201
    assert client.get("/orders", headers=admin_headers).json()[0]["customer_id"] == "c1"


def test_order_is_tenant_scoped(client, admin_headers, beta_headers):
    oid = client.post("/orders", json={"customer_id": "c1", "amount_cents": 1000}, headers=admin_headers).json()["id"]
    assert client.get(f"/orders/{oid}", headers=beta_headers).status_code == 404


def test_member_cannot_transition(client, member_headers):
    oid = client.post("/orders", json={"customer_id": "c1", "amount_cents": 1000}, headers=member_headers).json()["id"]
    assert client.post(f"/orders/{oid}/transition/paid", headers=member_headers).status_code == 403


def test_transition_rules():
    assert "paid" in VALID_TRANSITIONS["new"]
    assert not VALID_TRANSITIONS["shipped"]
