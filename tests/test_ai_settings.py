"""지시 3 — 생각의 깊이: AI 호출 기록(effort·시간·토큰), 엔진별 설정, reasoning 칸, 시간 예산.
실제 API 는 부르지 않는다: LLM 의 client 를 가짜로 바꿔 요청 인자와 기록만 본다."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from hwcopilot.llm import LLM

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
          "additionalProperties": False}


class FakeMessages:
    def __init__(self, text: str = '{"ok": true}', stop: str = "end_turn", usage: Any = "default") -> None:
        self.text, self.stop = text, stop
        self.usage = SimpleNamespace(input_tokens=120, output_tokens=30, cache_read_input_tokens=7) \
            if usage == "default" else usage
        self.calls: list[dict[str, Any]] = []

    def create(self, **kw: Any) -> Any:
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop, content=[SimpleNamespace(type="text", text=self.text)],
                               usage=self.usage, model=kw.get("model"), _request_id="req_test")


def fake_llm(**kw: Any) -> tuple[LLM, FakeMessages]:
    llm = LLM(enabled=False)
    msgs = FakeMessages(**kw)
    llm.enabled = True
    llm._client = SimpleNamespace(beta=SimpleNamespace(messages=msgs))
    llm._server_fallback = False
    return llm, msgs


# ------------------------------------------------------------------ 3-A 계측
def test_json_logs_effort_time_tokens():
    llm, _msgs = fake_llm()
    log: list[dict[str, Any]] = []
    out = llm.json(system="s", prompt="p", schema=SCHEMA, engine="E2", log=log, effort="high")
    assert out == {"ok": True}
    e = log[-1]
    assert e["effort"] == "high"
    assert isinstance(e["duration_ms"], int) and e["duration_ms"] >= 0
    assert (e["input_tokens"], e["output_tokens"], e["cache_read_input_tokens"]) == (120, 30, 7)
    assert "error" not in e and "kind" not in e


def test_json_without_usage_still_logs():
    llm, _msgs = fake_llm(usage=None)
    log: list[dict[str, Any]] = []
    llm.json(system="s", prompt="p", schema=SCHEMA, engine="E1", log=log)
    assert log[-1]["input_tokens"] is None and "duration_ms" in log[-1]


def test_max_tokens_marked_truncated():
    llm, _msgs = fake_llm(text='{"ok": tr', stop="max_tokens")
    log: list[dict[str, Any]] = []
    assert llm.json(system="s", prompt="p", schema=SCHEMA, engine="E3", log=log) is None
    assert log[-1]["error"] == "truncated"
    assert log[-1]["output_tokens"] == 30


def test_cite_logs_effort_time_tokens_and_truncation():
    llm, _msgs = fake_llm(text="인용 답")
    log: list[dict[str, Any]] = []
    out = llm.cite(pdf_bytes=b"%PDF", prompt="p", engine="E4", log=log)
    assert out and out["text"] == "인용 답"
    assert log[-1]["effort"] and log[-1]["input_tokens"] == 120 and "duration_ms" in log[-1]
    llm2, _ = fake_llm(text="잘린", stop="max_tokens")
    log2: list[dict[str, Any]] = []
    assert llm2.cite(pdf_bytes=b"%PDF", prompt="p", engine="E4", log=log2) is None
    assert log2[-1]["error"] == "truncated"


# ------------------------------------------------------------------ 3-B 설정 파일
import json  # noqa: E402

import pytest  # noqa: E402

from hwcopilot import llm as llm_mod  # noqa: E402


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    """설정 파일을 임시 파일로 바꾼다. 쓰고 나면 캐시를 비워 다른 시험에 새지 않게."""
    path = tmp_path / "ai_settings.json"

    def write(cfg: dict[str, Any]) -> None:
        path.write_text(json.dumps(cfg), encoding="utf-8")
        llm_mod.ai_settings.cache_clear()
        llm_mod.settings_for.cache_clear()

    monkeypatch.setattr(llm_mod, "SETTINGS_FILE", path)
    yield write
    llm_mod.ai_settings.cache_clear()
    llm_mod.settings_for.cache_clear()


def test_settings_change_effort(settings_file):
    settings_file({"default": {"effort": "medium", "max_tokens": 1000, "timeout_s": 50},
                   "engines": {"E2": {"effort": "high"}, "E6.cad_code": {"effort": "low", "timeout_s": 9}}})
    llm, msgs = fake_llm()
    llm.json(system="s", prompt="p", schema=SCHEMA, engine="E2")
    llm.json(system="s", prompt="p", schema=SCHEMA, engine="E6", purpose="cad_code")
    llm.json(system="s", prompt="p", schema=SCHEMA, engine="E9")
    got = [(c["output_config"]["effort"], c["max_tokens"], c["timeout"]) for c in msgs.calls]
    assert got == [("high", 1000, 50.0), ("low", 1000, 9.0), ("medium", 1000, 50.0)]
    # 값을 바꾸면 같은 엔진의 effort 가 바뀐다
    settings_file({"default": {"effort": "medium"}, "engines": {"E2": {"effort": "low"}}})
    llm.json(system="s", prompt="p", schema=SCHEMA, engine="E2")
    assert msgs.calls[-1]["output_config"]["effort"] == "low"
    # 명시 인자는 설정보다 우선 (예전 호출 방식과 호환)
    llm.json(system="s", prompt="p", schema=SCHEMA, engine="E2", effort="high")
    assert msgs.calls[-1]["output_config"]["effort"] == "high"


def test_settings_bad_effort_falls_back_to_medium(settings_file):
    settings_file({"default": {"effort": "max"}})
    assert llm_mod.settings_for("E1")["effort"] == "medium"


def test_shipped_settings_file_is_valid():
    cfg = llm_mod.ai_settings()
    for key, v in cfg["engines"].items():
        assert v.get("effort", "medium") in llm_mod.EFFORTS, key
    assert llm_mod.settings_for("E2")["effort"] == "high"
    assert llm_mod.settings_for("E6", "cad_code")["effort"] == "high"
    assert llm_mod.settings_for("E9")["effort"] == "low"


def test_run_tools_uses_settings(settings_file):
    settings_file({"default": {"effort": "medium", "max_tokens": 777, "timeout_s": 40},
                   "engines": {"E15": {"effort": "low"}}})
    llm, msgs = fake_llm()
    out = llm.run_tools(system="s", prompt="p", tools=[], handlers={}, final_schema=SCHEMA, engine="E15")
    assert out == {"ok": True}
    assert {(c["output_config"]["effort"], c["max_tokens"], c["timeout"]) for c in msgs.calls} == {("low", 777, 40.0)}


# ------------------------------------------------------------------ 3-C 호출부에 effort 문자열 없음
def test_no_effort_literal_in_call_sites():
    """effort 는 data/ai_settings.json 에서만 정한다. 호출부에 effort="..." 를 쓰면 설정을 바꿔도 안 바뀐다."""
    import re
    from pathlib import Path

    root = Path(llm_mod.__file__).resolve().parent
    pat = re.compile(r"""effort\s*=\s*["']""")
    hits = [f"{p.relative_to(root)}:{i}" for p in root.rglob("*.py")
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if pat.search(line)]
    assert hits == []


