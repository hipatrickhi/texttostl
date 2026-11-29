"""E5 배선 테스트: 핀 배정, 전원 트리, 어댑터, ERC(관문 등록), 렌더링, E10 용 핀맵."""
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import catalog, wiring


def run(brief, profile=None):
    g = ProjectGraph()
    o = Orchestrator(g)
    res = {}
    for r in o.start(brief, {"today": "2026-11-29", **(profile or {})}):
        res.setdefault(r.engine, r)
    return g, o, res


def nets(g):
    return {n["name"]: n for n in g.by_type("Net")}


def rails(g):
    return {r["name"]: r for r in g.by_type("Rail")}


def inst(g, role):
    return next(p for p in g.by_type("PartInstance") if p["role"] == role)


# ---------------------------------------------------------------- 핀 배정 (순수 함수)
def test_solver_avoids_input_only_strapping_and_adc2():
    brd = wiring.board("cat:mcu/esp32_devkitc")
    demands = [{"key": f"X.o{i}", "need": "dout"} for i in range(6)] + [{"key": "X.a", "need": "ain"}]
    r = wiring.solve_pins(brd, demands, set())
    assert r["ok"] and r["strapping_used"] == []
    info = {p["name"]: p for p in brd["pins"]}
    for k, pin in r["assign"].items():
        assert not info[pin].get("input_only") or k == "X.a"
    assert not info[r["assign"]["X.a"]].get("adc2")      # 와이파이 보드: 아날로그는 ADC1
    assert len(set(r["assign"].values())) == len(demands)  # 핀 중복 없음


def test_solver_reports_shortage():
    brd = wiring.board("cat:mcu/arduino_uno_r3")
    r = wiring.solve_pins(brd, [{"key": f"X.p{i}", "need": "pwm"} for i in range(7)], set())
    assert not r["ok"] and r["needs"] == {"pwm": 7}       # Uno 는 PWM 6개


def test_solver_is_deterministic():
    brd = wiring.board("cat:mcu/rpi_pico")
    d = [{"key": f"X.{i}", "need": n} for i, n in enumerate(["pwm", "din", "ain", "dout", "int"])]
    assert wiring.solve_pins(brd, d, set()) == wiring.solve_pins(brd, d, set())


# ---------------------------------------------------------------- 엔진: 로봇카
def test_robot_car_power_tree_and_nets():
    g, o, res = run("장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지, 20분 동작")
    assert res["E5"].status == "ok", res["E5"].message
    r = rails(g)
    assert {"VBAT", "5V", "3V3"} <= set(r)
    assert r["VBAT"]["protection"]["fuse_a"] and r["VBAT"]["source"] == inst(g, "power_source")["id"]
    for rail in r.values():
        assert rail["i_load"] <= rail["i_max"]
    n = nets(g)
    ctrl = inst(g, "controller")
    assert any(m.startswith(ctrl["id"]) for m in n["GND"]["members"])
    # 모든 전원 부품이 공통 접지에
    grounded = {wiring.base_id(m) for m in n["GND"]["members"]}
    assert inst(g, "motor_driver")["id"] in grounded and inst(g, "power_regulation")["id"] in grounded
    # 모터 2개가 드라이버 출력에
    assert {"M1+", "M1-", "M2+", "M2-"} <= set(n)
    # 전선 색·굵기 정해짐
    assert n["VBAT"]["wire"]["color"] == "red" and n["GND"]["wire"]["color"] == "black"
    assert all("gauge_awg" in x["wire"] for x in n.values())
    real = {"red", "orange", "purple", "pink", "black", "blue", "yellow", "white", "green", "gray", "brown", "cyan", "teal"}
    assert all(x["wire"]["color"] in real for x in n.values())   # 넷 종류 이름이 아니라 실제 색
    # 넷 → 부품 연결 (stale 전파용)
    vbat = n["VBAT"]
    assert (vbat["id"], "connects", inst(g, "motor_driver")["id"]) in g.edges


def test_logic_level_adapter_for_5v_echo_on_3v3_board():
    g, o, _ = run("장애물을 피하는 로봇카")
    o.change(inst(g, "sensor_distance")["id"], catalog_id="cat:sensor/hc_sr04")
    o.change(inst(g, "controller")["id"], catalog_id="cat:mcu/esp32_devkitc")
    echo = next(n for n in g.by_type("Net") if n["name"].endswith(".ECHO"))
    assert echo["level_v"] == 5.0
    div = [b for b in g.by_type("Binding") if b["adapter"] == "voltage_divider"]
    assert div and div[0]["b"].endswith(".ECHO") and div[0]["adapter_detail"]["to_v"] <= 3.4
    assert not [i for i in wiring.erc(g) if i["rule_id"] == "ERC-LEVEL"]


