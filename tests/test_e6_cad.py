"""E6 Text-to-CAD 테스트 (builtin 해석 커널, AI 꺼짐)."""
import math

from e6e9_helpers import design_graph, part_id

from hwcopilot.engines.base import Task
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.engines.e6_cad import CadEngine
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import cad

PLATE = {"size": [100.0, 60.0], "t": 3.0, "corner_r": 4.0,
         "holes": [{"id": "h1", "x": 10.0, "y": 5.0, "dia_mm": 3.4, "thread": "M3"}]}


def customs(g):
    return {c["template"]: c for c in g.by_type("CustomPart")}


# ---------------------------------------------------------------- 커널
def test_plate_volume_is_exact():
    g = cad.build("plate", PLATE)
    want = (100 * 60 - (4 - math.pi) * 16) * 3 - math.pi * 3.4 ** 2 / 4 * 3
    assert math.isclose(g["volume_mm3"], want, abs_tol=0.01)
    assert g["bbox_mm"] == [100.0, 60.0, 3.0] and g["flat"] and g["thickness_mm"] == 3.0


def test_point_probe_catches_misaligned_hole():
    g = cad.build("plate", PLATE)
    ok = [{"pos": (10.0, 5.0, 0.0), "axis": (0, 0, 1), "thread": "M3", "label": "a"}]
    off = [{"pos": (11.0, 5.0, 0.0), "axis": (0, 0, 1), "thread": "M3", "label": "b"}]
    assert next(c for c in cad.inspect(g, {}, ok) if c["id"] == "C-04")["result"] == "pass"
    bad = next(c for c in cad.inspect(g, {}, off) if c["id"] == "C-04")
    assert bad["result"] == "fail" and "b" in bad["note"]


def test_dxf_is_closed_single_layer_without_text():
    dxf = cad.export_dxf(cad.build("plate", PLATE))
    ents = dxf.split("ENTITIES")[1]
    assert ents.count("\nLINE\n") == 4 and ents.count("\nARC\n") == 4 and ents.count("\nCIRCLE\n") == 1
    assert "TEXT" not in ents and "DIMENSION" not in ents
    assert set(ents.split("\n8\n")[1:]) and all(chunk.startswith("CUT") for chunk in ents.split("\n8\n")[1:])


# ---------------------------------------------------------------- 엔진
def test_custom_chassis_parts_fit_purchased_parts():
    g = design_graph()
    r = CadEngine(g).run(Task("draft"))
    assert r.status == "ok", r.message
    c = customs(g)
    assert set(c) == {"base_plate", "sensor_bracket", "motor_mount", "caster_spacer"}
    for cp in c.values():
        assert not [ch for ch in cp["checks"] if ch["result"] == "fail"], cp["checks"]
        assert cp["verified"] == "ai_estimate"  # 입력 부품 치수가 추정이면 결과도 추정 (원칙 3)
    plate = c["base_plate"]
    assert next(ch for ch in plate["checks"] if ch["id"] == "C-04")["result"] == "pass"
    uno = part_id(g, "cat:mcu/arduino_uno_r3")
    assert (plate["id"], "mates", uno) in g.edges
    site = next(s for s in plate["mates_with"] if s["part"] == uno)
    assert site["fastener"] == {"thread": "M3", "qty": 4, "length_mm": 10, "nut": True}
    assert c["motor_mount"]["qty"] == 2 and len([s for s in plate["mates_with"] if s["part"] == c["motor_mount"]["id"]]) == 2
    dec = [d for d in g.by_type("Decision") if d.get("by") == "E6"]
    assert any(calc["fn"] == "calc.mass_from_volume" for d in dec for calc in d["calcs"])


def test_parts_without_mount_holes_are_strapped():
    g = design_graph()
    CadEngine(g).run(Task("draft"))
    batt = part_id(g, "cat:batt/18650x2_holder")
    site = next(s for s in customs(g)["base_plate"]["mates_with"] if s["part"] == batt)
    assert site["kind"] == "strap" and site["holes"] == []


def test_rerun_is_idempotent():
    g = design_graph()
    CadEngine(g).run(Task("draft"))
    rev = g.rev
    assert CadEngine(g).run(Task("recheck")).message.startswith("바뀐 것 없음")
    assert g.rev == rev


