"""E3·E4·E5 버그 수정 회귀 테스트 (핀 배정 속도, 배터리 선 굵기, 허용 전류, 고정 부품, 논리 레벨, 근거 검사, 렌더링)."""
import time

from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import catalog, compat, datasheet, wiring


def I(id_, role, cid, qty=1, **spec_over):
    p = catalog.get(cid)
    snap = catalog.snapshot(p)
    if spec_over:
        snap = {**snap, "specs": {**snap["specs"], **spec_over}}
    return {"id": id_, "role": role, "catalog_id": cid, "name": p["name"], "qty": qty, "snapshot": snap}


def sel_of(insts):
    return {i["role"]: {"part": catalog.get(i["catalog_id"]), "qty": i["qty"]} for i in insts}


class FakeGraph:
    """build_plan 결과를 그래프처럼 보이게 해서 erc() 를 돌린다."""

    def __init__(self, insts, plan):
        self.nodes = {}
        for i in insts:
            self.nodes[i["id"]] = {**i, "type": "PartInstance"}
        for k, r in enumerate(plan["rails"]):
            self.nodes[f"RAIL-{k}"] = {**r, "id": f"RAIL-{k}", "type": "Rail"}
        for k, n in enumerate(plan["nets"]):
            self.nodes[f"NET-{k}"] = {**n, "id": f"NET-{k}", "type": "Net"}
        for k, b in enumerate(plan["bindings"]):
            self.nodes[f"BND-{k}"] = {**b, "id": f"BND-{k}", "type": "Binding"}

    def by_type(self, t):
        return [n for n in self.nodes.values() if n["type"] == t]


def run(brief, profile=None):
    g = ProjectGraph()
    o = Orchestrator(g)
    res = {}
    for r in o.start(brief, {"today": "2026-11-29", **(profile or {})}):
        res.setdefault(r.engine, r)
    return g, o, res


POWER = [I("p2", "power_source", "cat:batt/li18650_2s_bms"), I("p3", "power_protection", "cat:prot/fuse_switch_kit"),
         I("p4", "power_regulation", "cat:reg/mp1584_module")]


# ---------------------------------------------------------------- #1 핀 배정: 지수 시간 백트래킹 → 이분 매칭
def test_solver_is_fast_when_nonstrapping_pins_run_out():
    brd = wiring.board("cat:mcu/esp32_devkitc")
    t = time.time()
    r = wiring.solve_pins(brd, [{"key": f"X.o{i}", "need": "dout"} for i in range(16)], {"GPIO21", "GPIO22"})
    assert time.time() - t < 2.0
    assert r["ok"] and len(r["strapping_used"]) == 3          # 스트래핑 핀은 모자란 만큼만
    assert len(set(r["assign"].values())) == 16
    t = time.time()
    r = wiring.solve_pins(brd, [{"key": f"X.o{i}", "need": "dout"} for i in range(30)], set())
    assert time.time() - t < 2.0 and not r["ok"] and r["needs"] == {"dout": 30}


def test_solver_still_finds_assignment_needing_reroute():
    # 탐욕 배정이면 x.0(pwm)이 P0 를 먼저 가져가 x.1(din)이 막힌다 → 증가 경로로 다시 배정
    brd = {"pins": [{"name": "P0", "caps": ["din", "pwm"]}, {"name": "P1", "caps": ["dout", "din"]},
                    {"name": "P2", "caps": ["pwm"]}]}
    d = [{"key": "x.0", "need": "pwm"}, {"key": "x.1", "need": "din"}, {"key": "x.2", "need": "dout"}]
    r = wiring.solve_pins(brd, d, set())
    assert r["ok"] and r["assign"] == {"x.2": "P1", "x.0": "P2", "x.1": "P0"}
    assert r == wiring.solve_pins(brd, d, set())                     # 결정론적


# ---------------------------------------------------------------- #2 배터리 선 굵기 (레귤레이터 입력 전류 포함)
def test_battery_wire_sized_with_regulator_input_current():
    insts = [I("p1", "controller", "cat:mcu/arduino_uno_r3"), I("p2", "power_source", "cat:batt/lipo_2s_1000"),
             I("p3", "power_protection", "cat:prot/fuse_switch_kit"), I("p4", "power_regulation", "cat:reg/mp1584_module"),
             I("p5", "servo_power", "cat:reg/xl4015_module", 2), I("p6", "servo", "cat:servo/mg996r", 4)]
    plan = wiring.build_plan(insts, compat.evaluate(sel_of(insts), {})["derived"])
    nets = {n["name"]: n for n in plan["nets"]}
    rails = {r["name"]: r for r in plan["rails"]}
    assert rails["VBAT"]["i_load"] > 3
    for name in ("VBAT", "BAT_RAW"):
        assert nets[name]["i_a"] == rails["VBAT"]["i_load"]
        assert wiring.ampacity(nets[name]["wire"]["gauge_awg"]) >= nets[name]["i_a"]


