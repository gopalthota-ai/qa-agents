"""Whole-product test strategy: evidence-only decisions (no change risk), product facts from packages, priorities ranked by
real gaps, single-tenant downgrade, and a model that may explain priorities but not reorder or drop them."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from intelligence.service import IntelligenceService
from qa_core.orchestration.product_strategy import (
    MODEL_QUALITY_CAPS,
    FocusItem,
    build_product_strategy,
    load_strategy,
    merge_focus,
    plain_reason,
    render_strategy_markdown,
    save_strategy,
)

APP = {
    "app/__init__.py": "",
    "app/main.py": (
        "import openai\nimport stripe\nfrom apscheduler.schedulers.background import BackgroundScheduler\nfrom fastapi import Depends, FastAPI\n\n"
        "app = FastAPI()\n\n\ndef current_user():\n    return 'u'\n\n\n"
        "@app.get('/orders')\ndef orders(user=Depends(current_user)):\n    return []\n\n\n"
        "@app.post('/checkout')\ndef checkout(user=Depends(current_user)):\n    return stripe.PaymentIntent.create(amount=1)\n\n\n"
        "@app.post('/draft')\ndef draft(user=Depends(current_user)):\n    return openai.chat.completions.create(model='x', messages=[])\n"),
    "tests/test_main.py": "from app.main import current_user\n\n\ndef test_current_user():\n    assert current_user() == 'u'\n",
}


def _onboard(tmp_path: Path):
    root = tmp_path / "repo"
    for rel, text in APP.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    import subprocess
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], check=True)
    svc = IntelligenceService(tmp_path / "ws")
    svc.onboard(root, product_id="shop")
    return svc


def test_strategy_from_rules_ranks_real_gaps_and_names_what_the_product_uses(tmp_path):
    svc = _onboard(tmp_path)
    st = build_product_strategy(svc, "shop", gateway=None)
    assert st.generated_by == "rules"
    assert st.facts["endpoints"] == 3 and st.facts["endpoints_with_api_tests"] == 0
    assert {"payments", "AI model calls", "scheduled jobs"} <= set(st.facts["uses"])
    titles = [f.title for f in st.focus]
    assert titles[0] == "API tests for every endpoint"
    assert "Payments" in titles and "AI output quality" in titles and "Model quality" in titles
    assert titles.index("Model quality") == titles.index("AI output quality") + 1
    mq = next(f for f in st.focus if f.title == "Model quality")
    assert "model_regression" in mq.capability_ids and set(mq.capability_ids) <= set(MODEL_QUALITY_CAPS)
    prio = {a.capability_id: a.priority for a in st.areas}
    assert prio["api"] == "must"
    assert prio["hallucination"] == "must"            # the product calls a model: AI quality is required
    assert prio["agent_loop"] in ("should", "when_relevant")   # agent-only checks are not forced on a plain model call
    assert prio["tenant_isolation"] != "must"         # no tenant evidence, and no change risk to escalate on
    assert all("positive signal" not in a.why for a in st.areas)
    md = render_strategy_markdown(st)
    assert "## Priorities" in md and "Must have" in md
    save_strategy(svc, st)
    assert load_strategy(svc, "shop").snapshot_id == st.snapshot_id


def test_model_may_explain_priorities_but_not_reorder_or_drop_them():
    rules = [FocusItem(title="API tests for every endpoint", why="3 of 3 untested", capability_ids=["api"]),
             FocusItem(title="Payments", why="uses stripe", capability_ids=["integration"])]
    model = [SimpleNamespace(title="Database performance", why="tables", capability_ids=["database_performance"]),
             SimpleNamespace(title="API tests for each endpoint", why="none of the 3 endpoints is called by a test", capability_ids=["api", "contract"]),
             SimpleNamespace(title="Load testing", why="x", capability_ids=["load"]),
             SimpleNamespace(title="Soak", why="y", capability_ids=["soak"])]
    out = merge_focus(rules, model)
    assert [f.title for f in out[:2]] == ["API tests for every endpoint", "Payments"]
    assert out[0].why == "none of the 3 endpoints is called by a test" and out[0].capability_ids == ["api", "contract"]
    assert out[1].why == "uses stripe"
    assert [f.title for f in out[2:]] == ["Database performance", "Load testing"]   # at most two extras, after the rules' items


def test_plain_reasons():
    assert plain_reason("API testing: positive signal(s) in change region (endpoint)") == "the product has API endpoints"
    assert plain_reason("Unit testing: positive signal(s) in change region (change_kind)") == "applies to every product with code"
    assert plain_reason("pinned MANDATORY by organization policy") == "always required by your policy"
