"""E3 부품 추천 — 기능 블록마다 부품 후보와 순위 (권장·저예산·고성능 3안).

AI가 맡는 부분 : 절충 설명 문장  [HWCOPILOT_USE_AI=1 일 때, 숫자는 만들지 않음]
일반 코드     : 사이징 계산(여유 포함), 조건 필터, 조합 탐색과 점수, 결정론적 호환성 검사(compat.check)

조사 보고서(하드웨어 설계 사이트 엔진 도구 조사.md) 반영:
  - 닫힌 세계: 카탈로그에 없는 부품은 만들지 않는다. 후보가 없으면 "사람 검토 필요(미검증)"로 멈춘다.
  - 순서: 요구사항 수치 → 계산기가 여유 있는 범위 → 조건 필터 → 점수 → 결정론적 호환성 규칙으로 최종 조합.
  - 국내 재고 우선. 마감이 빠듯하면(E1 의 sourcing=domestic_only) 해외 조달 Offer 는 아예 뺀다.
  - 가격은 견적이 아니라 범위. 구매 링크는 사람이 확인한 것만 (없으면 null).
  - 표준품이 없거나 전용 설계가 필요한 블록은 E6 에 변경 요청(ChangeRequest)을 남긴다.
  - 카탈로그 사본을 PartInstance 아래 복사해 둔다.

쓰는 노드: PartSpec, PartInstance       연결: PartInstance -implements-> FunctionBlock
"""
from __future__ import annotations

import itertools
import math
from typing import Any

from ..ai_discard import record_discard
from ..services import catalog, compat, sizing
from .base import Engine, RunResult, Task

# 서로 전기적으로 얽혀 있어 함께 골라야 하는 역할 (조합 탐색)
COUPLED_ROLES = ("controller", "power_source", "drive_motor", "motor_driver", "power_regulation", "servo",
                 "servo_power", "bldc_motor", "esc", "thruster", "vision_compute")
MARGIN_KEYS = {
    "drive_motor": ("drive_torque", "drive_rpm"),
    "servo": ("servo_torque",),
    "servo_power": ("servo_power_current",),
    "power_regulation": ("power_regulation_current",),
    "power_source": ("battery_current", "battery_capacity"),
    "bldc_motor": ("thrust",),
}
TIER_KO = {"recommended": "권장", "budget": "저예산", "performance": "고성능"}
TOP_K = 4
MAX_COMBOS = 20000
DEFAULTS = {"wheel_d_mm": 65.0}

TIER_WHY = {
    "recommended": "조건을 모두 만족하는 조합 중 비용·국내 재고·경고 수를 함께 본 최선",
    "budget": "조건을 모두 만족하는 조합 중 가장 싼 조합",
    "performance": "조건을 모두 만족하는 조합 중 여유(최소 마진)가 가장 큰 조합",
}

_AI_SCHEMA = {
    "type": "object",
    "properties": {"explanations": {"type": "array", "items": {
        "type": "object", "properties": {"block": {"type": "string"}, "text": {"type": "string"}},
        "required": ["block", "text"], "additionalProperties": False}}},
    "required": ["explanations"], "additionalProperties": False,
}
_AI_SYSTEM = ("너는 고등학생에게 부품 선택의 절충을 설명하는 조교다. 주어진 3안(권장·저예산·고성능)과 계산 결과만 "
              "근거로, 블록마다 두 문장 이내로 설명한다. 새 숫자나 새 부품을 만들지 않는다.")


def _mid(offer: dict[str, Any]) -> float:
    return sum(offer["price_krw"]) / 2


