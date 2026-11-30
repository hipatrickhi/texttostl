"""하드웨어 AI 코파일럿 웹 서버 (Starlette, ASGI).

실행:  uvicorn hwcopilot.web.app:app --port 8000      (또는 python -m hwcopilot.web)
환경변수:
  HWCOPILOT_DATA_DIR      프로젝트·산출물 저장 폴더 (기본 ./webdata). 배포에서는 영구 디스크에 둔다.
  HWCOPILOT_USE_AI=1      Claude 사용 (ANTHROPIC_API_KEY 필요, 사용료 발생). 기본은 규칙 기반만.
  HWCOPILOT_CREATE_PER_HOUR   IP 하나가 한 시간에 만들 수 있는 프로젝트 수 (기본 20)
  HWCOPILOT_POST_PER_MIN      IP 하나의 분당 변경 요청 수 (기본 60)
  HWCOPILOT_TRUST_PROXY=1 프록시(Render 등) 뒤에서 X-Forwarded-For 로 접속 IP 를 읽음
"""
from __future__ import annotations

import logging
import os
import time
import traceback
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Awaitable, Callable

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..services import artifacts
from . import service, store

log = logging.getLogger("hwcopilot.web")
STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 512 * 1024
MIME = {"stl": "model/stl", "step": "model/step", "stp": "model/step", "3mf": "model/3mf", "dxf": "image/vnd.dxf",
        "svg": "image/svg+xml", "png": "image/png", "py": "text/x-python", "ino": "text/plain", "h": "text/plain",
        "c": "text/plain", "cpp": "text/plain", "ini": "text/plain", "yaml": "text/plain", "json": "application/json",
        "md": "text/markdown", "toml": "text/plain", "log": "text/plain", "csv": "text/csv", "txt": "text/plain"}
INLINE = {"svg", "png", "md", "toml", "txt", "ino", "h", "c", "cpp", "ini", "yaml", "json", "py", "log", "csv"}

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; "
       "img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; object-src 'none'; "
       "base-uri 'self'; form-action 'self'; frame-ancestors 'none'")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# ---------------------------------------------------------------- 요청 제한 (메모리, 프로세스 하나 기준)
class RateLimiter:
    def __init__(self) -> None:
        self.hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def allow(self, bucket: str, ip: str, limit: int, window_s: float) -> bool:
        q = self.hits[(bucket, ip)]
        now = time.monotonic()
        while q and now - q[0] > window_s:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


limiter = RateLimiter()


def client_ip(request: Request) -> str:
    if os.environ.get("HWCOPILOT_TRUST_PROXY") == "1":
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
    return request.client.host if request.client else "?"


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.method in ("POST", "PUT", "DELETE"):
            if int(request.headers.get("content-length") or 0) > MAX_BODY:
                return JSONResponse({"error": "요청이 너무 큽니다."}, status_code=413)
            if not limiter.allow("post", client_ip(request), _env_int("HWCOPILOT_POST_PER_MIN", 60), 60):
                return JSONResponse({"error": "요청이 너무 잦습니다. 잠시 뒤 다시 해 주세요."}, status_code=429)
        resp = await call_next(request)
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"      # 프로젝트 링크(열쇠)가 외부로 새지 않게
        resp.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp


# ---------------------------------------------------------------- 도우미
async def _json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception as e:  # noqa: BLE001
        raise service.UserError("JSON 본문이 필요합니다.") from e
    if not isinstance(body, dict):
        raise service.UserError("JSON 객체가 필요합니다.")
    return body


def _pid(request: Request) -> str:
    pid = request.path_params["pid"]
    if not store.exists(pid):
        raise KeyError(pid)
    return pid


def api(fn: Callable[[Request], Awaitable[Any]]) -> Callable[[Request], Awaitable[Response]]:
    async def wrapper(request: Request) -> Response:
        try:
            out = await fn(request)
            return out if isinstance(out, Response) else JSONResponse(out)
        except service.UserError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except KeyError:
            return JSONResponse({"error": "찾을 수 없습니다. 링크를 확인해 주세요."}, status_code=404)
        except Exception:  # noqa: BLE001
            log.error("처리 중 오류\n%s", traceback.format_exc())
            return JSONResponse({"error": "서버 오류가 났습니다. 잠시 뒤 다시 해 주세요."}, status_code=500)
    return wrapper


# ---------------------------------------------------------------- API
@api
async def create_project(request: Request) -> Any:
    if not limiter.allow("create", client_ip(request), _env_int("HWCOPILOT_CREATE_PER_HOUR", 20), 3600):
        return JSONResponse({"error": "한 시간에 만들 수 있는 프로젝트 수를 넘었습니다."}, status_code=429)
    b = await _json(request)
    answers = b.get("answers") if isinstance(b.get("answers"), dict) else {}
    return await run_in_threadpool(service.create, str(b.get("brief", "")), answers)


@api
async def get_project(request: Request) -> Any:
    return await run_in_threadpool(service.view, _pid(request))


@api
async def delete_project(request: Request) -> Any:
    return {"deleted": await run_in_threadpool(service.delete, _pid(request))}


def _post(fn: Callable[..., Any], *keys: str) -> Callable[[Request], Awaitable[Response]]:
    @api
    async def handler(request: Request) -> Any:
        pid = _pid(request)
        b = await _json(request)
        kwargs = {k: b.get(k) for k in keys if k in b}
        return await run_in_threadpool(fn, pid, **kwargs)
    return handler


def _change_sync(pid: str, node_id: str = "", fields: Any = None) -> Any:
    if not isinstance(fields, dict):
        raise service.UserError("fields 는 {이름: 값} 이어야 합니다.")
    return service.change(pid, str(node_id), fields)


