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

import hashlib
import itertools
import json
import math
import re
from typing import Any

from ..ai_discard import record_discard
from ..services import catalog, compat, domain, sizing
from ..llm import reasoning_note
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

_AI_SCHEMA = {   # reasoning 이 맨 앞 (600자, Decision 근거로만 저장 — 화면 설명문은 explanations)
    "type": "object",
    "properties": {"reasoning": {"type": "string"}, "explanations": {"type": "array", "items": {
        "type": "object", "properties": {"block": {"type": "string"}, "text": {"type": "string"}},
        "required": ["block", "text"], "additionalProperties": False}}},
    "required": ["reasoning", "explanations"], "additionalProperties": False,
}
_AI_SYSTEM = ("너는 고등학생에게 부품 선택의 절충을 설명하는 조교다. 주어진 3안(권장·저예산·고성능)과 계산 결과만 "
              "근거로, 블록마다 두 문장 이내로 설명한다. 새 숫자나 새 부품을 만들지 않는다. "
              "reasoning 에는 먼저 3안의 절충을 어떻게 판단했는지 600자 이내로 쓴다.")


# 카탈로그 밖 부품 제안 (지시 1-D). 핀 function 어휘는 services/wiring.py pins_for 와 같다. SPI 는 아직 배선 미지원.
PIN_FUNCTIONS = ("vcc", "vin", "v_motor", "v_servo", "gnd", "digital_out", "digital_in", "digital_io", "interrupt",
                 "pwm", "analog_out", "sda", "scl", "uart_tx", "uart_rx", "other")
_PROPOSE_SCHEMA = {
    "type": "object",
    "properties": {"proposals": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "block": {"type": "string"},
            "name": {"type": "string"},
            "maker": {"type": ["string", "null"]},
            "mpn": {"type": ["string", "null"]},
            "key_specs": {"type": "array", "items": {
                "type": "object", "properties": {"key": {"type": "string"}, "value": {"type": "number"},
                                                 "unit": {"type": "string"}},
                "required": ["key", "value", "unit"], "additionalProperties": False}},
            "interfaces": {"type": "array", "items": {"type": "string"}},
            "pins": {"type": "array", "items": {
                "type": "object", "properties": {"name": {"type": "string"},
                                                 "function": {"type": "string", "enum": list(PIN_FUNCTIONS)}},
                "required": ["name", "function"], "additionalProperties": False}},
            "why": {"type": "string"},
            "search_query": {"type": "string"},
        },
        "required": ["block", "name", "maker", "mpn", "key_specs", "interfaces", "pins", "why", "search_query"],
        "additionalProperties": False}}},
    "required": ["proposals"], "additionalProperties": False,
}
_PROPOSE_SYSTEM = ("너는 고등학생 하드웨어 프로젝트의 부품 담당이다. 부품 카탈로그에 후보가 없는 블록마다, 실제로 살 수 있는 "
                   "구체적인 부품 하나를 제안한다. block 에는 주어진 역할 이름을 그대로 쓴다. key_specs 의 value 는 숫자, "
                   "unit 은 반드시 적는다 (전류는 i_typ/i_max, 전압은 v_min/v_max 처럼). 동작 전류를 알면 꼭 넣는다. "
                   "pins 는 모듈의 실제 핀 표기와 기능(정해진 어휘, 맞는 것이 없으면 other)을 적는다. "
                   "search_query 는 판매처에서 그대로 검색할 영문 검색어다. 모르는 수치는 지어내지 말고 빼라.")
