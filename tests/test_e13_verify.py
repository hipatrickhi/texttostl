"""E13 검증 관문 확장 테스트: Evidence 검사, 추정 전파, AI용 반려 사유, update/remove 되돌리기."""
import pytest

import hwcopilot.services.calc  # noqa: F401  (calc.budget_slack 등록)
from hwcopilot.engines import e13_verify
from hwcopilot.engines.e13_verify import Gate, doc_hash, register_document, register_rule
from hwcopilot.graph import Patch, ProjectGraph, revert_patch
from hwcopilot.graph.store import RevertConflict

DOC = doc_hash(b"MG996R datasheet bytes")
URL = "https://example.com/mg996r.pdf"


@pytest.fixture(autouse=True)
def _clean_registries():
    """관문만 시험한다: 다른 모듈이 꽂은 규칙·문서는 빼고, 끝나면 되돌린다."""
    docs, rules = dict(e13_verify._DOCS), dict(e13_verify._RULES)
    e13_verify._RULES.clear()
    e13_verify._DOCS.clear()
    yield
    e13_verify._DOCS.clear()
    e13_verify._DOCS.update(docs)
    e13_verify._RULES.clear()
    e13_verify._RULES.update(rules)


def req(target=1.0, **kw):
    return {"type": "Requirement", "text": "속도", "metric": "speed", "target": target, "unit": "m/s",
            "priority": "must", **kw}


def evidence(page=3, h=DOC, **kw):
    return {"type": "Evidence", "source": {"doc_hash": h, "url": URL}, "page": page,
            "value": {"v_max": 7.2}, "conditions": "25°C", **kw}


def part(**kw):
    return {"type": "PartInstance", "block": "BLK-001", "qty": 1, "verified": "datasheet",
            "interfaces": [{"kind": "POWER_IN", "v_min": 4.8, "v_max": 7.2}], **kw}


# ---------------------------------------------------------------- Evidence
def test_confirmed_evidence_keeps_datasheet():
    register_document(DOC, pages=20, url=URL)
    g = ProjectGraph()
    p = Patch("E4", g.rev).add_node({"id": "$e", **evidence()})
    r = Gate(g).submit(p)
    assert r.ok, r.errors_text()
    eid = r.idmap["$e"]
    assert g.nodes[eid]["verified"] == "datasheet"

    p2 = Patch("E3", g.rev).add_node({"id": "$p", **part()}).add_edge("$p", "cites", eid)
    r2 = Gate(g).submit(p2)
    assert r2.ok and g.nodes[r2.idmap["$p"]]["verified"] == "datasheet"


def test_interface_evidence_field_counts_as_source():
    register_document(DOC, pages=20)
    g = ProjectGraph()
    p = Patch("E4", g.rev).add_node({"id": "$e", **evidence()})
    p.add_node({"id": "$p", **part(interfaces=[{"kind": "POWER_IN", "v_max": 7.2, "evidence": "$e"}])})
    # PartInstance 는 E3 소유라 E4 패치에 못 넣는다 -> 두 패치로
    assert not Gate(g).submit(p).ok
    eid = Gate(g).submit(Patch("E4", g.rev).add_node({"id": "$e", **evidence()})).idmap["$e"]
    r = Gate(g).submit(Patch("E3", g.rev).add_node(
        {"id": "$p", **part(interfaces=[{"kind": "POWER_IN", "v_max": 7.2, "evidence": eid}])}))
    assert g.nodes[r.idmap["$p"]]["verified"] == "datasheet"


def test_unregistered_document_is_not_a_source():
    g = ProjectGraph()
    r = Gate(g).submit(Patch("E4", g.rev).add_node({"id": "$e", **evidence()}))
    assert r.ok
    eid = r.idmap["$e"]
    assert g.nodes[eid]["verified"] == "unverified"
    assert any(i["rule_id"] == "G-009" and i["severity"] == "warning" for i in r.issues)
    r2 = Gate(g).submit(Patch("E3", g.rev).add_node({"id": "$p", **part()}).add_edge("$p", "cites", eid))
    assert g.nodes[r2.idmap["$p"]]["verified"] == "ai_estimate"


def test_url_only_evidence_is_unverified():
    g = ProjectGraph()
    r = Gate(g).submit(Patch("E4", g.rev).add_node(
        {"type": "Evidence", "source": URL, "page": 1, "value": 3}))
    assert r.ok and g.nodes["EVD-001"]["verified"] == "unverified"


