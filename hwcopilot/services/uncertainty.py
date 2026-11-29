"""uncertainty — E11 측정 불확도 서비스 (calc.uncertainty, stats.plan). GUM 방식, 같은 입력 -> 같은 출력.

계산기 (register_calc, 검증 관문 G-008 이 다시 계산해 확인):
  calc.u_type_b(half_width, dist)          B형: 반폭 a 를 분포로 나눔 (rect a/√3, tri a/√6, normal95 a/2)
  calc.u_type_a(values)                    A형: 표준편차 s/√n
  calc.u_combined(us)                      합성 표준 불확도 √Σu²
  calc.rel_u_power(terms)                  y = Π xᵢ^pᵢ 의 상대 불확도 √Σ(pᵢ·uᵢ/xᵢ)²
  calc.expanded(u_c, k)                    확장 불확도 U = k·u_c
  calc.diff_significant(m1,u1,m2,u2,k)     두 조건의 차이가 불확도보다 큰가: |m1−m2| > k·√(u1²+u2²)
  calc.repetitions_needed(s,u_target,u_b)  목표 불확도에 필요한 반복 횟수 n ≥ (s / √(u_target²−u_b²))²
  calc.u_binomial(p_percent, n)            정확도(%)의 이항 불확도 √(p(1−p)/n)×100
  calc.nu_eff(us, nus)                     Welch–Satterthwaite 유효 자유도 (조건 비교의 k 를 정할 때)
  calc.k_t95(nu, k_inf)                    ν_eff 에서의 포함 계수 t₉₅.₄₅ (GUM 표 G.2, ν 가 크면 k_inf=2)

예산 만들기 (data/research/uncertainty.json 의 측정 방법·도구·센서 표를 쓴다):
  analyze(graph) -> [budget]   요구사항 지표별 + 정량 센서별 불확도 예산, 시험 결과(Test.result)의 A형,
                              판정, 한계(Limitation), 보완 실험 계획(MitigationPlan), 예상 질문, calcs

Test.result 형식 (E10·사용자가 쓴다):
  {"quantity": "speed", "unit": "m/s", "condition": "평지", "values": [0.82, 0.85, 0.80],
   "calibrated": ["zero_calibration"]?}   또는 이런 dict 의 목록
"""
from __future__ import annotations

import itertools
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engines.e13_verify import register_calc
from ..graph.store import ProjectGraph
from . import units

DATA = Path(__file__).resolve().parent.parent / "data" / "research" / "uncertainty.json"
DIVISORS = {"rect": math.sqrt(3), "tri": math.sqrt(6), "normal95": 2.0}


def _r(value: Any, unit: str, formula: str, **inputs: Any) -> dict[str, Any]:
    return {"value": value, "unit": unit, "formula": formula, "inputs": inputs}


# ---------------------------------------------------------------- 계산기
def u_type_b(half_width: float, dist: str = "rect") -> dict[str, Any]:
    return _r(half_width / DIVISORS[dist], "same", f"a / {dict(rect='√3', tri='√6', normal95='2')[dist]}",
              half_width=half_width, dist=dist)


def u_type_a(values: list[float]) -> dict[str, Any]:
    n = len(values)
    m = sum(values) / n
    s = math.sqrt(sum((v - m) ** 2 for v in values) / (n - 1)) if n >= 2 else None
    out = _r(s / math.sqrt(n) if s is not None else None, "same", "s / √n", values=values)
    out.update(mean=m, s=s, n=n)
    return out


def u_combined(us: list[float]) -> dict[str, Any]:
    return _r(math.sqrt(sum(u * u for u in us)), "same", "√Σuᵢ²", us=us)


def rel_u_power(terms: list[dict[str, float]]) -> dict[str, Any]:
    return _r(math.sqrt(sum((t["p"] * t["u"] / t["x"]) ** 2 for t in terms)), "1", "√Σ(pᵢ·uᵢ/xᵢ)²", terms=terms)


def expanded(u_c: float, k: float = 2.0) -> dict[str, Any]:
    return _r(k * u_c, "same", "k · u_c", u_c=u_c, k=k)


