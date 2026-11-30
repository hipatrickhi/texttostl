"""공유 메모리 2계층: 산출물 저장소 (설계서 '공유 메모리' 표).

CAD 소스, STEP·STL·3MF·DXF, 도면·그림 SVG 같은 파일은 그래프에 넣지 않고 내용 해시(sha256)를
주소로 저장한다. 그래프 노드는 {"name", "format", "sha256", "bytes"} 참조만 가진다.
같은 입력이면 같은 바이트 → 같은 해시이므로, 엔진을 다시 돌려도 바뀐 것이 없으면 그래프도 그대로다.

저장 위치: 환경변수 HWCOPILOT_ARTIFACTS 또는 configure(경로). 둘 다 없으면 메모리(테스트용).
"""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator


class ArtifactStore:
    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root) if root else None
        self._mem: dict[str, bytes] = {}
        self._meta: dict[str, str] = {}

    def _path(self, sha: str) -> Path:
        assert self.root is not None
        return self.root / sha[:2] / sha

    def put(self, data: bytes | str, name: str, fmt: str) -> dict[str, Any]:
        b = data.encode("utf-8") if isinstance(data, str) else data
        sha = hashlib.sha256(b).hexdigest()
        if self.root is None:
            self._mem[sha] = b
        else:
            p = self._path(sha)
            if not p.exists():
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b)
        return {"name": name, "format": fmt, "sha256": sha, "bytes": len(b)}

    def get(self, ref: dict[str, Any] | str) -> bytes | None:
        sha = ref["sha256"] if isinstance(ref, dict) else ref
        if self.root is None:
            return self._mem.get(sha)
        p = self._path(sha)
        return p.read_bytes() if p.exists() else None

    # 같은 입력으로 다시 만들 필요가 없는 비싼 결과(커널 실행 등)의 색인: key -> JSON
    def remember(self, key: str, obj: Any) -> None:
        if self.root is None:
            self._meta[key] = json.dumps(obj)
        else:
            p = self.root / "index" / f"{key}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(obj), encoding="utf-8")

    def recall(self, key: str) -> Any:
        if self.root is None:
            raw = self._meta.get(key)
        else:
            p = self.root / "index" / f"{key}.json"
            raw = p.read_text(encoding="utf-8") if p.exists() else None
        return json.loads(raw) if raw else None

    def export(self, ref: dict[str, Any], dest_dir: str | Path) -> Path | None:
        """참조를 사람이 읽는 파일 이름으로 꺼낸다 (업체 업로드용 묶음 등)."""
        data = self.get(ref)
        if data is None:
            return None
        d = Path(dest_dir)
        d.mkdir(parents=True, exist_ok=True)
        out = d / ref["name"]
        out.write_bytes(data)
        return out


class _Overlay(ArtifactStore):
    """쓰기는 메모리에만, 읽기는 메모리 → 바탕 저장소 순. 미리보기(사본 실행)가 디스크에 파일을 남기지 않게 한다."""

    def __init__(self, base: ArtifactStore) -> None:
        super().__init__(None)
        self.base = base

    def get(self, ref: dict[str, Any] | str) -> bytes | None:
        got = super().get(ref)
        return got if got is not None else self.base.get(ref)

    def recall(self, key: str) -> Any:
        got = super().recall(key)
        return got if got is not None else self.base.recall(key)


_STORE = ArtifactStore(os.environ.get("HWCOPILOT_ARTIFACTS") or None)
_SCRATCH: ContextVar[ArtifactStore | None] = ContextVar("artifact_scratch", default=None)


def store() -> ArtifactStore:
    return _SCRATCH.get() or _STORE


@contextmanager
def scratch() -> Iterator[ArtifactStore]:
    """이 블록 안(같은 문맥)의 store() 는 메모리 덧층을 돌려준다. 호출하는 쪽 코드는 그대로 store() 를 쓴다."""
    token = _SCRATCH.set(_Overlay(store()))
    try:
        yield _SCRATCH.get()  # type: ignore[misc]
    finally:
        _SCRATCH.reset(token)


def configure(root: str | Path | None) -> ArtifactStore:
    global _STORE
    _STORE = ArtifactStore(root)
    return _STORE
