"""공유 메모리 1계층: 프로젝트 그래프.

- 정수 버전 번호. 반영된 패치는 이벤트로 추가만 되고 지워지지 않는다.
- 쓰기는 반드시 검증 관문(hwcopilot.engines.e13_verify.Gate)을 거친다.
  이 모듈의 _apply 는 관문만 부른다.
- 되돌리기는 반대 방향의 새 패치로 처리한다 (revert_patch).
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .schema import EDGE_KINDS, NON_PROPAGATING_EDGES, NODE_TYPES, prefix_of


@dataclass
class Patch:
    """에이전트가 그래프를 바꾸는 유일한 길 (graph.propose_patch).

    ops 의 add_node 는 id 를 "$이름" 같은 임시 ID 로 둘 수 있다.
    같은 패치 안의 연결과 필드에서 그 임시 ID 를 참조하면, 반영 시 실제 ID 로 바뀐다.
    """
    actor: str
    base_rev: int
    ops: list[dict[str, Any]] = field(default_factory=list)
    rationale: str = ""
    sources: list[str] = field(default_factory=list)   # Evidence ID
    calcs: list[dict[str, Any]] = field(default_factory=list)  # {"fn","inputs","output"}
    ai_generated: bool = False

    # --- 편의 생성자 ---
    def add_node(self, node: dict[str, Any]) -> "Patch":
        self.ops.append({"op": "add_node", "node": node})
        return self

    def update(self, node_id: str, **fields: Any) -> "Patch":
        self.ops.append({"op": "update_fields", "id": node_id, "fields": fields})
        return self

    def remove_node(self, node_id: str) -> "Patch":
        self.ops.append({"op": "remove_node", "id": node_id})
        return self

    def add_edge(self, src: str, kind: str, dst: str) -> "Patch":
        self.ops.append({"op": "add_edge", "src": src, "kind": kind, "dst": dst})
        return self

    def remove_edge(self, src: str, kind: str, dst: str) -> "Patch":
        self.ops.append({"op": "remove_edge", "src": src, "kind": kind, "dst": dst})
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "actor": self.actor, "base_rev": self.base_rev, "ops": self.ops,
            "rationale": self.rationale, "sources": self.sources, "calcs": self.calcs,
            "ai_generated": self.ai_generated,
        }


class ProjectGraph:
    def __init__(self, name: str = "project") -> None:
        self.name = name
        self.rev = 0
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: set[tuple[str, str, str]] = set()
        self.events: list[dict[str, Any]] = []      # 추가 전용 이벤트 기록 (3계층: 결정 기록 포함)
        self.ai_log: list[dict[str, Any]] = []      # AI 호출 기록 (AI 사용 내역서용)
        self.profile: dict[str, Any] = {}           # 4계층: 사용자 프로필 (숙련도, 장비, 예산)
        self._counters: dict[str, int] = {}

    # ---------- 읽기 ----------
    def get(self, node_id: str) -> dict[str, Any] | None:
        return self.nodes.get(node_id)

    def by_type(self, node_type: str) -> list[dict[str, Any]]:
        return [n for n in self.nodes.values() if n["type"] == node_type]

    def out_edges(self, node_id: str, kind: str | None = None) -> list[tuple[str, str, str]]:
        return sorted(e for e in self.edges if e[0] == node_id and (kind is None or e[1] == kind))

    def in_edges(self, node_id: str, kind: str | None = None) -> list[tuple[str, str, str]]:
        return sorted(e for e in self.edges if e[2] == node_id and (kind is None or e[1] == kind))

    def neighbors(self, node_id: str, depth: int = 2) -> set[str]:
        seen = {node_id}
        frontier = {node_id}
        for _ in range(depth):
            nxt = set()
            for s, _k, d in self.edges:
                if s in frontier and d not in seen:
                    nxt.add(d)
                if d in frontier and s not in seen:
                    nxt.add(s)
            seen |= nxt
            frontier = nxt
        return seen

    def dependents(self, node_id: str) -> set[str]:
        """node_id 가 바뀌면 다시 확인해야 하는 노드 (전이적)."""
        out: set[str] = set()
        stack = [node_id]
        while stack:
            cur = stack.pop()
            for s, k, d in self.edges:
                if d == cur and k not in NON_PROPAGATING_EDGES and s not in out:
                    out.add(s)
                    stack.append(s)
        out.discard(node_id)
        return out

    def snapshot(self) -> "ProjectGraph":
        return copy.deepcopy(self)

    # ---------- ID ----------
    def next_id(self, node_type: str) -> str:
        p = prefix_of(node_type)
        n = self._counters.get(p, 0) + 1
        self._counters[p] = n
        return f"{p}-{n:03d}"

    # ---------- 쓰기 (관문 전용) ----------
    def _apply(self, patch: Patch, decision_id: str | None = None) -> dict[str, str]:
        """검증을 통과한 패치를 반영한다. 임시 ID -> 실제 ID 대응을 돌려준다."""
        self.rev += 1
        rev = self.rev
        idmap: dict[str, str] = {}
        touched: set[str] = set()

        def res(x: Any) -> Any:
            if isinstance(x, str) and x.startswith("$"):
                return idmap.get(x, x)
            if isinstance(x, list):
                return [res(i) for i in x]
            if isinstance(x, dict):
                return {k: res(v) for k, v in x.items()}
            return x

        # 임시 ID 먼저 배정 (뒤에서 앞 노드를 참조할 수 있도록)
        for op in patch.ops:
            if op["op"] == "add_node":
                nid = op["node"].get("id")
                if not nid or nid.startswith("$"):
                    real = self.next_id(op["node"]["type"])
                    if nid:
                        idmap[nid] = real

        auto_ids = iter([v for v in idmap.values()])
        for op in patch.ops:
            kind = op["op"]
            if kind == "add_node":
                node = res(copy.deepcopy(op["node"]))
                nid = op["node"].get("id")
                if not nid:
                    node["id"] = self.next_id(node["type"])
                elif nid.startswith("$"):
                    node["id"] = idmap[nid]
                else:
                    node["id"] = nid
                    self._bump_counter(nid)
                node.setdefault("owner", patch.actor if patch.actor != "user" else NODE_TYPES[node["type"]][1][0])
                node.setdefault("status", "locked" if patch.actor == "user" else "valid")
                node.setdefault("verified", "unverified")
                node["rev_created"] = rev
                node["rev_updated"] = rev
                node["decision"] = decision_id
                self.nodes[node["id"]] = node
                touched.add(node["id"])
            elif kind == "update_fields":
                nid = res(op["id"])
                node = self.nodes[nid]
                node.update(res(copy.deepcopy(op["fields"])))
                node["rev_updated"] = rev
                node["decision"] = decision_id
                if patch.actor == "user":
                    locked = set(node.get("locked_fields", []))
                    locked |= set(op["fields"].keys())
                    node["locked_fields"] = sorted(locked)
                elif node.get("status") == "stale" and "status" not in op["fields"]:
                    node["status"] = "valid"
                touched.add(nid)
            elif kind == "remove_node":
                nid = res(op["id"])
                self.nodes.pop(nid, None)
                self.edges = {e for e in self.edges if nid not in (e[0], e[2])}
                touched.add(nid)
            elif kind == "add_edge":
                self.edges.add((res(op["src"]), op["kind"], res(op["dst"])))
            elif kind == "remove_edge":
                self.edges.discard((res(op["src"]), op["kind"], res(op["dst"])))
        del auto_ids

        # 같은 노드를 보는 다른 엔진의 산출물은 "다시 확인 필요"
        stale: set[str] = set()
        for nid in touched:
            if nid in self.nodes:
                for dep in self.dependents(nid):
                    if dep in touched:
                        continue
                    dn = self.nodes.get(dep)
                    if dn and dn.get("status") not in ("locked", "stale"):
                        dn["status"] = "stale"
                        stale.add(dep)

        self.events.append({
            "rev": rev, "patch": res(patch.to_dict()), "decision": decision_id,
            "idmap": idmap, "stale": sorted(stale),
        })
        return idmap

    def _bump_counter(self, nid: str) -> None:
        if "-" in nid:
            p, _, num = nid.rpartition("-")
            if num.isdigit():
                self._counters[p] = max(self._counters.get(p, 0), int(num))

    # ---------- 저장 ----------
    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "rev": self.rev, "nodes": self.nodes,
            "edges": sorted(list(e) for e in self.edges), "events": self.events,
            "ai_log": self.ai_log, "profile": self.profile, "counters": self._counters,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ProjectGraph":
        g = cls(d.get("name", "project"))
        g.rev = d["rev"]
        g.nodes = d["nodes"]
        g.edges = {tuple(e) for e in d["edges"]}  # type: ignore[misc]
        g.events = d.get("events", [])
        g.ai_log = d.get("ai_log", [])
        g.profile = d.get("profile", {})
        g._counters = d.get("counters", {})
        return g

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "ProjectGraph":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def revert_patch(graph: ProjectGraph, rev: int, actor: str = "user") -> Patch:
    """rev 번 이벤트를 되돌리는 반대 방향 패치를 만든다 (관문에 넣어 반영)."""
    ev = next(e for e in graph.events if e["rev"] == rev)
    inv = Patch(actor=actor, base_rev=graph.rev, rationale=f"rev {rev} 되돌리기")
    for op in reversed(ev["patch"]["ops"]):
        if op["op"] == "add_node":
            nid = ev["idmap"].get(op["node"].get("id", ""), op["node"].get("id"))
            if nid and nid in graph.nodes:
                inv.remove_node(nid)
        elif op["op"] == "add_edge":
            inv.remove_edge(op["src"], op["kind"], op["dst"])
        elif op["op"] == "remove_edge":
            inv.add_edge(op["src"], op["kind"], op["dst"])
        # update_fields/remove_node 의 이전 값 복원은 이벤트에 이전 값이 없어 지원하지 않음 (TASKS.md 참고)
    return inv


def iter_edges_of_kind(graph: ProjectGraph, kind: str) -> Iterable[tuple[str, str, str]]:
    assert kind in EDGE_KINDS
    return (e for e in graph.edges if e[1] == kind)
