"""AI 상태를 정직하게 보이기 (지시 5): /api/meta 요약, 프로젝트별 AI 사용 통계, 화면 요약 문구.

실제 API 는 부르지 않는다. AI 가 켜진 것처럼 보이는 가짜 모델(FakeLLM)로 호출 실패·성공을 흉내 낸다.
"""
import json

import pytest

from hwcopilot import llm as llm_mod
from hwcopilot.engines.e0_orchestrator import Orchestrator
from hwcopilot.graph.store import ProjectGraph
from hwcopilot.llm import LLM, ai_summary, ai_usage
from hwcopilot.site.adapter import to_design

BRIEF = "온도와 습도를 기록하는 측정 장치, 예산 5만원"
OPTS = {"today": "2026-11-29", "answers": {"equipment": ["fdm", "soldering", "multimeter"]}}


class FakeLLM:
    """켜진 것처럼 보이고, ok_engines 에 든 엔진만 답을 받은 것으로 기록한다 (나머지는 오류로 기록)."""

    def __init__(self, ok_engines=()):
        self.ok_engines = set(ok_engines)

    def available(self):
        return True

    def json(self, *, engine, log=None, **kw):
        entry = {"engine": engine}
        if engine in self.ok_engines:
            entry["response"] = "{}"
        else:
            entry["error"] = "529: overloaded"
        if log is not None:
            log.append(entry)
        return None   # 엔진은 규칙 경로로 계속 (답 내용은 이 시험의 관심이 아님)

    def cite(self, *, engine, log=None, **kw):
        return self.json(engine=engine, log=log)


def _run(fake) -> tuple[ProjectGraph, dict]:
    g = ProjectGraph("t")
    Orchestrator(g, fake).start(BRIEF, dict(OPTS))
    return g, to_design(g, "PID1", BRIEF)


def test_all_ai_calls_failed_is_not_called_ai():
    g, d = _run(FakeLLM())
    assert g.ai_log, "가짜 모델이 한 번도 불리지 않았다 — 시나리오가 성립하지 않음"
    assert "AI" not in d["summary"]
    assert d["ai"]["used"] is False and d["ai"]["reason"] == "AI 호출이 모두 실패했어요"


def test_partial_failure_names_the_failed_stages():
    g, _ = _run(FakeLLM())
    engines = list(ai_usage(g.ai_log))
    assert len(engines) >= 2, engines
    ok, failed = engines[0], engines[1:]
    g2, d = _run(FakeLLM(ok_engines={ok}))
    assert d["summary"].startswith("AI 와 규칙 기반 엔진이")
    assert d["ai"]["used"] is True and d["ai"]["reason"] is None
    from hwcopilot.site.adapter import STAGE_NAMES
    assert d["ai"]["failed"] == [STAGE_NAMES.get(e, e) for e in failed]
    assert STAGE_NAMES.get(ok, ok) not in d["ai"]["failed"]


def test_ai_off_says_why():
    g = ProjectGraph("t")
    Orchestrator(g, LLM(enabled=False)).start(BRIEF, dict(OPTS))
    d = to_design(g, "PID1", BRIEF)   # 시험은 HWCOPILOT_USE_AI=0 으로 돈다
    assert "AI" not in d["summary"]
    assert d["ai"] == {"used": False, "reason": "AI 가 꺼져 있어요", "reason_code": "off_flag", "failed": [],
                       "usage": {}}
    assert d["warnings"][-1].startswith("AI 없이 규칙만으로 만든 설계예요")


def test_site3d_only_success_is_not_called_ai():
    """3D 개념 모델(SITE-3D) 호출만 성공했으면 '설계를 AI 가 했다'고 쓰지 않는다 (HWCOPILOT_AI_3D=1, USE_AI=0 배포)."""
    g = ProjectGraph("t")
    Orchestrator(g, LLM(enabled=False)).start(BRIEF, dict(OPTS))
    g.ai_log.append({"engine": "SITE-3D", "response": "{}"})
    d = to_design(g, "PID1", BRIEF)
    assert "AI" not in d["summary"]
    assert d["ai"]["used"] is False and d["ai"]["reason_code"] == "off_flag"
    assert "3D 개념 모델" in d["ai"]["reason"]
    assert d["warnings"][-1].startswith("AI 없이 규칙만으로 만든 설계예요")


def test_all_failed_warning_line_and_code():
    _, d = _run(FakeLLM())
    assert d["ai"]["reason_code"] == "all_failed"
    assert d["warnings"][-1].startswith("AI 없이 규칙만으로 만든 설계예요")


def test_kind_entries_counted_by_rule():
    """kind 없는 항목 = 실제 호출. discarded 는 보류, cached 는 성공, tool_turn·overridden 은 세지 않는다."""
    log = [{"engine": "E15", "kind": "tool_turn", "tool": "catalog_search"},       # response 없어도 실패 아님
           {"engine": "E15", "kind": "tool_turn", "tool": "check_power", "error": "x"},
           {"engine": "E2", "kind": "overridden"},
           {"engine": "E14", "kind": "cached"},
           {"engine": "E1", "kind": "discarded", "reason": "인용 없음"}]
    assert ai_usage(log) == {"E14": {"ok": 1, "failed": 0, "discarded": 0},
                             "E1": {"ok": 0, "failed": 0, "discarded": 1}}
    g = ProjectGraph("t")
    Orchestrator(g, LLM(enabled=False)).start(BRIEF, dict(OPTS))
    g.ai_log.extend(log[:3])                    # 도구 호출 기록만 있으면 '실패한 단계'로 나오지 않는다
    d = to_design(g, "PID1", BRIEF)
    assert d["ai"]["failed"] == [] and d["ai"]["used"] is False


