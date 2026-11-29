"""E6~E9 검토에서 찾은 버그의 회귀 테스트 (builtin 해석 커널, AI 꺼짐)."""
import copy

from e6e9_helpers import design_graph, load_parts, part_id

from hwcopilot.engines.base import Task
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e6_cad import CadEngine
from hwcopilot.engines.e7_layout import LayoutEngine
from hwcopilot.engines.e8_manufacturing import ManufacturingEngine
from hwcopilot.engines.e9_assembly import AssemblyEngine
from hwcopilot.services import layout, mfg

INSTRUMENT_PARTS = [
    {"role": "controller", "name": "Uno", "catalog_id": "cat:mcu/uno", "qty": 1, "interfaces": [],
     "mech": {"envelope_mm": [68.6, 53.4, 15], "mass_g": 25, "features": [
         {"id": "u.h1", "kind": "mount_hole", "pos": [-20.32, -24.13, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.h2", "kind": "mount_hole", "pos": [-19.05, 24.13, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.h3", "kind": "mount_hole", "pos": [31.75, -19.05, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.h4", "kind": "mount_hole", "pos": [31.75, 8.89, 0], "axis": [0, 0, 1], "dia_mm": 3.2},
         {"id": "u.usb", "kind": "connector", "pos": [-34.3, 11.4, 5], "exit_dir": [-1, 0, 0], "keepout_mm": 8}]}},
    {"role": "sensor_env", "name": "BME280", "catalog_id": "cat:sensor/bme280", "qty": 1,
     "interfaces": [{"kind": "I2C", "address": 118}], "mech": {"envelope_mm": [15, 11, 3], "mass_g": 1}},
    {"role": "power_source", "name": "전지", "catalog_id": "cat:batt/aa4", "qty": 1, "interfaces": [],
     "mech": {"envelope_mm": [62, 58, 15], "mass_g": 120}},
]

DRONE_PARTS = [
    {"role": "frame", "name": "F450 프레임", "catalog_id": "cat:frame/f450", "qty": 1, "interfaces": [],
     "mech": {"envelope_mm": [450, 450, 55], "mass_g": 280}},
    {"role": "controller", "name": "Pico", "catalog_id": "cat:mcu/rpi_pico", "qty": 1, "interfaces": [],
     "mech": {"envelope_mm": [51, 21, 4], "mass_g": 3}},
    {"role": "power_source", "name": "4S 1500", "catalog_id": "cat:batt/lipo_4s_1500", "qty": 1, "interfaces": [],
     "mech": {"envelope_mm": [75, 35, 35], "mass_g": 170}},
    {"role": "bldc_motor", "name": "2212 920KV", "catalog_id": "cat:bldc/2212_920kv", "qty": 4, "interfaces": [],
     "mech": {"mass_g": 55}},
]


def run_all(g, engines=(CadEngine, LayoutEngine, ManufacturingEngine, AssemblyEngine)):
    return [E(g).run(Task("draft")) for E in engines]


def step(g, key):
    return next(s for s in g.by_type("Step") if s["key"] == key)


def judge(g, key, kind, **c):
    st = step(g, key)
    g.nodes[st["id"]]["state"] = "ready"   # 선행 단계를 다 끝냈다고 보고 판정만 시험
    return AssemblyEngine(g).run(Task(kind, constraints={"step": st["id"], **c}))


# ---------------------------------------------------------------- #1 구매 프레임이 바탕 (드론)
def test_bought_drone_frame_is_the_base_and_com_is_checked():
    g = design_graph("카메라로 사진 찍는 쿼드콥터 드론, 예산 30만원", DRONE_PARTS)
    run_all(g)
    assert not g.by_type("CustomPart")
    plc = {p["key"]: p for p in g.by_type("Placement")}
    frame = part_id(g, "cat:frame/f450")
    assert plc[f"{frame}#0"]["pos"] == [0.0, 0.0, 0.0] and not plc[f"{frame}#0"]["approx"]
    pico = plc[f"{part_id(g, 'cat:mcu/rpi_pico')}#0"]
    assert pico["mate"]["to"] == frame and not pico["approx"]          # 'loose' 로 뒤에 늘어놓지 않음
    p000 = next(i for i in g.by_type("Issue") if i["rule_id"] == "P-000")
    assert abs(p000["data"]["com_mm"][0]) < 50 and abs(p000["data"]["com_mm"][1]) < 50
    pcom = next(i for i in g.by_type("Issue") if i["rule_id"] == "P-COM")
    assert "건너뜁니다" not in pcom["message"]
    keys = [s["key"] for s in g.by_type("Step")]
    assert "asm:pending" not in keys and any(k.startswith("asm:") for k in keys)


# ---------------------------------------------------------------- #2 요구사항은 방향에 따라 한쪽만 본다
def test_final_requirement_judged_one_sided():
    g = design_graph()
    run_all(g)
    speed = next(r for r in g.by_type("Requirement") if r["metric"] == "speed")
    mass = next(r for r in g.by_type("Requirement") if r["metric"] == "mass")
    assert judge(g, f"final:{speed['id']}", "confirm", value=speed["target"] * 3).status == "ok"   # 더 빠르면 통과
    assert judge(g, f"final:{speed['id']}", "confirm", value=0.0).status == "needs_review"
    assert judge(g, f"final:{mass['id']}", "confirm", value=mass["target"] / 2).status == "ok"     # 더 가벼우면 통과
    r = judge(g, f"final:{mass['id']}", "confirm", value=mass["target"] + mass["tolerance"] + 0.5)
    assert r.status == "needs_review" and "이하" in r.message


# ---------------------------------------------------------------- #3 직렬 시험 단계는 확인 버튼으로 못 넘김
def test_confirm_cannot_pass_serial_test_step():
    g = design_graph()
    run_all(g)
    r = judge(g, "bench:board", "confirm")
    assert r.status == "needs_review" and "--log" in r.message
    assert step(g, "bench:board")["state"] != "done"
    assert judge(g, "bench:board", "check_log", log="TEST boot PASS").status == "ok"


# ---------------------------------------------------------------- #4 전용 부품이 많아도 도구 호출 상한에 걸리지 않음
def test_many_custom_parts_stay_within_tool_budget():
    parts = load_parts()
    us = next(p for p in parts if p["role"] == "sensor_distance")
    for i in range(3):
        q = copy.deepcopy(us)
        q["name"] = f"HC-SR04 {i}"
        parts.append(q)
    g = design_graph(parts=parts)
    r = CadEngine(g).run(Task("draft"))
    assert "초과" not in r.message and len(g.by_type("CustomPart")) == 7


# ---------------------------------------------------------------- #5 앞에 붙이는 항목이 줄을 넘겨도 겹치지 않음
def test_flush_front_items_do_not_overlap_when_row_is_full():
    items = [{"key": f"b{i}", "dx": 25, "dy": 52.4, "zone": "front", "flush_front": True} for i in range(4)]
    items.append({"key": "uno", "dx": 53.4, "dy": 68.6, "zone": "center"})
    at = layout.pack_rows(items, 180, 6, 6, 60)["at"]
    assert len({tuple(at[f"b{i}"]) for i in range(4)}) == 4
    parts = load_parts()
    next(p for p in parts if p["role"] == "sensor_distance")["qty"] = 4
    g = design_graph(parts=parts)
    run_all(g, (CadEngine, LayoutEngine))
    assert not [i for i in g.by_type("Issue") if i["rule_id"] == "L-001"]
    plate = next(c for c in g.by_type("CustomPart") if c["template"] == "base_plate")
    holes = plate["params"]["holes"]
    assert len(holes) == len({(h["x"], h["y"]) for h in holes})


# ---------------------------------------------------------------- #6 케이스 볼트 수는 부품 한 단위의 기둥 수
def test_enclosure_bolt_count_per_unit():
    parts = copy.deepcopy(INSTRUMENT_PARTS)
    parts[0]["qty"] = 2
    g = design_graph("온도 습도 기록 장치", parts)
    CadEngine(g).run(Task("draft"))
    box = next(c for c in g.by_type("CustomPart") if c["template"] == "enclosure")
    uno = part_id(g, "cat:mcu/uno")
    sites = [s for s in box["mates_with"] if s["part"] == uno]
    assert len(sites) == 2 and all(s["fastener"]["qty"] == 4 for s in sites)


# ---------------------------------------------------------------- #7 뚜껑 구멍 여유는 케이스 보스를 키워 고친다
def test_laser_lid_ligament_is_repaired_through_enclosure_bosses():
    g = design_graph("온도 습도 기록 장치", INSTRUMENT_PARTS, profile={"answers": {"equipment": "3D 프린터, 레이저"}})
    r = CadEngine(g).run(Task("draft"))
    lid = next(c for c in g.by_type("CustomPart") if c["template"] == "enclosure_lid")
    assert lid["process_assumed"] == "laser"
    assert not [c for c in lid["checks"] if c["result"] == "fail"], r.message
    assert r.status == "ok"


# ---------------------------------------------------------------- #8 베드 판정은 출력 자세(z 위) 그대로
def test_bed_fit_keeps_print_orientation():
    assert not mfg.fits([240, 150, 3], [220, 220, 250])    # 3 mm 판을 모로 세워 넣지 않는다
    assert mfg.fits([150, 210, 3], [220, 220, 250])        # z 축 90° 돌림은 허용
    assert mfg.fits([500, 300, 3], [600, 400, 10])         # 레이저 판
    assert not mfg.fits([30, 30, 260], [220, 220, 250])


# ---------------------------------------------------------------- #9 맞지 않는 공정 잠금은 Issue (멈추지 않음)
def _locked(process):
    g = design_graph(profile={"answers": {"equipment": ["fdm"]}})
    o = Orchestrator(g)
    o.registry = {k: v for k, v in o.registry.items() if k in ("E6", "E7", "E8", "E9")}
    o.enqueue_all("시작")
    o.run()
    br = next(c for c in g.by_type("CustomPart") if c["template"] == "sensor_bracket")
    pp = next(p for p in g.by_type("ProcessPlan") if p["part"] == br["id"])
    o.change(pp["id"], process=process)
    return g, br, g.nodes[pp["id"]]


def test_locked_laser_on_bracket_gives_issue_instead_of_crash():
    g, br, pp = _locked("laser")
    assert any(i["rule_id"] == "M-LOCK" and br["id"] in i["targets"] for i in g.by_type("Issue"))
    assert not any(f["format"] == "dxf" for f in pp["exports"])


def test_locked_sheet_process_is_known():
    g, br, pp = _locked("sheet")
    assert pp["process"] == "sheet" and pp["where"] == "vendor"
    assert not any(i["rule_id"] == "M-LOCK" for i in g.by_type("Issue"))
