"""E9 조립 지침 테스트."""
from e6e9_helpers import design_graph, part_id

from hwcopilot.engines.base import Task
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.engines.e6_cad import CadEngine
from hwcopilot.engines.e7_layout import LayoutEngine
from hwcopilot.engines.e8_manufacturing import ManufacturingEngine
from hwcopilot.engines.e9_assembly import AssemblyEngine
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import steps

from test_e6_cad import INSTRUMENT_PARTS


def build(g):
    for E in (CadEngine, LayoutEngine, ManufacturingEngine, AssemblyEngine):
        E(g).run(Task("draft"))
    return {s["key"]: s for s in g.by_type("Step")}


def judge(g, step_key, kind, **c):
    sid = next(s["id"] for s in g.by_type("Step") if s["key"] == step_key)
    return AssemblyEngine(g).run(Task(kind, constraints={"step": sid, **c}))


def test_power_then_board_then_one_device_per_step():
    g = design_graph()
    S = build(g)
    order = {k: s["order"] for k, s in S.items()}
    assert min(order, key=order.get) == "safety"
    assert order["bench:power"] < order["bench:board"]
    devs = sorted((s for s in S.values() if s["kind"] == "bench_device"), key=lambda s: s["order"])
    assert devs and S["bench:board"]["id"] in devs[0]["after"]
    for a, b in zip(devs, devs[1:]):
        assert b["after"] == [a["id"]]                                  # 한 단계에 장치 하나, 앞 단계 통과 후
    motor = part_id(g, "cat:motor/tt_1_48")
    assert S[f"bench:{motor}#0"]["test"] == {"name": "motor_dir", "expect": ["TEST motor_dir PASS"]}
    assert "pinch_rotating" in S[f"bench:{motor}#0"]["hazards"] and S[f"bench:{motor}#0"]["warning"]


def test_assembly_order_fasteners_battery_last_and_figures():
    g = design_graph()
    S = build(g)
    by_id = {s["id"]: s for s in S.values()}
    batt = S[f"asm:{part_id(g, 'cat:batt/18650x2_holder')}#0"]
    others = [s for s in S.values() if s["phase"] == "assemble" and s is not batt]
    assert all(o["order"] < batt["order"] for o in others) and "lithium_battery" in batt["hazards"]
    wheel = S[f"asm:{part_id(g, 'cat:wheel/tt_65')}#0"]
    motor = S[f"asm:{part_id(g, 'cat:motor/tt_1_48')}#0"]
    assert motor["id"] in wheel["after"] and "축에" in wheel["action"]  # 바퀴는 모터를 고정한 뒤
    assert any("M3×" in s["action"] for s in others) and all(s["figure"] for s in others)
    assert all(by_id[a]["order"] < s["order"] for s in S.values() for a in s["after"])
    assert S["wire"]["order"] > batt["order"]


def test_lid_closes_after_wiring():
    g = design_graph("온도 습도 기록 장치", INSTRUMENT_PARTS)
    S = build(g)
    lid = next(s for s in S.values() if s["kind"] == "close")
    assert S["wire"]["id"] in lid["after"]
    assert S[next(k for k in S if k.startswith("bench:") and "BME" not in k and S[k]["kind"] == "bench_device")]
    bme = next(s for s in S.values() if s["kind"] == "bench_device" and s["refs"] == [part_id(g, "cat:sensor/bme280")])
    assert bme["verify"]["expect"] == ["TEST i2c_scan FOUND 0x76"]       # 주소 118 = 0x76


