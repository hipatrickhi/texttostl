"""E10 펌웨어 테스트: E9 단계 → 시험·코드, E5 핀 주입, 빌드 프로필, 정적 검사, 컴파일 관문, 직렬 로그 기록, AI 표시."""
import re
import subprocess

import pytest

from hwcopilot.engines.base import Task
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.engines.e10_firmware import FirmwareEngine
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import artifacts
from hwcopilot.services import firmware as fw


@pytest.fixture(autouse=True)
def _no_compiler(monkeypatch):
    """개발자 PC 에 arduino-cli 가 있어도 테스트는 실제 컴파일을 하지 않는다."""
    monkeypatch.setenv("HWCOPILOT_FW_COMPILE", "0")
    fw._COMPILE_CACHE.clear()


def run(brief):
    g = ProjectGraph()
    o = Orchestrator(g)
    res = {}
    for r in o.start(brief, {"today": "2026-11-29"}):
        res[r.engine] = r
    return g, o, res


def by_key(g):
    return {t["key"]: t for t in g.by_type("Test")}


def code_of(g, test):
    return g.nodes[test["code"]]


def ino(g, code):
    ref = next(f for f in code["files"] if f["path"].endswith(".ino"))
    return artifacts.store().get(ref).decode("utf-8")


def file_text(g, code, suffix):
    ref = next(f for f in code["files"] if f["path"].endswith(suffix))
    return artifacts.store().get(ref).decode("utf-8")


def inst(g, role):
    return next(p for p in g.by_type("PartInstance") if p["role"] == role)


@pytest.fixture(scope="module")
def car():
    return run("장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지, 20분 동작")


# ---------------------------------------------------------------- E9 단계 → 시험
def test_every_serial_step_gets_a_test_with_same_expect_and_code(car):
    g, _o, res = car
    assert res["E10"].status == "ok", res["E10"].message
    tests = by_key(g)
    steps = [s for s in g.by_type("Step") if s.get("test")]
    assert steps
    for s in steps:
        t = tests[s["key"]]
        assert t["method"] == "serial" and t["step"] == s["id"]
        assert t["expected"] == s["test"]["expect"]          # E9 기대 줄 그대로
        assert t["code"] and g.nodes[t["code"]]["type"] == "CodeArtifact"
        assert t["result"] is None                           # 결과는 보드·사용자가 채운다
        assert (t["id"], "verifies", t["target"]) in g.edges


def test_sketch_prints_expected_line_and_passes_lint(car):
    g, _o, _ = car
    for t in g.by_type("Test"):
        if t["method"] != "serial":
            continue
        c = code_of(g, t)
        src = ino(g, c)
        assert c["lint"]["ok"], c["lint"]["problems"]
        assert "{{" not in src
        head = " ".join(t["expected"][0].split()[:2])         # 'TEST distance'
        assert f'"{head}' in src
        assert "AI 가 쓴 코드가 아님" in src                   # 출처 표시
        folder = c["folder"]
        assert any(f["path"] == f"{folder}/{folder}.ino" for f in c["files"])   # arduino-cli: 폴더 = 스케치 이름


def test_motor_test_uses_driver_channel_pins_from_e5(car):
    g, _o, _ = car
    tests = by_key(g)
    motor = inst(g, "drive_motor")
    drv = inst(g, "motor_driver")
    t = tests[f"bench:{motor['id']}#0"]
    src = ino(g, code_of(g, t))
    # 모터 #1 이 물린 드라이버 출력 → 그 채널의 제어 핀 (E5 넷의 mcu_pin 그대로)
    out_net = next(n for n in g.by_type("Net") if f"{motor['id']}#1.M+" in n["members"])
    out_pin = next(m.split(".")[1] for m in out_net["members"] if m.startswith(drv["id"] + "."))
    ch = next(c for c in fw.wiring.part_pins(drv["catalog_id"])["channels"] if out_pin in c["out"])
    pins = {n["members"][1].split(".")[1] if n["members"][0].startswith("PRT-001") else n["members"][0].split(".")[1]:
            n["mcu_pin"] for n in g.by_type("Net") if n.get("mcu_pin") and any(m.startswith(drv["id"] + ".") for m in n["members"])}
    bp = fw.board_profile(inst(g, "controller")["catalog_id"])
    pwm_pin = next(p for p, need in ch["pins"].items() if need == "pwm")
    assert re.search(rf"#define PIN_PWM {fw.pin_token(bp, pins[pwm_pin])}\b", src)
    assert "TEST motor_dir PASS" in src.replace('{{OK}}', 'PASS') or '"TEST motor_dir PASS' in src
    assert t["template"] == "hbridge"


