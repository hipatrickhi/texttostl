"""엔진 프로젝트 그래프 → formlab 화면의 설계 JSON.

모양은 frontend/src/lib/design.ts 의 Design 타입과 같다 (title, summary, dimensions, difficulty, assumptions,
parts, primitives, connections, steps, warnings). 화면이 모르는 필드 `engine` 에 상세 화면 주소와 파일을 더 싣는다.

좌표: 엔진은 mm · Z 가 위, formlab(three.js)은 mm · Y 가 위. 엔진 (x, y, z) → 화면 (x, z, -y).
"""
from __future__ import annotations

import re
from typing import Any

from ..ai_discard import proposal_counts, proposal_text, record_discard
from ..graph.store import ProjectGraph
from ..services import wiring

COLOR = {"구조": "#c9ccc6", "구동": "#a5aab0", "제어": "#3b7270", "센서": "#d9dedc", "전원": "#d8a86c", "기타": "#aebdcc"}
PRINTED_COLOR = "#d6c7a1"          # 3D 출력 부품 (formlab 디자인 가이드의 '모래색 덮개')
MAX_PRIMITIVES = 120
MAX_CONNECTIONS = 40
MAX_STEPS = 12
MAX_WARNINGS = 6
CAD_FORMATS = ("stl", "step", "3mf")


def category(role: str) -> str:
    role = role or ""
    if role.startswith("sensor") or role.endswith("_sensor"):
        return "센서"
    if role in ("controller", "motor_driver", "esc"):
        return "제어"
    if role in ("drive_motor", "servo", "thruster", "bldc_motor", "actuator"):
        return "구동"
    if role.startswith("power"):
        return "전원"
    if role in ("chassis", "frame", "waterproof_enclosure", "enclosure"):
        return "구조"
    return "기타"


def kind(role: str) -> str:
    """3D 화면에서 모양을 꾸밀 때 쓰는 부품 종류 (보드는 핀 헤더·칩, 모듈은 칩·핀 한 줄 등)."""
    role = role or ""
    if role in ("controller", "vision_compute"):
        return "board"
    if (role.startswith("sensor") or role.endswith("_sensor") or role.endswith("_driver")
            or role in ("esc", "comms", "imu", "data_logger", "vision")):
        return "module"
    if role == "power_source":
        return "battery"
    if role in ("power_regulation", "servo_power"):
        return "module"
    if role in ("drive_motor", "servo", "thruster", "bldc_motor", "actuator"):
        return "motor"
    return ""


def _pin_label(g: ProjectGraph, part_id: str, pin: str) -> str:
    """보드 핀이면 보드 위 실제 핀 번호를 붙인다: 'GP4' -> 'GP4 · 6번 핀' (data/boards 의 physical_pins)."""
    cid = (g.nodes.get(part_id) or {}).get("catalog_id") or ""
    if not cid.startswith("cat:mcu/"):
        return pin
    phys = ((wiring.board(cid) or {}).get("physical_pins") or {}).get(pin.split(" #")[0])
    if phys is None:
        return pin
    if isinstance(phys, list):
        return f"{pin} · {', '.join(str(x) for x in phys[:3])}번 핀 중 하나"
    return f"{pin} · {phys}번 핀"


def _nodes(g: ProjectGraph, t: str) -> list[dict[str, Any]]:
    return sorted((n for n in g.nodes.values() if n.get("type") == t), key=lambda n: (n.get("order", 0), n["id"]))


def _price(offer: dict[str, Any]) -> str:
    p = offer.get("price_krw")
    if isinstance(p, (list, tuple)) and len(p) == 2:
        return f"{p[0]:,}~{p[1]:,}원 (추정)"
    if isinstance(p, (int, float)):
        return f"{p:,.0f}원 (추정)"
    return ""


def _r(v: float) -> float:
    return round(float(v), 2)


