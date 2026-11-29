"""E14 안전·규정 테스트: 위험 규칙표 판정, 차단 규칙, 확인 절차, 단계 잠금."""
import pytest

from hwcopilot.engines import e13_verify
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.engines.e14_safety import SafetyEngine
from hwcopilot.engines.base import Task
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import safety


@pytest.fixture(autouse=True)
def _only_safety_rules():
    """다른 테스트 모듈이 꽂은 규칙(예: E5 erc.*)은 빼고 안전 규칙만으로 시험한다."""
    saved = dict(e13_verify._RULES)
    e13_verify._RULES.clear()
    e13_verify._RULES.update({k: v for k, v in saved.items() if k.startswith("safety.")})
    yield
    e13_verify._RULES.clear()
    e13_verify._RULES.update(saved)


def submit(g, actor, *nodes, **kw):
    p = Patch(actor, g.rev, **kw)
    for n in nodes:
        p.add_node(n)
    r = Gate(g).submit(p)
    assert r.ok, r.errors_text()
    return r


def pack(g, pid):
    submit(g, "E1", {"type": "Assumption", "key": "domain_pack", "value": pid, "text": pid})


def battery(chem="lipo", v=7.4, mah=1000, pid="PRT"):
    return {"type": "PartInstance", "block": "BLK-001", "qty": 1, "role": "power_source", "name": f"{chem} pack",
            "snapshot": {"tags": {"chemistry": chem}, "specs": {"v_nom": v, "capacity_mah": mah}}}


def run(g):
    return SafetyEngine(g).run(Task("check"))


def issue(g, hazard, check=None):
    key = f"safety:{hazard}" + (f":{check}" if check else "")
    return next((n for n in g.by_type("Issue") if n.get("key") == key), None)


def test_lithium_battery_needs_supervisor_confirm():
    g = ProjectGraph()
    pack(g, "ground_vehicle")
    submit(g, "E3", battery())
    r = run(g)
    assert r.status == "ok", r.message
    n = issue(g, "lithium_battery")
    assert n["severity"] == "confirm" and n["confirm_required"] and n["state"] == "pending"
    assert n["targets"] == ["PRT-001"] and n["confirm_by"] == "보호자 또는 지도교사"
    assert any("충전" in c for c in n["controls"])


def test_pack_hazard_needs_matching_part_once_parts_chosen():
    g = ProjectGraph()
    pack(g, "ground_vehicle")
    run(g)
    assert issue(g, "lithium_battery")["active"]          # 부품 고르기 전: 분야 기본 위험
    submit(g, "E3", battery(chem="nimh"))
    run(g)
    assert issue(g, "lithium_battery")["active"] is False  # NiMH 를 골랐으면 해당 없음 (기록은 남김)


def test_underwater_drone_is_not_flight():
    g = ProjectGraph()
    submit(g, "E0", {"type": "Brief", "text": "수중 드론 만들기"})
    pack(g, "underwater")
    submit(g, "E3", {"type": "PartInstance", "block": "BLK-002", "qty": 2, "role": "thruster", "name": "T200"})
    run(g)
    assert issue(g, "flight_rules") is None
    assert issue(g, "propeller")["level"] == "danger"
    assert issue(g, "water_electric")["active"]


def test_regulation_from_brief_keywords():
    g = ProjectGraph()
    submit(g, "E0", {"type": "Brief", "text": "심박 센서로 친구들의 스트레스를 측정하는 웨어러블"})
    run(g)
    n = issue(g, "human_participants")
    assert n["level"] == "regulation" and n["regulation"]["url"].startswith("https://")


def test_mains_rail_is_blocked_by_gate():
    g = ProjectGraph()
    p = Patch("E5", g.rev).add_node({"type": "Rail", "nominal_v": 220, "ac": True, "source": "wall",
                                     "i_max": 1, "loads": []})
    r = Gate(g).submit(p)
    assert not r.ok and any(i["rule_id"] == "SAFE-mains_voltage" for i in r.issues)
    assert any("SMPS" in f["fix"] for f in r.feedback())
    # 정책 안의 저전압 레일은 통과
    assert Gate(g).submit(Patch("E5", g.rev).add_node(
        {"type": "Rail", "nominal_v": 12, "source": "PRT-001", "i_max": 2, "loads": []})).ok


