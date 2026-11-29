"""도메인 팩 서비스 (domain.lookup / domain.patterns).

분야 지식(구성 패턴, 필수 블록, 물리 검사, 안전 규칙 이름)은 코드가 아니라
hwcopilot/data/domain_packs/*.json 데이터다. 새 분야는 JSON 파일 하나를 추가하면 된다.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    from ._packed_domains import PACKS
except ModuleNotFoundError:
    PACKS = None

PACK_DIR = Path(__file__).resolve().parent.parent / "data" / "domain_packs"


@lru_cache(maxsize=None)
def load_pack(pack_id: str) -> dict[str, Any]:
    if PACKS is not None:
        return json.loads(PACKS[pack_id])
    return json.loads((PACK_DIR / f"{pack_id}.json").read_text(encoding="utf-8"))


def common() -> dict[str, Any]:
    return load_pack("_common")


def list_packs() -> list[str]:
    if PACKS is not None:
        return sorted(name for name in PACKS if not name.startswith("_"))
    return sorted(p.stem for p in PACK_DIR.glob("*.json") if not p.stem.startswith("_"))


def lookup(text: str) -> dict[str, Any]:
    """설명 문장에서 분야를 찾는다. 키워드가 하나도 안 맞으면 unknown (=범위 밖, 미검증 표시)."""
    low = text.lower()
    scores = []
    for pid in list_packs():
        pack = load_pack(pid)
        hits = [k for k in pack["keywords"] if k.lower() in low]
        scores.append((len(hits), pid, hits))
    scores.sort(key=lambda s: (-s[0], s[1]))
    best_n, best_id, hits = scores[0]
    if best_n == 0:
        return {"pack": None, "hits": [], "verified": False}
    return {"pack": best_id, "hits": hits, "verified": True}


def completeness_rules(pack_id: str | None) -> list[dict[str, Any]]:
    rules = list(common()["completeness_rules"])
    if pack_id:
        rules += load_pack(pack_id).get("extra_completeness_rules", [])
    return rules
