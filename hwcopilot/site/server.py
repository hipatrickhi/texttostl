"""웹사이트 서버: formlab 화면(frontend/) + 하드웨어 엔진을 한 주소에서 띄운다.

  /                         formlab 화면 (frontend/dist, `cd frontend && npm run build` 로 만든다)
  /api/designs/generate     POST {prompt, budget} → 엔진 실행 → 줄 단위 JSON 스트림 (status… → done | error)
  /api/designs/projects     GET  이 브라우저가 만든 설계 목록 (쿠키 formlab_session 기준)
  /api/designs/projects/ID  GET  설계 하나
  /api/designs/projects/ID/chat    POST {message, context_refs[]} → 줄 단위 JSON (status… → answer|question|proposal|error)
                                   GET  대화 기록 + 되돌릴 수 있는 버전(rev) 목록
  /api/designs/projects/ID/apply   POST {proposal_id} → 미리본 변경 적용, 화면 JSON 갱신
  /api/designs/projects/ID/revert  POST {rev} → 그 버전의 설계 상태로 정확히 복원
  (대화 라우트는 모두 쿠키 소유자만. 남의 설계는 404)
  나머지 /api/…, /p/ID, /static/…   엔진 웹 앱(hwcopilot.web.app) 그대로 — 상세 화면, STL 등 파일 받기, 답변·변경

실행: python -m hwcopilot.site  (개발 때 화면은 `cd frontend && npm run dev` 가 5173 에서 /api 를 여기로 넘긴다)
환경변수:
  HWCOPILOT_DATA_DIR        프로젝트·산출물 저장 폴더 (엔진 웹 앱과 같이 씀, 기본 ./webdata)
  HWCOPILOT_FRONTEND_DIST   화면 빌드 폴더 (기본 <저장소>/frontend/dist)
  HWCOPILOT_CREATE_PER_HOUR IP 하나가 한 시간에 만들 수 있는 설계 수 (기본 20, 엔진 웹 앱과 같은 값)
  HWCOPILOT_TRUST_PROXY=1   프록시 뒤에서 X-Forwarded-For 로 접속 IP 를 읽음
프로세스 하나로 돌린다: 요청 제한과 엔진 웹 앱의 프로젝트 잠금이 프로세스 메모리에 있다.
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..web import service, store
from ..web.app import app as engine_app
from .adapter import to_design

log = logging.getLogger("hwcopilot.site")

DIST = Path(os.environ.get("HWCOPILOT_FRONTEND_DIST")
            or Path(__file__).resolve().parents[2] / "frontend" / "dist")
COOKIE = "formlab_session"
# formlab 은 "텍스트 → STL" 화면이므로 3D 프린터가 있다고 보고 시작한다 (출력 부품을 설계하게).
DEFAULT_ANSWERS = {"equipment": ["fdm", "soldering", "multimeter"]}
FAILURE = "설계를 완료하지 못했어요. 다시 시도해 주세요. 계속되면 관리자에게 알려 주세요."
PROGRESS = itertools.cycle([
    "요구사항과 기능 블록을 정리하고 있어요.",
    "부품을 고르고 배선을 짜고 있어요.",
    "출력할 부품의 형상과 STL 을 만들고 있어요.",
    "배치와 조립 순서를 확인하고 있어요.",
])
CREATE_PER_HOUR = int(os.environ.get("HWCOPILOT_CREATE_PER_HOUR", "20"))
_hits: dict[str, deque] = defaultdict(deque)
_index_lock = threading.Lock()


# ---------------------------------------------------------------- 저장 (DATA_DIR/formlab)
def _dir(name: str) -> Path:
    d = store.data_dir() / "formlab" / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _owner(request: Request) -> tuple[str, str | None]:
    """(소유자 키, 새로 발급한 쿠키 값 또는 None). 로그인 없이 브라우저 쿠키로 '내 설계'를 묶는다."""
    token = request.cookies.get(COOKIE) or ""
    fresh = None
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", token):
        token = fresh = secrets.token_urlsafe(24)
    return hashlib.sha256(f"session:{token}".encode()).hexdigest(), fresh


def _with_cookie(resp: Response, fresh: str | None, request: Request) -> Response:
    if fresh:
        resp.set_cookie(COOKIE, fresh, max_age=31_536_000, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")
    return resp


def _client_ip(request: Request) -> str:
    if os.environ.get("HWCOPILOT_TRUST_PROXY") == "1":
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "?"


def _rate_limited(ip: str) -> bool:
    now, q = time.time(), _hits[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= CREATE_PER_HOUR:
        return True
    q.append(now)
    return False


def _brief(prompt: str, budget: str) -> str:
    """formlab 의 예산 선택('20만~40만원')을 엔진이 읽는 문장('예산 40만원')으로 붙인다."""
    nums = re.findall(r"(\d+(?:\.\d+)?)\s*만", budget or "")
    if nums and "예산" not in prompt:
        return f"{prompt}, 예산 {nums[-1]}만원"
    return prompt


def _save_design(pid: str, design: dict[str, Any], prompt: str, owner: str, created: str) -> dict[str, Any]:
    """화면용 설계 JSON 저장 (designs/<ID>.json). 소유자는 파일에만 두고 돌려주는 값에는 싣지 않는다."""
    project = {"id": pid, "prompt": prompt, "design": design, "created_at": created}
    _write_json(_dir("designs") / f"{pid}.json", {**project, "owner": owner})
    return project


def _build(prompt: str, budget: str, owner: str) -> dict[str, Any]:
    res = service.create(_brief(prompt, budget), DEFAULT_ANSWERS)
    pid = res["id"]
    graph, _ = store.load(pid)
    design = to_design(graph, pid, prompt, ai=True)    # AI 가 켜져 있을 때만 Claude 가 3D 개념 모델을 그린다
    created = datetime.now(timezone.utc).isoformat(timespec="seconds")
    project = _save_design(pid, design, prompt, owner, created)
    with _index_lock:
        path = _dir("owners") / f"{owner}.json"
        rows = _read_json(path, [])
        rows.insert(0, {"id": pid, "title": design["title"], "created_at": created})
        _write_json(path, rows[:200])
    return project


SCENE_NOTE = "3D 개념 모델은 바꾸기 전 부품 기준이에요 (Claude 가 그린 장면을 유지했어요)."


def refresh_design(pid: str, graph: Any) -> dict[str, Any] | None:
    """그래프가 바뀐 뒤(대화 적용·복원) 화면 JSON 을 다시 만든다. 소유자·요청 문장·만든 시각은 그대로.
    AI 는 부르지 않는다. 처음에 Claude 가 3D 장면을 그렸으면 그 장면을 유지하고 '이전 부품 기준' 이라고 적는다."""
    path = _dir("designs") / f"{pid}.json"
    rec = _read_json(path, None)
    if not rec:
        return None
    design = to_design(graph, pid, rec.get("prompt", ""), ai=False)
    old = rec.get("design") or {}
    ai_scene = any(e.get("engine") == "SITE-3D" and not e.get("error") and not e.get("kind")
                   and e.get("stop_reason") != "refusal" for e in graph.ai_log)
    if ai_scene and old.get("primitives"):
        design["primitives"] = old["primitives"]
        if old.get("dimensions"):
            design["dimensions"] = old["dimensions"]
        design["scene_note"] = SCENE_NOTE
    return _save_design(pid, design, rec.get("prompt", ""), rec["owner"], rec.get("created_at", ""))


# ---------------------------------------------------------------- formlab API
def _line(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


async def generate(request: Request) -> Response:
    owner, fresh = _owner(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    prompt = str(body.get("prompt") or "").strip()[:2000]
    budget = str(body.get("budget") or "")[:80]
    if len(prompt) < 5:
        return _with_cookie(JSONResponse({"error": "만들고 싶은 것을 5자 이상 적어 주세요."}, 400), fresh, request)
    if _rate_limited(_client_ip(request)):
        return _with_cookie(JSONResponse({"error": "설계 요청이 많아요. 잠시 후 다시 시도해 주세요."}, 429), fresh, request)

    async def events() -> AsyncIterator[str]:
        yield _line({"type": "status", "message": "요구사항을 정리하고 있어요."})
        task = asyncio.ensure_future(run_in_threadpool(_build, prompt, budget, owner))
        while True:
            done, _ = await asyncio.wait({task}, timeout=4)
            if done:
                break
            yield _line({"type": "status", "message": next(PROGRESS)})
        try:
            project = task.result()
        except service.UserError as e:
            yield _line({"type": "error", "message": str(e)})
            return
        except Exception:
            log.exception("design generation failed")
            yield _line({"type": "error", "message": FAILURE})
            return
        yield _line({"type": "done", "project": project})

    resp = StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
    return _with_cookie(resp, fresh, request)


async def list_projects(request: Request) -> Response:
    owner, fresh = _owner(request)
    rows = await run_in_threadpool(_read_json, _dir("owners") / f"{owner}.json", [])
    return _with_cookie(JSONResponse({"projects": rows[:40]}, headers={"Cache-Control": "no-store"}), fresh, request)


async def get_project(request: Request) -> Response:
    owner, fresh = _owner(request)
    pid = request.path_params["pid"]
    rec = None
    if store.valid_id(pid):
        rec = await run_in_threadpool(_read_json, _dir("designs") / f"{pid}.json", None)
    if not rec or rec.get("owner") != owner:
        return _with_cookie(JSONResponse({"error": "이 브라우저에서 저장한 설계를 찾을 수 없어요."}, 404), fresh, request)
    rec.pop("owner", None)
    return _with_cookie(JSONResponse({"project": rec}, headers={"Cache-Control": "no-store"}), fresh, request)


# ---------------------------------------------------------------- 대화로 묻고 고치기
CHAT_PER_HOUR = int(os.environ.get("HWCOPILOT_CHAT_PER_HOUR", "120"))
_chat_hits: dict[str, deque] = defaultdict(deque)
NOT_FOUND = "이 브라우저에서 저장한 설계를 찾을 수 없어요."
CHAT_FAILURE = "답을 만들지 못했어요. 다시 시도해 주세요."


def _chat_limited(ip: str) -> bool:
    now, q = time.time(), _chat_hits[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= CHAT_PER_HOUR:
        return True
    q.append(now)
    return False


def _owned(pid: str, owner: str) -> dict[str, Any] | None:
    """이 브라우저(쿠키)가 만든 설계면 화면 기록, 아니면 None (남의 설계는 '없음' 과 같게 404)."""
    if not store.valid_id(pid) or not store.exists(pid):
        return None
    rec = _read_json(_dir("designs") / f"{pid}.json", None)
    return rec if rec and rec.get("owner") == owner else None


async def _body(request: Request) -> dict[str, Any]:
    try:
        b = await request.json()
    except Exception:
        b = {}
    return b if isinstance(b, dict) else {}


def _public_proposal(prev: dict[str, Any]) -> dict[str, Any]:
    keep = ("ok", "base_rev", "after_rev", "ops_text", "parts_changed", "nets", "bindings", "new_issues",
            "new_safety_issues", "resolved_issues", "bom_total_krw", "bom_diff_krw", "reason")
    return {k: prev[k] for k in keep if k in prev}


def _chat_turn(pid: str, message: str, refs: list[str]) -> dict[str, Any]:
    from ..agent.chat import turn
    from ..llm import LLM
    from ..web import chatlog
    with store.locked(pid):
        g, runs = store.load(pid)
        n_ai = len(g.ai_log)
        history = chatlog.recent(pid, 10)
        chatlog.append(pid, {"role": "user", "text": message, "refs": refs, "rev": g.rev})
        res = turn(g, message, refs, history, LLM())
        if len(g.ai_log) != n_ai:          # AI 호출 기록만 늘었다 (설계 rev 는 그대로)
            store.save(pid, g, runs)
        out: dict[str, Any] = {k: res[k] for k in ("kind", "text", "options", "recommend", "source") if k in res}
        if res.get("proposal"):
            out["proposal"] = _public_proposal(res["proposal"])
            if res["kind"] == "proposal":
                out["proposal_id"] = chatlog.save_proposal(pid, res["proposal"])
        chatlog.append(pid, {"role": "assistant", **out, "rev": g.rev})
    return out


async def chat(request: Request) -> Response:
    owner, fresh = _owner(request)
    pid = request.path_params["pid"]
    if not await run_in_threadpool(_owned, pid, owner):
        return _with_cookie(JSONResponse({"error": NOT_FOUND}, 404), fresh, request)
    body = await _body(request)
    message = str(body.get("message") or "").strip()[:1000]
    raw_refs = body.get("context_refs")
    refs = [r[:40] for r in raw_refs if isinstance(r, str)][:5] if isinstance(raw_refs, list) else []
    if not message:
        return _with_cookie(JSONResponse({"error": "메시지를 적어 주세요."}, 400), fresh, request)
    if _chat_limited(_client_ip(request)):
        return _with_cookie(JSONResponse({"error": "요청이 많아요. 잠시 후 다시 시도해 주세요."}, 429), fresh, request)

    async def events() -> AsyncIterator[str]:
        yield _line({"type": "status", "message": "설계를 살펴보고 있어요."})
        task = asyncio.ensure_future(run_in_threadpool(_chat_turn, pid, message, refs))
        while True:
            done, _ = await asyncio.wait({task}, timeout=4)
            if done:
                break
            yield _line({"type": "status", "message": "바뀌는 부분을 미리 계산하고 있어요."})
        try:
            out = task.result()
        except Exception:
            log.exception("chat turn failed")
            yield _line({"type": "error", "text": CHAT_FAILURE})
            return
        yield _line({**out, "type": out["kind"]})

    resp = StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
    return _with_cookie(resp, fresh, request)


def _apply(pid: str, prop_id: str) -> dict[str, Any]:
    from ..agent.apply import apply_proposal
    new, info = apply_proposal(pid, prop_id)
    project = refresh_design(pid, new)
    return {"ok": True, "rev": info["rev"], "mode": info["mode"], "note": info["note"], "project": project}


async def apply_change(request: Request) -> Response:
    from ..agent.apply import ApplyFailed, StaleProposal
    owner, fresh = _owner(request)
    pid = request.path_params["pid"]
    if not await run_in_threadpool(_owned, pid, owner):
        return _with_cookie(JSONResponse({"error": NOT_FOUND}, 404), fresh, request)
    prop_id = str((await _body(request)).get("proposal_id") or "")[:64]
    try:
        out = await run_in_threadpool(_apply, pid, prop_id)
    except KeyError:
        return _with_cookie(JSONResponse({"error": "그 제안을 찾을 수 없어요."}, 404), fresh, request)
    except (StaleProposal, ApplyFailed) as e:
        return _with_cookie(JSONResponse({"error": str(e)[:600]}, 409), fresh, request)
    except Exception:
        log.exception("apply failed")
        return _with_cookie(JSONResponse({"error": CHAT_FAILURE}, 500), fresh, request)
    return _with_cookie(JSONResponse(out), fresh, request)


def _restore(pid: str, rev: int) -> dict[str, Any]:
    from ..engines.e13_verify import Gate
    from ..graph.store import restore_patch
    from ..web import chatlog
    with store.locked(pid):
        g, runs = store.load(pid)
        snap = chatlog.get_snapshot(pid, rev)
        if snap is None:
            raise KeyError(rev)
        before = g.rev
        chatlog.save_snapshot(pid, g)                    # 복원 전 상태로도 다시 돌아올 수 있게
        res = Gate(g).submit(restore_patch(g, snap, rationale=f"rev {rev} 시점으로 복원 (대화)"))
        if not res.ok:
            raise ValueError(res.errors_text())
        store.save(pid, g, runs)
        same = g.state_hash() == snap["hash"]
        chatlog.append(pid, {"role": "system", "kind": "restored", "to_rev": rev, "rev_before": before,
                             "rev_after": g.rev, "exact": same})
    project = refresh_design(pid, g)
    return {"ok": True, "rev": g.rev, "restored_to": rev, "exact": same, "project": project,
            "warnings": [i["message"] for i in res.issues if i.get("severity") == "warning"][:5]}


async def revert(request: Request) -> Response:
    owner, fresh = _owner(request)
    pid = request.path_params["pid"]
    if not await run_in_threadpool(_owned, pid, owner):
        return _with_cookie(JSONResponse({"error": NOT_FOUND}, 404), fresh, request)
    raw = (await _body(request)).get("rev")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return _with_cookie(JSONResponse({"error": "rev 는 0 이상 정수여야 해요."}, 400), fresh, request)
    try:
        out = await run_in_threadpool(_restore, pid, raw)
    except KeyError:
        return _with_cookie(JSONResponse({"error": "그 버전은 저장돼 있지 않아요."}, 404), fresh, request)
    except ValueError:
        return _with_cookie(JSONResponse({"error": "검사를 통과하지 못해 복원하지 않았어요."}, 409), fresh, request)
    except Exception:
        log.exception("restore failed")
        return _with_cookie(JSONResponse({"error": CHAT_FAILURE}, 500), fresh, request)
    return _with_cookie(JSONResponse(out), fresh, request)


def _history(pid: str) -> dict[str, Any]:
    from ..web import chatlog
    g, _ = store.load(pid)
    return {"messages": chatlog.history(pid)[-200:], "versions": chatlog.snapshot_revs(pid), "rev": g.rev}


async def chat_history(request: Request) -> Response:
    owner, fresh = _owner(request)
    pid = request.path_params["pid"]
    if not await run_in_threadpool(_owned, pid, owner):
        return _with_cookie(JSONResponse({"error": NOT_FOUND}, 404), fresh, request)
    out = await run_in_threadpool(_history, pid)
    return _with_cookie(JSONResponse(out, headers={"Cache-Control": "no-store"}), fresh, request)


async def settings(request: Request) -> Response:
    """formlab 화면이 처음에 읽는 공개 설정. 서버에 따로 둔 값이 없으면 화면 기본값(content.ts)을 쓴다."""
    return JSONResponse({"values": {}})


# ---------------------------------------------------------------- 화면 (frontend/dist)
NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>Formlab</title>
<p style="font:16px sans-serif;margin:40px">화면이 아직 빌드되지 않았어요.
<code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code> 후 다시 열어 주세요.
개발 중이면 <code>npm run dev</code> 로 <a href="http://localhost:5173">localhost:5173</a> 을 여세요.</p>"""


