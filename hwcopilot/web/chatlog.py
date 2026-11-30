"""대화 기록 · 미리보기 제안 · 버전 스냅샷 저장소 (대화로 묻고 고치기).

- 대화: DATA_DIR/chats/<ID>.json — 항목을 추가만 한다 (고치거나 지우지 않는다).
- 제안(미리보기 결과): DATA_DIR/proposals/<ID>/<제안 ID>.json — 적용할 때 다시 읽는다.
- 스냅샷: DATA_DIR/snapshots/<ID>/<rev>.json — 적용 직전의 설계 상태(노드·연결·번호·프로필).
  정확 복원(graph.store.restore_patch)이 이것과의 차이로 패치를 만든다.
저장은 web/store.py 와 같이 임시 파일에 쓰고 바꿔 끼운다. 프로젝트 ID 는 store.valid_id 로 확인한다.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from ..graph.store import ProjectGraph
from . import store

PROPOSAL_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_lock = threading.Lock()


def _dir(*parts: str) -> Path:
    d = store.data_dir().joinpath(*parts)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _check(pid: str) -> None:
    if not store.valid_id(pid):
        raise KeyError(pid)


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write(path: Path, data: Any) -> None:
    store._write(path, json.dumps(data, ensure_ascii=False))


# ---------------------------------------------------------------- 대화
def append(pid: str, entry: dict[str, Any]) -> dict[str, Any]:
    """대화 항목 하나를 덧붙인다. 순번(seq)과 시각(time)을 붙여 돌려준다."""
    _check(pid)
    path = _dir("chats") / f"{pid}.json"
    with _lock:
        rows = _read(path, [])
        seq = (rows[-1].get("seq", len(rows)) + 1) if rows else 1
        row = {**entry, "seq": seq, "time": datetime.now().isoformat(timespec="seconds")}
        rows.append(row)
        _write(path, rows)
    return row


def history(pid: str) -> list[dict[str, Any]]:
    _check(pid)
    return _read(_dir("chats") / f"{pid}.json", [])


def recent(pid: str, n: int = 10) -> list[dict[str, Any]]:
    return history(pid)[-n:]


# ---------------------------------------------------------------- 제안
def new_proposal_id() -> str:
    return secrets.token_urlsafe(9)


def save_proposal(pid: str, proposal: dict[str, Any]) -> str:
    """제안 저장. 미리보기 산출물(_blobs: sha → 바이트, _index: 색인 키 → JSON 문자열)은 옆 폴더에 따로 둔다."""
    _check(pid)
    prop_id = proposal.get("id") or new_proposal_id()
    if not PROPOSAL_RE.match(prop_id):
        raise KeyError(prop_id)
    data = {k: v for k, v in proposal.items() if not k.startswith("_")}
    blobs, index = proposal.get("_blobs") or {}, proposal.get("_index") or {}
    if blobs or index:
        d = _dir("proposals", pid, prop_id)
        for sha, b in blobs.items():
            if re.fullmatch(r"[0-9a-f]{64}", sha):
                (d / sha).write_bytes(b)
        _write(d / "index.json", index)
    _write(_dir("proposals", pid) / f"{prop_id}.json", {**data, "id": prop_id})
    return prop_id


def proposal_blobs(pid: str, prop_id: str) -> tuple[dict[str, bytes], dict[str, str]]:
    """save_proposal 이 따로 둔 미리보기 산출물."""
    _check(pid)
    if not PROPOSAL_RE.match(prop_id or ""):
        return {}, {}
    d = store.data_dir() / "proposals" / pid / prop_id
    if not d.is_dir():
        return {}, {}
    blobs = {p.name: p.read_bytes() for p in d.iterdir() if re.fullmatch(r"[0-9a-f]{64}", p.name)}
    return blobs, _read(d / "index.json", {})


def get_proposal(pid: str, prop_id: str) -> dict[str, Any] | None:
    _check(pid)
    if not PROPOSAL_RE.match(prop_id or ""):
        return None
    return _read(_dir("proposals", pid) / f"{prop_id}.json", None)


# ---------------------------------------------------------------- 스냅샷
def snapshot_of(graph: ProjectGraph) -> dict[str, Any]:
    """설계 상태만 (기록 events·ai_log 는 빼고). state_hash 도 같이 남겨 복원 뒤 비교한다."""
    return {"rev": graph.rev, "hash": graph.state_hash(), "nodes": graph.nodes,
            "edges": sorted(list(e) for e in graph.edges), "counters": graph._counters,
            "profile": graph.profile}


def save_snapshot(pid: str, graph: ProjectGraph) -> int:
    _check(pid)
    _write(_dir("snapshots", pid) / f"{int(graph.rev)}.json", snapshot_of(graph))
    return graph.rev


def get_snapshot(pid: str, rev: int) -> dict[str, Any] | None:
    _check(pid)
    return _read(_dir("snapshots", pid) / f"{int(rev)}.json", None)


def snapshot_revs(pid: str) -> list[int]:
    _check(pid)
    return sorted(int(p.stem) for p in _dir("snapshots", pid).glob("*.json") if p.stem.isdigit())