def test_3v3_load_counted_before_regulator_input():
    insts = [I("p1", "controller", "cat:mcu/esp32_devkitc")] + POWER + [I("p7", "sensor_env", "cat:sensor/bme280_3v3")]
    rails = {r["name"]: r for r in wiring.build_plan(insts, {})["rails"]}
    via5 = next(l for l in rails["VBAT"]["loads"] if l.get("via") == "5V")
    expect = rails["5V"]["i_load"] * 5.0 / (rails["VBAT"]["nominal_v"] * wiring.REG_EFF)
    assert rails["3V3"]["i_load"] > 0 and abs(via5["i_a"] - round(expect, 4)) < 1e-4


# ---------------------------------------------------------------- #3 가장 굵은 선으로도 모자라는 전류
def test_wire_over_ampacity_is_an_erc_error():
    assert wiring.gauge_for(72) == 6 and wiring.gauge_for(500) == wiring.AWG[-1][0]
    g, _o, res = run("쿼드콥터 드론 6분 비행, 예산 40만원")
    assert res["E5"].status == "ok", res["E5"].message
    vbat = next(n for n in g.by_type("Net") if n["name"] == "VBAT")
    assert wiring.ampacity(vbat["wire"]["gauge_awg"]) >= vbat["i_a"]
    r = Gate(g).submit(Patch("E5", g.rev).update(vbat["id"], i_a=500.0))
    assert not r.ok and any(i["rule_id"] == "ERC-WIRE-I" for i in r.issues)


# ---------------------------------------------------------------- #4 고정 부품에 살 수 있는 Offer 가 없을 때
def test_locked_overseas_part_with_domestic_only_does_not_crash():
    g, o, _ = run("수심 3 m 수중 드론, 2027-06-30까지")
    th = next(p for p in g.by_type("PartInstance") if p["role"] == "thruster")
    assert not th["offer"]["domestic"]
    o.change(th["id"], catalog_id=th["catalog_id"])                 # 사용자가 T200 고정
    src = next(r for r in g.by_type("Requirement") if r["metric"] == "sourcing")
    o.change(src["id"], target="domestic_only")
    o.enqueue_all("again")
    o.run()                                                           # 예전: TypeError
    spec = next(s for s in g.by_type("PartSpec") if s["role"] == "thruster")
    assert spec["unverified"] is True and "고정한 부품" in spec["reason"]
    assert next(p for p in g.by_type("PartInstance") if p["role"] == "thruster")["catalog_id"] == th["catalog_id"]


# ---------------------------------------------------------------- #6 3.3 V 보드: 겸용 부품은 3V3 레일, 1-Wire 는 분압 금지
def test_dual_voltage_sensor_on_3v3_board_uses_3v3_rail():
    insts = [I("p1", "controller", "cat:mcu/esp32_devkitc")] + POWER + [I("p7", "sensor_temp", "cat:sensor/ds18b20_waterproof")]
    plan = wiring.build_plan(insts, {})
    nets = {n["name"]: n for n in plan["nets"]}
    assert "p7.VDD" in nets["3V3"]["members"]
    assert not any(b["adapter"] == "voltage_divider" for b in plan["bindings"])
    pull = next(b for b in plan["bindings"] if b["adapter"] == "pullup_4k7")
    assert pull["adapter_detail"]["to_rail"] == "3V3"
    assert not [i for i in compat.evaluate(sel_of(insts), {})["issues"] if i["rule"] == "CMP-LVL"]
    assert not [i for i in wiring.erc(FakeGraph(insts, plan)) if i["severity"] == "error"]


def test_5v_onewire_needs_bidirectional_shifter_not_divider_or_pullup():
    ds5 = I("p7", "sensor_temp", "cat:sensor/ds18b20_waterproof", supply_min=4.5, supply_max=5.5)   # 5 V 전용 변형
    insts = [I("p1", "controller", "cat:mcu/esp32_devkitc")] + POWER + [ds5]
    plan = wiring.build_plan(insts, {})
    assert {b["adapter"] for b in plan["bindings"]} == {"pullup_4k7", "level_shifter"}
    g = FakeGraph(insts, plan)
    assert not [i for i in wiring.erc(g) if i["rule_id"] == "ERC-LEVEL"]
    shifter = next(n for n in g.by_type("Binding") if n["adapter"] == "level_shifter")
    shifter["adapter"] = "voltage_divider"                              # 양방향 선에 분압 → 안 됨
    assert any(i["rule_id"] == "ERC-LEVEL" for i in wiring.erc(g))
    del g.nodes[shifter["id"]]                                          # 풀업만 남음 → 안 됨
    assert any(i["rule_id"] == "ERC-LEVEL" for i in wiring.erc(g))


