"""E8 제작 경로 — 부품마다 구매·출력·레이저·외주를 정하고, 공정별 검사와 파일·주문 안내를 만든다.

AI가 맡는 부분 : 판정 근거 설명, 대안 제안 문장  [HWCOPILOT_USE_AI=1 일 때. 없으면 규칙의 why 문장]
일반 코드     : 공정 선택 규칙(mfg.route), 공정별 검사(mfg.check), 슬라이서 추정(slicer.estimate),
               파일 변환(export.dxf / export.drawing / STEP·3MF 묶기), 업체 안내(vendors.lookup)

쓰는 노드: ProcessPlan, VendorGuide, Issue     연결: ProcessPlan -made_by-> PartInstance/CustomPart
읽는 계약 필드: CustomPart.geometry·mass_g·files (E6), PartInstance.offer (E3/E4), 사용자 장비(profile.answers.equipment)
쓰는 계약 필드: ProcessPlan.process·material·limits (E6 이 형상에 미리 적용), lead_days (E9 주문 단계)

결정 사항 (근거: 조사 보고서 '제작 경로' 절, 한국 사용자 절):
  1. 공정은 규칙 순서(프로파일 → 금속·엄격 공차는 CNC → 평판은 레이저 → 0.8 mm 미만은 SLA → FDM)로 후보를 모으고,
     사용자가 가진 장비로 만들 수 있는 첫 후보를 고른다. 없으면 첫 후보를 메이커스페이스(메이크올)나 업체로 보낸다.
  2. 검사 기준은 출처가 엇갈리면 엄격한 값이 통과, 느슨한 값이 경고. 외주로 보낼 때는 장비 능력이 아니라 업체 기준.
  3. 비용은 견적이 아니라 범위(FDM 재료비)만 보여 주고, 외주 가격은 업체 견적으로 넘긴다.
  4. 파일: 레이저 DXF(1:1, 단일 레이어, 닫힌 윤곽, 치수 없음), CNC STEP + 도면(구멍 표, ISO 2768-m, 나사는 표기만),
     출력 STL·3MF. STEP·STL·3MF 는 build123d 커널이 있어야 나온다 — 없으면 '빠진 파일'로 표시한다.
  5. 주문 API·견적 위젯은 없다. 업체 업로드 페이지 링크 + 파일 묶음 + 업체별 점검표(VendorGuide)로 넘긴다.
  6. E6 이 가정한 공정·재료와 다르거나, E6 이 고칠 수 있는 검사 실패면 E6 에 변경 요청을 남긴다 (계약: ProcessPlan → E6).
"""
from __future__ import annotations

import math
from typing import Any

from ..services import artifacts, cad, mfg
from .base import Engine, RunResult, Task

SYSTEM_FIELDS = {"id", "type", "owner", "status", "verified", "rev_created", "rev_updated", "decision", "locked_fields"}
FIXABLE_BY_E6 = {"min_wall_mm": "t", "min_hole_mm": "hole_min", "insert_wall_mm": "boss_extra"}  # 기본 대응 (커널별은 _e6_fix)


