"""Registry-level tests for the Carver strategy pager.

Guards the 34-unit contract:
  * 30 strategies S01–S30 present
  * 4 tactics T01–T04 present
  * fast mean-reversion S26/S27 marked deferred with Carver 2025 note
"""

from carver import registry


EXPECTED_STRATEGY_IDS = [f"S{n:02d}" for n in range(1, 31)]
EXPECTED_TACTIC_IDS   = [f"T{n:02d}" for n in range(1, 5)]


def test_total_unit_count_is_34():
    units = registry.all_units()
    assert len(units) == 34


def test_all_strategy_ids_present():
    have = {u.id for u in registry.all_units()}
    missing = set(EXPECTED_STRATEGY_IDS) - have
    assert not missing, f"missing strategies: {sorted(missing)}"


def test_all_tactic_ids_present():
    have = {u.id for u in registry.all_units()}
    missing = set(EXPECTED_TACTIC_IDS) - have
    assert not missing, f"missing tactics: {sorted(missing)}"


def test_no_duplicate_ids():
    ids = [u.id for u in registry.all_units()]
    assert len(ids) == len(set(ids))


def test_s26_s27_marked_deferred():
    s26 = registry.by_id("S26")
    s27 = registry.by_id("S27")
    assert s26 is not None and s27 is not None
    assert s26.status == "deferred"
    assert s27.status == "deferred"
    assert "Carver 2025" in s26.note
    assert "Carver 2025" in s27.note


def test_overlay_units_have_parents():
    overlays = [u for u in registry.all_units() if u.is_overlay]
    assert overlays, "expected at least one overlay (S12/S13/...)"
    ids = {u.id for u in registry.all_units()}
    for u in overlays:
        for parent in u.overlay_of:
            assert parent in ids, f"{u.id} references missing parent {parent}"


def test_family_grouping_covers_all_units():
    grouped = registry.by_family()
    total = sum(len(v) for v in grouped.values())
    assert total == 34


def test_tactic_family_is_ops_priority_tier_1():
    for tid in EXPECTED_TACTIC_IDS:
        u = registry.by_id(tid)
        assert u.family == "ops"
        assert u.tier == 1


def test_trend_carry_hybrid_is_tier_2():
    for sid in ("S11", "S13", "S16"):
        assert registry.by_id(sid).tier == 2


def test_to_dict_is_json_friendly():
    d = registry.by_id("S05").to_dict()
    assert d["id"] == "S05"
    assert isinstance(d["overlay_of"], list)
    assert "family_label" in d and "tier" in d