# ---------------------------------------------------------------- #7 모터 드라이버 로직 VCC 는 logic_min/max 기준
def test_tb6612_logic_vcc_follows_controller_logic():
    drv = [I("p8", "motor_driver", "cat:driver/tb6612fng_module"), I("p9", "drive_motor", "cat:motor/n20_6v_200", 2)]
    for ctrl, rail in (("cat:mcu/esp32_devkitc", "3V3"), ("cat:mcu/arduino_uno_r3", "5V")):
        insts = [I("p1", "controller", ctrl)] + POWER + drv
        plan = wiring.build_plan(insts, {})
        nets = {n["name"]: n for n in plan["nets"]}
        assert "p8.VCC" in nets[rail]["members"] and "p8.VM" in nets["VBAT"]["members"]
        assert not [i for i in wiring.erc(FakeGraph(insts, plan)) if i["rule_id"] == "ERC-SUPPLY"]


# ---------------------------------------------------------------- #8 보드 출력 → 부품 입력 방향의 논리 레벨
def test_5v_board_tx_into_3v3_uart_input_gets_divider():
    insts = [I("p1", "controller", "cat:mcu/arduino_uno_r3")] + POWER + [I("p7", "comms", "cat:comms/hc05")]
    plan = wiring.build_plan(insts, {})
    rx = next(n for n in plan["nets"] if n["name"] == "p7.RXD")
    assert rx["in_level_v"] == 3.3
    div = [b for b in plan["bindings"] if b["adapter"] == "voltage_divider" and b["b"] == "p7.RXD"]
    assert div and div[0]["adapter_detail"]["from_v"] == 5.0
    g = FakeGraph(insts, plan)
    assert not [i for i in wiring.erc(g) if i["rule_id"] == "ERC-LEVEL"]
    for k in [k for k, n in g.nodes.items() if n["type"] == "Binding"]:
        del g.nodes[k]
    assert any(i["rule_id"] == "ERC-LEVEL" for i in wiring.erc(g))


# ---------------------------------------------------------------- #9 인용문 숫자 읽기
def test_number_in_quote_ranges_and_commas():
    assert datasheet.number_in_quote(5.5, "Supply voltage 2.7-5.5 V")
    assert datasheet.number_in_quote(2.7, "Supply voltage 2.7-5.5 V")
    assert datasheet.number_in_quote(-40, "Operating -40 to 85 °C")
    assert datasheet.number_in_quote(1.5, "Iout = 1,5 A")
    assert datasheet.number_in_quote(1500, "Capacity 1,500 mAh")
    assert not datasheet.number_in_quote(-5.5, "2.7-5.5 V")
    assert not datasheet.number_in_quote(15, "Iout = 1,5 A")
    assert not datasheet.number_in_quote(1.2, "Rev 1.2.3")


# ---------------------------------------------------------------- #10 근거 값이 카탈로그와 다르면 '확인됨' 아님
def test_part_grade_requires_matching_values(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "EVIDENCE_FILE", tmp_path / "evidence.json")
    part = catalog.get("cat:sensor/bme280_3v3")
    src = {"doc_hash": "sha256:" + "a" * 64, "pages": 3}
    for k in catalog.numeric_spec_keys(part):
        catalog.add_evidence({"part_id": part["id"], "spec": k, "value": 999, "unit": "-", "page": 1, "quote": "999",
                              "status": "verified", "source": src})
    assert catalog.part_grade(part) != "datasheet"
    assert {m["spec"] for m in catalog.evidence_mismatches(part)} == set(catalog.numeric_spec_keys(part))
    # 단위가 달라도 값이 같으면 인정 (i_a 0.001 A = 1 mA)
    assert catalog.evidence_matches(part, {"spec": "i_a", "value": 1.0, "unit": "mA"})
    assert not catalog.evidence_matches(part, {"spec": "i_a", "value": 1.0, "unit": "A"})


# ---------------------------------------------------------------- #11 출처별 캐시 허용 시간
def test_offer_freshness_respects_source_cache_hours():
    base = {"url": "https://example.com/x", "checked_on": "2026-11-26", "price_krw": [1, 2], "domestic": True}
    assert any("24시간" in m for m in catalog.offer_freshness({**base, "source": "nexar"}, "2026-11-29"))
    assert catalog.offer_freshness({**base, "source": "manual"}, "2026-11-29") == []
    assert catalog.offer_freshness({**base, "source": "nexar", "checked_on": "2026-11-29"}, "2026-11-29") == []


