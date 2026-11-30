"""E6 Text-to-CAD — 전용 부품(판·브래킷·마운트·케이스)의 3D 형상을 구매 부품 치수에 맞춰 만든다.

AI가 맡는 부분 : 변경 요청 문장을 템플릿 매개변수 조정으로 바꾸기 (CAD 코드 수정)  [HWCOPILOT_USE_AI=1 일 때]
일반 코드     : 템플릿 선택, 매개변수 계산, 커널 실행(cad.run), 형상 검사(cad.inspect), 공정 제약(mfg.check)

쓰는 노드: CustomPart, CadSource     연결: CustomPart -mates-> PartInstance
읽는 계약 필드: PartInstance.mech(외형·장착 구멍·커넥터 여유, E4) / ProcessPlan.process·limits(E8) /
               Rail.i_max·nominal_v(E5, 통풍구) / Net.members·wire.gauge(E5, 케이블 구멍)
쓰는 계약 필드: CustomPart.geometry, mass_g, mates_with (E7·E8·E9·E3 가 읽음)

결정 사항 (설계서에 세부 탭이 빠져 있어 여기서 정함. 근거는 조사 보고서 'Text-to-CAD' 절):
  1. 템플릿 우선. 자유 형식 CAD 코드 생성은 하지 않는다. 조립체·기능 메커니즘은 첫 결과의 절반 이상이
     틀리므로(MUSE 52%, CAD-bench 14%) 판·L 브래킷·상자 세 커널 위의 템플릿 7개로 시작한다.
  2. 원칙 9 '사는 편이 나은가'를 먼저 본다. 차체·프레임을 E3 가 구매 부품으로 골랐으면 바탕 판을 만들지 않고,
     수밀 하우징·드론 프레임처럼 출력하면 위험한 것은 E3 에 구매 변경 요청(ChangeRequest)을 남긴다.
  3. 구매 부품이 놓일 자리(site)를 E6 이 정해 mates_with 에 적는다. 장착 구멍이 있으면 같은 자리에서 구멍을
     뚫고(점 탐침 C-04 로 정렬 확인), 없으면 '끈·양면테이프 고정'(strap) 자리로 둔다.
  4. 실행·측정·수정 루프: 검사 실패(C-05 벽, C-06 구멍, C-07 가장자리 여유, C-10 인서트 벽)는 수치를 되먹여
     매개변수를 고쳐 최대 3회 다시 만든다. 수치 피드백이 먼저다 (CADSmith: 이미지 피드백은 복잡 형상에서만 효과).
  5. 공정은 E8 과 같은 mfg.route 로 미리 정해 그 공정의 하한(벽·구멍·베드)을 적용한다. E8 의 ProcessPlan 이
     있거나 사용자가 공정을 잠갔으면 그것을 따른다 (계약: ProcessPlan → E6).
  6. 질량은 calc.mass_from_volume 으로 계산하고 관문이 다시 계산한다. 입력 부품이 추정값이면 결과도 추정.
  7. (선택) AI 자유 형식 CAD: HWCOPILOT_AI_CAD=1 이면 템플릿에 없는 전용 부품을 Claude 가 build123d 코드로
     설계한다 (services/cad_ai.py — 구문 검사 → 별도 프로세스 실행 → 실패하면 오류를 되먹여 최대 2회 수정).
     결과는 'ai_estimate' 로 표시하고, 다음 실행에서는 저장된 코드를 다시 쓴다 (변경 요청이 있을 때만 다시 설계).
"""
from __future__ import annotations

import copy
import math
from typing import Any

from ..ai_discard import record_discard
from ..services import cad, cad_ai, layout, mfg
from ..services import frames as fr
from .base import MAX_RETRIES, Engine, RunResult, Task

LEVEL = {"datasheet": 0, "rule": 0, "calculated": 0, "ai_estimate": 1, "unverified": 2}
LEVEL_NAME = {0: "calculated", 1: "ai_estimate", 2: "unverified"}
REPAIRABLE = {"C-05", "C-06", "C-07", "C-10"}
# C-07(구멍–가장자리 여유)을 늘리는 템플릿 매개변수. 없는 템플릿(케이스 등)은 여기서 고치지 않는다
EDGE_PARAM = {"base_plate": "margin", "tray": "margin", "caster_spacer": "margin", "link_bar": "end_margin",
              "sensor_bracket": "edge", "motor_mount": "edge"}

_AI_SCHEMA = {
    "type": "object",
    "properties": {"changes": {"type": "array", "items": {
        "type": "object",
        "properties": {"key": {"type": "string"}, "param": {"type": "string"}, "value": {"type": "number"}},
        "required": ["key", "param", "value"], "additionalProperties": False}}},
    "required": ["changes"], "additionalProperties": False,
}
_AI_SYSTEM = ("너는 CAD 템플릿 매개변수 조정기다. 변경 요청 문장과 부품 목록(key, 템플릿, 조정 가능한 매개변수와 현재 값)을 "
              "보고, 요청을 만족시키는 최소한의 매개변수 변경만 낸다. 목록에 없는 key·param 은 쓰지 않는다. 단위 mm.")


