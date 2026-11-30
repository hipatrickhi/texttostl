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