def test_distance_test_pins_library_version_in_build_profile(car):
    g, _o, _ = car
    t = next(t for t in g.by_type("Test") if t["name"] == "distance")
    c = code_of(g, t)
    assert {"name": "VL53L0X", "version": "1.3.1", "header": "VL53L0X.h"} in c["libs"]
    y = file_text(g, c, "sketch.yaml")
    assert f"fqbn: {c['fqbn']}" in y and f"({c['platform']['version']})" in y and "VL53L0X (1.3.1)" in y
    assert t["quantity"] == "distance" and t["unit"] == "cm"


def test_measure_tests_for_power_and_requirements(car):
    g, _o, _ = car
    tests = by_key(g)
    for r in g.by_type("Requirement"):
        st = next((s for s in g.by_type("Step") if s.get("key") == f"final:{r['id']}"), None)
        if st is None:
            continue
        t = tests[f"final:{r['id']}"]
        assert t["method"] == "measure" and t["target"] == r["id"] and t["code"] is None
        assert t["quantity"] == st["verify"]["quantity"] and t["repeat"] == st["verify"]["repeat"]
        assert '"values"' in t["procedure"]                    # E11 이 읽는 결과 형식 안내
    assert tests["bench:power"]["quantity"] == "voltage_v" and tests["bench:power"]["unit"] == "V"


def test_app_skeleton_has_pins_header_and_no_ai_by_default(car):
    g, _o, _ = car
    app = next(c for c in g.by_type("CodeArtifact") if c["key"] == "app")
    assert app["ai"] is False and app["verified"] == "rule"
    ph = file_text(g, app, "pins.h")
    for n in g.by_type("Net"):
        if n["cls"] == "signal" and n.get("mcu_pin"):
            assert n["mcu_pin"] in ph
    assert '#include "pins.h"' in file_text(g, app, "app.ino")
    assert "platformio.ini" in {f["name"] for f in app["files"]}


def test_compile_not_attempted_without_tools(car):
    g, _o, res = car
    for c in g.by_type("CodeArtifact"):
        assert c["compile_ok"] is None and "컴파일 검사 못 함" in c["compile_note"]
    assert "컴파일 검사 못 함" in res["E10"].message


def test_rerun_is_stable(car):
    g, _o, _ = car
    r = FirmwareEngine(g).run(Task("recheck"))
    assert r.status == "ok" and r.message.startswith("바뀐 것 없음"), r.message


# ---------------------------------------------------------------- 보드가 바뀌면 코드도
def test_board_change_regenerates_pins_and_build_profile():
    g, o, _ = run("장애물을 피하는 로봇카")
    o.change(inst(g, "controller")["id"], catalog_id="cat:mcu/esp32_devkitc")
    t = next(t for t in g.by_type("Test") if t["name"] == "distance")
    c = code_of(g, t)
    assert c["board"] == "cat:mcu/esp32_devkitc" and c["fqbn"] == "esp32:esp32:esp32"
    src = ino(g, c)
    sda = next(n["mcu_pin"] for n in g.by_type("Net") if n.get("mcu_fn") == "i2c_sda")
    scl = next(n["mcu_pin"] for n in g.by_type("Net") if n.get("mcu_fn") == "i2c_scl")
    assert f"Wire.begin({sda.replace('GPIO', '')}, {scl.replace('GPIO', '')});" in src
    assert "platform_index_url: https://espressif.github.io" in file_text(g, c, "sketch.yaml")


# ---------------------------------------------------------------- 결과 기록 (E11 이 읽음)
def test_record_serial_log_writes_result_with_values():
    g, o, _ = run("장애물을 피하는 로봇카")
    t = next(t for t in g.by_type("Test") if t["name"] == "distance")
    log = "# hwcopilot test distance start\nTEST distance RANGE 31.2 cm\nTEST distance RANGE 30.8 cm\n"
    r = FirmwareEngine(g).run(Task("record", constraints={"test": t["key"], "log": log, "condition": "책상 위, 30 cm"}))
    assert r.status == "ok" and "통과" in r.message
    node = g.nodes[t["id"]]
    assert node["passed"] is True and node["judgement"]["missing"] == []
    assert node["result"] == [{"quantity": "distance", "unit": "cm", "condition": "책상 위, 30 cm", "values": [31.2, 30.8]}]
    # 다시 계산해도 결과는 지워지지 않는다
    o.enqueue_all("again")
    o.run()
    assert g.nodes[t["id"]]["result"][0]["values"] == [31.2, 30.8]