_AI_PART_FIELDS = ("origin", "key_specs", "pins", "why", "search_query", "from_draft")      # AI 제안 부품에만 있는 필드
_CATALOG_PART_FIELDS = ("snapshot", "tier", "data_grade", "kind")           # 카탈로그 부품에만 있는 필드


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
        no_part = domain.common().get("no_part_roles", {})
        self._no_part = {r: no_part[r] for r in blocks if r in no_part}   # 살 부품이 없는 연결 (예: USB 호스트)
        for role, b in blocks.items():
            if role in self._no_part:
                continue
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

    def _best(self, part: dict[str, Any], domestic_only: bool) -> dict[str, Any] | None:
        """catalog.best_offer 의 실행 안 캐시 (조합 탐색에서 같은 부품을 수만 번 묻는다)."""
        cache = self.__dict__.setdefault("_offer_cache", {})
        key = (part["id"], domestic_only)
        if key not in cache:
            cache[key] = catalog.best_offer(part, domestic_only)
        return cache[key]

    def _build_sel(self, combo: dict[str, dict], blocks: dict[str, dict]) -> dict[str, dict]:
        # 결합 역할만으로 정해지므로(독립 역할과 무관) 같은 조합은 한 번만 계산하고 사본을 돌려준다.
        # blocks(뺀 블록 제외·초안 반영 뒤)와 self._ctx 는 한 실행 안에서 고정이고, 캐시는 실행마다 비운다.
        cache = self.__dict__.setdefault("_sel_cache", {})
        key = (id(blocks), tuple((r, p["id"]) for r, p in combo.items()))
        if key not in cache:
            cache[key] = build_selection(combo, blocks, self._ctx)
        return {r: dict(v) for r, v in cache[key].items()}

    def _cost(self, sel: dict[str, dict], domestic_only: bool, which: int | None = None) -> float:
        total = 0.0
        for x in sel.values():
            o = self._best(x["part"], domestic_only)
            total += (_mid(o) if which is None else o["price_krw"][which]) * x["qty"]
        return total

    # ------------------------------------------------------------------ 조합 탐색 + 호환성 검사
    def _select(self, cands: dict[str, list], blocks: dict[str, dict], domestic_only: bool) -> dict[str, Any]:
        coupled = [r for r in COUPLED_ROLES if r in cands]
        indep = [r for r in cands if r not in coupled]

        def cheap_first(parts: list) -> list:
            return sorted(parts, key=lambda p: (self._best(p, domestic_only)["price_krw"][0], p["id"]))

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
            o = self._best(part, domestic_only)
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
        used_indep = indep_sel
        for _round in range(2):  # 독립 역할을 고른 뒤 한 번 더 조합 탐색 (로직 레일 부하가 바뀌므로)
            results = []
            used_indep = indep_sel
            for combo_parts in itertools.product(*pools):
                sel = self._build_sel(dict(zip(coupled, combo_parts)), blocks)
                sel.update({r: dict(v) for r, v in indep_sel.items()})
                res = compat.evaluate(sel, self._ctx)
                results.append({"sel": sel, **res})
            best = min(results, key=lambda r: (sum(i["severity"] == "error" for i in r["issues"]),
                                               self._cost(r["sel"], domestic_only)))
            indep_sel = {r: v for r, v in choose_indep({r: v for r, v in best["sel"].items() if r in coupled}).items()
                         if r in indep}

        def sig(s: dict[str, dict]) -> list[tuple]:
            return sorted((r, v["part"]["id"], v["qty"]) for r, v in s.items())

        if sig(indep_sel) != sig(used_indep):  # 마지막 독립 선택이 바뀌었을 때만 다시 평가 (같으면 결과도 같다)
            for r in results:
                for role, v in indep_sel.items():
                    r["sel"][role] = dict(v)
                r.update(compat.evaluate(r["sel"], self._ctx))
        valid = [r for r in results if not any(i["severity"] == "error" for i in r["issues"])]
        pool = valid or results
        n_err = lambda r: sum(i["severity"] == "error" for i in r["issues"])  # noqa: E731
        min_err = min(n_err(r) for r in pool)
        pool = [r for r in pool if n_err(r) == min_err]
        # 조합마다 비용·정렬 키를 한 번만 계산한다 (min 세 번이 같은 값을 거듭 계산하지 않게)
        mid = {id(r): self._cost(r["sel"], domestic_only) for r in pool}
        base_cost = min(mid.values()) or 1.0
        rec_cache: dict[int, tuple] = {}

        def rec_key(r: dict) -> tuple:
            if id(r) not in rec_cache:
                warns = sum(i["severity"] == "warning" for i in r["issues"])
                overseas = sum(not self._best(x["part"], domestic_only)["domestic"] for x in r["sel"].values())
                rec_cache[id(r)] = (mid[id(r)] / base_cost + 0.15 * warns + 0.3 * overseas,
                                    sorted(x["part"]["id"] for x in r["sel"].values()))
            return rec_cache[id(r)]

        def perf_key(r: dict) -> tuple:
            m = min(r["margins"].values()) if r["margins"] else 0.0
            return (-m, mid[id(r)])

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
        all_blocks = g.by_type("FunctionBlock")
        fblocks = [b for b in all_blocks if not b.get("excluded")]   # 대화로 뺀 블록은 건너뜀
        dropped = {b["id"] for b in all_blocks if b.get("excluded")}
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
                  if b["id"] in existing_inst and existing_inst[b["id"]].get("catalog_id")
                  and "catalog_id" in existing_inst[b["id"]].get("locked_fields", [])}
        # 설명에서 보드를 지정했으면 (E1 의 metric="controller" 요구사항) 그 보드로 고정한다 — 사용자 고정과 같은 경로.
        # 조합이 안 맞아도 다른 보드로 몰래 바꾸지 않고 이유를 알린다. 사용자가 부품을 직접 고정했으면 그쪽이 우선.
        self._requested: dict[str, str] = {}
        want = (req.get("controller") or {}).get("target")
        if "controller" in blocks and isinstance(want, str) and want.startswith("cat:") and "controller" not in locked:
            locked["controller"] = want
            self._requested["controller"] = req["controller"]["id"]

        self._offer_cache, self._sel_cache = {}, {}   # 실행마다 새로 (카탈로그·사이징이 바뀌었을 수 있음)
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
        ai_note = ""
        if sel and self.llm.available():
            summary = {b["id"]: {t: sel[t]["sel"][b["role"]]["part"]["name"] for t in TIER_WHY}
                       for b in fblocks if b["role"] in cands}
            ai = self.tool("llm.explain", self.llm.json, system=_AI_SYSTEM, prompt=str(summary), schema=_AI_SCHEMA,
                           engine=self.code, log=g.ai_log)
            ai_note = reasoning_note(ai)
            for e in (ai or {}).get("explanations", []):
                if e["block"] in summary:
                    explain[e["block"]] = e["text"]
                else:
                    record_discard(g.ai_log, self.code, e, "추천 결과에 없는 블록의 설명")

        p = self.new_patch("부품 추천: 사이징 → 조건 필터 → 조합 탐색 → 호환성 검사" + ai_note
                           + "".join("\n- " + n["note"] for n in draft_notes.values()),
                           ai=bool(explain) or bool(draft_notes))
        for n in g.by_type("PartInstance") + g.by_type("PartSpec"):
            if n.get("block") in dropped:
                p.remove_node(n["id"])
        p.calcs.extend(self._ctx["calcs"])
        if final:
            p.calcs.extend(final["calcs"])

        n_parts = 0
        n_ai = 0
        ai_props = self._propose(missing, blocks, existing_inst)
        ai_spec_to: list[str] = []
        if final:   # AI 제안 부품을 전원 예산에 넣어 다시 검사 (추정). 없으면 지금과 같다
            ai_parts = [{**(v or existing_inst.get(bid) or {}),
                         "ref": (existing_inst.get(bid) or {}).get("id") or f"$p_{bid}"}
                        for bid, v in ai_props.items()]
            ai_parts += [{**x, "ref": x["id"]} for x in existing_inst.values()
                         if x.get("origin") == "ai_proposed" and x.get("block") not in ai_props
                         and (x.get("status") == "locked" or "catalog_id" in x.get("locked_fields", []))]
            again = compat.ai_checks(final["sel"], ai_parts, self._ctx)
            if again is not None:
                had = {(i["rule"], i["message"]) for i in final["issues"] if i["severity"] == "error"}
                final = {**final, **again}
                if any(i["severity"] == "error" and (i["rule"], i["message"]) not in had for i in final["issues"]):
                    sel = {**sel, "valid": False}       # 추정 부하를 더하니 생긴 오류 → 사람 검토
                power_bids = [blocks[r]["id"] for r in compat.POWER_ROLES if r in blocks]
                ai_spec_to = [(existing_spec.get(b) or {}).get("id") or f"$s_{b}" for b in power_bids]
                for c in final["calcs"]:
                    if c["fn"] == "calc.ai_extra_load":
                        c["to"] = ai_spec_to
                p.calcs.extend(c for c in final["calcs"] if c["fn"] == "calc.ai_extra_load")
        for b in fblocks:
            role, bid = b["role"], b["id"]
            spec_node: dict[str, Any] = {"type": "PartSpec", "block": bid, "role": role,
                                         "domestic_only": domestic_only, "explanation": explain.get(bid)}
            if role in draft_notes:
                spec_node["designer"] = draft_notes[role]
            if bid not in existing_spec and f"$s_{bid}" in ai_spec_to:
                spec_node["id"] = f"$s_{bid}"      # AI 추정 전원 예산 계산(calc.ai_extra_load)의 to
            if role in self._no_part:    # 따로 살 부품이 없는 연결: 탐색·AI 제안·사람 검토 모두 건너뜀
                spec_node.update(options=[], unverified=False, verified="rule", reason=self._no_part[role],
                                 no_part=True)
                self._upsert(p, existing_spec.get(bid), spec_node)
                continue
            if role in custom:
                spec_node.update(options=[], make="E6", unverified=False, reason=custom[role], verified="rule")
                self._upsert(p, existing_spec.get(bid), spec_node)
                if not any(cr.get("to") == "E6" and bid in cr.get("targets", []) for cr in g.by_type("ChangeRequest")):
                    p.add_node({"id": f"$cr_{bid}", "type": "ChangeRequest", "frm": self.code, "to": "E6",
                                "targets": [bid], "reason": f"{b['name']}: {custom[role]}", "state": "open"})
                continue
            ex_inst = existing_inst.get(bid)
            if ex_inst and ex_inst.get("origin") == "ai_proposed" and (
                    ex_inst.get("status") == "locked" or "catalog_id" in ex_inst.get("locked_fields", [])):
                n_ai += 1                # 사용자가 잠근 AI 제안 부품은 다시 고르지 않는다
                continue
            ai_part = ai_props.get(bid) if (role in missing or not final) else None
            if ai_part is not None:      # 카탈로그 밖 부품을 AI 제안 · 미검증으로 살린다 (1-D)
                spec_node.update(options=[], unverified=True, ai_proposed=True, reason=missing.get(role, "후보 없음"),
                                 compat=[i for i in final["issues"] if role in i["roles"]] if final else [],
                                 verified="unverified")
                if (existing_spec.get(bid) or {}).get("ai_proposal_none"):
                    spec_node["ai_proposal_none"] = None   # 이제는 제안이 있다
                self._upsert(p, existing_spec.get(bid), spec_node)
                if ai_part:              # 빈 dict = 이미 있는 AI 제안을 그대로 둔다 (다시 묻지 않음)
                    self._put_inst(p, existing_inst.get(bid), bid, ai_part)
                n_ai += 1
                continue
            if role in missing or not final:
                spec_node.update(options=[], unverified=True, reason=missing.get(role, "후보 없음"), verified="unverified",
                                 ai_proposal_none=self._none.get(role))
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
            self._put_inst(p, existing_inst.get(bid), bid, inst)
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
        if n_ai:
            msg += f", AI 제안 {n_ai}개 (미검증)"
        left = [r for r in missing if not (r in blocks and blocks[r]["id"] in ai_props)]   # AI 제안으로 채운 것 제외
        if left:
            msg += f", 사람 검토 필요 {len(left)}개"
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

    def _put_inst(self, p, ex: dict[str, Any] | None, bid: str, inst: dict[str, Any]) -> None:
        """PartInstance 를 만들거나 고친다. 카탈로그 부품 <-> AI 제안 부품으로 바뀌면 상대편 전용 필드를 지운다."""
        if ex is None:
            ref = f"$p_{bid}"
            p.add_node({"id": ref, **inst})
            p.add_edge(ref, "implements", bid)
            return
        if ex.get("status") != "locked":
            other = _CATALOG_PART_FIELDS if inst.get("origin") == "ai_proposed" else _AI_PART_FIELDS
            drop = [k for k in other if k in ex and k not in inst and k not in ex.get("locked_fields", [])]
            if drop:
                p.unset(ex["id"], *drop)
        self._upsert(p, ex, inst)
        if (ex["id"], "implements", bid) not in self.graph.edges:
            p.add_edge(ex["id"], "implements", bid)

    def _propose(self, missing: dict[str, str], blocks: dict[str, dict[str, Any]],
                 existing_inst: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """카탈로그에 후보가 없는 블록(제어 보드 제외)마다 AI 제안 부품을 받는다. 호출은 한 번.
        반환 {block_id: PartInstance 필드} — 빈 dict 는 '이미 있는 AI 제안을 그대로 둔다'."""
        g = self.graph
        out: dict[str, dict[str, Any]] = {}
        ask: dict[str, dict[str, Any]] = {}
        spec_of = {s.get("block"): s for s in g.by_type("PartSpec")}
        self._none: dict[str, str] = {}      # 역할 -> 입력 해시: AI 가 제안을 주지 못한 블록 (같은 입력이면 다시 묻지 않음)
        hashes = {r: self._proposal_hash(r, b) for r, b in blocks.items()}
        for role, why in missing.items():
            b = blocks.get(role)
            if b is None or role == "controller":
                continue
            ex = existing_inst.get(b["id"])
            if ex and ex.get("origin") == "ai_proposed":
                out[b["id"]] = {}
            elif (spec_of.get(b["id"]) or {}).get("ai_proposal_none") == hashes[role]:
                self._none[role] = hashes[role]   # 지난번에 같은 입력으로 제안을 받지 못함 → 다시 묻지 않는다
            else:
                ask[role] = {"block": role, "name": b.get("name"), "purpose": b.get("why") or b.get("name"),
                             "why_missing": why}
        # E15 설계 초안에 카탈로그 밖 제안이 있으면 같은 검사를 거쳐 그대로 쓴다 (같은 것을 두 번 묻지 않게)
        draft = next(iter(g.by_type("DesignDraft")), None)
        for x in (draft or {}).get("parts") or []:
            pr = draft_proposal(x)
            if pr is None or pr["block"] not in ask:
                continue
            inst, reason = _proposal_inst(pr, ask, blocks)
            if inst is None:   # 칸이 모자라면 버리고 아래에서 AI 에게 다시 묻는다
                record_discard(g.ai_log, self.code, pr, f"설계 초안 제안을 못 씀: {reason}")
                continue
            out[blocks[pr["block"]]["id"]] = {**inst, "from_draft": True}
            ask.pop(pr["block"], None)
        if not ask or not self.llm.available():
            return out
        brief = next((x.get("text") for x in g.by_type("Brief")), "")
        ai = self.tool("llm.propose", self.llm.json, system=_PROPOSE_SYSTEM, schema=_PROPOSE_SCHEMA,
                       prompt=json.dumps({"project": brief, "blocks": list(ask.values())}, ensure_ascii=False),
                       engine=self.code, log=g.ai_log, purpose="propose")
        for pr in (ai or {}).get("proposals", []):
            inst, reason = _proposal_inst(pr, ask, blocks)
            if inst is None:
                record_discard(g.ai_log, self.code, pr, reason)
                continue
            out[blocks[pr["block"]]["id"]] = inst
            ask.pop(pr["block"], None)            # 한 블록에 제안 하나
        if ai is not None:                        # 답은 왔는데 제안이 없거나 검사에 떨어진 블록 (호출 실패는 기억하지 않음)
            for role in ask:
                self._none[role] = hashes[role]
        return out

    def _proposal_hash(self, role: str, b: dict[str, Any]) -> str:
        """AI 부품 제안의 입력 해시: 블록 역할·이름·설명 + 요구사항 목표 + 사용자 답변."""
        g = self.graph
        reqs = sorted((str(r.get("metric")), str(r.get("target"))) for r in g.by_type("Requirement"))
        src = json.dumps([role, b.get("name"), b.get("why"), reqs, (g.profile or {}).get("answers", {})],
                         ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]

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



def draft_proposal(part: Any) -> dict[str, Any] | None:
    """E15 초안 parts 항목의 proposal 을 _propose 응답 한 줄 모양으로 바꾼다. proposal 이 없으면 None.
    초안 proposal 은 _PROPOSE_SCHEMA 와 같은 칸이다 (block 은 부품 항목의 block_role, 이유는 부품 항목의 why).
    옛 초안 호환: key_specs.value 가 문자열이면 앞쪽 숫자만 읽고, 없는 칸(maker·mpn·interfaces·pins)은 빈 값."""
    if not isinstance(part, dict) or not isinstance(part.get("proposal"), dict):
        return None
    from .e2_architecture import norm_role
    pr = part["proposal"]
    specs = []
    for s in pr.get("key_specs") or []:
        if not isinstance(s, dict):
            continue
        v = s.get("value")
        if isinstance(v, str):   # 옛 초안 모양
            m = re.match(r"\s*(-?\d+(?:\.\d+)?)", v.replace(",", ""))
            v = float(m.group(1)) if m else None
        if v is not None:
            specs.append({"key": s.get("key"), "value": v, "unit": s.get("unit")})
    return {"block": norm_role(part.get("block_role", "")), "name": pr.get("name"), "maker": pr.get("maker"),
            "mpn": pr.get("mpn"), "key_specs": specs, "interfaces": pr.get("interfaces") or [],
            "pins": pr.get("pins") or [], "why": part.get("why"), "search_query": pr.get("search_query")}


def _proposal_inst(pr: dict[str, Any], ask: dict[str, Any], blocks: dict[str, dict[str, Any]]
                   ) -> tuple[dict[str, Any] | None, str]:
    """AI 제안 하나를 검사해 PartInstance 필드로. 실패하면 (None, 이유). 수치는 key_specs 에만 둔다 (specs 에 두면
    안전 판정 services/safety.py 가 조용히 쓴다)."""
    role = pr.get("block") if isinstance(pr, dict) else None
    if role not in ask:
        return None, "요청하지 않은 블록이거나 이미 제안을 받은 블록"
    name, why, query = (str(pr.get(k) or "").strip() for k in ("name", "why", "search_query"))
    if not (name and why and query):
        return None, "이름·이유·검색어 중 빈 칸이 있음"
    specs = []
    for s in pr.get("key_specs") or []:
        v = s.get("value") if isinstance(s, dict) else None
        if (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                and str(s.get("key") or "").strip() and str(s.get("unit") or "").strip()):
            specs.append({"key": str(s["key"]).strip(), "value": v, "unit": str(s["unit"]).strip()})
    pins = [{"name": str(x["name"]).strip(), "function": x["function"]} for x in pr.get("pins") or []
            if isinstance(x, dict) and str(x.get("name") or "").strip() and x.get("function") in PIN_FUNCTIONS]
    itfs = []
    for i in pr.get("interfaces") or []:
        kind = (i.get("kind") if isinstance(i, dict) else i) or ""
        if str(kind).strip():
            itfs.append({"kind": str(kind).strip().upper()})
    b = blocks[role]
    return {"type": "PartInstance", "block": b["id"], "role": role, "qty": 1, "catalog_id": None,
            "origin": "ai_proposed", "verified": "ai_estimate", "name": name[:120],
            "maker": pr.get("maker") or None, "mpn": pr.get("mpn") or None, "key_specs": specs,
            "interfaces": itfs, "pins": pins, "why": why[:400], "search_query": query[:160],
            "offer": None, "mech": {}}, ""


ENGINE = PartsEngine
