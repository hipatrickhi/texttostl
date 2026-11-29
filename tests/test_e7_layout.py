"""E7 배치·물리 검사 테스트."""
from e6e9_helpers import design_graph, load_parts, part_id

from hwcopilot.engines.base import Task
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e6_cad import CadEngine
from hwcopilot.engines.e7_layout import LayoutEngine, table_at
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import layout

from test_e6_cad import INSTRUMENT_PARTS


def run67(g):
    CadEngine(g).run(Task("draft"))
    return LayoutEngine(g).run(Task("draft"))


def issues(g, rule=None):
    return [i for i in g.by_type("Issue") if i.get("owner") == "E7" and (rule is None or i["rule_id"] == rule)]


def plc(g, pid, unit=0):
    return next(p for p in g.by_type("Placement") if p["part"] == pid and p["unit"] == unit)


def test_car_rests_on_both_wheels_and_caster():
    g = design_graph()
    r = run67(g)
    assert r.status == "ok", r.message
    wheel, caster = part_id(g, "cat:wheel/tt_65"), part_id(g, "cat:caster/ball_30")
    w0, w1, c0 = plc(g, wheel, 0)["box"], plc(g, wheel, 1)["box"], plc(g, caster)["box"]
    assert abs(w0[0][2]) < 0.01 and abs(w1[0][2]) < 0.01 and abs(c0[0][2]) < 0.01   # 셋 다 바닥에 닿음
    assert w0[0][0] == w1[0][0] and w0[0][1] > 0 > w1[1][1]                             # 좌우 바퀴 축이 일직선


def test_no_collision_and_physics_pass_with_calcs():
    g = design_graph()
    run67(g)
    assert not issues(g, "L-001") and not issues(g, "L-002")
    assert issues(g, "P-TIP")[0]["severity"] == "info" and issues(g, "P-TRQ")[0]["severity"] == "info"
    fns = {c["fn"] for d in g.by_type("Decision") if d.get("by") == "E7" for c in d["calcs"]}
    assert {"calc.tipping_angle", "calc.wheel_torque", "calc.total_mass"} <= fns
    assert len(g.by_type("Mate")) >= 10 and all(m["kind"] in ("bolted", "strap", "shaft") for m in g.by_type("Mate"))


def test_two_wheels_without_caster_tip_over():
    parts = [p for p in load_parts() if p["catalog_id"] != "cat:caster/ball_30"]
    g = design_graph(parts=parts)
    run67(g)
    tip = issues(g, "P-TIP")[0]
    assert tip["severity"] == "error" and "캐스터" in tip["message"]


def test_weak_motor_requests_stronger_motor_once():
    parts = load_parts()
    for p in parts:
        if p["catalog_id"] == "cat:motor/tt_1_48":
            p["snapshot"]["specs"]["stall_torque_kgcm"] = 0.1
    g = design_graph(parts=parts)
    r = run67(g)
    assert r.status == "needs_review" and issues(g, "P-TRQ")[0]["severity"] == "error"
    crs = [c for c in g.by_type("ChangeRequest") if c["frm"] == "E7" and c["to"] == "E3"]
    assert len(crs) == 1 and "토크" in crs[0]["reason"]
    LayoutEngine(g).run(Task("recheck"))
    assert len([c for c in g.by_type("ChangeRequest") if c["frm"] == "E7"]) == 1
    assert not [n for n in g.nodes.values() if n.get("owner") == "E7" and n.get("status") == "stale"]


def test_collide_touching_is_not_collision():
    a = {"key": "A#0", "box": ((0, 0, 0), (10, 10, 10))}
    touch = {"key": "B#0", "box": ((10, 0, 0), (20, 10, 10))}
    hit = {"key": "C#0", "box": ((9, 0, 0), (20, 10, 10))}
    same = {"key": "A#0", "box": ((2, 2, 2), (8, 8, 8))}               # 같은 부품의 다른 몸체
    out = layout.collide([a, touch, same])
    assert out == []
    out = layout.collide([a, hit])
    assert len(out) == 1 and out[0]["depth_mm"] == 1


def test_hollow_enclosure_does_not_collide_with_contents():
    g = design_graph("온도 습도 기록 장치", INSTRUMENT_PARTS)
    r = run67(g)
    assert r.status == "ok" and not issues(g, "L-001"), [i["message"] for i in issues(g)]


def test_bought_chassis_carries_parts_on_top():
    g = ProjectGraph()
    Orchestrator(g).start("장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지", {"today": "2026-11-29"})
    chassis = next((p for p in g.by_type("PartInstance") if p.get("role") == "chassis"), None)
    if chassis is None:
        return
    top = chassis["mech"]["envelope_mm"][2]
    ctrl = next(p for p in g.by_type("PartInstance") if p.get("role") == "controller")
    assert abs(plc(g, ctrl["id"])["box"][0][2] - top) < 0.01 and plc(g, ctrl["id"])["mate"]["kind"] == "strap"
    motors = [p for p in g.by_type("Placement") if (g.get(p["part"]) or {}).get("role") == "drive_motor"]
    assert motors and all(p["approx"] for p in motors)   # 구매 차체 안의 모터는 근사 배치


def test_robot_arm_joint_torque_uses_servo_table():
    assert table_at({"4.8": 9.4, "6.0": 11.0}, 6.0) == 11.0 and table_at({"4.8": 9.4, "6.0": 11.0}) == 9.4
    g = ProjectGraph()
    Orchestrator(g).start("5축 로봇팔로 100g 물체 집기", {"today": "2026-11-29"})
    jnt = issues(g, "P-JNT")
    assert jnt and jnt[0]["calc"]["inputs"]["payload_g"] == 100.0 and jnt[0]["calc"]["inputs"]["reach_mm"] == 250.0
