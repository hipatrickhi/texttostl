"""뷰 조립기 (일반 코드).

에이전트에게 그래프 전체를 주지 않고, 작업에 필요한 부분만 뽑아 준다.
뷰 = 작업 대상 노드 + 이웃(2단계) + 관련 요구사항 + 나머지 요약(종류별 개수와 이름).
크기가 상한을 넘으면 먼 이웃부터 요약으로 바꾼다.
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .store import ProjectGraph

VIEW_TYPES: dict[str, set[str]] = {
    "brief": {"Brief", "OpenQuestion", "Assumption"},
    "requirements": {"Brief", "Requirement", "Assumption", "OpenQuestion"},
    "design": {"Brief", "Requirement", "Assumption", "DesignDraft"},
    "architecture": {"Requirement", "FunctionBlock", "BlockLink"},
    "electrical": {"FunctionBlock", "PartInstance", "Binding", "Rail", "Net"},
    "mechanical": {"PartInstance", "CustomPart", "CadSource", "Placement", "Mate"},
    "manufacturing": {"CustomPart", "CadSource", "ProcessPlan", "VendorGuide", "PartInstance"},
    "build": set(),  # 빈 집합 = 모든 종류 (읽기 전용)
    "research": {"Requirement", "Test", "UncertaintyBudget", "Limitation", "MitigationPlan"},
}

# 같은 부품 노드라도 뷰마다 보이는 필드가 다르다.
HIDDEN_FIELDS: dict[str, dict[str, set[str]]] = {
    "electrical": {"PartInstance": {"mech"}},
    "mechanical": {"PartInstance": {"interfaces"}},
}

DEFAULT_TOKEN_LIMIT = 6000


def _approx_tokens(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False)) // 3


def _project(node: dict[str, Any], view: str) -> dict[str, Any]:
    hide = HIDDEN_FIELDS.get(view, {}).get(node["type"], set())
    return {k: v for k, v in node.items() if k not in hide}


def build_view(graph: ProjectGraph, view: str, targets: list[str] | None = None,
               token_limit: int = DEFAULT_TOKEN_LIMIT) -> dict[str, Any]:
    if view not in VIEW_TYPES:
        raise ValueError(f"알 수 없는 뷰: {view}")
    allowed = VIEW_TYPES[view]

    def ok(n: dict[str, Any]) -> bool:
        return not allowed or n["type"] in allowed

    targets = [t for t in (targets or []) if t in graph.nodes]
    if targets:
        near: dict[str, int] = {}
        for t in targets:
            for nid in graph.neighbors(t, depth=1):
                near.setdefault(nid, 1)
            for nid in graph.neighbors(t, depth=2):
                near.setdefault(nid, 2)
            near[t] = 0
        for r in graph.by_type("Requirement"):  # 관련 요구사항은 항상 포함
            near.setdefault(r["id"], 1)
    else:
        near = {nid: 1 for nid, n in graph.nodes.items() if ok(n)}

    included = {nid: d for nid, d in near.items() if nid in graph.nodes and ok(graph.nodes[nid])}
    nodes = {nid: _project(graph.nodes[nid], view) for nid in sorted(included)}

    # 상한을 넘으면 먼 이웃부터 요약으로 바꾼다
    for dist in (2, 1):
        if _approx_tokens(nodes) <= token_limit:
            break
        for nid in [n for n, d in included.items() if d == dist and n not in targets]:
            nodes[nid] = {"id": nid, "type": graph.nodes[nid]["type"],
                          "name": graph.nodes[nid].get("name") or graph.nodes[nid].get("text", "")[:40],
                          "summarized": True}

    rest = [n for nid, n in graph.nodes.items() if nid not in nodes]
    summary = {
        "counts": dict(Counter(n["type"] for n in rest)),
        "names": {n["id"]: (n.get("name") or n.get("role") or n.get("text", ""))[:30] for n in rest[:50]},
    }
    edges = sorted(list(e) for e in graph.edges if e[0] in nodes and e[2] in nodes)
    return {"view": view, "rev": graph.rev, "targets": targets, "nodes": nodes,
            "edges": edges, "summary": summary, "profile": graph.profile}