def _box(lo: list[float], hi: list[float], part_id: str, color: str) -> dict[str, Any]:
    size = [max(hi[0] - lo[0], 0.5), max(hi[2] - lo[2], 0.5), max(hi[1] - lo[1], 0.5)]
    pos = [(lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2, -(lo[1] + hi[1]) / 2]
    return {"partId": part_id, "shape": "box", "size": [_r(x) for x in size], "position": [_r(x) for x in pos],
            "color": color}


def _cyl(c: dict[str, Any], off: list[float], part_id: str, color: str) -> dict[str, Any] | None:
    if [abs(a) for a in c.get("axis", [0, 0, 1])] != [0, 0, 1]:
        return None                      # 세로 원기둥(보스·스탠드오프)만 그린다
    r, h = c["dia_mm"] / 2, c["h"]
    x, y, z = c["pos"]                   # 아래 면 중심 (cad.py _k_open_box)
    return {"partId": part_id, "shape": "cylinder", "size": [_r(r), _r(h), _r(r)],
            "position": [_r(x + off[0]), _r(z + off[2] + h / 2), _r(-(y + off[1]))], "color": color}


def _member(m: str) -> tuple[str, str]:
    """'PRT-004#1.DO' -> ('PRT-004', 'DO #1'),  'PRT-001.3V3(OUT)' -> ('PRT-001', '3V3(OUT)')."""
    ref, _, pin = m.partition(".")
    base, _, unit = ref.partition("#")
    return base, f"{pin} #{unit}" if unit else pin


def _first_sentence(text: str, limit: int = 48) -> str:
    s = re.split(r"(?<=[.!?다요])\s", (text or "").strip(), maxsplit=1)[0]
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _key_specs(n: dict[str, Any], limit: int = 4) -> str:
    """AI 제안 부품의 핵심 수치 요약 ('i_typ 20 mA · dpi 26000')."""
    out = []
    for s in (n.get("key_specs") or [])[:limit]:
        if isinstance(s, dict) and s.get("key") and s.get("value") is not None:
            out.append(f"{s['key']} {s['value']:g}" if isinstance(s["value"], (int, float)) else f"{s['key']} {s['value']}")
            out[-1] += f" {s['unit']}" if s.get("unit") else ""
    return " · ".join(out)


def _parts(g: ProjectGraph, pid: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    parts: list[dict[str, Any]] = []
    colors: dict[str, str] = {}
    for n in _nodes(g, "PartInstance"):
        offer = n.get("offer") or {}
        sources = []
        url = offer.get("url")
        if isinstance(url, str) and url.startswith("https://"):
            sources.append({"title": offer.get("seller") or "판매처", "url": url})
        maker_mpn = " ".join(x for x in (n.get("maker"), n.get("mpn")) if x)
        spec = " · ".join(x for x in (maker_mpn, _price(offer), "가격·재고는 구매 전에 확인해 주세요") if x)
        cat = category(n.get("role", ""))
        part = {"id": n["id"], "name": n.get("name") or n["id"], "quantity": int(n.get("qty") or 1),
                "category": cat, "spec": spec, "query": maker_mpn or n.get("name") or "",
                "role": n.get("role", ""), "kind": kind(n.get("role", ""))}
        if n.get("origin") == "ai_proposed":
            # 카탈로그 밖 AI 제안 부품: 수치는 추정 — 검색어로 직접 찾아 확인하게 한다
            part.update(spec=" · ".join(x for x in ("AI 제안 · 미검증", maker_mpn, _key_specs(n)) if x),
                        query=n.get("search_query") or maker_mpn or n.get("name") or "", aiProposed=True)
            if n.get("why"):
                part["why"] = n["why"]
        if sources:
            part["sources"] = sources
        parts.append(part)
        colors[n["id"]] = COLOR[cat]
    # 카탈로그에 없고 AI 제안도 없어 엔진이 고르지 못한 블록. 빼면 설계가 엉뚱해 보이므로 '직접 고를 부품'으로 싣는다.
    chosen = {n.get("block") for n in _nodes(g, "PartInstance")}
    for s in _nodes(g, "PartSpec"):
        b = g.nodes.get(s.get("block") or "") or {}
        if b and b["id"] not in chosen and s.get("no_part"):   # 따로 살 부품이 없는 연결 (예: USB 호스트)
            cat = category(b.get("role", ""))
            parts.append({"id": b["id"], "name": b.get("name") or b["id"], "quantity": 1, "category": cat,
                          "spec": f"구매 불필요 · {s.get('reason') or ''}".rstrip(" ·"), "query": "",
                          "role": b.get("role", ""), "kind": kind(b.get("role", "")), "noPurchase": True})
            colors[b["id"]] = COLOR[cat]
            continue
        if not b or b["id"] in chosen or not s.get("unverified"):
            continue
        cat = category(b.get("role", ""))
        parts.append({"id": b["id"], "name": b.get("name") or b["id"], "quantity": 1, "category": cat,
                      "spec": "부품 카탈로그에 아직 없어요 · 직접 골라 주세요" + (f" — {b['why']}" if b.get("why") else ""),
                      "query": b.get("name") or "", "role": b.get("role", ""), "kind": kind(b.get("role", "")),
                      "unlisted": True})
        colors[b["id"]] = COLOR[cat]
    for c in _nodes(g, "CustomPart"):
        geo = c.get("geometry") or {}
        dims = geo.get("bbox_mm")
        files = [f for f in c.get("files") or [] if f.get("format") in CAD_FORMATS]
        spec = " · ".join(x for x in (
            "3D 출력 부품 (엔진 자동 설계)",
            f"{dims[0]:g} × {dims[1]:g} × {dims[2]:g} mm" if dims else "",
            f"{(c.get('material') or '').upper()} 약 {c['mass_g']:.0f} g" if c.get("mass_g") else "",
            "" if files else "STL 은 서버에 build123d 가 있어야 만들어져요",
        ) if x)
        parts.append({"id": c["id"], "name": c.get("purpose") or c.get("template") or c["id"],
                      "quantity": int(c.get("qty") or 1), "category": "구조", "spec": spec, "query": "",
                      "role": "printed", "kind": "printed",
                      "sources": [{"title": f"{f['format'].upper()} 파일 받기 ({f['name']})",
                                   "url": f"/api/p/{pid}/file/{f['sha256']}"} for f in files]})
        colors[c["id"]] = PRINTED_COLOR
    return parts, colors


def _primitives(g: ProjectGraph, colors: dict[str, str]) -> tuple[list[dict[str, Any]], list[float] | None]:
    prims: list[dict[str, Any]] = []
    lo_all, hi_all = [1e9] * 3, [-1e9] * 3
    for pl in _nodes(g, "Placement"):
        pid_, box = pl.get("part"), pl.get("box")
        if pid_ not in colors or not box:
            continue
        for i in range(3):
            lo_all[i], hi_all[i] = min(lo_all[i], box[0][i]), max(hi_all[i], box[1][i])
        node = g.nodes.get(pid_) or {}
        geo = node.get("geometry") or {}
        if node.get("type") == "CustomPart" and geo.get("bodies") and not any(pl.get("rot") or [0, 0, 0]):
            off = pl.get("pos") or [0, 0, 0]
            for b in geo["bodies"]:
                prims.append(_box([b["min"][i] + off[i] for i in range(3)], [b["max"][i] + off[i] for i in range(3)],
                                  pid_, colors[pid_]))
            for c in geo.get("cyls") or []:
                cyl = _cyl(c, off, pid_, colors[pid_])
                if cyl:
                    prims.append(cyl)
        else:
            prims.append(_box(box[0], box[1], pid_, colors[pid_]))
    if prims:
        return prims[:MAX_PRIMITIVES], [hi_all[i] - lo_all[i] for i in range(3)]
    # 배치(E7)가 없으면 부품 외형을 X 축으로 늘어놓는다
    x = 0.0
    for n in _nodes(g, "PartInstance"):
        env = (n.get("mech") or {}).get("envelope_mm")
        if not env or n["id"] not in colors:
            continue
        w, d, h = env
        prims.append(_box([x, -d / 2, 0], [x + w, d / 2, h], n["id"], colors[n["id"]]))
        x += w + 10
    return prims[:MAX_PRIMITIVES], None


def _connections(g: ProjectGraph, ids: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for net in _nodes(g, "Net"):
        cls = net.get("cls")
        kind = "power" if cls == "power" else "ground" if cls == "ground" else "signal"
        members = [_member(m) for m in net.get("members") or []]
        members = [(m[0], _pin_label(g, m[0], m[1])) for m in members if m[0] in ids]
        if len(members) < 2:
            continue
        wire = net.get("wire") or {}
        note = " · ".join(x for x in (
            net.get("name"),
            f"{wire.get('color', '')} {wire.get('gauge_awg', '')} AWG".strip() if wire.get("gauge_awg") else "",
            f"{wire['length_mm']} mm" if wire.get("length_mm") else "",
            f"최대 {net['i_a']} A" if net.get("i_a") else "",
        ) if x)
        raw = [str(m) for m in net.get("members") or [] if _member(str(m))[0] in ids]
        hub, hub_raw = members[0], raw[0]
        for other, other_raw in zip(members[1:], raw[1:]):
            out.append({"id": _conn_id(net, hub_raw, other_raw), "from": hub[0], "fromPin": hub[1],
                        "to": other[0], "toPin": other[1], "kind": kind, "note": note})
    return out[:MAX_CONNECTIONS]


def _conn_id(net: dict[str, Any], a: str, b: str) -> str:
    """연결 고정 id: 넷 이름 + 양 끝 멤버 ('GND:PRT-001.GND>PRT-004#1.GND'). 실행마다 같다 — 노드 id 가 아니라 이름·멤버로 만든다."""
    return f"{net.get('name') or net['id']}:{a}>{b}"


def _step_connections(s: dict[str, Any], conns: list[dict[str, Any]]) -> list[str]:
    """배선 단계(wires 가 있는 Step)가 가리키는 연결 id. 단계의 부품이 하나로 정해지면 그 부품에 닿는 선만."""
    wires = [w for w in s.get("wires") or [] if w.get("net")]
    if not wires:
        return []
    common = set.intersection(*({_member(str(m))[0] for m in w.get("pins") or []} for w in wires))
    out = []
    for w in wires:
        for c in conns:
            if c["id"].split(":", 1)[0] != w["net"]:
                continue
            if len(common) == 1 and not ({c["from"], c["to"]} & common):
                continue
            out.append(c["id"])
    return list(dict.fromkeys(out))


def _steps(g: ProjectGraph, pid: str, conns: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    steps = _nodes(g, "Step")
    out = []
    for s in steps[:MAX_STEPS]:
        detail = s.get("action") or ""
        if s.get("expected"):
            detail += f" 확인: {s['expected']}"
        if s.get("warning"):
            detail += f" 주의: {s['warning']}"
        item: dict[str, Any] = {"title": _first_sentence(s.get("action") or s["id"]), "detail": detail.strip()}
        linked = _step_connections(s, conns or [])
        if linked:
            item["connections"] = linked
        out.append(item)
    if len(steps) > MAX_STEPS:
        out.append({"title": f"나머지 {len(steps) - MAX_STEPS}단계",
                    "detail": f"전체 {len(steps)}단계와 단계별 시험은 상세 화면(/p/{pid})에서 볼 수 있어요."})
    return out


def _warnings(g: ProjectGraph, ai_used: bool = False) -> list[str]:
    seen: list[str] = []
    for n in _nodes(g, "Issue"):
        if n.get("severity") in ("error", "warning") and n.get("state", "open") == "open":
            msg = (n.get("message") or "").strip()
            if msg and msg not in seen:
                seen.append(msg)
    who = "AI 와 규칙 기반 엔진의 자동 설계예요" if ai_used else "AI 없이 규칙만으로 만든 설계예요"
    return seen[:MAX_WARNINGS] + [
        f"{who}. 가격·재고·치수는 구매·출력 전에 데이터시트와 판매처에서 확인해 주세요."]


def _scene(g: ProjectGraph, prompt: str, parts: list[dict[str, Any]], colors: dict[str, str],
           ai: bool) -> tuple[list[dict[str, Any]], list[float] | None]:
    """알아볼 수 있는 3D 개념 모델 (concept.py). AI 가 되면 Claude 장면, 아니면 분야 규칙 장면."""
    from .concept import ai_scene, extent, rule_scene
    placed, _ = _primitives(g, colors)
    roles = {i: (g.nodes.get(i) or {}).get("role", "") for i in colors}
    envs = {}
    for i in colors:
        n = g.nodes.get(i) or {}
        envs[i] = (n.get("mech") or {}).get("envelope_mm") or (n.get("geometry") or {}).get("bbox_mm")
    prims, extra = rule_scene(parts, roles, envs, colors, placed, prompt)
    if ai:
        try:
            got = ai_scene(prompt, parts, envs, log=g.ai_log)
        except Exception as e:   # 3D 장면은 없어도 되므로 규칙 장면으로 계속하되, 이유는 남긴다
            record_discard(g.ai_log, "SITE-3D", prompt, f"AI 3D 장면 오류: {e!r}")
            got = None
        if got:
            prims, extra = got, []
    parts.extend(extra)
    if not prims:
        return prims, None
    lo = [min(p["position"][k] - extent(p)[k] for p in prims) for k in range(3)]
    hi = [max(p["position"][k] + extent(p)[k] for p in prims) for k in range(3)]
    # 화면 (X, Y 위, Z) → 표시 (가로 X, 세로 Z, 높이 Y)
    return prims[:MAX_PRIMITIVES], [hi[0] - lo[0], hi[2] - lo[2], hi[1] - lo[1]]


# ai_log 의 engine 이름 → 화면에 쓰는 단계 이름 (없으면 이름 그대로)
STAGE_NAMES = {"E1": "요구사항 정리", "E2": "기능 구성", "E3": "부품 선택", "E4": "카탈로그 확인", "E5": "배선",
               "E6": "3D 부품 설계", "E7": "배치", "E8": "제작 파일", "E9": "조립 안내", "E10": "펌웨어",
               "E11": "분석", "E12": "문서", "E13": "검증", "E14": "안전 검토", "E15": "설계 초안",
               "SITE-3D": "3D 개념 모델"}


# 3D 개념 모델 그림(SITE-3D)은 설계 판단이 아니므로 "AI 가 설계했다"의 근거로 세지 않는다
_NOT_DESIGN = ("SITE-3D",)


def ai_report(g: ProjectGraph) -> dict[str, Any]:
    """이번 설계에서 AI 가 실제로 쓰였는지. used = 설계 단계(SITE-3D 제외)에서 성공한 호출이 1개 이상.
    {used, reason(쓰이지 않았을 때 고정 문장), reason_code, failed(성공 없이 실패만 한 단계 이름), usage(엔진별 통계)}
    reason_code: all_failed / not_called / off_flag·no_key 등 llm.REASONS 의 코드 / 쓰였으면 None."""
    from ..llm import LLM, ai_usage
    usage = ai_usage(g.ai_log)
    design = {e: c for e, c in usage.items() if e not in _NOT_DESIGN}
    ok = sum(c["ok"] for c in design.values())
    failed = [STAGE_NAMES.get(e, e) for e, c in usage.items() if c["failed"] and not c["ok"]]
    reason = code = None
    if not ok:
        if any(c["ok"] + c["failed"] for c in design.values()):
            reason, code = "AI 호출이 모두 실패했어요", "all_failed"
        else:
            llm = LLM()
            code = "not_called" if llm.available() else (llm.reason_code or "client_error")
            reason = ("이번 설계에서 AI 를 부르지 않았어요" if llm.available()
                      else "AI 가 꺼져 있어요" if llm.reason_code == "off_flag"
                      else "서버의 AI 설정이 끝나지 않았어요")
        if any(usage.get(e, {}).get("ok") for e in _NOT_DESIGN):
            reason += " — 3D 개념 모델 그림에만 AI 를 썼어요"
    return {"used": ok > 0, "reason": reason, "reason_code": code, "failed": failed, "usage": usage}


def to_design(g: ProjectGraph, pid: str, prompt: str, ai: bool = False) -> dict[str, Any]:
    parts, colors = _parts(g, pid)
    primitives, extent = _scene(g, prompt, parts, colors, ai)
    reqs = _nodes(g, "Requirement")
    blocks = _nodes(g, "FunctionBlock")
    printed = [p for p in parts if p["id"].startswith("CUS-")]
    bought = [p for p in parts if p["id"].startswith("PRT-")]
    assumptions = [f"{r.get('text')} {r.get('target')} {r.get('unit') or ''}".strip() + " — 분야 기본값으로 정했어요. 바꿀 수 있어요."
                   for r in reqs if r.get("origin") == "domain_default"][:4]
    assumptions = [f"{r.get('text')} {r.get('target')} {r.get('unit') or ''}".strip()
                   + f" — AI 가 추정했어요{(': ' + r['ai_why']) if r.get('ai_why') else ''}. 바꿀 수 있어요."
                   for r in reqs if r.get("origin") == "ai_inferred"][:4] + assumptions
    assumptions += [f"아직 정하지 않았어요: {q.get('text')}" for q in _nodes(g, "OpenQuestion")
                    if q.get("state", "open") == "open"][:2]
    unlisted = [p for p in parts if p.get("unlisted")]
    ai_info = ai_report(g)
    who = "AI 와 규칙 기반 엔진이" if ai_info["used"] else "규칙 기반 엔진이"
    summary = (f"{who} 요구사항 {len(reqs)}개, 기능 블록 {len(blocks)}개, 부품 {len(bought)}종"
               + (f", 3D 출력 부품 {len(printed)}개(STL·STEP 포함)" if printed else "")
               + (f", 카탈로그에 없어 직접 골라야 할 부품 {len(unlisted)}종" if unlisted else "")
               + f"을 정리했어요. 배선도·조립 단계·연구 문서 전체는 상세 화면(/p/{pid})에서 볼 수 있어요.")
    ai_line = proposal_text(proposal_counts(g))
    if ai_line:
        summary += f" {ai_line}."
    n_parts = len(parts)
    conns = _connections(g, set(colors))
    return {
        "title": (prompt.split(",")[0].strip() or "새 설계")[:80],
        "summary": summary,
        "dimensions": (f"{extent[0]:.0f} × {extent[1]:.0f} × {extent[2]:.0f} mm (가로 × 세로 × 높이, 배치 기준)"
                       if extent else "배치 정보 없음"),
        "difficulty": "초급" if n_parts <= 6 else "중급" if n_parts <= 10 else "고급",
        "assumptions": assumptions,
        "parts": parts,
        "primitives": primitives,
        "connections": conns,
        "steps": _steps(g, pid, conns),
        "warnings": _warnings(g, ai_info["used"]),
        "ai": ai_info,
        "engine": {"projectId": pid, "detailUrl": f"/p/{pid}",
                   "files": [s for p in printed for s in p.get("sources", [])]},
    }
