"""AI 결과를 버린 기록(ai_discard): 기록 형식, 호출 수 셈에서 빠지는지."""
from hwcopilot.ai_discard import calls, is_call, record_discard
from hwcopilot.graph import ProjectGraph
from hwcopilot.services import docs


def test_record_discard_shape():
    log: list = []
    e = record_discard(log, "E1", {"quote": "x" * 500}, "인용이 원문에 없음")
    assert log == [e]
    assert e["engine"] == "E1" and e["kind"] == "discarded" and e["reason"] == "인용이 원문에 없음"
    assert len(e["item"]) <= 200 and e["time"]
    assert record_discard(None, "E1", "a", "b")["kind"] == "discarded"   # log 없으면 남기지 않음


def test_discard_not_counted_as_call():
    g = ProjectGraph("t")
    g.ai_log.append({"engine": "E1", "model": "m", "time": "t", "prompt": "p", "response": {}})
    record_discard(g.ai_log, "E1", {"metric": "speed"}, "인용이 원문에 없음")
    record_discard(g.ai_log, "E1", {"metric": "weight"}, "규칙 파서 값 우선", kind="overridden")
    assert len(calls(g.ai_log)) == 1 and is_call(g.ai_log[0]) and not is_call(g.ai_log[1])
    u = docs.ai_usage(g)
    assert len(u["activities"]) == 1
    assert [d["kind"] for d in u["ai_discarded"]] == ["discarded", "overridden"]
    assert "AI 호출 1회" in docs._auto(g, "ai_disclosure")[1]


# ======================================================== E1: AI 추론 요구 (원문 인용 없음 -> ai_estimate 가정)
from hwcopilot.engines.e0_orchestrator import Orchestrator  # noqa: E402
from hwcopilot.site.adapter import to_design  # noqa: E402

BRIEF = "무게 800그램짜리 로봇카"
E1_REPLY = {
    "values": [{"metric": "mass", "value": 800, "unit": "g", "quote": "무게 800그램"}],
    "extra_requirements": [],
    "inferred_requirements": [
        {"metric": "runtime", "value": 30, "unit": "분", "why": "교실 시연 한 번은 30분이면 충분"},
        {"metric": "speed", "value": 0.5, "unit": "m/s", "why": "실내 책상 위 주행"},
    ],
}


class E1OnlyLLM:
    """E1 에만 정해진 답을 주는 가짜 AI (API 호출 없음)."""

    def __init__(self, reply):
        self.reply = reply

    def available(self):
        return True

    def json(self, *, log=None, **kw):
        if kw.get("engine") != "E1":
            return None
        if log is not None:
            log.append({"engine": "E1", "prompt": kw.get("prompt")})
        return self.reply


def run_e1(reply, answers=None):
    g = ProjectGraph("t")
    Orchestrator(g, E1OnlyLLM(reply)).start(BRIEF, {"today": "2026-11-29", "answers": answers or {}})
    return g, {r["metric"]: r for r in g.by_type("Requirement")}


def test_inferred_kept_as_estimate():
    g, r = run_e1(E1_REPLY)
    assert r["mass"]["origin"] == "ai_extracted" and r["mass"]["target"] == 0.8
    for m, v in (("runtime", 30), ("speed", 0.5)):
        assert r[m]["origin"] == "ai_inferred" and r[m]["verified"] == "ai_estimate" and r[m]["target"] == v
        assert r[m]["ai_why"]
    asm = {a["key"] for a in g.by_type("Assumption")}
    assert {"ai_inferred:runtime", "ai_inferred:speed"} <= asm
    shown = to_design(g, "PID", BRIEF)["assumptions"]
    assert sum("AI 가 추정" in s for s in shown) == 2
    # 추론 값이 있어도 사용자에게 동작 시간은 여전히 묻는다 (답하면 추론 값을 덮는다)
    assert any(q["key"] == "runtime_min" for q in g.by_type("OpenQuestion"))


