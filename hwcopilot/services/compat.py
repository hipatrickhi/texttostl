"""compat.check — 고른 부품 조합의 결정론적 호환성 검사.

조사 보고서: 최종 조합은 결정론적 호환성 규칙이 검사한다. 최소 규칙(공급 전압 범위, 논리 레벨,
레일·레귤레이터·배터리 전류 예산, 모터·서보 전원 분리, I2C 주소 충돌, 유도성 부하 드라이버,
레귤레이터 드롭아웃)은 직접 써야 한다.

여기서는 "부품 조합" 수준만 본다. 핀 배정·배선·네트 수준 검사는 E5(erc.run) 몫이다.
결과 issue 의 severity: error = 이 조합은 쓸 수 없음, warning = 써도 되지만 E5 등에서 조치 필요.
"""
from __future__ import annotations

import math
from typing import Any

from . import sizing

LOGIC_RAIL_V = 5.0
REG_EFF = 0.85            # 강압 컨버터 효율 (근사)
LOGIC_MARGIN = 1.5        # 로직 레일 전류 여유
THRUSTER_AVG_DUTY = 0.3   # 수중 추진기 평균 출력 비율 (근사)
SUSTAINED_FRAC = 0.6      # 브러시리스·추진기를 몇 초 이상 계속 쓰는 출력 비율 (퓨즈·레일 기준, 근사). E5 도 같은 값을 쓴다
SIGNAL_ROLES = ("sensor_distance", "sensor_line", "imu", "sensor_env", "sensor_temp", "sensor_pressure",
                "leak_sensor", "comms", "data_logger")


def _sp(sel: dict[str, Any], role: str) -> dict[str, Any] | None:
    x = sel.get(role)
    return x["part"]["specs"] if x else None


def _q(sel: dict[str, Any], role: str) -> int:
    x = sel.get(role)
    return x["qty"] if x else 0


def _issue(rule: str, severity: str, roles: list[str], message: str) -> dict[str, Any]:
    return {"rule": rule, "severity": severity, "roles": roles, "message": message}


POWER_ROLES = ("power_source", "power_regulation", "power_protection", "servo_power", "esc")


def ai_checks(sel: dict[str, dict[str, Any]], ai_parts: list[dict[str, Any]], ctx: dict[str, Any]) -> dict[str, Any] | None:
    """AI 제안 부품(카탈로그 밖)을 전원 예산에 넣어 다시 검사한다. AI 부품이 없으면 None.
    - 전류(key_specs)를 아는 부품은 로직 레일에 더한다 → 결과는 추정 (E3 가 calc 의 from 에 AI 부품을 적어 G-010 이 표시).
    - 전류를 모르면 CMP-AI-CURRENT 경고 (예산에서 빠졌음을 알림). 추정값으로 안전 판정을 통과시키지 않는다:
      더하기만 하므로 여유가 줄 수는 있어도 늘지 않는다.
    - AI 부품이 전원 역할이면 CMP-AI-POWER 경고, 여유(margins)는 계산하지 않는다 (검증 안 된 전원으로 여유를 말하지 않음)."""
    if not ai_parts:
        return None
    issues: list[dict[str, Any]] = []
    i_list: list[float] = []
    used: list[str] = []
    power = False
    for p in ai_parts:
        role, name = p.get("role") or "", p.get("name") or p.get("id") or "?"
        if role in POWER_ROLES:
            power = True
            issues.append(_issue("CMP-AI-POWER", "warning", [role],
                                 f"{name}: 전원 부품이 AI 제안 · 미검증입니다. 전압·전류 한계를 데이터시트로 확인하기 전에는 "
                                 "전원 여유를 계산하지 않습니다."))
            continue
        i = sizing.ai_current_a(p)
        if i is None:
            issues.append(_issue("CMP-AI-CURRENT", "warning", [role],
                                 f"{name}: 동작 전류를 몰라 전원 예산에서 빠졌습니다. 데이터시트의 전류를 확인하세요."))
            continue
        i_list.append(i * int(p.get("qty") or 1))
        used.append(p.get("ref") or p.get("id") or "")
    ctrl = (sel.get("controller") or {}).get("part", {}).get("specs") or {}
    extra = sizing.ai_extra_load(i_list, ctrl.get("logic_v", LOGIC_RAIL_V)) if i_list else None
    res = evaluate(sel, ctx, extra["value"] if extra else 0.0)
    res["issues"] = res["issues"] + issues
    if extra:
        res["calcs"] = res["calcs"] + [{"fn": "calc.ai_extra_load", "inputs": extra["inputs"], "output": extra["value"],
                                        "from": [u for u in used if u]}]
        res["derived"]["ai_logic_a"] = extra["value"]
        res["derived"]["estimate"] = True
    if power:
        res["margins"] = {}
    return res