def _confirm_sync(pid: str, issue_id: str = "", by: str = "", role: str = "", note: str = "") -> Any:
    return service.confirm_safety(pid, str(issue_id), str(by or ""), str(role or ""), str(note or ""))


def _step_sync(pid: str, step_id: str = "", log: Any = None, value: Any = None, done: Any = False,
               by: Any = "", role: Any = "") -> Any:
    if value not in (None, ""):
        try:
            value = float(value)
        except (TypeError, ValueError) as e:
            raise service.UserError("잰 값은 숫자여야 합니다.") from e
    else:
        value = None
    return service.judge_step(pid, str(step_id), log if isinstance(log, str) and log.strip() else None, value,
                              bool(done), str(by or "")[:60], str(role or "")[:20])


def _record_sync(pid: str, test_id: str = "", log: Any = None, values: Any = None, unit: Any = None,
                 quantity: Any = None, condition: Any = None, n_samples: Any = None) -> Any:
    result = None
    if isinstance(values, list) and values:
        try:
            nums = [float(v) for v in values]
        except (TypeError, ValueError) as e:
            raise service.UserError("측정값은 숫자 목록이어야 합니다.") from e
        result = {"values": nums, "condition": (condition or "기본")}
        if quantity:
            result["quantity"] = str(quantity)
        if unit:
            result["unit"] = str(unit)
    ns = None
    if n_samples not in (None, ""):
        try:
            ns = int(n_samples)
        except (TypeError, ValueError) as e:
            raise service.UserError("표본 수는 정수여야 합니다.") from e
    return service.record_test(pid, str(test_id), log if isinstance(log, str) and log.strip() else None, result,
                               str(condition) if condition else None, ns)


def _revert_sync(pid: str, rev: Any = None, force: Any = False) -> Any:
    try:
        r = int(rev)
    except (TypeError, ValueError) as e:
        raise service.UserError("rev 번호가 필요합니다.") from e
    return service.revert(pid, r, bool(force))


@api
async def get_doc(request: Request) -> Any:
    text, ctype = await run_in_threadpool(service.doc, _pid(request), request.query_params.get("name", ""))
    return Response(text, media_type=f"{ctype}; charset=utf-8")


@api
async def get_wiring_svg(request: Request) -> Any:
    svg = await run_in_threadpool(service.wiring_svg, _pid(request))
    return Response(svg, media_type="image/svg+xml", headers={"Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'"})


@api
async def get_file(request: Request) -> Any:
    data, ref = await run_in_threadpool(service.artifact, _pid(request), request.path_params["sha"])
    fmt = (ref.get("format") or ref["name"].rsplit(".", 1)[-1]).lower()
    disp = "inline" if fmt in INLINE and request.query_params.get("download") != "1" else "attachment"
    safe_name = "".join(c for c in ref["name"] if c.isalnum() or c in "._-") or "file"
    mime = MIME.get(fmt, "application/octet-stream")
    if mime.startswith("text/") or mime in ("application/json", "image/svg+xml"):
        mime += "; charset=utf-8"
    return Response(data, media_type=mime, headers={
        "Content-Disposition": f'{disp}; filename="{safe_name}"',
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'"})


@api
async def get_export(request: Request) -> Any:
    data = await run_in_threadpool(service.export_zip, _pid(request))
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="hwcopilot_project.zip"'})


async def health(request: Request) -> Response:
    return JSONResponse({"ok": True})


async def meta(request: Request) -> Response:
    from ..llm import ai_summary
    # 배포에서 AI 가 켜져 있는지 확인하는 용도. 고정 코드만 싣는다 (키·주소·예외 원문 없음)
    s = ai_summary()
    # ai_enabled 는 옛 칸 (하위호환): ai == "on" 과 같다
    return JSONResponse({**s, "ai_enabled": s["ai"] == "on", "name": "하드웨어 AI 코파일럿"})


async def index(request: Request) -> Response:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


def make_app() -> Starlette:
    if not os.environ.get("HWCOPILOT_ARTIFACTS"):
        artifacts.configure(store.data_dir() / "artifacts")
    routes = [
        Route("/", index),
        Route("/p/{pid}", index),
        Route("/api/health", health),
        Route("/api/meta", meta),
        Route("/api/projects", create_project, methods=["POST"]),
        Route("/api/p/{pid}", get_project, methods=["GET"]),
        Route("/api/p/{pid}", delete_project, methods=["DELETE"]),
        Route("/api/p/{pid}/answer", _post(service.answer, "key", "value"), methods=["POST"]),
        Route("/api/p/{pid}/change", _post(_change_sync, "node_id", "fields"), methods=["POST"]),
        Route("/api/p/{pid}/message", _post(service.message, "text"), methods=["POST"]),
        Route("/api/p/{pid}/confirm", _post(_confirm_sync, "issue_id", "by", "role", "note"), methods=["POST"]),
        Route("/api/p/{pid}/step", _post(_step_sync, "step_id", "log", "value", "done", "by", "role"), methods=["POST"]),
        Route("/api/p/{pid}/record", _post(_record_sync, "test_id", "log", "values", "unit", "quantity",
                                           "condition", "n_samples"), methods=["POST"]),
        Route("/api/p/{pid}/revert", _post(_revert_sync, "rev", "force"), methods=["POST"]),
        Route("/api/p/{pid}/rerun", _post(service.rerun), methods=["POST"]),
        Route("/api/p/{pid}/doc", get_doc),
        Route("/api/p/{pid}/wiring.svg", get_wiring_svg),
        Route("/api/p/{pid}/file/{sha}", get_file),
        Route("/api/p/{pid}/export.zip", get_export),
        Mount("/static", app=StaticFiles(directory=STATIC), name="static"),
    ]
    return Starlette(routes=routes, middleware=[Middleware(SecurityHeaders)])


app = make_app()