def test_uno_5v_board_needs_no_divider():
    g, o, _ = run("장애물을 피하는 로봇카")
    o.change(inst(g, "sensor_distance")["id"], catalog_id="cat:sensor/hc_sr04")
    o.change(inst(g, "controller")["id"], catalog_id="cat:mcu/arduino_uno_r3")
    assert not [b for b in g.by_type("Binding") if b["adapter"] == "voltage_divider"]


# ---------------------------------------------------------------- ERC 가 관문에서 새 오류를 막는다
def test_gate_blocks_new_electrical_error():
    g, _o, _ = run("장애물을 피하는 로봇카")
    r5 = rails(g)["5V"]
    bad = Patch("E5", g.rev).update(r5["id"], i_max=0.01)      # 5V 레일 한계를 부하보다 낮게
    res = Gate(g).submit(bad)
    assert not res.ok and any(i["rule_id"] == "ERC-RAIL-I" for i in res.issues)


def test_servo_on_logic_rail_is_rejected():
    g, _o, _ = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    n = nets(g)
    servo_pin = next(m for m in n["SERVO"]["members"] if m.endswith(".V+"))
    p = Patch("E5", g.rev).update(n["5V"]["id"], members=n["5V"]["members"] + [servo_pin])
    res = Gate(g).submit(p)
    assert not res.ok and any(i["rule_id"] == "ERC-MOTOR-ON-LOGIC" for i in res.issues)


def test_upstream_change_not_blocked_by_wiring():
    """E3 가 부품을 바꾸면 넷이 stale 이 되어 ERC 에서 빠지므로 상류 패치는 통과한다."""
    g, _o, _ = run("장애물을 피하는 로봇카")
    drv = inst(g, "motor_driver")
    p = Patch("E3", g.rev).update(drv["id"], qty=1, name=drv["name"] + "*")
    assert Gate(g).submit(p).ok
    assert nets(g)["VBAT"]["status"] == "stale"


# ---------------------------------------------------------------- 분야별
def test_robot_arm_servo_rail_separate():
    g, _o, res = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    assert res["E5"].status == "ok", res["E5"].message
    r = rails(g)
    assert "SERVO" in r and r["SERVO"]["nominal_v"] == 6.0
    sig = [n for n in g.by_type("Net") if n.get("mcu_fn") == "pwm" and ".SIG" in n["name"]]
    assert len(sig) == 4


def test_drone_escs_phases_and_big_fuse():
    g, _o, res = run("쿼드콥터 드론 6분 비행, 예산 40만원")
    assert res["E5"].status == "ok", res["E5"].message
    n = nets(g)
    assert sum(1 for k in n if k.startswith("ESC")) == 12      # 4 ESC × 3상
    assert inst(g, "power_protection")["catalog_id"] == "cat:prot/midi_fuse_kit"
    assert rails(g)["VBAT"]["i_load"] <= rails(g)["VBAT"]["i_max"]


def test_flyback_and_onewire_pullup():
    g, o, _ = run("릴레이로 펌프를 켜는 화분 물주기, 온도 측정")
    assert any(b["adapter"] == "flyback_diode" for b in g.by_type("Binding"))
    o.change(inst(g, "sensor_env")["id"], catalog_id="cat:sensor/ds18b20_waterproof")
    assert any(b["adapter"] == "pullup_4k7" for b in g.by_type("Binding"))


def test_blocking_violation_writes_issue_and_change_request(monkeypatch):
    """핀이 모자라면 배선을 쓰지 않고 Issue + E3 변경 요청."""
    g, o, _ = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    servo = inst(g, "servo")
    o.change(inst(g, "controller")["id"], catalog_id="cat:mcu/arduino_uno_r3")
    o.change(servo["id"], qty=8)     # PWM 8개 > Uno 6개
    issues = [i for i in g.by_type("Issue") if i["rule_id"] == "E5-PINS" and i["state"] == "open"]
    assert issues and issues[0]["grade"] == "major"
    assert any(cr["frm"] == "E5" and cr["to"] == "E3" for cr in g.by_type("ChangeRequest"))


# ---------------------------------------------------------------- 출력
def test_pin_map_and_renders():
    g, _o, _ = run("장애물을 피하는 로봇카")
    pm = wiring.pin_map(g)
    drv = inst(g, "motor_driver")
    assert drv["id"] in pm and all(pin for pin in pm[drv["id"]].values())
    table = wiring.render_table(g)
    assert "| VBAT |" in table and "red" in table
    svg = wiring.render_svg(g)
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")


def test_e5_rerun_idempotent():
    g, o, _ = run("장애물을 피하는 로봇카")
    rev = g.rev
    o.enqueue_all("again")
    o.run()
    assert g.rev == rev
