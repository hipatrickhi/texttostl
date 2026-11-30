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
