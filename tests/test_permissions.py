import pytest

from qa_core.kernel import AuditLog, Grant, PermissionBroker, PermissionDenied


def test_allowlist_and_side_effect_approval(tmp_path):
    broker = PermissionBroker(AuditLog(tmp_path / "a.sqlite"))
    broker.grant(Grant(principal="agent.change", tools=["graph.*", "publish.pr_comment"]))
    broker.check_tool("agent.change", "graph.impact")
    with pytest.raises(PermissionDenied):
        broker.check_tool("agent.change", "repo.write")
    with pytest.raises(PermissionDenied):
        broker.check_tool("agent.change", "publish.pr_comment")
    broker.check_tool("agent.change", "publish.pr_comment", approved=True)
    with pytest.raises(PermissionDenied):
        broker.check_tool("unknown", "graph.impact")
