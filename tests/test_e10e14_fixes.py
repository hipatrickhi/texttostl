"""E10·E11·E12·E14 버그 수정 회귀 테스트 (단위 변환 판정, 직렬 로그 반복 세기, 상용 전원 키워드, 반올림 비교,
단위 오류 처리, pins.h 검사, Welch–Satterthwaite k, 연구일지 개인정보 가림, 오탐·키워드·퓨즈·UART 버스)."""
import math

import pytest

from hwcopilot.engines import e13_verify
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import docs, ml_guide, safety
from hwcopilot.services import firmware as fw
from hwcopilot.services import uncertainty as unc
from hwcopilot.services.fw_check import extra_checks

UNO = "cat:mcu/arduino_uno_r3"
PICO = "cat:mcu/rpi_pico"


@pytest.fixture(autouse=True)
def _no_foreign_rules():
    saved = dict(e13_verify._RULES)
    e13_verify._RULES.clear()
    yield
    e13_verify._RULES.update(saved)


def submit(g, actor, *nodes):
    p = Patch(actor, g.rev)
    for n in nodes:
        p.add_node(n)
    r = Gate(g).submit(p)
    assert r.ok, r.errors_text()
    return r


def part(catalog_id, role):
    return {"type": "PartInstance", "block": "BLK-001", "qty": 1, "role": role, "catalog_id": catalog_id,
            "name": role, "verified": "rule"}


def _test_node(result):
    return {"type": "Test", "target": "x", "procedure": "p", "expected": "e", "result": result}


# ---------------------------------------------------------------- #1 허용오차 단위
def test_tolerance_is_converted_to_sensor_unit():
    g = ProjectGraph()
    submit(g, "E1", {"type": "Requirement", "text": "깊이", "metric": "depth", "target": 50, "unit": "cm",
                     "tolerance": 10, "priority": "must", "verified": "rule"})
    submit(g, "E3", part("cat:sensor/ms5837_30ba", "sensor_pressure"))
    b = unc.analyze(g)[0]
    assert b["unit"] == "m" and b["U"] > 0.1
    assert b["verdict"]["can_verify"] is False                 # 예전: U(m) ≤ 10(cm) 로 잘못 통과
    assert math.isclose(b["verdict"]["tolerance"], 0.1)


def test_tolerance_temperature_converts_difference_only():
    assert math.isclose(unc._tol_in(1.0, "degC", "K"), 1.0)
    assert math.isclose(unc._tol_in(10, "cm", "m"), 0.1)


# ---------------------------------------------------------------- #2 직렬 로그 반복
def test_judge_log_does_not_count_reprinted_report():
    q = {"name": "distance", "unit": "cm"}
    one_run = "# hwcopilot test distance start\n" + "TEST distance RANGE 31.2 cm\n" * 5
    assert fw.judge_log(["TEST distance RANGE"], one_run, q)["values"] == [31.2]
    no_header = "TEST distance RANGE 31.2 cm\n" * 4                 # Pico 처럼 머리 줄을 놓친 경우
    assert fw.judge_log(["TEST distance RANGE"], no_header, q)["values"] == [31.2]
    two_runs = one_run + "# hwcopilot test distance start\nTEST distance RANGE 31.5 cm\nTEST distance RANGE 31.5 cm\n"
    assert fw.judge_log(["TEST distance RANGE"], two_runs, q)["values"] == [31.2, 31.5]


# ---------------------------------------------------------------- #3 상용 전원 키워드
@pytest.mark.parametrize("text", ["220볼트 콘센트 전원으로 동작하는 스마트 화분", "가정용 교류 전원으로 켜는 히터 제어기",
                                  "220 볼트 램프", "AC 전원 직결 선풍기"])
def test_mains_korean_wording_is_blocked(text):
    g = ProjectGraph()
    submit(g, "E0", {"type": "Brief", "text": text})
    assert ("mains_voltage", "block") in [(f["hazard"], f["level"]) for f in safety.identify(g)]


# ---------------------------------------------------------------- #4 반올림 전 평균으로 비교
def test_comparison_uses_unrounded_means():
    g = ProjectGraph()
    submit(g, "E10", _test_node([
        {"quantity": "inference_time", "unit": "ms", "condition": "A", "values": [1233.49, 1234.49, 1235.49, 1234.49]},
        {"quantity": "inference_time", "unit": "ms", "condition": "B", "values": [1234.5, 1235.5, 1236.5, 1235.5]}]))
    c = unc.analyze(g)[0]["comparisons"][0]
    assert math.isclose(c["diff"], 1.01, rel_tol=1e-3)         # 예전: 1234 vs 1236 → 2.0
    assert c["significant"] is False


# ---------------------------------------------------------------- #5 못 바꾸는 단위
def test_unconvertible_unit_on_sensor_quantity_does_not_crash():
    g = ProjectGraph()
    submit(g, "E3", part("cat:sensor/vl53l0x_qwiic", "sensor_distance"))
    submit(g, "E10", _test_node({"quantity": "distance", "unit": "cmm", "condition": "a", "values": [30, 31, 32]}))
    b = next(b for b in unc.analyze(g) if b["quantity"] == "distance")
    assert any(l["kind"] == "unit_mismatch" for l in b["limitations"])


