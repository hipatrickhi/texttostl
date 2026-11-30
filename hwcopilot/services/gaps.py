"""카탈로그 공백 대기열 (지시 1-F): 카탈로그에 없어 AI 제안 · 미검증이 되었거나 고르지 못한 부품을 쌓는다.

파일: HWCOPILOT_DATA_DIR/knowledge_gaps.json
  {"items": {"<role>|<정규화한 이름>": {text, role, project_type, count, first_seen, last_seen, projects: [pid 해시]}}}
- 같은 부품(역할 + 정규화한 이름)이면 항목 하나. count = 서로 다른 프로젝트 수 → 같은 프로젝트를 다시 실행해도 늘지 않는다.
- 프로젝트 ID 는 해시로만 남긴다. 카탈로그 파일에는 절대 자동으로 넣지 않는다 (사람이 데이터시트로 확인 후 추가).
- 기록 실패가 설계 생성을 막으면 안 된다: record() 는 예외를 삼키고 서버 로그에만 남긴다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
_LOCK = threading.Lock()
FILE = "knowledge_gaps.json"


def _norm(text: str) -> str:
    return re.sub(r"[\s·\-_/()]+", " ", (text or "").lower()).strip()


def _pid_hash(pid: str) -> str:
    return hashlib.sha256(pid.encode("utf-8")).hexdigest()[:16]


def gaps_of(graph: Any) -> list[dict[str, str]]:
    """그래프에서 카탈로그 공백 부품 목록: AI 제안 부품, 그리고 PartInstance 가 없는 미검증 블록."""
    out: list[dict[str, str]] = []
    dom = next((a for a in graph.by_type("Assumption") if a.get("key") == "domain_pack"), None)
    ptype = str(dom["value"]) if dom and dom.get("value") else ""
    inst_by_block = {n.get("block"): n for n in graph.by_type("PartInstance")}
    for s in graph.by_type("PartSpec"):
        if not s.get("unverified") or s.get("role") == "controller":
            continue
        inst = inst_by_block.get(s.get("block"))
        if inst is not None and inst.get("origin") != "ai_proposed":
            continue
        block = graph.nodes.get(s.get("block") or "") or {}
        text = (inst or {}).get("name") or block.get("name") or s.get("role") or ""
        if text:
            out.append({"text": text, "role": s.get("role") or block.get("role") or "", "project_type": ptype})
    return out


def _path() -> Path:
    from ..web import store
    d = store.data_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / FILE


def load(path: Path | None = None) -> dict[str, Any]:
    p = path or _path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("items"), dict) else {"items": {}}
    except (OSError, ValueError):
        return {"items": {}}


def record(graph: Any, pid: str, path: Path | None = None) -> int:
    """이 프로젝트의 공백 부품을 대기열에 더한다. 새로 센 항목 수를 돌려준다 (실패하면 0)."""
    try:
        found = gaps_of(graph)
        if not found:
            return 0
        p = path or _path()
        h, now = _pid_hash(pid), time.strftime("%Y-%m-%dT%H:%M:%S")
        added = 0
        with _LOCK:
            data = load(p)
            for gap in found:
                key = f"{gap['role']}|{_norm(gap['text'])}"
                item = data["items"].setdefault(key, {"text": gap["text"], "role": gap["role"],
                                                      "project_type": gap["project_type"], "count": 0,
                                                      "first_seen": now, "last_seen": now, "projects": []})
                if h in item["projects"]:
                    continue
                item["projects"].append(h)
                item["count"] = len(item["projects"])
                item["last_seen"] = now
                added += 1
            if added:
                tmp = p.with_name(p.name + f".{secrets.token_hex(4)}.tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(tmp, p)
        return added
    except Exception:  # noqa: BLE001 - 대기열 기록 실패가 설계 저장을 막으면 안 된다
        log.exception("카탈로그 공백 대기열을 기록하지 못함")
        return 0
