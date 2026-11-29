"""E7 배치·물리 검사 — 조립 배치, 간섭, 질량과 무게중심, 분야별 물리 검사.

AI가 맡는 부분 : 물리 검사 실패 시 배치 전략 제안 문장  [HWCOPILOT_USE_AI=1 일 때. 없으면 규칙 문장]
일반 코드     : 조립 트리 풀기(layout.solve), 간섭 검사(collide.check), 질량 성질(physics.mass_props),
               도메인 팩 physics_checks (tipping, drive_torque, thrust_to_weight, buoyancy, center_of_mass,
               joint_torque, base_tipping)

쓰는 노드: Placement, Mate, Issue     연결: Placement -mates-> PartInstance/CustomPart, Mate -mates-> 양 끝
읽는 계약 필드: CustomPart.geometry·mass_g·mates_with (E6), PartInstance.mech·snapshot.specs (E3/E4)
쓰는 계약 필드: Placement(part, unit, pos, rot, box) — E5 전선 길이, E9 조립 순서가 읽음

결정 사항:
  1. 위치는 E6 이 정한 자리(site)를 따라 변환을 합성해 구한다. 그래서 E6 이 뚫은 구멍과 E7 의 위치가 같은 함수에서 나온다.
  2. 바탕을 구매한 경우(E3 가 차체·프레임을 고름)에는 E7 이 바탕 윗면에 나머지 부품을 줄지어 놓는다(배치 전략).
     바탕 안에 들어 있는 부품(구매 차체의 모터 등)과 로봇팔 관절은 근사 배치(approx)로 두고 간섭 검사에서 뺀다.
  3. 조립체의 지배적 오류는 형상이 아니라 배치다(BenchCAD 2.0: 0점 부품의 83~96%). 그래서 생성 부품과 구매 부품,
     커넥터를 꽂을 여유 공간(keepout)까지 축 정렬 상자로 모두 맞대어 본다.
  4. 결과는 통과도 Issue(info)로 남긴다 — 규칙별 통과·실패를 보여 주는 검증 보고서 (조사 보고서 결론).
  5. 고칠 엔진이 따로 있으면 ChangeRequest: 토크·추력 부족 → E3, 전용 부품 간섭 → E6.
"""
from __future__ import annotations

from typing import Any

from ..services import cad, domain, layout, physics
from ..services import frames as fr
from .base import Engine, RunResult, Task

APPROX = "approx"


def spec(part: dict[str, Any], key: str) -> Any:
    """사양 찾기: snapshot.specs → specs → spec → mech → 최상위."""
    for src in ((part.get("snapshot") or {}).get("specs"), part.get("specs"), part.get("spec"), part.get("mech"), part):
        if isinstance(src, dict) and src.get(key) is not None:
            return src[key]
    return None


def table_at(v: Any, at: float | None = None) -> float | None:
    """{"4.8": 9.4, "6.0": 11.0} 같은 표에서 at 이하 가장 큰 키의 값 (at 없으면 가장 작은 값 = 보수적)."""
    if v is None:
        return None
    if not isinstance(v, dict):
        return float(v)
    pts = sorted((float(k), float(x)) for k, x in v.items())
    if at is None:
        return min(x for _k, x in pts)
    below = [x for k, x in pts if k <= at + 1e-9]
    return below[-1] if below else pts[0][1]


