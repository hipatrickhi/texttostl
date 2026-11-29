"""services/wokwi.diagram 테스트: E5 배선 → Wokwi 회로."""
import json

from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import wokwi


def run(brief):
    g = ProjectGraph()
    o = Orchestrator(g)
    o.start(brief, {"today": "2026-11-29"})
    return g, o


def inst(g, role):
    return next(p for p in g.by_type("PartInstance") if p["role"] == role)


def test_full_robot_car_is_not_supported_and_says_why():
    g, _o = run("장애물을 피하는 로봇카")
    ctrl = inst(g, "controller")
    d = wokwi.diagram(g, ctrl["catalog_id"])
    assert d["supported"] is False
    names = {u["catalog_id"] for u in d["unsupported"]}
    assert inst(g, "motor_driver")["catalog_id"] in names     # 모터 드라이버는 Wokwi 에 없음
    assert any("시뮬레이션할 수 없습니다" in n for n in d["notes"])
    assert not any(u["catalog_id"].startswith("cat:batt") for u in d["unsupported"])   # 전원부는 빼는 것이지 미지원이 아님


def test_single_sensor_step_with_divider_on_esp32():
    g, o = run("장애물을 피하는 로봇카")
    o.change(inst(g, "sensor_distance")["id"], catalog_id="cat:sensor/hc_sr04")
    o.change(inst(g, "controller")["id"], catalog_id="cat:mcu/esp32_devkitc")
    ctrl, us = inst(g, "controller"), inst(g, "sensor_distance")
    d = wokwi.diagram(g, ctrl["catalog_id"], test_ref=us["id"])
    assert d["supported"] is True and d["unsupported"] == []
    dj = json.loads(d["files"]["diagram.json"])
    types = [p["type"] for p in dj["parts"]]
    assert "board-esp32-devkit-c-v4" in types and "wokwi-hc-sr04" in types
    assert types.count("wokwi-resistor") == 2                   # ECHO 분압 1k/2k
    flat = [c[0] for c in dj["connections"]] + [c[1] for c in dj["connections"]]
    wid = us["id"].lower().replace("-", "_")
    assert f"{wid}:VCC" in flat and f"{wid}:TRIG" in flat
    # ECHO 는 보드 핀에 바로 가지 않고 저항을 거친다
    echo_links = [c for c in dj["connections"] if f"{wid}:ECHO" in c[:2]]
    assert all(not (x.startswith("mcu:")) for c in echo_links for x in c[:2] if x != f"{wid}:ECHO")
    assert "firmware" in d["files"]["wokwi.toml"]


def test_servo_arm_single_servo_supported_on_pico():
    g, _o = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    ctrl, servo = inst(g, "controller"), inst(g, "servo")
    d = wokwi.diagram(g, ctrl["catalog_id"], test_ref=[servo["id"]])
    assert d["supported"] is True
    dj = json.loads(d["files"]["diagram.json"])
    assert sum(p["type"] == "wokwi-servo" for p in dj["parts"]) == servo["qty"]
    assert any("서보" in n for n in d["notes"])                 # 실제로는 별도 전원이라는 안내


def test_unknown_board():
    g, _o = run("장애물을 피하는 로봇카")
    d = wokwi.diagram(g, "cat:mcu/unknown")
    assert d["supported"] is False and d["files"] == {}