def test_repeated_records_accumulate_values_per_condition():
    """같은 시험·같은 조건을 여러 번 기록하면 값이 모인다 (E11 의 반복 횟수), 조건이 다르면 따로 (조건 비교)."""
    g, _o, _ = run("장애물을 피하는 로봇카")
    t = next(t for t in g.by_type("Test") if t["name"] == "distance")
    e = FirmwareEngine(g)
    for v in (30.4, 30.9, 30.1):
        e.run(Task("record", constraints={"test": t["id"], "log": f"TEST distance RANGE {v} cm\n", "condition": "30 cm 책"}))
    e.run(Task("record", constraints={"test": t["id"], "log": "TEST distance RANGE 60.2 cm\n", "condition": "60 cm 책"}))
    res = g.nodes[t["id"]]["result"]
    assert [(r["condition"], r["values"]) for r in res] == [("30 cm 책", [30.4, 30.9, 30.1]), ("60 cm 책", [60.2])]
    assert g.nodes[t["id"]]["records"] == 4
    # E11 이 읽는 형식 그대로
    from hwcopilot.services import uncertainty
    assert uncertainty.test_results(g)["distance"]["30 cm 책"]["values"] == [30.4, 30.9, 30.1]


def test_manual_results_merge_and_keep_other_conditions():
    g, _o, _ = run("장애물을 피하는 로봇카")
    t = next(t for t in g.by_type("Test") if t["key"].startswith("final:") and t["quantity"] == "speed")
    e = FirmwareEngine(g)
    e.run(Task("record", constraints={"test": t["id"], "result": {"quantity": "speed", "unit": "m/s", "condition": "평지",
                                                                    "values": [0.93, 0.95]}}))
    e.run(Task("record", constraints={"test": t["id"], "result": {"quantity": "speed", "unit": "m/s", "condition": "경사",
                                                                    "values": [0.81, 0.80]}}))
    e.run(Task("record", constraints={"test": t["id"], "result": {"quantity": "speed", "unit": "m/s", "condition": "평지",
                                                                    "values": [0.94]}}))
    res = g.nodes[t["id"]]["result"]
    assert {r["condition"]: r["values"] for r in res} == {"평지": [0.93, 0.95, 0.94], "경사": [0.81, 0.80]}


def test_accuracy_n_samples_add_up():
    merged = fw.merge_results(None, [{"quantity": "accuracy", "unit": "percent", "condition": "밝음", "values": [90.0],
                                      "n_samples": 100}])
    merged = fw.merge_results(merged, [{"quantity": "accuracy", "unit": "percent", "condition": "밝음", "values": [92.0],
                                        "n_samples": 50}])
    assert merged == [{"quantity": "accuracy", "unit": "percent", "condition": "밝음", "values": [90.0, 92.0],
                       "n_samples": 150}]


def test_record_failure_log_gives_diagnosis():
    g, _o, _ = run("장애물을 피하는 로봇카")
    t = next(t for t in g.by_type("Test") if t["name"] == "boot")
    r = FirmwareEngine(g).run(Task("record", constraints={"test": t["step"], "log": "garbage\n"}))
    assert r.status == "ok" and "실패" in r.message
    node = g.nodes[t["id"]]
    assert node["passed"] is False and node["judgement"]["missing"] == ["TEST boot PASS"]
    assert node["result"] is None and node["last_log"] == "garbage\n"


def test_record_rejects_measurement_without_values():
    g, _o, _ = run("장애물을 피하는 로봇카")
    t = next(t for t in g.by_type("Test") if t["key"].startswith("final:"))
    r = FirmwareEngine(g).run(Task("record", constraints={"test": t["id"], "result": {"quantity": "speed"}}))
    assert r.status == "needs_review" and g.nodes[t["id"]]["result"] is None