def test_call_sites_pick_their_purpose(settings_file):
    """E6 의 세 호출이 각자 용도 설정을 쓰는지 (용도별 effort 를 다르게 두고 확인)."""
    settings_file({"default": {"effort": "medium"},
                   "engines": {"E6.cad_params": {"effort": "low"}, "E6.cad_code": {"effort": "high"}}})
    assert llm_mod.settings_for("E6", "cad_params")["effort"] == "low"
    assert llm_mod.settings_for("E6", "cad_code")["effort"] == "high"
    assert llm_mod.settings_for("E6", "cad_fix")["effort"] == "medium"


# ------------------------------------------------------------------ 3-D reasoning 칸 → Decision 근거에만
from hwcopilot.engines.e0_orchestrator import Orchestrator  # noqa: E402
from hwcopilot.graph.store import ProjectGraph  # noqa: E402
from hwcopilot.site.adapter import to_design  # noqa: E402

REASON = "설명의 '카메라로 촬영' 은 목록에 없는 기능이라 camera 블록이 필요하다고 판단했다"


class OneEngineLLM:
    """정한 엔진에만 답을 주는 가짜 AI (API 호출 없음)."""

    def __init__(self, engine, reply):
        self.engine, self.reply = engine, reply

    def available(self):
        return True

    def json(self, *, log=None, **kw):
        if kw.get("engine") != self.engine:
            return None
        if log is not None:
            log.append({"engine": self.engine, "prompt": kw.get("prompt"), "schema": kw.get("schema")})
        return self.reply


def _run(llm):
    g = ProjectGraph("t")
    Orchestrator(g, llm).start("카메라로 촬영하는 장애물 피하는 로봇카, 예산 15만원", {"today": "2026-11-30"})
    return g


def _ai_note_decisions(g):
    return [d for d in g.by_type("Decision") if "AI 근거:" in str(d.get("why"))]


def test_e2_reasoning_goes_to_decision_only():
    reply = {"reasoning": REASON + " " * 3 + "x" * 900,
             "blocks": [{"role": "camera_module", "name": "카메라", "why": "촬영"}]}
    llm = OneEngineLLM("E2", reply)
    g = _run(llm)
    assert any(b["role"] == "camera_module" for b in g.by_type("FunctionBlock"))
    ds = [d for d in _ai_note_decisions(g) if d.get("by") == "E2"]
    assert ds and REASON in ds[0]["why"]
    assert len(ds[0]["why"].split("AI 근거: ", 1)[1]) <= 600          # 600자로 자른다
    # 판단 근거는 화면 본문(화면용 JSON)과 블록 노드에는 싣지 않는다
    assert REASON not in str(to_design(g, "p1", "카메라 로봇카"))
    assert not any(REASON in str(b) for b in g.by_type("FunctionBlock"))
    # 스키마 맨 앞 칸이 reasoning (먼저 생각하고 답하게)
    sent = next(e["schema"] for e in g.ai_log if e.get("engine") == "E2" and e.get("schema"))
    assert list(sent["properties"])[0] == "reasoning" and "reasoning" in sent["required"]


