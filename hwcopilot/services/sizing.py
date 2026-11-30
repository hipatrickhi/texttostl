"""calc.sizing — 요구사항에서 부품이 만족해야 할 수치 범위를 만든다 (여유 포함).

조사 보고서: "LLM은 요구 사항을 단위가 붙은 수치로 바꾸고, 계산기가 여유를 둔 파라미터 범위를 만들고,
파라메트릭 필터가 후보를 좁힌 뒤 … 결정론적 호환성 규칙이 최종 조합을 검사한다."

모든 함수는 순수 함수이고 {"value", "unit", "formula", "inputs"} 를 돌려준다. 패치의 calcs 에 적으면
검증 관문이 같은 함수로 다시 계산해 확인한다. 계수(구름 저항, 부하 회전수 비율 등)는 근사값이며
formula 에 적어 둔다.
"""
from __future__ import annotations

import math
from typing import Any

from ..engines.e13_verify import register_calc

G = 9.81
KGCM_PER_NM = 1 / 0.0980665


def _r(value: Any, unit: str, formula: str, **inputs: Any) -> dict[str, Any]:
    return {"value": value, "unit": unit, "formula": formula, "inputs": inputs}


def drive_requirements(mass_kg: float, speed_mps: float, incline_deg: float, n_motors: int,
                       wheel_d_mm: float = 65.0, crr: float = 0.03, accel_mps2: float = 0.5,
                       torque_margin: float = 2.0, load_rpm_factor: float = 0.7) -> dict[str, Any]:
    """바퀴 구동 모터 1개가 내야 할 최소 정지 토크와 무부하 회전수."""
    r = wheel_d_mm / 2000.0
    th = math.radians(incline_deg)
    force = mass_kg * G * (crr * math.cos(th) + math.sin(th)) + mass_kg * accel_mps2
    torque_kgcm = force * r / n_motors * KGCM_PER_NM * torque_margin
    rpm_wheel = speed_mps / (2 * math.pi * r) * 60
    value = {"torque_kgcm_min": round(torque_kgcm, 4), "no_load_rpm_min": round(rpm_wheel / load_rpm_factor, 2)}
    return _r(value, "kg·cm, rpm",
              "T = (m·g·(Crr·cosθ + sinθ) + m·a)·r / n × 여유;  rpm = v/(2πr)·60 / 부하계수",
              mass_kg=mass_kg, speed_mps=speed_mps, incline_deg=incline_deg, n_motors=n_motors,
              wheel_d_mm=wheel_d_mm, crr=crr, accel_mps2=accel_mps2, torque_margin=torque_margin,
              load_rpm_factor=load_rpm_factor)


def motor_at_voltage(stall_torque_kgcm: float, no_load_rpm: float, v_nom: float, v_supply: float) -> dict[str, Any]:
    """DC 모터의 정지 토크와 무부하 회전수는 전압에 거의 비례한다 (근사)."""
    k = v_supply / v_nom
    return _r({"stall_torque_kgcm": round(stall_torque_kgcm * k, 4), "no_load_rpm": round(no_load_rpm * k, 2)},
              "kg·cm, rpm", "값 × (V_supply / V_nom)", stall_torque_kgcm=stall_torque_kgcm,
              no_load_rpm=no_load_rpm, v_nom=v_nom, v_supply=v_supply)


def servo_requirements(payload_kg: float, reach_mm: float, link_mass_kg: float = 0.15,
                       margin: float = 1.5) -> dict[str, Any]:
    """어깨 관절 기준 필요 토크. 모든 관절에 같은 서보를 쓰는 보수적 가정."""
    l_cm = reach_mm / 10.0
    t = (payload_kg * l_cm + link_mass_kg * l_cm / 2) * margin
    return _r({"torque_kgcm_min": round(t, 4)}, "kg·cm", "(m_payload·L + m_link·L/2) × 여유 (kg·cm)",
              payload_kg=payload_kg, reach_mm=reach_mm, link_mass_kg=link_mass_kg, margin=margin)


def servo_torque_at(torque_table: dict[str, float], v: float) -> float:
    """서보 토크 표(전압→토크)를 선형 보간. 범위 밖은 끝값."""
    pts = sorted((float(k), t) for k, t in torque_table.items())
    if v <= pts[0][0]:
        return pts[0][1]
    if v >= pts[-1][0]:
        return pts[-1][1]
    for (v0, t0), (v1, t1) in zip(pts, pts[1:]):
        if v0 <= v <= v1:
            return t0 + (t1 - t0) * (v - v0) / (v1 - v0)
    return pts[-1][1]


