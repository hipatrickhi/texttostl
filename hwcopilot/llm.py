"""AI(Claude) 호출 래퍼.

- 기본은 꺼져 있다. 환경변수 HWCOPILOT_USE_AI=1 이고 anthropic 패키지와 인증이 있을 때만 켜진다.
  꺼져 있으면 각 엔진은 규칙 기반 대체 경로로 동작한다.
- 출력은 JSON 스키마로 고정(structured outputs)하고, 받은 값은 "제안"일 뿐이다.
  반영 여부는 검증 관문(E13)이 정한다.
- 모든 호출은 graph.ai_log 에 남는다 (E12 AI 사용 내역서의 원천).
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

MODEL = "claude-opus-5-5"


class LLM:
    def __init__(self, enabled: bool | None = None) -> None:
        if enabled is None:
            enabled = os.environ.get("HWCOPILOT_USE_AI") == "1"
        self.enabled = enabled
        self._client = None
        if self.enabled:
            try:
                import anthropic  # noqa: F401
                self._client = anthropic.Anthropic()
            except Exception:  # 패키지 없음/인증 없음 -> 규칙 기반으로
                self.enabled = False

    def available(self) -> bool:
        return self.enabled and self._client is not None

    def json(self, *, system: str, prompt: str, schema: dict[str, Any], engine: str,
             log: list[dict[str, Any]] | None = None, effort: str = "medium") -> dict[str, Any] | None:
        """스키마에 맞는 JSON 하나를 돌려준다. 실패/거절이면 None."""
        if not self.available():
            return None
        import anthropic

        entry: dict[str, Any] = {"engine": engine, "model": MODEL, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "system": system, "prompt": prompt}
        try:
            resp = self._client.beta.messages.create(  # type: ignore[union-attr]
                model=MODEL,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                system=system,
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIStatusError as e:
            entry["error"] = f"{e.status_code}: {e.message}"
            _append(log, entry)
            return None
        except anthropic.APIConnectionError as e:
            entry["error"] = f"connection: {e}"
            _append(log, entry)
            return None

        entry["request_id"] = getattr(resp, "_request_id", None)
        entry["stop_reason"] = resp.stop_reason
        if resp.stop_reason == "refusal":
            _append(log, entry)
            return None
        text = "".join(b.text for b in resp.content if b.type == "text")
        entry["response"] = text
        _append(log, entry)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None


def _append(log: list[dict[str, Any]] | None, entry: dict[str, Any]) -> None:
    if log is not None:
        log.append(entry)