def sizing_context(req: dict[str, Any], blocks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """요구사항·블록 → 사이징 문맥 ctx (compat.evaluate 의 입력). 순수 함수 (설계자 도구도 씀)."""
    ctx: dict[str, Any] = {"calcs": []}

    def t(metric: str, default: Any = None) -> Any:
        r = req.get(metric)
        return r["target"] if r and isinstance(r["target"], (int, float)) else default

    mass = t("mass", 1.0)
    ctx["mass_kg"] = mass
    ctx["runtime_min"] = t("runtime") or t("flight_time")
    if "drive_motor" in blocks:
        n = blocks["drive_motor"]["spec"].get("qty", 2)
        d = sizing.drive_requirements(mass, t("speed", 0.3), t("incline", 0.0), n, DEFAULTS["wheel_d_mm"])
        ctx["drive"] = d["value"]
        ctx["calcs"].append({"fn": "calc.drive_requirements", "inputs": d["inputs"], "output": d["value"]})
    if "servo" in blocks:
        s = sizing.servo_requirements(t("payload", 0.05), t("reach", 200.0))
        ctx["servo"] = s["value"]
        ctx["calcs"].append({"fn": "calc.servo_requirements", "inputs": s["inputs"], "output": s["value"]})
    if "bldc_motor" in blocks:
        n = blocks["bldc_motor"]["spec"].get("qty", 4)
        m = sizing.multirotor_requirements(mass, t("thrust_to_weight", 2.0), n)
        ctx["thrust"] = m["value"]
        ctx["calcs"].append({"fn": "calc.multirotor_requirements", "inputs": m["inputs"], "output": m["value"]})
    return ctx


def qty_for(role: str, blocks: dict[str, dict[str, Any]], derived: dict[str, Any]) -> int:
    """역할의 개수. 드라이버·서보 전원은 계산(derived), ESC 는 모터 수를 따른다."""
    if role == "motor_driver":
        return derived.get("driver_qty", 1)
    if role == "servo_power":
        return derived.get("servo_power_qty", 1)
    if role == "esc":
        for r in ("bldc_motor", "thruster"):
            if r in blocks:
                return blocks[r]["spec"].get("qty", 1)
    return int(blocks[role]["spec"].get("qty", 1))


def build_selection(combo: dict[str, dict], blocks: dict[str, dict], ctx: dict[str, Any]) -> dict[str, dict]:
    """{역할: 카탈로그 부품} → compat.evaluate 에 넣을 sel {역할: {part, qty}} (개수 보정 포함). 순수 함수."""
    sel = {r: {"part": p, "qty": int(blocks[r]["spec"].get("qty", 1))} for r, p in combo.items()}
    if "esc" in sel:
        sel["esc"]["qty"] = qty_for("esc", blocks, {})
    res = compat.evaluate(sel, ctx)
    for r in ("motor_driver", "servo_power"):  # 개수가 계산에 따라 정해지는 역할
        if r in sel:
            sel[r]["qty"] = qty_for(r, blocks, res["derived"])
    return sel


class PartsEngine(Engine):
    code = "E3"
    name = "부품 추천"
    view = "architecture"
    recomputes_all = True
    # 예산·조달 방침(sourcing) 요구사항은 어느 블록과도 satisfies 로 이어지지 않아 stale 전파가 닿지 않는다.
    # 요구사항이 바뀌면 E0 가 E3 를 다시 돌리도록 입력으로 선언한다 (예: answer budget_krw 50000).
    inputs = ("Requirement",)

    # ------------------------------------------------------------------ 요구사항 → 사이징
    def _sizing(self, req: dict[str, Any], blocks: dict[str, dict[str, Any]]) -> dict[str, Any]:
        return sizing_context(req, blocks)

    # ------------------------------------------------------------------ 후보 찾기 (조건 필터)
    def _candidates(self, blocks: dict[str, dict[str, Any]], domestic_only: bool,
                    locked: dict[str, str]) -> tuple[dict[str, list], dict[str, str], dict[str, str]]:
        cands: dict[str, list] = {}
        custom: dict[str, str] = {}
        missing: dict[str, str] = {}
        for role, b in blocks.items():
            spec = b.get("spec", {})
            if spec.get("custom"):
                custom[role] = "전용 설계 블록 (구매 표준품 없음)"
                continue
            if role in locked:
                part = catalog.get(locked[role])
                if part and catalog.offers(part, domestic_only):
                    cands[role] = [part]
                    continue
                if part:   # 사람이 고정·요청한 부품은 바꾸지 않는다. 살 수 있는 Offer 가 없으면 사람 검토로 멈춘다
                    who = "요구사항에서 지정한" if role in getattr(self, "_requested", {}) else "고정한"
                    missing[role] = (f"{who} 부품 {part['name']} 은 " +
                                     ("국내 재고가 없습니다 (마감 때문에 해외 조달 불가). " if domestic_only
                                      else "살 수 있는 판매처가 없습니다. ") +
                                     "고정을 풀거나 마감·조달 조건을 바꾸세요.")
                    continue
                if role in getattr(self, "_requested", {}):   # 카탈로그에 없는 보드 ID — 다른 보드로 바꾸지 않음
                    missing[role] = f"요구사항에서 지정한 부품 {locked[role]} 이 카탈로그에 없습니다. 사람이 확인해야 합니다."
                    continue
            tags = {}
            if "kind" in spec:
                tags["kind"] = spec["kind"]
            if role == "vision_compute" and "tier" in spec:
                tags["tier"] = spec["tier"]
            found = catalog.search(role, tags or None, domestic_only)
            if found:
                cands[role] = found
            elif role in catalog.custom_roles():
                custom[role] = "카탈로그에 맞는 표준품이 없어 전용 부품으로 설계"
            else:
                any_offer = catalog.search(role, tags or None, False)
                missing[role] = ("국내 재고가 있는 후보가 없습니다 (마감 때문에 해외 조달 불가)." if any_offer and domestic_only
                                 else "카탈로그에 없는 부품입니다. 사람이 확인해 카탈로그에 넣어야 합니다 (닫힌 카탈로그 원칙).")
        return cands, custom, missing

    @staticmethod
    def _qty(role: str, blocks: dict[str, dict[str, Any]], derived: dict[str, Any]) -> int:
        return qty_for(role, blocks, derived)

    def _build_sel(self, combo: dict[str, dict], blocks: dict[str, dict]) -> dict[str, dict]:
        return build_selection(combo, blocks, self._ctx)

    def _cost(self, sel: dict[str, dict], domestic_only: bool, which: int | None = None) -> float:
        total = 0.0
        for x in sel.values():
            o = catalog.best_offer(x["part"], domestic_only)
            total += (_mid(o) if which is None else o["price_krw"][which]) * x["qty"]
        return total

    # ------------------------------------------------------------------ 조합 탐색 + 호환성 검사
    def _select(self, cands: dict[str, list], blocks: dict[str, dict], domestic_only: bool) -> dict[str, Any]:
        coupled = [r for r in COUPLED_ROLES if r in cands]
        indep = [r for r in cands if r not in coupled]

        def cheap_first(parts: list) -> list:
            return sorted(parts, key=lambda p: (catalog.best_offer(p, domestic_only)["price_krw"][0], p["id"]))

        # 조합 수가 상한을 넘을 때만 역할별 후보를 싼 순서로 줄인다 (최소 TOP_K 개는 유지하려 함)
        k = max((len(cands[r]) for r in coupled), default=1)
        while k > 1 and math.prod(min(k, len(cands[r])) for r in coupled) > MAX_COMBOS:
            k -= 1
        if k < TOP_K and math.prod(min(TOP_K, len(cands[r])) for r in coupled) <= MAX_COMBOS * 5:
            k = TOP_K
        pools = [cheap_first(cands[r])[:k] for r in coupled]

        def score_indep(role: str, part: dict, base: dict[str, dict]) -> tuple:
            trial = dict(base)
            trial[role] = {"part": part, "qty": int(blocks[role]["spec"].get("qty", 1))}
            res = compat.evaluate(trial, self._ctx)
            mine = [i for i in res["issues"] if role in i["roles"]]
            errs = sum(i["severity"] == "error" for i in mine)
            warns = sum(i["severity"] == "warning" for i in mine)
            o = catalog.best_offer(part, domestic_only)
            qwiic = 1 if part.get("tags", {}).get("qwiic") else 0
            return (errs, warns, not o["domestic"], o["price_krw"][0] - 2000 * qwiic, part["id"])

        def choose_indep(base: dict[str, dict]) -> dict[str, dict]:
            out = dict(base)
            for role in indep:  # 그리디: 앞에서 고른 것과 충돌하지 않는 것 (I2C 주소 등)
                best = min(cands[role], key=lambda p: score_indep(role, p, out))
                out[role] = {"part": best, "qty": int(blocks[role]["spec"].get("qty", 1))}
            return out

        indep_sel = {r: {"part": cheap_first(cands[r])[0], "qty": int(blocks[r]["spec"].get("qty", 1))} for r in indep}
        results: list[dict[str, Any]] = []
        for _round in range(2):  # 독립 역할을 고른 뒤 한 번 더 조합 탐색 (로직 레일 부하가 바뀌므로)
            results = []
            for combo_parts in itertools.product(*pools):
                sel = self._build_sel(dict(zip(coupled, combo_parts)), blocks)
                sel.update({r: dict(v) for r, v in indep_sel.items()})
                res = compat.evaluate(sel, self._ctx)
                results.append({"sel": sel, **res})
            best = min(results, key=lambda r: (sum(i["severity"] == "error" for i in r["issues"]),
                                               self._cost(r["sel"], domestic_only)))
            indep_sel = {r: v for r, v in choose_indep({r: v for r, v in best["sel"].items() if r in coupled}).items()
                         if r in indep}

        for r in results:  # 마지막 독립 선택으로 다시 평가
            for role, v in indep_sel.items():
                r["sel"][role] = dict(v)
            r.update(compat.evaluate(r["sel"], self._ctx))
        valid = [r for r in results if not any(i["severity"] == "error" for i in r["issues"])]
        pool = valid or results
        n_err = lambda r: sum(i["severity"] == "error" for i in r["issues"])  # noqa: E731
        min_err = min(n_err(r) for r in pool)
        pool = [r for r in pool if n_err(r) == min_err]
        base_cost = min(self._cost(r["sel"], domestic_only) for r in pool) or 1.0

        def rec_key(r: dict) -> tuple:
            warns = sum(i["severity"] == "warning" for i in r["issues"])
            overseas = sum(not catalog.best_offer(x["part"], domestic_only)["domestic"] for x in r["sel"].values())
            return (self._cost(r["sel"], domestic_only) / base_cost + 0.15 * warns + 0.3 * overseas,
                    sorted(x["part"]["id"] for x in r["sel"].values()))

        def perf_key(r: dict) -> tuple:
            m = min(r["margins"].values()) if r["margins"] else 0.0
            return (-m, self._cost(r["sel"], domestic_only))

        return {
            "valid": bool(valid),
            "recommended": min(pool, key=rec_key),
            "budget": min(pool, key=lambda r: (self._cost(r["sel"], domestic_only, 0), rec_key(r))),
            "performance": min(pool, key=perf_key),
        }

    # ------------------------------------------------------------------ E15 설계 초안 부품
    def _apply_draft(self, sel: dict[str, Any], cands: dict[str, list], blocks: dict[str, dict],
                     domestic_only: bool, locked: dict[str, str]) -> dict[str, dict[str, Any]]:
        """초안이 고른 카탈로그 부품으로 후보를 좁혀 다시 탐색한다. 오류 없는 조합이면 sel["recommended"] 를 그것으로
        바꾸고(저예산·고성능 안은 그대로), 아니면 일반 탐색 결과를 두고 이유를 남긴다. {역할: {catalog_id, kept, note}}"""
        draft = next(iter(self.graph.by_type("DesignDraft")), None)
        picks = {x["block_role"]: x for x in (draft or {}).get("parts", [])
                 if x.get("catalog_id") and x["block_role"] in cands and x["block_role"] not in locked}
        if not picks:
            return {}
        notes: dict[str, dict[str, Any]] = {}
        narrowed = dict(cands)
        for role, x in picks.items():
            part = next((c for c in cands[role] if c["id"] == x["catalog_id"]), None)
            if part is None:
                notes[role] = {"catalog_id": x["catalog_id"], "kept": False,
                               "note": f"초안과 다르게 고른 이유({role}): {x['catalog_id']} 이 조건(국내 재고·사양 태그)에 맞지 않음"}
            else:
                narrowed[role] = [part]
        live = {r: x for r, x in picks.items() if r not in notes}
        if not live:
            return notes
        trial = self.tool("select.draft", self._select, narrowed, blocks, domestic_only)
        best = trial["recommended"]
        errors = [i for i in best["issues"] if i["severity"] == "error"]
        if trial["valid"] and not errors:
            sel["recommended"] = best
            for role, x in live.items():
                notes[role] = {"catalog_id": x["catalog_id"], "kept": True,
                               "note": f"초안 선택 유지({role}): {x['catalog_id']} — {x.get('why', '')}".rstrip(" —")}
            return notes
        why = "; ".join(f"{i['rule']} {i['message']}" for i in errors)[:300] or "오류 없는 조합이 없음"
        for role, x in live.items():
            mine = [i for i in errors if role in i["roles"]]
            notes[role] = {"catalog_id": x["catalog_id"], "kept": False,
                           "note": f"초안과 다르게 고른 이유({role}): {x['catalog_id']} — "
                                   + ("; ".join(f"{i['rule']} {i['message']}" for i in mine)[:300] if mine else why)}
        return notes

    # ------------------------------------------------------------------ 실행
    def execute(self, task: Task) -> RunResult:
        g = self.graph
        fblocks = g.by_type("FunctionBlock")
        if not fblocks:
            return RunResult(self.code, "skipped", "기능 블록이 없습니다. E2 를 먼저 실행하세요.")
        self.read_view()
        req = {r["metric"]: r for r in g.by_type("Requirement")}
        blocks = {b["role"]: b for b in fblocks}
        domestic_only = (req.get("sourcing") or {}).get("target") == "domestic_only"
        budget = (req.get("budget") or {}).get("target")

        existing_spec = {s["block"]: s for s in g.by_type("PartSpec")}
        existing_inst = {p["block"]: p for p in g.by_type("PartInstance")}
        locked = {b["role"]: existing_inst[b["id"]]["catalog_id"] for b in fblocks
                  if b["id"] in existing_inst and "catalog_id" in existing_inst[b["id"]].get("locked_fields", [])}
        # 설명에서 보드를 지정했으면 (E1 의 metric="controller" 요구사항) 그 보드로 고정한다 — 사용자 고정과 같은 경로.
        # 조합이 안 맞아도 다른 보드로 몰래 바꾸지 않고 이유를 알린다. 사용자가 부품을 직접 고정했으면 그쪽이 우선.
        self._requested: dict[str, str] = {}
        want = (req.get("controller") or {}).get("target")
        if "controller" in blocks and isinstance(want, str) and want.startswith("cat:") and "controller" not in locked:
            locked["controller"] = want
            self._requested["controller"] = req["controller"]["id"]

        self._ctx = self.tool("calc.sizing", self._sizing, req, blocks)
        cands, custom, missing = self.tool("catalog.search_many", self._candidates, blocks, domestic_only, locked)
        sel = self.tool("select", self._select, cands, blocks, domestic_only) if cands else None
        # E15 설계 초안의 부품: 호환성 검사를 통과하면 권장안으로 유지, 아니면 이유를 남긴다 (사용자 고정이 우선)
        draft_notes = self._apply_draft(sel, cands, blocks, domestic_only, locked) if sel else {}

        chosen_tier = "recommended"
        over_budget = False
        if sel and budget:
            if self._cost(sel["recommended"]["sel"], domestic_only, 1) > budget:
                chosen_tier = "budget"
                over_budget = self._cost(sel["budget"]["sel"], domestic_only, 0) > budget
        final = sel[chosen_tier] if sel else None
        for role, n in draft_notes.items():   # 예산 때문에 저예산 안을 고르면 초안 유지가 아니다
            if n["kept"] and final and final["sel"][role]["part"]["id"] != n["catalog_id"]:
                n.update(kept=False, note=f"초안과 다르게 고른 이유({role}): 예산을 넘어 저예산 안을 고름")

        # (선택) AI 절충 설명 — 숫자는 만들지 않고, 결과 블록 ID 를 검증해서만 쓴다
        explain: dict[str, str] = {}
        if sel and self.llm.available():
            summary = {b["id"]: {t: sel[t]["sel"][b["role"]]["part"]["name"] for t in TIER_WHY}
                       for b in fblocks if b["role"] in cands}
            ai = self.tool("llm.explain", self.llm.json, system=_AI_SYSTEM, prompt=str(summary), schema=_AI_SCHEMA,
                           engine=self.code, log=g.ai_log)
            for e in (ai or {}).get("explanations", []):
                if e["block"] in summary:
                    explain[e["block"]] = e["text"]
                else:
                    record_discard(g.ai_log, self.code, e, "추천 결과에 없는 블록의 설명")

        p = self.new_patch("부품 추천: 사이징 → 조건 필터 → 조합 탐색 → 호환성 검사"
                           + "".join("\n- " + n["note"] for n in draft_notes.values()),
                           ai=bool(explain) or bool(draft_notes))
        p.calcs.extend(self._ctx["calcs"])
        if final:
            p.calcs.extend(final["calcs"])

        n_parts = 0
        for b in fblocks:
            role, bid = b["role"], b["id"]
            spec_node: dict[str, Any] = {"type": "PartSpec", "block": bid, "role": role,
                                         "domestic_only": domestic_only, "explanation": explain.get(bid)}
            if role in draft_notes:
                spec_node["designer"] = draft_notes[role]
            if role in custom:
                spec_node.update(options=[], make="E6", unverified=False, reason=custom[role], verified="rule")
                self._upsert(p, existing_spec.get(bid), spec_node)
                if not any(cr.get("to") == "E6" and bid in cr.get("targets", []) for cr in g.by_type("ChangeRequest")):
                    p.add_node({"id": f"$cr_{bid}", "type": "ChangeRequest", "frm": self.code, "to": "E6",
                                "targets": [bid], "reason": f"{b['name']}: {custom[role]}", "state": "open"})
                continue
            if role in missing or not final:
                spec_node.update(options=[], unverified=True, reason=missing.get(role, "후보 없음"), verified="unverified")
                self._upsert(p, existing_spec.get(bid), spec_node)
                continue
            options = []
            for tier in ("recommended", "budget", "performance"):
                x = sel[tier]["sel"][role]
                o = catalog.best_offer(x["part"], domestic_only)
                options.append({
                    "tier": tier, "catalog_id": x["part"]["id"], "name": x["part"]["name"], "qty": x["qty"],
                    "price_krw": [o["price_krw"][0] * x["qty"], o["price_krw"][1] * x["qty"]],
                    "domestic": o["domestic"], "lead_days": o["lead_days"], "seller": o["seller"], "url": o["url"],
                    "cancellable": o["domestic"], "affiliate": o.get("affiliate", False),
                    "data_grade": x["part"].get("data_grade"), "why": TIER_WHY[tier],
                })
            role_issues = [i for i in final["issues"] if role in i["roles"]]
            spec_node.update(options=options, chosen=chosen_tier, unverified=False, compat=role_issues,
                             margins={k: v for k, v in final["margins"].items() if k in MARGIN_KEYS.get(role, ())},
                             sizing={k: self._ctx[k] for k in ("drive", "servo", "thrust") if k in self._ctx},
                             derived=final["derived"], over_budget=over_budget, valid_combo=sel["valid"],
                             verified="calculated" if sel["valid"] else "unverified")
            self._upsert(p, existing_spec.get(bid), spec_node)

            x = final["sel"][role]
            part = x["part"]
            inst = {"type": "PartInstance", "block": bid, "role": role, "qty": x["qty"], "catalog_id": part["id"],
                    "name": part["name"], "kind": part["kind"], "maker": part.get("maker"), "mpn": part.get("mpn"),
                    "interfaces": part.get("interfaces", []), "mech": part.get("mech", {}),
                    "snapshot": catalog.snapshot(part), "offer": catalog.best_offer(part, domestic_only),
                    "tier": chosen_tier, "data_grade": catalog.part_grade(part), "verified": "ai_estimate"}
            ex = existing_inst.get(bid)
            if ex is None:
                ref = f"$p_{bid}"
                p.add_node({"id": ref, **inst})
                p.add_edge(ref, "implements", bid)
            else:
                self._upsert(p, ex, inst)
                if (ex["id"], "implements", bid) not in g.edges:
                    p.add_edge(ex["id"], "implements", bid)
            n_parts += 1

        if not p.ops:
            return RunResult(self.code, "ok", "바뀐 것 없음")
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)

        msg = f"부품 {n_parts}종 선택 ({TIER_KO[chosen_tier]}안)"
        if final:
            lo = self._cost(final["sel"], domestic_only, 0)
            hi = self._cost(final["sel"], domestic_only, 1)
            msg += f", 예상 {lo:,.0f}~{hi:,.0f}원 (추정 범위)"
        if over_budget:
            msg += ", 저예산안도 예산 초과"
        if custom:
            msg += f", 전용 설계 {len(custom)}개 → E6"
        if missing:
            msg += f", 사람 검토 필요 {len(missing)}개"
        status = "ok"
        if sel and not sel["valid"]:
            status = "needs_review"
            self._clear_stale()  # 다시 계산해 결과(오류 포함)를 썼으므로 '다시 확인 필요'는 해소
            errs = [i["message"] for i in final["issues"] if i["severity"] == "error"]
            msg += " — 모든 조건을 만족하는 조합이 없습니다: " + "; ".join(errs[:3])
            ctrl_errs = [i["message"] for i in final["issues"] if i["severity"] == "error" and "controller" in i["roles"]]
            if "controller" in self._requested and ctrl_errs:
                msg += (f" — 요청한 제어 보드 {final['sel']['controller']['part']['name']} 로는 맞지 않습니다 "
                        f"({'; '.join(ctrl_errs[:2])}). 다른 보드로 바꾸지 않았습니다. 보드를 바꾸려면 요구사항을 고치세요.")
        if "controller" in self._requested and "controller" in missing:
            status = "needs_review"
            msg += f" — {missing['controller']}"
        return RunResult(self.code, status, msg, revs=[res.rev or 0], issues=final["issues"] if final else [])

    def _upsert(self, p, existing: dict[str, Any] | None, node: dict[str, Any]) -> None:
        if existing is None:
            p.add_node(node)
            return
        if existing.get("status") == "locked":
            return
        locked = set(existing.get("locked_fields", []))
        changed = {k: v for k, v in node.items() if k != "type" and k not in locked and existing.get(k) != v}
        if changed:
            p.update(existing["id"], **changed)


ENGINE = PartsEngine
