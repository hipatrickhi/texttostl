"""E11 한계·오차 분석 테스트: GUM 계산기, 판정 규칙, 보완 실험 계획, 추정 전파."""
import math

import pytest

from hwcopilot.engines import e13_verify
from hwcopilot.engines.base import Task
from hwcopilot.engines.e11_analysis import AnalysisEngine
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.graph import Patch, ProjectGraph
from hwcopilot.services import uncertainty as unc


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


def req(metric, target, unit, tol=None, verified="rule"):
    n = {"type": "Requirement", "text": metric, "metric": metric, "target": target, "unit": unit,
         "priority": "must", "verified": verified}
    if tol is not None:
        n["tolerance"] = tol
    return n


def run(g):
    r = AnalysisEngine(g).run(Task("recheck"))
    assert r.status == "ok", r.message
    return r


def budget(g, quantity):
    return next(b for b in g.by_type("UncertaintyBudget") if b["quantity"] == quantity)


# ---------------------------------------------------------------- 계산기
def test_calculators():
    assert math.isclose(unc.u_type_b(0.2, "rect")["value"], 0.2 / math.sqrt(3))
    a = unc.u_type_a([1.0, 2.0, 3.0])
    assert a["mean"] == 2.0 and math.isclose(a["s"], 1.0) and math.isclose(a["value"], 1 / math.sqrt(3))
    assert math.isclose(unc.rel_u_power([{"x": 2.0, "u": 0.01, "p": 1}, {"x": 2.0, "u": 0.02, "p": -1}])["value"],
                        math.sqrt(0.005 ** 2 + 0.01 ** 2))
    assert unc.diff_significant(1.0, 0.01, 1.1, 0.01)["value"] is True
    assert unc.diff_significant(1.0, 0.05, 1.1, 0.05)["value"] is False
    assert unc.repetitions_needed(0.1, 0.02, 0.0)["value"] == 25
    assert unc.repetitions_needed(0.1, 0.02, 0.03)["value"] is None      # 도구 오차가 목표보다 큼


# ---------------------------------------------------------------- 요구사항 확인 가능성
def test_stopwatch_cannot_verify_speed_and_mitigations_fix_it():
    g = ProjectGraph()
    submit(g, "E1", req("speed", 1.0, "m/s", tol=0.1))
    r = run(g)
    b = budget(g, "speed")
    assert b["verdict"]["can_verify"] is False and b["U"] > 0.1
    assert b["verified"] == "calculated"          # 요구사항이 규칙값이고 도구 표만 썼다
    kinds = {m["kind"]: m for m in g.by_type("MitigationPlan")}
    assert kinds["better_instrument"]["meets_tolerance"] is True
    assert kinds["longer_span"]["meets_tolerance"] is True
    assert "test_plan" in kinds and kinds["test_plan"]["conditions"][0] == "평지"
    assert any(l["kind"] == "cannot_verify" for l in g.by_type("Limitation"))
    assert any("허용오차" in q for q in b["questions"])
    assert (b["id"], "verifies", "REQ-001") in g.edges
    assert "판정 불가 1" in r.message


def test_wide_tolerance_can_verify():
    g = ProjectGraph()
    submit(g, "E1", req("runtime", 30, "min", tol=5))
    run(g)
    assert budget(g, "runtime")["verdict"]["can_verify"] is True
    assert not [l for l in g.by_type("Limitation") if l["kind"] == "cannot_verify"]


def test_missing_tolerance_is_a_limitation():
    g = ProjectGraph()
    submit(g, "E1", req("mass", 1.2, "kg"))
    run(g)
    assert any(l["kind"] == "no_tolerance" for l in g.by_type("Limitation"))


# ---------------------------------------------------------------- 센서 + 추정 전파
def depth_project(verified="ai_estimate"):
    g = ProjectGraph()
    submit(g, "E1", req("depth", 3.0, "m", tol=0.5))
    submit(g, "E3", {"type": "PartInstance", "block": "BLK-001", "qty": 1, "role": "sensor_pressure",
                     "catalog_id": "cat:sensor/ms5837_30ba", "name": "MS5837", "verified": verified})
    return g


def test_sensor_estimate_propagates_and_calibration_helps():
    g = depth_project()
    run(g)
    b = budget(g, "depth")
    assert b["sensor"] == "PRT-001" and b["verified"] == "ai_estimate"       # 센서 정확도가 추정 -> 결과도 추정
    assert b["verdict"]["can_verify"] is False                                # 영점 보정 전 오프셋 포함
    cal = next(m for m in g.by_type("MitigationPlan") if m["kind"] == "calibration")
    assert cal["meets_tolerance"] is True and cal["expected_U"] < b["U"]
    assert any(l["kind"] == "estimate_spec" for l in g.by_type("Limitation"))
    assert (b["id"], "verifies", "PRT-001") in g.edges


def test_calibrated_results_drop_offset_component():
    g = depth_project()
    submit(g, "E10", {"type": "Test", "target": "REQ-001", "procedure": "수조", "expected": "3 m",
                      "result": {"quantity": "depth", "unit": "m", "condition": "목표 깊이",
                                 "values": [2.98, 3.01, 3.00, 2.99, 3.02], "calibrated": ["zero_calibration"]}})
    run(g)
    b = budget(g, "depth")
    assert b["verdict"]["can_verify"] is True
    assert not any(c.get("cancel_by") for c in b["components"])
    assert b["measured"][0]["n"] == 5 and b["measured"][0]["tests"] == ["TST-001"]