def test_change_request_hint_then_repair_loop():
    g = design_graph()
    CadEngine(g).run(Task("draft"))
    key = customs(g)["sensor_bracket"]["key"]
    p = Patch("E8", g.rev, rationale="얇게 해 보기")
    p.add_node({"type": "ChangeRequest", "frm": "E8", "to": "E6", "targets": [], "reason": "벽 0.5 mm 로",
                "state": "open", "hint": {"key": key, "opt": {"t": 0.5}}})
    assert Gate(g).submit(p).ok
    r = CadEngine(g).run(Task("change_request"))
    br = customs(g)["sensor_bracket"]
    assert br["params"]["t"] >= 0.8 and "검사 실패를 고쳐" in r.message  # FDM 최소 벽 0.8 mm 로 되돌림
    assert all(cr["state"] == "done" for cr in g.by_type("ChangeRequest") if cr["to"] == "E6")


INSTRUMENT_PARTS = [
    {"role": "controller", "name": "Uno", "catalog_id": "cat:mcu/uno", "qty": 1, "interfaces": [],
     "mech": {"envelope_mm": [68.6, 53.4, 15], "mass_g": 25, "features": [
         {"id": "u.h1", "kind": "mount_hole", "pos": [-20.32, -24.13, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.h2", "kind": "mount_hole", "pos": [-19.05, 24.13, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.h3", "kind": "mount_hole", "pos": [31.75, -19.05, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.h4", "kind": "mount_hole", "pos": [31.75, 8.89, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.usb", "kind": "connector", "pos": [-34.3, 11.4, 5], "exit_dir": [-1, 0, 0], "keepout_mm": 8}]}},
    {"role": "sensor_env", "name": "BME280", "catalog_id": "cat:sensor/bme280", "qty": 1,
     "interfaces": [{"kind": "I2C", "address": 118}],
     "mech": {"envelope_mm": [15, 11, 3], "mass_g": 1}},
    {"role": "power_source", "name": "전지", "catalog_id": "cat:batt/aa4", "qty": 1, "interfaces": [],
     "mech": {"envelope_mm": [62, 58, 15], "mass_g": 120}},
]


def test_instrument_enclosure_has_standoffs_cable_hole_vents_and_lid():
    g = design_graph("온도 습도 기록 장치", INSTRUMENT_PARTS)
    assert CadEngine(g).run(Task("draft")).status == "ok"
    c = customs(g)
    box, lid = c["enclosure"], c["enclosure_lid"]
    prm = box["params"]
    assert len(prm["standoffs"]) == 4 and all(s["fit"] == "insert" for s in prm["standoffs"])
    assert [h["face"] for h in prm["wall_holes"]] == ["-x"]          # USB 가 -x 로 나감
    assert prm["vents"] and all(v["face"] == prm["vents"][0]["face"] for v in prm["vents"])  # 센서 공기 통로
    assert next(ch for ch in box["checks"] if ch["id"] == "C-04")["result"] == "pass"  # 뚜껑 구멍 ↔ 보스 정렬
    assert next(ch for ch in box["checks"] if ch["id"] == "C-10")["result"] == "pass"  # 인서트 벽 1.6 mm
    assert lid["geometry"]["flat"] and len(lid["params"]["holes"]) == 4


# ---------------------------------------------------------------- 원칙 9: 사는 편이 나은가
def test_bought_chassis_means_no_custom_plate():
    g = ProjectGraph()
    res = Orchestrator(g).start("장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지", {"today": "2026-11-29"})
    e6 = next(r for r in res if r.engine == "E6")
    if any(p.get("role") == "chassis" for p in g.by_type("PartInstance")):
        assert not g.by_type("CustomPart") and "원칙 9" in e6.message


def test_underwater_housing_goes_to_buy_request():
    g = ProjectGraph()
    Orchestrator(g).start("수심 3 m 수중 드론", {"today": "2026-11-29"})
    if not any(p.get("role") == "waterproof_enclosure" for p in g.by_type("PartInstance")):
        assert any(cr["frm"] == "E6" and cr["to"] == "E3" and "하우징" in cr["reason"] for cr in g.by_type("ChangeRequest"))
    assert all(c["template"] != "enclosure" for c in g.by_type("CustomPart"))