def test_page_out_of_range_rejected_with_location():
    register_document(DOC, pages=10)
    g = ProjectGraph()
    r = Gate(g).submit(Patch("E4", g.rev).add_node(evidence(page=99)))
    assert not r.ok
    fb = r.feedback()
    assert fb[0]["rule_id"] == "G-009" and fb[0]["where"]["field"] == "page" and fb[0]["expected"] == "1~10"
    assert r.retryable


def test_bad_hash_and_bad_page_rejected():
    g = ProjectGraph()
    assert not Gate(g).submit(Patch("E4", g.rev).add_node(evidence(h="md5:abc"))).ok
    assert not Gate(g).submit(Patch("E4", g.rev).add_node(evidence(page=0))).ok
    assert not Gate(g).submit(Patch("E4", g.rev).add_node(evidence(page="3쪽"))).ok


def test_cites_must_point_to_evidence():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    r = Gate(g).submit(Patch("E3", g.rev).add_node({"id": "$p", **part()}).add_edge("$p", "cites", "REQ-001"))
    assert not r.ok and any(i["rule_id"] == "G-005" for i in r.issues)


def test_unknown_patch_source_rejected():
    g = ProjectGraph()
    p = Patch("E3", g.rev, sources=["EVD-404"]).add_node(part())
    r = Gate(g).submit(p)
    assert not r.ok and any(i["rule_id"] == "G-009" for i in r.issues)


def test_dangling_evidence_ref_is_warning_and_estimate():
    """형식 견본(sample_part.json)처럼 없는 EVD 를 가리켜도 거부하지 않고 추정으로 표시."""
    g = ProjectGraph()
    r = Gate(g).submit(Patch("E3", g.rev).add_node(
        part(interfaces=[{"kind": "POWER_IN", "v_max": 7.2, "evidence": "EVD-031"}])))
    assert r.ok
    assert g.nodes["PRT-001"]["verified"] == "ai_estimate"
    assert any(i["rule_id"] == "G-009" and i["severity"] == "warning" for i in r.issues)


def test_nested_mech_numbers_need_source():
    g = ProjectGraph()
    Gate(g).submit(Patch("E3", g.rev).add_node(
        {"type": "PartInstance", "block": "B", "qty": 1, "mech": {"mass_g": 55}}))
    assert g.nodes["PRT-001"]["verified"] == "ai_estimate"


def test_snapshot_is_not_inspected():
    g = ProjectGraph()
    Gate(g).submit(Patch("E3", g.rev).add_node(
        {"type": "PartInstance", "block": "B", "qty": 1, "verified": "rule", "snapshot": {"mass_g": 9}}))
    assert g.nodes["PRT-001"]["verified"] == "rule"


def test_update_with_new_unsourced_numbers_downgrades():
    register_document(DOC, pages=20)
    g = ProjectGraph()
    eid = Gate(g).submit(Patch("E4", g.rev).add_node({"id": "$e", **evidence()})).idmap["$e"]
    Gate(g).submit(Patch("E3", g.rev).add_node({"id": "$p", **part()}).add_edge("$p", "cites", eid))
    assert g.nodes["PRT-001"]["verified"] == "datasheet"
    # 출처가 붙은 노드는 숫자를 바꿔도 datasheet 유지
    assert Gate(g).submit(Patch("E3", g.rev).update("PRT-001", interfaces=[{"kind": "POWER_IN", "v_max": 6.0}])).ok
    assert g.nodes["PRT-001"]["verified"] == "datasheet"
    # 출처 없는 노드에 datasheet 를 주장하면 추정으로
    Gate(g).submit(Patch("E3", g.rev).add_node({"type": "PartInstance", "block": "B2", "qty": 1}))
    Gate(g).submit(Patch("E3", g.rev).update("PRT-002", verified="datasheet", mech={"mass_g": 3}))
    assert g.nodes["PRT-002"]["verified"] == "ai_estimate"


# ---------------------------------------------------------------- 추정 전파
def _calc(frm, to):
    return {"fn": "calc.budget_slack", "inputs": {"budget_krw": 100, "min_cost_krw": 30},
            "output": {"value": 70, "formula": "budget - min_cost"}, "from": frm, "to": to}


def _spec():
    return {"type": "PartSpec", "block": "BLK-001", "options": [], "verified": "calculated"}


def test_estimate_input_propagates_to_calc_result():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req(verified="ai_estimate")))
    p = Patch("E3", g.rev, rationale="사이징").add_node({"id": "$s", **_spec()})
    p.calcs.append(_calc(["REQ-001"], ["$s"]))
    r = Gate(g).submit(p)
    assert r.ok, r.errors_text()
    sid = r.idmap["$s"]
    assert g.nodes[sid]["verified"] == "ai_estimate"
    dec = g.nodes[g.nodes[sid]["decision"]]
    assert dec["calcs"][0]["estimate"] is True and dec["calcs"][0]["to"] == [sid]