def multirotor_requirements(mass_kg: float, twr: float, n_motors: int) -> dict[str, Any]:
    return _r({"thrust_g_min": round(mass_kg * 1000 * twr / n_motors, 2)}, "g", "m × TWR / n",
              mass_kg=mass_kg, twr=twr, n_motors=n_motors)


def hover_current(i_max_a: float, hover_thrust_g: float, max_thrust_g: float) -> dict[str, Any]:
    """정지 비행 전류 ≈ 최대 전류 × (정지 추력/최대 추력)^1.5 (프로펠러 근사)."""
    frac = min(1.0, hover_thrust_g / max_thrust_g)
    return _r(round(i_max_a * frac ** 1.5, 4), "A", "I_max × (T_hover/T_max)^1.5",
              i_max_a=i_max_a, hover_thrust_g=hover_thrust_g, max_thrust_g=max_thrust_g)


def battery_requirements(i_avg_a: float, runtime_min: float, usable: float = 0.8) -> dict[str, Any]:
    return _r({"capacity_mah_min": round(i_avg_a * runtime_min / 60 * 1000 / usable, 1)}, "mAh",
              "I_avg × t / 사용 가능 비율", i_avg_a=i_avg_a, runtime_min=runtime_min, usable=usable)


def servo_rail_current(stall_a: float, run_a: float, n: int) -> dict[str, Any]:
    """서보 레일 최대 전류: 한 개는 정지 전류, 나머지는 동작 전류로 가정 (근사)."""
    return _r(round(stall_a + max(0, n - 1) * run_a, 4), "A", "I_stall + (n-1)·I_run",
              stall_a=stall_a, run_a=run_a, n=n)


_CURRENT_KEYS = ("i_typ", "i_avg", "i_op", "i_supply", "i_a", "current", "i_max")   # 앞쪽이 우선
_CURRENT_UNITS = {"a": 1.0, "ma": 1e-3, "ua": 1e-6, "µa": 1e-6, "μa": 1e-6}


def ai_current_a(part: dict[str, Any]) -> float | None:
    """AI 제안 부품 key_specs 에서 동작 전류(A)를 읽는다. 단위가 전류 단위가 아니거나 없으면 None (추정값)."""
    found: dict[str, float] = {}
    for s in part.get("key_specs") or []:
        if not isinstance(s, dict):
            continue
        k, v, u = str(s.get("key") or "").lower(), s.get("value"), str(s.get("unit") or "").strip().lower()
        if k in _CURRENT_KEYS and u in _CURRENT_UNITS and isinstance(v, (int, float)) and not isinstance(v, bool) \
                and math.isfinite(v) and v >= 0:
            found.setdefault(k, v * _CURRENT_UNITS[u])
    return next((round(found[k], 6) for k in _CURRENT_KEYS if k in found), None)


def ai_extra_load(i_list: list[float], logic_v: float) -> dict[str, Any]:
    """AI 제안 부품(카탈로그 밖)의 로직 레일 전류 합. 입력이 AI 추정값이므로 결과도 추정이다."""
    return _r(round(sum(i_list), 4), "A", "Σ AI 제안 부품 동작 전류 (추정)", i_list=list(i_list), logic_v=logic_v)


def fuse_rating(i_cont_a: float, ratings: list[float], factor: float = 1.25) -> dict[str, Any]:
    need = i_cont_a * factor
    pick = next((r for r in sorted(ratings) if r >= need), None)
    return _r(pick, "A", "정격 ≥ 연속 전류 × 1.25 인 가장 작은 퓨즈", i_cont_a=i_cont_a, ratings=ratings, factor=factor)


for _n, _f in {
    "calc.drive_requirements": drive_requirements,
    "calc.motor_at_voltage": motor_at_voltage,
    "calc.servo_requirements": servo_requirements,
    "calc.multirotor_requirements": multirotor_requirements,
    "calc.hover_current": hover_current,
    "calc.battery_requirements": battery_requirements,
    "calc.servo_rail_current": servo_rail_current,
    "calc.fuse_rating": fuse_rating,
    "calc.ai_extra_load": ai_extra_load,
}.items():
    register_calc(_n, _f)
