"""도구 호출 반복 (설계자 E15 용). LLM.run_tools 가 이 함수에 위임한다.

흐름: Claude 가 도구(tool_use)를 부르면 handlers 로 실행해 tool_result 로 돌려준다. 더 부르지 않거나 max_turns 에
닿으면 마지막 턴에서 도구 사용을 끄고(tool_choice none) final_schema 구조화 출력으로 초안을 받는다.
(도구 턴에는 format 을 쓰지 않는다 — 같은 요청에 tools 와 format 을 함께 받는지 게이트웨이마다 확인 못 함.)

ai_log 약속 (다른 엔진·문서와 함께 씀):
  - 모델 요청 1회 = kind 없는 일반 항목 {engine, model, turn, effort, request_id, stop_reason, tokens, duration_ms,
    input_tokens, output_tokens, cache_read_input_tokens (llm.usage_fields — json()·cite() 와 같은 칸),
    response?(마지막 턴), error?}. system·prompt 전문은 turn 0 에만. → "AI 호출 수" 로 센다.
  - 도구 실행 1회 = {engine, kind:"tool_turn", turn, tool, ok, duration_ms} → 세지 않는다.
  - 시간 상한으로 요청을 보내지 않았으면 {engine, kind:"skipped", turn, reason} → 세지 않는다.
실패(400 포함)·거절·잘림·JSON 파싱 실패·시간 초과면 None — 엔진은 규칙 경로로 간다.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

# main 의 llm.py ERR_REFUSAL / ERR_BAD_JSON / ERR_TRUNCATED 와 같은 값. 병합하면 그 상수를 import 해서 쓴다.
ERR_REFUSAL = "refusal"
ERR_BAD_JSON = "bad_json"
ERR_TRUNCATED = "truncated"

MAX_RESULT_CHARS = 12000   # 도구 결과 하나가 문맥을 다 차지하지 않게
FINAL_ASK = "지금까지 확인한 내용으로 최종 설계 초안을 스키마에 맞춰 내 주세요. 도구는 더 쓰지 않습니다."


def _usage(resp: Any) -> dict[str, int] | None:
    u = getattr(resp, "usage", None)
    if u is None:
        return None
    return {"input": getattr(u, "input_tokens", 0) or 0, "output": getattr(u, "output_tokens", 0) or 0}


def _run_handler(handlers: dict[str, Callable[[Any], Any]], name: str, args: Any) -> tuple[str, bool]:
    fn = handlers.get(name)
    if fn is None:
        return json.dumps({"error": f"없는 도구: {name}"}, ensure_ascii=False), False
    try:
        out = fn(args)
    except Exception as e:  # noqa: BLE001 - 도구 오류는 Claude 에게 돌려줄 결과
        return json.dumps({"error": f"{name} 실행 오류: {type(e).__name__}"}, ensure_ascii=False), False
    text = json.dumps(out, ensure_ascii=False, default=str)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + " …(잘림)"
    return text, not (isinstance(out, dict) and "error" in out)


def run_tools(llm: Any, *, system: str, prompt: str, tools: list[dict[str, Any]],
              handlers: dict[str, Callable[[Any], Any]], final_schema: dict[str, Any], engine: str,
              log: list[dict[str, Any]] | None = None, max_turns: int = 8, deadline_s: float | None = None,
              effort: str | None = None, max_tokens: int | None = None, purpose: str = "") -> dict[str, Any] | None:
    """도구를 쓰며 생각한 뒤 final_schema 에 맞는 dict 를 돌려준다. 실패면 None.
    max_turns = 도구를 쓸 수 있는 턴 수 (마지막 구조화 출력 턴은 따로). deadline_s = 전체 시간 상한(초).
    effort·max_tokens·요청당 timeout 은 data/ai_settings.json 의 (engine, purpose) 설정 (넘긴 인자가 우선)."""
    if not llm.available():
        return None
    import anthropic

    from .llm import MODEL, settings_for

    st = settings_for(engine, purpose)
    effort = effort or st["effort"]
    max_tokens = max_tokens or st["max_tokens"]

    start = time.monotonic()
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]

    def add(entry: dict[str, Any]) -> None:
        if log is not None:
            log.append(entry)

    def call(turn: int, final: bool) -> Any:
        """모델 요청 1회. 실패면 기록하고 None."""
        params: dict[str, Any] = {"model": MODEL, "max_tokens": max_tokens, "system": system, "messages": messages,
                                  "tools": tools, "output_config": {"effort": effort}}
        if final:
            params["tool_choice"] = {"type": "none"}
            params["output_config"] = {"effort": effort, "format": {"type": "json_schema", "schema": final_schema}}
        params["timeout"] = st["timeout_s"]
        if deadline_s is not None:
            left = deadline_s - (time.monotonic() - start)
            if left <= 1:
                add({"engine": engine, "kind": "skipped", "turn": turn, "reason": "시간 상한"})
                return None
            params["timeout"] = min(left, st["timeout_s"])
        entry: dict[str, Any] = {"engine": engine, "model": MODEL, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "turn": turn, "effort": effort, "final": final}
        if turn == 0:
            entry.update(system=system, prompt=prompt)
        t0 = time.monotonic()
        resp = None
        try:
            resp = llm._create(**params)
        except anthropic.APIStatusError as e:   # 400(게이트웨이가 tools 를 거부 등)도 여기 — 규칙 경로로
            entry["error"] = f"{e.status_code}: {e.message}"[:300]
        except anthropic.APITimeoutError:
            entry["error"] = "timeout"
        except anthropic.APIConnectionError as e:
            entry["error"] = f"connection: {e}"[:300]
        except anthropic.AnthropicError as e:
            entry["error"] = f"client: {e}"[:300]
        entry["duration_ms"] = int((time.monotonic() - t0) * 1000)
        if resp is not None:
            from .llm import usage_fields
            entry.update(request_id=getattr(resp, "_request_id", None), stop_reason=resp.stop_reason,
                         tokens=_usage(resp), **usage_fields(resp))   # tokens 는 예전 칸 (호환), 나머지는 공통 칸
            if resp.stop_reason == "refusal":
                entry["error"] = ERR_REFUSAL
            elif resp.stop_reason == "max_tokens":
                entry["error"] = ERR_TRUNCATED
        add(entry)
        return None if "error" in entry else (resp, entry)

    turn = 0
    for turn in range(max_turns):
        got = call(turn, final=False)
        if got is None:
            return None
        resp, entry = got
        uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
        if resp.stop_reason != "tool_use" or not uses:
            # 도구 없이 답했다 — 그 답은 버리고 같은 문맥에서 구조화 출력으로 다시 받는다
            entry["response"] = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")[:2000]
            break
        results = []
        for b in uses:
            t0 = time.monotonic()
            text, ok = _run_handler(handlers, b.name, b.input)
            add({"engine": engine, "kind": "tool_turn", "turn": turn, "tool": b.name, "ok": ok,
                 "duration_ms": int((time.monotonic() - t0) * 1000)})
            r: dict[str, Any] = {"type": "tool_result", "tool_use_id": b.id, "content": text}
            if not ok:
                r["is_error"] = True
            results.append(r)
        messages.append({"role": "assistant", "content": resp.content})   # tool_use·thinking 블록을 그대로
        messages.append({"role": "user", "content": results})             # 병렬 호출 결과는 한 메시지에

    if messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
        messages[-1]["content"] = messages[-1]["content"] + [{"type": "text", "text": FINAL_ASK}]
    got = call(turn + 1, final=True)
    if got is None:
        return None
    resp, entry = got
    text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    entry["response"] = text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        entry["error"] = ERR_BAD_JSON
        return None