# ---------------------------------------------------------------- 신호선 없는 부품 · 다른 버스
def test_bldc_motor_and_esc_use_safe_arm_signal_only():
    g, _o, res = run("쿼드콥터 드론 비행, 예산 30만원")
    assert res["E10"].status == "ok", res["E10"].message
    tests = by_key(g)
    esc = inst(g, "esc")
    motor = inst(g, "bldc_motor")
    t_esc = tests[f"bench:{esc['id']}#0"]
    t_mot = tests[f"bench:{motor['id']}#0"]
    assert t_esc["template"] == "esc" and t_mot["template"] == "esc"      # 모터는 ESC 를 통해 (삐 소리로 상 배선 확인)
    for t in (t_esc, t_mot):
        src = ino(g, code_of(g, t))
        assert "const int ARM_US = 1000;" in src
        assert "writeMicroseconds(ARM_US)" in src and src.count("writeMicroseconds(") == 1   # 스로틀을 올리지 않는다
        assert "프로펠러를 반드시 뗀" in src


def test_uno_software_uart_with_rs485_direction_pin():
    g, _o, _ = run("수중 드론으로 수심 2m 수온 측정")
    if inst(g, "controller")["catalog_id"] != "cat:mcu/arduino_uno_r3":
        pytest.skip("이 요구에서 Uno 가 선택되지 않음")
    t = next(t for t in g.by_type("Test") if t["name"] == "uart_echo")
    src = ino(g, code_of(g, t))
    assert "SoftwareSerial DEV(" in src and "#define PIN_DIR" in src
    bidir = next(t for t in g.by_type("Test") if t["name"] == "esc_arm")
    assert "const int ARM_US = 1500;" in ino(g, code_of(g, bidir))      # 양방향 ESC 는 중립


def test_part_without_signal_wires_gets_test_but_no_code():
    g, _o, _ = run("4축 로봇팔로 100g 물체 집기, 반경 25cm")
    no_sig = [t for t in g.by_type("Test") if t["method"] == "serial" and t["code"] is None]
    for t in no_sig:
        assert "신호선" in (t["note"] or "") and "직접" not in t["note"]
    servo = [t for t in g.by_type("Test") if t["name"] == "servo_sweep"]
    assert servo and all(t["code"] for t in servo)


def test_unknown_board_makes_procedures_without_code(monkeypatch):
    g, _o, _ = run("장애물을 피하는 로봇카")
    monkeypatch.setattr(fw, "board_profile", lambda cid: None)
    r = FirmwareEngine(g).run(Task("recheck"))
    assert r.status == "ok" and "템플릿이 없습니다" in r.message
    assert not g.by_type("CodeArtifact")
    serial = [t for t in g.by_type("Test") if t["method"] == "serial"]
    assert serial and all(t["code"] is None for t in serial)


# ---------------------------------------------------------------- 정적 검사 · 컴파일 관문
def test_lint_catches_template_and_pin_mistakes():
    bp = fw.board_profile("cat:mcu/rpi_pico")
    bad = ('#define PIN_X GPX\nString report; void say(const String& s){}\nvoid runTest() { pinMode(4, OUTPUT); {{OK}}\n'
           'void setup() {}\nvoid loop() {}\n')
    probs = " ".join(fw.lint(bad, ["TEST gpio PASS"], bp)["problems"])
    for frag in ("{{OK}}", "괄호", "TEST gpio PASS", "PIN_X", "숫자로 직접"):
        assert frag in probs


def test_compile_gate_runs_external_tool_when_present(monkeypatch, car):
    g, _o, _ = car
    plan = fw.plan_tests(g)
    t = next(t for t in plan["tests"] if t["template"] == "boot")
    sk = fw.render_test(t, plan["profile"], "Pico")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "t_boot.ino:3:1: error: 'foo' was not declared")

    monkeypatch.setattr(fw, "compiler", lambda: "arduino-cli")
    monkeypatch.setattr(fw.subprocess, "run", fake_run)
    out = fw.compile_all({"k": sk}, plan["profile"])
    assert out["k"]["ok"] is False and "was not declared" in out["k"]["note"]
    assert calls[0][:4] == ["arduino-cli", "compile", "--profile", plan["profile"]["key"]]   # 별도 프로세스, 고정 프로필
    fw.compile_all({"k": sk}, plan["profile"])
    assert len(calls) == 1                                    # 같은 내용은 다시 컴파일하지 않는다


# ---------------------------------------------------------------- AI 초안 (선택) 표시와 거부
class FakeLLM:
    def __init__(self, out):
        self.out = out

    def available(self):
        return True

    def json(self, *, system, prompt, schema, engine, log=None, effort="medium"):
        if log is not None:
            log.append({"engine": engine, "model": "claude-opus-5-5", "time": "2026-11-29T15:00:00", "prompt": prompt})
        return self.out


