"""E5 배선 — 전원 트리, 핀 배정, 전기 규칙 검사(ERC), 배선도.

AI가 맡는 부분 : 모호한 연결의 해석, 오류 설명  (지금은 규칙 기반 문장만; AI 연결은 TODO)
일반 코드     : 전원 트리(wiring.power_tree), 제약 풀이 핀 배정(wiring.solve_pins), 규칙 검사(erc.run),
                배선도·연결표 렌더링(wiring.render — 그래프를 읽기만 하는 순수 함수)

조사 보고서 반영:
  - 전압·전류·버스 규칙은 직접 쓴 규칙 계층이 검사하고, 치명·중대 위반이 0일 때만 배선을 그래프에 쓴다
    (차별화 2: 전기 오류를 기계적으로 차단). 위반이 있으면 Issue 와 E3 변경 요청만 남긴다.
  - ERC 규칙은 검증 관문에 등록된다 (register_rule). 이후 어떤 패치든 새 전기 오류를 만들면 관문이 거부한다.
    상류 변경으로 stale 이 된 넷·레일은 검사에서 빠지므로 E3 등 상류 엔진의 수정은 막지 않는다.
  - 5 V 출력이 3.3 V 핀에 들어가면 분압 저항, 1-Wire 에는 4.7 kΩ 풀업, 환류 다이오드 없는 부하 드라이버에는
    다이오드를 Binding(어댑터)으로 넣는다.

쓰는 노드: Rail, Net, Binding, Issue      연결: Net·Rail·Binding -connects-> PartInstance
"""
from __future__ import annotations

from typing import Any

from ..services import wiring
from .base import Engine, RunResult, Task
from .e13_verify import register_rule

register_rule("erc.wiring", wiring.erc)

POWER_RULES = {"ERC-RAIL-I", "ERC-DROPOUT", "ERC-SUPPLY", "ERC-MOTOR-ON-LOGIC", "E5-PINS", "E5-DRV-CH",
               "E5-ESC-N", "E5-NO-RAIL", "E5-NO-UART", "E5-NO-I2C"}