def test_sourced_input_keeps_calculated():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req(verified="rule")))
    p = Patch("E3", g.rev).add_node({"id": "$s", **_spec()})
    p.calcs.append(_calc(["REQ-001"], ["$s"]))
    r = Gate(g).submit(p)
    assert g.nodes[r.idmap["$s"]]["verified"] == "calculated"
    assert "estimate" not in p.calcs[0]


def test_propagation_to_existing_node_and_no_churn():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req(verified="ai_estimate")))
    Gate(g).submit(Patch("E3", g.rev).add_node(_spec()))
    p = Patch("E3", g.rev).update("SPC-001", options=[1])
    p.calcs.append(_calc(["REQ-001"], ["SPC-001"]))
    assert Gate(g).submit(p).ok
    assert g.nodes["SPC-001"]["verified"] == "ai_estimate"
    # 엔진이 다시 "calculated" 로 내도 관문이 추정으로 되돌리고, 바뀌는 것이 없으면 반영하지 않는다
    rev = g.rev
    p2 = Patch("E3", g.rev).update("SPC-001", verified="calculated")
    p2.calcs.append(_calc(["REQ-001"], ["SPC-001"]))
    r2 = Gate(g).submit(p2)
    assert r2.ok and g.rev == rev and g.nodes["SPC-001"]["verified"] == "ai_estimate"


def test_calc_from_unknown_node_rejected():
    g = ProjectGraph()
    p = Patch("E3", g.rev).add_node({"id": "$s", **_spec()})
    p.calcs.append(_calc(["REQ-999"], ["$s"]))
    r = Gate(g).submit(p)
    assert not r.ok and r.feedback()[0]["where"] == {"calc": 0, "node": "REQ-999", "field": "from"}


# ---------------------------------------------------------------- 반려 사유
def test_feedback_for_calc_mismatch_has_expected_value():
    g = ProjectGraph()
    p = Patch("E1", g.rev).add_node(req())
    p.calcs.append({"fn": "calc.budget_slack", "inputs": {"budget_krw": 100, "min_cost_krw": 30}, "output": 999})
    r = Gate(g).submit(p)
    assert not r.ok and r.retryable
    fb = r.feedback()[0]
    assert fb["rule_id"] == "G-008" and fb["expected"] == 70 and fb["where"]["calc"] == 0
    text = r.feedback_text()
    assert "기대값: 70" in text and "base_rev" in text and "calcs[0]" in text


def test_calc_with_bad_inputs_rejected_not_crash():
    g = ProjectGraph()
    p = Patch("E1", g.rev).add_node(req())
    p.calcs.append({"fn": "calc.budget_slack", "inputs": {"wrong": 1}, "output": 0})
    r = Gate(g).submit(p)
    assert not r.ok and r.issues[0]["rule_id"] == "G-008" and r.issues[0]["field"] == "inputs"


def test_ownership_and_lock_are_not_retryable():
    g = ProjectGraph()
    r = Gate(g).submit(Patch("E2", g.rev).add_node(req()))
    assert not r.ok and not r.retryable
    fb = r.feedback()[0]
    assert fb["where"]["op"] == 0 and "change_request" in fb["fix"] and "[재시도 불가]" in r.feedback_text()


def test_feedback_points_to_op_and_field():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("user", g.rev).update("REQ-001", target=2.0))
    r = Gate(g).submit(Patch("E1", g.rev).update("REQ-001", text="x").update("REQ-001", target=3.0))
    fb = r.feedback()
    assert fb[0]["rule_id"] == "G-004" and fb[0]["where"] == {"op": 1, "node": "REQ-001", "field": "target"}


def test_rule_fixes_pass_through_and_rejections_logged():
    def no_fast(graph):
        return [{"rule_id": "T-1", "severity": "error", "targets": [r["id"]], "message": "너무 빠름",
                 "fixes": ["target 을 10 이하로"]} for r in graph.by_type("Requirement") if r["target"] > 10]
    register_rule("test.no_fast", no_fast)
    g = ProjectGraph()
    r = Gate(g).submit(Patch("E1", g.rev, ai_generated=True).add_node(req(target=50)))
    assert not r.ok and r.feedback()[0]["fix"] == "target 을 10 이하로"
    assert g.rejections[-1]["rules"] == ["T-1"] and g.rejections[-1]["ai_generated"] is True


