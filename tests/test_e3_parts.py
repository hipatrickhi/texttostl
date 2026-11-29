"""조사 보고서 반영분(E1·E2) + E3 부품 추천 테스트."""
import pytest

from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e1_requirements import AI_SCHEMA, parse_brief, verify_ai_item
from hwcopilot.engines.e2_architecture import pick_compute_tier
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import catalog, compat, sizing, units

TODAY = {"today": "2026-11-29"}


class FakeLLM:
    """정해진 JSON 을 돌려주는 가짜 AI (API 호출 없음)."""

    def __init__(self, reply):
        self.reply = reply

    def available(self):
        return True

    def json(self, *, log=None, **kw):
        if log is not None:
            log.append({"engine": kw.get("engine"), "prompt": kw.get("prompt")})
        return self.reply


def run(brief, llm=None, profile=None):
    g = ProjectGraph()
    o = Orchestrator(g, llm) if llm else Orchestrator(g)
    results = o.start(brief, {**TODAY, **(profile or {})})
    return g, o, {r.engine: r for r in results}


def reqs(g):
    return {r["metric"]: r for r in g.by_type("Requirement")}


def inst(g, role):
    return next(p for p in g.by_type("PartInstance") if p["role"] == role)


def spec(g, role):
    return next(s for s in g.by_type("PartSpec") if s["role"] == role)


# ======================================================== E1 (보고서 반영)
def test_units_via_pint():
    assert units.to_base("speed", 3.6, "km/h") == pytest.approx(1.0)
    assert units.to_base("reach", 25, "cm") == pytest.approx(250)
    assert units.to_base("runtime", 1.5, "시간") == pytest.approx(90)
    with pytest.raises(ValueError):
        units.to_base("speed", 3, "kg")
    assert parse_brief("반경 25cm, 2시간 동안 작동")["reach"] == pytest.approx(250)


def test_ai_schema_has_no_union_types():
    def walk(x):
        if isinstance(x, dict):
            assert not isinstance(x.get("type"), list), x
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(AI_SCHEMA)


def test_ai_value_needs_real_quote():
    brief = "로봇카를 시속 7.2 km/h 로 달리게 하고 싶어요"
    assert verify_ai_item({"metric": "speed", "value": 7.2, "unit": "km/h", "quote": "시속 7.2 km/h"}, brief) is None
    assert verify_ai_item({"metric": "speed", "value": 9, "unit": "km/h", "quote": "시속 9 km/h"}, brief)
    assert verify_ai_item({"metric": "speed", "value": 9, "unit": "km/h", "quote": "시속 7.2 km/h"}, brief)


def test_ai_extraction_is_checked_and_logged():
    brief = "무게 800그램짜리 로봇카, 40분 정도 달리면 좋겠다"
    fake = FakeLLM({"values": [
        {"metric": "mass", "value": 800, "unit": "g", "quote": "무게 800그램"},          # 맞음
        {"metric": "speed", "value": 2, "unit": "m/s", "quote": "초속 2 m/s"},           # 원문에 없음 (지어냄)
    ], "extra_requirements": []})
    g, _o, res = run(brief, fake)
    r = reqs(g)
    assert r["mass"]["target"] == pytest.approx(0.8) and r["mass"]["origin"] == "ai_extracted"
    assert r["mass"]["verified"] == "ai_estimate"
    assert r["speed"]["origin"] == "domain_default"  # 지어낸 값은 버림
    rej = next(a for a in g.by_type("Assumption") if a["key"] == "ai_rejected")
    assert rej["value"][0]["metric"] == "speed" and "인용" in rej["value"][0]["reason"]
    assert g.ai_log and g.ai_log[0]["engine"] == "E1"  # AI 사용 기록
    assert "버림" in res["E1"].message