def _assign_i2c(devs: list[tuple[str, list[int], bool]]) -> bool:
    """I2C 주소 배정이 가능한지 (백트래킹). programmable 이면 아무 빈 주소나 가능."""
    fixed = [d for d in devs if not d[2]]
    fixed.sort(key=lambda d: len(d[1]))
    used: set[int] = set()

    def go(i: int) -> bool:
        if i == len(fixed):
            return True
        for a in fixed[i][1]:
            if a not in used:
                used.add(a)
                if go(i + 1):
                    return True
                used.discard(a)
        return False

    return go(0)


def evaluate(sel: dict[str, dict[str, Any]], ctx: dict[str, Any], extra_logic_a: float = 0.0) -> dict[str, Any]:
    """sel: role -> {"part": 카탈로그 항목, "qty": n}. ctx: 사이징 결과와 요구사항.
    extra_logic_a: 카탈로그 밖 AI 제안 부품의 로직 레일 전류 (추정, ai_checks 가 넘긴다)."""
    issues: list[dict[str, Any]] = []
    margins: dict[str, float] = {}
    derived: dict[str, Any] = {}
    calcs: list[dict[str, Any]] = []

    batt, ctrl = _sp(sel, "power_source"), _sp(sel, "controller")
    logic_v = ctrl["logic_v"] if ctrl else LOGIC_RAIL_V
    i_avg = 0.0
    i_peak = 0.0
    v_batt = batt["v_nom"] if batt else None
    i_sustained = 0.0   # 퓨즈 정격 기준: 몇 초 이상 계속 흐를 수 있는 전류

    def to_batt(i_rail: float, v_rail: float) -> float:
        return i_rail * v_rail / (v_batt * REG_EFF) if v_batt else 0.0

    # ---------- DC 구동 모터 + 드라이버
    mot, drv = _sp(sel, "drive_motor"), _sp(sel, "motor_driver")
    if mot:
        n_mot = _q(sel, "drive_motor")
        drop = drv["drop_v"] if drv else 0.0
        if batt:
            v_hi, v_lo, v_nom = batt["v_max"] - drop, batt["v_min"] - drop, batt["v_nom"] - drop
            if v_hi > mot["v_max"] * 1.1:
                issues.append(_issue("CMP-MOT-OV", "error", ["drive_motor", "power_source", "motor_driver"],
                                     f"모터 최대 전압 {mot['v_max']} V 보다 높은 {v_hi:.1f} V 가 걸립니다."))
            if v_lo < mot["v_min"]:
                issues.append(_issue("CMP-MOT-UV", "warning", ["drive_motor", "power_source"],
                                     f"배터리가 닳으면 모터 전압이 {v_lo:.1f} V 로 최소 {mot['v_min']} V 보다 낮아집니다."))
            at = sizing.motor_at_voltage(mot["stall_torque_kgcm"], mot["no_load_rpm"], mot["v_nom"], round(v_nom, 3))
            calcs.append({"fn": "calc.motor_at_voltage", "inputs": at["inputs"], "output": at["value"]})
            need = ctx.get("drive")
            if need:
                tq, rpm = at["value"]["stall_torque_kgcm"], at["value"]["no_load_rpm"]
                margins["drive_torque"] = round(tq / need["torque_kgcm_min"], 3)
                margins["drive_rpm"] = round(rpm / need["no_load_rpm_min"], 3)
                if tq < need["torque_kgcm_min"]:
                    issues.append(_issue("CMP-MOT-TQ", "error", ["drive_motor", "power_source", "motor_driver"],
                                         f"모터 토크 {tq:.2f} kg·cm < 필요 {need['torque_kgcm_min']:.2f} kg·cm"))
                if rpm < need["no_load_rpm_min"]:
                    issues.append(_issue("CMP-MOT-RPM", "error", ["drive_motor", "power_source", "motor_driver"],
                                         f"모터 회전수 {rpm:.0f} rpm < 필요 {need['no_load_rpm_min']:.0f} rpm"))
            stall_at = mot["stall_a"] * v_nom / mot["v_nom"]
            i_avg += n_mot * mot["run_a"]
            i_sustained += n_mot * mot["run_a"]
            i_peak += n_mot * stall_at
            if drv and stall_at > drv["i_peak_a"]:
                issues.append(_issue("CMP-DRV-PEAK", "warning", ["motor_driver", "drive_motor"],
                                     f"모터 정지 전류 {stall_at:.1f} A 가 드라이버 순간 한계 {drv['i_peak_a']} A 를 넘습니다."))
        if drv:
            derived["driver_qty"] = math.ceil(n_mot / drv["channels"])
            if mot["run_a"] > drv["i_cont_a"]:
                issues.append(_issue("CMP-DRV-CONT", "error", ["motor_driver", "drive_motor"],
                                     f"모터 동작 전류 {mot['run_a']} A > 드라이버 연속 {drv['i_cont_a']} A"))
    if drv:
        if batt and not (drv["vm_min"] <= batt["v_min"] and batt["v_max"] <= drv["vm_max"]):
            issues.append(_issue("CMP-DRV-VM", "error", ["motor_driver", "power_source"],
                                 f"배터리 {batt['v_min']}~{batt['v_max']} V 가 드라이버 모터 전원 범위 "
                                 f"{drv['vm_min']}~{drv['vm_max']} V 밖입니다."))
        if ctrl and not (drv["logic_min"] <= logic_v <= drv["logic_max"]):
            issues.append(_issue("CMP-DRV-LOGIC", "error", ["motor_driver", "controller"],
                                 f"제어 보드 논리 {logic_v} V 를 드라이버가 받지 못합니다."))

    # ---------- 로직 레일 부하 (5 V)
    logic_i = 0.0
    for role in ("controller",) + SIGNAL_ROLES + ("vision", "vision_compute"):
        s = _sp(sel, role)
        if not s:
            continue
        if role == "vision_compute" and not s.get("accepts_5v_rail", True):
            issues.append(_issue("CMP-VIS-PWR", "warning", ["vision_compute"],
                                 "인식용 보드가 5 V 레일로 동작하지 않습니다. 별도 전원 어댑터가 필요합니다."))
            continue
        logic_i += _q(sel, role) * s.get("i_typ_a", s.get("i_a", 0.0))
    logic_i += extra_logic_a
    derived["logic_rail_a"] = round(logic_i, 4)
    i_avg += to_batt(logic_i, LOGIC_RAIL_V)
    i_sustained += to_batt(logic_i, LOGIC_RAIL_V)
    i_peak += to_batt(logic_i * LOGIC_MARGIN, LOGIC_RAIL_V)

    def check_reg(role: str, s: dict[str, Any], v_out: float, i_need: float) -> int:
        """강압 레귤레이터 검사. 필요한 개수를 돌려준다."""
        if not (s["vout_min"] <= v_out <= s["vout_max"]):
            issues.append(_issue("CMP-REG-VOUT", "error", [role], f"{v_out} V 를 낼 수 없습니다."))
        if batt:
            if batt["v_min"] < max(s["vin_min"], v_out + s["dropout_v"]):
                issues.append(_issue("CMP-REG-DROPOUT", "error", [role, "power_source"],
                                     f"배터리 최저 {batt['v_min']} V 로는 {v_out} V 를 만들 수 없습니다 "
                                     f"(입력 최소 {max(s['vin_min'], v_out + s['dropout_v']):.1f} V 필요, 드롭아웃 포함)."))
            if batt["v_max"] > s["vin_max"]:
                issues.append(_issue("CMP-REG-VIN", "error", [role, "power_source"],
                                     f"배터리 최고 {batt['v_max']} V 가 입력 최대 {s['vin_max']} V 를 넘습니다."))
        qty = max(1, math.ceil(i_need / s["i_cont_a"]))
        margins[f"{role}_current"] = round(s["i_cont_a"] * qty / i_need, 3) if i_need else 99.0
        return qty

    reg = _sp(sel, "power_regulation")
    if reg:
        q = check_reg("power_regulation", reg, LOGIC_RAIL_V, logic_i * LOGIC_MARGIN)
        if q > 1:
            issues.append(_issue("CMP-REG-I", "error", ["power_regulation"],
                                 f"로직 레일 {logic_i * LOGIC_MARGIN:.2f} A (여유 포함) > 레귤레이터 {reg['i_cont_a']} A"))

    # ---------- 서보 + 서보 전원 레일
    srv, sp = _sp(sel, "servo"), _sp(sel, "servo_power")
    if srv:
        n = _q(sel, "servo")
        v_rail = 6.0 if srv["v_max"] >= 6.0 else 5.0
        derived["servo_rail_v"] = v_rail
        tq = sizing.servo_torque_at(srv["torque_kgcm"], v_rail)
        need = ctx.get("servo")
        if need:
            margins["servo_torque"] = round(tq / need["torque_kgcm_min"], 3)
            if tq < need["torque_kgcm_min"]:
                issues.append(_issue("CMP-SRV-TQ", "error", ["servo"],
                                     f"서보 토크 {tq:.1f} kg·cm (@{v_rail} V) < 필요 {need['torque_kgcm_min']:.1f} kg·cm"))
        rail = sizing.servo_rail_current(srv["stall_a"], srv["run_a"], n)
        calcs.append({"fn": "calc.servo_rail_current", "inputs": rail["inputs"], "output": rail["value"]})
        derived["servo_rail_a"] = rail["value"]
        if sp:
            q = check_reg("servo_power", sp, v_rail, rail["value"])
            derived["servo_power_qty"] = q
            if q > 3:
                issues.append(_issue("CMP-SRV-RAIL", "warning", ["servo_power"],
                                     f"서보 전원 모듈이 {q}개 필요합니다. 더 큰 전원을 검토하세요."))
        i_avg += to_batt(n * srv["run_a"], v_rail)
        i_sustained += to_batt(n * srv["run_a"], v_rail)
        i_peak += to_batt(rail["value"], v_rail)

    # ---------- 브러시리스 모터·추진기·ESC
    bldc, thr, esc = _sp(sel, "bldc_motor"), _sp(sel, "thruster"), _sp(sel, "esc")
    cells = batt.get("cells") if batt else None
    for role, m in (("bldc_motor", bldc), ("thruster", thr)):
        if m and batt and not (m["cells_min"] <= cells <= m["cells_max"]):
            issues.append(_issue("CMP-PROP-CELLS", "error", [role, "power_source"],
                                 f"{cells}S 배터리는 {m['cells_min']}~{m['cells_max']}S 용 모터에 맞지 않습니다."))
    if bldc and batt:
        n = _q(sel, "bldc_motor")
        t_max = bldc["thrust_g"].get(str(cells))
        need = ctx.get("thrust")
        if need:
            if t_max is None or t_max < need["thrust_g_min"]:
                issues.append(_issue("CMP-PROP-THRUST", "error", ["bldc_motor", "power_source"],
                                     f"모터당 최대 추력 {t_max} g < 필요 {need['thrust_g_min']} g"))
            else:
                margins["thrust"] = round(t_max / need["thrust_g_min"], 3)
        if t_max:
            hov = sizing.hover_current(bldc["i_max_a"], ctx.get("mass_kg", 1.0) * 1000 / n, t_max)
            calcs.append({"fn": "calc.hover_current", "inputs": hov["inputs"], "output": hov["value"]})
            i_avg += n * hov["value"]
        i_peak += n * bldc["i_max_a"]
        i_sustained += n * bldc["i_max_a"] * SUSTAINED_FRAC
    if thr:
        n = _q(sel, "thruster")
        i_avg += n * thr["i_max_a"] * THRUSTER_AVG_DUTY
        i_peak += n * thr["i_max_a"]
        i_sustained += n * thr["i_max_a"] * SUSTAINED_FRAC
    if esc:
        if batt and not (esc["cells_min"] <= cells <= esc["cells_max"]):
            issues.append(_issue("CMP-ESC-CELLS", "error", ["esc", "power_source"], f"ESC 가 {cells}S 를 지원하지 않습니다."))
        load = bldc or thr
        if load and load["i_max_a"] > esc["i_cont_a"]:
            issues.append(_issue("CMP-ESC-I", "error", ["esc"], f"모터 최대 {load['i_max_a']} A > ESC {esc['i_cont_a']} A"))
        if thr and sel["thruster"]["part"].get("tags", {}).get("needs_bidirectional_esc") and not esc["bidirectional"]:
            issues.append(_issue("CMP-ESC-DIR", "error", ["esc", "thruster"], "추진기는 양방향 ESC 가 필요합니다."))

    # ---------- 배터리 전류·용량
    derived["i_avg_a"] = round(i_avg, 4)
    derived["i_peak_a"] = round(i_peak, 4)
    derived["i_sustained_a"] = round(max(i_avg, i_sustained), 4)
    if batt:
        if i_peak > batt["max_a"]:
            issues.append(_issue("CMP-BAT-I", "error", ["power_source"],
                                 f"순간 최대 전류 {i_peak:.1f} A > 배터리 방전 한계 {batt['max_a']} A"))
        else:
            margins["battery_current"] = round(batt["max_a"] / i_peak, 3) if i_peak else 99.0
        rt = ctx.get("runtime_min")
        if rt:
            cap = sizing.battery_requirements(round(i_avg, 4), rt)
            calcs.append({"fn": "calc.battery_requirements", "inputs": cap["inputs"], "output": cap["value"]})
            need_mah = cap["value"]["capacity_mah_min"]
            derived["capacity_mah_min"] = need_mah
            margins["battery_capacity"] = round(batt["capacity_mah"] / need_mah, 3) if need_mah else 99.0
            if batt["capacity_mah"] < need_mah:
                issues.append(_issue("CMP-BAT-CAP", "error", ["power_source"],
                                     f"배터리 {batt['capacity_mah']} mAh < 필요 {need_mah:.0f} mAh ({rt}분)"))
    prot = _sp(sel, "power_protection")
    if prot and batt:
        f = sizing.fuse_rating(derived["i_sustained_a"], prot["fuse_ratings_a"])
        calcs.append({"fn": "calc.fuse_rating", "inputs": f["inputs"], "output": f["value"]})
        derived["fuse_a"] = f["value"]
        if f["value"] is None or f["value"] > batt["max_a"]:
            issues.append(_issue("CMP-FUSE", "error", ["power_protection", "power_source"],
                                 "배터리 한계 안에서 맞는 퓨즈 정격이 없습니다."))

    # ---------- 센서·통신 공급 전압과 논리 레벨
    i2c: list[tuple[str, list[int], bool]] = []
    for role in SIGNAL_ROLES:
        s = _sp(sel, role)
        if not s or "supply_min" not in s:
            continue
        ok5, ok3 = s["supply_min"] <= 5.0 <= s["supply_max"], s["supply_min"] <= 3.3 <= s["supply_max"]
        # 둘 다 되면 제어 보드 논리 전압 쪽 레일 (E5 wiring.logic_rail_for 와 같은 규칙)
        rail = 3.3 if ok3 and (logic_v < 5.0 or not ok5) else (5.0 if ok5 else None)
        if rail is None:
            issues.append(_issue("CMP-SNS-SUPPLY", "error", [role], f"{role} 공급 전압 범위에 맞는 레일(5 V/3.3 V)이 없습니다."))
            continue
        out_v = s.get("out_logic_v") or (rail if s.get("out_follows_supply") else None)
        if out_v and out_v > logic_v + 0.3:
            issues.append(_issue("CMP-LVL", "warning", [role, "controller"],
                                 f"{role} 출력 {out_v} V 가 제어 보드 {logic_v} V 핀에 들어갑니다. 레벨 변환(또는 분압)이 필요합니다 (E5)."))
        if s.get("bus") == "i2c":
            for _ in range(_q(sel, role)):
                i2c.append((role, list(s.get("i2c_addr", [])), bool(s.get("i2c_addr_programmable"))))
    if i2c and not _assign_i2c(i2c):
        issues.append(_issue("CMP-I2C-ADDR", "error", sorted({d[0] for d in i2c}),
                             "같은 I2C 버스에서 주소가 겹칩니다 (주소를 바꿀 수 없는 센서끼리)."))

    # ---------- 유도성 부하 드라이버
    ld = _sp(sel, "load_driver")
    if ld:
        if ld["gate_full_on_v"] > logic_v:
            issues.append(_issue("CMP-LD-GATE", "error", ["load_driver", "controller"],
                                 f"MOSFET 이 완전히 켜지려면 {ld['gate_full_on_v']} V 가 필요한데 제어 보드는 {logic_v} V 입니다."))
        if not ld.get("flyback_diode"):
            issues.append(_issue("CMP-LD-FLYBACK", "warning", ["load_driver"],
                                 "모듈에 환류 다이오드가 없습니다. 부하 양단에 다이오드를 따로 다세요."))

    # ---------- 카메라 인식
    cam, vc = sel.get("vision"), sel.get("vision_compute")
    if cam and vc and vc["part"]["tags"].get("tier") not in cam["part"]["tags"].get("for_tiers", []):
        issues.append(_issue("CMP-VIS-CAM", "error", ["vision", "vision_compute"], "카메라가 인식용 보드와 맞지 않습니다."))

    # ---------- 차체·프레임 장착
    ch = sel.get("chassis")
    if ch and sel.get("drive_motor"):
        fam = sel["drive_motor"]["part"]["tags"].get("family")
        if fam not in ch["part"]["tags"].get("fits_motor_family", []):
            issues.append(_issue("CMP-CH-FIT", "warning", ["chassis", "drive_motor"],
                                 "차체 키트가 이 모터용이 아닙니다. 모터 브래킷을 따로 만들어야 합니다 (E6)."))
    fr = sel.get("frame")
    if fr and sel.get("bldc_motor"):
        if sel["bldc_motor"]["part"]["tags"].get("frame") not in fr["part"]["tags"].get("fits_motor_frame", []):
            issues.append(_issue("CMP-FRAME-FIT", "warning", ["frame", "bldc_motor"], "프레임과 모터·프롭 크기가 맞지 않습니다."))

    return {"issues": issues, "margins": margins, "derived": derived, "calcs": calcs}