# ---------------------------------------------------------------- #12·#13 렌더링·핀맵·예약 핀
def test_svg_draws_wires_for_multi_qty_parts():
    g, _o, res = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    assert res["E5"].status == "ok", res["E5"].message
    svg = wiring.render_svg(g)
    sig = [n["name"] for n in g.by_type("Net") if ".SIG" in n["name"] and "#" in n["name"]]
    assert len(sig) == 4
    for name in sig:
        assert f"<title>{name}</title>" in svg


def test_pin_map_skips_stale_nets():
    g, _o, _ = run("장애물을 피하는 로봇카")
    drv = next(p for p in g.by_type("PartInstance") if p["role"] == "motor_driver")
    assert Gate(g).submit(Patch("E3", g.rev).update(drv["id"], qty=1, name=drv["name"] + "*")).ok
    stale_pins = {n["mcu_pin"] for n in g.by_type("Net") if n["cls"] == "signal" and n.get("status") == "stale"
                  and n.get("mcu_pin")}
    used = {pin for d in wiring.pin_map(g).values() for pin in d.values()}
    assert not (stale_pins & used)


def test_erc_flags_reserved_and_unknown_board_pins():
    insts = [I("p1", "controller", "cat:mcu/arduino_uno_r3")] + POWER + [I("p7", "sensor_line", "cat:sensor/tcrt5000_module")]
    g = FakeGraph(insts, wiring.build_plan(insts, {}))
    net = next(n for n in g.by_type("Net") if n["name"] == "p7.DO")
    assert not [i for i in wiring.erc(g) if i["rule_id"].startswith("ERC-PIN")]
    net["mcu_pin"] = "D0"
    assert any(i["rule_id"] == "ERC-PIN-RESERVED" for i in wiring.erc(g))
    net["mcu_pin"] = "D99"
    assert any(i["rule_id"] == "ERC-PIN-UNKNOWN" for i in wiring.erc(g))


# ---------------------------------------------------------------- 설명에서 지정한 제어 보드 (metric="controller" 요구사항)
def _request_board(g, o, cid):
    p = Patch("E1", g.rev)
    p.add_node({"id": "$rq", "type": "Requirement", "text": "제어 보드 지정", "metric": "controller", "target": cid,
                "unit": "part", "tolerance": None, "priority": "must", "verify_by": "inspect", "origin": "brief"})
    assert Gate(g).submit(p).ok
    o.enqueue_all("board requested")
    return o.run()


def _ctrl(g):
    return next(p for p in g.by_type("PartInstance") if p["role"] == "controller")


def test_requested_board_is_used_and_wired():
    for cid in ("cat:mcu/arduino_uno_r3", "cat:mcu/esp32_devkitc"):
        g, o, _ = run("장애물을 피하는 로봇카, 예산 15만원")
        out = {r.engine: r for r in _request_board(g, o, cid)}
        assert _ctrl(g)["catalog_id"] == cid
        spec = next(s for s in g.by_type("PartSpec") if s["role"] == "controller")
        assert {x["catalog_id"] for x in spec["options"]} == {cid}          # 다른 보드 후보로 바꾸지 않음
        assert out["E5"].status == "ok", out["E5"].message


def test_requested_board_kept_when_it_does_not_fit():
    g, o, _ = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    _request_board(g, o, "cat:mcu/arduino_uno_r3")
    o.change(next(p for p in g.by_type("PartInstance") if p["role"] == "servo")["id"], qty=8)   # PWM 8개 > Uno 6개
    assert _ctrl(g)["catalog_id"] == "cat:mcu/arduino_uno_r3"           # Pico·ESP32 로 몰래 바꾸지 않음
    assert any(i["rule_id"] == "E5-PINS" and i["state"] == "open" for i in g.by_type("Issue"))


def test_requested_board_not_in_catalog_needs_review():
    g, o, _ = run("장애물을 피하는 로봇카")
    before = _ctrl(g)["catalog_id"]
    out = [r for r in _request_board(g, o, "cat:mcu/teensy41") if r.engine == "E3"]
    assert out and out[-1].status == "needs_review" and "teensy41" in out[-1].message
    spec = next(s for s in g.by_type("PartSpec") if s["role"] == "controller")
    assert spec["unverified"] is True and "카탈로그에 없습니다" in spec["reason"]
    assert _ctrl(g)["catalog_id"] == before                              # 기존 인스턴스를 다른 보드로 바꾸지 않음