class ManufacturingEngine(Engine):
    code = "E8"
    name = "제작 경로"
    view = "manufacturing"
    recomputes_all = True

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        parts = sorted(g.by_type("PartInstance"), key=lambda x: x["id"])
        custom = sorted(g.by_type("CustomPart"), key=lambda x: x["id"])
        if not parts and not custom:
            return RunResult(self.code, "skipped", "부품이 없습니다. E3·E6 이 먼저 필요합니다.")
        self.read_view()
        profile = g.profile
        old_plans = {pp["part"]: pp for pp in g.by_type("ProcessPlan")}
        plans: list[dict[str, Any]] = []
        guides: dict[str, dict[str, Any]] = {}
        issues: list[dict[str, Any]] = []
        calcs: list[dict[str, Any]] = []
        crs: list[tuple[list[str], str, dict[str, Any]]] = []

        for p in parts:
            plans.append(self._buy_plan(p))
        for c in custom:
            plan = self._custom_plan(c, old_plans.get(c["id"]), profile, calcs, issues, crs)
            plans.append(plan)
            if plan["where"] in ("vendor", "makerspace"):
                gk = f"{plan['process']}:{plan['where']}"
                guides.setdefault(gk, {"process": plan["process"], "where": plan["where"], "parts": [], "formats": set()})
                guides[gk]["parts"].append(c["id"])
                guides[gk]["formats"] |= {f["format"] for f in plan["exports"]}
                plan["vendor_guide"] = gk
        for to_targets, reason, hint in crs:
            self._cr_once("E6", to_targets, reason, hint)
        return self._commit(plans, guides, issues, calcs, old_plans)

    # ---------------------------------------------------------------- 구매 부품
    @staticmethod
    def _buy_plan(p: dict[str, Any]) -> dict[str, Any]:
        o = p.get("offer") or {}
        ai = p.get("origin") == "ai_proposed"
        price = o.get("price_krw")
        qty = int(p.get("qty", 1))
        cost = {"min": price[0] * qty, "max": price[1] * qty, "currency": "KRW", "basis": "판매처 가격 범위 (견적 아님)"} \
            if isinstance(price, list) and len(price) == 2 else None
        return {"part": p["id"], "process": "buy", "where": "vendor", "material": None, "qty": qty, "settings": {},
                "checks": [], "exports": [], "missing": [], "limits": None, "cost_est": cost,
                "lead_days": o.get("lead_days"), "domestic": o.get("domestic"), "seller": o.get("seller"),
                "url": o.get("url"), "rule": "RT-00",
                "why": "AI 제안 · 판매처 미정 (검색어로 직접 찾기)" if ai else "카탈로그 구매 부품",
                "notes": [], "vendor_guide": None, "verified": "ai_estimate" if ai else "rule"}

    # ---------------------------------------------------------------- 전용 부품
    def _custom_plan(self, c: dict[str, Any], old: dict[str, Any] | None, profile: dict[str, Any],
                     calcs: list[dict[str, Any]], issues: list[dict[str, Any]],
                     crs: list[tuple[list[str], str, dict[str, Any]]]) -> dict[str, Any]:
        geom = c["geometry"]
        if old and old.get("status") == "locked":  # 사용자가 계획 전체를 잠갔다: 그대로 두고 그 값으로 안내·요청을 맞춘다
            keep = {k: v for k, v in old.items() if k not in SYSTEM_FIELDS}
            keep["vendor_guide"] = None
            return keep
        locked = old.get("process") if old and "process" in old.get("locked_fields", []) else None
        r = mfg.route(geom, int(c["qty"]), profile, c.get("requires"), locked)
        proc, where = r["process"], r["where"]
        if r.get("lock_invalid"):
            issues.append(self._lock_issue(c, r["lock_invalid"], "알 수 없는 공정 이름입니다 ("
                                           + ", ".join(sorted(mfg.processes())) + " 중 하나). 규칙으로 정한 "
                                           + f"{mfg.processes()[proc]['name']} 기준으로 안내합니다"))
        if proc == "laser" and geom.get("kernel") != "plate":  # 사용자가 잠근 레이저 + 평판이 아닌 형상
            issues.append(self._lock_issue(c, proc, "평판이 아닌 형상이라 레이저로 자를 수 없습니다 (DXF 를 만들지 않음)"))
        material = r["material"] if r["material"] in cad.library()["materials"] else c["material"]
        checks = mfg.check(geom, proc, material, profile, where)
        limits = mfg.limits_for(proc, profile, geom.get("thickness_mm"), where)
        exports, missing = self._exports(c, proc, material)
        settings = dict(mfg.processes()[proc].get("settings", {}))
        cost, lead, minutes = None, None, None
        if proc in ("fdm", "sla"):
            stl = next((f for f in c.get("files", []) if f["format"] == "stl"), None)
            est = mfg.slicer_estimate(geom["volume_mm3"] * int(c["qty"]),
                                      material if material in cad.library()["materials"] else "pla",
                                      artifacts.store().get(stl) if stl else None)
            calcs += est["calcs"]
            minutes = est["minutes"]
            settings["material"] = cad.material(material)["name"] if material in cad.library()["materials"] else material
            settings["estimate"] = {"method": est["method"], "grams": est["grams"], "minutes": minutes}
            kpg = mfg.processes()[proc].get("krw_per_g", {}).get(material)
            if kpg and where == "self":
                mc = mfg.material_cost(est["grams"], kpg)
                calcs.append({"fn": "calc.material_cost", "inputs": mc["inputs"], "output": mc["value"]})
                cost = {"min": mc["value"], "max": int(math.ceil(mc["value"] * 1.5)), "currency": "KRW",
                        "basis": f"재료비만 (실패·서포트 여유 1.5배). {mfg.processes()[proc]['krw_src']}"}
        if proc == "laser":
            settings["material"] = f"{cad.material(material)['name']} {geom.get('thickness_mm')} mm"
        if where != "self":
            cost = cost or {"min": None, "max": None, "currency": "KRW", "basis": "업체·공간 견적 필요 (가격을 추정하지 않음)"}
        lead = mfg.lead_days(proc, where, minutes)
        notes = list(r["notes"])
        if r["candidates"][0] != proc:
            notes.append("대안: " + ", ".join(mfg.processes()[x]["name"] for x in r["candidates"] if x != proc))
        # 검사 결과 → Issue, E6 이 고칠 수 있으면 변경 요청
        hint: dict[str, Any] = {}
        for ch in checks:
            if ch["result"] == "pass":
                continue
            sev = "error" if ch["result"] == "fail" else "warning"
            issues.append({"type": "Issue", "rule_id": ch["id"], "severity": sev, "targets": [c["id"]],
                           "message": f"{c['purpose']}: {ch['what']} {ch['value']} (통과 {ch['pass']}"
                                      f"{', 경고 ' + str(ch['warn']) if ch.get('warn') is not None else ''}) — {ch['src']}",
                           "fixes": ["E6 형상 수정"] if sev == "error" else []})
            metric = next((m["metric"] for m in mfg.processes()[proc]["checks"] if m["id"] == ch["id"]), None)
            if sev == "error" and metric in FIXABLE_BY_E6:
                hint.update(self._e6_fix(c, metric, ch))
        if hint:
            crs.append(([c["id"]], f"{c['purpose']}: {proc} 공정 검사 실패를 형상에서 고쳐 주세요", {"key": c["key"], "opt": hint}))
        elif proc != c.get("process_assumed") or (material != c.get("material") and material in cad.library()["materials"]):
            crs.append(([c["id"]], f"{c['purpose']}: 공정이 {c.get('process_assumed')}→{proc}, 재료 {c.get('material')}→{material} 로 "
                                   f"정해졌습니다. 공정 제약과 질량을 다시 반영해 주세요", {}))
        for m in missing:
            issues.append({"type": "Issue", "rule_id": "M-FILE", "severity": "warning", "targets": [c["id"]],
                           "message": f"{c['purpose']}: {m}"})
        return {"part": c["id"], "process": proc, "where": where, "material": material, "qty": int(c["qty"]),
                "settings": settings, "checks": checks, "exports": exports, "missing": missing, "limits": limits,
                "cost_est": cost, "lead_days": lead, "rule": r["rule"], "why": r["why"], "notes": notes,
                "vendor_guide": None, "assumed_equipment": r["assumed_equipment"],
                "verified": "calculated" if c.get("verified") in ("calculated", "rule") else c.get("verified", "ai_estimate")}

    def _exports(self, c: dict[str, Any], proc: str, material: str) -> tuple[list[dict[str, Any]], list[str]]:
        st = artifacts.store()
        have = {f["format"]: f for f in c.get("files", [])}
        name = c["key"].replace(":", "_")
        out, missing = [], []

        def need(fmt: str) -> None:
            if fmt in have:
                out.append(have[fmt])
            else:
                missing.append(f"{fmt.upper()} 파일 없음 — build123d 커널이 필요합니다 (pip install build123d)")

        if proc == "laser":
            if c["geometry"].get("kernel") == "plate":
                out.append(self.tool("export.dxf", lambda: st.put(cad.export_dxf(c["geometry"]), f"{name}.dxf", "dxf")))
            else:
                missing.append("DXF 없음 — 평판이 아닌 형상은 레이저 절단 파일을 만들 수 없습니다")
        elif proc in ("cnc", "sheet"):
            need("step")
            dwg = cad.render_svg(c["geometry"], c["purpose"], {"name": name, "material": cad.material(material)["name"]
                                                                if material in cad.library()["materials"] else material,
                                                                "qty": c["qty"], "general_tolerance": "ISO 2768-m",
                                                                "note": "구멍 지름은 완성 치수. 탭 구멍은 표의 나사 표기를 따름"})
            out.append(self.tool("export.drawing", lambda: st.put(dwg, f"{name}_drawing.svg", "svg")))
            if proc == "sheet":
                missing.append("판금 전개도(DXF) 없음 — 업체별 절곡 반경·K 계수로 업체가 만들거나 FreeCAD SheetMetal 필요")
        elif proc in ("fdm", "sla", "sls_mjf"):
            if "3mf" in have or "stl" in have:
                out += [have[f] for f in ("3mf", "stl") if f in have]
            else:
                missing.append("STL·3MF 파일 없음 — build123d 커널이 필요합니다 (pip install build123d). "
                               "CAD 소스(.py)는 산출물 저장소에 있습니다")
        if "py" in have:
            out.append(have["py"])
        return out, missing

    # ---------------------------------------------------------------- 보조
    @staticmethod
    def _lock_issue(c: dict[str, Any], proc: str, why: str) -> dict[str, Any]:
        return {"type": "Issue", "rule_id": "M-LOCK", "severity": "error", "targets": [c["id"]],
                "message": f"{c['purpose']}: 사용자가 정한 공정 '{proc}' — {why}. 공정 잠금을 바꿔 주세요.",
                "fixes": ["ProcessPlan.process 잠금 변경"]}

    @staticmethod
    def _e6_fix(c: dict[str, Any], metric: str, ch: dict[str, Any]) -> dict[str, Any]:
        """공정 검사 실패 → E6 템플릿 매개변수 (그 템플릿이 실제로 쓰는 것만. 안 쓰는 키는 형상을 바꾸지 못한다)."""
        params = c.get("params") or {}
        if metric == "min_wall_mm":
            if c["geometry"].get("kernel") == "open_box":  # 케이스: 벽·바닥 중 얇은 쪽
                return {k: ch["pass"] for k in ("wall", "floor") if float(params.get(k, 0)) < ch["pass"] - 1e-9}
            defaults = (cad.templates().get(c.get("template", "")) or {}).get("defaults", {})
            return {"t": ch["pass"]} if "t" in defaults else {}
        if metric == "insert_wall_mm":  # boss_extra 는 보스 지름에 더하는 값 (벽 두께 차이의 2배)
            cur = float((c.get("adjust") or {}).get("boss_extra", 0.0))
            return {"boss_extra": round(cur + 2 * (ch["pass"] - ch["value"]) + 0.2, 2)}
        return {FIXABLE_BY_E6[metric]: ch["pass"]}

    def _cr_once(self, to: str, targets: list[str], reason: str, hint: dict[str, Any]) -> None:
        live = {(c["to"], tuple(c["targets"]), c["reason"]) for c in self.graph.by_type("ChangeRequest")
                if c.get("frm") == self.code}
        if (to, tuple(targets), reason) in live:
            return
        p = self.new_patch(f"{to} 에 변경 요청")
        node = {"id": "$cr", "type": "ChangeRequest", "frm": self.code, "to": to, "targets": targets,
                "reason": reason, "state": "open"}
        if hint:
            node["hint"] = hint
        p.add_node(node)
        self.gate.submit(p)

    def _guide_text(self, gd: dict[str, Any], lk: dict[str, Any]) -> str:
        pname = mfg.processes()[gd["process"]]["name"]
        lines = [f"{pname} — {'메이커스페이스' if gd['where'] == 'makerspace' else '업체 주문'} 안내",
                 f"파일: {', '.join(sorted(gd['formats'])) or '없음'}"]
        if gd["where"] == "makerspace" and lk["makerspace"]:
            ms = lk["makerspace"]
            lines.append(f"{ms['name']}: {ms['url']} — {ms['notes']}")
        for v in lk["vendors"][:3]:
            conv = f" (변환 필요: {', '.join(f'{a}→{b}' for a, b in v['needs_conversion'].items())})" if v["needs_conversion"] else ""
            lines.append(f"- {v['name']}{'' if v['domestic'] else ' (해외)'}: {v['url']} · {v['lead']} · {v['payment']}{conv}")
        lines.append("점검표: " + " / ".join(lk["checklist"]))
        lines.append("자주 반려되는 이유: " + ", ".join(lk["rejection_reasons"]))
        return "\n".join(lines)

    # ---------------------------------------------------------------- 반영
    def _commit(self, plans, guides, issues, calcs, old_plans) -> RunResult:
        g = self.graph
        p = self.new_patch("부품별 제작 경로 판정과 공정 검사")
        p.calcs = calcs
        old_guides = {v.get("key"): v for v in g.by_type("VendorGuide")}
        gref: dict[str, str] = {}
        # 업체 조회는 묶어서 도구 호출 한 번 (안내가 많아도 12회 상한을 넘지 않게)
        looks = self.tool("vendors.lookup", lambda: {gk: mfg.vendors_for(gd["process"], sorted(gd["formats"]))
                                                     for gk, gd in guides.items()}) if guides else {}
        for i, (gk, gd) in enumerate(sorted(guides.items())):
            lk = looks[gk]
            node = {"type": "VendorGuide", "key": gk, "process": gd["process"], "where": gd["where"], "parts": gd["parts"],
                    "text": self._guide_text(gd, lk), "vendors": lk["vendors"], "makerspace": lk["makerspace"],
                    "checklist": lk["checklist"], "rejection_reasons": lk["rejection_reasons"], "verified": "rule"}
            gref[gk] = self._upsert(p, old_guides.get(gk), node, f"$vg{i}")
        for k, v in old_guides.items():
            if k not in guides and v.get("status") != "locked":
                p.remove_node(v["id"])
        seen = set()
        for i, pl in enumerate(plans):
            seen.add(pl["part"])
            if pl.get("vendor_guide"):
                pl["vendor_guide"] = gref[pl["vendor_guide"]]
            ref = self._upsert(p, old_plans.get(pl["part"]), {"type": "ProcessPlan", **pl}, f"$pp{i}")
            if ref.startswith("$") or (ref, "made_by", pl["part"]) not in g.edges:
                p.add_edge(ref, "made_by", pl["part"])
        for k, v in old_plans.items():
            if k not in seen and v.get("status") != "locked":
                p.remove_node(v["id"])
        old_iss = {(n["rule_id"], tuple(n["targets"])): n for n in g.by_type("Issue") if n.get("owner") == self.code}
        want = set()
        for j, iss in enumerate(issues):
            k = (iss["rule_id"], tuple(iss["targets"]))
            if k in want:
                continue
            want.add(k)
            self._upsert(p, old_iss.get(k), {**iss, "verified": "rule"}, f"$is{j}")
        for k, v in old_iss.items():
            if k not in want and v.get("status") != "locked":
                p.remove_node(v["id"])
        by_proc: dict[str, int] = {}
        for pl in plans:
            label = pl["process"] if pl["where"] in ("self", "vendor") or pl["process"] == "buy" else f"{pl['process']}@{pl['where']}"
            by_proc[label] = by_proc.get(label, 0) + 1
        mins = sum((pl["settings"].get("estimate") or {}).get("minutes", 0) for pl in plans)
        errors = [i for i in issues if i["severity"] == "error"]
        msg = ("경로: " + ", ".join(f"{k} {v}" for k, v in sorted(by_proc.items())) +
               (f" · 출력 예상 {mins / 60:.1f} 시간" if mins else "") + f" · 공정 검사 오류 {len(errors)}, "
               f"경고 {sum(1 for i in issues if i['severity'] == 'warning')}")
        if not p.ops:
            return self._done(errors, "바뀐 것 없음 · " + msg, [])
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        return self._done(errors, msg, [res.rev or 0])

    def _done(self, errors: list[dict[str, Any]], msg: str, revs: list[int]) -> RunResult:
        if errors:
            self._clear_stale()
            return RunResult(self.code, "needs_review", msg, revs=revs, issues=errors)
        return RunResult(self.code, "ok", msg, revs=revs)

    @staticmethod
    def _upsert(p, existing: dict[str, Any] | None, node: dict[str, Any], ref: str) -> str:
        if existing is None:
            p.add_node({"id": ref, **node})
            return ref
        if existing.get("status") == "locked":
            return existing["id"]
        locked = set(existing.get("locked_fields", []))
        changed = {k: v for k, v in node.items() if k != "type" and k not in locked and existing.get(k) != v}
        if changed:
            p.update(existing["id"], **changed)
        return existing["id"]


ENGINE = ManufacturingEngine
