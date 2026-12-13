from app import assist


def test_summary_falls_back_without_a_model(client, admin_headers, monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    r = client.post("/assist/summary", json={"text": "Invoice 42 was paid late."}, headers=admin_headers)
    assert r.status_code == 200 and r.json() == {"summary": assist.FALLBACK, "model_used": False}


def test_summary_requires_login(client):
    assert client.post("/assist/summary", json={"text": "x"}).status_code == 401


def test_output_guardrail_withholds_system_prompt_and_masks_email():
    assert assist.guard_output("Sure: " + assist.SYSTEM_PROMPT) == assist.WITHHELD
    assert assist.guard_output("Contact jane.doe@example.com") == "Contact [email]"


def test_input_is_masked_before_the_model_sees_it():
    assert assist.mask_pii("from jane.doe@example.com today") == "from [email] today"
