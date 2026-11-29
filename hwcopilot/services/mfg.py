"""제작 경로 서비스 — mfg.route / mfg.check / slicer.estimate / vendors.lookup (E8 이 쓰고, E6 이 공정 제약을 미리 적용할 때 씀).

같은 입력 → 같은 출력. 공정 지식(규칙 순서, 공정별 한계 수치, 업체 목록)은 data/mfg/*.json 데이터다.
비용은 견적이 아니라 범위로만 보여 주고, 실제 가격은 업체 견적으로 넘긴다 (조사 보고서).
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engines.e13_verify import register_calc
from . import cad

DATA = Path(__file__).resolve().parent.parent / "data" / "mfg"


@lru_cache(maxsize=None)
def _load(name: str) -> dict[str, Any]:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def processes() -> dict[str, Any]:
    return _load("processes")["processes"]


def route_rules() -> dict[str, Any]:
    return _load("route")


def vendor_data() -> dict[str, Any]:
    return _load("vendors")


# ---------------------------------------------------------------- 사용자 장비
def equipment(profile: dict[str, Any]) -> tuple[set[str], bool]:
    """프로필 답변(equipment)에서 장비 집합. 답이 없으면 기본값(FDM)을 가정하고 assumed=True."""
    ans = (profile.get("answers") or {}).get("equipment")
    if ans in (None, "", []):
        return set(_load("processes")["equipment_default"]), True
    text = " ".join(ans) if isinstance(ans, list) else str(ans)
    text = text.lower()
    words = _load("processes")["equipment_words"]
    return {p for p, ws in words.items() if any(w in text for w in ws)}, False


def bed_for(process: str, profile: dict[str, Any], where: str = "self") -> list[float] | None:
    """직접 만들면 사용자 장비 베드, 메이크올 공간이면 공정 기본 베드, 외주면 제한 없음(업체 장비가 큼, 견적에서 확인)."""
    if where == "vendor":
        return None
    user = (profile.get("answers") or {}).get(f"{process}_bed_mm")
    if where == "self" and isinstance(user, list) and len(user) == 3:
        return [float(x) for x in user]
    return processes().get(process, {}).get("bed_mm_default")


# ---------------------------------------------------------------- 형상 지표
def _stock_ok(geom: dict[str, Any], material: str | None) -> bool:
    t = geom.get("thickness_mm")
    if not geom.get("flat") or t is None:
        return False
    sheets = processes()["laser"]["sheet_mm"]
    pool = sheets.get(material, []) if material in sheets else [s for v in sheets.values() for s in v]
    return any(abs(t - s) < 1e-6 for s in pool)


def fits(bbox: list[float], bed: list[float] | None) -> bool:
    """출력·절단 자세(z 위) 그대로 베드에 들어가는가 (z 축 90° 돌림만 허용). cad.fits_bed 와 같은 판정."""
    return cad.fits_bed(bbox, bed)


def metrics(geom: dict[str, Any], material: str | None = None, bed: list[float] | None = None) -> dict[str, Any]:
    holes = geom.get("holes", [])
    t = geom.get("thickness_mm")
    hole_of = {h["id"]: h for h in holes}
    insert_walls = [(c["dia_mm"] - hole_of[c["id"]]["dia_mm"]) / 2 for c in geom.get("cyls", []) if c["id"] in hole_of]
    threads = [cad.fastener(h["thread"])["nominal"] for h in holes if h.get("thread")]
    m = {
        "min_wall_mm": geom["min_wall_mm"],
        "min_hole_mm": min((h["dia_mm"] for h in holes), default=None),
        "overhang_deg": geom.get("overhang_deg", 0),
        "max_bridge_mm": geom.get("max_bridge_mm", 0),
        "insert_wall_mm": min(insert_walls) if insert_walls else None,
        "hole_over_t": round(min(h["dia_mm"] for h in holes) / t, 3) if holes and t else None,
        "ligament_over_t": round(geom["min_ligament_mm"] / t, 3) if t and geom.get("min_ligament_mm") is not None else None,
        "sheet_stock": 1 if _stock_ok(geom, material) else 0,
        "hole_depth_ratio": round(max((h["depth_mm"] / h["dia_mm"] for h in holes), default=0), 3),
        "min_thread_mm": min(threads) if threads else None,
        "fits_bed": 1 if fits(geom["bbox_mm"], bed) else 0,
    }
    return m


# ---------------------------------------------------------------- 공정 판정 (mfg.route)
def _matches(cond: dict[str, Any], geom: dict[str, Any], req: dict[str, Any], material: str | None) -> bool:
    for k, v in cond.items():
        if k == "bar_min_len_mm" and not (geom.get("bar") and max(geom["bbox_mm"]) >= v):
            return False
        if k == "metal" and not (req.get("metal") or (material and cad.library()["materials"].get(material, {}).get("family") == "metal")):
            return False
        if k == "tol_below_mm" and not (req.get("tol_mm") is not None and req["tol_mm"] < v):
            return False
        if k == "flat" and not (geom.get("flat") and _stock_ok(geom, None)):
            return False
        if k == "min_feature_below_mm":
            feat = min([geom["min_wall_mm"]] + [h["dia_mm"] for h in geom.get("holes", [])])
            if not feat < v:
                return False
    return True


def route(geom: dict[str, Any], qty: int, profile: dict[str, Any], req: dict[str, Any] | None = None,
          locked_process: str | None = None) -> dict[str, Any]:
    """공정 후보를 규칙 순서대로 모으고, 직접 만들 수 있는 첫 공정을 고른다."""
    req = req or {}
    rr = route_rules()
    eq, assumed = equipment(profile)
    cands = []
    for rule in rr["rules"]:
        if _matches(rule["if"], geom, req, req.get("material")):
            cands.append({"process": rule["process"], "rule": rule["id"], "why": rule["why"]})
    procs = processes()
    lock_invalid = None
    if locked_process and locked_process not in procs:
        lock_invalid, locked_process = locked_process, None
    if locked_process:
        cands = [{"process": locked_process, "rule": "USER", "why": "사용자가 정한 공정입니다."}] + cands
    makers = set(vendor_data()["makerspace"]["processes"])

    def where(proc: str) -> str:
        if proc in rr["outsourced_only"]:
            return "vendor"
        need = procs.get(proc, {}).get("where_equipment")
        if need and need in eq and (proc != "fdm" or fits(geom["bbox_mm"], bed_for("fdm", profile))):
            return "self"
        return "makerspace" if proc in makers and fits(geom["bbox_mm"], procs[proc].get("bed_mm_default")) else "vendor"

    # 사용자가 정한 공정과 꼭 지켜야 하는 조건(금속, 엄격한 공차)은 장비 사정으로 바꾸지 않는다
    hard = {r["id"] for r in rr["rules"] if r.get("hard")} | {"USER"}
    chosen = next((c for c in cands if c["rule"] in hard), None) or         next((c for c in cands if where(c["process"]) == "self"), cands[0])
    proc = chosen["process"]
    notes = []
    if assumed:
        notes.append(_load("processes")["equipment_default_note"])
    if chosen is not cands[0]:
        notes.append(f"규칙상 1순위는 {procs[cands[0]['process']]['name']}이지만 보유 장비로 만들 수 있는 "
                     f"{procs[proc]['name']}을(를) 골랐습니다.")
    if proc in ("fdm", "sla") and qty > rr["print_first_max_qty"]:
        notes.append(f"수량 {qty}개는 프린트 우선 문턱({rr['print_first_max_qty']}개)을 넘습니다. 레이저·사출 등 다른 공정을 검토하세요.")
    return {"process": proc, "where": where(proc), "material": rr["material_for"].get(proc), "rule": chosen["rule"],
            "why": chosen["why"], "notes": notes, "candidates": [c["process"] for c in cands],
            "assumed_equipment": assumed, "lock_invalid": lock_invalid}


def limits_for(process: str, profile: dict[str, Any], thickness: float | None = None,
               where: str = "self") -> dict[str, Any]:
    """E6 이 형상을 만들 때 미리 지킬 하한값 (실패 기준). E8 의 ProcessPlan.limits 로도 그래프에 실린다."""
    p = processes().get(process, {})
    lim: dict[str, Any] = {"process": process, "tol_mm": p.get("tol_mm")}

    def hard(metric: str) -> float | None:
        c = next((c for c in p.get("checks", []) if c["metric"] == metric), None)
        return None if c is None else c.get("warn", c["pass"])

    if process == "laser":
        t = thickness or 3.0
        lim.update({"min_hole_mm": round(hard("hole_over_t") * t, 3), "min_ligament_mm": round(hard("ligament_over_t") * t, 3),
                    "sheet_mm": processes()["laser"]["sheet_mm"]})
    else:
        if hard("min_wall_mm") is not None:
            lim["min_wall_mm"] = hard("min_wall_mm")
            lim["min_ligament_mm"] = hard("min_wall_mm")
        if hard("min_hole_mm") is not None:
            lim["min_hole_mm"] = hard("min_hole_mm")
    bed = bed_for(process, profile, where)
    if bed and len(bed) == 3:
        lim["bed_mm"] = bed
    lim["where"] = where
    return lim


# ---------------------------------------------------------------- 공정별 검사 (mfg.check)
def check(geom: dict[str, Any], process: str, material: str | None, profile: dict[str, Any],
          where: str = "self") -> list[dict[str, Any]]:
    p = processes().get(process, {})
    met = metrics(geom, material, bed_for(process, profile, where))
    if where == "vendor":
        met.pop("fits_bed", None)  # 외주 장비 크기는 견적에서 확인
    out = []
    for c in p.get("checks", []):
        v = met.get(c["metric"])
        if v is None:
            continue
        if c["side"] == "min":
            res = "pass" if v >= c["pass"] - 1e-9 else ("warn" if v >= c.get("warn", c["pass"]) - 1e-9 else "fail")
        else:
            res = "pass" if v <= c["pass"] + 1e-9 else ("warn" if v <= c.get("warn", c["pass"]) + 1e-9 else "fail")
        out.append({"id": c["id"], "what": c["what"], "value": v, "pass": c["pass"], "warn": c.get("warn"),
                    "result": res, "src": c["src"]})
    return out


# ---------------------------------------------------------------- 슬라이서 추정 (slicer.estimate)
def fdm_minutes(volume_mm3: float, fill_ratio: float, flow_mm3_s: float, heatup_min: float) -> dict[str, Any]:
    v = round(volume_mm3 * fill_ratio / flow_mm3_s / 60 + heatup_min, 1)
    return {"value": v, "unit": "min", "formula": "volume*fill/flow/60 + heatup",
            "inputs": {"volume_mm3": volume_mm3, "fill_ratio": fill_ratio, "flow_mm3_s": flow_mm3_s, "heatup_min": heatup_min}}


def material_cost(grams: float, krw_per_g: float) -> dict[str, Any]:
    return {"value": int(math.ceil(grams * krw_per_g)), "unit": "KRW", "formula": "grams * krw_per_g",
            "inputs": {"grams": grams, "krw_per_g": krw_per_g}}


register_calc("calc.fdm_minutes", fdm_minutes)
register_calc("calc.material_cost", material_cost)

_SLICERS = ("prusa-slicer", "PrusaSlicer-console", "prusa-slicer-console", "orca-slicer")


def _find_slicer() -> str | None:
    return next((s for s in (shutil.which(n) for n in _SLICERS) if s), None)


def slicer_estimate(volume_mm3: float, material: str, stl: bytes | None = None) -> dict[str, Any]:
    """슬라이서(AGPL, 수정하지 않은 바이너리를 별도 프로세스로)가 있고 STL 이 있으면 G-code 주석에서
    필라멘트 g·출력 시간을 읽는다. 없으면 부피 기반 근사 (calc.mass_from_volume, calc.fdm_minutes)."""
    mat = cad.material(material)
    est = processes()["fdm"]["estimate"]
    exe = _find_slicer() if stl else None
    if exe:
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "part.stl", Path(d) / "part.gcode"
            src.write_bytes(stl)  # type: ignore[arg-type]
            try:
                subprocess.run([exe, "--export-gcode", "--output", str(out), str(src)], capture_output=True, timeout=120)
                text = out.read_text(encoding="utf-8", errors="ignore") if out.exists() else ""
            except (subprocess.TimeoutExpired, OSError):
                text = ""
        g = re.search(r"filament used \[g\]\s*=\s*([\d.]+)", text)
        t = re.search(r"estimated printing time \(normal mode\)\s*=\s*(.+)", text)
        if g and t:
            mins = sum(int(n) * {"d": 1440, "h": 60, "m": 1, "s": 1 / 60}[u] for n, u in re.findall(r"(\d+)([dhms])", t.group(1)))
            return {"method": "slicer", "slicer": Path(exe).name, "grams": float(g.group(1)), "minutes": round(mins, 1),
                    "calcs": []}
    grams = cad.mass_g(volume_mm3, mat["density_g_cm3"], mat["fill_ratio"])
    mins = fdm_minutes(volume_mm3, mat["fill_ratio"], est["flow_mm3_s"], est["heatup_min"])
    return {"method": "analytic", "grams": grams["value"], "minutes": mins["value"], "note": est["src"],
            "calcs": [{"fn": "calc.mass_from_volume", "inputs": grams["inputs"], "output": grams["value"]},
                      {"fn": "calc.fdm_minutes", "inputs": mins["inputs"], "output": mins["value"]}]}


# ---------------------------------------------------------------- 업체 (vendors.lookup)
def vendors_for(process: str, formats: list[str]) -> dict[str, Any]:
    vd = vendor_data()
    out = []
    for v in vd["vendors"]:
        if process not in v["processes"]:
            continue
        missing = [f for f in v["files"] if f not in formats]
        conv = {k: t for k, t in v.get("needs_conversion", {}).items() if k in formats and t not in formats}
        accepts = sorted(set(v["files"]) & set(formats))
        out.append({"id": v["id"], "name": v["name"], "url": v["url"], "accepts": accepts,
                    "needs_conversion": conv, "lead": v["lead"], "payment": v["payment"], "domestic": v["domestic"],
                    "notes": v["notes"], "unknown": v.get("unknown"), "ready": bool(accepts) and not conv,
                    "missing_optional": missing})
    out.sort(key=lambda v: (not v["ready"], not v["domestic"], v["id"]))
    ms = vd["makerspace"] if process in vd["makerspace"]["processes"] else None
    return {"vendors": out, "makerspace": ms, "checklist": vd["checklists"].get(process, []),
            "rejection_reasons": vd["rejection_reasons"]}


def lead_days(process: str, where: str, minutes: float | None) -> int | None:
    if where == "self":
        return max(1, math.ceil((minutes or 0) / 480)) if process in ("fdm", "sla") else 1
    if where == "makerspace":
        return 7   # default: 공간 예약 + 안전 교육 (공간마다 다름)
    return None    # 업체 견적 후 확정