def test_battery_rail_without_fuse_requests_e5():
    g = ProjectGraph()
    submit(g, "E3", battery())
    submit(g, "E5", {"type": "Rail", "name": "VBAT", "nominal_v": 7.4, "source": "PRT-001", "i_max": 5,
                     "loads": [], "protection": None})
    run(g)
    chk = issue(g, "lithium_battery", "rail_protection")
    assert chk and "RAIL-001" in chk["targets"]
    assert any(cr["to"] == "E5" and "퓨즈" in cr["reason"] for cr in g.by_type("ChangeRequest"))
    # 퓨즈를 넣으면 검사 항목이 비활성
    Gate(g).submit(Patch("E5", g.rev).update("RAIL-001", protection={"fuse_a": 5}))
    run(g)
    assert issue(g, "lithium_battery", "rail_protection")["active"] is False


def test_big_battery_energy_note():
    g = ProjectGraph()
    submit(g, "E3", battery(v=22.2, mah=6000))
    run(g)
    assert issue(g, "lithium_battery", "battery_energy")["severity"] == "info"


def test_confirm_flow_and_step_gate():
    g = ProjectGraph()
    submit(g, "E3", battery())
    submit(g, "E9", {"type": "Step", "kind": "connect", "action": "배터리 연결", "expected": "전원 LED",
                     "refs": ["PRT-001"], "hazards": ["lithium_battery"]})
    run(g)
    iss = issue(g, "lithium_battery")
    assert iss["steps"] == ["STP-001"]
    gate = safety.step_gate(g, "STP-001")
    assert gate["locked"] and gate["pending"] == [iss["id"]] and gate["banners"][0]["title"].startswith("리튬")

    with pytest.raises(ValueError):
        safety.confirm(g, iss["id"], by="학생", role="학생")
    res = safety.confirm(g, iss["id"], by="김교사", role="지도교사", on="2026-11-29")
    assert res.ok
    assert not safety.step_gate(g, "STP-001")["locked"]
    run(g)   # 다시 돌려도 사용자 확인을 덮어쓰지 않는다
    assert issue(g, "lithium_battery")["state"] == "confirmed"
    assert issue(g, "lithium_battery")["confirmed_by"] == "김교사"
    assert safety.summary(g)["confirmed"][0]["id"] == iss["id"]


def test_step_missing_hazard_mark_requests_e9():
    g = ProjectGraph()
    submit(g, "E3", battery())
    submit(g, "E9", {"type": "Step", "kind": "connect", "action": "배터리 연결", "expected": "-", "refs": ["PRT-001"]})
    run(g)
    assert any(cr["to"] == "E9" and cr["targets"] == ["STP-001"] for cr in g.by_type("ChangeRequest"))


def test_rerun_is_idempotent():
    g = ProjectGraph()
    pack(g, "aerial")
    submit(g, "E3", battery(), {"type": "PartInstance", "block": "BLK-002", "qty": 4, "role": "bldc_motor",
                                "name": "2306"})
    run(g)
    rev, n_cr = g.rev, len(g.by_type("ChangeRequest"))
    r = run(g)
    assert g.rev == rev and len(g.by_type("ChangeRequest")) == n_cr and r.status == "ok"


def test_existing_mains_rail_reported_as_block():
    """관문 규칙은 사용자 패치도 막는다. 규칙 이전에 저장된 프로젝트의 고전압 레일은 E14 가 차단 항목으로 보여 준다."""
    g = ProjectGraph()
    rail = {"type": "Rail", "nominal_v": 230, "ac": True, "source": "wall", "i_max": 1, "loads": []}
    assert not Gate(g).submit(Patch("user", g.rev).add_node(rail)).ok
    g.nodes["RAIL-001"] = {"id": "RAIL-001", "owner": "E5", "status": "valid", "verified": "rule",
                           "rev_created": 0, "rev_updated": 0, **rail}   # 옛 프로젝트 파일을 흉내
    r = run(g)
    n = issue(g, "mains_voltage")
    assert r.status == "needs_review" and n["severity"] == "error" and n["targets"] == ["RAIL-001"]
    with pytest.raises(ValueError):
        safety.confirm(g, n["id"], by="김교사", role="지도교사")
