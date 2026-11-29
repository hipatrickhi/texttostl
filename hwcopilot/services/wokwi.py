"""E5 배선 → Wokwi 시뮬레이션 회로 (diagram.json + wokwi.toml).

조사 보고서: Wokwi 는 펌웨어와 주변 장치를 함께 돌리는 턴키 서비스이지만 지원 부품이 약 66종이라
다수 프로젝트는 컴파일 검사까지만 가능하다는 한계를 사용자에게 밝혀야 한다. 그래서:
  - 지원 부품만 옮기고, 하나라도 없으면 supported=False 와 그 부품 목록을 돌려준다.
  - test_ref 로 부품을 골라 넣으면 "장치 하나 연결 → 시험" 단계를 부품 하나씩 시뮬레이션할 수 있다.
  - 같은 기대 줄(TEST <이름> ...)을 `wokwi-cli --expect-text` 에 쓴다 (E10 이 안내문을 붙인다).
그래프를 읽기만 하는 순수 함수다.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import wiring

DATA = Path(__file__).resolve().parent.parent / "data" / "sim" / "wokwi_parts.json"
GRID_X, GRID_Y = 260, 180


@lru_cache(maxsize=1)
def table() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def _wid(ref: str) -> str:
    return re.sub(r"[^a-z0-9]", "_", ref.lower())


def _board_pin(board: dict[str, Any], name: str) -> str | None:
    for pat, rep in board["pin_rules"]:
        if re.match(pat, name):
            return re.sub(pat, rep, name)
    return None


def diagram(graph, board_catalog_id: str, test_ref: str | list[str] | None = None) -> dict[str, Any]:
    t = table()
    board = t["boards"].get(board_catalog_id)
    insts = {p["id"]: p for p in graph.by_type("PartInstance")}
    ctrl = next((p for p in insts.values() if p.get("role") == "controller"), None)
    if board is None or ctrl is None:
        return {"supported": False, "unsupported": [board_catalog_id], "files": {},
                "reason": "Wokwi 에서 지원하지 않는 제어 보드입니다." if ctrl else "제어 보드가 없습니다."}

    wanted = None if test_ref is None else ({test_ref} if isinstance(test_ref, str) else set(test_ref))
    omitted = set(t["power_roles_omitted"])
    parts = [{"type": board["type"], "id": "mcu", "top": 0, "left": 0, "attrs": {}}]
    pin_of: dict[str, str] = {}          # "PRT-x#k.PIN" -> "wid:PIN"
    unsupported, included = [], {ctrl["id"]}
    k = 0
    for p in sorted(insts.values(), key=lambda x: x["id"]):
        if p is ctrl or (wanted is not None and p["id"] not in wanted):
            continue
        if p.get("role") in omitted:
            continue
        spec = t["parts"].get(p.get("catalog_id"))
        if spec is None:
            unsupported.append({"part": p["id"], "name": p.get("name"), "catalog_id": p.get("catalog_id")})
            continue
        included.add(p["id"])
        for ref in wiring.refs(p):
            k += 1
            wid = _wid(ref)
            parts.append({"type": spec["type"], "id": wid, "top": (k % 3) * GRID_Y - GRID_Y,
                          "left": GRID_X * (1 + k // 3), "attrs": {}})
            for pin, wpin in spec["pins"].items():
                pin_of[f"{ref}.{pin}"] = f"{wid}:{wpin}"

    def mcu_pin(member: str) -> str | None:
        name = member.split(".", 1)[1]
        bp = _board_pin(board, name)
        return f"mcu:{bp}" if bp else None

    def endpoint(member: str) -> str | None:
        return mcu_pin(member) if wiring.base_id(member) == ctrl["id"] else pin_of.get(member)

    bindings = graph.by_type("Binding")
    dividers = {(b["a"], b["b"]) for b in bindings if b.get("adapter") == "voltage_divider"}
    conns: list[list[Any]] = []
    rails_pin = {"5V": board["power"]["5V"], "VBAT": board["power"]["5V"], "SERVO": board["power"]["5V"],
                 "3V3": board["power"]["3V3"], "GND": board["power"]["GND"]}

    for n in sorted(graph.by_type("Net"), key=lambda x: x["name"]):
        color = n.get("wire", {}).get("color", "green")
        if n["cls"] in ("power", "ground"):
            rail = "GND" if n["cls"] == "ground" else n.get("rail")
            if rail not in rails_pin:
                continue
            for m in n["members"]:
                if wiring.base_id(m) in included and wiring.base_id(m) != ctrl["id"] and m in pin_of:
                    conns.append([pin_of[m], f"mcu:{rails_pin[rail]}", color, []])
            continue
        ends = [(m, endpoint(m)) for m in n["members"] if wiring.base_id(m) in included]
        ends = [(m, e) for m, e in ends if e]
        if len(ends) < 2:
            continue
        for (ma, ea), (mb, eb) in zip(ends, ends[1:]):
            if (ma, mb) in dividers or (mb, ma) in dividers:
                continue   # 분압 저항으로 따로 잇는다
            conns.append([ea, eb, color, []])

    # 어댑터: 분압(1k/2k), 풀업(4.7k)
    r_n = 0
    for b in bindings:
        a_ep, b_ep = endpoint(b["a"]), endpoint(b["b"])
        if not (a_ep and b_ep):
            continue
        if b.get("adapter") == "voltage_divider":
            r_n += 2
            top, bot = f"r{r_n - 1}", f"r{r_n}"
            parts += [{"type": t["resistor"]["type"], "id": top, "top": 300, "left": 120 * r_n, "attrs": {"value": "1000"}},
                      {"type": t["resistor"]["type"], "id": bot, "top": 360, "left": 120 * r_n, "attrs": {"value": "2000"}}]
            mcu_end, part_end = (a_ep, b_ep) if a_ep.startswith("mcu:") else (b_ep, a_ep)
            conns += [[part_end, f"{top}:1", "green", []], [f"{top}:2", mcu_end, "green", []],
                      [f"{top}:2", f"{bot}:1", "green", []], [f"{bot}:2", f"mcu:{board['power']['GND']}", "black", []]]
        elif b.get("adapter") == "pullup_4k7":
            r_n += 1
            rid = f"r{r_n}"
            rail = (b.get("adapter_detail") or {}).get("to_rail", "3V3")
            parts.append({"type": t["resistor"]["type"], "id": rid, "top": 300, "left": 120 * r_n, "attrs": {"value": "4700"}})
            data_end = a_ep if a_ep.startswith("mcu:") else b_ep
            conns += [[f"{rid}:1", data_end, "green", []], [f"{rid}:2", f"mcu:{rails_pin.get(rail, board['power']['3V3'])}", "red", []]]

    diagram_json = {"version": 1, "author": "hwcopilot", "editor": "wokwi", "parts": parts,
                    "connections": conns, "dependencies": {}}
    toml = (f"[wokwi]\nversion = 1\nfirmware = '{board['firmware']}'\nelf = '{board['elf']}'\n"
            "# arduino-cli compile --profile hwcopilot --output-dir build . 로 만든 파일 경로\n")
    return {
        "supported": not unsupported,
        "unsupported": unsupported,
        "files": {"diagram.json": json.dumps(diagram_json, ensure_ascii=False, indent=2), "wokwi.toml": toml},
        "notes": list(t["notes"]) + ([f"Wokwi 에 없는 부품이 있어 이 회로로는 시뮬레이션할 수 없습니다: "
                                       + ", ".join(u["name"] or u["part"] for u in unsupported)] if unsupported else []),
        "data_grade": t["data_grade"],
    }