def diff_significant(m1: float, u1: float, m2: float, u2: float, k: float = 2.0) -> dict[str, Any]:
    d = abs(m1 - m2)
    lim = k * math.sqrt(u1 * u1 + u2 * u2)
    out = _r(d > lim, "bool", "|m1 − m2| > k·√(u1² + u2²)", m1=m1, u1=u1, m2=m2, u2=u2, k=k)
    out.update(diff=d, limit=lim)
    return out


def u_binomial(p_percent: float, n: int) -> dict[str, Any]:
    """정확도(%)의 표준 불확도: √(p(1−p)/n) × 100 (n = 시험 표본 수)."""
    p = min(max(p_percent / 100.0, 0.0), 1.0)
    return _r(math.sqrt(p * (1 - p) / n) * 100.0, "percent", "√(p(1−p)/n) × 100", p_percent=p_percent, n=n)


def repetitions_needed(s: float, u_target: float, u_b: float = 0.0, n_min: int = 5) -> dict[str, Any]:
    room = u_target * u_target - u_b * u_b
    n = None if room <= 0 else max(n_min, math.ceil(s * s / room - 1e-9))   # 부동소수 오차로 1 더 올리지 않게
    return _r(n, "회", "n ≥ s² / (u_target² − u_B²)  (u_target ≤ u_B 이면 반복으로는 불가)",
              s=s, u_target=u_target, u_b=u_b, n_min=n_min)


def nu_eff(us: list[float], nus: list[float | None]) -> dict[str, Any]:
    """Welch–Satterthwaite 유효 자유도 ν_eff = u_c⁴ / Σ(uᵢ⁴/νᵢ). ν=None(B형 등 자유도 무한)인 성분은 분모에서 뺀다.
    분모가 0 이면 무한(None 으로 돌려줌)."""
    uc2 = sum(u * u for u in us)
    den = sum(u ** 4 / nu for u, nu in zip(us, nus) if nu and u)
    v = None if den <= 0 or uc2 <= 0 else uc2 * uc2 / den
    return _r(v, "1", "ν_eff = u_c⁴ / Σ(uᵢ⁴/νᵢ)", us=us, nus=nus)


# GUM 표 G.2: 신뢰 수준 95.45 % 의 t 분포 계수 (ν → ∞ 에서 k = 2). scipy 없이 쓰려고 표로 둔다.
T9545 = ((1, 13.97), (2, 4.53), (3, 3.31), (4, 2.87), (5, 2.65), (6, 2.52), (7, 2.43), (8, 2.37), (9, 2.32),
         (10, 2.28), (11, 2.25), (12, 2.23), (13, 2.21), (14, 2.20), (15, 2.18), (16, 2.17), (17, 2.16),
         (18, 2.15), (19, 2.14), (20, 2.13), (25, 2.11), (30, 2.09), (35, 2.07), (40, 2.06), (45, 2.06),
         (50, 2.05), (100, 2.025))


def k_t95(nu: float | None, k_inf: float = 2.0) -> dict[str, Any]:
    """유효 자유도 ν 에서의 포함 계수. ν 를 아래 표 값으로 내려 잡는다(GUM G.4.1, 보수적). ν ≥ 100 이나 무한이면 k_inf."""
    if nu is None or nu >= 100:
        k = k_inf
    else:
        nu_i = max(1, math.floor(nu + 1e-9))      # 부동소수 오차(1.9999…)로 한 칸 더 내려가지 않게
        k = next((t for v, t in reversed(T9545) if v <= nu_i), T9545[0][1])
    return _r(k, "1", "k = t₉₅.₄₅(ν_eff) (GUM 표 G.2)", nu=nu, k_inf=k_inf)


for _n, _f in {
    "calc.u_type_b": u_type_b, "calc.u_type_a": u_type_a, "calc.u_combined": u_combined,
    "calc.rel_u_power": rel_u_power, "calc.expanded": expanded, "calc.diff_significant": diff_significant,
    "calc.repetitions_needed": repetitions_needed, "calc.u_binomial": u_binomial,
    "calc.nu_eff": nu_eff, "calc.k_t95": k_t95,
}.items():
    register_calc(_n, _f)


