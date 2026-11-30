"""E5 배선 서비스 — wiring.power_tree / wiring.solve_pins / erc.run / wiring.render / pin_map.

조사 보고서 반영:
  - 정본은 자체 JSON 넷리스트(그래프의 Net·Rail·Binding). KiCad 등은 나중에 내보내기 형식으로만.
  - 핀 배정은 제약 충족 문제. 보고서 권장은 OR-Tools CP-SAT(9.15 고정)이지만, 핀 60개 이하라
    여기서는 결정론적 백트래킹으로 푼다 (같은 입력 → 같은 출력). 규모가 커지면 CP-SAT 로 바꾼다.
  - 전기 규칙은 직접 쓴다 (KiCad ERC 는 전압·전류·버스를 보지 않음). 위반은 치명·중대·경미로 나누고,
    치명·중대가 0일 때만 통과 (CircuitLM 방식).
  - 초보자용 도면은 회로도보다 "어느 핀에서 어느 핀으로"가 보이는 포트 다이어그램 + 연결표.
    넷마다 전선 색을 정해 단계에 인쇄한다.

핀 참조 표기: "<PartInstance ID>.<핀>", 같은 부품 여러 개면 "<ID>#<k>.<핀>" (k 는 1부터).
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import compat

DATA = Path(__file__).resolve().parent.parent / "data"
REG_EFF = 0.85
DEFAULT_WIRE_MM = 200
VDROP_LIMIT = 0.03            # 레일 전압의 3%
I2C_MAX_MM = 1000

# AWG: (허용 전류 A — 섀시 배선 근사, 저항 Ω/m)
AWG = [(24, 1.0, 0.084), (22, 2.0, 0.053), (20, 3.5, 0.033), (18, 5.0, 0.021), (16, 10.0, 0.013),
       (14, 15.0, 0.0083), (12, 25.0, 0.0052), (10, 40.0, 0.0033), (8, 55.0, 0.0021), (6, 75.0, 0.0013)]
LEVEL_ADAPTERS = {"voltage_divider", "level_shifter"}   # 논리 레벨을 실제로 바꾸는 어댑터 (풀업은 아님)
COLORS = {"VBAT": "red", "5V": "orange", "3V3": "purple", "SERVO": "pink", "GND": "black", "BAT_RAW": "red",
          "i2c_sda": "blue", "i2c_scl": "yellow", "pwm": "white", "dout": "green", "din": "gray", "int": "gray",
          "ain": "brown", "dio": "green", "uart": "cyan", "spi": "teal", "motor": "white", "phase": "white",
          "csi": "gray", "load": "red"}   # 값은 모두 실제 색 이름 (E9 배선 단계가 그대로 인쇄)
OUT_NEEDS = {"dout", "pwm", "i2c_sda", "i2c_scl", "uart_tx", "spi_sck", "spi_mosi", "dio"}
GRADE = {"error": "major", "warning": "minor"}


# ------------------------------------------------------------------ 데이터
@lru_cache(maxsize=None)
def board(catalog_id: str | None) -> dict[str, Any] | None:
    if not catalog_id:          # AI 제안 부품은 카탈로그 ID 가 없다
        return None
    f = DATA / "boards" / f"{catalog_id.split('/')[-1]}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


@lru_cache(maxsize=1)
def _part_pins() -> dict[str, Any]:
    return json.loads((DATA / "wiring" / "part_pins.json").read_text(encoding="utf-8"))["parts"]


def part_pins(catalog_id: str) -> dict[str, Any] | None:
    return _part_pins().get(catalog_id)


# AI 제안 부품 핀 function (e3_parts.PIN_FUNCTIONS) → part_pins 형식. 방향은 부품 기준 (digital_out = 부품이 내보냄
# → 보드는 입력 din). SPI 는 part_pins 에 버스 형식이 없어 아직 미지원.
AI_POWER = {"vcc": "logic", "vin": "logic", "v_motor": "motor", "v_servo": "servo", "gnd": "gnd"}
AI_SIGNAL = {"digital_out": "din", "digital_in": "dout", "digital_io": "dio", "interrupt": "int", "pwm": "pwm",
             "analog_out": "ain"}
AI_NOTE = "실물의 인쇄 표기를 확인하세요"
_SPI_NAMES = ("MOSI", "MISO", "SCK", "SCLK", "CS", "SS", "SDO", "SDI", "NCS")


def pins_for(inst: dict[str, Any]) -> dict[str, Any] | None:
    """부품 인스턴스의 핀 정보 (part_pins 형식). 카탈로그 부품은 part_pins.json, AI 제안 부품은 AI 가 준 pins 를
    바꿔 쓴다 (핀이 없으면 None). 못 바꾼 핀은 "unmapped": [{"pin", "why"}] 에 남긴다 (배선 계획이 경고로)."""
    if inst.get("catalog_id"):
        return part_pins(inst["catalog_id"])
    pins = [p for p in inst.get("pins") or [] if isinstance(p, dict) and p.get("name")]
    if inst.get("origin") != "ai_proposed" or not pins:
        return None
    out: dict[str, Any] = {"power": [], "signals": [], "bus": {}, "unmapped": [], "ai": True}
    by_fn: dict[str, str] = {}
    for p in pins:
        name, fn = str(p["name"]), p.get("function")
        if fn in AI_POWER:
            out["power"].append({"pin": name, "rail": AI_POWER[fn]})
        elif fn in AI_SIGNAL:
            out["signals"].append({"pin": name, "need": AI_SIGNAL[fn]})
        elif fn in ("sda", "scl", "uart_tx", "uart_rx"):
            by_fn.setdefault(fn, name)
        else:
            spi = name.upper().lstrip("/").strip() in _SPI_NAMES or "spi" in str(fn).lower()
            out["unmapped"].append({"pin": name, "why": "SPI 미지원" if spi else f"모르는 기능 ({fn})"})
    if "sda" in by_fn and "scl" in by_fn:
        out["bus"]["i2c"] = [by_fn["sda"], by_fn["scl"]]
    elif "sda" in by_fn or "scl" in by_fn:
        out["unmapped"] += [{"pin": by_fn[f], "why": "I2C 는 SDA·SCL 이 함께 있어야 함"} for f in ("sda", "scl") if f in by_fn]
    if "uart_tx" in by_fn and "uart_rx" in by_fn:
        lv = next((s.get("value") for s in inst.get("key_specs") or []
                   if isinstance(s, dict) and s.get("key") in ("logic_v", "io_v") and isinstance(s.get("value"), (int, float))), None)
        out["bus"]["uart"] = {"tx": by_fn["uart_tx"], "rx": by_fn["uart_rx"], "level": lv or 3.3}
    elif "uart_tx" in by_fn or "uart_rx" in by_fn:
        out["unmapped"] += [{"pin": by_fn[f], "why": "UART 는 TX·RX 가 함께 있어야 함"} for f in ("uart_tx", "uart_rx")
                            if f in by_fn]
    return out


def gauge_for(i_a: float) -> int:
    """허용 전류가 i_a 이상인 가장 가는 선. 표의 가장 굵은 선으로도 모자라면 가장 굵은 선을 돌려주고
    ERC(ERC-WIRE-I)가 잡는다."""
    return next((g for g, amp, _r in AWG if amp >= i_a), AWG[-1][0])


def ampacity(gauge: int) -> float | None:
    return next((a for g, a, _r in AWG if g == gauge), None)


def ohm_per_m(gauge: int) -> float:
    return next(r for g, _a, r in AWG if g == gauge)


def refs(inst: dict[str, Any]) -> list[str]:
    q = int(inst.get("qty", 1))
    return [inst["id"]] if q == 1 else [f"{inst['id']}#{k}" for k in range(1, q + 1)]


def base_id(ref: str) -> str:
    return ref.split(".")[0].split("#")[0]


def _specs(inst: dict[str, Any]) -> dict[str, Any]:
    return (inst.get("snapshot") or {}).get("specs", {})


def supply_range(inst: dict[str, Any], logic: bool = False) -> tuple[float, float] | None:
    """공급 전압 범위. logic=True 면 로직 전원 핀(VCC) 기준 — 모터 드라이버처럼 logic_min/max 가 따로 있으면
    그것을 쓴다 (VM 범위를 로직 핀에 쓰면 TB6612 의 VCC 가 5 V 에 물려 3.3 V 입력이 HIGH 로 인식되지 않음)."""
    s = _specs(inst)
    if logic and "logic_min" in s and "logic_max" in s:
        return float(s["logic_min"]), float(s["logic_max"])
    for lo, hi in (("supply_min", "supply_max"), ("vm_min", "vm_max"), ("vin_min", "vin_max"), ("v_min", "v_max")):
        if lo in s and hi in s:
            return float(s[lo]), float(s[hi])
    if inst.get("role") in ("controller", "vision_compute") and s.get("accepts_5v_rail"):
        return 4.75, 5.25
    return None


def logic_rail_for(inst: dict[str, Any], prefer_v: float = 5.0) -> str | None:
    """로직 전원 핀을 물릴 레일. 5 V·3.3 V 둘 다 되면 제어 보드 논리 전압(prefer_v) 쪽을 고른다
    (3.3 V 보드에서 5 V 로 물리면 출력이 5 V 가 되어 레벨 변환이 필요해지고, 1-Wire 같은 양방향 선은 분압으로 못 고침)."""
    r = supply_range(inst, logic=True)
    if r is None:
        return "5V"
    ok5, ok3 = r[0] <= 5.0 <= r[1], r[0] <= 3.3 <= r[1]
    if ok3 and (prefer_v < 5.0 or not ok5):
        return "3V3"
    return "5V" if ok5 else None


# ------------------------------------------------------------------ 핀 배정 (제약 충족)
def solve_pins(brd: dict[str, Any], demands: list[dict[str, Any]], reserved: set[str]) -> dict[str, Any]:
    """demands: [{"key": 핀 참조, "need": dout|din|int|pwm|ain|dio}]. 각 보드 핀은 한 번만.
    1차: 스트래핑 핀·ADC2(와이파이 보드의 아날로그 입력) 제외. 안 되면 2차에서 스트래핑 허용(경고)."""
    pins = [p for p in brd["pins"] if not p.get("reserved") and p["name"] not in reserved]

    def cands(need: str, allow_strap: bool) -> list[str]:
        out = []
        for p in pins:
            cap = {"dio": "dout"}.get(need, need)
            if cap not in p["caps"]:
                continue
            if need in OUT_NEEDS and p.get("input_only"):
                continue
            if need == "ain" and brd.get("wifi") and p.get("adc2"):
                continue
            if p.get("strapping") and not allow_strap:
                continue
            out.append(p["name"])
        return out

    strap_pins = {p["name"] for p in brd["pins"] if p.get("strapping")}
    for allow_strap in (False, True):
        cs = [cands(d["need"], allow_strap) for d in demands]
        if allow_strap:   # 스트래핑 핀은 마지막 수단: 후보 목록 뒤로 (안정 정렬이라 나머지 순서는 그대로)
            cs = [sorted(c, key=lambda n: n in strap_pins) for c in cs]
        order = sorted(range(len(demands)), key=lambda i: (len(cs[i]), i))
        owner: dict[str, int] = {}   # 보드 핀 -> 수요 번호

        # 이분 매칭 (증가 경로). 예전 백트래킹은 핀이 모자라면 순열 전체를 돌아 멈춘 것처럼 보였다.
        # 빈 핀을 먼저 고르므로 탐욕 배정이 되는 경우 결과는 예전과 같다 (결정론적).
        def augment(i: int, seen: set[str]) -> bool:
            for pin in cs[i]:
                if pin not in owner:
                    owner[pin] = i
                    return True
            for pin in cs[i]:
                if pin in seen:
                    continue
                seen.add(pin)
                if augment(owner[pin], seen):
                    owner[pin] = i
                    return True
            return False

        if all(augment(i, set()) for i in order):
            pin_of = {i: pin for pin, i in owner.items()}
            assign = {demands[i]["key"]: pin_of[i] for i in order}
            strap = sorted(v for v in assign.values() if v in strap_pins)
            return {"ok": True, "assign": assign, "strapping_used": strap}
    short = {}
    for d in demands:
        short[d["need"]] = short.get(d["need"], 0) + 1
    return {"ok": False, "assign": {}, "needs": short}


# ------------------------------------------------------------------ 배선 계획 (전원 트리 + 넷)
def build_plan(insts: list[dict[str, Any]], derived: dict[str, Any],
               placements: dict[str, list[float]] | None = None) -> dict[str, Any]:
    """PartInstance 목록에서 Rail·Net·Binding 계획을 만든다 (순수 함수)."""
    by_role: dict[str, list[dict[str, Any]]] = {}
    for i in insts:
        by_role.setdefault(i["role"], []).append(i)
    one = lambda r: (by_role.get(r) or [None])[0]  # noqa: E731
    ctrl, batt, prot = one("controller"), one("power_source"), one("power_protection")
    issues: list[dict[str, Any]] = []
    nets: dict[str, dict[str, Any]] = {}
    bindings: list[dict[str, Any]] = []
    placements = placements or {}

    def issue(rule: str, sev: str, targets: list[str], msg: str) -> None:
        issues.append({"rule_id": rule, "severity": sev, "grade": GRADE[sev], "targets": sorted(set(targets)),
                       "message": msg})

    def net(name: str, cls: str, rail: str | None = None, protocol: str | None = None, color: str | None = None,
            **extra: Any) -> dict[str, Any]:
        if name not in nets:
            # color 는 넷 종류 이름("motor"·"uart" 등)으로 올 수 있으므로 실제 색 이름으로 바꾼다
            real = COLORS.get(color, color) if color else COLORS.get(name, "white")
            nets[name] = {"name": name, "cls": cls, "members": [], "rail": rail, "protocol": protocol,
                          "wire": {"color": real}, **extra}
        return nets[name]

    def add(name: str, member: str) -> None:
        if member not in nets[name]["members"]:
            nets[name]["members"].append(member)

    if ctrl is None:
        return {"ok": False, "rails": [], "nets": [], "bindings": [],
                "issues": [{"rule_id": "E5-NO-CTRL", "severity": "error", "grade": "critical", "targets": [],
                            "message": "제어 보드가 없어 배선을 만들 수 없습니다."}]}
    brd = board(ctrl["catalog_id"])
    if brd is None:
        issue("E5-NO-BOARD", "error", [ctrl["id"]], f"{ctrl['name']} 의 핀 표가 없습니다 (data/boards). 사람이 추가해야 합니다.")
        return {"ok": False, "rails": [], "nets": [], "bindings": [], "issues": issues}
    logic_v = brd["logic_v"]
    mcu = lambda pin: f"{ctrl['id']}.{pin}"  # noqa: E731

    # ---------- 전원 트리
    rails: dict[str, dict[str, Any]] = {}
    gnd = net("GND", "ground", "GND")
    add("GND", mcu(brd["gnd"]))
    if batt:
        bp = part_pins(batt["catalog_id"]) or {"battery": ["+", "-"]}
        bs = _specs(batt)
        add("GND", f"{batt['id']}.{bp['battery'][1]}")
        if prot:
            net("BAT_RAW", "power", None)
            add("BAT_RAW", f"{batt['id']}.{bp['battery'][0]}")
            add("BAT_RAW", f"{prot['id']}.IN")
            net("VBAT", "power", "VBAT")
            add("VBAT", f"{prot['id']}.OUT")
        else:
            net("VBAT", "power", "VBAT")
            add("VBAT", f"{batt['id']}.{bp['battery'][0]}")
        rails["VBAT"] = {"name": "VBAT", "nominal_v": bs.get("v_nom"), "v_range": [bs.get("v_min"), bs.get("v_max")],
                         "source": batt["id"], "i_max": min(bs.get("max_a", 0), derived.get("fuse_a") or 1e9),
                         "loads": [], "protection": {"fuse_a": derived.get("fuse_a"), "part": prot["id"]} if prot else None}
    regs = by_role.get("power_regulation", [])
    if regs:
        r = regs[0]
        rs = _specs(r)
        add("GND", f"{r['id']}.IN-")
        add("GND", f"{r['id']}.OUT-")
        net("5V", "power", "5V")
        add("5V", f"{r['id']}.OUT+")
        if "VBAT" in nets:
            add("VBAT", f"{r['id']}.IN+")
        rails["5V"] = {"name": "5V", "nominal_v": 5.0, "source": r["id"], "i_max": rs.get("i_cont_a", 0), "loads": [],
                       "protection": None, "reg": {"vout": 5.0, "dropout_v": rs.get("dropout_v"), "vin_min": rs.get("vin_min")}}
    net("5V", "power", "5V")
    add("5V", mcu(brd["power_in"]))
    ro = brd["rail_out"]
    rails["3V3"] = {"name": "3V3", "nominal_v": ro["v"], "source": ctrl["id"], "i_max": ro["i_max"], "loads": [],
                    "protection": None}
    net("3V3", "power", "3V3")
    add("3V3", mcu(ro["pin"]))
    sp = by_role.get("servo_power", [])
    if sp:
        v_srv = derived.get("servo_rail_v", 6.0)
        net("SERVO", "power", "SERVO")
        for ref in refs(sp[0]):
            add("SERVO", f"{ref}.OUT+")
            add("VBAT", f"{ref}.IN+") if "VBAT" in nets else None
            add("GND", f"{ref}.IN-")
            add("GND", f"{ref}.OUT-")
        rails["SERVO"] = {"name": "SERVO", "nominal_v": v_srv, "source": sp[0]["id"],
                          "i_max": _specs(sp[0]).get("i_cont_a", 0) * int(sp[0].get("qty", 1)), "loads": [],
                          "protection": None, "reg": {"vout": v_srv, "dropout_v": _specs(sp[0]).get("dropout_v"),
                                                      "vin_min": _specs(sp[0]).get("vin_min")}}

    def load(rail: str, part: dict[str, Any], i_a: float, i_peak: float | None = None) -> None:
        if rail in rails:
            entry = {"part": part["id"], "i_a": round(i_a, 4), "i_peak_a": round(i_peak or i_a, 4)}
            if part.get("origin") == "ai_proposed":
                entry["estimate"] = True           # AI 제안 부품의 전류는 추정 → 레일도 추정으로 표시 (E5)
            rails[rail]["loads"].append(entry)

    load("5V", ctrl, _specs(ctrl).get("i_typ_a", 0.05))

    # ---------- 부품별 전원 핀
    demands: list[dict[str, Any]] = []
    meta: dict[str, dict[str, Any]] = {}     # 핀 참조 -> {need, level, part, adapter}
    i2c_devs: list[str] = []
    i2c_names: dict[str, list[str]] = {}     # 부품 핀 참조 -> [SDA 핀 이름, SCL 핀 이름]
    spi_devs: list[str] = []
    uart_devs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    motors = by_role.get("drive_motor", [])
    motor_refs = [ref for m in motors for ref in refs(m)]
    phase_loads = [ref for r in ("bldc_motor", "thruster") for p in by_role.get(r, []) for ref in refs(p)]
    esc_refs = [ref for p in by_role.get("esc", []) for ref in refs(p)]

    for inst in insts:
        if inst["role"] in ("controller", "power_source", "power_protection", "power_regulation", "servo_power"):
            continue
        pp = pins_for(inst)
        if pp is None and inst.get("origin") == "ai_proposed":
            # AI 제안 부품에 핀 정보가 없으면 배선 전체를 막지 않고 이 부품만 빼고 알린다
            issue("E5-AI-NO-PINS", "warning", [inst["id"]],
                  f"{inst['name']}: AI 제안 부품이라 핀 정보가 없어 배선에서 뺐습니다. 실물 핀 표기를 보고 직접 연결하세요.")
            continue
        if pp and pp.get("unmapped"):
            issue("E5-AI-PIN-UNKNOWN", "warning", [inst["id"]],
                  f"{inst['name']}: 배선에 넣지 못한 핀 — " +
                  ", ".join(f"{u['pin']} ({u['why']})" for u in pp["unmapped"]) + ". 직접 연결하세요.")
        if pp is None:
            issue("E5-NO-PINS", "error", [inst["id"]], f"{inst['name']} 의 핀 정보가 없습니다 (data/wiring/part_pins.json).")
            continue
        s = _specs(inst)
        for ref in refs(inst):
            for pw in pp.get("power", []):
                member = f"{ref}.{pw['pin']}"
                if pw["rail"] == "gnd":
                    add("GND", member)
                elif pw["rail"] == "motor":
                    if "VBAT" in nets:
                        add("VBAT", member)
                elif pw["rail"] == "servo":
                    if "SERVO" in nets:
                        add("SERVO", member)
                        load("SERVO", inst, s.get("run_a", 0), s.get("stall_a"))
                    else:
                        add("5V", member)   # 서보 전원 블록이 없으면 ERC 가 잡는다
                        load("5V", inst, s.get("run_a", 0), s.get("stall_a"))
                elif pw["rail"] == "logic":
                    rail = logic_rail_for(inst, logic_v)
                    if rail is None:
                        issue("E5-NO-RAIL", "error", [inst["id"]], f"{inst['name']} 공급 전압에 맞는 레일이 없습니다.")
                        continue
                    add(rail, member)
                    i_ai = compat.sizing.ai_current_a(inst) if inst.get("origin") == "ai_proposed" else None
                    load(rail, inst, i_ai if i_ai is not None else s.get("i_a", s.get("i_typ_a", 0.02)))
            for sig in pp.get("signals", []):
                key = f"{ref}.{sig['pin']}"
                level = sig.get("level")
                if level == "supply":
                    level = 5.0 if logic_rail_for(inst, logic_v) == "5V" else 3.3
                demands.append({"key": key, "need": sig["need"]})
                # in_level: 보드가 이 핀으로 내보내는 신호를 부품이 받을 수 있는 최대 논리 레벨 (양방향 dio 는 level 과 같음)
                meta[key] = {"need": sig["need"], "level": level, "part": inst["id"], "adapter": sig.get("adapter"),
                             "rail": logic_rail_for(inst, logic_v),
                             "in_level": sig.get("in_level", level if sig["need"] == "dio" else None)}
            for ch_i, ch in enumerate(pp.get("channels", [])):
                if ch_i >= len(motor_refs) and inst["role"] == "motor_driver":
                    break
                for pin, need in ch["pins"].items():
                    key = f"{ref}.{pin}"
                    demands.append({"key": key, "need": need})
                    meta[key] = {"need": need, "level": None, "part": inst["id"]}
            bus = pp.get("bus", {})
            if "i2c" in bus:
                i2c_devs.append(ref)
                if isinstance(bus["i2c"], list) and len(bus["i2c"]) == 2:
                    i2c_names[ref] = bus["i2c"]
            if "spi" in bus:
                spi_devs.append(ref)
            if "uart" in bus:
                uart_devs.append((ref, inst, bus["uart"]))

    # 모터 드라이버 출력 → 모터 (채널 하나에 모터 하나)
    drivers = [ref for d in by_role.get("motor_driver", []) for ref in refs(d)]
    chans = [(dref, ch) for dref in drivers
             for ch in (part_pins(next(i for i in insts if i["id"] == base_id(dref))["catalog_id"]) or {}).get("channels", [])]
    m_run = _specs(motors[0]).get("run_a", 0.3) if motors else 0
    for k, mref in enumerate(motor_refs):
        if k >= len(chans):
            issue("E5-DRV-CH", "error", [base_id(mref)], "모터 수보다 드라이버 채널이 적습니다.")
            break
        dref, ch = chans[k]
        mpins = (part_pins(motors[0]["catalog_id"]) or {"motor": ["M+", "M-"]})["motor"]
        for j in (0, 1):
            name = f"M{k + 1}{'+-'[j]}"
            net(name, "power", None, None, "motor")
            add(name, f"{dref}.{ch['out'][j]}")
            add(name, f"{mref}.{mpins[j]}")
            nets[name]["i_a"] = m_run
    for d in by_role.get("motor_driver", []):
        load("VBAT", d, m_run * len(motor_refs) / max(1, len(drivers)) * int(d.get("qty", 1)),
             _specs(motors[0]).get("stall_a", 0) * len(motor_refs) if motors else None)
    # ESC → 브러시리스 모터·추진기 (3상)
    for k, mref in enumerate(phase_loads):
        if k >= len(esc_refs):
            issue("E5-ESC-N", "error", [base_id(mref)], "모터 수보다 ESC 가 적습니다.")
            break
        mi = next(i for i in insts if i["id"] == base_id(mref))
        for ph in ("A", "B", "C"):
            name = f"ESC{k + 1}_{ph}"
            net(name, "power", None, None, "phase")
            add(name, f"{esc_refs[k]}.{ph}")
            add(name, f"{mref}.{ph}")
            nets[name]["i_a"] = _specs(mi).get("i_max_a", 10)
        load("VBAT", next(i for i in insts if i["id"] == base_id(esc_refs[k])),
             _specs(mi).get("i_max_a", 10) * compat.SUSTAINED_FRAC, _specs(mi).get("i_max_a", 10))
    # 부하 드라이버 출력 → 유도성 부하 (부품 미정이면 단자만)
    for ld in by_role.get("load_driver", []):
        pp = part_pins(ld["catalog_id"]) or {}
        if pp.get("load_out"):
            for j, pin in enumerate(pp["load_out"]):
                name = f"LOAD{'+-'[j]}"
                net(name, "power", None, None, "load")
                add(name, f"{ld['id']}.{pin}")
            if not _specs(ld).get("flyback_diode"):
                bindings.append({"a": f"{ld['id']}.{pp['load_out'][0]}", "b": f"{ld['id']}.{pp['load_out'][1]}",
                                 "adapter": "flyback_diode",
                                 "adapter_detail": {"part": "1N5819 또는 1N4007", "orientation": "캐소드를 + 쪽에"}})
            if not by_role.get("inductive_load") or not any(i["role"] == "inductive_load" for i in insts):
                issue("E5-LOAD-OPEN", "warning", [ld["id"]], "부하(펌프·릴레이) 부품이 정해지지 않아 출력 단자가 비어 있습니다.")
    # 카메라 → 인식 보드 (리본 케이블)
    for cam in by_role.get("vision", []):
        vc = one("vision_compute")
        if vc:
            net("CAM", "signal", None, "csi", "csi")
            add("CAM", f"{cam['id']}.CAM")
            add("CAM", f"{vc['id']}.CAM")
            load("5V", vc, 0)

    # ---------- 버스 예약 + UART
    reserved: set[str] = set()
    signal_assign: dict[str, str] = {}
    if i2c_devs:
        if not brd["i2c"]:
            issue("E5-NO-I2C", "error", [ctrl["id"]], "보드에 I2C 버스가 없습니다.")
        else:
            b = brd["i2c"][0]
            reserved |= {b["sda"], b["scl"]}
            for line, pin in (("SDA", b["sda"]), ("SCL", b["scl"])):
                name = f"I2C0_{line}"
                net(name, "signal", None, "i2c", COLORS[f"i2c_{line.lower()}"], mcu_pin=pin, mcu_fn=f"i2c_{line.lower()}")
                add(name, mcu(pin))
                for ref in i2c_devs:
                    pin_name = (i2c_names.get(ref) or ["SDA", "SCL"])[0 if line == "SDA" else 1]
                    add(name, f"{ref}.{pin_name}")
    if spi_devs:
        b = brd["spi"][0]
        reserved |= {b["sck"], b["mosi"], b["miso"]}
        for line in ("SCK", "MOSI", "MISO"):
            name = f"SPI0_{line}"
            net(name, "signal", None, "spi", "spi", mcu_pin=b[line.lower()], mcu_fn=f"spi_{line.lower()}")
            add(name, mcu(b[line.lower()]))
            for ref in spi_devs:
                add(name, f"{ref}.{line}")
    hw_uarts = list(brd["uart"])
    for ref, inst, u in uart_devs:
        if hw_uarts:
            hw = hw_uarts.pop(0)
            reserved |= {hw["tx"], hw["rx"]}
            pairs = ((f"{ref}.{u['rx']}", hw["tx"], "uart_tx"), (f"{ref}.{u['tx']}", hw["rx"], "uart_rx"))
            for member, pin, fn in pairs:
                name = member
                lvl = {"level_v": u.get("level")} if fn == "uart_rx" else {"in_level_v": u.get("level")}
                net(name, "signal", None, "uart", "uart", mcu_pin=pin, mcu_fn=fn, **lvl)
                add(name, mcu(pin))
                add(name, member)
        elif brd.get("software_uart"):
            demands.append({"key": f"{ref}.{u['rx']}", "need": "dout"})
            demands.append({"key": f"{ref}.{u['tx']}", "need": "din"})
            meta[f"{ref}.{u['rx']}"] = {"need": "dout", "level": None, "part": inst["id"], "proto": "uart",
                                        "in_level": u.get("level")}
            meta[f"{ref}.{u['tx']}"] = {"need": "din", "level": u.get("level"), "part": inst["id"], "proto": "uart"}
            issue("E5-SW-UART", "warning", [inst["id"]], f"{inst['name']}: 하드웨어 UART 가 없어 소프트웨어 시리얼로 연결합니다.")
        else:
            issue("E5-NO-UART", "error", [inst["id"]], f"{inst['name']}: 남은 UART 가 없습니다.")

    # ---------- 단일 신호 핀 배정
    solved = solve_pins(brd, demands, reserved)
    if not solved["ok"]:
        issue("E5-PINS", "error", [ctrl["id"]], f"제어 보드 핀이 모자랍니다 (필요: {solved['needs']}). 더 큰 보드가 필요합니다.")
    else:
        if solved["strapping_used"]:
            issue("ERC-STRAP", "warning", [ctrl["id"]],
                  f"부팅 설정(스트래핑) 핀을 씁니다: {', '.join(solved['strapping_used'])}. 부팅할 때 연결된 부품이 핀을 당기지 않는지 확인하세요.")
        for key, pin in solved["assign"].items():
            m = meta[key]
            proto = m.get("proto") or {"pwm": "pwm", "ain": "analog", "dio": "onewire"}.get(m["need"], "digital")
            extra = {"in_level_v": m["in_level"]} if m.get("in_level") and m["need"] in OUT_NEEDS else {}
            net(key, "signal", None, proto, COLORS.get(m["need"], "white"), mcu_pin=pin, mcu_fn=m["need"],
                level_v=m["level"] if m["need"] in ("din", "int", "dio", "ain") else None, **extra)
            add(key, mcu(pin))
            add(key, key)
            signal_assign[key] = pin
            if m.get("adapter") == "pullup_4k7":
                bindings.append({"a": mcu(pin), "b": key, "adapter": "pullup_4k7",
                                 "adapter_detail": {"r": "4.7kΩ", "to_rail": m.get("rail") or "3V3"}})

    # ---------- 논리 레벨 어댑터 (부품 5 V 출력 → 3.3 V 보드, 보드 5 V 출력 → 3.3 V 부품 입력)
    for n in nets.values():
        lv, inv = n.get("level_v"), n.get("in_level_v")
        hi_in = bool(lv and lv > logic_v + 0.3 and not brd.get("five_v_tolerant"))
        hi_out = bool(inv and logic_v > inv + 0.3)
        if not (hi_in or hi_out):
            continue
        part_member = next(m for m in n["members"] if not m.startswith(ctrl["id"] + "."))
        if n.get("mcu_fn") == "dio" or n.get("protocol") == "i2c":
            # 양방향 오픈 드레인 선(1-Wire·I2C)은 분압으로 못 고친다 → 양방향 레벨 변환 모듈
            other_v = lv if hi_in else inv
            bindings.append({"a": mcu(n["mcu_pin"]), "b": part_member, "adapter": "level_shifter",
                             "adapter_detail": {"part": "BSS138 양방향 레벨 변환 모듈",
                                                "lv": min(logic_v, other_v), "hv": max(logic_v, other_v)}})
        else:
            from_v = lv if hi_in else logic_v
            bindings.append({"a": mcu(n["mcu_pin"]), "b": part_member, "adapter": "voltage_divider",
                             "adapter_detail": {"r_top": "1kΩ", "r_bottom": "2kΩ", "from_v": from_v,
                                                "to_v": round(from_v * 2 / 3, 2)}})

    # ---------- 레일 전류 (전선 굵기보다 먼저: 레귤레이터 입력 전류까지 넣어야 배터리 선 굵기가 맞다)
    for r in rails.values():
        r["i_load"] = round(sum(l["i_a"] for l in r["loads"]), 4)
    if "3V3" in rails and "5V" in rails:   # 보드의 3.3 V 레귤레이터는 5 V 에서 전류를 끌어온다
        rails["5V"]["i_load"] = round(rails["5V"]["i_load"] + rails["3V3"]["i_load"], 4)
    # 레귤레이터 입력 전류를 VBAT 부하로 (출력 전력 / 효율)
    for name in ("5V", "SERVO"):
        if name in rails and "VBAT" in rails and rails["VBAT"]["nominal_v"]:
            r = rails[name]
            i_in = r["i_load"] * r["nominal_v"] / (rails["VBAT"]["nominal_v"] * REG_EFF)
            rails["VBAT"]["loads"].append({"part": r["source"], "i_a": round(i_in, 4), "i_peak_a": round(i_in, 4),
                                           "via": name})
    if "VBAT" in rails:
        rails["VBAT"]["i_load"] = round(sum(l["i_a"] for l in rails["VBAT"]["loads"]), 4)

    # AI 제안 부품의 핀이 들어간 넷: 핀 표기가 추정이므로 실물 확인을 붙인다
    ai_ids = {i["id"] for i in insts if i.get("origin") == "ai_proposed"}
    for n in nets.values():
        if any(base_id(m) in ai_ids for m in n["members"]):
            n["note"], n["estimate"] = AI_NOTE, True

    # ---------- 전선 굵기·길이
    for name, n in nets.items():
        rail = rails.get(n.get("rail") or "")
        i = n.get("i_a") or (rail["i_load"] if rail else 0.02)
        if name == "GND":   # 모든 부하의 귀환 전류 (레귤레이터 입력 'via' 는 출력 쪽 부하와 겹치므로 뺀다)
            i = sum(l["i_a"] for r in rails.values() for l in r["loads"] if not l.get("via"))
        if name == "BAT_RAW":
            i = rails["VBAT"]["i_load"] if "VBAT" in rails else 0.0
        n["i_a"] = round(i, 4)
        n["wire"]["gauge_awg"] = gauge_for(i)
        pts = [placements[base_id(m)] for m in n["members"] if base_id(m) in placements]
        if len(pts) >= 2:
            xs, ys, zs = zip(*[(p + [0, 0, 0])[:3] for p in pts])
            n["wire"]["length_mm"] = round((max(xs) - min(xs)) + (max(ys) - min(ys)) + (max(zs) - min(zs)) + 50)
            n["wire"]["length_estimated"] = False
        else:
            n["wire"]["length_mm"] = DEFAULT_WIRE_MM
            n["wire"]["length_estimated"] = True

    return {"ok": True, "rails": list(rails.values()), "nets": list(nets.values()), "bindings": bindings,
            "issues": issues, "signal_assign": signal_assign, "board": ctrl["catalog_id"]}


# ------------------------------------------------------------------ 전기 규칙 검사 (그래프 기준)
def _live(graph, node: dict[str, Any]) -> bool:
    return node.get("status") != "stale"


def erc(graph) -> list[dict[str, Any]]:
    """그래프의 Net·Rail·Binding·PartInstance 로 전기 규칙 검사. stale 이 섞인 것은 건너뛴다."""
    all_nets = [n for n in graph.by_type("Net") if isinstance(n.get("members"), list)]
    nets = [n for n in all_nets if _live(graph, n)]   # 검사(보고) 대상: stale 이 아닌 넷만
    for n in all_nets:
        n.setdefault("wire", {})
    # 배선이 stale 이 된 부품 = 부품이 바뀌어 E5 재배선 대기. 이 부품들의 연결·접지 판정은 보류한다.
    pending = {base_id(m) for n in all_nets if not _live(graph, n) for m in n["members"]}
    rails = {r.get("name", r["id"]): r for r in graph.by_type("Rail") if _live(graph, r)}
    if not nets and not rails:
        return []
    insts = {p["id"]: p for p in graph.by_type("PartInstance")}
    # 아직 한 번도 배선되지 않은 AI 제안 부품 (E3 가 방금 추가 → E5 재배선 대기) 도 연결 판정을 보류한다
    wired = {base_id(m) for n in all_nets for m in n["members"]}
    pending |= {pid for pid, p in insts.items() if p.get("origin") == "ai_proposed" and pid not in wired}
    # 레벨 어댑터만 센다 (같은 핀 쌍의 풀업 저항은 레벨을 바꾸지 않음)
    level_adp: dict[tuple[str, str], set[str]] = {}
    for b in graph.by_type("Binding"):
        if b.get("adapter") in LEVEL_ADAPTERS:
            level_adp.setdefault((b["a"], b["b"]), set()).add(b["adapter"])
            level_adp.setdefault((b["b"], b["a"]), set()).add(b["adapter"])
    out: list[dict[str, Any]] = []

    def bad(rule: str, sev: str, targets: list[str], msg: str, grade: str | None = None) -> None:
        out.append({"rule_id": rule, "severity": sev, "grade": grade or GRADE[sev], "targets": sorted(set(targets)),
                    "message": msg})

    def ok_parts(members: list[str]) -> bool:
        return all(base_id(m) in insts and insts[base_id(m)].get("status") != "stale" for m in members)

    ctrl = next((p for p in insts.values() if p.get("role") == "controller"), None)
    brd = board(ctrl["catalog_id"]) if ctrl else None
    pin_info = {p["name"]: p for p in (brd or {}).get("pins", [])}

    # 공급 전압 범위
    for n in nets:
        if n["cls"] != "power" or not n.get("rail") or not ok_parts(n["members"]):
            continue
        r = rails.get(n["rail"])
        if not r:
            continue
        if r.get("nominal_v") is None:
            continue
        lo_hi = r.get("v_range") or [r["nominal_v"], r["nominal_v"]]
        for m in n["members"]:
            inst = insts[base_id(m)]
            if inst["id"] == r.get("source") or inst.get("role") in ("power_protection",):
                continue
            rng = supply_range(inst, logic=n["rail"] in ("5V", "3V3"))
            if rng and (lo_hi[0] < rng[0] - 1e-6 or lo_hi[1] > rng[1] + 1e-6):
                bad("ERC-SUPPLY", "error", [inst["id"], n["id"]],
                    f"{inst['name']} 공급 범위 {rng[0]}~{rng[1]} V 에 {n['rail']} 레일({lo_hi[0]}~{lo_hi[1]} V)이 연결됩니다.",
                    "critical")
            if n["rail"] in ("5V", "3V3") and inst.get("role") in ("servo", "drive_motor", "esc"):
                bad("ERC-MOTOR-ON-LOGIC", "error", [inst["id"], n["id"]],
                    f"{inst['name']} 를 보드 로직 레일({n['rail']})에 물렸습니다. 기동 전류로 보드가 재부팅됩니다.", "critical")
    # 레일 전류
    for r in rails.values():
        if r.get("i_max") is not None and r.get("i_load") is not None and r["i_load"] > r["i_max"] + 1e-9:
            bad("ERC-RAIL-I", "error", [r["id"]], f"{r.get('name', r['id'])} 레일 부하 {r['i_load']:.2f} A > "
                                                   f"공급 한계 {r['i_max']} A", "critical")
        reg = r.get("reg")
        vb = rails.get("VBAT")
        if reg and vb and vb.get("v_range") and reg.get("dropout_v") is not None:
            need = max(reg.get("vin_min") or 0, reg["vout"] + reg["dropout_v"])
            if vb["v_range"][0] < need:
                bad("ERC-DROPOUT", "error", [r["id"]], f"배터리 최저 {vb['v_range'][0]} V 로는 {r['name']} {reg['vout']} V 를 "
                                                        f"유지할 수 없습니다 (입력 {need:.1f} V 필요).", "critical")
    if "VBAT" in rails and "protection" in rails["VBAT"] and not rails["VBAT"].get("protection"):
        # 차단하지 않고 경고: 퓨즈 블록은 E2 가 항상 넣고, 리튬 배터리 퓨즈 확인은 E14 안전 엔진 몫
        bad("ERC-FUSE", "warning", [rails["VBAT"]["id"]], "배터리 출력에 퓨즈·전원 스위치가 없습니다.", "major")
    # 공통 접지 (연결 여부는 stale 넷까지 포함해 판단 — 상류 변경으로 GND 넷이 stale 이 되어도 '접지 없음'이 아님)
    grounded = {base_id(m) for n in all_nets if n.get("cls") == "ground" for m in n["members"]}
    for n in nets:
        if n["cls"] == "power" and n.get("rail"):
            for m in n["members"]:
                pid = base_id(m)
                if pid in insts and pid not in grounded and insts[pid].get("role") != "power_protection" \
                        and insts[pid].get("status") != "stale" and pid not in pending:
                    bad("ERC-GND", "error", [pid], f"{insts[pid]['name']} 가 공통 접지에 연결되지 않았습니다.", "critical")
    # 신호: 논리 레벨, 핀 중복, 입력 전용, ADC2, I2C
    seen: dict[str, str] = {}
    for n in nets:
        if n["cls"] != "signal" or not ok_parts(n["members"]) or not n.get("mcu_pin"):
            continue
        pin = n["mcu_pin"]
        if pin in seen and seen[pin] != n["name"]:
            bad("ERC-PIN-DUP", "error", [n["id"]], f"보드 핀 {pin} 이 두 넷({seen[pin]}, {n['name']})에 쓰였습니다.")
        seen[pin] = n["name"]
        info = pin_info.get(pin, {})
        if brd and not info:
            bad("ERC-PIN-UNKNOWN", "error", [n["id"]], f"보드에 {pin} 핀이 없습니다 (또는 플래시·USB 용이라 목록에서 뺀 핀).")
        elif info.get("reserved"):
            bad("ERC-PIN-RESERVED", "error", [n["id"]], f"{pin} 은 예약된 핀입니다 ({info['reserved']}).")
        if info.get("input_only") and n.get("mcu_fn") in OUT_NEEDS | {"uart_tx"}:
            bad("ERC-INPUT-ONLY", "error", [n["id"]], f"{pin} 은 입력 전용인데 출력으로 썼습니다.")
        if n.get("mcu_fn") == "ain" and info.get("adc2") and brd and brd.get("wifi"):
            bad("ERC-ADC2-WIFI", "warning", [n["id"]], f"{pin} 은 ADC2 라 와이파이를 켜면 아날로그 값을 읽을 수 없습니다.")
        lv, inv = n.get("level_v"), n.get("in_level_v")
        hi_in = bool(lv and brd and not brd.get("five_v_tolerant") and lv > brd["logic_v"] + 0.3)
        hi_out = bool(inv and brd and brd["logic_v"] > inv + 0.3)
        if hi_in or hi_out:
            mcu_member = f"{ctrl['id']}.{pin}"
            other = next((m for m in n["members"] if m != mcu_member), None)
            have = level_adp.get((mcu_member, other), set())
            # 양방향 선(1-Wire·I2C)은 분압이 아니라 양방향 레벨 변환기가 있어야 한다
            ok = "level_shifter" in have if (n.get("mcu_fn") == "dio" or n.get("protocol") == "i2c") else bool(have)
            if not ok:
                msg = (f"{other} 의 {lv} V 출력이 {brd['logic_v']} V 핀 {pin} 에 바로 들어갑니다" if hi_in else
                       f"보드 {pin} 의 {brd['logic_v']} V 출력이 {inv} V 입력 {other} 에 바로 들어갑니다")
                bad("ERC-LEVEL", "error", [n["id"]], msg + " (레벨 변환·분압 필요).")
        if n.get("protocol") == "i2c" and n["name"].endswith("SDA"):
            devs = []
            for m in n["members"]:
                pid = base_id(m)
                if pid == (ctrl or {}).get("id"):
                    continue
                if insts[pid].get("origin") == "ai_proposed":   # 주소를 모르는 AI 제안 부품은 따로 확인 요청
                    bad("ERC-I2C-ADDR-UNKNOWN", "warning", [pid],
                        f"{insts[pid].get('name', pid)}: AI 제안 부품이라 I2C 주소를 모릅니다. 데이터시트에서 주소가 "
                        "다른 장치와 겹치지 않는지 확인하세요.")
                    continue
                s = _specs(insts[pid])
                devs.append((pid, list(s.get("i2c_addr", [])), bool(s.get("i2c_addr_programmable"))))
            if devs and not compat._assign_i2c(devs):
                bad("ERC-I2C-ADDR", "error", [n["id"]], "같은 I2C 버스에서 주소가 겹칩니다.")
            if n["wire"].get("length_mm", 0) > I2C_MAX_MM:
                bad("ERC-I2C-LEN", "warning", [n["id"]], f"I2C 선 길이 {n['wire']['length_mm']} mm — 1 m 넘으면 통신이 불안정합니다.")
    # 연결 안 된 필수 신호 핀
    connected = {m for n in all_nets for m in n["members"]}
    if not nets:   # 배선 전체가 stale 이면 (E5 재실행 대기) 연결 누락을 판단하지 않는다
        connected = None
    for p in insts.values():
        if p.get("status") == "stale" or connected is None or p["id"] in pending:
            continue
        pp = pins_for(p) or {}
        for ref in refs(p):
            for sig in pp.get("signals", []):
                if f"{ref}.{sig['pin']}" not in connected:
                    bad("ERC-UNCONNECTED", "error", [p["id"]], f"{ref}.{sig['pin']} 가 연결되지 않았습니다.")
    # 유도성 부하 환류 다이오드
    for p in insts.values():
        if p.get("role") == "load_driver" and not _specs(p).get("flyback_diode"):
            if not any(b.get("adapter") == "flyback_diode" and base_id(b["a"]) == p["id"] for b in graph.by_type("Binding")):
                bad("ERC-FLYBACK", "warning", [p["id"]], "유도성 부하에 환류 다이오드가 없습니다.", "major")
    # 전선 허용 전류 (가장 굵은 선으로도 모자라면 gauge_for 가 가장 굵은 선을 돌려주므로 여기서 잡는다)
    for n in nets:
        amp = ampacity(n["wire"].get("gauge_awg"))
        if amp is not None and (n.get("i_a") or 0) > amp + 1e-9:
            bad("ERC-WIRE-I", "error", [n["id"]], f"{n['name']} 전류 {n['i_a']:.1f} A > {n['wire']['gauge_awg']} AWG 허용 "
                                                   f"{amp} A. 더 굵은 선을 쓰거나 선을 여러 가닥 병렬로 나누세요.", "critical")
    # 전원선 전압 강하
    for n in nets:
        if n["cls"] in ("power", "ground") and n.get("rail") in rails and ampacity(n["wire"].get("gauge_awg")) is not None:
            r = rails[n["rail"]]
            drop = 2 * n["wire"].get("length_mm", DEFAULT_WIRE_MM) / 1000 * ohm_per_m(n["wire"]["gauge_awg"]) * n.get("i_a", 0)
            if r.get("nominal_v") and drop > VDROP_LIMIT * r["nominal_v"]:
                bad("ERC-VDROP", "warning", [n["id"]], f"{n['name']} 전선 전압 강하 {drop:.2f} V (레일의 3% 초과). 더 굵은 선을 쓰세요.")
    return out


# ------------------------------------------------------------------ 읽기 전용 출력 (E9·E10·화면)
def pin_map(graph) -> dict[str, dict[str, str]]:
    """{부품 ID: {부품 핀 참조: 보드 핀}} — E10 펌웨어가 핀 정의를 만들 때 쓴다."""
    out: dict[str, dict[str, str]] = {}
    ctrl = next((p for p in graph.by_type("PartInstance") if p.get("role") == "controller"), None)
    for n in graph.by_type("Net"):
        if n["cls"] != "signal" or not n.get("mcu_pin") or n.get("status") == "stale":   # 재배선 대기 중인 옛 배정은 빼기
            continue
        for m in n["members"]:
            if ctrl and m.startswith(ctrl["id"] + "."):
                continue
            out.setdefault(base_id(m), {})[m] = n["mcu_pin"]
    return out


def render_table(graph) -> str:
    """연결표 (마크다운). '빨간 선을 13번 핀에' 식의 순차 지시에 쓰기 좋게 넷마다 한 줄."""
    rows = ["| 넷 | 종류 | 전선 | 연결 |", "|---|---|---|---|"]
    for n in sorted(graph.by_type("Net"), key=lambda x: (x["cls"] != "power", x["cls"] != "ground", x["name"])):
        w = n.get("wire", {})
        est = " (길이 추정)" if w.get("length_estimated") else ""
        est += " (다시 확인 필요: 부품이 바뀌어 재배선 대기)" if n.get("status") == "stale" else ""
        rows.append(f"| {n['name']} | {n.get('protocol') or n['cls']} | {w.get('color')} {w.get('gauge_awg')}AWG "
                    f"{w.get('length_mm')}mm{est} | {' ↔ '.join(n['members'])} |")
    for b in graph.by_type("Binding"):
        rows.append(f"| (부품 추가) | {b['adapter']} | - | {b['a']} ↔ {b['b']} {b.get('adapter_detail', {})} |")
    return "\n".join(rows) + "\n"


def render_svg(graph) -> str:
    """포트 다이어그램: 왼쪽 제어 보드, 오른쪽 부품. 넷 색으로 선을 긋는다 (screen 은 그래프를 읽기만)."""
    insts = sorted(graph.by_type("PartInstance"), key=lambda p: p["id"])
    ctrl = next((p for p in insts if p.get("role") == "controller"), None)
    others = [p for p in insts if p is not ctrl]
    nets = sorted(graph.by_type("Net"), key=lambda n: n["name"])
    row_h, w = 22, 980
    ypos: dict[str, float] = {}
    boxes = []
    y = 40
    def label(pid: str, m: str) -> str:   # "PRT-002#1.SIG" -> "#1.SIG", "PRT-002.SIG" -> "SIG"
        return m[len(pid):].lstrip(".")

    for p in others:
        # 행은 넷 구성원 참조 그대로 (같은 부품 여러 개면 "#k" 가 붙어 행이 따로 생김)
        mems = sorted({m for n in nets for m in n["members"] if base_id(m) == p["id"]})
        pins = [label(p["id"], m) for m in mems]
        h = max(40, 20 + row_h * len(pins))
        boxes.append((p, 640, y, pins, h))
        for k, m in enumerate(mems):
            ypos[m] = y + 28 + k * row_h
        y += h + 20
    cmems = sorted({m for n in nets for m in n["members"] if ctrl and base_id(m) == ctrl["id"]})
    cpins = [label(ctrl["id"], m) for m in cmems] if ctrl else []
    ch = max(60, 20 + row_h * len(cpins))
    for k, m in enumerate(cmems):
        ypos[m] = 60 + k * row_h
    height = max(y, ch + 80) + 20
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{height}" font-family="sans-serif" font-size="12">',
           '<rect width="100%" height="100%" fill="white"/>']
    if ctrl:
        svg.append(f'<rect x="40" y="32" width="220" height="{ch}" fill="#eef" stroke="#333"/>')
        svg.append(f'<text x="50" y="26" font-weight="bold">{ctrl["id"]} {ctrl["name"]}</text>')
        for k, pin in enumerate(cpins):
            svg.append(f'<text x="250" y="{64 + k * row_h}" text-anchor="end">{pin}</text>')
    for p, x, by, pins, h in boxes:
        svg.append(f'<rect x="{x}" y="{by}" width="300" height="{h}" fill="#f6f6f6" stroke="#333"/>')
        svg.append(f'<text x="{x + 6}" y="{by - 4}" font-weight="bold">{p["id"]} {p["name"]}</text>')
        for k, pin in enumerate(pins):
            svg.append(f'<text x="{x + 8}" y="{by + 32 + k * row_h}">{pin}</text>')
    for n in nets:
        col = {"teal": "#088", "cyan": "#0aa"}.get(n["wire"]["color"], n["wire"]["color"])
        pts = [(260 if ctrl and base_id(m) == ctrl["id"] else 640, ypos[m]) for m in n["members"] if m in ypos]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            mx = 450
            svg.append(f'<path d="M{x1},{y1} H{mx} V{y2} H{x2}" fill="none" stroke="{col}" stroke-width="2" opacity="0.8">'
                       f'<title>{n["name"]}</title></path>')
    svg.append("</svg>")
    return "\n".join(svg)
