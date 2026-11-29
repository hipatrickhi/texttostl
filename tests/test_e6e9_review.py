"""idk-ac 리뷰(E6~E9)에서 나온 문제의 회귀 테스트."""
import copy

from e6e9_helpers import design_graph, load_parts, part_id

from hwcopilot.engines.base import Task
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.engines.e6_cad import CadEngine
from hwcopilot.engines.e7_layout import LayoutEngine
from hwcopilot.engines.e8_manufacturing import ManufacturingEngine
from hwcopilot.engines.e9_assembly import AssemblyEngine
from hwcopilot.graph import Patch
from hwcopilot.services import mfg


def run(g, *engines):
    return [E(g).run(Task("draft")) for E in engines]


def plc(g, pid, unit):
    return next(p for p in g.by_type("Placement") if p["part"] == pid and p["unit"] == unit)


def test_mirrored_motor_keeps_both_wheels_on_ground_when_holes_are_off_axis():
    """오른쪽 모터는 축 높이를 지나는 축으로 뒤집는다. 구멍 높이가 축과 달라도 두 바퀴와 캐스터가 모두 닿아야 한다."""
    parts = load_parts()
    for p in parts:
        if p["catalog_id"] == "cat:motor/tt_1_48":
            for f in p["mech"]["features"]:
                if f["kind"] == "mount_hole":
                    f["pos"][2] = 5.0                     # 축은 9.4
    g = design_graph(parts=parts)
    run(g, CadEngine, LayoutEngine)
    mm = next(c for c in g.by_type("CustomPart") if c["template"] == "motor_mount")
    assert not [c for c in mm["checks"] if c["result"] == "fail"] and len(mm["params"]["holes_up"]) == 4  # 두 자리
    wheel, caster = part_id(g, "cat:wheel/tt_65"), part_id(g, "cat:caster/ball_30")
    for key in ((wheel, 0), (wheel, 1), (caster, 0)):
        assert abs(plc(g, *key)["box"][0][2]) < 0.01, key
    assert not [i for i in g.by_type("Issue") if i["rule_id"] == "P-TIP" and i["severity"] == "error"]


def test_tiny_holes_are_strapped_not_crash():
    parts = load_parts()
    for p in parts:
        if p["catalog_id"] == "cat:sensor/hc_sr04":
            for f in p["mech"]["features"]:
                if f["kind"] == "mount_hole":
                    f["dia_mm"] = 1.2                   # 맞는 나사 없음
    g = design_graph(parts=parts)
    r = CadEngine(g).run(Task("draft"))
    assert r.status == "ok" and "sensor_bracket" not in {c["template"] for c in g.by_type("CustomPart")}


def test_tall_caster_change_request_is_sent_once():
    parts = load_parts()
    for p in parts:
        if p["catalog_id"] == "cat:caster/ball_30":
            p["mech"]["envelope_mm"][2] = 80
            for f in p["mech"]["features"]:
                if f["kind"] == "mount_hole":
                    f["pos"][2] = 80
    g = design_graph(parts=parts)
    CadEngine(g).run(Task("draft"))
    rev = g.rev
    CadEngine(g).run(Task("recheck"))
    assert g.rev == rev and len([c for c in g.by_type("ChangeRequest") if c["frm"] == "E6"]) == 1


def test_unknown_or_fully_locked_process_does_not_crash():
    g = design_graph(profile={"answers": {"equipment": ["fdm"]}})
    run(g, CadEngine, LayoutEngine, ManufacturingEngine)
    plate = next(c for c in g.by_type("CustomPart") if c["template"] == "base_plate")
    pp = next(p for p in g.by_type("ProcessPlan") if p["part"] == plate["id"])
    assert Gate(g).submit(Patch("user", g.rev).update(pp["id"], process="3D프린팅")).ok
    r = ManufacturingEngine(g).run(Task("recheck"))
    assert r.status == "needs_review" and any(i["rule_id"] == "M-LOCK" for i in g.by_type("Issue"))
    br = next(c for c in g.by_type("CustomPart") if c["template"] == "sensor_bracket")
    pb = next(p for p in g.by_type("ProcessPlan") if p["part"] == br["id"])
    assert Gate(g).submit(Patch("user", g.rev).update(pb["id"], status="locked")).ok
    g.profile["answers"]["equipment"] = "없음"           # 장비가 바뀌어도 잠긴 계획은 그대로, 안내도 그 계획 기준
    ManufacturingEngine(g).run(Task("recheck"))
    pb = g.nodes[pb["id"]]
    assert pb["process"] == "fdm" and pb["where"] == "self"
    assert all(br["id"] not in v["parts"] for v in g.by_type("VendorGuide"))