def test_log_judging_unlocks_next_step_and_survives_rerun():
    g = design_graph()
    S = build(g)
    assert S["safety"]["state"] == "ready" and S["bench:power"]["state"] == "locked"
    assert judge(g, "bench:board", "check_log", log="TEST boot PASS").status == "needs_review"   # 아직 잠김
    assert judge(g, "safety", "confirm").status == "needs_review"          # 보호자·지도교사 역할 없이는 안 됨
    assert judge(g, "safety", "confirm", by="김교사", role="지도교사").status == "ok"
    assert judge(g, "order:domestic", "confirm").status == "ok"
    assert judge(g, "bench:power", "confirm", value=4.5).status == "needs_review"   # 5 V ±5% 밖
    S = {s["key"]: s for s in g.by_type("Step")}
    assert S["bench:power"]["state"] == "failed"
    assert judge(g, "bench:power", "confirm", value=5.02).status == "ok"
    r = judge(g, "bench:board", "check_log", log="boot...\nTEST boot PASS\n")
    assert r.status == "ok" and "다음 단계" in r.message
    S = {s["key"]: s for s in g.by_type("Step")}
    nxt = next(s for s in S.values() if s["after"] == [S["bench:board"]["id"]])
    assert nxt["state"] == "ready"
    AssemblyEngine(g).run(Task("recheck"))                              # 다시 만들어도 결과는 지킨다
    S = {s["key"]: s for s in g.by_type("Step")}
    assert S["bench:board"]["state"] == "done" and S["bench:power"]["result"]["value"] == 5.02


def test_check_log_diagnoses_wrong_i2c_address():
    r = steps.check_log(["TEST i2c_scan FOUND 0x76"], "TEST i2c_scan FOUND 0x77\n")
    assert not r["pass"] and "0x77" in r["diagnosis"] and "주소" in r["diagnosis"]
    r = steps.check_log(["TEST distance RANGE"], "TEST distance RANGE 31 cm\n")
    assert r["pass"]
    r = steps.check_log(["TEST boot PASS"], "garbage")
    assert not r["pass"] and "baud" in r["diagnosis"]


def test_gate_rejects_step_cycles():
    g = ProjectGraph()
    p = Patch("E9", g.rev)
    p.add_node({"id": "$a", "type": "Step", "kind": "x", "action": "a", "expected": "-", "after": ["$b"]})
    p.add_node({"id": "$b", "type": "Step", "kind": "x", "action": "b", "expected": "-", "after": ["$a"]})
    res = Gate(g).submit(p)
    assert not res.ok and any(i["rule_id"] == "STP-001" for i in res.issues)


def test_pipeline_wires_from_e5_and_idempotent():
    g = ProjectGraph()
    o = Orchestrator(g)
    o.start("장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지", {"today": "2026-11-29"})
    devs = [s for s in g.by_type("Step") if s["kind"] == "bench_device"]
    if g.by_type("Net"):
        wired = [s for s in devs if s.get("wires")]
        assert wired and all(w["pins"] and w["color"] for s in wired for w in s["wires"])
        assert all(not c.isascii() for s in wired for w in s["wires"] for c in w["color"][:1])  # 색 이름은 한국어
    assert not [c for c in g.by_type("ChangeRequest") if c["frm"] == "E14" and c["to"] == "E9"]  # 위험 표시 누락 없음
    rev = g.rev
    o.enqueue_all("다시")
    o.run()
    assert g.rev == rev


def test_regulators_are_measured_and_motors_use_esc_arming():
    """MCU 핀이 없는 보조 전원(서보 레일)은 직렬 시험이 아니라 전압 측정, BLDC·추진기는 ESC 시동 시험."""
    g = ProjectGraph()
    Orchestrator(g).start("4축 로봇팔로 100g 물체 집기, 반경 25cm", {"today": "2026-11-29"})
    sp = [p["id"] for p in g.by_type("PartInstance") if p.get("role") == "servo_power"]
    rails = [s for s in g.by_type("Step") if s["refs"][:1] and s["refs"][0] in sp]
    if sp:
        assert rails and all(s["kind"] == "bench_rail" and s["verify"]["method"] == "measure" and not s.get("test")
                             for s in rails if s["phase"] == "bench")
        servo = min((s for s in g.by_type("Step") if s.get("test", {}).get("name") == "servo_sweep"), key=lambda s: s["order"])
        assert max(s["order"] for s in rails if s["phase"] == "bench") < servo["order"]   # 서보보다 레일 먼저
    g = ProjectGraph()
    Orchestrator(g).start("쿼드콥터 드론", {"today": "2026-11-29"})
    bldc = [p["id"] for p in g.by_type("PartInstance") if p.get("role") == "bldc_motor"]
    for s in g.by_type("Step"):
        if s["kind"] == "bench_device" and s["refs"][0] in bldc:
            assert s["test"]["name"] == "esc_arm" and "propeller" in s["hazards"]
