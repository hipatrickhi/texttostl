"""공유 그래프 + 검증 관문(E13 최소 버전) 테스트."""
from hwcopilot.engines import e13_verify
from hwcopilot.engines.e13_verify import Gate, register_rule
from hwcopilot.graph import Patch, ProjectGraph, build_view, revert_patch


def req(text="속도", metric="speed", target=1.0):
    return {"type": "Requirement", "text": text, "metric": metric, "target": target, "unit": "m/s", "priority": "must"}


def test_temp_ids_and_edges_resolve():
    g = ProjectGraph()
    p1 = Patch("E1", g.rev).add_node({"id": "$r", **req()})
    r1 = Gate(g).submit(p1)
    rid = r1.idmap["$r"]
    p2 = Patch("E2", g.rev).add_node({"id": "$b", "type": "FunctionBlock", "role": "drive_motor", "spec": {}})
    p2.add_edge("$b", "satisfies", rid)
    r2 = Gate(g).submit(p2)
    assert r2.ok, r2.errors_text()
    bid = r2.idmap["$b"]
    assert rid == "REQ-001" and bid == "BLK-001"
    assert (bid, "satisfies", rid) in g.edges


def test_ownership_rejected():
    g = ProjectGraph()
    res = Gate(g).submit(Patch("E2", g.rev).add_node(req()))
    assert not res.ok
    assert any(i["rule_id"] == "G-003" for i in res.issues)


def test_missing_required_field_rejected():
    g = ProjectGraph()
    res = Gate(g).submit(Patch("E1", g.rev).add_node({"type": "Requirement", "text": "x"}))
    assert not res.ok and any(i["rule_id"] == "G-002" for i in res.issues)


def test_user_locked_value_protected():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("user", g.rev).update("REQ-001", target=2.0))
    assert g.nodes["REQ-001"]["locked_fields"] == ["target"]
    res = Gate(g).submit(Patch("E1", g.rev).update("REQ-001", target=1.0))
    assert not res.ok and any(i["rule_id"] == "G-004" for i in res.issues)
    # 잠기지 않은 필드는 바꿀 수 있다
    assert Gate(g).submit(Patch("E1", g.rev).update("REQ-001", text="최고 속도")).ok


def test_stale_base_version_conflict():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    old = g.rev
    Gate(g).submit(Patch("E1", g.rev).update("REQ-001", text="a"))
    res = Gate(g).submit(Patch("E1", old).update("REQ-001", text="b"))
    assert not res.ok and any(i["rule_id"] == "G-001" for i in res.issues)


def test_change_marks_dependents_stale():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    p = Patch("E2", g.rev).add_node({"id": "$b", "type": "FunctionBlock", "role": "x", "spec": {}})
    p.add_edge("$b", "satisfies", "REQ-001")
    Gate(g).submit(p)
    Gate(g).submit(Patch("user", g.rev).update("REQ-001", target=5))
    assert g.nodes["BLK-001"]["status"] == "stale"
    # 상태 표시만 바꾼 패치는 다시 전파하지 않는다
    Gate(g).submit(Patch("E2", g.rev).update("BLK-001", status="valid"))
    assert g.nodes["BLK-001"]["status"] == "valid"


def test_events_are_append_only_and_revert():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    assert len(g.events) == 1 and g.rev == 1
    inv = revert_patch(g, 1)
    assert Gate(g).submit(inv).ok
    assert "REQ-001" not in g.nodes and len(g.events) == 2


def test_numbers_without_source_marked_estimate():
    g = ProjectGraph()
    p = Patch("E3", g.rev).add_node({"type": "PartInstance", "block": "BLK-001", "qty": 1,
                                     "interfaces": [{"kind": "POWER_IN", "v_min": 4.8, "v_max": 7.2}]})
    Gate(g).submit(p)
    assert g.nodes["PRT-001"]["verified"] == "ai_estimate"


def test_calc_reverification():
    import hwcopilot.services.calc  # noqa: F401  (계산기 등록)
    g = ProjectGraph()
    bad = Patch("E1", g.rev).add_node(req())
    bad.calcs.append({"fn": "calc.budget_slack", "inputs": {"budget_krw": 100, "min_cost_krw": 30}, "output": 999})
    res = Gate(g).submit(bad)
    assert not res.ok and any(i["rule_id"] == "G-008" for i in res.issues)


def test_rule_blocks_only_new_errors():
    saved = dict(e13_verify._RULES)
    try:
        def no_fast(graph):
            return [{"rule_id": "T-1", "severity": "error", "targets": [r["id"]], "message": "너무 빠름"}
                    for r in graph.by_type("Requirement") if r["target"] > 10]
        register_rule("test.no_fast", no_fast)
        g = ProjectGraph()
        assert Gate(g).submit(Patch("E1", g.rev).add_node(req(target=5))).ok
        res = Gate(g).submit(Patch("E1", g.rev).update("REQ-001", target=50))
        assert not res.ok and any(i["rule_id"] == "T-1" for i in res.issues)
    finally:
        e13_verify._RULES.clear()
        e13_verify._RULES.update(saved)


def test_view_hides_fields_per_view():
    g = ProjectGraph()
    Gate(g).submit(Patch("E3", g.rev).add_node({"type": "PartInstance", "block": "B", "qty": 1,
                                                "interfaces": [], "mech": {"mass_g": 5}}))
    ev = build_view(g, "electrical")["nodes"]["PRT-001"]
    mv = build_view(g, "mechanical")["nodes"]["PRT-001"]
    assert "mech" not in ev and "interfaces" in ev
    assert "interfaces" not in mv and "mech" in mv


def test_save_load_roundtrip(tmp_path):
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    f = tmp_path / "g.json"
    g.save(f)
    g2 = ProjectGraph.load(f)
    assert g2.nodes == g.nodes and g2.rev == g.rev
    assert g2.next_id("Requirement") == "REQ-002"