# ---------------------------------------------------------------- 시험 결과 비교
def speed_tests(g, a, b):
    submit(g, "E10", {"type": "Test", "target": "REQ-001", "procedure": "2 m 주행", "expected": "1 m/s",
                      "result": [{"quantity": "speed", "unit": "m/s", "condition": "평지", "values": a},
                                 {"quantity": "speed", "unit": "m/s", "condition": "경사", "values": b}]})


def test_difference_inside_uncertainty_is_not_significant():
    g = ProjectGraph()
    submit(g, "E1", req("speed", 1.0, "m/s", tol=0.1))
    speed_tests(g, [0.92, 0.95, 0.90], [0.88, 0.90, 0.87])
    run(g)
    b = budget(g, "speed")
    assert b["comparisons"][0]["significant"] is False
    assert any(l["kind"] == "not_significant" for l in g.by_type("Limitation"))
    assert any(l["kind"] == "few_repetitions" for l in g.by_type("Limitation"))
    assert any("차이가 불확도 안" in q for q in b["questions"])


def test_large_difference_is_significant():
    g = ProjectGraph()
    submit(g, "E1", req("speed", 1.0, "m/s", tol=0.1))
    speed_tests(g, [1.00, 1.01, 0.99, 1.00, 1.00], [0.50, 0.51, 0.49, 0.50, 0.50])
    run(g)
    c = budget(g, "speed")["comparisons"][0]
    assert c["significant"] is True and c["diff"] > c["limit"]
    assert not any(l["kind"] == "few_repetitions" for l in g.by_type("Limitation"))


def test_test_quantity_without_instrument():
    g = ProjectGraph()
    submit(g, "E10", {"type": "Test", "target": "x", "procedure": "p", "expected": "e",
                      "result": {"quantity": "brightness", "unit": "lux", "condition": "a", "values": [10, 11, 12]}})
    run(g)
    assert budget(g, "brightness")["method"] == "측정 도구 정보 없음"
    assert any(l["kind"] == "no_type_b" for l in g.by_type("Limitation"))


# ---------------------------------------------------------------- E10 시험 측정량
def e10_test(g, result):
    submit(g, "E10", {"type": "Test", "target": "PRT-001", "procedure": "p", "expected": "e", "result": result})


def test_temperature_in_c_is_degrees_not_coulomb():
    g = ProjectGraph()
    submit(g, "E3", {"type": "PartInstance", "block": "BLK-001", "qty": 1, "role": "sensor_temp",
                     "catalog_id": "cat:sensor/ds18b20_waterproof", "name": "DS18B20", "verified": "ai_estimate"})
    e10_test(g, {"quantity": "temperature", "unit": "C", "condition": "실온", "values": [23.5, 23.6, 23.4, 23.5, 23.5]})
    run(g)
    b = budget(g, "temperature")
    assert b["unit"] == "degC" and b["measured"][0]["mean"] == 23.5
    assert not any(l["kind"] == "unit_mismatch" for l in g.by_type("Limitation"))


def test_voltage_and_inference_time_use_instruments():
    g = ProjectGraph()
    e10_test(g, [{"quantity": "voltage_v", "unit": "V", "condition": "5V 레일", "values": [5.02, 5.01, 5.03, 5.02, 5.02]},
                 {"quantity": "inference_time", "unit": "ms", "condition": "밝음", "values": [810, 812, 805, 820, 815]}])
    run(g)
    v, t = budget(g, "voltage_v"), budget(g, "inference_time")
    assert "멀티미터" in v["method"] and v["components"] and v["measured"][0]["u_b"] > 0
    assert "millis" in t["method"] and t["unit"] == "ms"
    assert not any(l["kind"] == "no_type_b" for l in g.by_type("Limitation"))


def test_accuracy_binomial_needs_sample_count():
    g = ProjectGraph()
    e10_test(g, [{"quantity": "accuracy", "unit": "percent", "condition": "밝음", "values": [90.0], "n_samples": 100},
                 {"quantity": "accuracy", "unit": "percent", "condition": "어두움", "values": [70.0]}])
    run(g)
    b = budget(g, "accuracy")
    rows = {m["condition"]: m for m in b["measured"]}
    assert rows["밝음"]["u_b"] == pytest.approx(3.0)            # √(0.9·0.1/100)·100
    assert rows["어두움"]["u_b"] == 0
    assert any(l["kind"] == "no_type_b" and "n_samples" in l["text"] for l in g.by_type("Limitation"))


def test_bad_unit_is_reported_not_crash():
    g = ProjectGraph()
    submit(g, "E1", req("speed", 1.0, "m/s", tol=0.1))
    e10_test(g, {"quantity": "speed", "unit": "kg", "condition": "평지", "values": [1, 2, 3]})
    run(g)
    assert any(l["kind"] == "unit_mismatch" for l in g.by_type("Limitation"))


# ---------------------------------------------------------------- 재실행·정리
def test_rerun_idempotent_and_obsolete_removed():
    g = depth_project()
    run(g)
    rev = g.rev
    r = run(g)
    assert g.rev == rev and r.revs == []
    # 센서를 빼면 센서 관련 한계(추정 표시)가 사라지고, 예산은 줄자 방법으로 바뀐다
    Gate(g).submit(Patch("E3", g.rev).remove_node("PRT-001"))
    run(g)
    b = budget(g, "depth")
    assert b["sensor"] is None and "줄자" in b["method"]
    assert not any(l["kind"] == "estimate_spec" for l in g.by_type("Limitation"))


def test_no_measurements_is_ok():
    r = run(ProjectGraph())
    assert "분석할 측정량 없음" in r.message
