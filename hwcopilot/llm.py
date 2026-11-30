"""AI(Claude) 호출 래퍼.

- 기본은 꺼져 있다. 환경변수 HWCOPILOT_USE_AI=1 이고 anthropic 패키지와 인증이 있을 때만 켜진다.
  꺼져 있으면 각 엔진은 규칙 기반 대체 경로로 동작한다.
- 출력은 JSON 스키마로 고정(structured outputs)하고, 받은 값은 "제안"일 뿐이다.
  반영 여부는 검증 관문(E13)이 정한다.
- 모든 호출은 graph.ai_log 에 남는다 (E12 AI 사용 내역서의 원천).

켜는 법 (API 키는 코드나 git 에 넣지 않는다):
  1) pip install anthropic          (pyproject 의 ai 추가 의존성)
  2) 프로젝트 맨 위 폴더의 .env 파일(.gitignore 에 들어 있음)에
         ANTHROPIC_API_KEY=sk-ant-...
         HWCOPILOT_USE_AI=1
     를 적거나, 같은 이름의 환경변수를 설정한다. 이미 있는 환경변수가 .env 보다 우선한다.
  3) python -m hwcopilot.llm          (설정 확인)   /   python -m hwcopilot.llm --ping   (실제로 한 번 호출)
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from functools import lru_cache
from pathlib import Path
from typing import Any


DEFAULT_MODEL = "claude-opus-5-5"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
_ENV_PREFIXES = ("ANTHROPIC_", "HWCOPILOT_")


def load_env_file(path: Path = ENV_FILE) -> list[str]:
    """.env 의 ANTHROPIC_*·HWCOPILOT_* 값을 환경변수로 읽는다 (이미 설정된 값은 덮지 않음). 읽은 이름 목록."""
    if not path.is_file():
        return []
    loaded = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().removeprefix("export ").strip(), value.strip().strip('"').strip("'")
        if key.startswith(_ENV_PREFIXES) and value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


load_env_file()

# Claude 를 직접 쓰지 않고 게이트웨이(중계 서비스)를 거칠 때: ANTHROPIC_BASE_URL = 게이트웨이 주소,
# 키는 ANTHROPIC_API_KEY(x-api-key 헤더) 또는 ANTHROPIC_AUTH_TOKEN(Bearer 헤더). 게이트웨이가 모델 이름을
# 다르게 부르면 HWCOPILOT_AI_MODEL 로 바꾼다. SDK 가 ANTHROPIC_BASE_URL 을 스스로 읽는다.
MODEL = os.environ.get("HWCOPILOT_AI_MODEL") or DEFAULT_MODEL
FALLBACK_BETA = "server-side-fallback-2026-07-01"
_LOG = logging.getLogger("hwcopilot.llm")

# ai_log 항목의 error 코드 (예외 메시지가 아닌 고정 어휘). kind 칸이 없는 항목 = 실제 API 호출 1회.
ERR_REFUSAL = "refusal"       # stop_reason == "refusal"
ERR_BAD_JSON = "bad_json"     # 응답을 JSON 으로 읽지 못함
ERR_TRUNCATED = "truncated"   # stop_reason == "max_tokens" (응답이 잘림)

# AI 가 꺼진 이유: 공개 응답(/api/meta, 화면)에는 이 고정 코드·문장만 싣는다. 예외 원문은 서버 로그에만.
REASONS = {
    "off_flag": "AI 꺼짐 (HWCOPILOT_USE_AI=1 이 아님)",
    "no_package": "anthropic 패키지가 없음 (pip install anthropic)",
    "no_key": "API 키가 없음 (.env 또는 환경변수 ANTHROPIC_API_KEY)",
    "bad_key": "Anthropic 키(sk-ant-)가 아님 — 게이트웨이 주소 ANTHROPIC_BASE_URL 이 필요합니다 (키를 보내지 않았습니다)",
    "client_error": "AI 클라이언트를 만들지 못함 (자세한 내용은 서버 로그)",
}

SETTINGS_FILE = Path(__file__).resolve().parent / "data" / "ai_settings.json"
EFFORTS = ("low", "medium", "high")


@lru_cache(maxsize=1)
def ai_settings() -> dict[str, Any]:
    """data/ai_settings.json (한 번만 읽는다. 시험에서 바꾸면 ai_settings.cache_clear(); settings_for.cache_clear())."""
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def settings_for(engine: str, purpose: str = "") -> dict[str, Any]:
    """엔진(·용도)의 호출 설정 {effort, max_tokens, timeout_s}. default → 엔진 → '엔진.용도' 순서로 덮는다."""
    cfg = ai_settings()
    out = dict(cfg.get("default") or {})
    eng = cfg.get("engines") or {}
    for key in ([engine, f"{engine}.{purpose}"] if purpose else [engine]):
        out.update({k: v for k, v in (eng.get(key) or {}).items() if not k.startswith("_")})
    if out.get("effort") not in EFFORTS:
        out["effort"] = "medium"
    out["max_tokens"] = int(out.get("max_tokens") or 16000)
    out["timeout_s"] = float(out.get("timeout_s") or 120)
    return out


class LLM:
    def __init__(self, enabled: bool | None = None) -> None:
        if enabled is None:
            enabled = os.environ.get("HWCOPILOT_USE_AI") == "1"
        self.enabled = enabled
        self._client = None
        self.reason_code = "" if enabled else "off_flag"
        if self.enabled:
            try:
                import anthropic
            except ImportError:
                self._off("no_package")
                return
            key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
            if not (key or os.environ.get("ANTHROPIC_PROFILE") or _has_cli_profile()):
                self._off("no_key")
                return
            if key and not key.startswith("sk-ant-") and not os.environ.get("ANTHROPIC_BASE_URL"):
                # Anthropic 키가 아닌데 주소가 기본값이면 키를 엉뚱한 서버(api.anthropic.com)로 보내게 된다
                self._off("bad_key")
                return
            try:
                self._client = anthropic.Anthropic()
            except Exception as e:  # noqa: BLE001 - 인증 설정이 깨졌으면 규칙 기반으로
                _LOG.warning("AI 클라이언트를 만들지 못함: %s", e)   # 원문은 서버 로그에만
                self._off("client_error")
        # 서버 측 거절 대체(fallbacks)는 Claude API 기능이라 게이트웨이가 모르면 400 → 한 번 빼고 다시 보낸다
        self._server_fallback = True

    def _off(self, code: str) -> None:
        self.enabled, self.reason_code = False, code

    @property
    def reason(self) -> str:
        """꺼진 이유 (고정 문장). 켜져 있으면 빈 문자열."""
        return REASONS.get(self.reason_code, "")

    def available(self) -> bool:
        return self.enabled and self._client is not None

    def status(self) -> str:
        via = os.environ.get("ANTHROPIC_BASE_URL")
        return (f"켜짐 (모델 {MODEL}" + (", 게이트웨이 사용" if via else "") + ")") if self.available() else self.reason

    def _create(self, **params: Any) -> Any:
        """beta.messages.create. 게이트웨이가 400 을 내면 fallbacks·beta 를 빼고 한 번 더 보낸다(400 은 과금 안 됨).
        그 재시도가 성공할 때만 fallbacks 를 끈다 — 재시도도 400 이면 원인이 fallbacks 가 아니므로(예: tools 거부)
        설정은 그대로 두고 오류를 올린다. 오류 문구는 게이트웨이마다 달라 보지 않는다."""
        import anthropic
        if self._server_fallback:
            try:
                return self._client.beta.messages.create(  # type: ignore[union-attr]
                    betas=[FALLBACK_BETA], fallbacks="default", **params)
            except anthropic.BadRequestError as e:
                if not os.environ.get("ANTHROPIC_BASE_URL"):
                    raise                          # Claude API 직접 연결이면 진짜 요청 오류
                resp = self._client.beta.messages.create(**params)  # type: ignore[union-attr]  # 400 이면 그대로 올라감
                self._server_fallback = False
                self.fallback_note = f"게이트웨이가 서버 측 대체(fallbacks)를 받지 않음: {e.message}"[:300]
                return resp
        return self._client.beta.messages.create(**params)  # type: ignore[union-attr]

    def json(self, *, system: str, prompt: str, schema: dict[str, Any], engine: str,
             log: list[dict[str, Any]] | None = None, effort: str | None = None,
             purpose: str = "") -> dict[str, Any] | None:
        """스키마에 맞는 JSON 하나를 돌려준다. 실패/거절이면 None.
        effort·max_tokens·timeout 은 data/ai_settings.json 의 (engine, purpose) 설정. effort 를 넘기면 그 값이 우선."""
        if not self.available():
            return None
        import anthropic

        st = settings_for(engine, purpose)
        effort = effort or st["effort"]

        entry: dict[str, Any] = {"engine": engine, "model": MODEL, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "effort": effort, "system": system, "prompt": prompt}
        t0 = time.monotonic()
        try:
            resp = self._create(
                model=MODEL,
                max_tokens=st["max_tokens"],
                timeout=st["timeout_s"],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                system=system,
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIStatusError as e:
            entry["error"] = f"{e.status_code}: {e.message}"
            _append(log, _timed(entry, t0))
            return None
        except anthropic.APIConnectionError as e:
            entry["error"] = f"connection: {e}"
            _append(log, _timed(entry, t0))
            return None
        except anthropic.AnthropicError as e:  # 인증 정보를 못 찾음 등 — 엔진은 규칙 기반으로 계속
            entry["error"] = f"client: {e}"
            _append(log, _timed(entry, t0))
            return None

        _timed(entry, t0)
        entry["request_id"] = getattr(resp, "_request_id", None)
        entry["stop_reason"] = resp.stop_reason
        entry.update(usage_fields(resp))
        _served_by(entry, resp)
        if resp.stop_reason == "refusal":
            entry["error"] = ERR_REFUSAL
            _append(log, entry)
            return None
        text = "".join(b.text for b in resp.content if b.type == "text")
        entry["response"] = text
        if resp.stop_reason == "max_tokens":   # 출력 상한에서 잘린 JSON — 조용히 버리지 않고 기록
            entry["error"] = ERR_TRUNCATED
            _append(log, entry)
            return None
        try:
            out = json.loads(text)
        except json.JSONDecodeError:
            entry["error"] = ERR_BAD_JSON
            out = None
        _append(log, entry)
        return out

    def run_tools(self, **kwargs: Any) -> dict[str, Any] | None:
        """도구를 쓰며 생각한 뒤 구조화 출력 하나. 실패면 None. 본문은 llm_tools.run_tools."""
        from .llm_tools import run_tools
        return run_tools(self, **kwargs)

    def cite(self, *, pdf_bytes: bytes, prompt: str, engine: str,
             log: list[dict[str, Any]] | None = None, effort: str | None = None,
             purpose: str = "") -> dict[str, Any] | None:
        """PDF 를 인용 기능을 켜고 읽힌다. {"text", "citations": [{"cited_text", "page"}]} 또는 None.
        인용은 구조화 출력과 같은 요청에 쓸 수 없으므로 여기서는 output_config.format 을 쓰지 않는다."""
        if not self.available():
            return None
        import base64

        import anthropic

        st = settings_for(engine, purpose)
        effort = effort or st["effort"]

        entry: dict[str, Any] = {"engine": engine, "model": MODEL, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "effort": effort, "prompt": prompt, "document": f"PDF {len(pdf_bytes)} bytes",
                                 "citations": True}
        t0 = time.monotonic()
        try:
            resp = self._create(
                model=MODEL,
                max_tokens=st["max_tokens"],
                timeout=st["timeout_s"],
                output_config={"effort": effort},
                messages=[{"role": "user", "content": [
                    {"type": "document", "citations": {"enabled": True},
                     "source": {"type": "base64", "media_type": "application/pdf",
                                "data": base64.standard_b64encode(pdf_bytes).decode("ascii")}},
                    {"type": "text", "text": prompt},
                ]}],
            )
        except anthropic.AnthropicError as e:   # API 오류·연결 오류·인증 정보 없음
            entry["error"] = str(e)
            _append(log, _timed(entry, t0))
            return None
        _timed(entry, t0)
        entry["request_id"] = getattr(resp, "_request_id", None)
        entry["stop_reason"] = resp.stop_reason
        entry.update(usage_fields(resp))
        _served_by(entry, resp)
        if resp.stop_reason == "refusal":
            entry["error"] = ERR_REFUSAL
            _append(log, entry)
            return None
        if resp.stop_reason == "max_tokens":   # 잘린 인용 답 — 일부만 읽힌 표를 쓰지 않는다
            entry["error"] = ERR_TRUNCATED
            entry["response"] = "".join(b.text for b in resp.content if b.type == "text")
            _append(log, entry)
            return None
        text_parts, cites = [], []
        for b in resp.content:
            if b.type != "text":
                continue
            text_parts.append(b.text)
            for c in getattr(b, "citations", None) or []:
                if getattr(c, "type", "") == "page_location":
                    cites.append({"cited_text": c.cited_text, "page": c.start_page_number})
        entry["response"] = "".join(text_parts)
        entry["n_citations"] = len(cites)
        _append(log, entry)
        return {"text": "".join(text_parts), "citations": cites}


def ai_summary(llm: LLM | None = None) -> dict[str, Any]:
    """배포의 AI 상태 요약 (/api/meta). 키·주소·예외 원문은 담지 않는다."""
    import importlib.util
    llm = llm or LLM()
    on = llm.available()
    return {
        "ai": "on" if on else "off",
        "reason_code": None if on else (llm.reason_code or "client_error"),
        "gateway": bool(os.environ.get("ANTHROPIC_BASE_URL")),
        "features": {"ai_3d": os.environ.get("HWCOPILOT_AI_3D") == "1",
                     "ai_cad": os.environ.get("HWCOPILOT_AI_CAD") == "1",
                     "build123d": importlib.util.find_spec("build123d") is not None},
    }


def entry_outcome(entry: dict[str, Any]) -> str | None:
    """ai_log 항목 하나의 결과: ok / failed / discarded, 또는 세지 않음(None).
    kind 칸이 없는 항목 = 실제 API 호출 1회 → 답을 받았으면 ok, 오류·거절·해석 실패면 failed.
    kind 가 있는 기록: discarded → discarded, cached(이전 성공 답을 다시 씀) → ok, 나머지(tool_turn·overridden 등) → None."""
    kind = entry.get("kind")
    if kind == "discarded":
        return "discarded"
    if kind == "cached":
        return "ok"
    if kind:
        return None
    if entry.get("error") or entry.get("stop_reason") == "refusal":
        return "failed"
    # 도구를 쓰는 대화(llm_tools.run_tools)의 중간 요청은 답 대신 도구 요청(stop_reason tool_use)을 받는다 — 성공
    if "response" not in entry and entry.get("stop_reason") != "tool_use":
        return "failed"
    return "ok"


def ai_usage(log: list[dict[str, Any]] | None) -> dict[str, dict[str, int]]:
    """엔진별 AI 호출 통계 {engine: {ok, failed, discarded}} (ai_log 순서대로). 세지 않는 기록만 있는 엔진은 빠진다."""
    out: dict[str, dict[str, int]] = {}
    for e in log or []:
        outcome = entry_outcome(e)
        if outcome is None:
            continue
        c = out.setdefault(str(e.get("engine") or "?"), {"ok": 0, "failed": 0, "discarded": 0})
        c[outcome] += 1
    return out


def _append(log: list[dict[str, Any]] | None, entry: dict[str, Any]) -> None:
    if log is not None:
        log.append(entry)


def plan_budget(active: dict[str, int] | None = None, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """생성 한 번의 AI 시간 예산 (Vercel 함수 300초). 순수 함수 — 요청 경로에는 아직 끼우지 않았다.

    active   = {"엔진" 또는 "엔진.용도": 호출 수}. 없으면 설정의 budget.typical_calls (웹 생성 한 번의 보통 호출).
    settings = ai_settings() 와 같은 모양 (시험용). 호출 하나의 예상 시간 = budget.expected_s[effort] (timeout_s 를 넘지 않게).
    예상 합 + reserve_s(규칙 엔진·CAD 등 AI 밖 시간) 가 budget_s 를 넘으면 downgrade_order 순서대로
    effort 를 downgrade.effort(low) 로, timeout_s 를 downgrade.timeout_s 이하로 낮춘다.
    안전 판단(budget.never_downgrade, 기본 E14)은 downgrade_order 에 들어 있어도 낮추지 않는다 — 시간 때문에
    안전 위험 판단을 얕게 만들지 않는다. 나머지를 다 낮춰도 넘으면 over_budget=True.
    돌려줌: {budget_s, reserve_s, total_s(낮춘 뒤 예상), before_s, worst_s(모든 호출이 timeout 까지), fits, over_budget,
             downgraded:[키], calls:{키: {n, effort, timeout_s, expected_s}}}."""
    cfg = settings if settings is not None else ai_settings()
    b = cfg.get("budget") or {}
    limit, reserve = float(b.get("budget_s", 300)), float(b.get("reserve_s", 0))
    exp = {"low": 10.0, "medium": 25.0, "high": 60.0, **(b.get("expected_s") or {})}
    low = {"effort": "low", "timeout_s": 45.0, **(b.get("downgrade") or {})}
    active = dict(active if active is not None else b.get("typical_calls") or {})
    protected = set(b.get("never_downgrade", ["E14"])) | {"E14"}   # 안전 판단은 설정에서 빠져도 지킨다

    def resolve(key: str) -> dict[str, Any]:
        out = dict(cfg.get("default") or {})
        eng = cfg.get("engines") or {}
        parts = key.split(".", 1)
        for k in ([parts[0], key] if len(parts) == 2 else [key]):
            out.update({kk: vv for kk, vv in (eng.get(k) or {}).items() if not kk.startswith("_")})
        out["effort"] = out.get("effort") if out.get("effort") in EFFORTS else "medium"
        out["timeout_s"] = float(out.get("timeout_s") or 120)
        return out

    calls = {k: {"n": int(n), **{x: resolve(k)[x] for x in ("effort", "timeout_s")}} for k, n in active.items() if n}

    def total() -> float:
        s = 0.0
        for c in calls.values():
            c["expected_s"] = min(float(exp.get(c["effort"], 25.0)), c["timeout_s"])
            s += c["n"] * c["expected_s"]
        return s

    before = total()
    downgraded = []
    for key in b.get("downgrade_order") or []:
        if total() + reserve <= limit:
            break
        c = calls.get(key)
        if c is None or key in protected or key.split(".", 1)[0] in protected:
            continue
        new_t = min(c["timeout_s"], float(low["timeout_s"]))
        if min(float(exp.get(low["effort"], 25.0)), new_t) >= c["expected_s"]:
            continue   # 낮춰도 예상 시간이 줄지 않는다 (이미 low) — 그대로 둔다
        c["effort"], c["timeout_s"] = low["effort"], new_t
        downgraded.append(key)
    after = total()
    return {"budget_s": limit, "reserve_s": reserve, "before_s": round(before, 1), "total_s": round(after, 1),
            "worst_s": round(sum(c["n"] * c["timeout_s"] for c in calls.values()), 1),
            "fits": after + reserve <= limit, "over_budget": after + reserve > limit, "downgraded": downgraded,
            "calls": calls}


REASONING_MAX = 600


def reasoning_note(ai: Any) -> str:
    """판단 호출의 reasoning 칸 → Decision 근거에 붙일 꼬리 (" | AI 근거: …"). 없거나 비면 "".
    reasoning 은 ai_log(응답 원문)와 Decision 근거에만 남기고 화면 본문에는 싣지 않는다."""
    r = ai.get("reasoning") if isinstance(ai, dict) else None
    r = " ".join(str(r).split())[:REASONING_MAX] if r else ""
    return f" | AI 근거: {r}" if r else ""


def _timed(entry: dict[str, Any], t0: float) -> dict[str, Any]:
    """요청에 걸린 시간 (오류여도 남긴다)."""
    entry["duration_ms"] = int((time.monotonic() - t0) * 1000)
    return entry


def usage_fields(resp: Any) -> dict[str, Any]:
    """응답 usage 의 토큰 수 (없으면 None). ai_log 의 공통 칸 — json()·cite()·run_tools 가 같이 쓴다."""
    u = getattr(resp, "usage", None)
    return {k: getattr(u, k, None) if u is not None else None
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens")}


def _served_by(entry: dict[str, Any], resp: Any) -> None:
    """거절 시 다른 모델이 대신 답했으면(server-side fallback) 실제로 답한 모델을 기록한다 (AI 사용 내역서용)."""
    served = getattr(resp, "model", None)
    if served and served != MODEL:
        entry["served_by"] = served


def _has_cli_profile() -> bool:
    """`ant auth login` 으로 만든 인증 프로필이 있는가 (SDK 가 자동으로 읽는다)."""
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "anthropic"
    return home.is_dir() and any(home.iterdir())


def write_env_values(values: dict[str, str], path: Path = ENV_FILE) -> None:
    """.env 의 해당 줄만 바꾸고(없으면 덧붙임) 나머지 줄·주석은 그대로 둔다."""
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    left = dict(values)
    for i, raw in enumerate(lines):
        key = raw.split("=", 1)[0].strip().removeprefix("export ").strip()
        if "=" in raw and not raw.lstrip().startswith("#") and key in left:
            lines[i] = f"{key}={left.pop(key)}"
    lines += [f"{k}={v}" for k, v in left.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _set_key() -> int:
    """키를 화면에 보이지 않게 입력받아 .env 에 저장한다 (채팅·명령 기록에 남지 않게)."""
    import getpass
    try:
        key = getpass.getpass("Anthropic API 키를 붙여 넣고 Enter (입력해도 화면에 보이지 않습니다): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n입력이 취소되었습니다. 일반 터미널(VS Code 터미널, PowerShell)에서 다시 실행하세요.")
        return 1
    if not key.startswith("sk-ant-") or len(key) < 40 or any(c.isspace() for c in key):
        print("키 형식이 아닙니다 (sk-ant- 로 시작하고 공백이 없어야 함). 저장하지 않았습니다.")
        return 1
    write_env_values({"ANTHROPIC_API_KEY": key, "HWCOPILOT_USE_AI": "1"})
    os.environ["ANTHROPIC_API_KEY"] = key
    os.environ.setdefault("HWCOPILOT_USE_AI", "1")
    print(f"저장했습니다: {ENV_FILE} (git 에 올라가지 않는 파일)")
    return 0


def _main(argv: list[str]) -> int:
    """python -m hwcopilot.llm [--set-key] [--ping] — AI 연결 상태 확인.
    --set-key 는 키를 숨김 입력으로 받아 .env 에 저장하고, --ping 은 실제로 아주 짧은 요청을 한 번 보낸다(과금됨)."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--set-key" in argv:
        code = _set_key()
        if code:
            return code
    llm = LLM()
    print(f"모델: {MODEL}")
    print(f".env: {ENV_FILE} ({'있음' if ENV_FILE.is_file() else '없음'})")
    print(f"HWCOPILOT_USE_AI: {os.environ.get('HWCOPILOT_USE_AI', '(없음)')}")
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        v = os.environ.get(name, "")
        if v or name == "ANTHROPIC_API_KEY":
            print(f"{name}: {'설정됨' if v else '(없음)'}")   # 키 값은 일부도 찍지 않는다
    print(f"게이트웨이 사용: {'예' if os.environ.get('ANTHROPIC_BASE_URL') else '아니오'}")
    print(f"상태: {llm.status()}")
    if "--ping" not in argv:
        return 0 if llm.available() else 1
    if not llm.available():
        return 1
    log: list[dict[str, Any]] = []
    out = llm.json(system="연결 확인용이다. 요청대로 짧게 답한다.", prompt='{"ok": true} 를 그대로 돌려줘.',
                   schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
                           "additionalProperties": False},
                   engine="ping", log=log)
    e = log[-1] if log else {}
    if out and out.get("ok") is True:
        print(f"호출 성공: request_id={e.get('request_id')}" + (f", 응답 모델 {e['served_by']}" if e.get("served_by") else ""))
        print("서버 측 거절 대체(fallbacks): " + ("사용" if llm._server_fallback else
                                              f"끔 — {getattr(llm, 'fallback_note', '')}"))
        return 0
    print(f"호출 실패: {e.get('error') or e.get('stop_reason') or '응답을 읽지 못함'}")
    return 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