def _calc(fn_name: str, fn: Any, **inputs: Any) -> tuple[dict[str, Any], Any]:
    """계산하고 패치 calcs 에 넣을 기록도 함께 돌려준다."""
    out = fn(**inputs)
    return {"fn": fn_name, "inputs": inputs, "output": out}, out["value"]


# ---------------------------------------------------------------- 데이터
@lru_cache(maxsize=None)
def table() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def qname(q: str) -> str:
    """측정량의 한국어 이름 (문장용). 표에 없으면 그대로."""
    return table().get("quantity_names", {}).get(q, q)


def _convert(value: float, unit: str, to: str) -> float:
    if unit == to:
        return value
    ali = {"분": "min", "초": "s", "도": "deg", "°C": "degC", "℃": "degC", "C": "degC", "degree_C": "degC",
           "%": "percent"}   # 시험 코드는 온도를 "C" 로 찍는다 (pint 에서 C 는 쿨롱)
    a, b = ali.get(unit, unit), ali.get(to, to)
    if a == b:
        return value
    try:
        q = units.ureg().Quantity(value, a)
        return float(q.to(b).magnitude)
    except Exception as e:  # noqa: BLE001 - pint 의 단위 해석·차원 오류
        raise ValueError(f"단위를 바꿀 수 없음: {unit} -> {to} ({type(e).__name__})") from e


def _components(spec: dict[str, Any], nominal: float, calibrated: set[str]) -> list[dict[str, Any]]:
    out = []
    for c in spec["components"]:
        if c.get("cancel_by") and c["cancel_by"] in calibrated:
            continue
        a = c["half_width"] if "half_width" in c else c["rel_half_width"] * abs(nominal)
        u = u_type_b(a, c.get("dist", "rect"))["value"]
        out.append({"name": c["name"], "type": "B", "half_width": a, "dist": c.get("dist", "rect"), "u": u,
                    "unit": spec["unit"], "cancel_by": c.get("cancel_by")})
    return out