class CadEngine(Engine):
    code = "E6"
    name = "Text-to-CAD"
    view = "mechanical"
    recomputes_all = True

    # ================================================================ 실행
    def execute(self, task: Task) -> RunResult:
        g = self.graph
        parts = {p["id"]: p for p in sorted(g.by_type("PartInstance"), key=lambda x: x["id"])}
        if not parts:
            return RunResult(self.code, "skipped", "부품(PartInstance)이 없습니다. E3 부품 선정이 먼저 필요합니다.")
        self.read_view()
        ctx = self._context(parts)
        notes: list[str] = []
        ai_used = self._apply_change_requests(ctx, task)
        self._buy_instead(ctx, notes)

        opts: dict[str, dict[str, Any]] = copy.deepcopy(ctx["adjust"])
        designs: list[dict[str, Any]] = []
        for attempt in range(MAX_RETRIES + 1):
            designs = self._plan(ctx, opts)
            repairs: dict[str, dict[str, Any]] = {}
            for d in designs:
                self._finish(d, ctx)
                for k, fix in self._repair(d, opts).items():  # 고칠 매개변수가 다른 부품(뚜껑 → 케이스)에 있을 수 있다
                    repairs.setdefault(k, {}).update(fix)
            if not repairs or attempt == MAX_RETRIES:
                break
            for k, fix in repairs.items():
                opts.setdefault(k, {}).update(fix)
                notes.append(f"{k}: 검사 실패를 고쳐 다시 만듦 {fix}")

        ai_designs, ai_cad_used = self._ai_designs(ctx, designs, notes)
        for d in ai_designs:
            self._finish(d, ctx)
        rule_count = len(designs)
        designs += ai_designs
        ai_used = ai_used or ai_cad_used
        if not designs:
            msg = ctx["skip_reason"] or "만들 전용 부품이 없습니다."
            return self._commit([], ctx, notes, msg, ai_used)
        if not rule_count and ctx["skip_reason"]:
            notes.insert(0, ctx["skip_reason"])
        return self._commit(designs, ctx, notes, "", ai_used)

    # ================================================================ 문맥
    def _context(self, parts: dict[str, dict[str, Any]]) -> dict[str, Any]:
        g = self.graph
        blocks = {b["id"]: b for b in g.by_type("FunctionBlock")}
        dom = next((a for a in g.by_type("Assumption") if a.get("key") == "domain_pack"), None)
        pack_id = dom["value"] if dom else None
        rules_all = cad.part_rules()
        rules = rules_all["domains"].get(pack_id or "", rules_all["domains"]["_default"])
        role_of = {pid: p.get("role") or blocks.get(p.get("block"), {}).get("role") for pid, p in parts.items()}
        existing = {c.get("key"): c for c in g.by_type("CustomPart")}
        plans = {}
        for pp in g.by_type("ProcessPlan"):
            plans[pp["part"]] = pp
        adjust = {k: dict(c.get("adjust") or {}) for k, c in existing.items() if c.get("adjust")}
        rails_w = sum(float(r.get("nominal_v", 0)) * float(r.get("i_max", 0)) for r in g.by_type("Rail"))
        return {"parts": parts, "blocks": blocks, "pack": pack_id, "rules": rules, "zones": rules_all["zones"],
                "under_roles": set(rules_all["under_roles"]), "role_of": role_of, "existing": existing,
                "plans": plans, "adjust": adjust, "profile": g.profile, "rails_w": rails_w,
                "nets": g.by_type("Net"), "skip_reason": "", "domain_verified": pack_id is not None}

    # ================================================================ 변경 요청 (E7·E8·사용자 → E6)
    def _apply_change_requests(self, ctx: dict[str, Any], task: Task) -> bool:
        crs = [c for c in self.graph.by_type("ChangeRequest") if c.get("to") == self.code
               and c.get("state") in ("open", "queued")]
        if not crs:
            return False
        ai_used = False
        for cr in crs:
            hint = cr.get("hint") or {}
            if hint.get("key") and hint.get("opt"):
                ctx["adjust"].setdefault(hint["key"], {}).update(hint["opt"])
            elif cad_ai.enabled() and any(c.get("template") == cad_ai.TEMPLATE for c in ctx["existing"].values()):
                ctx.setdefault("ai_feedback", []).append(cr["reason"])  # AI 부품은 코드를 다시 설계한다
            elif self.llm.available() and any(c.get("template") in cad.templates() for c in ctx["existing"].values()):
                table = [{"key": k, "template": c["template"], "params": cad.templates()[c["template"]]["defaults"]}
                         for k, c in ctx["existing"].items() if c.get("template") in cad.templates()]
                ai = self.tool("llm.cad_params", self.llm.json, system=_AI_SYSTEM,
                               prompt=f"요청: {cr['reason']}\n부품: {table}", schema=_AI_SCHEMA,
                               engine=self.code, log=self.graph.ai_log, purpose="cad_params")
                for ch in (ai or {}).get("changes", []):
                    tpl = cad.templates().get(ctx["existing"].get(ch["key"], {}).get("template"))
                    if tpl and ch["param"] in tpl["defaults"]:
                        ctx["adjust"].setdefault(ch["key"], {})[ch["param"]] = ch["value"]
                        ai_used = True
                    else:
                        record_discard(self.graph.ai_log, self.code, ch, "없는 부품 key 또는 템플릿 매개변수")
            ctx.setdefault("cr_done", []).append(cr["id"])
        return ai_used

    def _buy_instead(self, ctx: dict[str, Any], notes: list[str]) -> None:
        """원칙 9: 출력하면 위험하거나 비싼 것은 구매로 돌린다 (E3 에 변경 요청)."""
        implemented = {p.get("block") for p in ctx["parts"].values()}
        open_crs = {(c["to"], tuple(c["targets"])) for c in self.graph.by_type("ChangeRequest")
                    if c.get("frm") == self.code}
        for rule in ctx["rules"].get("buy_instead", []):
            for b in ctx["blocks"].values():
                if b["role"] != rule["role"] or b["id"] in implemented:
                    continue
                if ("E3", (b["id"],)) in open_crs:
                    continue
                self.change_request("E3", [b["id"]], f"{b['name']}: 직접 만들기보다 구매를 권합니다 — {rule['what']}. {rule['why']}")
                notes.append(f"{b['name']} 은(는) 구매 권장 (E3 에 변경 요청)")

    # ================================================================ 설계 계획
    def _opt(self, template: str, key: str, opts: dict[str, dict[str, Any]]) -> dict[str, Any]:
        o = dict(cad.templates()[template]["defaults"])
        o.update(opts.get(key, {}))
        return o

    def _plan(self, ctx: dict[str, Any], opts: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        rules, parts, role_of = ctx["rules"], ctx["parts"], ctx["role_of"]
        carrier = rules.get("carrier")
        if not carrier:
            ctx["skip_reason"] = "이 분야는 바탕 부품을 구매합니다 (전용 판 없음)."
            return []
        # 볼 캐스터는 차체가 아님. 외형이 없는 부품(AI 제안 · 미검증 차체)은 E7 이 바탕으로 쓰지 않으므로 여기서도 바탕이 아님
        bought = next((p for pid, p in parts.items() if carrier.get("role") and role_of[pid] == carrier["role"]
                       and (p.get("mech") or {}).get("envelope_mm")
                       and not layout.features(p.get("mech") or {}, "ball")), None)
        if bought:
            ctx["skip_reason"] = (f"바탕 부품을 구매 부품({bought.get('name', bought['id'])})으로 쓰므로 전용 판을 만들지 "
                                  f"않습니다 (원칙 9). 부품 배치는 E7 이 그 위에 잡습니다.")
            return []
        if not carrier.get("template"):  # 바탕은 늘 구매 (예: 드론 프레임) — 아직 고르지 않았으면 E3 몫
            ctx["skip_reason"] = "이 분야는 바탕 부품을 구매합니다 (전용 판 없음). 바탕 부품이 아직 정해지지 않았습니다."
            return []
        elsewhere = set(rules.get("elsewhere_roles", []))
        designs: list[dict[str, Any]] = []
        handled: set[str] = set()
        no_env = [pid for pid, p in parts.items() if not (p.get("mech") or {}).get("envelope_mm")]
        ctx["no_envelope"] = no_env

        attach_items: list[dict[str, Any]] = []
        under_extra: list[dict[str, Any]] = []
        mounts: list[dict[str, Any]] = []
        # 1) 붙이는 브래킷 (센서 브래킷, 모터 마운트)
        for rule in rules.get("attach", []):
            for pid, p in parts.items():
                mech = p.get("mech") or {}
                if role_of[pid] != rule["role"] or pid in no_env or not self._boltable(mech):
                    continue
                if rule.get("need_feature") and not layout.features(mech, rule["need_feature"]):
                    continue
                key = f"{rule['template']}:{pid}"
                if rule["template"] == "sensor_bracket":
                    d = self._sensor_bracket(key, p, self._opt("sensor_bracket", key, opts))
                    designs.append(d)
                    attach_items += [self._custom_item(d, u, "front", flush=True) for u in range(d["qty"])]
                elif rule["template"] == "motor_mount":
                    wheel = next((w for wid, w in parts.items() if w.get("block") == p.get("block") and wid != pid
                                  and layout.features(w.get("mech") or {}, "bore")), None)
                    d = self._motor_mount(key, p, wheel, self._opt("motor_mount", key, opts))
                    designs.append(d)
                    mounts.append(d)
                    if wheel:
                        handled.add(wheel["id"])
                handled.add(pid)
        # 2) 바닥 접지: 볼 캐스터 높이를 바퀴에 맞춘다
        ground = rules.get("ground")
        if ground and mounts:
            for pid, p in parts.items():
                mech = p.get("mech") or {}
                if pid in handled or pid in no_env or not layout.features(mech, ground["caster_feature"]) \
                        or not self._boltable(mech):
                    continue
                d = self._caster(f"{ground['spacer_template']}:{pid}", p, mounts[0], ctx,
                                 self._opt(ground["spacer_template"], f"{ground['spacer_template']}:{pid}", opts))
                under_extra.append(d)
                if d.get("template"):
                    designs.append(d)
                handled.add(pid)
        # 3) 로봇팔 링크
        links = rules.get("links")
        if links:
            servos = [p for pid, p in parts.items() if role_of[pid] == links["role"]]
            n = sum(int(s["qty"]) for s in servos)
            if n >= 2:
                designs.append(self._link_bar(f"{links['template']}", n - 1, ctx, self._opt(links["template"], links["template"], opts)))
        # 4) 바탕: 판 또는 케이스
        onboard = [pid for pid in parts if pid not in handled and pid not in no_env and role_of[pid] not in elsewhere]
        key = carrier["template"]
        if cad.templates()[key]["kernel"] == "open_box":
            box, lid = self._enclosure(key, carrier, onboard, ctx, opts)
            designs = [box, lid] + designs
        else:
            designs = [self._base_plate(key, carrier, onboard, attach_items, under_extra, mounts, ctx,
                                        self._opt(key, key, opts))] + designs
        return designs

    @staticmethod
    def _boltable(mech: dict[str, Any]) -> bool:
        """장착 구멍이 있고 모두 맞는 나사가 있어야 브래킷·스페이서로 볼트 체결한다 (Ø1.6 미만 구멍은 안 됨)."""
        grp = layout.mount_group(mech)
        return bool(grp) and all(cad.fastener_for_hole(h["dia_mm"]) for h in grp[1])

    # ---------------------------------------------------------------- 구매 부품 → 판 위 항목
    def _part_item(self, p: dict[str, Any], unit: int, normal: tuple[int, int, int], zone: str) -> dict[str, Any]:
        mech = p["mech"]
        m = layout.mount_on_face(mech, normal)
        if m and any(cad.fastener_for_hole(h["dia_mm"]) is None for h in m["holes"]):
            m = None  # 맞는 나사가 없는 구멍(예: Ø1.5 이하)은 볼트로 고정할 수 없다 → 끈·양면테이프
        if m:
            tf0, holes = m["tf"], m["holes"]
        else:  # 장착 구멍 없음: 바닥면을 붙이고 끈·양면테이프로 고정
            R = fr.rot_matrix((0, 0, 0) if normal[2] > 0 else (180, 0, 0))
            tf0, holes = (R, (0.0, 0.0, 0.0)), []
        lo, hi = layout.extent(mech, tf0)
        return {"key": f"{p['id']}#{unit}", "pid": p["id"], "unit": unit, "dx": hi[0] - lo[0], "dy": hi[1] - lo[1],
                "zone": zone, "off": ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2), "tf0": tf0, "holes0": holes,
                "kind": "bolted" if holes else "strap", "height": hi[2] - lo[2], "mech": mech}

    def _custom_item(self, d: dict[str, Any], unit: int, zone: str, flush: bool = False) -> dict[str, Any]:
        lo, hi = d["geom"]["bbox_min"], d["geom"]["bbox_max"]
        holes = [{"id": h["id"], "pos": h["pos"], "axis": h["axis"], "dia_mm": h["dia_mm"], "thread": h.get("thread")}
                 for h in d["geom"]["holes"] if h["id"] in d.get("attach_holes", [])]
        return {"key": f"@{d['key']}#{unit}", "pid": "@" + d["key"], "unit": unit, "dx": hi[0] - lo[0],
                "dy": hi[1] - lo[1], "zone": zone, "flush_front": flush, "off": ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2),
                "tf0": fr.IDENTITY, "holes0": holes, "kind": "bolted", "custom": True}

    @staticmethod
    def _place(item: dict[str, Any], at_xy: list[float], z: float) -> tuple[fr.Transform, list[dict[str, Any]]]:
        R, t0 = item["tf0"]
        t = (t0[0] + at_xy[0] - item["off"][0], t0[1] + at_xy[1] - item["off"][1], t0[2] + z)
        holes = [{**h, "pos": [h["pos"][0] + t[0] - t0[0], h["pos"][1] + t[1] - t0[1], h["pos"][2] + z]}
                 for h in item["holes0"]]
        return (R, t), holes

    @staticmethod
    def _site(item: dict[str, Any], tf: fr.Transform, holes: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        s = {"part": item["pid"], "unit": item["unit"], "pos": fr.rnd(tf[1]), "rot": fr.euler_of(tf[0]),
             "kind": item["kind"], "holes": [h["id"] for h in holes]}
        s.update(extra)
        return s

    @staticmethod
    def _through_holes(holes: list[dict[str, Any]], prefix: str, start: int, min_hole: float | None,
                       owner: str | None = None) -> list[dict[str, Any]]:
        """부품 구멍 위치에 판을 관통하는 여유 구멍 (나사 규격은 부품 구멍 지름에서). for = 맞물리는 구멍."""
        out = []
        for i, h in enumerate(holes):
            f = cad.fastener(h["thread"]) if h.get("thread") else cad.fastener_for_hole(h["dia_mm"])
            if f is None:
                continue
            d = max(f["clearance"], min_hole or 0)
            out.append({"id": f"{prefix}{start + i}", "x": round(h["pos"][0], 3), "y": round(h["pos"][1], 3),
                        "dia_mm": d, "thread": f["thread"], "fit": "clearance",
                        "for": f"{owner}.{h['id']}" if owner else h["id"]})
        return out

    # ---------------------------------------------------------------- 템플릿별 설계
    def _base_plate(self, key: str, carrier: dict[str, Any], onboard: list[str], attach_items: list[dict[str, Any]],
                    under_extra: list[dict[str, Any]], mounts: list[dict[str, Any]], ctx: dict[str, Any],
                    o: dict[str, Any]) -> dict[str, Any]:
        parts, role_of = ctx["parts"], ctx["role_of"]
        zones = ctx["zones"]

        def zone_of(pid: str) -> str:
            r = role_of[pid]
            return next((z for z, roles in zones.items() if r in roles), "center")

        top, under = list(attach_items), []
        for pid in onboard:
            for u in range(int(parts[pid]["qty"])):
                if role_of[pid] in ctx["under_roles"]:
                    under.append(self._part_item(parts[pid], u, (0, 0, -1), "front"))
                else:
                    top.append(self._part_item(parts[pid], u, (0, 0, 1), zone_of(pid)))
        packed = layout.pack_rows(top, o["max_width"], o["gap"], o["margin"], o["min_size"])
        L, W = packed["size"]
        T = o["t"]
        # 판 아래: 앞쪽 줄(라인 센서) → 캐스터 → 뒤쪽 모터 마운트
        under_row_d = max([i["dx"] for i in under], default=0.0)
        spacer_items = [self._custom_item(d, 0, "front") if d.get("template") else d["direct_item"] for d in under_extra]
        spacer_d = max([i["dx"] for i in spacer_items], default=0.0)
        mount_w = max([m["geom"]["bbox_mm"][1] for m in mounts], default=0.0)
        mount_a = max([m["geom"]["bbox_mm"][0] for m in mounts], default=0.0)
        need_L = 2 * o["margin"] + under_row_d + spacer_d + mount_w + o["gap"] * 2
        need_W = 2 * mount_a + max([i["dy"] for i in spacer_items], default=0.0) + 2 * o["gap"] if mounts else 0
        grow_L, grow_W = max(0.0, need_L - L), max(0.0, need_W - W)
        if grow_L or grow_W:  # 판을 키우고 윗면 배치를 가운데로 유지 (앞에 붙여야 하는 항목은 앞으로)
            for it in top:
                x, y = packed["at"][it["key"]]
                packed["at"][it["key"]] = [x + (grow_L / 2 if it.get("flush_front") else 0), y]
            L, W = L + grow_L, W + grow_W

        holes: list[dict[str, Any]] = []
        sites: list[dict[str, Any]] = []
        n = 1
        for it in top:
            tf, hs = self._place(it, packed["at"][it["key"]], T)
            new = self._through_holes(hs, "h", n, o.get("hole_min"), it["key"] if it.get("custom") else None)
            sites.append(self._site(it, tf, hs, fastener=self._bolt(new, T)))
            holes += new
            n += len(new)
        y = sum(i["dy"] for i in under) / 2 + o["gap"] * (len(under) - 1) / 2
        for it in under:
            at = [L / 2 - o["margin"] - it["dx"] / 2, y - it["dy"] / 2]
            y -= it["dy"] + o["gap"]
            tf, hs = self._place(it, at, 0.0)
            new = self._through_holes(hs, "h", n, o.get("hole_min"))
            sites.append(self._site(it, tf, hs, fastener=self._bolt(new, T)))
            holes += new
            n += len(new)
        for it, d in zip(spacer_items, under_extra):
            at = [L / 2 - o["margin"] - under_row_d - (o["gap"] if under else 0) - it["dx"] / 2, 0.0]
            z = -d["height"] if d.get("template") else 0.0
            tf, hs = self._place(it, at, z)
            if d.get("template"):
                hs = [{**h, "pos": [h["pos"][0], h["pos"][1], 0.0]} for h in hs]
            new = self._through_holes(hs, "h", n, o.get("hole_min"), it["key"] if it.get("custom") else None)
            grip = T + (d.get("height") or 0.0) + 3.0
            sites.append(self._site(it, tf, hs, fastener=self._bolt(new, grip), **({"unit": 0} if d.get("template") else {})))
            holes += new
            n += len(new)
        for m in mounts:
            a, t_br = m["geom"]["bbox_mm"][0] - m["params"]["t"], m["params"]["t"]
            x_m = -L / 2 + o["margin"] + m["params"]["width"] / 2
            for u, side in ((0, 1), (1, -1)):
                R = fr.choose_rotation((1, 0, 0), (0, side, 0), (0, 0, 1), (0, 0, -1))
                tf = (R, (x_m, side * (W / 2 - t_br), 0.0))
                hs = [{"id": h["id"], "pos": list(fr.apply(tf, h["pos"])), "axis": list(fr.apply_dir(tf, h["axis"])),
                       "dia_mm": h["dia_mm"], "thread": h.get("thread")}
                      for h in m["geom"]["holes"] if h["id"] in m["attach_holes"]]
                new = self._through_holes(hs, "h", n, o.get("hole_min"), f"@{m['key']}#{u}")
                sites.append({"part": "@" + m["key"], "unit": u, "pos": fr.rnd(tf[1]), "rot": fr.euler_of(R),
                              "kind": "bolted", "holes": [h["id"] for h in hs], "fastener": self._bolt(new, T + t_br)})
                holes += new
                n += len(new)
            _ = a
        params = {"size": [round(L, 2), round(W, 2)], "t": T, "corner_r": o["corner_r"], "holes": holes}
        return self._design(key, key, carrier["purpose"], params, 1, sites, carrier=True,
                            inputs=sorted({s["part"] for s in sites if not s["part"].startswith("@")}),
                            unplaced=[pid for pid in onboard if not (parts[pid].get("mech") or {}).get("envelope_mm")])

    @staticmethod
    def _bolt(new: list[dict[str, Any]], grip: float) -> dict[str, Any] | None:
        """이 자리에 뚫은 구멍 수만큼의 볼트·너트 (길이는 체결 두께 + 너트 + 여유)."""
        if not new:
            return None
        f = cad.fastener(new[0]["thread"])
        return {"thread": f["thread"], "qty": len(new), "length_mm": cad.bolt_length(grip + 2.0, f["nut_h"]), "nut": True}

    def _sensor_bracket(self, key: str, p: dict[str, Any], o: dict[str, Any]) -> dict[str, Any]:
        t, a, edge = o["t"], o["base_len"], o["edge"]
        m = layout.mount_on_face(p["mech"], (1, 0, 0), (1, 0, 0), (0, 1, 0), at=(t, 0.0, 0.0))
        assert m is not None
        lo, _hi = layout.extent(p["mech"], m["tf"])
        ys = [h["pos"][1] for h in m["holes"]]
        dy, dz = -(min(ys) + max(ys)) / 2, o["clear_below"] - lo[2]
        tf = (m["tf"][0], (m["tf"][1][0], m["tf"][1][1] + dy, m["tf"][1][2] + dz))
        hs = [{**h, "pos": [h["pos"][0], h["pos"][1] + dy, h["pos"][2] + dz]} for h in m["holes"]]
        up = self._through_holes(hs, "u", 1, o.get("hole_min"))
        dmax = max(h["dia_mm"] for h in up)
        span = max(ys) - min(ys)
        bf = cad.fastener(o["base_bolt"])
        w = max(span + 2 * (edge + dmax / 2), 4 * edge + 2 * bf["clearance"] + 4)
        b = max(h["pos"][2] for h in hs) + dmax / 2 + edge
        yb = w / 2 - edge - bf["clearance"] / 2
        params = {"width": round(w, 2), "base_len": a, "height": round(b, 2), "t": t,
                  "holes_base": [{"id": f"b{i + 1}", "x": -a / 2, "y": s * round(yb, 2), "dia_mm": bf["clearance"],
                                  "thread": bf["thread"], "fit": "clearance"} for i, s in enumerate((1, -1))],
                  "holes_up": [{"id": h["id"], "y": h["y"], "z": round(hz["pos"][2], 3), "dia_mm": h["dia_mm"],
                                "thread": h["thread"], "fit": "clearance", "for": h["for"]} for h, hz in zip(up, hs)]}
        site = {"part": p["id"], "unit": "same", "pos": fr.rnd(tf[1]), "rot": fr.euler_of(tf[0]), "kind": "bolted",
                "holes": [h["id"] for h in hs]}
        f = cad.fastener(up[0]["thread"])
        site["fastener"] = {"thread": f["thread"], "qty": len(up), "length_mm": cad.bolt_length(t + 2.0, f["nut_h"]), "nut": True}
        return self._design(key, "sensor_bracket", "전방 거리 센서 브래킷", params, int(p["qty"]), [site],
                            inputs=[p["id"]], attach_holes=["b1", "b2"])

    def _motor_mount(self, key: str, motor: dict[str, Any], wheel: dict[str, Any] | None, o: dict[str, Any]) -> dict[str, Any]:
        t, a, edge, gap = o["t"], o["base_len"], o["edge"], o["gap"]
        mech = motor["mech"]
        m = layout.mount_on_face(mech, (1, 0, 0), (0, 0, 1), (0, 0, -1), at=(t, 0.0, 0.0))
        assert m is not None
        lo, _hi = layout.extent(mech, m["tf"], with_keepout=False)
        ys = [h["pos"][1] for h in m["holes"]]
        dy, dz = -(min(ys) + max(ys)) / 2, (t + gap) - lo[2]
        tf = (m["tf"][0], (m["tf"][1][0], m["tf"][1][1] + dy, m["tf"][1][2] + dz))
        hs = [{**h, "pos": [h["pos"][0], h["pos"][1] + dy, h["pos"][2] + dz]} for h in m["holes"]]
        # 오른쪽(unit 1)은 축 높이를 지나는 수평축으로 180° 돌린 자세 — 그래야 좌우 바퀴 축 높이가 같다.
        # 구멍 높이가 축 높이와 다르면 오른쪽 구멍 자리가 달라지므로, 브래킷(두 개가 같은 부품)에 두 자리를 모두 뚫는다.
        z_s = fr.apply(tf, layout.features(mech, "shaft")[0]["pos"])[2]
        tf1 = layout.flip_about_x(tf, 0.0, z_s)
        hs1 = [{**h, "pos": [h["pos"][0], -h["pos"][1], 2 * z_s - h["pos"][2]]} for h in hs]
        union = list(hs)
        for h in hs1:
            if all(abs(h["pos"][1] - q["pos"][1]) > 0.01 or abs(h["pos"][2] - q["pos"][2]) > 0.01 for q in union):
                union.append({**h, "id": h["id"] + "'"})
        up = self._through_holes(union, "u", 1, o.get("hole_min"))
        up, union = self._merge_close(up, union)
        dmax = max(h["dia_mm"] for h in up)
        bf = cad.fastener(o["base_bolt"])
        span = max(h["pos"][1] for h in union) - min(h["pos"][1] for h in union)
        w = max(span + 2 * (edge + dmax / 2), 4 * edge + 2 * bf["clearance"] + 4)
        b = max(h["pos"][2] for h in union) + dmax / 2 + edge
        yb = w / 2 - edge - bf["clearance"] / 2
        params = {"width": round(w, 2), "base_len": a, "height": round(b, 2), "t": t,
                  "holes_base": [{"id": f"b{i + 1}", "x": -a / 2, "y": s * round(yb, 2), "dia_mm": bf["clearance"],
                                  "thread": bf["thread"], "fit": "clearance"} for i, s in enumerate((1, -1))],
                  "holes_up": [{"id": h["id"], "y": h["y"], "z": round(hz["pos"][2], 3), "dia_mm": h["dia_mm"],
                                "thread": h["thread"], "fit": "clearance", "for": h["for"]} for h, hz in zip(up, union)]}
        f = cad.fastener(up[0]["thread"])
        fast = {"thread": f["thread"], "qty": len(hs), "length_mm": cad.bolt_length(t + mech["envelope_mm"][1], f["nut_h"]), "nut": True}
        sites = []
        for u in (0, 1):
            mtf = tf if u == 0 else tf1
            sites.append({"part": motor["id"], "unit": "same", "parent_unit": u, "pos": fr.rnd(mtf[1]),
                          "rot": fr.euler_of(mtf[0]), "kind": "bolted", "holes": [h["id"] for h in hs], "fastener": fast})
            if wheel:
                wtf = layout.shaft_mate(mtf, mech, wheel["mech"])
                if wtf:
                    sites.append({"part": wheel["id"], "unit": "same", "parent_unit": u, "pos": fr.rnd(wtf[1]),
                                  "rot": fr.euler_of(wtf[0]), "kind": "shaft", "on": motor["id"], "holes": []})
        d = self._design(key, "motor_mount", "모터 마운트 (판 아래, 좌우 한 쌍)", params, int(motor["qty"]), sites,
                         inputs=[motor["id"]] + ([wheel["id"]] if wheel else []), attach_holes=["b1", "b2"])
        d["motor_tf"], d["motor_tf1"], d["wheel"], d["motor"] = tf, tf1, wheel, motor
        return d

    @staticmethod
    def _merge_close(up: list[dict[str, Any]], src: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """좌우 두 자리의 구멍이 거의 겹치면(구멍 사이 살 1 mm 미만) 두 볼트가 다 들어가는 구멍 하나로 합친다."""
        out_up, out_src = [], []
        for h, q in zip(up, src):
            j = next((k for k, (h2, q2) in enumerate(zip(out_up, out_src))
                      if math.dist((h["y"], q["pos"][2]), (h2["y"], q2["pos"][2])) < (h["dia_mm"] + h2["dia_mm"]) / 2 + 1.0), None)
            if j is None:
                out_up.append(dict(h))
                out_src.append(q)
                continue
            h2, q2 = out_up[j], out_src[j]
            dd = math.dist((h["y"], q["pos"][2]), (h2["y"], q2["pos"][2]))
            mid_y, mid_z = (h["y"] + h2["y"]) / 2, (q["pos"][2] + q2["pos"][2]) / 2
            out_up[j] = {**h2, "y": round(mid_y, 3), "dia_mm": math.ceil((max(h["dia_mm"], h2["dia_mm"]) + dd) * 10) / 10,
                         "for": f"{h2['for']}+{h['for']}"}
            out_src[j] = {**q2, "pos": [q2["pos"][0], mid_y, mid_z]}
        return out_up, out_src

    def _caster(self, key: str, caster: dict[str, Any], mount: dict[str, Any], ctx: dict[str, Any],
                o: dict[str, Any]) -> dict[str, Any]:
        """바퀴 바닥 높이(판 아래면 기준)를 구해 캐스터와의 차이만큼 스페이서를 만든다."""
        t_br = mount["params"]["t"]
        mm = mount["motor"]["mech"]
        sides = []  # 판 아래면 기준 왼쪽·오른쪽 가장 낮은 점
        for side, motor_tf in ((1, mount["motor_tf"]), (-1, mount["motor_tf1"])):
            R = fr.choose_rotation((1, 0, 0), (0, side, 0), (0, 0, 1), (0, 0, -1))
            mtf = (R, (0.0, side * (100.0 - t_br), 0.0))
            low = [fr.aabb(*fr.envelope_box(mm), fr.compose(mtf, motor_tf))[0][2]]
            if mount.get("wheel"):
                wtf = layout.shaft_mate(motor_tf, mm, mount["wheel"]["mech"])
                if wtf:
                    low.append(fr.aabb(*fr.envelope_box(mount["wheel"]["mech"]), fr.compose(mtf, wtf))[0][2])
            sides.append(min(low))
        if abs(sides[0] - sides[1]) > 0.1:
            ctx.setdefault("notes_extra", set()).add(f"좌우 바퀴 바닥 높이가 {abs(sides[0] - sides[1]):.1f} mm 다릅니다")
        ground_z = min(sides)
        cm = caster["mech"]
        h = round(-ground_z - cm["envelope_mm"][2], 2)
        item = self._part_item(caster, 0, (0, 0, -1), "front")
        if h < o["min_h"]:
            if h < -0.5:
                ctx.setdefault("notes_extra", set()).add(f"캐스터가 바퀴보다 {-h:.1f} mm 높습니다 (차체가 기움)")
                if not any(c.get("frm") == self.code and c["targets"] == [caster["id"]]
                           for c in self.graph.by_type("ChangeRequest")):
                    self.change_request("E3", [caster["id"]], f"볼 캐스터 높이가 바퀴 기준보다 {-h:.1f} mm 큽니다. 더 낮은 캐스터가 필요합니다.")
            return {"height": 0.0, "direct_item": item}
        m = layout.mount_on_face(cm, (0, 0, -1), at=(0.0, 0.0, 0.0))
        assert m is not None
        lo, hi = layout.extent(cm, m["tf"], with_keepout=False)
        sx, sy = hi[0] - lo[0] + 2 * o["margin"], hi[1] - lo[1] + 2 * o["margin"]
        cx, cy = (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2
        holes = self._through_holes([{**hh, "pos": [hh["pos"][0] - cx, hh["pos"][1] - cy, 0.0]} for hh in m["holes"]],
                                    "s", 1, o.get("hole_min"))
        params = {"size": [round(sx, 2), round(sy, 2)], "t": h, "corner_r": o["corner_r"], "holes": holes}
        site_tf = (m["tf"][0], (m["tf"][1][0] - cx, m["tf"][1][1] - cy, m["tf"][1][2]))
        f = cad.fastener(holes[0]["thread"])
        site = {"part": caster["id"], "unit": 0, "pos": fr.rnd(site_tf[1]), "rot": fr.euler_of(site_tf[0]), "kind": "bolted",
                "holes": [hh["id"] for hh in m["holes"]], "fastener": None,
                "note": f"판 위에서 넣은 {f['thread']} 볼트가 스페이서와 캐스터를 함께 관통"}
        d = self._design(key, "caster_spacer", "볼 캐스터 스페이서", params, 1, [site], inputs=[caster["id"]],
                         attach_holes=[hh["id"] for hh in holes])
        d["height"] = h
        return d

    def _link_bar(self, key: str, n: int, ctx: dict[str, Any], o: dict[str, Any]) -> dict[str, Any]:
        reach = next((r["target"] for r in self.graph.by_type("Requirement") if r["metric"] == "reach"), 250)
        pitch = round(float(reach) / n, 2)
        L = pitch + 2 * o["end_margin"]
        f = cad.fastener(o["horn_bolt"])
        holes = []
        for i, sx in enumerate((-1, 1)):
            cx = sx * pitch / 2
            holes.append({"id": f"j{i + 1}", "x": cx, "y": 0.0, "dia_mm": f["clearance"], "thread": f["thread"], "fit": "clearance"})
            holes.append({"id": f"k{i + 1}", "x": round(cx - sx * o["horn_r"], 3), "y": 0.0, "dia_mm": f["clearance"],
                          "thread": f["thread"], "fit": "clearance"})
        params = {"size": [round(L, 2), o["width"]], "t": o["t"], "corner_r": o["corner_r"], "holes": holes, "pitch": pitch}
        d = self._design(key, "link_bar", f"팔 링크 (관절 간격 {pitch} mm, {n}개)", params, n, [],
                         inputs=sorted(pid for pid, r in ctx["role_of"].items() if r == ctx["rules"]["links"]["role"]))
        d["notes"].append("관절 기구는 단순 판 링크로 근사합니다. 기능 메커니즘 생성은 검증 범위 밖입니다 (CAD-bench 14%).")
        return d

    def _enclosure(self, key: str, carrier: dict[str, Any], onboard: list[str], ctx: dict[str, Any],
                   opts: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        o = self._opt(key, key, opts)
        parts, role_of = ctx["parts"], ctx["role_of"]
        bf = cad.fastener(o["boss_thread"])
        wall_min = cad.library()["insert_wall_min_mm"]
        boss_d = round(math.ceil((bf["insert_hole"] + 2 * wall_min) * 10) / 10 + o.get("boss_extra", 0.0), 2)
        items = [self._part_item(parts[pid], u, (0, 0, 1), "center") for pid in onboard for u in range(int(parts[pid]["qty"]))]
        margin = boss_d + o["clear"]
        packed = layout.pack_rows(items, 200.0, o["gap"], margin, 40.0)
        ix, iy = packed["size"]
        f, w, sh = o["floor"], o["wall"], o["standoff_h"]
        standoffs, sites, wall_holes, vents = [], [], [], []
        top = 0.0
        for it in items:
            z = f + (sh if it["holes0"] else 0.0)
            tf, hs = self._place(it, packed["at"][it["key"]], z)
            sites.append(self._site(it, tf, hs))
            mine = []
            for i, h in enumerate(hs):
                ff = cad.fastener_for_hole(h["dia_mm"])
                d_out = round(math.ceil((ff["insert_hole"] + 2 * wall_min) * 10) / 10 + o.get("boss_extra", 0.0), 2)
                mine.append({"id": f"s{len(standoffs) + len(mine) + 1}", "x": round(h["pos"][0], 3), "y": round(h["pos"][1], 3),
                             "h": sh, "d_outer": d_out, "dia_mm": ff["insert_hole"], "depth": sh, "thread": ff["thread"],
                             "fit": "insert", "for": h["id"]})
            if mine:  # 이 자리(부품 한 단위)의 기둥 수만큼 — 구멍 ID 는 같은 부품의 단위끼리 겹치므로 ID 로 모으지 않는다
                sites[-1]["fastener"] = {"thread": mine[0]["thread"], "qty": len(mine),
                                         "length_mm": cad.bolt_length(2.0 + 4.0, 0.0), "nut": False, "insert": True}
            standoffs += mine
            lo, hi = layout.extent(it["mech"], tf, with_keepout=False)
            top = max(top, hi[2])
            for c in layout.features(it["mech"], "connector"):  # 옆으로 나가는 커넥터 → 케이블 구멍
                d = fr.apply_dir(tf, c.get("exit_dir", [0, 0, 0]))
                if abs(d[2]) > 0.5 or not any(d):
                    continue
                face = ("+x" if d[0] > 0 else "-x") if abs(d[0]) > 0.5 else ("+y" if d[1] > 0 else "-y")
                pos = fr.apply(tf, c["pos"])
                wall_holes.append({"id": f"w{len(wall_holes) + 1}", "face": face, "u": round(pos[1] if face in ("+x", "-x") else pos[0], 2),
                                   "v": round(max(pos[2], f + o["cable_hole_mm"] / 2 + 1), 2),
                                   "dia_mm": self._cable_hole(it["pid"], ctx, o), "for": c["id"]})
            if role_of[it["pid"]] in ctx["rules"].get("vent_roles", []) or ctx["rails_w"] >= 2.0:
                cx, cy = packed["at"][it["key"]]
                face = min((("+x", ix / 2 - cx), ("-x", ix / 2 + cx), ("+y", iy / 2 - cy), ("-y", iy / 2 + cy)), key=lambda q: q[1])[0]
                u0 = cy if face in ("+x", "-x") else cx
                vents.append({"face": face, "u0": u0})
        iz = max(top - f, 10.0) + o["top_clear"]
        vlist = []
        if vents:
            face, u0 = vents[0]["face"], vents[0]["u0"]
            span = (iy if face in ("+x", "-x") else ix) / 2 - boss_d - 2
            l_slot, w_slot = o["vent_slot"]
            l_slot = min(l_slot, iz - 4)
            for k in range(int(o["vent_count"])):
                u = u0 + (k - (o["vent_count"] - 1) / 2) * (w_slot + 4)
                u = max(-span, min(span, u))
                vlist.append({"face": face, "u": round(u, 2), "v": round(f + iz / 2, 2), "l": round(l_slot, 2), "w": w_slot})
            vlist = [dict(t) for t in {tuple(sorted(v.items())) for v in vlist}]
            vlist.sort(key=lambda v: v["u"])
        r = boss_d / 2
        bosses = [{"id": f"k{i + 1}", "x": round(sx * (ix / 2 - r + cad.BOSS_EMBED_MM), 3),
                   "y": round(sy * (iy / 2 - r + cad.BOSS_EMBED_MM), 3), "h": round(iz, 2), "d_outer": boss_d,
                   "dia_mm": bf["insert_hole"], "depth": round(min(bf["insert_len"] + 1.0, iz), 2), "thread": bf["thread"],
                   "fit": "insert", "corner": True}
                  for i, (sx, sy) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1)))]
        params = {"inner": [round(ix, 2), round(iy, 2), round(iz, 2)], "wall": w, "floor": f, "standoffs": standoffs,
                  "bosses": bosses, "wall_holes": wall_holes, "vents": vlist}
        # 뚜껑 (평판 → 보통 레이저)
        lo_key = carrier.get("lid", "enclosure_lid")
        lo_opt = self._opt(lo_key, lo_key, opts)
        ox, oy = ix + 2 * w, iy + 2 * w
        lid_holes = [{"id": f"l{i + 1}", "x": b["x"], "y": b["y"], "dia_mm": max(bf["clearance"], lo_opt.get("hole_min", 0)),
                      "thread": bf["thread"], "fit": "clearance", "for": b["id"]} for i, b in enumerate(bosses)]
        lid_params = {"size": [round(ox, 2), round(oy, 2)], "t": lo_opt["t"], "corner_r": lo_opt["corner_r"], "holes": lid_holes}
        lid = self._design(lo_key, lo_key, "케이스 뚜껑", lid_params, 1, [], attach_holes=[h["id"] for h in lid_holes])
        lid["hole_owner"] = key  # 뚜껑 구멍 위치는 케이스 보스가 정한다 (C-07 수정은 케이스의 boss_extra 로)
        sites.append({"part": "@" + lo_key, "unit": 0, "pos": [0.0, 0.0, round(f + iz, 3)], "rot": [0, 0, 0], "kind": "bolted",
                      "holes": [h["id"] for h in lid_holes], "insert_probe": True,
                      "fastener": {"thread": bf["thread"], "qty": 4, "length_mm": cad.bolt_length(lo_opt["t"] + 4.0, 0.0),
                                   "nut": False, "insert": True}})
        box = self._design(key, key, carrier["purpose"], params, 1, sites, carrier=True,
                           inputs=sorted({s["part"] for s in sites if not s["part"].startswith("@")}))
        return box, lid

    def _cable_hole(self, pid: str, ctx: dict[str, Any], o: dict[str, Any]) -> float:
        """E5 네트 전선 수·굵기로 케이블 다발 지름 (없으면 기본값)."""
        awg_od = {18: 2.3, 20: 1.9, 22: 1.6, 24: 1.4, 26: 1.2, 28: 1.0}
        ods = []
        for n in ctx["nets"]:
            if any(str(m).startswith(pid) for m in n.get("members", [])):
                w = n.get("wire") or {}
                gauge = w.get("gauge_awg") or w.get("gauge")
                ods.append(awg_od.get(int(gauge), 1.6) if gauge else 1.6)
        if not ods:
            return float(o["cable_hole_mm"])
        bundle = 1.15 * math.sqrt(len(ods)) * max(ods) + 2.0
        return round(max(float(o["cable_hole_mm"]), bundle), 1)

    # ---------------------------------------------------------------- AI 자유 형식 CAD (선택)
    def _ai_designs(self, ctx: dict[str, Any], rule_designs: list[dict[str, Any]],
                    notes: list[str]) -> tuple[list[dict[str, Any]], bool]:
        """HWCOPILOT_AI_CAD=1 일 때 Claude 가 build123d 코드로 전용 부품을 설계한다. 반환: (설계들, AI 호출 여부).
        저장된 AI 부품이 있고 변경 요청이 없으면 Claude 를 다시 부르지 않고 그 코드를 다시 쓴다."""
        if not cad_ai.enabled():
            return [], False
        previous = [{"key": c["key"], "purpose": c.get("purpose", ""), "qty": c.get("qty", 1),
                     "material": c.get("material", "pla"), "min_wall_mm": c["params"].get("min_wall_mm", 1.6),
                     "code": c["params"].get("code", "")}
                    for c in ctx["existing"].values() if c.get("template") == cad_ai.TEMPLATE]
        feedback = ctx.get("ai_feedback", [])
        specs, ai_used = previous, False
        if (feedback or not previous) and self.llm.available():
            briefs = self.graph.by_type("Brief")
            parts = [{"id": pid, "name": p.get("name", ""), "qty": p.get("qty", 1), "role": ctx["role_of"].get(pid),
                      "envelope": (p.get("mech") or {}).get("envelope_mm")} for pid, p in ctx["parts"].items()]
            rules = [{"key": d["key"], "purpose": d["purpose"], "bbox_mm": d["geom"]["bbox_mm"]} for d in rule_designs]
            prompt = cad_ai.design_prompt(" ".join(b["text"] for b in briefs), parts, rules, previous, feedback)
            got = self.tool("llm.cad_code", self.llm.json, system=cad_ai.SYSTEM, prompt=prompt,
                            schema=cad_ai.schema(), engine=self.code, log=self.graph.ai_log, purpose="cad_code")
            if got is not None:
                specs, ai_used = got.get("parts", [])[:4], True
                for extra in got.get("parts", [])[4:]:
                    record_discard(self.graph.ai_log, self.code, {k: extra.get(k) for k in ("key", "purpose")},
                                   "AI CAD 부품은 4개까지만 씀")
            else:
                notes.append("AI CAD 설계 요청이 실패해 이전 AI 부품을 그대로 씁니다" if previous else
                             "AI CAD 설계 요청이 실패했습니다")
        taken = {d["key"] for d in rule_designs}
        out: list[dict[str, Any]] = []
        for spec in specs:
            raw = str(spec.get("key", "")).split(":")[-1]
            key = "ai:" + ("".join(ch if ch.isalnum() else "_" for ch in raw.lower()).strip("_") or "part")
            while key in taken:
                key += "_2"
            taken.add(key)
            spec = dict(spec)
            run = cad_ai.run_code(spec["code"], key)
            for _ in range(2):  # 실패하면 오류를 되먹여 고친다
                if run["ok"] or not self.llm.available():
                    break
                record_discard(self.graph.ai_log, self.code, {"key": key, "code": spec.get("code", "")},
                               f"코드 검사·실행 실패 (다시 요청): {str(run['error'])[:150]}")
                fix = self.llm.json(system=cad_ai.SYSTEM, prompt=cad_ai.fix_prompt(spec, run["error"]),
                                    schema=cad_ai.FIX_SCHEMA, engine=self.code, log=self.graph.ai_log, purpose="cad_fix")
                if not fix:
                    break
                ai_used = True
                spec.update(fix)
                run = cad_ai.run_code(spec["code"], key)
            if not run["ok"]:
                notes.append(f"{key}: AI CAD 코드를 만들지 못함 — {str(run['error'])[:200]}")
                record_discard(self.graph.ai_log, self.code, {"key": key, "code": spec.get("code", "")},
                               f"코드 검사·실행 실패: {str(run['error'])[:150]}")
                continue
            wall = float(spec.get("min_wall_mm") or 1.6)
            material = spec.get("material") if spec.get("material") in cad.library()["materials"] else "pla"
            out.append({"key": key, "template": cad_ai.TEMPLATE, "kernel": cad_ai.KERNEL,
                        "purpose": spec.get("purpose") or key, "qty": max(1, int(spec.get("qty") or 1)),
                        "params": {"code": spec["code"], "min_wall_mm": wall},
                        "sites": [], "carrier": False, "inputs": [], "material": material, "attach_holes": [],
                        "unplaced": [], "notes": ["AI 가 쓴 build123d 코드로 만든 부품 — 치수를 직접 확인하세요"],
                        "geom": cad_ai.geometry(run["measured"], wall), "ai_run": run})
        return out, ai_used

    # ---------------------------------------------------------------- 공통: 형상 만들기·검사·수정
    def _design(self, key: str, template: str, purpose: str, params: dict[str, Any], qty: int,
                sites: list[dict[str, Any]], carrier: bool = False, inputs: list[str] | None = None,
                attach_holes: list[str] | None = None, unplaced: list[str] | None = None) -> dict[str, Any]:
        tpl = cad.templates()[template]
        return {"key": key, "template": template, "kernel": tpl["kernel"], "purpose": purpose, "params": params,
                "qty": qty, "sites": sites, "carrier": carrier, "inputs": inputs or [], "material": tpl["material"],
                "attach_holes": attach_holes or [], "unplaced": unplaced or [], "notes": [],
                "geom": cad.build(tpl["kernel"], params)}

    def _probes(self, d: dict[str, Any], by_key: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        parts = self.graph.nodes
        out = []
        for s in d["sites"]:
            if s["kind"] != "bolted" or not s.get("holes"):
                continue
            tf = fr.make(s["rot"], s["pos"])
            if s["part"].startswith("@"):
                child = by_key.get(s["part"][1:])
                src = [h for h in (child["geom"]["holes"] if child else []) if h["id"] in s["holes"]]
                for h in src:
                    out.append({"pos": fr.apply(tf, h["pos"]), "axis": fr.apply_dir(tf, h["axis"]),
                                "thread": h.get("thread"), "label": f"{s['part'][1:]}.{h['id']}"})
                continue
            mech = (parts.get(s["part"]) or {}).get("mech") or {}
            for h in layout.features(mech, "mount_hole"):
                if h["id"] not in s["holes"]:
                    continue
                f = cad.fastener_for_hole(h["dia_mm"])
                out.append({"pos": fr.apply(tf, h["pos"]), "axis": fr.apply_dir(tf, h["axis"]),
                            "thread": f["thread"] if f else None, "label": h["id"]})
        return out

    def _finish(self, d: dict[str, Any], ctx: dict[str, Any]) -> None:
        """공정을 정하고(ProcessPlan 우선) 하한을 적용해 검사한다."""
        pid = ctx["existing"].get(d["key"], {}).get("id")
        plan = ctx["plans"].get(pid) if pid else None
        if plan and plan.get("process") in mfg.processes():
            proc, material, where = plan["process"], plan.get("material") or d["material"], plan.get("where", "self")
        else:
            r = self.tool("mfg.route", mfg.route, d["geom"], d["qty"], ctx["profile"]) if self._tool_calls < 8 else \
                mfg.route(d["geom"], d["qty"], ctx["profile"])
            proc, material, where = r["process"], r["material"] or d["material"], r["where"]
        if material not in cad.library()["materials"]:
            material = d["material"]
        d["process"], d["material"] = proc, material
        d["limits"] = (plan or {}).get("limits") or mfg.limits_for(proc, ctx["profile"], d["geom"].get("thickness_mm"), where)
        d["probes_for"] = d.get("probes_for")
        ctx.setdefault("_by_key", {})[d["key"]] = d

    def _repair(self, d: dict[str, Any], opts: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """검사 실패 → {고칠 부품 key: {매개변수: 값}}. 값은 지금 값에서 출발한다 (같은 수정을 되풀이하지 않게).
        템플릿이 쓰지 않는 매개변수는 고치지 않는다 (고쳐도 형상이 그대로라 같은 실패가 되풀이됨)."""
        lim = d["limits"]
        d["checks"] = cad.inspect(d["geom"], lim)
        cur = self._opt(d["template"], d["key"], opts)
        fix: dict[str, Any] = {}
        out: dict[str, dict[str, Any]] = {}
        for c in cad.failed(d["checks"]):
            if c["id"] not in REPAIRABLE:
                continue
            if c["id"] == "C-05":
                want = math.ceil(c["limit"] * 2) / 2
                if d["kernel"] == "open_box":  # 벽과 바닥 중 얇은 쪽
                    fix.update({k: want for k in ("wall", "floor") if d["params"][k] < c["limit"] - 1e-9})
                elif "t" in cur:  # 스페이서 두께처럼 계산으로 정해지는 t 는 고칠 수 없다
                    fix["t"] = want
            elif c["id"] == "C-06":
                fix["hole_min"] = c["limit"]
            elif c["id"] == "C-07":
                edge = d["geom"].get("min_edge_ligament_mm")
                if edge is not None and edge >= c["limit"] - 1e-9:
                    continue  # 가장자리가 아니라 구멍끼리 가까움 — 여백을 늘려도 소용없다
                if d.get("hole_owner"):  # 뚜껑: 구멍 위치는 케이스 보스 → 보스를 키워 구멍을 안쪽으로
                    own = self._opt(d["hole_owner"], d["hole_owner"], opts)
                    out.setdefault(d["hole_owner"], {})["boss_extra"] = round(
                        own.get("boss_extra", 0.0) + 2 * (c["limit"] - c["value"]) + 0.2, 2)
                    continue
                k = EDGE_PARAM.get(d["template"])
                if k:
                    fix[k] = round(cur.get(k, 0.0) + (c["limit"] - c["value"]) + 0.5, 2)
            elif c["id"] == "C-10":
                fix["boss_extra"] = round(cur.get("boss_extra", 0.0) + 2 * (c["limit"] - c["value"]) + 0.2, 2)
        if fix:
            out.setdefault(d["key"], {}).update(fix)
        return out

    # ================================================================ 반영
    def _commit(self, designs: list[dict[str, Any]], ctx: dict[str, Any], notes: list[str], msg: str,
                ai_used: bool) -> RunResult:
        g = self.graph
        by_key = {d["key"]: d for d in designs}
        for d in designs:  # 점 탐침은 자식 형상이 모두 정해진 뒤에
            d["checks"] = cad.inspect(d["geom"], d["limits"], self._probes(d, by_key))
            if d.get("ai_run"):
                d["checks"] = cad_ai.mark_checks(d["checks"], d["ai_run"]["measured"])
        existing = ctx["existing"]
        cads = {c.get("key"): c for c in g.by_type("CadSource")}
        p = self.new_patch("전용 부품 설계 (템플릿 + 매개변수, 커널 실행, 형상 검사)", ai=ai_used)
        ref = {k: (existing[k]["id"] if k in existing else f"$c{i}") for i, k in enumerate(by_key)}
        cref = {k: (cads[k]["id"] if k in cads else f"$s{i}") for i, k in enumerate(by_key)}
        # 커널 실행은 모든 템플릿 부품을 한 번에 (build123d 프로세스 하나, 도구 호출 1회)
        jobs = [(d["template"], d["kernel"], d["params"], d["key"].replace(":", "_")) for d in designs if not d.get("ai_run")]
        runs = iter((self.tool("cad.run", cad.run_many, jobs) if self._tool_calls < self._max_tool_calls
                     else cad.run_many(jobs)) if jobs else [])
        for d in designs:
            if d.get("ai_run"):  # 이미 실행·측정함 (cad_ai.run_code)
                run = {"kernel": "build123d", "files": d["ai_run"]["files"], "measured": None, "error": None}
            else:
                run = next(runs)
            if run["measured"]:
                d["checks"] = cad.inspect(d["geom"], d["limits"], self._probes(d, by_key), run["measured"])
            mat = cad.material(d["material"])
            mass = cad.mass_g(d["geom"]["volume_mm3"], mat["density_g_cm3"], mat["fill_ratio"])
            p.calcs.append({"fn": "calc.mass_from_volume", "inputs": mass["inputs"], "output": mass["value"]})
            level = 0 if ctx["domain_verified"] else 2
            for pid in d["inputs"]:
                level = max(level, LEVEL.get(ctx["parts"].get(pid, {}).get("verified", "unverified"), 2))
            if ai_used or d.get("ai_run"):
                level = max(level, 1)
            sites = [{**s, "part": ref[s["part"][1:]] if s["part"].startswith("@") else s["part"]} for s in d["sites"]]
            node = {"type": "CustomPart", "key": d["key"], "template": d["template"], "purpose": d["purpose"],
                    "params": d["params"], "material": d["material"], "qty": d["qty"], "carrier": d["carrier"],
                    "mates_with": sites, "geometry": d["geom"], "mass_g": mass["value"], "process_assumed": d["process"],
                    "limits": d["limits"], "checks": d["checks"], "cad_source": cref[d["key"]], "kernel": run["kernel"],
                    "files": run["files"], "verified": LEVEL_NAME[level], "notes": d["notes"],
                    "adjust": ctx["adjust"].get(d["key"], {}) | {}, "unplaced": d["unplaced"]}
            if run["error"]:
                node["kernel_error"] = run["error"]
            src = {"type": "CadSource", "key": d["key"], "template": d["template"], "params": d["params"],
                   "kernel": run["kernel"], "code": run["files"][0], "files": run["files"],
                   "verified": "ai_estimate" if d.get("ai_run") else "rule"}
            self._upsert(p, existing.get(d["key"]), node, ref[d["key"]])
            self._upsert(p, cads.get(d["key"]), src, cref[d["key"]])
            for pid in d["inputs"]:
                if pid in g.nodes and (ref[d["key"]], "mates", pid) not in g.edges:
                    p.add_edge(ref[d["key"]], "mates", pid)
            for pid in [s["part"] for s in sites if s["part"] in ctx["parts"]]:
                if (ref[d["key"]], "mates", pid) not in g.edges and pid not in d["inputs"]:
                    p.add_edge(ref[d["key"]], "mates", pid)
                    d["inputs"].append(pid)
        for k, c in existing.items():
            if k not in by_key and c.get("status") != "locked":
                p.remove_node(c["id"])
        for k, c in cads.items():
            if k not in by_key and c.get("status") != "locked":
                p.remove_node(c["id"])
        notes += sorted(ctx.get("notes_extra", set()))
        for cr_id in ctx.get("cr_done", []):  # 처리한 변경 요청은 이 패치가 반영될 때만 done
            p.update(cr_id, state="done")
        fails = sum(1 for d in designs for c in d["checks"] if c["result"] == "fail")
        if not p.ops:  # 바뀐 것이 없어도 검사 실패가 남아 있으면 상태는 그대로 '확인 필요'
            if fails:
                self._clear_stale()
            return RunResult(self.code, "needs_review" if fails else "ok", msg or f"바뀐 것 없음 · 검사 실패 {fails}")
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        if not designs:
            return RunResult(self.code, "ok", msg, revs=[res.rev or 0])
        if fails:
            self._clear_stale()  # 형상은 최신이고 검사 실패가 기록돼 있다 (사람 확인 필요)
        procs = ", ".join(f"{d['key']}→{d['process']}" for d in designs)
        extra = f" · 외형 없음(배치 불가): {', '.join(ctx['no_envelope'])}" if ctx.get("no_envelope") else ""
        return RunResult(self.code, "ok" if not fails else "needs_review",
                         f"전용 부품 {len(designs)}종 ({procs}) · 검사 실패 {fails}{extra}"
                         + ("" if not notes else " · " + "; ".join(notes)), revs=[res.rev or 0])

    @staticmethod
    def _upsert(p, existing: dict[str, Any] | None, node: dict[str, Any], ref: str) -> None:
        if existing is None:
            p.add_node({"id": ref, **node})
            return
        if existing.get("status") == "locked":
            return
        locked = set(existing.get("locked_fields", []))
        changed = {k: v for k, v in node.items() if k != "type" and k not in locked and existing.get(k) != v}
        if changed:
            p.update(existing["id"], **changed)


ENGINE = CadEngine
