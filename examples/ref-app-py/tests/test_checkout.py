def test_legacy_checkout_issues_invoice(client, admin_headers):
    r = client.post("/checkout", json={"customer_id": "c1", "amount_cents": 500}, headers=admin_headers)
    assert r.status_code == 201 and r.json()["invoice_id"]


def test_new_checkout_for_beta_tenant(client, beta_headers):
    r = client.post("/checkout", json={"customer_id": "c9", "amount_cents": 500}, headers=beta_headers)
    assert r.json()["next"] == "confirm" and r.json()["invoice_id"] is None