def test_bed_check_depends_on_where():
    big = {"bbox_mm": [300.0, 250.0, 3.0], "min_wall_mm": 3.0, "holes": [], "cyls": [], "flat": True, "thickness_mm": 3.0,
           "min_ligament_mm": None, "max_bridge_mm": 0, "overhang_deg": 0, "volume_mm3": 1.0}
    ids = lambda where: {c["id"]: c["result"] for c in mfg.check(big, "fdm", "pla", {}, where)}  # noqa: E731
    assert ids("self")["M-FDM-06"] == "fail" and "M-FDM-06" not in ids("vendor")
    assert "bed_mm" not in mfg.limits_for("fdm", {}, None, "vendor")


def test_relock_after_failed_rejudge_and_guardian_role():
    g = design_graph()
    run(g, CadEngine, LayoutEngine, ManufacturingEngine, AssemblyEngine)
    sid = {s["key"]: s["id"] for s in g.by_type("Step")}

    def judge(key, kind, **c):
        return AssemblyEngine(g).run(Task(kind, constraints={"step": sid[key], **c}))

    assert judge("safety", "confirm", by="엄마", role="보호자").status == "ok"
    judge("order:domestic", "confirm")
    judge("bench:power", "confirm", value=5.0)
    assert judge("bench:board", "check_log", log="TEST boot PASS").status == "ok"
    nxt = next(s for s in g.by_type("Step") if s["after"] == [sid["bench:board"]])
    assert g.nodes[nxt["id"]]["state"] == "ready"
    assert judge("bench:board", "check_log", log="TEST boot FAIL brownout").status == "needs_review"
    assert g.nodes[nxt["id"]]["state"] == "locked"                     # 앞 단계가 다시 실패하면 뒤 단계를 잠근다


def test_e9_closes_its_change_requests_and_asm_hazards_include_mated_part():
    g = design_graph()
    run(g, CadEngine, LayoutEngine, ManufacturingEngine)
    p = Patch("E14", g.rev, rationale="위험 표시 요청")
    p.add_node({"type": "ChangeRequest", "frm": "E14", "to": "E9", "targets": [], "reason": "위험 표시", "state": "open"})
    Gate(g).submit(p)
    AssemblyEngine(g).run(Task("draft"))
    assert all(c["state"] == "done" for c in g.by_type("ChangeRequest") if c["to"] == "E9")
    wheel = next(s for s in g.by_type("Step") if s["key"] == f"asm:{part_id(g, 'cat:wheel/tt_65')}#0")
    assert "pinch_rotating" in wheel["hazards"]                         # 바퀴(위험 없음) ← 모터 축(회전체)


def test_layout_survives_a_removed_part_and_ignores_loose_bodies_for_tipping():
    g = design_graph()
    run(g, CadEngine, LayoutEngine)
    plate = next(c for c in g.by_type("CustomPart") if c["template"] == "base_plate")
    Gate(g).submit(Patch("user", g.rev).update(plate["id"], status="locked"))
    buck = part_id(g, "cat:reg/lm2596_module")
    for n in list(g.nodes.values()):     # E3 가 부품을 지운 상황 (연결도 같이 지워짐)
        if n["type"] in ("Placement", "Mate") and buck in (n.get("part"), n.get("a"), n.get("b")):
            Gate(g).submit(Patch("E7", g.rev).remove_node(n["id"]))
    Gate(g).submit(Patch("E3", g.rev).remove_node(buck))
    r = LayoutEngine(g).run(Task("recheck"))
    assert r.status in ("ok", "needs_review")
    assert any(i["rule_id"] == "L-006" and buck in i["targets"] for i in g.by_type("Issue"))