def test_ai_app_draft_is_labelled_for_isef():
    g, _o, _ = run("장애물을 피하는 로봇카")
    ph, rows = fw.pins_header(g, fw.board_profile(inst(g, "controller")["catalog_id"]))
    pin = rows[0]["name"]
    llm = FakeLLM({"helpers": "void stopAll() {\n  // 멈춤\n}", "loop": f"stopAll();\ndigitalWrite({pin}, LOW);", "notes": "초안"})
    r = FirmwareEngine(g, llm).run(Task("recheck"))
    assert r.status == "ok" and "앱 초안 AI" in r.message
    app = next(c for c in g.by_type("CodeArtifact") if c["key"] == "app")
    assert app["ai"] is True and app["verified"] == "ai_estimate"
    src = file_text(g, app, "app.ino")
    assert "AI 생성 코드 포함" in src and "claude-opus-5-5" in src and "2026-11-29" in src
    assert f"graph.ai_log[{len(g.ai_log) - 1}]" in src and "AI 초안 시작" in src
    # 핀이 그대로면 다시 부르지 않는다
    n = len(g.ai_log)
    FirmwareEngine(g, llm).run(Task("recheck"))
    assert len(g.ai_log) == n


def test_ai_draft_with_hardcoded_pin_is_rejected():
    g, _o, _ = run("장애물을 피하는 로봇카")
    llm = FakeLLM({"helpers": "", "loop": "digitalWrite(13, HIGH);", "notes": ""})
    FirmwareEngine(g, llm).run(Task("recheck"))
    app = next(c for c in g.by_type("CodeArtifact") if c["key"] == "app")
    assert app["ai"] is False and "AI 초안" not in file_text(g, app, "app.ino")


# ---------------------------------------------------------------- 보조 서비스 연결 (Wokwi 시뮬레이션 · AI 모델 안내)
def test_wokwi_files_only_for_steps_wokwi_can_simulate():
    pytest.importorskip("hwcopilot.services.wokwi")
    g, o, _ = run("장애물을 피하는 로봇카")
    o.change(inst(g, "sensor_distance")["id"], catalog_id="cat:sensor/hc_sr04")
    tests = by_key(g)
    dist = next(t for t in tests.values() if t["name"] == "distance")
    c = code_of(g, dist)
    assert c["sim"]["supported"] and dist["simulation"] is True
    toml = file_text(g, c, "wokwi.toml")
    assert f"build/{c['folder']}.ino" in toml and "diagram.json" in {f["name"] for f in c["files"]}
    assert "wokwi-cli" in dist["procedure"] and dist["expected"][0] in dist["procedure"]
    motor = next(t for t in tests.values() if t["name"] == "motor_dir")
    mc = code_of(g, motor)
    assert mc["sim"]["supported"] is False and mc["sim"]["unsupported"] and motor["simulation"] is False
    assert "diagram.json" not in {f["name"] for f in mc["files"]}


def test_app_has_no_false_header_warning():
    g, _o, _ = run("장애물을 피하는 로봇카")
    app = next(c for c in g.by_type("CodeArtifact") if c["key"] == "app")
    assert not [w for w in app["lint"].get("warnings", []) if "pins.h" in w]


def test_ml_guide_for_camera_project():
    pytest.importorskip("hwcopilot.services.ml_guide")
    g, _o, res = run("카메라로 쓰레기를 분류하는 로봇, 예산 30만원")
    assert res["E10"].status == "ok", res["E10"].message
    guide = next((c for c in g.by_type("CodeArtifact") if c["key"] == "ml_guide"), None)
    assert guide and guide["kind"] == "ml_guide" and guide["files"][0]["path"] == "ml/ml_guide.md"
    assert artifacts.store().get(guide["files"][0]).decode("utf-8").strip()
    ml_tests = {t["key"]: t for t in g.by_type("Test") if t["key"].startswith("ml:")}
    assert set(ml_tests) == {"ml:inference_time", "ml:accuracy"}
    assert all(t["method"] == "measure" and t["result"] is None for t in ml_tests.values())
    # 카메라가 없는 프로젝트에는 안내를 만들지 않는다
    g2, _o2, _ = run("장애물을 피하는 로봇카")
    assert not [c for c in g2.by_type("CodeArtifact") if c["key"] == "ml_guide"]