def test_user_answer_beats_inferred():
    g, r = run_e1(E1_REPLY, {"runtime_min": 45})
    assert r["runtime"]["target"] == 45 and r["runtime"]["origin"] == "user"
    assert "ai_inferred:runtime" not in {a["key"] for a in g.by_type("Assumption")}
    over = [e for e in g.ai_log if e.get("kind") == "overridden"]
    assert any("runtime" in e["item"] and "사용자" in e["reason"] for e in over)


def test_wrong_quote_still_rejected_and_logged():
    bad = {**E1_REPLY, "values": [{"metric": "speed", "value": 2, "unit": "m/s", "quote": "초속 2 m/s"}],
           "inferred_requirements": [{"metric": "warp", "value": 9, "unit": "c", "why": "?"}]}
    g, r = run_e1(bad)
    assert r["speed"]["origin"] != "ai_extracted"
    disc = [e for e in g.ai_log if e.get("kind") == "discarded"]
    assert any("인용" in e["reason"] for e in disc) and any(e["reason"] == "알 수 없는 지표" for e in disc)
    assert "warp" not in r
    assert len(calls(g.ai_log)) == 1


def test_inferred_value_marks_calc_estimate():
    g, r = run_e1(E1_REPLY)
    inferred_ids = {r["runtime"]["id"], r["speed"]["id"]}
    est = [c for ev in g.events for c in ev["patch"].get("calcs", []) if c.get("estimate")]
    assert any(inferred_ids & set(c.get("estimate_from", [])) for c in est)   # G-010: 추정 입력 -> 결과도 추정


# ======================================================== E2: AI 블록 role 정규화
from hwcopilot.engines.e2_architecture import norm_role  # noqa: E402


def test_ai_role_normalized():
    assert norm_role("Light Sensor") == "light_sensor"
    assert norm_role(" motor-driver ") == "motor_driver"
    assert norm_role("조도 센서") == ""   # 영문이 없으면 형식 검사에서 버려진다


class E2OnlyLLM(E1OnlyLLM):
    def json(self, *, log=None, **kw):
        if kw.get("engine") != "E2":
            return None
        if log is not None:
            log.append({"engine": "E2", "prompt": kw.get("prompt")})
        return self.reply


def test_ai_role_normalized_in_engine():
    g = ProjectGraph("t")
    reply = {"blocks": [{"role": "Light Sensor", "name": "조도 센서", "why": "밝기 측정"},
                        {"role": "조도", "name": "x", "why": "y"},
                        {"role": "Light-Sensor", "name": "중복", "why": "z"}]}
    Orchestrator(g, E2OnlyLLM(reply)).start("밝기를 재는 로봇카", {"today": "2026-11-29"})
    roles = [b["role"] for b in g.by_type("FunctionBlock")]
    assert roles.count("light_sensor") == 1
    kinds = sorted(e["kind"] for e in g.ai_log if e.get("engine") == "E2" and "kind" in e)
    assert kinds == ["discarded", "overridden"]


# ======================================================== 4-D: 버림 지점마다 기록 (검사는 그대로)
from hwcopilot.engines.base import Task  # noqa: E402
from hwcopilot.engines.e9_assembly import AssemblyEngine  # noqa: E402
from hwcopilot.engines.e10_firmware import FirmwareEngine  # noqa: E402
from hwcopilot.services import firmware as fw  # noqa: E402
from hwcopilot.site.concept import _valid  # noqa: E402


class AnyLLM:
    def __init__(self, out):
        self.out = out

    def available(self):
        return True

    def json(self, *, log=None, **kw):
        if log is not None:
            log.append({"engine": kw.get("engine"), "model": "m", "time": "2026-11-30T00:00:00"})
        return self.out