async def index(request: Request) -> Response:
    page = DIST / "index.html"
    if not page.exists():
        return HTMLResponse(NOT_BUILT, status_code=503)
    return FileResponse(page, headers={"Cache-Control": "no-cache"})


def _root_file(name: str) -> Route:
    async def serve(request: Request) -> Response:
        p = DIST / name
        return FileResponse(p) if p.exists() else Response(status_code=404)
    return Route(f"/{name}", serve)


def make_app() -> Starlette:
    routes = [
        Route("/api/designs/generate", generate, methods=["POST"]),
        Route("/api/designs/projects", list_projects),
        Route("/api/designs/projects/{pid}", get_project),
        Route("/api/designs/projects/{pid}/chat", chat, methods=["POST"]),
        Route("/api/designs/projects/{pid}/chat", chat_history, methods=["GET"]),
        Route("/api/designs/projects/{pid}/apply", apply_change, methods=["POST"]),
        Route("/api/designs/projects/{pid}/revert", revert, methods=["POST"]),
        Route("/api/settings", settings),
        Route("/", index),
        Mount("/assets", app=StaticFiles(directory=DIST / "assets", check_dir=False), name="assets"),
        _root_file("favicon.svg"),
        Mount("/", app=engine_app),        # 엔진 웹 앱: /api/p/…, /api/health, /p/ID, /static/…
    ]
    return Starlette(routes=routes)


app = make_app()