# ---------------------------------------------------------------- 시험 결과 (A형)
def test_results(graph: ProjectGraph) -> dict[str, dict[str, dict[str, Any]]]:
    """{quantity: {condition: {"values", "unit", "tests", "calibrated"}}}"""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for t in sorted(graph.by_type("Test"), key=lambda n: n["id"]):
        res = t.get("result")
        for r in (res if isinstance(res, list) else [res] if isinstance(res, dict) else []):
            vals = [v for v in r.get("values", []) if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if not r.get("quantity") or not vals:
                continue
            c = out.setdefault(r["quantity"], {}).setdefault(r.get("condition") or "기본", {
                "values": [], "unit": r.get("unit", ""), "tests": [], "calibrated": set(), "n_samples": None,
                "bad_unit": []})
            try:
                c["values"] += [_convert(v, r.get("unit", c["unit"]), c["unit"]) for v in vals]
            except ValueError as e:
                c["bad_unit"].append(f"{t['id']}: {e}")
                continue
            c["tests"].append(t["id"])
            c["calibrated"] |= set(r.get("calibrated", []))
            ns = r.get("n_samples")
            if isinstance(ns, int) and ns > 0:
                c["n_samples"] = ns if c["n_samples"] is None else min(c["n_samples"], ns)
    return out


# ---------------------------------------------------------------- 예산
def _method_budget(metric: str, target: float, req_unit: str, calibrated: set[str],
                   sensor: tuple[str, dict[str, Any]] | None) -> dict[str, Any] | None:
    """요구사항 지표 하나의 측정 불확도 (목표값 기준)."""
    t = table()
    if sensor is not None:                       # 그 양을 직접 재는 센서가 있으면 센서로
        pid, spec = sensor
        nominal = _convert(target, req_unit, spec["unit"])
        comps = _components(spec, nominal, calibrated)
        rec, uc = _calc("calc.u_combined", u_combined, us=[c["u"] for c in comps])
        return {"unit": spec["unit"], "nominal": nominal, "components": comps, "u_c": uc, "calcs": [rec],
                "method": f"센서 {pid}", "sensor": pid, "spec": spec}
    m = t["methods"].get(metric)
    if not m:
        return None
    base_target = units.to_base(metric, target, req_unit) if metric in units.METRIC_UNITS else target
    vals: dict[str, float] = {}
    terms, comps = [], []
    for inp in m["inputs"]:
        ins = t["instruments"][inp["instrument"]]
        nom = inp["nominal"]
        if "fixed" in nom:
            x = nom["fixed"]
        elif "quotient" in nom:
            x = vals[nom["quotient"]] / base_target
        else:
            x = _convert(target, req_unit, nom["target_unit"])
        vals[inp["name"]] = x
        cs = _components(ins, x, calibrated)
        u = math.sqrt(sum(c["u"] ** 2 for c in cs))
        for c in cs:
            comps.append({**c, "name": f"{inp['name']} ({ins['name']}): {c['name']}",
                          "rel_u": abs(inp["power"]) * c["u"] / abs(x) if x else None})
        terms.append({"x": x, "u": u, "p": inp["power"], "input": inp["name"], "instrument": inp["instrument"]})
    rec, rel = _calc("calc.rel_u_power", rel_u_power, terms=[{"x": tm["x"], "u": tm["u"], "p": tm["p"]} for tm in terms])
    return {"unit": req_unit, "nominal": target, "components": comps, "u_c": rel * abs(target), "rel_u_c": rel,
            "calcs": [rec], "method": m["text"], "inputs": vals, "terms": terms, "method_id": metric}


def _tol_in(tol: float, frm: str, to: str) -> float:
    """허용오차(차이 값)를 다른 단위로. 온도처럼 원점이 다른 단위는 차이만 바꾼다. 못 바꾸면 그대로."""
    if not frm or not to or frm == to:
        return tol
    try:
        return abs(_convert(tol, frm, to) - _convert(0.0, frm, to))
    except ValueError:
        return tol


def _round(x: Any, nd: int = 4) -> Any:
    if isinstance(x, float):
        return float(f"{x:.{nd}g}")
    return x


def analyze(graph: ProjectGraph) -> list[dict[str, Any]]:
    """요구사항·센서·시험 결과에서 불확도 예산 목록을 만든다 (E11 이 그대로 노드로 옮긴다)."""
    t = table()
    k = t["k"]
    n_min = t["min_repetitions"]
    tests = test_results(graph)
    parts = sorted(graph.by_type("PartInstance"), key=lambda n: n["id"])
    sensors: dict[str, tuple[str, dict[str, Any]]] = {}   # quantity -> (part id, spec)
    for p in parts:
        for spec in t["sensors"].get(p.get("catalog_id", ""), []):
            sensors.setdefault(spec["quantity"], (p["id"], spec))

    budgets: list[dict[str, Any]] = []
    used_sensor_q: set[str] = set()

    def finish(b: dict[str, Any], quantity: str, key: str, req: dict[str, Any] | None) -> None:
        flags: set[str] = set()
        rec, U = _calc("calc.expanded", expanded, u_c=b["u_c"], k=k)
        b["calcs"].append(rec)
        b.update(key=key, quantity=quantity, k=k, U=U, rel_U=U / abs(b["nominal"]) if b["nominal"] else None)
        sensor_part = graph.nodes.get(b.get("sensor", ""))
        if sensor_part and sensor_part.get("verified") in ("ai_estimate", "unverified", None):
            flags.add("estimate")
        lim: list[dict[str, Any]] = []
        mit: list[dict[str, Any]] = []
        tol = (req or {}).get("tolerance")
        if req is not None and isinstance(tol, (int, float)) and tol > 0:
            # 허용오차는 요구사항 단위, U 는 예산 단위(센서 단위일 수 있음) -> 같은 단위로 맞춘 뒤 비교
            tol = _tol_in(tol, req.get("unit", ""), b["unit"])
        verdict: dict[str, Any] = {}
        if req is not None:
            if isinstance(tol, (int, float)) and tol > 0:
                ok = U <= tol
                verdict = {"can_verify": ok, "rule": "U ≤ 허용오차", "U": _round(U), "tolerance": tol,
                           "unit": b["unit"]}
                if not ok:
                    flags.add("cannot_verify")
                    lim.append({"kind": "cannot_verify", "severity": "warning",
                                "text": f"{req['text']}: 측정 불확도 U={_round(U, 3)} {b['unit']} 가 허용오차 "
                                        f"±{_round(tol, 3)} {b['unit']} 보다 커서, "
                                        f"이 측정 방법으로는 목표 달성 여부를 판정할 수 없습니다."})
                    mit += _improvements(b, tol, U)
            else:
                verdict = {"can_verify": None, "rule": "허용오차 없음"}
                lim.append({"kind": "no_tolerance", "severity": "info",
                            "text": f"{req['text']}: 허용오차가 없어 '만족' 판정 기준이 없습니다. 허용오차를 정해 주세요."})
        spec = b.get("spec")
        if spec and spec.get("range") and b["nominal"] is not None:
            lo, hi = spec["range"]
            if not lo <= b["nominal"] <= hi:
                lim.append({"kind": "out_of_range", "severity": "warning",
                            "text": f"{b['method']}: 목표 {b['nominal']} {b['unit']} 가 센서 측정 범위 {lo}~{hi} 밖입니다."})
        if "estimate" in flags:
            lim.append({"kind": "estimate_spec", "severity": "info",
                        "text": f"{b['method']}: 센서 정확도가 데이터시트로 확인되지 않은 대표값이라 불확도도 추정입니다."})
        if any(c.get("cancel_by") for c in b["components"]):
            flags.add("calibration")

        # 시험 결과 (A형) + 조건 비교
        conds = tests.get(quantity, {})
        measured, comps_out = [], []
        for cname, c in sorted(conds.items()):
            for bad in c.get("bad_unit", []):
                lim.append({"kind": "unit_mismatch", "severity": "warning",
                            "text": f"{qname(quantity)} '{cname}': {bad}. 그 결과는 분석에서 뺐습니다."})
            if not c["values"]:
                continue
            try:
                vals = [_convert(v, c["unit"], b["unit"]) for v in c["values"]] if c["unit"] and b["unit"] \
                    else c["values"]
            except ValueError as e:
                lim.append({"kind": "unit_mismatch", "severity": "warning",
                            "text": f"{qname(quantity)} '{cname}': {e}. 그 결과는 분석에서 뺐습니다."})
                continue
            rec_a, ua = _calc("calc.u_type_a", u_type_a, values=vals)
            b["calcs"].append(rec_a)
            mean, s, n = rec_a["output"]["mean"], rec_a["output"]["s"], rec_a["output"]["n"]
            if b.get("binomial"):
                if c.get("n_samples"):
                    rec_b, ub = _calc("calc.u_binomial", u_binomial, p_percent=mean, n=c["n_samples"])
                    b["calcs"].append(rec_b)
                else:
                    ub = 0.0
                    lim.append({"kind": "no_type_b", "severity": "warning",
                                "text": f"{qname(quantity)} '{cname}': 시험 표본 수(n_samples)가 없어 정확도의 이항 불확도를 "
                                        f"계산하지 못했습니다."})
            else:
                ub = _rescale_ub(b, mean, c["calibrated"])
            u = math.sqrt((ua or 0) ** 2 + ub ** 2)
            # mean·u 는 비교 계산에 반올림 전 값을 쓰고, 표시용 반올림은 맨 끝에서 한다 (_ua·_ub 는 ν_eff 용, 끝에서 뺀다)
            row = {"condition": cname, "n": n, "mean": mean, "s": _round(s) if s is not None else None,
                   "u_a": _round(ua) if ua is not None else None, "u_b": _round(ub), "u": u, "tests": c["tests"],
                   "_ua": ua or 0.0, "_ub": ub}
            measured.append(row)
            if n < n_min:
                flags.add("few_repetitions")
                s_use = s if s is not None else t["assumed_rel_repeatability"] * abs(mean)
                u_target = (tol / k) if isinstance(tol, (int, float)) and tol > 0 else max(ub, 1e-12) * 1.5
                rec_n, n_req = _calc("calc.repetitions_needed", repetitions_needed, s=s_use, u_target=u_target,
                                     u_b=ub, n_min=n_min)
                b["calcs"].append(rec_n)
                row["n_required"] = n_req
                lim.append({"kind": "few_repetitions", "severity": "warning",
                            "text": f"{qname(quantity)} '{cname}': 반복 {n}회는 적습니다 (최소 {n_min}회 권장)."})
                act = [f"같은 조건에서 {n_req or n_min}회 측정하고 모두 기록 (지운 값 없이)"]
                if n_req is None:
                    act.append("도구·센서 정확도(B형)가 목표보다 커서 반복만으로는 목표 불확도에 못 미칩니다. "
                               "도구 교체·측정 구간 늘리기·보정 안을 함께 쓰세요.")
                mit.append({"kind": "repeat", "text": f"'{cname}' 조건을 {n_req or n_min}회 이상 반복 측정",
                            "actions": act, "n_per_condition": n_req or n_min, "repetition_enough": n_req is not None})
        for a, c2 in itertools.islice(itertools.combinations(measured, 2), 10):
            # 반복이 적으면 k=2 는 너무 작다: Welch–Satterthwaite ν_eff 로 t 분포 계수를 쓴다 (B형 성분은 ν=∞)
            rec_nu, nu = _calc("calc.nu_eff", nu_eff, us=[a["_ua"], a["_ub"], c2["_ua"], c2["_ub"]],
                               nus=[a["n"] - 1 or None, None, c2["n"] - 1 or None, None])
            rec_k, k_d = _calc("calc.k_t95", k_t95, nu=nu, k_inf=k)
            rec_d, sig = _calc("calc.diff_significant", diff_significant, m1=a["mean"], u1=a["u"], m2=c2["mean"],
                               u2=c2["u"], k=k_d)
            b["calcs"] += [rec_nu, rec_k, rec_d]
            comps_out.append({"a": a["condition"], "b": c2["condition"], "diff": _round(rec_d["output"]["diff"]),
                              "limit": _round(rec_d["output"]["limit"]), "significant": sig,
                              "k": _round(k_d), "nu_eff": _round(nu) if nu is not None else None,
                              "rule": "|차이| > k·√(u_a² + u_b²), k = t(ν_eff)"})
            flags.add("comparison")
            if not sig:
                flags.add("not_significant")
                lim.append({"kind": "not_significant", "severity": "warning",
                            "text": f"{qname(quantity)}: '{a['condition']}'와 '{c2['condition']}'의 차이 "
                                    f"{_round(rec_d['output']['diff'], 3)} 가 불확도 한계 {_round(rec_d['output']['limit'], 3)} "
                                    f"안이라, 두 조건이 다르다고 결론 내릴 수 없습니다."})
        for row in measured:
            row["u"] = _round(row["u"])
            row["mean"] = _round(row["mean"])
            row.pop("_ua", None)
            row.pop("_ub", None)

        # 보완 실험 계획: 여러 조건 사전 테스트
        metric = (req or {}).get("metric") or quantity
        conditions = t["test_conditions"].get(metric, t["test_conditions"]["_default"])
        n_plan = max([n_min] + [m.get("n_per_condition") or 0 for m in mit])
        mit.append({"kind": "test_plan", "text": f"{qname(quantity)} 보완 실험: {len(conditions)}개 조건 × {n_plan}회",
                    "conditions": conditions, "n_per_condition": n_plan,
                    "actions": [f"조건 '{c}' 에서 {n_plan}회 측정" for c in conditions]
                    + ["각 조건의 평균·표준편차를 기록하고, 조건 사이 차이를 불확도와 비교"]})
        flags.add("always")
        b.update(flags=sorted(flags), verdict=verdict, measured=measured, comparisons=comps_out,
                 limitations=lim, mitigations=mit,
                 questions=[q["text"] for q in t["questions"] if q["when"] in flags])

    reqs = sorted(graph.by_type("Requirement"), key=lambda n: n["id"])
    for r in reqs:
        if not isinstance(r.get("target"), (int, float)):
            continue
        m = t["methods"].get(r.get("metric"))
        if not m:
            continue
        sq = m.get("sensor_quantity")
        sensor = sensors.get(sq) if sq else None
        cal = set().union(*(c["calibrated"] for c in tests.get(r["metric"], {}).values())) if tests.get(r["metric"]) else set()
        b = _method_budget(r["metric"], r["target"], r.get("unit", ""), cal, sensor)
        if b is None:
            continue
        if sensor:
            used_sensor_q.add(sq)
        b["requirement"] = r["id"]
        finish(b, r["metric"], f"unc:{r['metric']}:{r['id']}", r)
        budgets.append(b)

    # 요구사항과 묶이지 않은 정량 센서 (연구 측정량)
    for q, (pid, spec) in sorted(sensors.items()):
        if q in used_sensor_q:
            continue
        conds = tests.get(q, {})
        cal = set().union(*(c["calibrated"] for c in conds.values())) if conds else set()
        means = [sum(c["values"]) / len(c["values"]) for c in conds.values() if c["values"]]
        try:
            nominal = _convert(means[0], next(iter(conds.values()))["unit"] or spec["unit"], spec["unit"]) if means \
                else sum(spec["range"]) / 2
        except ValueError:      # 시험 결과 단위를 못 바꿈 -> 범위 가운데로. 그 결과는 finish 가 unit_mismatch 로 알린다
            nominal = sum(spec["range"]) / 2
        comps = _components(spec, nominal, cal)
        rec, uc = _calc("calc.u_combined", u_combined, us=[c["u"] for c in comps])
        b = {"unit": spec["unit"], "nominal": nominal, "components": comps, "u_c": uc, "calcs": [rec],
             "method": f"센서 {pid}", "sensor": pid, "spec": spec}
        finish(b, q, f"unc:{q}:{pid}", None)
        budgets.append(b)

    # 계기 정보가 없는 시험 측정량
    covered = {b["quantity"] for b in budgets}
    qi = t.get("quantity_instruments", {})
    for q in sorted(set(tests) - covered):
        conds = tests[q]
        unit = next(iter(conds.values()))["unit"]
        inst = qi.get(q)
        if inst == "binomial":
            b = {"unit": "percent", "nominal": None, "components": [], "u_c": 0.0, "calcs": [],
                 "method": "시험 세트 정확도 (이항 분포 √(p(1−p)/n))", "binomial": True}
            finish(b, q, f"unc:{q}:tests", None)
        elif inst in t["instruments"]:
            spec = t["instruments"][inst]
            first = next((c for c in conds.values() if c["values"]), None)
            try:
                nominal = _convert(sum(first["values"]) / len(first["values"]), first["unit"] or spec["unit"],
                                   spec["unit"]) if first else 0.0
            except ValueError:
                nominal = 0.0
            comps = _components(spec, nominal, set())
            rec, uc = _calc("calc.u_combined", u_combined, us=[c["u"] for c in comps])
            b = {"unit": spec["unit"], "nominal": nominal, "components": comps, "u_c": uc, "calcs": [rec],
                 "method": spec["name"], "spec": spec}
            finish(b, q, f"unc:{q}:tests", None)
        else:
            b = {"unit": unit, "nominal": None, "components": [], "u_c": 0.0, "calcs": [], "method": "측정 도구 정보 없음"}
            finish(b, q, f"unc:{q}:tests", None)
            b["limitations"].insert(0, {"kind": "no_type_b", "severity": "warning",
                                        "text": f"{qname(q)}: 측정 도구·센서의 정확도(B형 불확도)를 몰라 반복 측정 흩어짐(A형)만 "
                                                f"반영했습니다."})
        budgets.append(b)

    for b in budgets:
        _tidy(b)
    return budgets


def _rescale_ub(b: dict[str, Any], mean: float, calibrated: set[str]) -> float:
    """조건 평균값에서의 B형 불확도 (상대 성분은 값에 비례)."""
    if b.get("spec"):
        comps = _components(b["spec"], mean, calibrated)
        return math.sqrt(sum(c["u"] ** 2 for c in comps))
    if b.get("rel_u_c") is not None:
        return b["rel_u_c"] * abs(mean)
    return b["u_c"]


def _improvements(b: dict[str, Any], tol: float, U: float) -> list[dict[str, Any]]:
    """허용오차를 맞추는 보완책: 가장 큰 성분부터. 각 안의 예상 U 를 계산해 둔다."""
    t = table()
    k = t["k"]
    out = []
    if b.get("terms"):           # 도구 측정 (power law)
        biggest = max(b["terms"], key=lambda tm: abs(tm["p"] * tm["u"] / tm["x"]))
        better = t["instruments"][biggest["instrument"]].get("better")
        if better:
            terms = [dict(tm) for tm in b["terms"]]
            for tm in terms:
                if tm is not None and tm["input"] == biggest["input"]:
                    cs = _components(t["instruments"][better], tm["x"], set())
                    tm["u"] = math.sqrt(sum(c["u"] ** 2 for c in cs))
            rel = rel_u_power([{"x": tm["x"], "u": tm["u"], "p": tm["p"]} for tm in terms])["value"]
            U2 = k * rel * abs(b["nominal"])
            out.append({"kind": "better_instrument",
                        "text": f"{t['instruments'][biggest['instrument']]['name']} 대신 {t['instruments'][better]['name']} 사용",
                        "actions": [f"{biggest['input']} 측정 도구를 {t['instruments'][better]['name']}(으)로 바꾸기"],
                        "expected_U": _round(U2), "meets_tolerance": U2 <= tol})
        fixed = [inp for inp in t["methods"][b["method_id"]]["inputs"] if "fixed" in inp["nominal"]]
        if fixed and len(b["terms"]) > 1:
            f = fixed[0]
            scale = U / tol
            new = math.ceil(f["nominal"]["fixed"] * scale * 2) / 2
            out.append({"kind": "longer_span",
                        "text": f"{f['name']} 를 {f['nominal']['fixed']} → {new} {t['instruments'][f['instrument']]['unit']} 로 늘리기",
                        "actions": [f"측정 구간({f['name']})을 {new} 로 늘리면 상대 오차가 약 {1 / scale:.2f} 배로 줄어듦"],
                        "expected_U": _round(U / (new / f["nominal"]["fixed"])),
                        "meets_tolerance": U / (new / f["nominal"]["fixed"]) <= tol})
    if b.get("spec"):            # 센서 측정
        cancellable = {c["cancel_by"] for c in b["components"] if c.get("cancel_by")}
        if cancellable:
            comps = _components(b["spec"], b["nominal"], cancellable)
            U2 = k * math.sqrt(sum(c["u"] ** 2 for c in comps))
            out.append({"kind": "calibration", "text": f"측정 전 보정: {b['spec'].get('calibration', '영점 보정')}",
                        "actions": ["측정 시작 전에 영점 보정을 하고 결과에 calibrated: [\"zero_calibration\"] 기록"],
                        "expected_U": _round(U2), "meets_tolerance": U2 <= tol})
        if not out:
            out.append({"kind": "better_sensor", "text": "더 정확한 센서로 바꾸거나 허용오차를 다시 정하기",
                        "actions": ["E3 에 더 정확한 센서 후보 요청", "또는 요구사항 허용오차를 측정 가능한 수준으로 조정"]})
    return out


def _tidy(b: dict[str, Any]) -> None:
    for kf in ("u_c", "U", "rel_U", "nominal", "rel_u_c"):
        if kf in b:
            b[kf] = _round(b[kf])
    for c in b["components"]:
        for kf in ("u", "half_width", "rel_u"):
            if kf in c:
                c[kf] = _round(c[kf])
    b.pop("terms", None)
    b.pop("spec", None)
    b.pop("binomial", None)
