"""E8 제작 경로 테스트."""
from e6e9_helpers import design_graph

from hwcopilot.engines.base import Task
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e6_cad import CadEngine
from hwcopilot.engines.e7_layout import LayoutEngine
from hwcopilot.engines.e8_manufacturing import ManufacturingEngine
from hwcopilot.services import artifacts, cad, mfg

PLATE = cad.build("plate", {"size": [150.0, 100.0], "t": 3.0, "corner_r": 4.0,
                            "holes": [{"id": "h1", "x": 0.0, "y": 0.0, "dia_mm": 3.4, "thread": "M3"}]})
SPACER = cad.build("plate", {"size": [38.0, 38.0], "t": 16.9, "corner_r": 2.0, "holes": []})


def prof(eq):
    return {"answers": {"equipment": eq}}


def test_route_follows_rule_order_and_user_equipment():
    assert mfg.route(PLATE, 1, prof(["laser"]))["process"] == "laser"
    r = mfg.route(PLATE, 1, prof(["fdm"]))
    assert (r["process"], r["where"]) == ("fdm", "self") and r["candidates"][0] == "laser" and any("1순위" in n for n in r["notes"])
    r = mfg.route(PLATE, 1, prof("없음"))
    assert (r["process"], r["where"]) == ("laser", "makerspace")       # 장비가 없으면 1순위를 메이커스페이스로
    assert mfg.route(SPACER, 1, prof(["laser"]))["process"] == "fdm"    # 16.9 mm 는 판재 규격이 아님
    r = mfg.route(PLATE, 1, prof(["fdm"]), {"metal": True})
    assert (r["process"], r["where"]) == ("cnc", "vendor")
    assert mfg.route(PLATE, 1, {})["assumed_equipment"] is True


def test_checks_use_research_thresholds():
    geom = dict(SPACER, overhang_deg=50, max_bridge_mm=7)
    res = {c["id"]: c["result"] for c in mfg.check(geom, "fdm", "pla", {})}
    assert res["M-FDM-03"] == "warn" and res["M-FDM-04"] == "warn"     # 45° 통과·60° 실패, 5 mm 통과·10 mm 실패 사이
    geom = dict(SPACER, overhang_deg=70, max_bridge_mm=12)
    res = {c["id"]: c["result"] for c in mfg.check(geom, "fdm", "pla", {})}
    assert res["M-FDM-03"] == "fail" and res["M-FDM-04"] == "fail"
    thin = cad.build("plate", {"size": [50.0, 50.0], "t": 3.0, "corner_r": 0.0,
                               "holes": [{"id": "h", "x": 0.0, "y": 0.0, "dia_mm": 2.4, "thread": "M2"}]})
    las = {c["id"]: c for c in mfg.check(thin, "laser", "acrylic", {})}
    assert las["M-LAS-02"]["result"] == "warn" and "SendCutSend" in las["M-LAS-02"]["src"]


def pipeline(eq):
    g = design_graph(profile={"answers": {"equipment": eq}})
    for E in (CadEngine, LayoutEngine):
        E(g).run(Task("draft"))
    return g, ManufacturingEngine(g).run(Task("draft"))


def test_every_part_gets_a_route_and_laser_plate_gets_dxf():
    g, r = pipeline(["laser", "fdm"])
    assert r.status == "ok", r.message
    plans = {pp["part"]: pp for pp in g.by_type("ProcessPlan")}
    assert set(plans) == {n["id"] for n in g.by_type("PartInstance")} | {c["id"] for c in g.by_type("CustomPart")}
    plate = next(c for c in g.by_type("CustomPart") if c["template"] == "base_plate")
    pp = plans[plate["id"]]
    assert (pp["process"], pp["where"], pp["material"]) == ("laser", "self", "acrylic")
    dxf = next(f for f in pp["exports"] if f["format"] == "dxf")
    assert b"CIRCLE" in artifacts.store().get(dxf)
    assert (pp["id"], "made_by", plate["id"]) in g.edges
    br = next(c for c in g.by_type("CustomPart") if c["template"] == "sensor_bracket")
    assert plans[br["id"]]["process"] == "fdm" and plans[br["id"]]["settings"]["estimate"]["grams"] > 0
    assert plans[br["id"]]["cost_est"]["min"] > 0 and plans[br["id"]]["lead_days"] == 1
    assert not g.by_type("VendorGuide")                                  # 다 직접 만든다
    rev = g.rev
    assert ManufacturingEngine(g).run(Task("recheck")).message.startswith("바뀐 것 없음") and g.rev == rev


def test_no_equipment_sends_parts_to_makerspace_with_guide():
    g, _ = pipeline("없음")
    vg = {v["key"]: v for v in g.by_type("VendorGuide")}
    assert "laser:makerspace" in vg and "makeall.com" in vg["laser:makerspace"]["text"]
    assert vg["laser:makerspace"]["checklist"] and "열린 윤곽" in vg["laser:makerspace"]["rejection_reasons"]
    pp = next(p for p in g.by_type("ProcessPlan") if p.get("vendor_guide"))
    assert pp["cost_est"]["min"] is None                                 # 외주·공간 비용은 추정하지 않는다


def test_user_locks_cnc_then_e6_reapplies_process():
    g = design_graph(profile={"answers": {"equipment": ["fdm"]}})
    o = Orchestrator(g)
    o.registry = {k: v for k, v in o.registry.items() if k in ("E6", "E7", "E8", "E9")}
    o.enqueue_all("시작")
    o.run()
    plate = next(c for c in g.by_type("CustomPart") if c["template"] == "base_plate")
    m0 = plate["mass_g"]
    pp = next(p for p in g.by_type("ProcessPlan") if p["part"] == plate["id"])
    o.change(pp["id"], process="cnc")
    pp = g.nodes[pp["id"]]
    assert pp["process"] == "cnc" and pp["where"] == "vendor" and pp["material"] == "al6061"
    drawing = next(f for f in pp["exports"] if f["name"].endswith("_drawing.svg"))
    assert "ISO 2768-m" in artifacts.store().get(drawing).decode("utf-8")
    assert any("STEP" in m for m in pp["missing"])                       # builtin 커널: STEP 은 build123d 필요
    plate = g.nodes[plate["id"]]
    assert plate["process_assumed"] == "cnc" and plate["material"] == "al6061" and plate["mass_g"] > m0
    vg = next(v for v in g.by_type("VendorGuide") if v["process"] == "cnc")
    assert vg["vendors"][0]["domestic"]                                  # 국내 업체 먼저 (바로발주)