class _Block:
    def __init__(self, text):
        self.type, self.text, self.citations = "text", text, []


class _Resp:
    def __init__(self, text="", stop_reason="end_turn"):
        self.content, self.stop_reason, self._request_id, self.model = [_Block(text)], stop_reason, "req_1", None


def _fake_client(resp):
    class Messages:
        def create(self, **kw):
            return resp

    class Beta:
        messages = Messages()

    class Client:
        beta = Beta()
    return Client()


@pytest.mark.parametrize("resp,code", [(_Resp("이건 JSON 이 아님"), llm_mod.ERR_BAD_JSON),
                                       (_Resp("", "refusal"), llm_mod.ERR_REFUSAL)])
def test_bad_json_and_refusal_marked_failed(resp, code):
    pytest.importorskip("anthropic")
    m = LLM(enabled=False)
    m.enabled, m._client = True, _fake_client(resp)
    log = []
    assert m.json(system="s", prompt="p", schema={"type": "object"}, engine="E1", log=log) is None
    assert len(log) == 1 and log[0]["error"] == code
    assert ai_usage(log) == {"E1": {"ok": 0, "failed": 1, "discarded": 0}}


def _no_api(*a, **k):
    raise AssertionError("ai-check 가 확인 없이 API 를 불렀다")


def test_cli_ai_check_off(monkeypatch):
    from hwcopilot import cli
    monkeypatch.setenv("HWCOPILOT_USE_AI", "0")
    monkeypatch.setattr(LLM, "json", _no_api)
    assert cli.main(["ai-check"]) == 1


def test_cli_ai_check_requires_yes(monkeypatch, capsys):
    from hwcopilot import cli
    monkeypatch.setattr(LLM, "available", lambda self: True)
    monkeypatch.setattr(LLM, "json", _no_api)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main(["ai-check"]) == 2
    out = capsys.readouterr().out
    assert "비용" in out and "--yes" in out


def test_usage_counts_ok_failed_discarded_and_refusal():
    log = [{"engine": "E1", "response": "{}"}, {"engine": "E1", "error": "500: x"},
           {"engine": "E2", "stop_reason": "refusal"}, {"engine": "E2", "kind": "discarded", "reason": "형식"}]
    assert ai_usage(log) == {"E1": {"ok": 1, "failed": 1, "discarded": 0},
                             "E2": {"ok": 0, "failed": 1, "discarded": 1}}


@pytest.mark.parametrize("env,code", [
    ({"HWCOPILOT_USE_AI": "0"}, "off_flag"),
    ({"HWCOPILOT_USE_AI": "1"}, "no_key"),
    ({"HWCOPILOT_USE_AI": "1", "ANTHROPIC_API_KEY": "not-an-anthropic-key"}, "bad_key"),
])
def test_reason_codes_are_fixed(monkeypatch, env, code):
    pytest.importorskip("anthropic")
    for k in ("HWCOPILOT_USE_AI", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
              "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(llm_mod, "_has_cli_profile", lambda: False)
    s = ai_summary()
    assert s["ai"] == "off" and s["reason_code"] == code
    assert set(s) == {"ai", "reason_code", "gateway", "features"}
    assert set(s["features"]) == {"ai_3d", "ai_cad", "build123d"}


def test_client_error_keeps_exception_text_out_of_status(monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    secret = "sk-ant-SECRET-KEY-VALUE-0123456789 https://gw.example.internal/v1"
    monkeypatch.setenv("HWCOPILOT_USE_AI", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" + "x" * 40)

    def boom(*a, **k):
        raise RuntimeError(secret)

    monkeypatch.setattr(anthropic, "Anthropic", boom)
    m = LLM()
    assert not m.available() and m.reason_code == "client_error"
    assert secret not in m.reason and secret not in m.status()
    assert secret not in json.dumps(ai_summary(m))


def test_api_meta_has_no_secrets(tmp_path, monkeypatch):
    pytest.importorskip("starlette")
    from test_web import Client
    secret_key, secret_url = "sk-ant-SECRET-" + "y" * 40, "https://secret-gateway.example.internal/v1"
    monkeypatch.setenv("HWCOPILOT_DATA_DIR", str(tmp_path / "webdata"))
    monkeypatch.setenv("HWCOPILOT_USE_AI", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret_key)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", secret_url)
    from hwcopilot.web import app as webapp
    r = Client(webapp.make_app()).get("/api/meta")
    body = r.content.decode("utf-8") if isinstance(r.content, bytes) else str(r.content)
    data = json.loads(body)
    assert data["gateway"] is True and data["ai"] in ("on", "off")
    assert secret_key not in body and secret_url not in body and "sk-ant" not in body
    assert "ai_status" not in data   # 옛 칸(꺼진 이유 원문)은 더 내지 않는다