class WiringEngine(Engine):
    code = "E5"
    name = "배선"
    view = "electrical"
    recomputes_all = True
    inputs = ("PartInstance", "PartSpec", "Placement")

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        insts = sorted((p for p in g.by_type("PartInstance")
                        if not (g.nodes.get(p.get("block") or "") or {}).get("excluded")), key=lambda p: p["id"])
        if not insts:
            return RunResult(self.code, "skipped", "부품이 아직 없습니다. E3 를 먼저 실행하세요.")
        self.read_view()
        derived: dict[str, Any] = {}
        for s in g.by_type("PartSpec"):
            derived.update(s.get("derived") or {})
        placements = {pl["part"]: pl["pos"] for pl in g.by_type("Placement") if pl.get("pos")}

        plan = self.tool("wiring.plan", wiring.build_plan, insts, derived, placements)
        p = self.new_patch("배선: 전원 트리 → 핀 배정 → 어댑터 → 전선 굵기", ai=False)
        self._wiring_ops(p, plan, {i["id"] for i in insts})

        # 그래프에 쓰기 전에 사본에서 ERC (관문도 같은 규칙으로 다시 검사)
        trial = g.snapshot()
        trial._apply(p)
        found = plan["issues"] + self.tool("erc.run", wiring.erc, trial)
        blocking = [i for i in found if i["severity"] == "error"]

        if blocking:
            q = self.new_patch("배선 보류: 전기 규칙 위반")
            self._issue_ops(q, found)
            power = sorted({t for i in blocking if i["rule_id"] in POWER_RULES for t in i["targets"]
                            if t in g.nodes and g.nodes[t]["type"] == "PartInstance"})
            if power and not any(cr.get("frm") == self.code and cr.get("state") in ("open", "queued")
                                 for cr in g.by_type("ChangeRequest")):
                q.add_node({"id": "$cr", "type": "ChangeRequest", "frm": self.code, "to": "E3", "targets": power,
                            "reason": "배선 규칙 위반: " + "; ".join(i["message"] for i in blocking[:3]),
                            "state": "open"})
            if q.ops:
                self.propose(q)
            self._clear_stale()
            return RunResult(self.code, "needs_review",
                             f"배선을 쓰지 않았습니다 — 치명·중대 위반 {len(blocking)}개: "
                             + "; ".join(i["message"] for i in blocking[:3]), issues=found)

        self._issue_ops(p, found)
        if not p.ops:
            return RunResult(self.code, "ok", "바뀐 것 없음")
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        n_adp = len(g.by_type("Binding"))
        warn = [i for i in found if i["severity"] == "warning"]
        return RunResult(self.code, "ok",
                         f"레일 {len(g.by_type('Rail'))}개, 넷 {len(g.by_type('Net'))}개, 어댑터 {n_adp}개, "
                         f"경미 경고 {len(warn)}개", revs=[res.rev or 0], issues=found)

    # ------------------------------------------------------------------ 노드 갱신 (이름 기준으로 안정적인 ID)
    def _wiring_ops(self, p, plan: dict[str, Any], part_ids: set[str]) -> None:
        g = self.graph
        want = {("Rail", r["name"]): r for r in plan["rails"]}
        want |= {("Net", n["name"]): n for n in plan["nets"]}
        want |= {("Binding", f"{b['a']}|{b['b']}|{b['adapter']}"): b for b in plan["bindings"]}
        have: dict[tuple[str, str], dict[str, Any]] = {}
        for t in ("Rail", "Net"):
            for n in g.by_type(t):
                have[(t, n["name"])] = n
        for b in g.by_type("Binding"):
            have[("Binding", f"{b['a']}|{b['b']}|{b['adapter']}")] = b

        def targets(node: dict[str, Any]) -> set[str]:
            ms = list(node.get("members", [])) + [node.get("source", "")] + [l["part"] for l in node.get("loads", [])]
            ms += [node.get("a", ""), node.get("b", "")]
            return {wiring.base_id(m) for m in ms if m} & part_ids

        for k, (key, node) in enumerate(sorted(want.items())):
            t = key[0]
            ex = have.get(key)
            # AI 제안 부품의 추정 전류·핀이 들어간 레일·넷은 추정
            est = node.get("estimate") or any(l.get("estimate") for l in node.get("loads", []))
            node = {**node, "verified": "ai_estimate" if est else "rule"}
            if ex is None:
                ref = f"$w{k}"
                p.add_node({"id": ref, "type": t, **node})
                for pid in sorted(targets(node)):
                    p.add_edge(ref, "connects", pid)
            else:
                changed = {f: v for f, v in node.items() if ex.get(f) != v and f not in ex.get("locked_fields", [])}
                if changed:
                    p.update(ex["id"], **changed)
                for pid in sorted(targets(node)):
                    if (ex["id"], "connects", pid) not in g.edges:
                        p.add_edge(ex["id"], "connects", pid)
        for key, ex in have.items():
            if key not in want and ex.get("owner") == self.code and ex.get("status") != "locked":
                p.remove_node(ex["id"])

    def _issue_ops(self, p, found: list[dict[str, Any]]) -> None:
        g = self.graph
        existing = {(i["rule_id"], tuple(sorted(i["targets"]))): i for i in g.by_type("Issue") if i.get("owner") == self.code}
        keys = set()
        for i in found:
            key = (i["rule_id"], tuple(sorted(t for t in i["targets"] if not str(t).startswith("$"))))
            keys.add(key)
            node = {"type": "Issue", "rule_id": i["rule_id"], "severity": i["severity"], "grade": i.get("grade"),
                    "targets": list(key[1]), "message": i["message"], "state": "open", "verified": "rule"}
            ex = existing.get(key)
            if ex is None:
                p.add_node(node)
            else:
                changed = {f: v for f, v in node.items() if f != "type" and ex.get(f) != v}
                if changed:
                    p.update(ex["id"], **changed)
        for key, ex in existing.items():
            if key not in keys and ex.get("state") != "resolved":
                p.update(ex["id"], state="resolved")


ENGINE = WiringEngine
