"""펌웨어 추가 정적 검사 (E10 의 services/firmware.lint 가 부른다).

컴파일러 없이도 잡을 수 있는 실수:
  - #include 한 헤더가 고정 버전 라이브러리 목록(libs)에 없음 → 빌드가 재현되지 않음
    (보드 코어에 들어 있는 Wire.h·SPI.h·SoftwareSerial.h·Arduino.h 등은 통과)
  - 같은 핀 번호를 두 #define/const 가 씀 → 배선과 코드가 어긋남
  - 보드에 없는(또는 플래시 등에 쓰여 목록에서 뺀) 핀 번호
  - Uno D0·D1 사용 → USB 시리얼과 겹쳐 업로드·직렬 출력이 깨짐
보드 핀 기능은 E5 의 data/boards/*.json 이 정본이고, 핀 이름 → 코드 핀 번호 규칙은 data/firmware/boards.json(pin_token).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parent.parent / "data"
CORE_HEADERS = {"Arduino.h", "Wire.h", "SPI.h", "SoftwareSerial.h", "EEPROM.h", "HardwareSerial.h", "stdint.h",
                "stdio.h", "string.h", "math.h"}
_DEF = re.compile(r"^\s*#define\s+(PIN_\w+)\s+(\w+)\s*$|^\s*(?:static\s+)?const\s+(?:int|uint8_t|byte|unsigned\s+int)\s+"
                  r"(PIN_\w+)\s*=\s*(\w+)\s*;", re.M)
_DEF_ANY = re.compile(r"^\s*#define\s+([A-Za-z_]\w*)\s+(\S+)\s*$", re.M)   # pins.h 용: 이름 제한 없음
_INC = re.compile(r'^\s*#include\s*<([^>]+)>', re.M)          # 꺾쇠: 라이브러리·코어 헤더
_INC_LOCAL = re.compile(r'^\s*#include\s*"([^"]+)"', re.M)     # 따옴표: 프로젝트 안 파일 (예: pins.h)


@lru_cache(maxsize=1)
def _fw_boards() -> dict[str, Any]:
    return json.loads((DATA / "firmware" / "boards.json").read_text(encoding="utf-8"))["boards"]


@lru_cache(maxsize=1)
def _lib_table() -> dict[str, Any]:
    return json.loads((DATA / "firmware" / "libraries.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _board_pins(board_catalog_id: str) -> dict[str, str]:
    """코드 핀 번호(토큰) -> 보드 핀 이름. 예: Uno {"3": "D3", "A0": "A0"}, ESP32 {"21": "GPIO21"}."""
    f = DATA / "boards" / f"{board_catalog_id.split('/')[-1]}.json"
    if not f.exists():
        return {}
    pins = json.loads(f.read_text(encoding="utf-8"))["pins"]
    rules = _fw_boards().get(board_catalog_id, {}).get("pin_token", [])
    out = {}
    for p in pins:
        tok = p["name"]
        for pat, rep in rules:
            if re.match(pat, p["name"]):
                tok = re.sub(pat, rep, p["name"])
                break
        out[tok] = p["name"]
    return out


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def extra_checks(src: str, board_catalog_id: str, libs: list[dict[str, Any]],
                 files: list[str] | None = None, pins_h: str = "") -> list[str]:
    """files: 같은 스케치에 함께 만들어지는 파일 이름 목록 (예: ["pins.h", "app.ino"]).
    주면 따옴표 include 가 그 안에 있는지 보고, 안 주면 따옴표 include 는 검사하지 않는다.
    pins_h: 앱의 pins.h 내용. 그 안의 #define 은 이름과 상관없이 모두 핀 정의로 보고 중복·보드에 없는 핀·Uno D0·D1 을 검사한다."""
    problems: list[str] = []
    code = _strip_comments(src)

    if files is not None:
        names = {Path(f).name for f in files}
        for h in _INC_LOCAL.findall(code):
            if Path(h).name not in names:
                problems.append(f'#include "{h}" 파일이 이 스케치에 없습니다 (함께 만들어지는 파일: {", ".join(sorted(names)) or "없음"}).')

    # 1) #include ↔ 고정 버전 라이브러리
    table = _lib_table()
    header_to_lib = {v["header"]: k for k, v in table["libraries"].items()}
    bundled = set(table.get("core_bundled", {}).get(board_catalog_id, []))
    declared = {l.get("header") for l in libs} | {l.get("name") for l in libs}
    servo_include = _fw_boards().get(board_catalog_id, {}).get("servo_include", "")
    for h in _INC.findall(code):
        if h in CORE_HEADERS or h in declared:
            continue
        lib = header_to_lib.get(h)
        if lib and (lib in declared or lib in bundled):
            continue
        if lib:
            problems.append(f"#include <{h}> 의 라이브러리 {lib} 가 고정 버전 목록에 없습니다 (sketch.yaml 에 넣어야 재현 가능).")
        elif h not in servo_include:
            problems.append(f"#include <{h}> 는 알 수 없는 헤더입니다 (라이브러리 표 data/firmware/libraries.json 에 없음).")

    # 2) 핀 정의: 중복, 보드에 없는 핀, Uno D0·D1
    valid = _board_pins(board_catalog_id)
    used: dict[str, list[str]] = {}
    defs = [(m.group(1) or m.group(3), m.group(2) or m.group(4)) for m in _DEF.finditer(code)]
    for m in _DEF_ANY.finditer(_strip_comments(pins_h)):   # 앱 pins.h: 이름이 PIN_ 이 아니어도 모두 핀 정의
        name, val = m.group(1), m.group(2)
        if not re.fullmatch(r"A?\d+", val):
            problems.append(f"pins.h 의 {name} 핀 번호가 이상합니다: {val} (보드 핀 이름을 코드 핀 번호로 못 바꿈)")
            continue
        defs.append((name, val))
    for name, val in defs:
        if not re.fullmatch(r"A?\d+", val):
            continue   # 다른 상수를 가리키는 정의는 건너뜀
        used.setdefault(val, []).append(name)
        if valid and val not in valid:
            problems.append(f"{name} = {val}: {board_catalog_id} 에서 쓸 수 없는 핀 번호입니다 (보드 핀 표에 없음).")
        if board_catalog_id.endswith("arduino_uno_r3") and val in ("0", "1"):
            problems.append(f"{name} = {val}: Uno 의 D0·D1 은 USB 시리얼과 겹쳐 업로드·직렬 출력이 깨질 수 있습니다.")
    for val, names in used.items():
        if len(set(names)) > 1:
            problems.append(f"핀 {val} 를 {', '.join(sorted(set(names)))} 가 함께 씁니다 (배선과 코드가 어긋남).")
    return problems
