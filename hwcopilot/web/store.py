"""웹 프로젝트 저장소.

- 프로젝트 하나 = DATA_DIR/projects/<ID>.json (그래프) + <ID>.runs.json (엔진별 마지막 실행 결과, 상태표용).
- ID 는 추측하기 어려운 무작위 문자열이고, 그 자체가 접근 열쇠다 (링크를 아는 사람만 연다. 로그인 없음).
- 산출물(STL·SVG·코드)은 DATA_DIR/artifacts 의 내용 해시 저장소 하나를 같이 쓴다. 웹은 그 프로젝트 그래프가
  참조하는 해시만 내려보낸다 (다른 프로젝트 파일을 해시로 꺼낼 수 없게).
- 같은 프로젝트에 동시에 쓰지 않도록 프로젝트마다 잠금을 둔다. 저장은 임시 파일에 쓰고 바꿔 끼운다.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..graph.store import ProjectGraph

ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


def data_dir() -> Path:
    return Path(os.environ.get("HWCOPILOT_DATA_DIR", "webdata")).resolve()


def projects_dir() -> Path:
    d = data_dir() / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_id() -> str:
    return secrets.token_urlsafe(18)     # 24자, 144비트


def valid_id(pid: str) -> bool:
    return bool(ID_RE.match(pid or ""))


def _path(pid: str, suffix: str = ".json") -> Path:
    if not valid_id(pid):
        raise KeyError(pid)
    return projects_dir() / f"{pid}{suffix}"


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


@contextmanager
def locked(pid: str) -> Iterator[None]:
    with _locks_guard:
        lk = _locks.setdefault(pid, threading.Lock())
    with lk:
        yield


def exists(pid: str) -> bool:
    return valid_id(pid) and _path(pid).exists()


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load(pid: str) -> tuple[ProjectGraph, list[dict[str, Any]]]:
    p = _path(pid)
    if not p.exists():
        raise KeyError(pid)
    g = ProjectGraph.load(p)
    rp = _path(pid, ".runs.json")
    runs = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else []
    return g, runs


def save(pid: str, graph: ProjectGraph, runs: list[dict[str, Any]]) -> None:
    _write(_path(pid), json.dumps(graph.to_dict(), ensure_ascii=False))
    _write(_path(pid, ".runs.json"), json.dumps(runs[-200:], ensure_ascii=False))


def delete(pid: str) -> bool:
    gone = False
    for suffix in (".json", ".runs.json"):
        p = _path(pid, suffix)
        if p.exists():
            p.unlink()
            gone = True
    return gone
