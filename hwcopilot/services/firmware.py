"""E10 펌웨어 서비스 — 시험 계획, 템플릿 조립(핀맵 주입), 빌드 프로필, 정적 검사, 컴파일 검사, 직렬 로그 판독.

조사 보고서 '컴파일 관문은 두 개의 빌드 엔진으로 덮고, 시험 코드는 템플릿에서 조립한다' 절을 따른다:
  - 시험 코드는 버스별 템플릿(data/firmware/templates/*.ino)을 E5 핀 배정으로 매개변수화해서 만든다.
    AI 는 시험 코드를 쓰지 않는다 (EmbedAgent: 회로도가 주어져도 아두이노 과제 pass@1 55.6%).
  - 시험은 'TEST <이름> <판정> ...' 한 줄을 찍는다. 기대 줄은 E9 의 Step.test.expect 와 같고,
    같은 문자열을 실제 보드(직렬 창)·Wokwi --expect-text·pytest-embedded 가 함께 쓸 수 있다.
  - 빌드 재현성: arduino-cli 의 sketch.yaml 빌드 프로필에 보드·플랫폼·라이브러리 버전을 고정한다.
    PlatformIO 용 platformio.ini 도 함께 만든다 (라이선스가 깨끗한 두 번째 빌드 엔진).
  - 컴파일은 arduino-cli 또는 PlatformIO 가 PATH 에 있을 때만 한다. 없으면 compile_ok=None("컴파일 검사 못 함").
    arduino-cli 는 GPL-3.0 이므로 별도 프로세스(subprocess)로만 부르고 링크하지 않는다.
    HWCOPILOT_FW_COMPILE=0 이면 끈다 (테스트용).
  - 컴파일 통과는 동작을 보장하지 않는다. 그래서 판정은 보드에서 나온 직렬 로그로 한다 (judge_log).

데이터: data/firmware/boards.json (FQBN·플랫폼 버전·핀 이름 규칙·버스 초기화),
        libraries.json (부품 → 헤더 → 라이브러리 → 고정 버전), part_tests.json (시험 이름·부품 → 템플릿).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..runtime import PREVIEW

from . import steps as step_svc
from . import wiring

DATA = Path(__file__).resolve().parent.parent / "data" / "firmware"
TEMPLATES = DATA / "templates"
COMPILE_TIMEOUT_S = 600
OUT_FNS = {"dout", "pwm", "dio"}
IN_FNS = {"din", "int", "ain"}
_COMPILE_CACHE: dict[str, dict[str, Any]] = {}


# ------------------------------------------------------------------ 데이터
@lru_cache(maxsize=1)
def _boards() -> dict[str, Any]:
    return json.loads((DATA / "boards.json").read_text(encoding="utf-8"))["boards"]


@lru_cache(maxsize=1)
def _libraries() -> dict[str, Any]:
    return json.loads((DATA / "libraries.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def part_tests() -> dict[str, Any]:
    return json.loads((DATA / "part_tests.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def template(name: str) -> str:
    return (TEMPLATES / f"{name}.ino").read_text(encoding="utf-8")


def board_profile(catalog_id: str | None) -> dict[str, Any] | None:
    return _boards().get(catalog_id or "")


def pin_token(bp: dict[str, Any], pin: str | None) -> str | None:
    """보드 핀 이름(E5 의 mcu_pin) → 코드에 쓰는 핀 번호 ('GP4' → '4', 'A0' → 'A0')."""
    if not pin:
        return None
    for pat, rep in bp["pin_token"]:
        if re.fullmatch(pat, pin):
            return re.sub(pat, rep, pin)
    return None


def _num(tok: str | None) -> int | None:
    return int(tok) if tok and tok.isdigit() else None


def libs_for(names: list[str], bp: dict[str, Any], board_id: str) -> list[dict[str, Any]]:
    """템플릿이 쓰는 라이브러리 이름 → 고정 버전 표. 보드 코어에 들어 있는 것은 뺀다."""
    table = _libraries()
    bundled = set(table.get("core_bundled", {}).get(board_id, []))
    out: list[dict[str, Any]] = []
    for n in names:
        for name in (bp.get("servo_libs", []) if n == "@servo" else [n]):
            if name in bundled or any(x["name"] == name for x in out):
                continue
            lib = table["libraries"].get(name)
            if lib:
                out.append({"name": name, "version": lib["version"], "header": lib["header"], "pio": lib.get("pio")})
    return out


# ------------------------------------------------------------------ 그래프에서 핀 찾기
def unit_ref(inst: dict[str, Any], unit: int) -> str:
    return inst["id"] if int(inst.get("qty", 1)) == 1 else f"{inst['id']}#{unit + 1}"


def signals_of(ref: str, nets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """부품 참조(예: 'PRT-004', 'PRT-002#1')의 신호 핀 → 보드 핀 정보."""
    out: dict[str, dict[str, Any]] = {}
    for n in sorted(nets, key=lambda x: x["id"]):
        if n.get("cls") != "signal" or not n.get("mcu_pin"):
            continue
        for m in n["members"]:
            r, _, pin = m.partition(".")
            if r == ref and pin:
                out[pin] = {"src": m, "mcu_pin": n["mcu_pin"], "mcu_fn": n.get("mcu_fn"), "protocol": n.get("protocol"),
                            "net": n["id"], "color": (n.get("wire") or {}).get("color")}
    return out


def motor_channel(motor_ref: str, nets: list[dict[str, Any]], insts: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """모터 → 모터 출력 넷 → 드라이버 채널 → 드라이버 제어 핀. {"driver": ref, "pins": {"PWM"|"IN_A"|"IN_B"|"STBY": sig}}"""
    for n in sorted(nets, key=lambda x: x["id"]):
        if not any(m.partition(".")[0] == motor_ref for m in n["members"]):
            continue
        for m in n["members"]:
            dref, _, dpin = m.partition(".")
            inst = insts.get(wiring.base_id(dref))
            if dref == motor_ref or not inst:
                continue
            pp = wiring.part_pins(inst.get("catalog_id") or "") or {}
            ch = next((c for c in pp.get("channels", []) if dpin in c.get("out", [])), None)
            if ch:
                return {"driver": dref, "pins": _channel_pins(dref, ch, pp, nets)}
    return None


def upstream_driver(ref: str, nets: list[dict[str, Any]], insts: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """신호선이 없는 부품 → 같은 (레일 아닌) 넷에 물린 구동 장치. {"driver": 참조, "template": "hbridge"|"esc"}"""
    for n in sorted(nets, key=lambda x: x["id"]):
        if n.get("cls") == "ground" or n.get("rail") or not any(m.partition(".")[0] == ref for m in n["members"]):
            continue
        for m in n["members"]:
            dref = m.partition(".")[0]
            inst = insts.get(wiring.base_id(dref))
            if dref == ref or not inst or inst.get("role") == "controller" or not signals_of(dref, nets):
                continue
            pp = wiring.part_pins(inst.get("catalog_id") or "") or {}
            if pp.get("channels"):
                return {"driver": dref, "template": "hbridge"}
            if pp.get("phases") or (inst.get("catalog_id") or "").startswith("cat:esc/"):
                return {"driver": dref, "template": "esc"}
    return None


def _channel_pins(dref: str, ch: dict[str, Any], pp: dict[str, Any], nets: list[dict[str, Any]]) -> dict[str, Any]:
    sigs = signals_of(dref, nets)
    pwm = [p for p, need in ch["pins"].items() if need == "pwm"]
    dout = [p for p, need in ch["pins"].items() if need != "pwm"]
    out: dict[str, Any] = {}
    if len(dout) >= 2:                      # EN(PWM) + IN1/IN2 (L298N·TB6612)
        names = {"IN_A": dout[0], "IN_B": dout[1], **({"PWM": pwm[0]} if pwm else {})}
    else:                                   # IN1/IN2 둘 다 PWM (DRV8833)
        names = {"IN_A": pwm[0], "IN_B": pwm[1]} if len(pwm) >= 2 else {}
    for alias, pin in names.items():
        if pin in sigs:
            out[alias] = sigs[pin]
    if "STBY" in sigs:
        out["STBY"] = sigs["STBY"]
    return out


# ------------------------------------------------------------------ 시험 계획
def _ok_word(expect: list[str]) -> str:
    parts = expect[0].split() if expect else []
    return parts[2] if len(parts) > 2 else "PASS"


def choose_template(test_name: str, catalog_id: str | None, ok_word: str) -> str | None:
    T = part_tests()
    by_part = T["by_part"].get(catalog_id or "", {})
    for cand in (by_part.get(test_name), T["by_test"].get(test_name)):
        if cand and ok_word in T["templates"][cand]["emits"]:
            return cand
    return None


def plan_tests(graph) -> dict[str, Any]:
    """E9 단계 → 시험 목록. 직렬 시험(코드 있음)과 측정 시험(사람이 잼)으로 나눈다."""
    insts = {p["id"]: p for p in graph.by_type("PartInstance")}
    ctrl = next((p for p in sorted(insts.values(), key=lambda x: x["id"]) if p.get("role") == "controller"), None)
    board_id = ctrl.get("catalog_id") if ctrl else None
    bp = board_profile(board_id)
    nets = graph.by_type("Net")
    T = part_tests()
    tests: list[dict[str, Any]] = []
    measures: list[dict[str, Any]] = []
    problems: list[str] = []
    if ctrl and not bp:
        problems.append(f"제어 보드 {ctrl.get('name') or board_id} 의 시험 코드 템플릿이 없습니다 (data/firmware/boards.json). "
                        "시험 절차만 만들고 코드는 직접 작성해야 합니다.")
    for st in sorted(graph.by_type("Step"), key=lambda s: (s.get("order", 0), s["id"])):
        v = st.get("verify") or {}
        if st.get("test"):
            name = st["test"]["name"]
            expect = list(st["test"].get("expect") or [f"TEST {name} PASS"])
            m = re.fullmatch(r"bench:(.+)#(\d+)", st.get("key", ""))
            pid = m.group(1) if m else (st.get("refs") or [ctrl["id"] if ctrl else None])[0]
            inst = insts.get(pid or "")
            if st.get("kind") == "bench_board" and ctrl:
                inst = ctrl
            ref = unit_ref(inst, int(m.group(2))) if (m and inst) else (inst["id"] if inst else None)
            ok = _ok_word(expect)
            tmpl = choose_template(name, inst.get("catalog_id") if inst else None, ok) if bp else None
            spec: dict[str, Any] = {
                "key": st["key"], "step": st["id"], "name": name, "expect": expect, "ok": ok, "board_id": board_id,
                "target": inst["id"] if inst else (st.get("refs") or [None])[0], "ref": ref,
                "part_name": (inst.get("name") if inst else None) or st["key"], "catalog_id": inst.get("catalog_id") if inst else None,
                "template": tmpl, "method": "serial",
                "params": dict(T["by_part"].get((inst or {}).get("catalog_id") or "", {}).get("params", {})),
            }
            if tmpl:
                q = T["templates"][tmpl].get("quantity")
                if q:
                    spec["quantity"] = q
                _resolve(spec, inst, ctrl, nets, insts, bp)
            else:
                spec["problems"] = [f"'{name}' 시험({ok})에 맞는 템플릿이 없습니다 — 시험 코드는 직접 작성합니다."]
            tests.append(spec)
        elif v.get("method") == "measure":
            measures.append({"key": st["key"], "step": st["id"], "name": st["key"].replace(":", "_"),
                             "target": (st.get("refs") or [None])[0], "method": "measure",
                             "quantity": v.get("quantity"), "unit": v.get("unit") or _unit_of(v.get("quantity")),
                             "repeat": int(v.get("repeat", 1)), "expected": st.get("expected", ""),
                             "action": st.get("action", ""), "tool": v.get("tool")})
    return {"controller": ctrl["id"] if ctrl else None, "board": board_id, "profile": bp, "tests": tests,
            "measures": measures, "problems": problems}


def _unit_of(quantity: str | None) -> str:
    return {"voltage_v": "V", "current_a": "A"}.get(quantity or "", "")


def _alias(alias: str, sig: dict[str, Any], bp: dict[str, Any]) -> dict[str, Any]:
    return {"alias": alias, "pin": sig["mcu_pin"], "token": pin_token(bp, sig["mcu_pin"]), "src": sig["src"],
            "net": sig.get("net"), "color": sig.get("color"), "fn": sig.get("mcu_fn")}


def _first(sigs: dict[str, dict[str, Any]], fns: set[str], names: tuple[str, ...] = ()) -> dict[str, Any] | None:
    for n in names:
        if n in sigs:
            return sigs[n]
    return next((s for _p, s in sorted(sigs.items()) if s.get("mcu_fn") in fns), None)


def _bus(cfg: dict[str, Any], key: str, pin_tok: str | None) -> str:
    n = _num(pin_tok)
    for bus, rule in cfg.get("buses", {}).items():
        if n is not None and n in rule.get(key, []):
            return bus
    return cfg.get("default_bus", "")


def _resolve(spec: dict[str, Any], inst: dict[str, Any] | None, ctrl: dict[str, Any] | None,
             nets: list[dict[str, Any]], insts: dict[str, dict[str, Any]], bp: dict[str, Any]) -> None:
    """템플릿이 쓰는 핀 별명(#define PIN_x)과 버스 초기화 코드를 정한다. 없는 핀은 problems 에 적는다."""
    tmpl, ref = spec["template"], spec["ref"]
    sigs = signals_of(ref, nets) if ref else {}
    if tmpl in ("gpio", "esc") and not sigs and ref:
        # 신호선이 없는 부품(BLDC 모터·추진기·DC 모터)은 앞단 구동 장치(ESC·H 브리지)를 통해 시험한다
        up = upstream_driver(ref, nets, insts)
        if up and spec["ok"] in part_tests()["templates"][up["template"]]["emits"]:
            spec["template"] = tmpl = up["template"]
            spec["via"] = up["driver"]
            if up["template"] == "esc":
                drv = insts.get(wiring.base_id(up["driver"])) or {}
                spec["params"] = {**part_tests()["by_part"].get(drv.get("catalog_id") or "", {}).get("params", {}),
                                  **spec["params"]}
                sigs = signals_of(up["driver"], nets)
    aliases: list[dict[str, Any]] = []
    subs: dict[str, str] = {}
    need: list[str] = []
    params = spec["params"]

    def put(alias: str, sig: dict[str, Any] | None, required: bool = True) -> None:
        if sig:
            aliases.append(_alias(alias, sig, bp))
        elif required:
            need.append(alias)

    if tmpl in ("i2c_scan", "vl53l0x"):
        sda = _first(sigs, {"i2c_sda"})
        scl = _first(sigs, {"i2c_scl"})
        brd = wiring.board(spec.get("board_id") or (ctrl or {}).get("catalog_id") or "") or {}
        sda_pin = sda["mcu_pin"] if sda else (brd.get("i2c") or [{}])[0].get("sda")
        scl_pin = scl["mcu_pin"] if scl else (brd.get("i2c") or [{}])[0].get("scl")
        st, ct = pin_token(bp, sda_pin), pin_token(bp, scl_pin)
        if st is None or ct is None:
            need.append("I2C SDA/SCL")
        bus = _bus(bp["i2c"], "sda", st)
        subs["WIRE"] = bus
        subs["I2C_BEGIN"] = bp["i2c"]["begin"].format(bus=bus, sda=st, scl=ct)
        if sda:
            put("PIN_SDA", sda)
        if scl:
            put("PIN_SCL", scl)
        addrs = params.get("addrs") or _i2c_addrs(inst)
        addrs = addrs[:1]                     # 기본 주소 하나 (E9 의 기대 줄과 같은 주소)
        subs["ADDRS"] = ", ".join(f"0x{a:02X}" for a in addrs) or "0"
        subs["N_ADDRS"] = str(len(addrs))
        subs["CHIP_REG"] = str(params.get("chip_reg", "-1"))
        subs["CHIP_VAL"] = str(params.get("chip_val", "0"))
    elif tmpl == "ultrasonic":
        put("PIN_TRIG", sigs.get("TRIG"))
        put("PIN_ECHO", sigs.get("ECHO"))
    elif tmpl == "hbridge":
        chan = motor_channel(ref, nets, insts) if ref else None
        if chan is None and inst is not None:      # 드라이버 자체 시험이면 첫 채널
            pp = wiring.part_pins(inst.get("catalog_id") or "") or {}
            if pp.get("channels"):
                chan = {"driver": ref, "pins": _channel_pins(ref, pp["channels"][0], pp, nets)}
        pins = (chan or {}).get("pins", {})
        put("PIN_IN_A", pins.get("IN_A"))
        put("PIN_IN_B", pins.get("IN_B"))
        put("PIN_PWM", pins.get("PWM"), required=False)
        put("PIN_STBY", pins.get("STBY"), required=False)
        if chan:
            spec["via"] = chan["driver"]
    elif tmpl in ("servo", "esc"):
        put("PIN_SIG", _first(sigs, {"pwm"}, ("SIG",)))
        subs["SERVO_INCLUDE"] = bp["servo_include"]
        subs["ARM_US"] = str(int(params.get("arm_us", 1000)))
    elif tmpl in ("digital_watch", "pulse_in"):
        put("PIN_IN", _first(sigs, IN_FNS | {"dio"}))
        subs["TIMEOUT_S"] = str(int(params.get("timeout_s", 30)))
    elif tmpl == "ds18b20":
        put("PIN_DQ", _first(sigs, {"dio"}, ("DQ",)))
    elif tmpl == "adc":
        put("PIN_AIN", _first(sigs, {"ain"}))
        subs["ADC_MAX"] = str(bp["adc_max"])
    elif tmpl in ("sd", "spi_probe"):
        put("PIN_CS", _first(sigs, {"dout"}, ("CS", "SS", "CSN")))
        sck, mosi, miso = (_first(sigs, {f"spi_{x}"}) for x in ("sck", "mosi", "miso"))
        toks = {k: (pin_token(bp, s["mcu_pin"]) if s else None) for k, s in (("sck", sck), ("mosi", mosi), ("miso", miso))}
        cs = next((a["token"] for a in aliases if a["alias"] == "PIN_CS"), None)
        if spec.get("template") and None in toks.values() and bp["spi"].get("buses"):
            need.append("SPI SCK/MOSI/MISO")
        bus = _bus(bp["spi"], "sck", toks["sck"])
        subs["SPI"] = bus
        subs["SPI_BEGIN"] = bp["spi"]["begin"].format(bus=bus, cs=cs or "PIN_CS", **{k: v or "-1" for k, v in toks.items()})
    elif tmpl == "uart_probe":
        tx = _first(sigs, {"uart_tx"}) or next((s for s in sigs.values() if s.get("protocol") == "uart" and s.get("mcu_fn") == "dout"), None)
        rx = _first(sigs, {"uart_rx"}) or next((s for s in sigs.values() if s.get("protocol") == "uart" and s.get("mcu_fn") == "din"), None)
        put("PIN_UART_TX", tx)
        put("PIN_UART_RX", rx)
        put("PIN_DIR", _first(sigs, set(), ("DE_RE", "DE", "RE", "DIR")), required=False)   # RS-485 방향 핀
        ttok = pin_token(bp, tx["mcu_pin"]) if tx else None
        rtok = pin_token(bp, rx["mcu_pin"]) if rx else None
        bus = _bus(bp["uart"], "tx", ttok)
        if not bus and "{bus}" in bp["uart"]["decl"] and ttok is not None:
            # 하드웨어 UART 이름이 필요한 보드(Pico)인데 TX 핀이 어느 UART 에도 속하지 않음 -> 빈 '#define DEV' 대신 문제로 알림
            need.append(f"UART TX 핀 {tx['mcu_pin']} 은 보드의 하드웨어 UART TX 핀이 아닙니다")
            bus = "Serial1"
        baud = int(params.get("uart_baud", 9600))
        subs["UART_DECL"] = bp["uart"]["decl"].format(bus=bus, rx=rtok, tx=ttok)
        subs["UART_BEGIN"] = bp["uart"]["begin"].format(bus=bus, rx=rtok, tx=ttok, baud=baud)
        subs["UART_BAUD"] = str(baud)
    elif tmpl == "gpio":
        outs = [(p, s) for p, s in sorted(sigs.items()) if s.get("mcu_fn") in OUT_FNS]
        ins = [(p, s) for p, s in sorted(sigs.items()) if s.get("mcu_fn") in IN_FNS]
        if not outs and not ins:
            spec["no_signal"] = True
            need.append("신호 핀 — 제어 보드와 신호선으로 이어지지 않은 부품입니다 (전원·기구 부품이면 멀티미터나 눈으로 확인)")
        for p, s in outs + ins:
            put(f"PIN_{_ident(p)}", s)
        subs["OUT_PINS"] = ", ".join(f"PIN_{_ident(p)}" for p, _ in outs) or "-1"
        subs["OUT_NAMES"] = ", ".join(f'"{p}"' for p, _ in outs) or '""'
        subs["N_OUT"] = str(len(outs))
        subs["IN_PINS"] = ", ".join(f"PIN_{_ident(p)}" for p, _ in ins) or "-1"
        subs["IN_NAMES"] = ", ".join(f'"{p}"' for p, _ in ins) or '""'
        subs["N_IN"] = str(len(ins))
    subs["HINT"] = str(params.get("hint", "send any character from the other device"))
    bad = [a["alias"] for a in aliases if a["token"] is None]
    spec["aliases"] = aliases
    spec["subs"] = subs
    spec["libs"] = list(part_tests()["templates"][tmpl]["libs"])
    probs = []
    if spec.get("no_signal"):
        probs.append("제어 보드와 신호선으로 이어지지 않은 부품이라 시험 코드가 없습니다 (전원·기구 부품이면 멀티미터나 눈으로 확인)")
    elif need:
        probs.append(f"핀을 찾지 못했습니다: {', '.join(need)} (E5 배선이 끝났는지 확인)")
    if bad:
        probs.append(f"보드 핀 이름을 코드 핀 번호로 바꾸지 못했습니다: {', '.join(bad)}")
    spec["problems"] = probs


def _i2c_addrs(inst: dict[str, Any] | None) -> list[int]:
    if not inst:
        return []
    specs = (inst.get("snapshot") or {}).get("specs") or {}
    raw = specs.get("i2c_addr") or specs.get("i2c_address") or []
    out: list[int] = []
    for a in (raw if isinstance(raw, list) else [raw]):
        if isinstance(a, int):
            out.append(a)
        elif isinstance(a, str) and a:
            out.append(int(a, 16) if a.lower().startswith("0x") else int(a))
    return out


def _ident(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").upper() or "X"


# ------------------------------------------------------------------ 코드 조립
def header(lines: list[str]) -> str:
    return "\n".join(["// ===== hwcopilot E10 =====", *[f"// {ln}" for ln in lines], "// =========================="])


def render_test(spec: dict[str, Any], bp: dict[str, Any], board_name: str) -> dict[str, Any]:
    """시험 하나 → 스케치 폴더 파일들 {상대 경로: 내용} + 라이브러리 + 정적 검사 결과."""
    folder = f"t_{_ident(spec['name']).lower()}_{_ident(spec['ref'] or spec['key']).lower()}"
    pins = ["// 핀 (E5 배선 결과에서 넣음 — 배선이 바뀌면 이 파일도 다시 만들어진다)"]
    for a in spec["aliases"]:
        pins.append(f"#define {a['alias']} {a['token']}   // {a['src']} ↔ {a['pin']} ({a['net']}, {a['color']} 선)")
    hint = part_tests()["procedure"]["hints"].get(spec["template"], "")
    subs = {
        "HEADER": header([
            f"시험: {spec['name']} — {spec['part_name']} (단계 {spec['step']})",
            f"보드: {board_name} ({bp['fqbn']}), 직렬 {bp['baud']} baud",
            f"통과: 직렬 창에 \"{' / '.join(spec['expect'])}\" 로 시작하는 줄. 'TEST {spec['name']} FAIL ...' 이면 실패.",
            f"출처: 규칙 기반 템플릿 '{spec['template']}' (data/firmware/templates) — AI 가 쓴 코드가 아님.",
            *([f"준비: {hint.strip()}"] if hint else []),
        ]),
        "PINS": "\n".join(pins),
        "BODY": template(spec["template"]),
        "BAUD": str(bp["baud"]),
        "NAME": spec["name"],
        "TEST": f"TEST {spec['name']}",
        "OK": spec["ok"],
        "BOARD": bp["key"],
        **spec["subs"],
    }
    src = _fill(template("_main"), subs)
    libs = libs_for(spec["libs"], bp, spec.get("board_id") or "")
    files = {f"{folder}/{folder}.ino": src, f"{folder}/sketch.yaml": sketch_yaml(bp, libs)}
    chk = lint(src, spec["expect"], bp)
    chk["warnings"] = _extra_checks(src, spec.get("board_id") or "", libs)
    return {"folder": folder, "files": files, "libs": libs, "lint": chk}


def _extra_checks(src: str, board_id: str, libs: list[dict[str, Any]], pins_h: str = "") -> list[str]:
    """services/fw_check.py (헤더↔라이브러리, 핀 중복·보드에 없는 핀, Uno D0·D1) — 있으면 경고로 붙인다.
    pins_h: 앱의 pins.h 내용 (이름이 PIN_ 으로 시작하지 않으므로 따로 넘겨 모든 #define 을 핀으로 검사)."""
    try:
        from .fw_check import extra_checks
    except ImportError:
        return []
    try:
        return list(extra_checks(src, board_id, libs, pins_h=pins_h) if pins_h else extra_checks(src, board_id, libs))
    except Exception as e:  # noqa: BLE001 - 보조 검사가 깨져도 시험 코드는 만든다
        return [f"추가 검사 실패: {e}"]


def _fill(text: str, subs: dict[str, str]) -> str:
    # 두 번 채운다: BODY 안에 또 자리표시가 있다
    for _ in range(2):
        text = re.sub(r"\{\{([A-Z0-9_]+)\}\}", lambda m: subs.get(m.group(1), m.group(0)), text)
    return text


def sketch_yaml(bp: dict[str, Any], libs: list[dict[str, Any]]) -> str:
    """arduino-cli 빌드 프로필: 보드·플랫폼·라이브러리 버전을 고정해 같은 입력이면 같은 빌드가 되게 한다."""
    pf = bp["platform"]
    lines = ["# arduino-cli 빌드 프로필 (hwcopilot E10). 빌드: arduino-cli compile --profile " + bp["key"],
             "profiles:", f"  {bp['key']}:", f"    fqbn: {bp['fqbn']}", "    platforms:",
             f"      - platform: {pf['id']} ({pf['version']})"]
    if pf.get("index_url"):
        lines.append(f"        platform_index_url: {pf['index_url']}")
    if libs:
        lines.append("    libraries:")
        lines += [f"      - {lib['name']} ({lib['version']})" for lib in libs]
    lines.append(f"default_profile: {bp['key']}")
    return "\n".join(lines) + "\n"


def platformio_ini(bp: dict[str, Any], libs: list[dict[str, Any]]) -> str:
    pio = bp["pio"]
    lines = ["; PlatformIO 프로젝트 (hwcopilot E10). 빌드: pio run", f"[env:{bp['key']}]",
             f"platform = {pio['platform']}", f"board = {pio['board']}", f"framework = {pio['framework']}",
             f"monitor_speed = {bp['baud']}", *pio.get("extra", [])]
    deps = [lib["pio"] for lib in libs if lib.get("pio")]
    if deps:
        lines.append("lib_deps =")
        lines += [f"    {d}" for d in deps]
    return "\n".join(lines) + "\n"


def pins_header(graph, bp: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """앱용 pins.h: 모든 신호 넷의 보드 핀을 역할 이름으로 정의한다."""
    insts = {p["id"]: p for p in graph.by_type("PartInstance")}
    ctrl = next((p["id"] for p in insts.values() if p.get("role") == "controller"), None)
    rows: list[dict[str, Any]] = []
    used: set[str] = set()
    for n in sorted(graph.by_type("Net"), key=lambda x: x["id"]):
        if n.get("cls") != "signal" or not n.get("mcu_pin"):
            continue
        if n.get("protocol") in ("i2c", "spi"):
            names = [_ident(n.get("name") or n["id"])]
            src = n.get("name") or n["id"]
        else:
            m = next((m for m in n["members"] if wiring.base_id(m) != ctrl), None)
            if not m:
                continue
            ref, _, pin = m.partition(".")
            inst = insts.get(wiring.base_id(ref)) or {}
            unit = ref.split("#")[1] if "#" in ref else ""
            role = _ident(inst.get("role") or ref) + (f"_{unit}" if unit else "")
            names = [f"{role}_{_ident(pin)}", f"{_ident(ref)}_{_ident(pin)}"]
            src = m
        name = next((x for x in names if x not in used), f"{names[-1]}_{_ident(n['id'])}")
        used.add(name)
        rows.append({"name": name, "token": pin_token(bp, n["mcu_pin"]), "pin": n["mcu_pin"], "src": src,
                     "fn": n.get("mcu_fn"), "protocol": n.get("protocol"), "net": n["id"]})
    body = ["#pragma once", "// 핀 정의 — E5 배선 결과(Net.mcu_pin)에서 자동 생성. 손으로 고치지 말고 배선을 바꾼 뒤 다시 만드세요."]
    for r in rows:
        body.append(f"#define {r['name']} {r['token']}   // {r['src']} ↔ {r['pin']} ({r['fn']}, {r['net']})")
    return "\n".join(body) + "\n", rows


def render_app(graph, bp: dict[str, Any], board_name: str, libs: list[dict[str, Any]],
               ai: dict[str, Any] | None = None) -> dict[str, Any]:
    """앱 뼈대: pins.h + setup() 의 핀 초기화. loop() 는 학생이 쓴다 (AI 초안은 선택, 표시를 붙인다)."""
    ph, rows = pins_header(graph, bp)
    outs = [r for r in rows if r["fn"] in OUT_FNS and r["protocol"] not in ("i2c", "spi", "uart")]
    ins = [r for r in rows if r["fn"] in IN_FNS and r["protocol"] not in ("i2c", "spi", "uart")]
    if ai:
        head = header([f"AI 생성 코드 포함 (ISEF 생성형 AI 표시): 모델 {ai['model']}, 날짜 {ai['date']}, "
                       f"프롬프트 기록 graph.ai_log[{ai['log_index']}]",
                       "AI 가 쓴 부분은 'AI 초안' 표시 사이에 있다. 그대로 쓰지 말고 읽고 고쳐서 쓴다.",
                       f"보드: {board_name} ({bp['fqbn']})"])
    else:
        head = header(["앱 뼈대: 핀 초기화까지만 자동으로 만든다. 동작(loop)은 직접 작성한다.",
                       f"보드: {board_name} ({bp['fqbn']})", "출처: 규칙 기반 (AI 가 쓴 코드가 아님)."])
    setup = [f"  pinMode({r['name']}, OUTPUT);" for r in outs] + [f"  pinMode({r['name']}, INPUT);" for r in ins]
    helpers = f"\n// ---- AI 초안 시작 ----\n{ai['helpers'].strip()}\n// ---- AI 초안 끝 ----\n" if ai and ai.get("helpers", "").strip() else ""
    loop_body = (f"  // ---- AI 초안 시작 ----\n{_indent(ai['loop'])}\n  // ---- AI 초안 끝 ----" if ai else
                 "  // 여기에 동작을 직접 작성합니다. 부품별 사용법은 tests/ 의 시험 코드를 참고하세요.")
    src = "\n".join([head, '#include "pins.h"', helpers, "void setup() {", f"  Serial.begin({bp['baud']});", *setup,
                     '  Serial.println("app start");', "}", "", "void loop() {", loop_body, "}", ""])
    files = {"app/app.ino": src, "app/pins.h": ph, "app/sketch.yaml": sketch_yaml(bp, libs),
             "app/platformio.ini": platformio_ini(bp, libs)}
    chk = lint(src, [], bp, need_run_test=False)
    ctrl_cat = next((p.get("catalog_id") for p in graph.by_type("PartInstance") if p.get("role") == "controller"), None)
    chk["warnings"] = _extra_checks(src.replace('#include "pins.h"', ""), ctrl_cat or "", libs, pins_h=ph)
    return {"folder": "app", "files": files, "libs": libs, "lint": chk,
            "pins": rows, "pins_sig": hashlib.sha256(ph.encode()).hexdigest()[:16], "ai_meta": ai}


def _indent(code: str) -> str:
    return "\n".join(("  " + ln if ln.strip() else "") for ln in code.strip("\n").splitlines())


# ------------------------------------------------------------------ 정적 검사 (컴파일러 없이도)
_STR = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
_HARD_PIN = re.compile(r"\b(pinMode|digitalWrite|digitalRead|analogWrite|analogRead|attach)\s*\(\s*\d+\s*[,)]")


def lint(src: str, expect: list[str], bp: dict[str, Any], need_run_test: bool = True) -> dict[str, Any]:
    """컴파일러 없이 잡을 수 있는 것: 자리표시 남음, 괄호 짝, 기대 줄 출력 여부, 핀 번호, 숫자 핀 직접 사용."""
    probs: list[str] = []
    if "{{" in src:
        probs.append("채우지 못한 자리표시: " + ", ".join(sorted(set(re.findall(r"\{\{[A-Z0-9_]+\}\}", src)))))
    code = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", src, flags=re.S))
    strings = _STR.findall(code)
    bare = _STR.sub('""', code)
    for o, c in ("()", "{}", "[]"):
        if bare.count(o) != bare.count(c):
            probs.append(f"괄호 짝이 맞지 않습니다: '{o}' {bare.count(o)}개, '{c}' {bare.count(c)}개")
    for e in expect:
        head = " ".join(e.split()[:2])
        if not any(head in s for s in strings):
            probs.append(f"기대 줄 '{e}' 를 찍는 코드가 없습니다")
    for name, val in re.findall(r"#define\s+(PIN_\w+)\s+(\S+)", code):
        if not re.fullmatch(r"A?\d+", val):
            probs.append(f"{name} 의 핀 번호가 이상합니다: {val}")
    if _HARD_PIN.search(bare):
        probs.append("핀 번호를 숫자로 직접 썼습니다 — pins.h 의 이름을 쓰세요")
    for fn in (("setup", "loop", "runTest") if need_run_test else ("setup", "loop")):
        if not re.search(rf"\bvoid\s+{fn}\s*\(", bare):
            probs.append(f"{fn}() 가 없습니다")
    return {"ok": not probs, "problems": probs}


# ------------------------------------------------------------------ 컴파일 검사 (있을 때만)
def compiler() -> str | None:
    if os.environ.get("HWCOPILOT_FW_COMPILE", "auto") == "0" or PREVIEW.get():   # 미리보기 중엔 컴파일하지 않는다
        return None
    for tool in ("arduino-cli", "pio"):
        if shutil.which(tool):
            return tool
    return None


def compile_all(sketches: dict[str, dict[str, Any]], bp: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """{키: {"folder","files"}} → {키: {"ok": True|False|None, "tool", "note"}}. 같은 내용이면 캐시."""
    tool = compiler() if bp else None
    out: dict[str, dict[str, Any]] = {}
    for key, sk in sketches.items():
        if tool is None:
            out[key] = {"ok": None, "tool": None,
                        "note": ("미리보기라 컴파일 검사 안 함" if PREVIEW.get() else
                                 "컴파일 검사 못 함 (arduino-cli·PlatformIO 가 PATH 에 없음)") if bp else "보드 정보 없음"}
            continue
        sha = hashlib.sha256(json.dumps([tool, sk["files"]], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if sha not in _COMPILE_CACHE:
            _COMPILE_CACHE[sha] = _compile_one(tool, sk, bp)  # type: ignore[arg-type]
        out[key] = _COMPILE_CACHE[sha]
    return out


def _compile_one(tool: str, sk: dict[str, Any], bp: dict[str, Any]) -> dict[str, Any]:
    folder = sk["folder"]
    with tempfile.TemporaryDirectory(prefix="hwfw_") as tmp:
        root = Path(tmp)
        for rel, text in sk["files"].items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        sketch = root / folder
        if tool == "arduino-cli":   # GPL-3.0: 별도 프로세스로만 부른다
            cmd = ["arduino-cli", "compile", "--profile", bp["key"], str(sketch)]
            cwd = root
        else:
            proj = root / "pio"
            (proj / "src").mkdir(parents=True)
            ino = next(sketch.glob("*.ino"))
            (proj / "src" / "main.cpp").write_text("#include <Arduino.h>\n" + ino.read_text(encoding="utf-8"), encoding="utf-8")
            for h in sketch.glob("*.h"):
                (proj / "src" / h.name).write_text(h.read_text(encoding="utf-8"), encoding="utf-8")
            (proj / "platformio.ini").write_text(platformio_ini(bp, sk.get("libs", [])), encoding="utf-8")
            cmd, cwd = ["pio", "run", "-d", str(proj)], proj
        try:
            r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=COMPILE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return {"ok": None, "tool": tool, "note": f"컴파일 시간 초과 ({COMPILE_TIMEOUT_S} s)"}
        except OSError as e:
            return {"ok": None, "tool": tool, "note": f"컴파일러 실행 실패: {e}"}
    if r.returncode == 0:
        return {"ok": True, "tool": tool, "note": "컴파일 통과 (동작은 보드에서 직렬 로그로 확인)"}
    tail = "\n".join((r.stderr or r.stdout).strip().splitlines()[-12:])
    return {"ok": False, "tool": tool, "note": "컴파일 실패:\n" + tail}


# ------------------------------------------------------------------ 측정값 모으기 (E11 이 읽는 Test.result)
MEASURE_KEYS = ("quantity", "unit", "condition")


def merge_results(existing: Any, new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Test.result 는 측정 항목 목록. (quantity, unit, condition) 이 같으면 values 를 이어 붙이고
    (n_samples 는 더하고, calibrated 는 합친다), 다르면 새 항목을 만든다. 반복 측정·조건 비교가 E11 판정의 재료다."""
    out = [dict(e) for e in (existing if isinstance(existing, list) else [existing] if isinstance(existing, dict) else [])
           if isinstance(e, dict) and e.get("values") is not None]
    for e in new:
        if not isinstance(e, dict) or not e.get("quantity") or not isinstance(e.get("values"), list):
            continue
        key = tuple(e.get(k) for k in MEASURE_KEYS)
        hit = next((o for o in out if tuple(o.get(k) for k in MEASURE_KEYS) == key), None)
        if hit is None:
            out.append({k: v for k, v in e.items()})
            continue
        hit["values"] = list(hit["values"]) + list(e["values"])
        if e.get("n_samples") is not None:
            hit["n_samples"] = (hit.get("n_samples") or 0) + e["n_samples"]
        if e.get("calibrated"):
            hit["calibrated"] = sorted(set(hit.get("calibrated", [])) | set(e["calibrated"]))
    return out


# ------------------------------------------------------------------ 직렬 로그 판독
_NUM = re.compile(r"(-?\d+(?:\.\d+)?)")
RUN_HEADER = "# hwcopilot test"     # templates/_main.ino 의 setup() 이 실행마다 한 번 찍는 머리 줄


def judge_log(expect: list[str], log: str, quantity: dict[str, Any] | None = None,
              condition: str | None = None) -> dict[str, Any]:
    """보드 직렬 로그 → Test.result. 판정은 E9 와 같은 steps.check_log, 숫자 줄은 E11 용 값으로 뽑는다."""
    r = step_svc.check_log(expect, log)
    result: dict[str, Any] = {"passed": bool(r["pass"]), "found": r["found"], "missing": r["missing"],
                              "fails": r.get("fails", []), "diagnosis": r.get("diagnosis", ""), "log": log[-2000:]}
    if quantity:
        # 반복 측정은 '실행(부팅) 단위'로 센다. 시험 코드의 loop() 가 3초마다 같은 결과 블록을 다시 찍으므로,
        # 한 실행 안에서 같은 결과 줄이 다시 나오면 그 뒤는 다시 찍은 것이라 세지 않는다 (n 이 부풀지 않게).
        vals: list[float] = []
        seen: set[str] = set()
        repeat = False
        for line in log.splitlines():
            line = line.strip()
            if line.startswith(RUN_HEADER):         # 새 실행 (보드 리셋·다시 올림)
                seen, repeat = set(), False
                continue
            e = next((e for e in expect if line.startswith(e)), None)
            if e is None or repeat:
                continue
            if line in seen:
                repeat = True
                continue
            seen.add(line)
            m = _NUM.search(line[len(e):])
            if m:
                vals.append(float(m.group(1)))
        if vals:
            result.update({"quantity": quantity["name"], "unit": quantity["unit"],
                           "condition": condition or "책상 위 시험", "values": vals})
    return result
