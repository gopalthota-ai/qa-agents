from collections import Counter

from qa_core.registry import load_registry
from qa_core.schemas import Domain, SafetyClass


def test_registry_loads_all_nine_domains():
    reg = load_registry()
    domains = {c.domain for c in reg.capabilities}
    assert domains == set(Domain)
    assert len(reg.capabilities) >= 150


def test_registry_ids_unique_and_safety_classes_present():
    reg = load_registry()
    ids = [c.id for c in reg.capabilities]
    assert len(ids) == len(set(ids))
    counts = Counter(c.safety_class for c in reg.capabilities)
    assert counts[SafetyClass.DISRUPTIVE] >= 10
    assert "tenant_isolation" in reg.by_id() and "chaos_experiment" in reg.by_id()
    assert reg.by_id()["chaos_experiment"].safety_class == SafetyClass.DISRUPTIVE
