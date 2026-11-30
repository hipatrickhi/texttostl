"""공유 메모리 1계층: 프로젝트 그래프.

- 정수 버전 번호. 반영된 패치는 이벤트로 추가만 되고 지워지지 않는다.
- 쓰기는 반드시 검증 관문(hwcopilot.engines.e13_verify.Gate)을 거친다.
  이 모듈의 _apply 는 관문만 부른다.
- 되돌리기는 반대 방향의 새 패치로 처리한다 (revert_patch).
  이벤트마다 고친 필드의 이전 값과 지운 노드(연결 포함)를 "before" 에 남겨,
  추가·연결뿐 아니라 update_fields / remove_node 도 되돌릴 수 있다.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .schema import EDGE_KINDS, NON_PROPAGATING_EDGES, NODE_TYPES, prefix_of


_ATOMS = (str, int, float, bool, type(None))


def _copy_data(x: Any) -> Any:
    """JSON 모양 데이터(dict·list·tuple·원자값)의 빠른 깊은 복사. 그 밖의 객체는 copy.deepcopy."""
    if isinstance(x, _ATOMS):
        return x
    if type(x) is dict:
        return {k: _copy_data(v) for k, v in x.items()}
    if type(x) is list:
        return [_copy_data(v) for v in x]
    if type(x) is tuple:
        return tuple(_copy_data(v) for v in x)
    return copy.deepcopy(x)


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
    calcs: list[dict[str, Any]] = field(default_factory=list)  # {"fn","inputs","output","from"?,"to"?}
    ai_generated: bool = False
    revert_of: int | None = None   # 되돌리기 패치면 되돌리는 rev (사용자 잠금을 새로 걸지 않고 이전 상태를 복원)
    # 정확 복원 패치 (restore_patch): 노드를 적힌 그대로 둔다 — rev_*·decision·잠금을 찍지 않고 stale 도 퍼뜨리지 않는다.
    # profile 이 있으면 프로필도 그 값으로 바꾼다 (이전 값은 이벤트 before 에 남아 복원 자체도 되돌릴 수 있다).
    restore: bool = False
    profile: dict[str, Any] | None = None

    # --- 편의 생성자 ---
    def add_node(self, node: dict[str, Any]) -> "Patch":
        self.ops.append({"op": "add_node", "node": node})
        return self

    def update(self, node_id: str, **fields: Any) -> "Patch":
        self.ops.append({"op": "update_fields", "id": node_id, "fields": fields})
        return self

    def unset(self, node_id: str, *keys: str) -> "Patch":
        """필드를 지운다 (update_fields 의 unset). 필수 필드는 관문이 막는다."""
        self.ops.append({"op": "update_fields", "id": node_id, "fields": {}, "unset": list(keys)})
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
            "ai_generated": self.ai_generated, "revert_of": self.revert_of,
            **({"restore": True} if self.restore else {}),
        }


class ProjectGraph:
    def __init__(self, name: str = "project") -> None:
        self.name = name
        self.rev = 0
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: set[tuple[str, str, str]] = set()
        self.events: list[dict[str, Any]] = []      # 추가 전용 이벤트 기록 (3계층: 결정 기록 포함)
        self.ai_log: list[dict[str, Any]] = []      # AI 호출 기록 (AI 사용 내역서용)
        self.rejections: list[dict[str, Any]] = []  # 관문이 반려한 패치 요약 (최근 MAX_REJECTIONS 개)
        self.profile: dict[str, Any] = {}           # 4계층: 사용자 프로필 (숙련도, 장비, 예산)
        self._counters: dict[str, int] = {}

    MAX_REJECTIONS = 200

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
        """시험 반영용 사본 (관문 G-007, E5 ERC). 노드·프로필은 깊은 복사, 기록(events·ai_log·rejections)은 새 목록.
        기록은 추가만 되고 이미 들어간 항목은 고치지 않으므로 항목을 공유해도 원본이 바뀌지 않는다.
        copy.deepcopy(self) 는 기록까지 매번 복사해 프로젝트가 길어질수록 패치마다 느려졌다."""
        g = ProjectGraph.__new__(ProjectGraph)
        g.__dict__.update(self.__dict__)
        g.nodes = {k: _copy_data(v) for k, v in self.nodes.items()}
        g.edges = set(self.edges)
        g.events = list(self.events)
        g.ai_log = list(self.ai_log)
        g.rejections = list(self.rejections)
        g.profile = _copy_data(self.profile)
        g._counters = dict(self._counters)
        return g

    def state_hash(self) -> str:
        """설계 상태(노드+연결)의 내용 해시. 같은 설계면 같은 해시 (재현 패키지·감사용)."""
        blob = json.dumps({"nodes": self.nodes, "edges": sorted(list(e) for e in self.edges)},
                          sort_keys=True, ensure_ascii=False, default=str)
        return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()

    # ---------- ID ----------
    def next_id(self, node_type: str) -> str:
        p = prefix_of(node_type)
        n = self._counters.get(p, 0) + 1
        while f"{p}-{n:03d}" in self.nodes:   # 카운터가 어긋나도(옛 파일, 직접 넣은 ID) 있는 노드를 덮어쓰지 않게
            n += 1
        self._counters[p] = n
        return f"{p}-{n:03d}"

    # ---------- 쓰기 (관문 전용) ----------
    def _apply(self, patch: Patch, decision_id: str | None = None) -> dict[str, str]:
        """검증을 통과한 패치를 반영한다. 임시 ID -> 실제 ID 대응을 돌려준다."""
        self.rev += 1
        rev = self.rev
        idmap: dict[str, str] = {}
        touched: set[str] = set()
        created: list[str] = []
        # 되돌리기용 이전 값: 고친 노드 -> {fields(이전 값), absent(없던 필드), status, locked_fields}
        before_upd: dict[str, dict[str, Any]] = {}
        # 지운 노드 -> {node(패치 전 상태), edges(함께 지워진 연결)}
        before_rm: dict[str, dict[str, Any]] = {}
        rm_deps: set[str] = set()

        def res(x: Any) -> Any:
            if isinstance(x, str) and x.startswith("$"):
                return idmap.get(x, x)
            if isinstance(x, list):
                return [res(i) for i in x]
            if isinstance(x, dict):
                return {k: res(v) for k, v in x.items()}
            return x

        # 임시 ID 먼저 배정 (뒤에서 앞 노드를 참조할 수 있도록).
        # 같은 패치의 고정 ID 를 카운터에 먼저 반영해야 임시 ID 가 그 ID 와 겹치지 않는다.
        for op in patch.ops:
            if op["op"] == "add_node":
                nid = op["node"].get("id")
                if nid and not nid.startswith("$"):
                    self._bump_counter(nid)
        for op in patch.ops:
            if op["op"] == "add_node":
                nid = op["node"].get("id")
                if nid and nid.startswith("$"):
                    idmap[nid] = self.next_id(op["node"]["type"])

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
                if not patch.restore:
                    node.setdefault("owner", patch.actor if patch.actor != "user" else NODE_TYPES[node["type"]][1][0])
                    node.setdefault("status", "locked" if patch.actor == "user" else "valid")
                    node.setdefault("verified", "unverified")
                    node["rev_created"] = rev
                    node["rev_updated"] = rev
                    node["decision"] = decision_id
                self.nodes[node["id"]] = node
                touched.add(node["id"])
                created.append(node["id"])
            elif kind == "update_fields":
                nid = res(op["id"])
                node = self.nodes[nid]
                fields = res(copy.deepcopy(op["fields"]))
                unset = [k for k in op.get("unset", []) if k in node]
                if nid not in created:
                    b = before_upd.setdefault(nid, {"fields": {}, "absent": [], "status": node.get("status"),
                                                    "locked_fields": list(node.get("locked_fields", []))})
                    for k in list(fields) + unset:
                        if k in b["fields"] or k in b["absent"]:
                            continue
                        if k in node:
                            b["fields"][k] = copy.deepcopy(node[k])
                        else:
                            b["absent"].append(k)
                node.update(fields)
                for k in unset:
                    node.pop(k, None)
                if patch.restore:          # 적힌 값 그대로 (관리 필드·잠금·상태도 패치가 정한 값)
                    if (set(op["fields"]) | set(unset)) - {"status"}:
                        touched.add(nid)
                    continue
                node["rev_updated"] = rev
                node["decision"] = decision_id
                if patch.actor == "user" and patch.revert_of is None:
                    locked = set(node.get("locked_fields", []))
                    locked |= set(op["fields"].keys())
                    node["locked_fields"] = sorted(locked)
                elif node.get("status") == "stale" and "status" not in op["fields"]:
                    node["status"] = "valid"
                if (set(op["fields"]) | set(unset)) - {"status"}:  # 상태 표시만 바꾼 것은 뒤로 전파하지 않음
                    touched.add(nid)
            elif kind == "remove_node":
                nid = res(op["id"])
                if nid in self.nodes and nid not in created:
                    old = copy.deepcopy(self.nodes[nid])
                    b = before_upd.pop(nid, None)   # 같은 패치에서 먼저 고쳤다면 패치 전 상태로 되돌려 둔다
                    if b:
                        old.update(copy.deepcopy(b["fields"]))
                        for k in b["absent"]:
                            old.pop(k, None)
                        old["status"] = b["status"]
                        old["locked_fields"] = b["locked_fields"]
                    before_rm[nid] = {"node": old,
                                      "edges": sorted(list(e) for e in self.edges if nid in (e[0], e[2]))}
                if nid in self.nodes:   # 연결을 지우기 전에, 이 노드에 기대던 노드를 기억해 둔다 (아래 stale 표시)
                    rm_deps |= self.dependents(nid)
                self.nodes.pop(nid, None)
                self.edges = {e for e in self.edges if nid not in (e[0], e[2])}
                touched.add(nid)
            elif kind == "add_edge":
                self.edges.add((res(op["src"]), op["kind"], res(op["dst"])))
            elif kind == "remove_edge":
                self.edges.discard((res(op["src"]), op["kind"], res(op["dst"])))

        # 같은 노드를 보는 다른 엔진의 산출물은 "다시 확인 필요" (정확 복원은 status 까지 그 시점 값이므로 퍼뜨리지 않는다)
        stale: set[str] = set()
        deps = set(rm_deps) if not patch.restore else set()   # 지운 노드에 기대던 노드도 다시 확인 필요
        if patch.restore:
            touched = set()
        for nid in touched:
            if nid in self.nodes:
                deps |= self.dependents(nid)
        for dep in deps:
            if dep in touched:
                continue
            dn = self.nodes.get(dep)
            if dn and dn.get("status") not in ("locked", "stale"):
                dn["status"] = "stale"
                stale.add(dep)

        before: dict[str, Any] = {"updated": before_upd, "removed": before_rm}
        if patch.profile is not None:
            before["profile"] = copy.deepcopy(self.profile)
            self.profile = copy.deepcopy(patch.profile)
        self.events.append({
            "rev": rev, "time": datetime.now().isoformat(timespec="seconds"),
            "patch": res(patch.to_dict()), "decision": decision_id,
            "idmap": idmap, "created": created, "stale": sorted(stale),
            "before": before,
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
            "ai_log": self.ai_log, "rejections": self.rejections, "profile": self.profile,
            "counters": self._counters,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ProjectGraph":
        g = cls(d.get("name", "project"))
        g.rev = d["rev"]
        g.nodes = d["nodes"]
        g.edges = {tuple(e) for e in d["edges"]}  # type: ignore[misc]
        g.events = d.get("events", [])
        g.ai_log = d.get("ai_log", [])
        g.rejections = d.get("rejections", [])
        g.profile = d.get("profile", {})
        g._counters = d.get("counters", {})
        return g

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "ProjectGraph":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class RevertConflict(Exception):
    """되돌리려는 변경을 이후 패치가 다시 바꿨다. force=True 면 이후 변경을 덮어쓰고 되돌린다."""

    def __init__(self, rev: int, conflicts: list[str]) -> None:
        self.rev = rev
        self.conflicts = conflicts
        super().__init__(f"rev {rev} 되돌리기 충돌: " + "; ".join(conflicts))


def _later_changes(graph: ProjectGraph, rev: int) -> dict[str, set[str]]:
    """rev 이후 이벤트가 고친 필드 (노드별, status 제외)."""
    fields: dict[str, set[str]] = {}
    for e in graph.events:
        if e["rev"] <= rev:
            continue
        for op in e["patch"]["ops"]:
            if op["op"] == "update_fields":
                ks = (set(op.get("fields", {})) | set(op.get("unset", []))) - {"status"}
                if ks:
                    fields.setdefault(op["id"], set()).update(ks)
    return fields


def revert_patch(graph: ProjectGraph, rev: int, actor: str = "user", force: bool = False) -> Patch:
    """rev 번 이벤트를 되돌리는 반대 방향 패치를 만든다 (관문에 넣어 반영).

    되돌리는 것: 만든 노드(지움), 연결(반대로), 고친 필드(이전 값·없던 필드는 지움·status·locked_fields 복원),
    지운 노드(같은 ID 로 다시 넣고 함께 지워진 연결도 복원).
    rev 이후 패치가 같은 필드를 다시 바꿨거나 그 노드를 지웠으면 RevertConflict (force=True 면 덮어씀).
    """
    ev = next((e for e in graph.events if e["rev"] == rev), None)
    if ev is None:
        raise KeyError(f"rev {rev} 이벤트가 없음")
    ops = ev["patch"]["ops"]
    before = ev.get("before")
    created = ev.get("created", [])
    later_fields = _later_changes(graph, rev)
    conflicts: list[str] = []
    exact = bool(ev["patch"].get("restore"))   # 정확 복원을 되돌리면 그것도 정확 복원 (관리 필드까지 그대로)
    inv = Patch(actor=actor, base_rev=graph.rev, rationale=f"rev {rev} 되돌리기", revert_of=rev, restore=exact)
    if exact and "profile" in (ev.get("before") or {}):
        inv.profile = copy.deepcopy(ev["before"]["profile"])

    if before is None and any(op["op"] in ("update_fields", "remove_node") for op in ops):
        conflicts.append("옛 형식 이벤트라 이전 값 기록이 없음 (고친 값·지운 노드는 되돌릴 수 없음)")
        before = {}
    before = before or {}
    removed = before.get("removed", {})

    # 1) 지운 노드를 같은 ID 로 다시 넣고, 함께 지워진 연결을 복원
    for nid, b in removed.items():
        if nid in graph.nodes:
            conflicts.append(f"{nid}: 지운 뒤 같은 ID 의 노드가 다시 생김")
            continue
        inv.add_node(copy.deepcopy(b["node"]))
    for nid, b in removed.items():
        for s, k, d in b["edges"]:
            other = d if s == nid else s
            if other not in graph.nodes and other not in removed:
                conflicts.append(f"{nid}: 연결 상대 {other} 가 이후에 지워져 연결 ({s} {k} {d}) 을 복원 못 함")
                continue
            inv.add_edge(s, k, d)

    # 2) 고친 필드를 이전 값으로
    for nid, b in before.get("updated", {}).items():
        if nid not in graph.nodes:
            conflicts.append(f"{nid}: rev {rev} 이후에 지워짐")
            continue
        changed_by_rev = set(b["fields"]) | set(b["absent"])
        again = sorted((changed_by_rev & later_fields.get(nid, set())) - {"status"})
        if again:
            conflicts.append(f"{nid}.{again}: rev {rev} 이후에 다시 바뀜")
            if not force:
                continue
        fields = copy.deepcopy(b["fields"])
        if not exact:   # 정확 복원은 status·locked_fields 를 바꿨다면 이미 fields/absent 에 있다
            fields["status"] = b["status"]
            fields["locked_fields"] = list(b["locked_fields"])
        op: dict[str, Any] = {"op": "update_fields", "id": nid, "fields": fields}
        if b["absent"]:
            op["unset"] = list(b["absent"])
        inv.ops.append(op)

    # 3) 명시적 연결 연산을 반대로 (remove_node 로 함께 지워진 연결은 1에서 복원)
    for op in reversed(ops):
        if op["op"] == "add_edge":
            inv.remove_edge(op["src"], op["kind"], op["dst"])
        elif op["op"] == "remove_edge":
            ends_ok = all(x in graph.nodes or x in removed for x in (op["src"], op["dst"]))
            if ends_ok:
                inv.add_edge(op["src"], op["kind"], op["dst"])
            else:
                conflicts.append(f"연결 ({op['src']} {op['kind']} {op['dst']}) 의 끝점이 이후에 지워짐")

    # 4) 만든 노드를 지움
    for nid in reversed(created):
        if nid not in graph.nodes:
            continue
        if later_fields.get(nid):
            conflicts.append(f"{nid}: rev {rev} 이후에 {sorted(later_fields[nid])} 가 바뀜 (지우면 그 변경도 사라짐)")
            if not force:
                continue
        inv.remove_node(nid)

    if conflicts and not force:
        raise RevertConflict(rev, conflicts)
    if conflicts:
        inv.rationale += " (강제: " + "; ".join(conflicts) + ")"
    return inv


def restore_patch(graph: ProjectGraph, snap: dict[str, Any], actor: str = "user",
                  rationale: str = "") -> Patch:
    """스냅샷(web/chatlog.snapshot_of: nodes·edges·profile·rev)의 설계 상태로 정확히 돌아가는 패치.

    지금과의 차이만 담는다: 스냅샷에 없는 노드는 지우고, 지금 없는 노드는 같은 ID 로 다시 넣고, 다른 노드는
    모든 필드(관리 필드·status·locked_fields 포함)를 스냅샷 값으로 — 없던 필드는 unset. 연결도 차이만.
    Patch.restore 라서 반영할 때 rev·결정·잠금을 새로 찍지 않으므로, 반영 뒤 state_hash 가 그 시점과 같다.
    ID 번호(_counters)는 되돌리지 않는다 (지운 노드의 번호를 다시 쓰지 않게).
    """
    want_nodes: dict[str, dict[str, Any]] = snap["nodes"]
    want_edges = {tuple(e) for e in snap["edges"]}
    rev = snap.get("rev")
    p = Patch(actor=actor, base_rev=graph.rev, restore=True,
              rationale=rationale or f"rev {rev} 시점으로 복원", profile=copy.deepcopy(snap.get("profile", {})))
    gone = [nid for nid in graph.nodes if nid not in want_nodes]
    back = [nid for nid in want_nodes if nid not in graph.nodes]
    for s, k, d in sorted(graph.edges - want_edges):
        if s not in gone and d not in gone:       # 지울 노드의 연결은 노드와 함께 지워진다
            p.remove_edge(s, k, d)
    for nid in gone:
        p.remove_node(nid)
    for nid in back:
        p.add_node(copy.deepcopy(want_nodes[nid]))
    for nid, want in want_nodes.items():
        cur = graph.nodes.get(nid)
        if cur is None or cur == want:
            continue
        fields = {k: copy.deepcopy(v) for k, v in want.items() if k not in cur or cur[k] != v}
        op: dict[str, Any] = {"op": "update_fields", "id": nid, "fields": fields}
        extra = sorted(k for k in cur if k not in want)
        if extra:
            op["unset"] = extra
        p.ops.append(op)
    for s, k, d in sorted(want_edges - graph.edges):
        p.add_edge(s, k, d)
    return p


def iter_edges_of_kind(graph: ProjectGraph, kind: str) -> Iterable[tuple[str, str, str]]:
    assert kind in EDGE_KINDS
    return (e for e in graph.edges if e[1] == kind)
