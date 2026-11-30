"""E9 조립 지침 — 주문 → 제작 → 책상 위 시험 → 조립 → 배선 → 닫기 → 요구사항 확인 순서의 단계와 단계별 검증.

AI가 맡는 부분 : 단계 문장 다듬기 (숫자·핀·나사 규격은 그대로여야 채택)  [HWCOPILOT_USE_AI=1 일 때]
                사진 판독은 하지 않는다 — 근거가 없어(회로 사진 연결 정확도 8.74%) 판정은 직렬 로그로 한다.
일반 코드     : 의존성 그래프 정렬(steps.build_dag), 단계 템플릿(data/assembly/steps.json), 그림(steps.figure),
               직렬 로그 판정(steps.check_log)

쓰는 노드: Step     연결: Step -after-> Step (선행), Step -verifies-> 대상(부품·전용 부품·요구사항)
읽는 계약 필드: Placement·Mate(E7), Net.members·wire(E5), Rail.nominal_v(E5), ProcessPlan·VendorGuide(E8),
               CustomPart(E6), Requirement(E1), PartInstance.interfaces(E3)
쓰는 계약 필드: Step.after (E10 단계별 시험 코드, E0 다음 단계 잠금 해제), Step.hazards·refs (E14 경고·확인 절차),
               Step.test {"name","expect"} (E10 이 시험 코드를 만들 때 기대 줄)

kind: safety, order, order_vendor, fabricate, bench_power, bench_board, bench_rail(보조 전원 측정), bench_device, assemble,
      close, wire, final. 직렬 시험(test)은 bench_board·bench_device 에만 있다 (E10 이 시험 코드를 만듦).
Step 필드: key, kind, phase, refs(이 단계에서 손대는 노드), items(주문 단계의 주문 목록 — 손대지 않으므로 refs 아님),
           after(Step ID), action, expected, verify{method: serial|measure|confirm|visual},
           hazards(위험 이름), warning(맨 앞 경고), minutes, figure(SVG 참조), wires, test, tip, state, result
state: locked(선행 미완료) → ready → done | failed.   판정 작업: Task("check_log", constraints={"step","log"}),
       Task("confirm", constraints={"step","value"?}). 위험 단계는 E14 확인(safety.step_gate)이 먼저다.

결정 사항 (근거: 조사 보고서 '조립 순서와 그림은 설계 데이터에서' 절):
  1. 조립 순서는 형상 탐색(AssembleX: 부품 21~25개에 평균 2,560초) 대신 설계 그래프의 선후 규칙을 위상 정렬한다:
     전원 레일 다음에 주변 장치, 한 단계에 장치 하나, 체결은 고정 대상 다음, 배선은 케이스를 닫기 전, 시험 후 조립.
  2. '연결 → 시험 → 통과해야 다음'(원칙 6). 시험은 'TEST <이름> ...' 한 줄로 판정한다.
  3. 넷마다 전선 색을 정해 단계에 적는다 (오류를 찾기보다 오류 공간을 줄인다). I2C 는 방향성 커넥터를 권한다.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ..ai_discard import record_discard
from ..services import artifacts, domain, steps
from .base import Engine, RunResult, Task

JUDGE = ("check_log", "confirm")
GUARDIAN_ROLES = {"보호자", "지도교사", "교사", "guardian", "parent", "teacher"}
TEST_KINDS = ("I2C", "PWM_SERVO", "MOTOR_IN", "UART", "SPI", "ANALOG", "GPIO")
# 요구사항 판정 방향 (Requirement·도메인 팩에 방향 필드가 없어 여기서 정함. Requirement.sense 가 있으면 그것이 먼저).
# min = 클수록 좋음 → 목표−허용 이상이면 통과, max = 작을수록 좋음 → 목표+허용 이하면 통과, 없으면 목표±허용 안.
SENSE = {"speed": "min", "runtime": "min", "flight_time": "min", "incline": "min", "thrust_to_weight": "min",
         "payload": "min", "reach": "min", "depth": "min", "sample_rate": "min", "mass": "max", "budget": "max"}

_AI_SCHEMA = {
    "type": "object",
    "properties": {"steps": {"type": "array", "items": {
        "type": "object", "properties": {"key": {"type": "string"}, "action": {"type": "string"}},
        "required": ["key", "action"], "additionalProperties": False}}},
    "required": ["steps"], "additionalProperties": False,
}
_AI_SYSTEM = ("너는 고등학생용 조립 설명서 편집자다. 각 단계 문장을 한 줄로 더 쉽게 다듬는다. 숫자·단위·핀 이름·나사 규격·"
              "부품 ID 는 한 글자도 바꾸거나 빼지 않는다. 새 정보를 더하지 않는다.")


def _sig(spec: dict[str, Any]) -> str:
    keep = {k: spec.get(k) for k in ("action", "expected", "verify", "refs", "hazards")}
    return hashlib.sha256(json.dumps(keep, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def _nums(s: str) -> list[str]:
    return sorted(re.findall(r"[A-Za-z]*\d+(?:\.\d+)?", s))


class AssemblyEngine(Engine):
    code = "E9"
    name = "조립 지침"
    view = "build"
    recomputes_all = True

    def run(self, task: Task) -> RunResult:
        if task.kind in JUDGE:
            self._tool_calls, self._max_tool_calls = 0, task.max_tool_calls
            return self._judge(task)
        if task.kind == "check_photo":
            return RunResult(self.code, "needs_review", "사진은 보조 의견으로만 봅니다. 판정은 직렬 로그로 합니다 — "
                                                        "시험 코드를 올리고 직렬 모니터 출력을 붙여 주세요 (check_log).")
        return super().run(task)

    # ================================================================ 단계 만들기
    def execute(self, task: Task) -> RunResult:
        g = self.graph
        parts = sorted(g.by_type("PartInstance"), key=lambda x: x["id"])
        if not parts:
            return RunResult(self.code, "skipped", "부품(PartInstance)이 없습니다. E3 부품 선정이 먼저 필요합니다.")
        self.read_view()
        S = self._specs(parts)
        order = self.tool("steps.build_dag", steps.build_dag, S)
        ai_used = self._polish(S)
        return self._commit(S, order, ai_used)

    def _specs(self, parts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        g = self.graph
        T = steps.templates()
        S: dict[str, dict[str, Any]] = {}
        role_of = {p["id"]: p.get("role") or (g.get(p.get("block", "")) or {}).get("role") for p in parts}
        name_of = {p["id"]: p.get("name") or p.get("catalog_id") or p["id"] for p in parts}
        custom = {c["id"]: c for c in g.by_type("CustomPart")}
        name_of.update({cid: c["purpose"] for cid, c in custom.items()})
        plans = {pp["part"]: pp for pp in g.by_type("ProcessPlan")}

        def add(key: str, phase: str, kind: str, action: str, expected: str, verify: dict[str, Any], **kw: Any) -> None:
            hz = sorted(set(kw.pop("hazards", [])))
            S[key] = {"phase": phase, "kind": kind, "action": action, "expected": expected, "verify": verify,
                      "after": kw.pop("after", []), "refs": kw.pop("refs", []), "hazards": hz,
                      "warning": " ".join(T["hazard_text"].get(h, h) for h in hz), "minutes": kw.pop("minutes", 10), **kw}

        def role_h(pid: str) -> list[str]:
            return T["role_hazards"].get(role_of.get(pid) or "", [])

        # 0) 안전 확인
        dom = next((a for a in g.by_type("Assumption") if a.get("key") == "domain_pack"), None)
        pack_h = (domain.load_pack(dom["value"]).get("hazards", []) if dom and dom.get("value") else [])
        all_h = set(pack_h) | {h for p in parts for h in role_h(p["id"])} | \
            {h for pp in plans.values() for h in T["process_hazards"].get(pp["process"], [])}
        root = []
        if all_h:
            add("safety", "safety", "safety", "시작 전에 이 프로젝트의 위험과 대비책을 읽고 보호자·지도교사와 함께 확인합니다.",
                "보호자·지도교사 확인 기록", {"method": "confirm", "by": "guardian_or_teacher"},
                hazards=all_h, minutes=T["minutes"]["safety"])
            root = ["safety"]

        # 1) 주문 (해외 조달 품목이 먼저: 결제 후 취소 불가, 오래 걸림)
        buy = [plans.get(p["id"]) or {"part": p["id"], "domestic": None, "lead_days": None} for p in parts]
        qty_of = {p["id"]: p["qty"] for p in parts}
        orders = []
        for label, grp in (("overseas", [b for b in buy if b.get("domestic") is False]),
                           ("domestic", [b for b in buy if b.get("domestic") is not False])):
            if not grp:
                continue
            lead = max((b.get("lead_days") or 0) for b in grp)
            names = "; ".join(f"{name_of[b['part']]} ×{qty_of[b['part']]}" for b in grp)
            add(f"order:{label}", "order", "order",
                ("해외 조달 부품 주문 (결제 후 취소·반품 불가, 가장 먼저): " if label == "overseas" else "부품 주문: ") + names,
                f"주문 완료 · 도착 예정 {lead or '?'}일 이내", {"method": "confirm", "by": "user"},
                items=[b["part"] for b in grp], after=list(root), minutes=T["minutes"]["order"], seq=0 if label == "overseas" else 1)
            orders.append(f"order:{label}")
        made: dict[str, str] = {}
        for vg in sorted(g.by_type("VendorGuide"), key=lambda v: v["id"]):
            key = f"order:{vg['key']}"
            v0 = (vg.get("vendors") or [{}])[0]
            where = "메이커스페이스 예약" if vg.get("where") == "makerspace" else f"외주 주문 ({v0.get('name', '업체')})"
            add(key, "order", "order_vendor", f"{where}: " + ", ".join(name_of.get(c, c) for c in vg["parts"]) +
                ". 점검표: " + " / ".join(vg.get("checklist", [])[:3]),
                "주문·예약 완료", {"method": "confirm", "by": "user"}, items=list(vg["parts"]), after=list(root),
                minutes=T["minutes"]["order"])
            orders.append(key)
            for cid in vg["parts"]:
                c = custom.get(cid)
                if c:
                    made[cid] = self._fab_step(add, c, plans.get(cid), after=[key], receive=vg.get("where") == "vendor")

        # 2) 직접 만드는 전용 부품
        for cid, c in sorted(custom.items()):
            pp = plans.get(cid)
            if cid not in made and (pp is None or pp.get("where") == "self"):
                made[cid] = self._fab_step(add, c, pp, after=list(root))

        # 3) 책상 위 시험: 전원 → 보드 → 장치 하나씩
        rails = sorted(g.by_type("Rail"), key=lambda r: r.get("nominal_v", 0))
        logic = next((r for r in rails if 3.0 <= float(r.get("nominal_v", 0)) <= 5.5), None)
        blk_v = next((b.get("spec", {}).get("out_v") for b in g.by_type("FunctionBlock") if b["role"] == "power_regulation"), None)
        v = float(logic["nominal_v"]) if logic else float(blk_v or 5.0)
        tol = T["power_test"]["tol_pct"]
        power = [p for p in parts if role_of[p["id"]] in T["power_roles"]]
        prev = None
        if power:
            add("bench:power", "bench", "bench_power", T["power_test"]["action"],
                f"출력 {v:g} V ±{tol}% ({v * (1 - tol / 100):.2f}~{v * (1 + tol / 100):.2f} V)",
                {"method": "measure", "quantity": "voltage_v", "target": v, "tol_pct": tol, "tool": "멀티미터"},
                refs=[p["id"] for p in power] + ([logic["id"]] if logic else []),
                hazards=[h for p in power for h in role_h(p["id"])], after=orders + list(root),
                minutes=T["power_test"]["minutes"])
            prev = "bench:power"
        ctrl = [p for p in parts if role_of[p["id"]] == "controller"]
        if ctrl:
            bt = T["board_test"]
            add("bench:board", "bench", "bench_board", f"{bt['action']} (보드: {name_of[ctrl[0]['id']]})",
                "직렬 모니터에 " + " / ".join(bt["expect"]), {"method": "serial", "expect": list(bt["expect"])},
                refs=[ctrl[0]["id"]], after=[prev] if prev else orders + list(root), minutes=bt["minutes"],
                test={"name": bt["name"], "expect": list(bt["expect"])})
            prev = "bench:board"
        bench_of: dict[str, str] = {}
        # 보조 전원 변환(서보 레일 등): MCU 핀이 없어 직렬 시험을 못 하므로 출력 전압을 잰다. 서보를 꽂기 전에.
        rt = T["rail_test"]
        for p in [p for p in parts if role_of[p["id"]] in T["rail_roles"]]:
            rail = next((r for r in rails if r.get("source") == p["id"]), None)
            blk = g.get(p.get("block", "")) or {}
            rv = float(rail["nominal_v"]) if rail else float((blk.get("spec") or {}).get("out_v") or rt["default_v"])
            for u in range(int(p["qty"])):
                key = f"bench:{p['id']}#{u}"
                unit = f" #{u + 1}" if int(p["qty"]) > 1 else ""
                add(key, "bench", "bench_rail", f"{name_of[p['id']]}{unit}: {rt['action']}",
                    f"출력 {rv:g} V ±{rt['tol_pct']}% ({rv * (1 - rt['tol_pct'] / 100):.2f}~{rv * (1 + rt['tol_pct'] / 100):.2f} V)",
                    {"method": "measure", "quantity": "voltage_v", "target": rv, "tol_pct": rt["tol_pct"], "tool": "멀티미터"},
                    refs=[p["id"]] + ([rail["id"]] if rail else []), after=[prev] if prev else orders + list(root),
                    minutes=rt["minutes"])
                bench_of.setdefault(p["id"], key)
                prev = key
        rank = T["order_rank"]
        devices = [p for p in parts if role_of[p["id"]] not in T["power_roles"] + T["rail_roles"] + ["controller"]
                   + T["no_bench_roles"] and not self._is_passive(p)]
        devices.sort(key=lambda p: (rank.get(T["role_class"].get(role_of[p["id"]] or "", ""), 2), p["id"]))
        nets = g.by_type("Net")
        for p in devices:
            for u in range(int(p["qty"])):
                key = f"bench:{p['id']}#{u}"
                tst = self._test_for(p, role_of[p["id"]])
                wires = self._wires(p["id"], nets)
                wtxt = (" 배선: " + "; ".join(f"{w['color']} {' ↔ '.join(w['pins'])}" for w in wires)) if wires else \
                    " (핀 연결표는 E5 배선이 끝나면 여기에 나옵니다)"
                unit = f" #{u + 1}" if int(p["qty"]) > 1 else ""
                add(key, "bench", "bench_device", f"{name_of[p['id']]}{unit}: {tst['action']}{wtxt}",
                    "직렬 모니터에 " + " / ".join(tst["expect"]) + (f" · 눈으로: {tst['visual']}" if tst.get("visual") else ""),
                    {"method": "serial", "expect": tst["expect"], **({"visual": tst["visual"]} if tst.get("visual") else {})},
                    refs=[p["id"]], hazards=role_h(p["id"]), after=[prev] if prev else orders + list(root),
                    minutes=T["minutes"]["bench_device"], wires=wires, test={"name": tst["name"], "expect": tst["expect"]},
                    **({"tip": tst["tip"]} if tst.get("tip") else {}))
                bench_of.setdefault(p["id"], key)
                prev = key
        last_bench = prev

        # 4) 조립 (E7 의 배치·체결을 따라)
        plc = {pl["key"]: pl for pl in g.by_type("Placement")}
        mates = sorted((m for m in g.by_type("Mate") if m.get("kind") not in ("loose", "integrated")), key=lambda m: m["key"])
        boxes = {k: (pl["box"][0], pl["box"][1]) for k, pl in plc.items() if pl.get("box") and not pl.get("approx")}
        asm_of: dict[tuple[str, int], str] = {}
        battery, lids, asm_keys = [], [], []
        depth = {m["a"] + "#" + str(m["a_unit"]): 1 for m in mates}
        for _ in range(8):
            for m in mates:
                pk = f"{m['b']}#{m['b_unit']}"
                depth[f"{m['a']}#{m['a_unit']}"] = depth.get(pk, 0) + 1

        def draw_all() -> dict[str, Any]:
            """조립 단계 그림을 한꺼번에 (도구 호출 1회 — 단계 수만큼 부르면 12회 상한을 넘는다)."""
            out = {}
            for mm in mates:
                k = f"{mm['a']}#{mm['a_unit']}"
                if k in boxes:
                    svg = steps.figure_svg(boxes, [k], f"{name_of.get(mm['a'], mm['a'])} → {name_of.get(mm['b'], mm['b'])}",
                                           "side" if mm["kind"] == "shaft" else "top")
                    out[k] = artifacts.store().put(svg, f"step_{mm['a']}_{mm['a_unit']}.svg", "svg")
            return out

        figs = self.tool("steps.figure", draw_all) if mates and boxes else {}
        for m in mates:
            a, b = m["a"], m["b"]
            key = f"asm:{a}#{m['a_unit']}"
            asm_of[(a, m["a_unit"])] = key
            after = [x for x in (made.get(a), made.get(b), bench_of.get(a), last_bench) if x]
            act, exp = self._asm_text(m, name_of, custom)
            ck = f"{a}#{m['a_unit']}"
            fig = figs.get(ck)
            is_lid = (custom.get(a) or {}).get("template") == "enclosure_lid"
            add(key, "close" if is_lid else "assemble", "close" if is_lid else "assemble", act, exp,
                {"method": "visual", "check": "그림과 같은 위치·방향, 흔들림 없음"},
                refs=[a, b], hazards=role_h(a) + role_h(b) + (role_h(m["on"]) if m.get("on") else []), after=after, minutes=T["minutes"]["close" if is_lid else "assemble"],
                figure=fig, fastener=m.get("fastener"), seq=depth.get(ck, 1) * 10)
            (lids if is_lid else battery if role_of.get(a) == "power_source" else asm_keys).append(key)
        mate_of = {}
        for x in mates:   # 같은 키면 앞의 것 (예전 next() 와 같음)
            mate_of.setdefault(f"asm:{x['a']}#{x['a_unit']}", x)
        for key in list(S):  # 자식은 부모가 고정된 다음 (체결은 고정 대상 다음)
            if not key.startswith("asm:") or key == "asm:pending":
                continue
            m = mate_of[key]
            parent = asm_of.get((m["b"], m["b_unit"]))
            on = asm_of.get((m["on"], m["a_unit"])) if m.get("on") else None
            if self._through(m) and parent:   # 부모를 고정하는 볼트가 이 부품까지 관통: 이 부품을 먼저 대고 있어야 함
                S[parent]["after"].append(key)
                S[parent]["action"] += f" (볼트가 {name_of.get(m['a'], m['a'])} 까지 함께 관통)"
                continue
            for dep in (parent, on):
                if dep and dep not in S[key]["after"]:
                    S[key]["after"].append(dep)
        for k in battery:  # 배터리는 다른 조립이 끝난 뒤 맨 마지막에
            S[k]["after"] += [x for x in asm_keys if x not in S[k]["after"]]
        if not mates and parts:
            text = ("E7 배치는 끝났지만 고정할 자리가 정해진 부품이 없습니다 (모두 근사 배치). 부품을 바탕에 맞춰 놓고 고정합니다 — "
                    "정확한 순서는 E6 전용 부품 자리나 E4 장착 정보(mech.features)가 생기면 나옵니다.") if plc else \
                "부품 배치(E7)가 끝나면 조립 순서가 여기에 나옵니다."
            add("asm:pending", "assemble", "assemble", text, "—",
                {"method": "confirm", "by": "user"}, after=[last_bench] if last_bench else list(root))
            asm_keys.append("asm:pending")

        # 5) 배선 → 닫기 → 요구사항 확인
        expects = [e for k, s in S.items() if s["kind"] in ("bench_board", "bench_device") for e in s["verify"]["expect"]]
        add("wire", "wire", "wire", "책상 위 시험 때와 같은 색·핀으로 전선을 다시 연결하고 케이블 타이로 정리합니다. "
                                    "케이스를 닫기 전에 합니다.",
            "직렬 모니터에 모든 시험 줄이 다시 나옴", {"method": "serial", "expect": expects},
            refs=[n["id"] for n in nets], after=asm_keys + battery + ([last_bench] if last_bench else []),
            minutes=T["minutes"]["wire"])
        for k in lids:
            S[k]["after"].append("wire")
        for r in sorted(g.by_type("Requirement"), key=lambda r: r["id"]):
            if r.get("verify_by") not in ("test", "measure"):
                continue
            sense = r.get("sense") or SENSE.get(r["metric"])
            tol = r.get("tolerance") or 0
            if sense == "min" and isinstance(r["target"], (int, float)):
                exp = f"{r['target'] - tol:g} {r['unit']} 이상 (목표 {r['target']}" + (f" ±{tol}" if tol else "") + ")"
            elif sense == "max" and isinstance(r["target"], (int, float)):
                exp = f"{r['target'] + tol:g} {r['unit']} 이하 (목표 {r['target']}" + (f" ±{tol}" if tol else "") + ")"
            else:
                exp = f"{r['target']} {r['unit']}" + (f" ±{r['tolerance']}" if r.get("tolerance") else "")
            add(f"final:{r['id']}", "final", "final",
                f"요구사항 확인 — {r['text']}: 목표 {r['target']} {r['unit']}. 같은 조건으로 3번 재고 평균과 범위를 기록합니다.",
                exp,
                {"method": "measure", "quantity": r["metric"], "target": r["target"], "tol": r.get("tolerance"),
                 "unit": r["unit"], "repeat": 3, **({"sense": sense} if sense else {})},
                refs=[r["id"]], after=["wire"] + lids, minutes=T["minutes"]["final"])
        for s in S.values():
            s["after"] = sorted(set(a for a in s["after"] if a in S))
        return S

    # ---------------------------------------------------------------- 단계 템플릿 보조
    def _fab_step(self, add, c: dict[str, Any], pp: dict[str, Any] | None, after: list[str], receive: bool = False) -> str:
        T = steps.templates()
        L = max(c["geometry"]["bbox_mm"])
        proc = (pp or {}).get("process") or c.get("process_assumed", "fdm")
        tol = 0.5 if proc in ("fdm", "sla") else 0.2
        st = (pp or {}).get("settings") or {}
        est = st.get("estimate") or {}
        if receive:
            act = f"도착한 {c['purpose']} ×{c['qty']} 를 확인합니다 (외주)."
        elif proc == "laser":
            act = f"{c['purpose']} ×{c['qty']} 레이저 절단 — {st.get('material', '')}, DXF 1:1."
        else:
            act = (f"{c['purpose']} ×{c['qty']} 출력 — {st.get('material', 'PLA')}, 층 {st.get('layer_mm', 0.2)} mm, "
                   f"채움 {st.get('infill_pct', 30)}%, {st.get('orientation', '가장 넓은 평면을 베드에')}.")
            if est.get("minutes"):
                act += f" 예상 {est['minutes']:g} 분."
        if (pp or {}).get("where") == "makerspace":
            act += " 메이커스페이스에서 (안전·장비 교육 후 예약)."
        key = f"{'receive' if receive else 'fab'}:{c['id']}"
        add(key, "fabricate", "fabricate", act, f"캘리퍼로 잰 가장 긴 변 {L:g} mm (±{tol})",
            {"method": "measure", "quantity": "length_mm", "target": L, "tol": tol, "tool": "캘리퍼"},
            refs=[c["id"]], hazards=[] if receive else T["process_hazards"].get(proc, []), after=after,
            minutes=int(est.get("minutes") or 0) + T["minutes"]["fabricate_extra"])
        return key

    @staticmethod
    def _is_passive(p: dict[str, Any]) -> bool:
        feats = {f.get("kind") for f in (p.get("mech") or {}).get("features", [])}
        return bool(feats & {"bore", "ball"}) and not p.get("interfaces")

    def _test_for(self, p: dict[str, Any], role: str | None) -> dict[str, Any]:
        T = steps.templates()
        kinds = [i.get("kind") if isinstance(i, dict) else str(i) for i in p.get("interfaces") or []]
        kind = next((k for k in TEST_KINDS if k in kinds), "GPIO")
        base = dict(T["tests"][kind])
        rt = T["role_tests"].get(role or "")
        if rt:
            src = next((t for t in T["tests"].values() if t["name"] == rt["name"]), {})
            base = {**src, **{k: v for k, v in rt.items()}}
        exp = base["expect"]
        if "{addr}" in exp:
            addr = self._i2c_addr(p)
            exp = exp.format(addr=addr) if addr else base["expect_noaddr"]
        return {"name": base["name"], "action": base["action"], "expect": [exp], "visual": base.get("visual"),
                "tip": base.get("tip")}

    @staticmethod
    def _i2c_addr(p: dict[str, Any]) -> str | None:
        cands: list[Any] = []
        for itf in p.get("interfaces") or []:
            if isinstance(itf, dict) and itf.get("kind") == "I2C":
                cands += [itf.get("address"), (itf.get("params") or {}).get("address"), itf.get("addresses")]
        specs = (p.get("snapshot") or {}).get("specs") or {}
        cands += [specs.get("i2c_addr"), specs.get("i2c_address")]
        for c in cands:
            if isinstance(c, list) and c:
                c = c[0]
            if isinstance(c, int):
                return f"0x{c:02X}"
            if isinstance(c, str) and c:
                return c if c.lower().startswith("0x") else f"0x{int(c):02X}"
        return None

    @staticmethod
    def _wires(pid: str, nets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        T = steps.templates()["wire_colors"]
        out, k = [], 0
        for n in sorted(nets, key=lambda n: n.get("name", n["id"])):
            mem = [str(m) for m in n.get("members", [])]
            if not any(m.split(".")[0] == pid for m in mem):
                continue
            col = (n.get("wire") or {}).get("color")
            col = T["names"].get(str(col).lower()) if col and str(col).isascii() else col  # 모르는 영어 이름은 버림
            if col:
                pass
            elif n.get("cls") in ("power", "ground"):
                col = T[n["cls"]]
            else:
                col = T["signal"][k % len(T["signal"])]
                k += 1
            out.append({"net": n.get("name", n["id"]), "pins": mem, "color": col,
                        "gauge_awg": (n.get("wire") or {}).get("gauge_awg")})
        return out

    @staticmethod
    def _through(m: dict[str, Any]) -> bool:
        return m.get("kind") == "bolted" and not m.get("fastener") and bool(m.get("note"))

    def _asm_text(self, m: dict[str, Any], name_of: dict[str, str], custom: dict[str, Any]) -> tuple[str, str]:
        a, b = name_of.get(m["a"], m["a"]), name_of.get(m["on"] or m["b"], m["on"] or m["b"])
        f = m.get("fastener")
        kind = m.get("kind")
        if self._through(m):
            return f"{a} 를 {b} 에 그림 자리대로 대고 구멍을 맞춰 잡고 있습니다 — {m['note']}.", "구멍이 일직선"
        if kind == "shaft":
            return f"{a} 를 {b} 축에 끝까지 끼웁니다 (축의 평평한 면을 맞춤).", "손으로 돌려도 헛돌지 않는다"
        if kind == "strap":
            return f"{a} 를 {b} 위 그림 자리에 양면테이프나 케이블 타이로 고정합니다 (장착 구멍 정보 없음).", "흔들리지 않는다"
        if kind == "joint":
            return f"{a} 를 {b} 서보 혼에 고정합니다 (팔 기구는 근사 모델 — 실제 혼 구멍에 맞춰 확인).", "관절이 끝까지 걸림 없이 돈다"
        if f:
            ins = "열 삽입 너트를 인두로 먼저 넣고, " if f.get("insert") else ""
            nut = " + 너트" if f.get("nut") else ""
            return (f"{a} 를 {b} 에 고정 — {ins}{f['thread']}×{f['length_mm']} 볼트 {f['qty']}개{nut}.",
                    "그림과 같은 위치·방향, 흔들림 없음")
        return f"{a} 를 {b} 에 맞춰 놓습니다.", "그림과 같은 위치"

    def _polish(self, S: dict[str, dict[str, Any]]) -> bool:
        if not self.llm.available():
            return False
        ai = self.tool("llm.step_text", self.llm.json, system=_AI_SYSTEM,
                       prompt=json.dumps([{"key": k, "action": s["action"]} for k, s in S.items()], ensure_ascii=False),
                       schema=_AI_SCHEMA, engine=self.code, log=self.graph.ai_log)
        used = False
        for it in (ai or {}).get("steps", []):
            s = S.get(it["key"])
            if s and _nums(it["action"]) == _nums(s["action"]):
                s["action_rule"], s["action"], s["ai_text"] = s["action"], it["action"], True
                used = True
            else:
                record_discard(self.graph.ai_log, self.code, it,
                               "숫자가 원래 문장과 다름" if s else "없는 단계 key")
        return used

    # ================================================================ 반영
    def _commit(self, S: dict[str, dict[str, Any]], order: list[str], ai_used: bool) -> RunResult:
        g = self.graph
        old = {s.get("key"): s for s in g.by_type("Step")}
        ref = {k: (old[k]["id"] if k in old else f"$st{i}") for i, k in enumerate(order)}
        state = self._states(S, order, old)
        p = self.new_patch("조립 지침 단계 (선후 정렬, 단계별 검증)", ai=ai_used)
        for i, k in enumerate(order):
            s = dict(S[k])
            s.pop("seq", None)
            node = {"type": "Step", "key": k, "order": i + 1, **s, "after": [ref[a] for a in s["after"]],
                    "sig": _sig(S[k]), "state": state[k]["state"], "result": state[k]["result"],
                    "verified": "ai_estimate" if s.get("ai_text") else "rule"}
            ex = old.get(k)
            if ex is None:
                p.add_node({"id": ref[k], **node})
            elif ex.get("status") != "locked":
                changed = {f: v for f, v in node.items() if f != "type" and ex.get(f) != v and f not in ex.get("locked_fields", [])}
                if changed:
                    p.update(ex["id"], **changed)
            want = {(ref[k], "after", ref[a]) for a in s["after"]}
            want |= {(ref[k], "verifies", r) for r in s["refs"] if r in g.nodes}
            have = {e for e in g.edges if e[0] == ref[k] and e[1] in ("after", "verifies")} if ex else set()
            for e in sorted(want - have):
                p.add_edge(*e)
            for e in sorted(have - want):
                p.remove_edge(*e)
        for k, ex in old.items():
            if k not in S and ex.get("status") != "locked":
                p.remove_node(ex["id"])
        total = sum(S[k]["minutes"] for k in order)
        nb = sum(1 for k in order if S[k]["phase"] == "bench")
        msg = (f"단계 {len(order)}개 (책상 위 시험 {nb}, 조립 {sum(1 for k in order if S[k]['phase'] in ('assemble', 'close'))}) · "
               f"예상 작업 {total / 60:.1f} 시간 · 위험 표시 단계 {sum(1 for k in order if S[k]['hazards'])}")
        # E9 에 온 변경 요청(예: E14 '위험 표시 필요')은 단계를 다시 만들면서 반영했다 → 이 패치와 함께 done
        for cr in g.by_type("ChangeRequest"):
            if cr.get("to") == self.code and cr.get("state") in ("open", "queued"):
                p.update(cr["id"], state="done")
        if not p.ops:
            return RunResult(self.code, "ok", "바뀐 것 없음 · " + msg)
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        return RunResult(self.code, "ok", msg, revs=[res.rev or 0])

    @staticmethod
    def _states(S, order, old) -> dict[str, dict[str, Any]]:
        """내용(sig)이 그대로인 단계는 done/failed 결과를 지키고, 나머지는 선행이 다 끝났으면 ready."""
        out: dict[str, dict[str, Any]] = {}
        for k in order:
            ex = old.get(k)
            if ex and ex.get("sig") == _sig(S[k]) and ex.get("state") in ("done", "failed"):
                out[k] = {"state": ex["state"], "result": ex.get("result")}
                continue
            ready = all(out[a]["state"] == "done" for a in S[k]["after"])
            out[k] = {"state": "ready" if ready else "locked", "result": None}
        return out

    # ================================================================ 판정 (제작 중 지원)
    def _judge(self, task: Task) -> RunResult:
        g = self.graph
        sid = task.constraints.get("step") or (task.targets[0] if task.targets else None)
        st = g.nodes.get(sid) or next((s for s in g.by_type("Step") if s.get("key") == sid), None)
        if not st:
            return RunResult(self.code, "needs_review", f"단계를 찾지 못했습니다: {sid}")
        if st.get("state") == "locked":
            return RunResult(self.code, "needs_review", f"{st['id']} 은 아직 잠겨 있습니다. 선행 단계 {st['after']} 를 먼저 끝내세요.")
        try:
            from ..services import safety  # E14: 위험 단계는 보호자·지도교사 확인이 먼저
        except ImportError:  # E14 가 설치되지 않은 구성만 안전 잠금 없이 진행
            safety = None
        try:
            gate = safety.step_gate(g, st["id"]) if safety else {"locked": False, "banners": []}
        except Exception as e:  # noqa: BLE001 - 안전 상태를 못 읽으면 닫힌 쪽으로 (fail-closed)
            return RunResult(self.code, "needs_review", f"{st['id']}: 안전 확인 상태를 읽지 못해 진행하지 않습니다 ({e}).")
        if gate.get("locked"):
            titles = ", ".join(b.get("title", "") for b in gate.get("banners", []))
            return RunResult(self.code, "needs_review", f"{st['id']}: 보호자·지도교사 확인이 먼저 필요합니다 ({titles}).")
        v = st.get("verify") or {}
        if task.kind == "check_log":
            if v.get("method") != "serial":
                return RunResult(self.code, "needs_review", f"{st['id']} 은 직렬 로그가 아니라 {v.get('method')} 로 확인하는 단계입니다.")
            r = self.tool("steps.check_log", steps.check_log, v.get("expect", []), task.constraints.get("log", ""))
            ok = r["pass"]
            result = {"method": "serial", "pass": ok, "found": r["found"], "missing": r["missing"], "fails": r["fails"],
                      "diagnosis": r["diagnosis"]}
        else:
            val = task.constraints.get("value")
            if v.get("method") == "serial":  # 원칙 6: 시험 단계는 직렬 로그로만 통과한다 (확인 버튼으로 건너뛸 수 없음)
                return RunResult(self.code, "needs_review",
                                 f"{st['id']} 은 직렬 로그로 판정하는 단계입니다. 직렬 모니터 출력을 붙여 주세요 "
                                 f"(python -m hwcopilot step {st['id']} --log 파일).")
            if v.get("method") == "measure":
                if not isinstance(val, (int, float)):
                    return RunResult(self.code, "needs_review", f"{st['id']}: 잰 값(value)이 필요합니다.")
                tgt = float(v["target"])
                tol = abs(tgt) * v["tol_pct"] / 100 if v.get("tol_pct") is not None else float(v.get("tol") or 0)
                sense = v.get("sense") or (SENSE.get(v.get("quantity", "")) if st.get("kind") == "final" else None)
                if sense == "min":  # 클수록 좋은 값: 목표를 넘는 것은 통과
                    ok, rng = val >= tgt - tol - 1e-9, f"{tgt - tol:g} 이상"
                elif sense == "max":
                    ok, rng = val <= tgt + tol + 1e-9, f"{tgt + tol:g} 이하"
                else:
                    ok, rng = abs(val - tgt) <= tol + 1e-9, f"{tgt}±{tol:g}"
                result = {"method": "measure", "pass": ok, "value": val, "target": tgt, "tol": round(tol, 4),
                          **({"sense": sense} if sense else {}),
                          "diagnosis": "" if ok else f"{val} 은 {rng} 범위 밖입니다"}
            else:
                role = str(task.constraints.get("role") or "")
                if v.get("by") == "guardian_or_teacher" and role not in GUARDIAN_ROLES:
                    return RunResult(self.code, "needs_review",
                                     f"{st['id']} 은 보호자·지도교사가 확인하는 단계입니다. 확인한 사람의 역할(보호자/지도교사)을 "
                                     f"함께 보내 주세요 (python -m hwcopilot step {st['id']} --ok --by 이름 --role 지도교사).")
                ok = True
                result = {"method": v.get("method", "confirm"), "pass": True, "by": task.constraints.get("by", "user"),
                          **({"role": role} if role else {})}
        p = self.new_patch(f"{st['id']} 판정: {'통과' if ok else '실패'}")
        p.update(st["id"], state="done" if ok else "failed", result=result)
        if ok:  # 다음 단계 잠금 해제
            done = {s["id"] for s in g.by_type("Step") if s.get("state") == "done"} | {st["id"]}
            for s in g.by_type("Step"):
                if s.get("state") == "locked" and st["id"] in s.get("after", []) and all(a in done for a in s["after"]):
                    p.update(s["id"], state="ready")
        else:  # 뒤 단계 중 아직 하지 않은(ready) 것은 다시 잠근다 (전이적으로)
            succ: dict[str, list[str]] = {}
            for s in g.by_type("Step"):
                for a in s.get("after", []):
                    succ.setdefault(a, []).append(s["id"])
            stack, seen = list(succ.get(st["id"], [])), set()
            while stack:
                sid2 = stack.pop()
                if sid2 in seen:
                    continue
                seen.add(sid2)
                if g.nodes[sid2].get("state") == "ready":
                    p.update(sid2, state="locked")
                stack += succ.get(sid2, [])
        res = self.gate.submit(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        msg = f"{st['id']} {'통과 — 다음 단계가 열렸습니다' if ok else '실패'}"
        if not ok and result.get("diagnosis"):
            msg += f": {result['diagnosis']}"
        return RunResult(self.code, "ok" if ok else "needs_review", msg, revs=[res.rev or 0])


ENGINE = AssemblyEngine