# ---------------------------------------------------------------- #6 앱 pins.h 검사
def test_pins_h_names_without_pin_prefix_are_checked():
    ph = ("#pragma once\n#define SENSOR_DISTANCE_TRIG 0   // a\n#define SENSOR_DISTANCE_ECHO 0   // b\n"
          "#define FOO_BAR 99\n#define BAD_ONE None\n")
    p = extra_checks("void setup() {}\n", UNO, [], pins_h=ph)
    assert any("D0·D1" in x for x in p)
    assert any("FOO_BAR = 99" in x for x in p)
    assert any("SENSOR_DISTANCE_ECHO, SENSOR_DISTANCE_TRIG" in x for x in p)
    assert any("BAD_ONE" in x for x in p)
    assert extra_checks("#define SPEED 180\n", UNO, [], pins_h="#define LED_SIG 13\n") == []   # 앱 상수는 핀 아님


# ---------------------------------------------------------------- #7 Welch–Satterthwaite
def test_k_t95_table_and_nu_eff():
    assert unc.k_t95(None)["value"] == 2.0 and unc.k_t95(500)["value"] == 2.0
    assert unc.k_t95(2)["value"] == 4.53 and unc.k_t95(2.7)["value"] == 4.53    # 아래 정수로 내림 (보수적)
    assert unc.k_t95(0.4)["value"] == 13.97
    assert unc.nu_eff([0.1, 0.1], [1, 1])["value"] == pytest.approx(2.0)
    assert unc.nu_eff([0.1, 0.2], [None, None])["value"] is None               # B형뿐이면 무한


def test_few_repetitions_use_larger_k():
    g = ProjectGraph()
    submit(g, "E10", _test_node([
        {"quantity": "brightness", "unit": "lux", "condition": "a", "values": [1.0, 1.2]},
        {"quantity": "brightness", "unit": "lux", "condition": "b", "values": [1.5, 1.7]}]))
    c = unc.analyze(g)[0]["comparisons"][0]
    assert c["nu_eff"] == pytest.approx(2.0) and c["k"] == 4.53
    assert c["significant"] is False                              # 예전: k=2 → 0.5 > 0.283 '유의'


def test_many_repetitions_keep_k_2():
    g = ProjectGraph()
    a = [1.0 + 0.01 * (i % 3) for i in range(200)]
    submit(g, "E10", _test_node([{"quantity": "brightness", "unit": "lux", "condition": "a", "values": a},
                                  {"quantity": "brightness", "unit": "lux", "condition": "b", "values": [x + 1 for x in a]}]))
    c = unc.analyze(g)[0]["comparisons"][0]
    assert c["k"] == 2.0 and c["significant"] is True


# ---------------------------------------------------------------- #8 연구일지 개인정보
def test_research_log_redacts_contact_info():
    g = ProjectGraph()
    submit(g, "user", {"type": "Brief", "text": "010-1234-5678 a@b.com 로봇카"})
    log = docs.research_log(g)
    assert "010-1234-5678" not in log and "a@b.com" not in log


# ---------------------------------------------------------------- #9 작은 것들
def test_grip_is_not_vertebrate_research():
    g = ProjectGraph()
    submit(g, "E0", {"type": "Brief", "text": "물건을 손으로 쥐는 로봇 그리퍼"})
    assert "vertebrate_animals" not in [f["hazard"] for f in safety.identify(g)]
    g2 = ProjectGraph()
    submit(g2, "E0", {"type": "Brief", "text": "실험용 쥐의 행동을 관찰하는 장치"})
    assert "vertebrate_animals" in [f["hazard"] for f in safety.identify(g2)]


def test_counting_people_is_detection():
    assert ml_guide._wanted_task(["카메라로 사람 수를 세는 장치"])[0] == "detection"


def test_fuse_check_needs_a_real_fuse():
    needs = ["fuse", "퓨즈", "polyfuse", "ptc"]
    assert safety._has_protection({"fuse_a": None, "part": "PRT-003"}, needs) is False
    assert safety._has_protection({"fuse_a": 5, "part": "PRT-003"}, needs) is True
    assert safety._has_protection(None, needs) is False


def test_i2c_scan_template_emits_pass():
    assert "PASS" in fw.part_tests()["templates"]["i2c_scan"]["emits"]
    assert "{{TEST}} PASS" in fw.template("i2c_scan")


def _uart_spec(tx_pin, rx_pin):
    nets = [{"id": "NET-001", "cls": "signal", "mcu_pin": tx_pin, "mcu_fn": "uart_tx", "protocol": "uart",
             "members": [f"PRT-001.{tx_pin}", "PRT-002.RXD"]},
            {"id": "NET-002", "cls": "signal", "mcu_pin": rx_pin, "mcu_fn": "uart_rx", "protocol": "uart",
             "members": [f"PRT-001.{rx_pin}", "PRT-002.TXD"]}]
    spec = {"template": "uart_probe", "ref": "PRT-002", "params": {}, "ok": "PASS", "board_id": PICO}
    fw._resolve(spec, {"id": "PRT-002"}, {"id": "PRT-001", "catalog_id": PICO}, nets, {}, fw.board_profile(PICO))
    return spec


def test_pico_uart_on_non_uart_pin_is_reported():
    ok = _uart_spec("GP0", "GP1")
    assert ok["problems"] == [] and "#define DEV Serial1" in ok["subs"]["UART_DECL"]
    bad = _uart_spec("GP2", "GP3")
    assert bad["problems"] and "UART TX" in bad["problems"][0]
    assert bad["subs"]["UART_DECL"].strip() != "#define DEV"
