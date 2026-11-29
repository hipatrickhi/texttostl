"""물리 계산 서비스 — physics.mass_props / domain.physics (E7 이 부르고, 계산기는 관문에 등록).

모든 함수는 같은 입력에 같은 출력. 계산기(calc.*)는 {"value","unit","formula","inputs"} 를 돌려주고
register_calc 로 등록되어 있어 E13 관문이 패치의 calcs 를 다시 계산해 확인한다.
질량 분포는 각 몸체 외형 상자 안에 고르게 퍼져 있다고 보는 근사다 (무게중심은 상자 중심).
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from ..engines.e13_verify import register_calc

DATA = Path(__file__).resolve().parent.parent / "data" / "physics.json"
KGF_CM_PER_NM = 100 / 9.80665


@lru_cache(maxsize=1)
def params() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def _r(value: Any, unit: str, formula: str, **inputs: Any) -> dict[str, Any]:
    return {"value": value, "unit": unit, "formula": formula, "inputs": inputs}


# ---------------------------------------------------------------- 계산기
def total_mass(masses_g: list[float]) -> dict[str, Any]:
    return _r(round(sum(masses_g), 2), "g", "sum(masses_g)", masses_g=masses_g)


def tipping_angle(edge_dist_mm: float, com_height_mm: float) -> dict[str, Any]:
    """무게중심이 지지 다각형 가장자리를 넘기 직전까지 기울일 수 있는 각."""
    v = round(math.degrees(math.atan2(edge_dist_mm, com_height_mm)), 2) if edge_dist_mm > 0 else 0.0
    return _r(v, "deg", "atan(edge_dist / com_height)", edge_dist_mm=edge_dist_mm, com_height_mm=com_height_mm)


def wheel_torque(mass_kg: float, wheel_r_mm: float, incline_deg: float, crr: float, accel_mps2: float,
                 n_driven: int, g: float) -> dict[str, Any]:
    """구동 바퀴 하나에 필요한 토크 = m(g(sinθ + Crr·cosθ) + a)·r / n."""
    th = math.radians(incline_deg)
    nm = mass_kg * (g * (math.sin(th) + crr * math.cos(th)) + accel_mps2) * (wheel_r_mm / 1000) / n_driven
    return _r(round(nm * KGF_CM_PER_NM, 3), "kgf·cm", "m*(g*(sin θ + Crr*cos θ) + a)*r / n",
              mass_kg=mass_kg, wheel_r_mm=wheel_r_mm, incline_deg=incline_deg, crr=crr,
              accel_mps2=accel_mps2, n_driven=n_driven, g=g)


def thrust_to_weight(thrust_g: float, mass_g: float) -> dict[str, Any]:
    return _r(round(thrust_g / mass_g, 3), "ratio", "thrust_g / mass_g", thrust_g=thrust_g, mass_g=mass_g)


def buoyancy_margin(displaced_cm3: float, mass_g: float, rho_g_cm3: float) -> dict[str, Any]:
    """잔여 부력 % = (ρ·V − m) / m × 100. 양수면 뜬다."""
    v = round((rho_g_cm3 * displaced_cm3 - mass_g) / mass_g * 100, 2)
    return _r(v, "%", "(rho*V - m) / m * 100", displaced_cm3=displaced_cm3, mass_g=mass_g, rho_g_cm3=rho_g_cm3)


def joint_torque(payload_g: float, reach_mm: float, arm_mass_g: float, arm_com_mm: float) -> dict[str, Any]:
    """팔을 수평으로 편 자세에서 첫 피치 관절에 걸리는 토크."""
    v = round((payload_g * reach_mm + arm_mass_g * arm_com_mm) / 10000, 3)
    return _r(v, "kgf·cm", "(payload*reach + arm_mass*arm_com) [g·mm] / 10000",
              payload_g=payload_g, reach_mm=reach_mm, arm_mass_g=arm_mass_g, arm_com_mm=arm_com_mm)


for _n, _f in {"calc.total_mass": total_mass, "calc.tipping_angle": tipping_angle,
               "calc.wheel_torque": wheel_torque, "calc.thrust_to_weight": thrust_to_weight,
               "calc.buoyancy_margin": buoyancy_margin, "calc.joint_torque": joint_torque}.items():
    register_calc(_n, _f)


# ---------------------------------------------------------------- 질량 성질
def mass_props(bodies: list[dict[str, Any]]) -> dict[str, Any]:
    """bodies: [{"mass_g", "box": (lo, hi)}] -> 총 질량, 무게중심, 전체 경계 상자."""
    m = sum(b["mass_g"] for b in bodies)
    if m <= 0:
        return {"mass_g": 0.0, "com_mm": None, "bbox": None}
    com = [sum(b["mass_g"] * (b["box"][0][i] + b["box"][1][i]) / 2 for b in bodies) / m for i in range(3)]
    lo = [min(b["box"][0][i] for b in bodies) for i in range(3)]
    hi = [max(b["box"][1][i] for b in bodies) for i in range(3)]
    return {"mass_g": round(m, 2), "com_mm": [round(c, 2) for c in com],
            "bbox": [[round(x, 2) for x in lo], [round(x, 2) for x in hi]]}


def hull(points: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
    """2D 볼록 껍질 (반시계 방향)."""
    pts = sorted({(round(p[0], 4), round(p[1], 4)) for p in points})
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 1e-9:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 1e-9:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def edge_distance(poly: list[tuple[float, float]], p: Sequence[float]) -> float:
    """점에서 볼록 다각형 가장자리까지 가장 짧은 거리. 밖이면 음수, 다각형이 선분 이하면 0 이하."""
    if len(poly) < 3:
        return -1.0
    best = math.inf
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        ex, ey = b[0] - a[0], b[1] - a[1]
        n = math.hypot(ex, ey)
        d = (ex * (p[1] - a[1]) - ey * (p[0] - a[0])) / n  # 반시계 다각형: 안쪽이면 양수
        best = min(best, d)
    return round(best, 3)