def test_tight_deadline_forces_domestic_sourcing():
    g, _o, _ = run("로봇카 2026-12-20까지")   # 21일: 국내 2+10 OK, 해외 14+10 부족
    assert reqs(g)["sourcing"]["target"] == "domestic_only"
    g2, _o, _ = run("로봇카 2027-03-01까지")
    assert reqs(g2)["sourcing"]["target"] == "any"


# ======================================================== E2 (보고서 반영)
def test_compute_tier_from_fps():
    assert pick_compute_tier(0.03)["tier"] == "esp32_s3"         # 33초에 1장이면 S3 (느린 쪽 26초) 도 됨
    assert pick_compute_tier(0.1)["tier"] == "esp32_p4"          # 10초에 1장: S3 느린 쪽 26초라 안 됨
    assert pick_compute_tier(1.0)["tier"] == "raspberry_pi_5"
    assert pick_compute_tier(30)["tier"] == "jetson_orin_nano_super"
    assert pick_compute_tier(1000)["feasible"] is False


def test_vision_block_has_tier_and_license_note():
    g, _o, _ = run("카메라로 사물을 인식하는 장치, 5 fps")
    vc = next(b for b in g.by_type("FunctionBlock") if b["role"] == "vision_compute")
    assert vc["spec"]["tier"] == "raspberry_pi_5" and vc["spec"]["required_fps"] == 5
    assert "AGPL" in vc["spec"]["license_note"]
    assert reqs(g)["inference_fps"]["target"] == 5


def test_inductive_load_gets_driver_with_flyback():
    g, _o, _ = run("릴레이로 펌프를 켜는 장치")
    ld = next(b for b in g.by_type("FunctionBlock") if b["role"] == "load_driver")
    assert ld["added_by_rule"] == "CMP-008" and ld["spec"]["flyback_diode"] is True


# ======================================================== E3 서비스
def test_drive_sizing_formula():
    d = sizing.drive_requirements(1.2, 0.3, 5, 2)["value"]
    assert d["torque_kgcm_min"] == pytest.approx(0.6555, abs=1e-3)
    assert d["no_load_rpm_min"] == pytest.approx(125.92, abs=0.1)


def test_catalog_closed_world_and_domestic_filter():
    assert catalog.search("drive_motor")
    assert catalog.search("time_machine") == []
    assert catalog.search("thruster") and catalog.search("thruster", domestic_only=True) == []


def test_compat_catches_overvoltage_and_i2c_conflict():
    P = catalog.get
    sel = {"power_source": {"part": P("cat:batt/li18650_2s_bms"), "qty": 1},
           "drive_motor": {"part": P("cat:motor/tt_1_48"), "qty": 2},
           "motor_driver": {"part": P("cat:driver/tb6612fng_module"), "qty": 1}}
    rules = {i["rule"] for i in compat.evaluate(sel, {})["issues"]}
    assert "CMP-MOT-OV" in rules  # 8.4 V - 0.5 V > 6 V 모터
    fixed = {"sensor_pressure": {"part": P("cat:sensor/ms5837_30ba"), "qty": 2}}  # 같은 고정 주소 2개
    assert "CMP-I2C-ADDR" in {i["rule"] for i in compat.evaluate(fixed, {})["issues"]}


def test_compat_logic_level_and_gate_threshold():
    P = catalog.get
    sel = {"controller": {"part": P("cat:mcu/esp32_devkitc"), "qty": 1},
           "sensor_distance": {"part": P("cat:sensor/hc_sr04"), "qty": 1},
           "load_driver": {"part": P("cat:loaddrv/irf520_module"), "qty": 1}}
    rules = {i["rule"]: i["severity"] for i in compat.evaluate(sel, {})["issues"]}
    assert rules["CMP-LVL"] == "warning"       # HC-SR04 5 V 에코 → 3.3 V 보드
    assert rules["CMP-LD-GATE"] == "error"     # IRF520 은 3.3 V 로 안 켜짐


