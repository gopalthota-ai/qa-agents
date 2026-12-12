def test_invoice_from_order(client, admin_headers):
    oid = client.post("/orders", json={"customer_id": "c1", "amount_cents": 10000}, headers=admin_headers).json()["id"]
    r = client.post(f"/invoices/from-order/{oid}", headers=admin_headers)
    assert r.status_code == 201
    assert r.json()["customerId"] == "c1"
    assert r.json()["totalCents"] == 10100  # enterprise fee 1%


def test_invoice_pagination(client, admin_headers):
    for _ in range(3):
        oid = client.post("/orders", json={"customer_id": "c1", "amount_cents": 100}, headers=admin_headers).json()["id"]
        client.post(f"/invoices/from-order/{oid}", headers=admin_headers)
    page = client.get("/invoices?page=2&size=2", headers=admin_headers).json()
    assert page["total"] == 3 and len(page["items"]) == 1