def test_e2_reply_without_reasoning_still_works():
    g = _run(OneEngineLLM("E2", {"blocks": [{"role": "camera_module", "name": "카메라", "why": "촬영"}]}))
    assert any(b["role"] == "camera_module" for b in g.by_type("FunctionBlock"))
    assert not [d for d in _ai_note_decisions(g) if d.get("by") == "E2"]


def test_e14_reasoning_goes_to_decision():
    class E14LLM(OneEngineLLM):
        def json(self, *, log=None, **kw):
            if kw.get("engine") != "E14":
                return None
            enum = kw["schema"]["properties"]["hazards"]["items"]["properties"]["hazard"]["enum"]
            assert list(kw["schema"]["properties"])[0] == "reasoning"
            return {"reasoning": "실외 주행이라 넘어짐 위험을 더 본다", "hazards": [{"hazard": enum[0], "reason": "시험"}]}

    g = _run(E14LLM("E14", None))
    ds = [d for d in _ai_note_decisions(g) if d.get("by") == "E14"]
    assert ds and "넘어짐 위험" in ds[0]["why"]


def test_reasoning_note_handles_missing_and_blank():
    from hwcopilot.llm import reasoning_note
    assert reasoning_note(None) == "" and reasoning_note({"reasoning": "  "}) == ""
    assert reasoning_note({"reasoning": "a\n b"}) == " | AI 근거: a b"


# ------------------------------------------------------------------ 3-E 300초 예산
def _budget_cfg(**budget):
    return {"default": {"effort": "medium", "timeout_s": 120},
            "engines": {"E15": {"effort": "high", "timeout_s": 90}, "E2": {"effort": "high"},
                        "E9": {"effort": "low", "timeout_s": 60}, "E14": {"effort": "high"}},
            "budget": {"budget_s": 300, "reserve_s": 40, "expected_s": {"low": 10, "medium": 25, "high": 60},
                       "downgrade": {"effort": "low", "timeout_s": 45},
                       "downgrade_order": ["E9", "E1", "E14", "E2", "E15"], **budget}}


def test_budget_downgrades():
    from hwcopilot.llm import plan_budget
    cfg = _budget_cfg()
    # 예상: E15 60 + E2 60 + E14 2×60 + E1 25 + E9 10 = 275, + 여유 40 = 315 > 300
    r = plan_budget({"E15": 1, "E2": 1, "E14": 2, "E1": 1, "E9": 1}, cfg)
    assert r["before_s"] == 275 and not (r["before_s"] + 40 <= 300)
    # E9 는 이미 low 라 건너뛰고, E1(medium→low, 15초 절약) 으로 260 + 40 = 300 → 맞음
    assert r["downgraded"] == ["E1"] and r["fits"] and r["total_s"] == 260
    assert r["calls"]["E1"]["effort"] == "low" and r["calls"]["E1"]["timeout_s"] == 45
    assert r["calls"]["E15"]["effort"] == "high"                      # 설계자는 마지막까지 지킨다
    assert r["worst_s"] == 90 + 45 + 2 * 120 + 120 + 60


def test_budget_fits_without_change_and_reports_unfixable():
    from hwcopilot.llm import plan_budget
    ok = plan_budget({"E9": 3}, _budget_cfg())
    assert ok["fits"] and ok["downgraded"] == [] and ok["before_s"] == ok["total_s"] == 30
    bad = plan_budget({"E15": 10}, _budget_cfg(downgrade_order=["E2"]))   # 낮출 수 있는 것이 없으면 fits=False
    assert not bad["fits"] and bad["downgraded"] == []


def test_shipped_budget_fits_typical_generation():
    from hwcopilot.llm import plan_budget
    r = plan_budget()
    assert r["fits"] and not r["over_budget"], r
    assert r["calls"]["E15"]["effort"] == "high" and r["calls"]["E14"]["effort"] == "high"


def test_budget_never_downgrades_safety():
    """안전 위험 판단(E14)은 downgrade_order 에 넣어도, 시간이 모자라도 낮추지 않는다. 넘으면 over_budget."""
    from hwcopilot.llm import plan_budget
    cfg = _budget_cfg(downgrade_order=["E14", "E2"])
    r = plan_budget({"E14": 5, "E2": 1}, cfg)          # 5×60 + 60 = 360 → E2 를 낮춰도 300+10+40 = 350 > 300
    assert "E14" not in r["downgraded"] and r["calls"]["E14"]["effort"] == "high"
    assert r["downgraded"] == ["E2"] and r["over_budget"] and not r["fits"]
    shipped = plan_budget({"E14": 10})
    assert shipped["calls"]["E14"]["effort"] == "high" and shipped["over_budget"]