def test_rule_warnings_reported_on_accept():
    register_rule("test.warn", lambda graph: [{"rule_id": "T-W", "severity": "warning", "targets": [r["id"]],
                                               "message": "확인 권장"} for r in graph.by_type("Requirement")])
    g = ProjectGraph()
    r = Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    assert r.ok and any(i["rule_id"] == "T-W" for i in r.issues)


# ---------------------------------------------------------------- unset / 해시
def test_unset_field_and_required_protected():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req(note="메모")))
    assert Gate(g).submit(Patch("E1", g.rev).unset("REQ-001", "note")).ok
    assert "note" not in g.nodes["REQ-001"]
    r = Gate(g).submit(Patch("E1", g.rev).unset("REQ-001", "target"))
    assert not r.ok and r.issues[0]["rule_id"] == "G-002"


def test_engine_cannot_unset_locked_field():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("user", g.rev).update("REQ-001", tolerance=0.1))
    r = Gate(g).submit(Patch("E1", g.rev).unset("REQ-001", "tolerance"))
    assert not r.ok and r.issues[0]["rule_id"] == "G-004"


def test_state_hash_recorded_and_deterministic():
    a, b = ProjectGraph(), ProjectGraph()
    for g in (a, b):
        Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    assert a.events[-1]["hash"] == b.events[-1]["hash"] == a.state_hash()
    Gate(a).submit(Patch("E1", a.rev).update("REQ-001", target=3.0))
    assert a.state_hash() != b.state_hash()


# ---------------------------------------------------------------- 되돌리기
def test_revert_update_restores_values_and_absent_fields():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("E1", g.rev).update("REQ-001", target=3.0, tolerance=0.2))
    inv = revert_patch(g, g.rev)
    r = Gate(g).submit(inv)
    assert r.ok, r.errors_text()
    n = g.nodes["REQ-001"]
    assert n["target"] == 1.0 and "tolerance" not in n and n["locked_fields"] == []


def test_revert_user_change_unlocks():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("user", g.rev).update("REQ-001", target=2.0))
    assert g.nodes["REQ-001"]["locked_fields"] == ["target"]
    assert Gate(g).submit(revert_patch(g, g.rev)).ok
    assert g.nodes["REQ-001"]["target"] == 1.0 and g.nodes["REQ-001"]["locked_fields"] == []
    # 잠금이 풀렸으니 엔진이 다시 바꿀 수 있다
    assert Gate(g).submit(Patch("E1", g.rev).update("REQ-001", target=1.5)).ok


def test_revert_remove_restores_node_and_edges():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    p = Patch("E2", g.rev).add_node({"id": "$b", "type": "FunctionBlock", "role": "x", "spec": {"a": 1}})
    p.add_edge("$b", "satisfies", "REQ-001")
    Gate(g).submit(p)
    Gate(g).submit(Patch("E2", g.rev).update("BLK-001", spec={"a": 2}).remove_node("BLK-001"))
    assert "BLK-001" not in g.nodes and not g.edges
    assert Gate(g).submit(revert_patch(g, g.rev)).ok
    assert g.nodes["BLK-001"]["spec"] == {"a": 1}       # 같은 패치에서 먼저 고친 값도 패치 전으로
    assert ("BLK-001", "satisfies", "REQ-001") in g.edges


def test_revert_conflict_when_changed_later():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("E1", g.rev).update("REQ-001", target=3.0))
    rev = g.rev
    Gate(g).submit(Patch("E1", g.rev).update("REQ-001", target=4.0))
    with pytest.raises(RevertConflict) as ei:
        revert_patch(g, rev)
    assert "REQ-001" in ei.value.conflicts[0]
    assert Gate(g).submit(revert_patch(g, rev, force=True)).ok
    assert g.nodes["REQ-001"]["target"] == 1.0


def test_status_only_changes_do_not_conflict():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("E1", g.rev).update("REQ-001", status="stale"))
    assert Gate(g).submit(revert_patch(g, 1)).ok and "REQ-001" not in g.nodes


def test_revert_of_revert():
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("E1", g.rev).update("REQ-001", target=3.0))
    Gate(g).submit(revert_patch(g, 2))
    assert g.nodes["REQ-001"]["target"] == 1.0
    Gate(g).submit(revert_patch(g, 3))
    assert g.nodes["REQ-001"]["target"] == 3.0


def test_revert_survives_save_load(tmp_path):
    g = ProjectGraph()
    Gate(g).submit(Patch("E1", g.rev).add_node(req()))
    Gate(g).submit(Patch("E1", g.rev).remove_node("REQ-001"))
    f = tmp_path / "g.json"
    g.save(f)
    g2 = ProjectGraph.load(f)
    assert Gate(g2).submit(revert_patch(g2, 2)).ok and g2.nodes["REQ-001"]["target"] == 1.0