# ======================================================== E3 엔진
def test_robot_car_picks_compatible_set():
    g, o, res = run("장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지, 20분 동작")
    assert res["E3"].status == "ok"
    for role in ("controller", "drive_motor", "motor_driver", "power_source", "power_regulation",
                 "power_protection", "sensor_distance", "chassis"):
        assert inst(g, role)
    s = spec(g, "drive_motor")
    assert [x["tier"] for x in s["options"]] == ["recommended", "budget", "performance"]
    assert s["margins"]["drive_torque"] >= 1 and s["margins"]["drive_rpm"] >= 1
    assert not [i for i in s["compat"] if i["severity"] == "error"]
    assert all(x["domestic"] for x in s["options"])      # 국내 재고만 (마감 21일)
    assert all(x["url"] is None for x in s["options"])   # 확인 안 된 링크는 만들지 않음
    bom = o.bom()
    assert bom["total_krw"][1] <= 150000
    # 사이징·배터리 계산이 결정 기록에 남고 관문이 재검증했다
    fns = {c["fn"] for d in g.by_type("Decision") if d["by"] == "E3" for c in d["calcs"]}
    assert {"calc.drive_requirements", "calc.motor_at_voltage", "calc.battery_requirements"} <= fns


def test_part_instance_is_snapshot_and_estimate():
    g, _o, _ = run("로봇카")
    m = inst(g, "drive_motor")
    assert m["snapshot"]["id"] == m["catalog_id"] and "offers" not in m["snapshot"]
    assert m["verified"] == "ai_estimate"   # 데이터시트 근거 없는 견본 값
    blk = next(b for b in g.by_type("FunctionBlock") if b["role"] == "drive_motor")
    assert (m["id"], "implements", blk["id"]) in g.edges


def test_robot_arm_servo_torque_and_separate_rail():
    g, _o, res = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    assert res["E3"].status == "ok"
    servo = inst(g, "servo")
    assert servo["qty"] == 4 and servo["catalog_id"] != "cat:servo/sg90"   # SG90 은 토크 부족
    assert spec(g, "servo")["margins"]["servo_torque"] >= 1
    assert inst(g, "servo_power")
    frame = spec(g, "frame")
    assert frame["make"] == "E6"
    assert any(cr["to"] == "E6" for cr in g.by_type("ChangeRequest"))


def test_drone_thrust_and_battery_current():
    g, _o, res = run("쿼드콥터 드론 6분 비행, 예산 40만원")
    assert res["E3"].status == "ok"
    assert spec(g, "bldc_motor")["margins"]["thrust"] >= 1
    assert spec(g, "power_source")["margins"]["battery_current"] >= 1


def test_underwater_domestic_only_flags_human_review():
    g, o, _ = run("수심 3 m 수중 드론, 2026-12-31까지")   # 해외 조달 불가 → T200 제외
    th = spec(g, "thruster")
    assert th["unverified"] is True and "국내" in th["reason"]
    assert th["block"] in o.bom()["needs_review"]


def test_unknown_part_is_not_invented():
    g, _o, _ = run("릴레이로 펌프를 켜는 화분 물주기")
    pump = spec(g, "inductive_load")
    assert pump["options"] == [] and pump["unverified"] is True
    assert not [p for p in g.by_type("PartInstance") if p["role"] == "inductive_load"]
    assert inst(g, "load_driver")["catalog_id"] == "cat:loaddrv/aod4184_module"  # IRF520 은 게이트 전압 부족


def test_user_locked_part_is_kept():
    g, o, _ = run("로봇카")
    pid = inst(g, "controller")["id"]
    o.change(pid, catalog_id="cat:mcu/arduino_uno_r3")
    assert inst(g, "controller")["catalog_id"] == "cat:mcu/arduino_uno_r3"
    assert spec(g, "controller")["options"][0]["catalog_id"] == "cat:mcu/arduino_uno_r3"


def test_e3_rerun_idempotent():
    g, o, _ = run("로봇카, 예산 10만원")
    rev = g.rev
    o.enqueue_all("again")
    o.run()
    assert g.rev == rev