def test_polish_mismatch_logged():
    g = ProjectGraph("t")
    S = {"a": {"action": "M3 나사 4개를 조입니다"}, "b": {"action": "보드를 놓습니다"}}
    llm = AnyLLM({"steps": [{"key": "a", "action": "나사 2개를 조입니다"},      # 숫자 다름 -> 버림
                            {"key": "b", "action": "보드를 가운데에 놓습니다"},  # 숫자 같음 -> 씀
                            {"key": "zz", "action": "없는 단계"}]})
    assert AssemblyEngine(g, llm)._polish(S) is True
    assert S["a"]["action"] == "M3 나사 4개를 조입니다" and S["b"].get("ai_text")
    reasons = [e["reason"] for e in g.ai_log if e.get("kind") == "discarded"]
    assert reasons == ["숫자가 원래 문장과 다름", "없는 단계 key"]


def test_fw_numeric_pin_rejected_logged(monkeypatch):
    monkeypatch.setenv("HWCOPILOT_FW_COMPILE", "0")
    fw._COMPILE_CACHE.clear()
    g = ProjectGraph()
    Orchestrator(g).start("장애물을 피하는 로봇카", {"today": "2026-11-29"})
    n = len(g.ai_log)
    llm = AnyLLM({"helpers": "#define LED 13\n", "loop": "digitalWrite(LED, HIGH);", "notes": ""})
    FirmwareEngine(g, llm).run(Task("recheck"))
    app = next(c for c in g.by_type("CodeArtifact") if c["key"] == "app")
    assert app["ai"] is False                       # 막음은 그대로
    new = g.ai_log[n:]
    assert is_call(new[0]) and new[1]["kind"] == "discarded" and "핀" in new[1]["reason"]   # 호출 다음에 기록


def test_concept_valid_logs_reason():
    log: list = []
    assert _valid({"primitives": [{"partId": "nope", "shape": "box"}]}, {"P1"}, log) is None
    assert [e["reason"] for e in log][-1].startswith("쓸 수 있는 도형이 6개 미만")
    assert _valid({"primitives": []}, set()) is None   # 기존 호출 형식(log 없음)도 그대로


# ======================================================== 4-E: 화면 요약 "AI 제안 n개 중 m개 사용, k개 보류"
from hwcopilot.ai_discard import proposal_counts, proposal_text  # noqa: E402


def test_summary_counts_used_held():
    g = ProjectGraph("t")
    g.nodes = {
        "REQ-1": {"id": "REQ-1", "type": "Requirement", "origin": "ai_extracted"},
        "REQ-2": {"id": "REQ-2", "type": "Requirement", "origin": "ai_inferred"},
        "REQ-3": {"id": "REQ-3", "type": "Requirement", "origin": "brief"},
        "FB-1": {"id": "FB-1", "type": "FunctionBlock", "origin": "ai_suggested"},
        "FB-2": {"id": "FB-2", "type": "FunctionBlock", "origin": "designer"},
        "PI-1": {"id": "PI-1", "type": "PartInstance", "origin": "ai_proposed"},
        "PI-2": {"id": "PI-2", "type": "PartInstance", "origin": "rule"},
    }
    record_discard(g.ai_log, "E1", {}, "인용이 원문에 없음")
    record_discard(g.ai_log, "E2", {}, "role 형식")
    record_discard(g.ai_log, "E1", {}, "사용자 답변 우선", kind="overridden")
    g.rejections = [{"ai_generated": True, "rules": ["G-007"]}, {"ai_generated": False}]
    c = proposal_counts(g)
    assert c == {"n": 8, "used": 5, "held": 3, "overridden": 1}
    assert proposal_text(c) == "AI 제안 8개 중 5개 사용, 3개 보류 (규칙·사용자 값 우선 1개)"
    assert proposal_text(proposal_counts(ProjectGraph("빈"))) == ""


def test_design_summary_shows_ai_counts():
    g, _r = run_e1(E1_REPLY)
    s = to_design(g, "PID", BRIEF)["summary"]
    assert "AI 제안" in s and "개 사용" in s
