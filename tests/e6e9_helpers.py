"""E6~E9 테스트 공용: E1·E2 로 요구사항과 블록을 만들고, 견본 부품을 E3 자리로 넣는다.

E3 를 거치지 않는 이유: E3 는 카탈로그에서 부품을 고르는데, 지금 견본 카탈로그에는 장착 구멍(features)이 없다.
E6 의 구멍 정렬·브래킷 설계를 시험하려면 features 가 있는 부품이 필요하다.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from hwcopilot.engines.base import Task
from hwcopilot.engines.e13_verify import Gate
from hwcopilot.engines.e1_requirements import RequirementsEngine
from hwcopilot.engines.e2_architecture import ArchitectureEngine
from hwcopilot.graph import Patch, ProjectGraph

FIX = Path(__file__).resolve().parent / "fixtures"


def load_parts(name: str = "sample_parts_robotcar.json") -> list[dict]:
    return json.loads((FIX / name).read_text(encoding="utf-8"))["parts"]


def design_graph(brief: str = "장애물을 피하는 로봇카, 예산 15만원, 2026-12-20까지", parts: list[dict] | None = None,
                 profile: dict | None = None) -> ProjectGraph:
    g = ProjectGraph()
    g.profile.update({"today": "2026-11-29", "answers": {}, **(profile or {})})
    p = Patch("E0", g.rev, rationale="설명")
    p.add_node({"type": "Brief", "text": brief, "verified": "rule"})
    Gate(g).submit(p)
    assert RequirementsEngine(g).run(Task("draft")).status == "ok"
    assert ArchitectureEngine(g).run(Task("draft")).status == "ok"
    inject_parts(g, load_parts() if parts is None else parts)
    return g


def inject_parts(g: ProjectGraph, parts: list[dict]) -> None:
    blocks = {b["role"]: b["id"] for b in g.by_type("FunctionBlock")}
    p = Patch("E3", g.rev, rationale="견본 부품")
    for i, part in enumerate(parts):
        node = copy.deepcopy(part)
        node.update({"id": f"$p{i}", "type": "PartInstance", "block": blocks.get(part["role"], "BLK-000"),
                     "verified": "ai_estimate"})
        p.add_node(node)
        if part["role"] in blocks:
            p.add_edge(f"$p{i}", "implements", blocks[part["role"]])
    res = Gate(g).submit(p)
    assert res.ok, res.errors_text()


def part_id(g: ProjectGraph, catalog_id: str) -> str:
    return next(p["id"] for p in g.by_type("PartInstance") if p["catalog_id"] == catalog_id)