class LayoutEngine(Engine):
    code = "E7"
    name = "배치·물리 검사"
    view = "mechanical"
    recomputes_all = True

    def execute(self, task: Task) -> RunResult:
        g = self.graph
        parts = {p["id"]: p for p in sorted(g.by_type("PartInstance"), key=lambda x: x["id"])}
        custom = {c["id"]: c for c in sorted(g.by_type("CustomPart"), key=lambda x: x["id"])}
        if not parts:
            return RunResult(self.code, "skipped", "부품(PartInstance)이 없습니다. E3 부품 선정이 먼저 필요합니다.")
        self.read_view()
        dom = next((a for a in g.by_type("Assumption") if a.get("key") == "domain_pack"), None)
        pack_id = dom["value"] if dom else None
        pack = domain.load_pack(pack_id) if pack_id else {}
        rules = cad.part_rules()["domains"].get(pack_id or "", cad.part_rules()["domains"]["_default"])
        role_of = {pid: p.get("role") or (g.get(p.get("block", "")) or {}).get("role") for pid, p in parts.items()}
        reqs = {r["metric"]: r for r in g.by_type("Requirement")}
        issues: list[dict[str, Any]] = []
        calcs: list[dict[str, Any]] = []
        crs: list[tuple[str, list[str], str]] = []

        # 1) 조립 트리: E6 의 자리(site)를 따라
        sol = self.tool("layout.solve", layout.solve, custom, parts)
        tf: dict[tuple[str, int], fr.Transform] = dict(sol["tf"])
        mates: dict[tuple[str, int], dict[str, Any]] = {k: {"to": v[0], "unit": v[1], "kind": v[2]["kind"],
                                                            "fastener": v[2].get("fastener"), "on": v[2].get("on"),
                                                            "note": v[2].get("note")}
                                                         for k, v in sol["parent"].items()}
        approx: set[tuple[str, int]] = set()
        gone = sorted({k[0] for k in tf if k[0] not in parts and k[0] not in custom})
        if gone:
            tf = {k: v for k, v in tf.items() if k[0] in parts or k[0] in custom}
            mates = {k: v for k, v in mates.items() if k[0] in parts or k[0] in custom}
            issues.append(self._issue("L-006", "warning", gone, f"전용 부품 자리가 없어진 부품을 가리킵니다: {', '.join(gone)} "
                                                                "(부품이 바뀌었으면 E6 이 다시 설계해야 함)", fixes=["E6 다시 실행"]))

        def box_of(pid: str) -> tuple[fr.Vec, fr.Vec] | None:
            if pid in custom:
                return layout.body_box(custom[pid]["geometry"])
            mech = (parts.get(pid) or {}).get("mech") or {}
            return fr.envelope_box(mech) if mech.get("envelope_mm") else None

        # 2) 구매한 바탕 위에 나머지를 놓는다 (배치 전략)
        carrier_custom = any(c.get("carrier") for c in custom.values())
        carrier_role = (rules.get("carrier") or {}).get("role")
        bought = next((pid for pid in parts if carrier_role and role_of[pid] == carrier_role and box_of(pid)
                       and not layout.features(parts[pid].get("mech") or {}, "ball")), None)
        bought_base = bought if not carrier_custom else None
        if not carrier_custom and bought:
            tf[(bought, 0)] = fr.IDENTITY
            lo_c, hi_c = box_of(bought)  # type: ignore[misc]
            integrated = set(rules.get("integrated_roles", []))
            under = set(cad.part_rules()["under_roles"])
            rest = [(pid, u) for pid in parts for u in range(int(parts[pid]["qty"]))
                    if (pid, u) not in tf and box_of(pid) and role_of[pid] not in integrated
                    and role_of[pid] not in set(rules.get("elsewhere_roles", [])) and role_of[pid] not in under]
            downs = [(pid, u) for pid in parts for u in range(int(parts[pid]["qty"])) if role_of[pid] in under and box_of(pid)]
            for i, (pid, u) in enumerate(downs):  # 바닥 라인을 보도록 뒤집어 차체 앞 아래 (높이는 키트 구조에 따라 조정)
                lo, hi = box_of(pid)  # type: ignore[misc]
                y = (i - (len(downs) - 1) / 2) * ((hi[1] - lo[1]) + 4.0)
                tf[(pid, u)] = (fr.rot_matrix((180, 0, 0)), (hi_c[0] - (hi[0] - lo[0]) / 2, y, 5.0 + (hi[2] - lo[2])))
                mates[(pid, u)] = {"to": bought, "unit": 0, "kind": "strap", "fastener": None,
                                   "note": "차체 앞쪽 아래, 바닥에서 약 5 mm (키트 구조에 맞춰 조정)"}
                approx.add((pid, u))
            items = []
            for pid, u in rest:
                lo, hi = layout.extent(parts[pid]["mech"], fr.IDENTITY)
                items.append({"key": f"{pid}#{u}", "dx": hi[0] - lo[0], "dy": hi[1] - lo[1], "off": ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2)})
            packed = layout.pack_rows(items, hi_c[1] - lo_c[1] - 2 * 3.0, 4.0, 3.0)
            if packed["size"][0] > hi_c[0] - lo_c[0] + 1e-6 or packed["size"][1] > hi_c[1] - lo_c[1] + 1e-6:
                issues.append(self._issue("L-005", "warning", [bought],
                                          f"구매 바탕 윗면({hi_c[0] - lo_c[0]:g}×{hi_c[1] - lo_c[1]:g} mm)에 부품이 다 들어가지 않습니다 "
                                          f"(필요 {packed['size'][0]:g}×{packed['size'][1]:g} mm). 2층 판이나 더 큰 차체가 필요합니다.",
                                          fixes=["2층 판(E6)", "더 큰 차체(E3)"]))
            for it, (pid, u) in zip(items, rest):
                x, y = packed["at"][it["key"]]
                tf[(pid, u)] = (fr.IDENTITY[0], (x - it["off"][0], y - it["off"][1], hi_c[2]))
                mates[(pid, u)] = {"to": bought, "unit": 0, "kind": "strap", "fastener": None}
            for pid in parts:  # 바탕 안에 든 부품 (근사)
                if role_of[pid] in integrated and box_of(pid):
                    lo, hi = box_of(pid)  # type: ignore[misc]
                    for u in range(int(parts[pid]["qty"])):
                        side = 1 if u % 2 == 0 else -1
                        tf[(pid, u)] = (fr.IDENTITY[0], (0.0, side * (hi_c[1] - (hi[1] - lo[1]) / 2), lo_c[2] - lo[2]))
                        mates[(pid, u)] = {"to": bought, "unit": 0, "kind": "integrated", "fastener": None}
                        approx.add((pid, u))

        # 3) 로봇팔 관절·링크 (근사 자세: 팔을 +x 로 수평으로 편 자세)
        arm = self._arm_pose(parts, custom, role_of, rules, tf, mates, approx)

        # 4) 고정 위치가 없는 부품: 뒤쪽 바닥에 늘어놓고 경고
        placed_lo = min((fr.aabb(*box_of(k[0]), t)[0][0] for k, t in tf.items() if box_of(k[0])), default=0.0)
        loose = [((pid, u), *box_of(pid)) for pid in list(parts) + list(custom) for u in range(int((parts.get(pid) or custom.get(pid))["qty"]))
                 if (pid, u) not in tf and box_of(pid)]
        for key, t in layout.place_loose(loose, placed_lo - 30.0).items():
            tf[key] = t
            approx.add(key)
            mates[key] = {"to": None, "unit": None, "kind": "loose", "fastener": None}
        if loose:
            ids = sorted({k[0][0] for k in loose})
            issues.append(self._issue("L-004", "warning", ids, f"고정할 자리가 정해지지 않은 부품: {', '.join(ids)}. "
                                                              "바탕 판에 자리가 없거나 장착 정보가 없습니다 (위치는 근사).",
                                      fixes=["E6 전용 부품에 자리 추가", "E4 mech.features 보강"]))
        no_env = sorted(pid for pid in parts if not box_of(pid))
        if no_env:
            issues.append(self._issue("L-003", "info", no_env, f"외형 치수가 없어 배치하지 못한 부품: {', '.join(no_env)} "
                                                               "(질량만 바탕 중심에 더함). E4 카탈로그 mech.envelope_mm 필요."))

        # 5) 바닥: 가장 낮은 점을 z=0 으로
        if tf:
            zs = [fr.aabb(*box_of(k[0]), t)[0][2] for k, t in tf.items() if box_of(k[0]) and k not in approx]
            zmin = min(zs) if zs else min(fr.aabb(*box_of(k[0]), t)[0][2] for k, t in tf.items() if box_of(k[0]))
            tf = {k: (t[0], (t[1][0], t[1][1], t[1][2] - zmin)) for k, t in tf.items()}

        bodies, kos, coll = [], [], []
        for (pid, u), t in sorted(tf.items()):
            b = box_of(pid)
            if not b:
                continue
            node = parts.get(pid) or custom.get(pid) or {}
            m = float(node.get("mass_g") or (node.get("mech") or {}).get("mass_g") or 0.0)
            bodies.append({"key": f"{pid}#{u}", "pid": pid, "unit": u, "box": fr.aabb(*b, t), "mass_g": m,
                           "skip": (pid, u) in approx})
            # 간섭은 실제 몸체로 본다: 전용 부품은 바닥·벽·기둥 상자들 (속이 빈 케이스의 경계 상자는 안의 부품과 '겹쳐' 보임)
            subs = self._sub_boxes(custom[pid]["geometry"]) if pid in custom else [b]
            for lo_s, hi_s in subs:
                coll.append({"key": f"{pid}#{u}", "box": fr.aabb(lo_s, hi_s, t), "skip": (pid, u) in approx})
            if pid in parts and (pid, u) not in approx:
                m = mates.get((pid, u)) or {}
                # 얹혀 있는 바탕은 뺀다: 바탕 면에 닿은 커넥터 상자는 늘 그 면을 스친다 (전용 바탕은 E6 이 케이블 구멍도 냄)
                parent = f"{m['to']}#{m['unit']}" if m.get("to") else None
                for cid, kb in layout.connector_boxes(parts[pid].get("mech") or {}, t):
                    kos.append({"key": f"{pid}#{u}", "box": kb, "label": cid, "parent": parent})

        # 6) 간섭·여유
        for c in self.tool("collide.check", layout.collide, coll, kos):
            a, b = c["a"].split("#")[0], c["b"].split("#")[0]
            if c["kind"] == "collision":
                issues.append(self._issue("L-001", "error", sorted({a, b}),
                                          f"간섭: {c['a']} 와 {c['b']} 가 {c['depth_mm']} mm 겹칩니다 ({c['volume_mm3']} mm³).",
                                          fixes=["전용 부품 자리 조정 (E6)"]))
                if a in custom or b in custom:
                    crs.append(("E6", sorted({a, b} & set(custom)), f"간섭 {c['a']}↔{c['b']} {c['depth_mm']} mm"))
            else:
                issues.append(self._issue("L-002", "warning", sorted({a, b}),
                                          f"커넥터 여유 부족: {c['a']} 의 {c['label']} 를 꽂을 자리에 {c['b']} 가 {c['depth_mm']} mm 들어옵니다."))

        # 7) 질량 성질
        extra = [{"mass_g": float((parts[pid].get("mech") or {}).get("mass_g") or 0.0) * int(parts[pid]["qty"]),
                  "box": self._carrier_top(bodies)} for pid in no_env]
        mp = self.tool("physics.mass_props", physics.mass_props, bodies + [e for e in extra if e["mass_g"]])
        tm = physics.total_mass([b["mass_g"] for b in bodies] + [e["mass_g"] for e in extra])
        calcs.append({"fn": "calc.total_mass", "inputs": tm["inputs"], "output": tm["value"]})
        issues.append(self._issue("P-000", "info", [], f"총 질량 {mp['mass_g']} g, 무게중심 {mp['com_mm']} mm (근사: 부품을 외형 상자로 봄)",
                                  data={"mass_g": mp["mass_g"], "com_mm": mp["com_mm"], "bbox": mp["bbox"]}))
        r = reqs.get("mass")
        if r and isinstance(r.get("target"), (int, float)) and mp["mass_g"]:
            lim = (r["target"] + (r.get("tolerance") or 0)) * 1000
            if mp["mass_g"] > lim:
                issues.append(self._issue("P-MASS", "warning", [r["id"]], f"설계 질량 {mp['mass_g']} g 이 요구사항 "
                                          f"{r['target']}±{r.get('tolerance') or 0} kg 을 넘습니다."))

        # 8) 분야별 물리 검사 (도메인 팩)
        ctx = {"parts": parts, "custom": custom, "role_of": role_of, "reqs": reqs, "bodies": bodies, "mp": mp,
               "tf": tf, "arm": arm, "issues": issues, "calcs": calcs, "crs": crs, "approx": approx,
               "bought_base": bought_base}
        for check in pack.get("physics_checks", []):
            fn = getattr(self, f"_p_{check}", None)
            if fn:
                fn(ctx)
        return self._commit(parts, custom, tf, mates, approx, bodies, issues, calcs, crs)

    # ---------------------------------------------------------------- 보조
    @staticmethod
    def _sub_boxes(geom: dict[str, Any]) -> list[tuple[list[float], list[float]]]:
        out = [(b["min"], b["max"]) for b in geom.get("bodies", [])]
        for c in geom.get("cyls", []):  # 기둥·보스: 축 방향 z 원통을 감싸는 상자
            x, y, z = c["pos"]
            r = c["dia_mm"] / 2
            out.append(([x - r, y - r, z], [x + r, y + r, z + c["h"]]))
        return out or [(geom["bbox_min"], geom["bbox_max"])]

    @staticmethod
    def _carrier_top(bodies: list[dict[str, Any]]) -> tuple[list[float], list[float]]:
        if not bodies:
            return [0, 0, 0], [0, 0, 0]
        hi = max(b["box"][1][2] for b in bodies)
        return [0.0, 0.0, hi], [0.0, 0.0, hi]

    @staticmethod
    def _issue(rule_id: str, severity: str, targets: list[str], message: str, **extra: Any) -> dict[str, Any]:
        return {"type": "Issue", "rule_id": rule_id, "severity": severity, "targets": targets, "message": message, **extra}

    def _arm_pose(self, parts, custom, role_of, rules, tf, mates, approx) -> dict[str, Any] | None:
        links = rules.get("links")
        if not links:
            return None
        servos = [(pid, u) for pid in parts if role_of[pid] == links["role"] for u in range(int(parts[pid]["qty"]))]
        bar = next((c for c in custom.values() if c["template"] == links["template"]), None)
        base = next((c for c in custom.values() if c.get("carrier")), None)
        if not servos or bar is None:
            return None
        pitch = bar["params"]["pitch"]
        top = (base["geometry"]["bbox_max"][2] if base else 0.0)
        env = (parts[servos[0][0]].get("mech") or {}).get("envelope_mm") or [40, 20, 40]
        z_arm = top + env[2] + bar["params"]["t"]
        for i, key in enumerate(servos):
            x = 0.0 if i == 0 else (i - 1) * pitch
            z = top if i == 0 else z_arm - env[2] / 2
            tf[key] = (fr.IDENTITY[0], (x, 0.0, z))
            mates[key] = {"to": base["id"] if base else None, "unit": 0, "kind": "joint", "fastener": None}
            approx.add(key)
        for u in range(int(bar["qty"])):
            lo, hi = layout.body_box(bar["geometry"])
            tf[(bar["id"], u)] = (fr.IDENTITY[0], (u * pitch + pitch / 2 - (lo[0] + hi[0]) / 2, 0.0, z_arm))
            sv = servos[min(u + 1, len(servos) - 1)]
            mates[(bar["id"], u)] = {"to": sv[0], "unit": sv[1], "kind": "joint", "fastener": None}
            approx.add((bar["id"], u))
        return {"servos": servos, "bar": bar, "pitch": pitch, "z_arm": z_arm}

    def _cr_once(self, to: str, targets: list[str], reason: str) -> None:
        """같은 대상에 대한 요청은 한 번만 (처리됐어도 다시 보내지 않는다 — 고쳐지지 않으면 Issue 로 남아 있음)."""
        sent = {(c["to"], tuple(c["targets"])) for c in self.graph.by_type("ChangeRequest") if c.get("frm") == self.code}
        if (to, tuple(targets)) not in sent:
            self.change_request(to, targets, reason)

    # ---------------------------------------------------------------- 물리 검사들 (이름 = 도메인 팩 physics_checks)
    def _p_tipping(self, c: dict[str, Any]) -> None:
        P = physics.params()
        tol = P["ground_contact_tol_mm"]
        pts = []
        real = [b for b in c["bodies"] if not b["skip"]]
        for b in real:
            lo, hi = b["box"]
            if lo[2] > tol:
                continue
            mech = (c["parts"].get(b["pid"]) or {}).get("mech") or {}
            if layout.features(mech, "bore"):   # 바퀴: 바닥에 닿는 선
                pts += [((lo[0] + hi[0]) / 2, lo[1]), ((lo[0] + hi[0]) / 2, hi[1])]
            elif layout.features(mech, "ball"):  # 볼 캐스터: 한 점
                pts.append(((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2))
            else:
                pts += [(lo[0], lo[1]), (lo[0], hi[1]), (hi[0], lo[1]), (hi[0], hi[1])]
        com = physics.mass_props(real)["com_mm"]   # 근사 배치 부품은 위치가 불확실해 뺀다
        req = c["reqs"].get("incline")
        need = float(req["target"]) if req and isinstance(req.get("target"), (int, float)) else 0.0
        need += P["tipping"]["margin_deg"]
        if not pts:
            c["issues"].append(self._issue("P-TIP", "info", [], "바닥에 닿는 부품 위치가 정해지지 않아 전도 검사를 건너뜁니다 (근사 배치뿐)."))
            return
        poly = physics.hull(pts)
        if len(poly) < 3 or com is None:
            c["issues"].append(self._issue("P-TIP", "error", [], "바닥 지지점이 한 줄 위에 있습니다 (바퀴 2개뿐). "
                                           "볼 캐스터나 보조 바퀴가 필요합니다.", fixes=["볼 캐스터 추가 (E3)"]))
            return
        d = physics.edge_distance(poly, com[:2])
        t = physics.tipping_angle(d, com[2])
        c["calcs"].append({"fn": "calc.tipping_angle", "inputs": t["inputs"], "output": t["value"]})
        ok = t["value"] >= need
        tip = "" if ok else self._advice(c, "넘어짐")
        c["issues"].append(self._issue("P-TIP", "info" if ok else "error", [],
                                       f"전도각 {t['value']}° (필요 {need:g}° = 경사 요구 + 여유 {P['tipping']['margin_deg']:g}°) — "
                                       f"{'통과' if ok else '실패'}{tip}", data={"angle_deg": t["value"], "need_deg": need,
                                                                              "support": poly}, calc=t))

    def _p_drive_torque(self, c: dict[str, Any]) -> None:
        P = physics.params()["drive_torque"]
        motors = [p for pid, p in c["parts"].items() if c["role_of"][pid] == "drive_motor" and spec(p, "stall_torque_kgcm")]
        if not motors:
            c["issues"].append(self._issue("P-TRQ", "info", [], "구동 모터 토크 사양이 없어 토크 검사를 건너뜁니다 (E3/E4 snapshot.specs.stall_torque_kgcm)."))
            return
        wheel = next((p for p in c["parts"].values() if layout.features(p.get("mech") or {}, "bore")), None)
        dia = (wheel["mech"]["envelope_mm"][2] if wheel else None) or spec(motors[0], "wheel_dia_mm") or 65.0
        n = sum(int(m["qty"]) for m in motors)
        req = c["reqs"].get("incline")
        inc = float(req["target"]) if req and isinstance(req.get("target"), (int, float)) else 0.0
        t = physics.wheel_torque(round(c["mp"]["mass_g"] / 1000, 4), dia / 2, inc, P["crr"], P["accel_mps2"], n, physics.params()["g"])
        c["calcs"].append({"fn": "calc.wheel_torque", "inputs": t["inputs"], "output": t["value"]})
        usable = min(float(table_at(spec(m, "stall_torque_kgcm"))) for m in motors) * P["usable_fraction_of_stall"]
        ok = t["value"] <= usable
        msg = (f"바퀴당 필요 토크 {t['value']} kgf·cm (경사 {inc:g}°, 가속 {P['accel_mps2']} m/s², 바퀴 Ø{dia:g} mm{'' if wheel else ' 추정'}) "
               f"/ 쓸 수 있는 토크 {usable:g} kgf·cm (정지 토크의 {P['usable_fraction_of_stall']:.0%}) — {'통과' if ok else '부족'}")
        ids = [m["id"] for m in motors]
        c["issues"].append(self._issue("P-TRQ", "info" if ok else "error", ids, msg, calc=t))
        if not ok:
            self._cr_once("E3", ids, f"구동 토크 부족: 필요 {t['value']} kgf·cm > 사용 가능 {usable:g} kgf·cm. 기어비가 큰 모터가 필요합니다.")

    def _p_thrust_to_weight(self, c: dict[str, Any]) -> None:
        cells = next((spec(p, "cells") for pid, p in c["parts"].items() if c["role_of"][pid] == "power_source"), None)
        total, ids = 0.0, []
        for pid, p in c["parts"].items():
            g = table_at(spec(p, "thrust_g"), cells)
            if g is None and spec(p, "thrust_kgf") is not None:
                g = table_at(spec(p, "thrust_kgf"), cells) * 1000
            if g:
                total += g * int(p["qty"])
                ids.append(pid)
        if not ids:
            c["issues"].append(self._issue("P-TW", "info", [], "추력 사양이 없어 추력 대 중량비 검사를 건너뜁니다."))
            return
        if not c["mp"]["mass_g"]:
            c["issues"].append(self._issue("P-TW", "info", ids, "질량 정보가 없어 추력 대 중량비를 계산하지 못했습니다."))
            return
        t = physics.thrust_to_weight(round(total, 1), c["mp"]["mass_g"])
        c["calcs"].append({"fn": "calc.thrust_to_weight", "inputs": t["inputs"], "output": t["value"]})
        req = c["reqs"].get("thrust_to_weight")
        need = float(req["target"]) if req and isinstance(req.get("target"), (int, float)) else physics.params()["thrust_to_weight"]["default_target"]
        ok = t["value"] >= need
        c["issues"].append(self._issue("P-TW", "info" if ok else "error", ids,
                                       f"추력 대 중량비 {t['value']} (필요 {need:g}, 셀 {cells or '?'}S 기준) — {'통과' if ok else '부족'}", calc=t))
        if not ok:
            self._cr_once("E3", ids, f"추력 부족: 추력/중량 {t['value']} < {need:g}. 더 큰 모터·프로펠러나 가벼운 구성이 필요합니다.")

    def _p_buoyancy(self, c: dict[str, Any]) -> None:
        vol = sum(float(spec(p, "displacement_cm3") or 0) * int(p["qty"]) for p in c["parts"].values())
        if not vol:
            c["issues"].append(self._issue("P-BUOY", "info", [], "배수량(displacement_cm3) 정보가 있는 부품이 없어 부력 검사를 건너뜁니다. "
                                                                 "수밀 하우징 부품이 정해지면 다시 계산합니다."))
            return
        rho = physics.params()["buoyancy"]["rho_water_g_cm3"]
        t = physics.buoyancy_margin(vol, c["mp"]["mass_g"], rho)
        c["calcs"].append({"fn": "calc.buoyancy_margin", "inputs": t["inputs"], "output": t["value"]})
        req = c["reqs"].get("buoyancy_margin")
        tgt, tol = (float(req["target"]), float(req.get("tolerance") or 0)) if req else (3.0, 2.0)
        ok = abs(t["value"] - tgt) <= tol
        c["issues"].append(self._issue("P-BUOY", "info" if ok else "warning", [],
                                       f"잔여 부력 {t['value']} % (목표 {tgt:g}±{tol:g} %) — {'통과' if ok else '조정 필요 (추·부력재)'}", calc=t))

    def _p_center_of_mass(self, c: dict[str, Any]) -> None:
        props = [b for b in c["bodies"] if c["role_of"].get(b["pid"]) in ("bldc_motor", "thruster") and not b["skip"]]
        base = next((b for b in c["bodies"] if b["pid"] == c.get("bought_base")), None)
        has_props = any(r in ("bldc_motor", "thruster") for r in c["role_of"].values())
        note = ""
        if props:
            cx = sum((b["box"][0][0] + b["box"][1][0]) / 2 for b in props) / len(props)
            cy = sum((b["box"][0][1] + b["box"][1][1]) / 2 for b in props) / len(props)
        elif base and has_props:  # 추진기가 구매 프레임 팔 끝에 붙음(위치 근사·외형 없음): 대칭 프레임으로 보고 프레임 중심
            cx, cy = ((base["box"][0][i] + base["box"][1][i]) / 2 for i in range(2))
            note = " (근사: 대칭 프레임으로 보고 추력 중심 = 프레임 중심)"
        else:
            cx = cy = None
        if cx is None or c["mp"]["com_mm"] is None:
            c["issues"].append(self._issue("P-COM", "info", [], "추진기 위치가 정해지지 않아 무게중심 검사를 건너뜁니다 (프레임·하우징 선정 후)."))
            return
        com = c["mp"]["com_mm"]
        lo, hi = c["mp"]["bbox"]
        span = max(hi[0] - lo[0], hi[1] - lo[1])
        off = ((com[0] - cx) ** 2 + (com[1] - cy) ** 2) ** 0.5
        lim = physics.params()["center_of_mass"]["max_offset_ratio"] * span
        ok = off <= lim
        c["issues"].append(self._issue("P-COM", "info" if ok else "warning", [],
                                       f"무게중심이 추력 중심에서 {off:.1f} mm 떨어짐 (허용 {lim:.1f} mm) — {'통과' if ok else '배터리 위치 조정'}{note}"))

    def _p_joint_torque(self, c: dict[str, Any]) -> None:
        arm = c["arm"]
        if not arm:
            c["issues"].append(self._issue("P-JNT", "info", [], "팔 링크·서보 배치가 없어 관절 토크 검사를 건너뜁니다."))
            return
        servos, bar, pitch = arm["servos"], arm["bar"], arm["pitch"]
        sp = next((s for s in self.graph.by_type("PartSpec") if (s.get("derived") or {}).get("servo_rail_v")), None)
        volt = (sp or {}).get("derived", {}).get("servo_rail_v")
        part = c["parts"][servos[0][0]]
        stall = table_at(spec(part, "torque_kgcm") or spec(part, "stall_torque_kgcm"), volt)
        if stall is None:
            c["issues"].append(self._issue("P-JNT", "info", [servos[0][0]], "서보 토크 사양이 없어 관절 토크 검사를 건너뜁니다."))
            return
        n_links = int(bar["qty"])
        reach = n_links * pitch
        s_mass = float((part.get("mech") or {}).get("mass_g") or 0)
        items = [(float(bar["mass_g"]), (k + 0.5) * pitch) for k in range(n_links)]
        items += [(s_mass, k * pitch) for k in range(1, n_links)]          # 어깨 너머 관절 서보
        arm_mass = sum(m for m, _ in items)
        arm_com = sum(m * d for m, d in items) / arm_mass if arm_mass else 0.0
        req = c["reqs"].get("payload")
        payload = float(req["target"]) * 1000 if req and isinstance(req.get("target"), (int, float)) else 0.0
        t = physics.joint_torque(payload, round(reach, 2), round(arm_mass, 2), round(arm_com, 2))
        c["calcs"].append({"fn": "calc.joint_torque", "inputs": t["inputs"], "output": t["value"]})
        usable = stall * physics.params()["joint_torque"]["usable_fraction_of_stall"]
        ok = t["value"] <= usable
        c["issues"].append(self._issue("P-JNT", "info" if ok else "error", [servos[0][0]],
                                       f"어깨 관절 필요 토크 {t['value']} kgf·cm (짐 {payload:g} g, 반경 {reach:g} mm, 팔 질량 {arm_mass:g} g) "
                                       f"/ 사용 가능 {usable:g} kgf·cm (정지 토크 {stall:g}{f' @ {volt} V' if volt else ''}의 "
                                       f"{physics.params()['joint_torque']['usable_fraction_of_stall']:.0%}) — {'통과' if ok else '부족'} "
                                       f"(팔 기구는 근사 모델)", calc=t))
        if not ok:
            self._cr_once("E3", [servos[0][0]], f"어깨 관절 토크 부족: 필요 {t['value']} > 사용 가능 {usable:g} kgf·cm. "
                                                 "더 센 서보, 짧은 팔, 가벼운 짐 중 하나가 필요합니다.")

    def _p_base_tipping(self, c: dict[str, Any]) -> None:
        base = next((cp for cp in c["custom"].values() if cp.get("carrier")), None)
        arm = c["arm"]
        if base is None or not arm or (base["id"], 0) not in c["tf"]:
            return
        lo, hi = fr.aabb(*layout.body_box(base["geometry"]), c["tf"][(base["id"], 0)])
        req = c["reqs"].get("payload")
        payload = float(req["target"]) * 1000 if req and isinstance(req.get("target"), (int, float)) else 0.0
        mp = c["mp"]
        reach = int(arm["bar"]["qty"]) * arm["pitch"]
        m = mp["mass_g"] + payload
        if m <= 0 or mp["com_mm"] is None:
            return
        cx = (mp["com_mm"][0] * mp["mass_g"] + reach * payload) / m
        poly = physics.hull([(lo[0], lo[1]), (lo[0], hi[1]), (hi[0], lo[1]), (hi[0], hi[1])])
        d = physics.edge_distance(poly, (cx, mp["com_mm"][1]))
        need = physics.params()["base_tipping"]["margin_mm"]
        ok = d >= need
        c["issues"].append(self._issue("P-BASE", "info" if ok else "error", [base["id"]],
                                       f"팔을 편 자세(짐 포함) 무게중심이 베이스 가장자리 안쪽 {d:g} mm (필요 {need:g} mm) — "
                                       f"{'통과' if ok else '넘어짐: 베이스를 넓히거나 고정'}",
                                       fixes=[] if ok else ["베이스 판을 책상에 고정", "베이스 판 넓히기 (E6)"]))
        if not ok:
            self._cr_once("E6", [base["id"]], f"로봇팔 베이스가 좁아 팔을 펴면 넘어집니다 (여유 {d:g} mm).")

    def _advice(self, c: dict[str, Any], what: str) -> str:
        heavy = max((b for b in c["bodies"] if not b["skip"]), key=lambda b: b["mass_g"], default=None)
        if self.llm.available():
            pass  # 배치 전략 문장은 규칙 문장으로 충분해 AI 호출을 아낀다 (도구 호출 12회 상한)
        if heavy is None:
            return ""
        return f". 가장 무거운 부품({heavy['pid']}, {heavy['mass_g']:g} g)을 낮고 지지 다각형 가운데로 옮기세요"

    # ---------------------------------------------------------------- 반영
    def _commit(self, parts, custom, tf, mates, approx, bodies, issues, calcs, crs) -> RunResult:
        g = self.graph
        for to, targets, reason in crs:
            self._cr_once(to, targets, reason)
        level = "calculated"
        if any(n.get("verified") in ("ai_estimate", "unverified") for n in list(parts.values()) + list(custom.values())):
            level = "ai_estimate"
        p = self.new_patch("조립 배치·간섭·물리 검사")
        p.calcs = calcs
        old_plc = {n.get("key"): n for n in g.by_type("Placement")}
        old_mat = {n.get("key"): n for n in g.by_type("Mate")}
        old_iss = {(n["rule_id"], tuple(n["targets"])): n for n in g.by_type("Issue") if n.get("owner") == self.code}
        box = {b["key"]: b["box"] for b in bodies}
        want_plc, want_mat, want_iss = set(), set(), set()
        for i, ((pid, u), t) in enumerate(sorted(tf.items())):
            key = f"{pid}#{u}"
            want_plc.add(key)
            m = mates.get((pid, u), {})
            node = {"type": "Placement", "key": key, "part": pid, "unit": u, "pos": fr.rnd(t[1]), "rot": fr.euler_of(t[0]),
                    "box": [fr.rnd(x) for x in box[key]] if key in box else None,
                    "mate": {k: m.get(k) for k in ("to", "unit", "kind")} if m else None,
                    "approx": (pid, u) in approx, "verified": "ai_estimate" if (pid, u) in approx else level}
            ref = self._upsert(p, old_plc.get(key), node, f"$pl{i}")
            if ref and (ref.startswith("$") or (ref, "mates", pid) not in g.edges):
                p.add_edge(ref, "mates", pid)
            if m.get("to"):
                mk = f"{pid}#{u}->{m['to']}#{m['unit']}"
                want_mat.add(mk)
                mnode = {"type": "Mate", "key": mk, "a": pid, "a_unit": u, "b": m["to"], "b_unit": m["unit"], "kind": m["kind"],
                         "fastener": m.get("fastener"), "on": m.get("on"), "note": m.get("note"), "verified": level}
                mref = self._upsert(p, old_mat.get(mk), mnode, f"$mt{i}")
                if mref and mref.startswith("$"):
                    p.add_edge(mref, "mates", pid)
                    if m["to"] in g.nodes:
                        p.add_edge(mref, "mates", m["to"])
        for j, iss in enumerate(issues):
            k = (iss["rule_id"], tuple(iss["targets"]))
            if k in want_iss:
                continue
            want_iss.add(k)
            self._upsert(p, old_iss.get(k), {**iss, "verified": "rule" if iss["rule_id"].startswith("L") else level}, f"$is{j}")
        for coll, want in ((old_plc, want_plc), (old_mat, want_mat)):
            for k, n in coll.items():
                if k not in want and n.get("status") != "locked":
                    p.remove_node(n["id"])
        for k, n in old_iss.items():
            if k not in want_iss and n.get("status") != "locked":
                p.remove_node(n["id"])
        errors = [i for i in issues if i["severity"] == "error"]
        summary = next(i for i in issues if i["rule_id"] == "P-000")["message"]
        msg = (f"배치 {len(tf)}개 (근사 {len(approx)}) · {summary} · 오류 {len(errors)} · "
               f"경고 {sum(1 for i in issues if i['severity'] == 'warning')}")
        if errors:
            msg += " · " + "; ".join(e["message"][:80] for e in errors[:3])
        if not p.ops:
            return self._done(errors, "바뀐 것 없음 · " + msg, [])
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", "관문 반려:\n" + res.errors_text(), issues=res.issues)
        return self._done(errors, msg, [res.rev or 0])

    def _done(self, errors: list[dict[str, Any]], msg: str, revs: list[int]) -> RunResult:
        """검사는 끝까지 했고 결과가 그래프에 있다. 설계 오류가 있으면 '확인 필요'지만 내 노드는 최신이다."""
        if errors:
            self._clear_stale()
            return RunResult(self.code, "needs_review", msg, revs=revs, issues=errors)
        return RunResult(self.code, "ok", msg, revs=revs)

    @staticmethod
    def _upsert(p, existing: dict[str, Any] | None, node: dict[str, Any], ref: str) -> str | None:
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


ENGINE = LayoutEngine
