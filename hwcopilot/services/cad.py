"""CAD 서비스 — cad.templates / cad.run / cad.inspect / cad.render (E6 이 쓰고, E8 이 파일 변환에 씀).

템플릿 우선 (조사 보고서 'Text-to-CAD' 절):
  AI 는 템플릿 매개변수(JSON)만 내고, 형상은 이 모듈의 결정론적 커널이 만든다.
  "실행됨"·"유효한 솔리드"는 약한 신호이므로 부피·경계 상자·구멍 위치(점 탐침) 같은 사양 단언으로 판정한다.
  수치 피드백으로 고치는 루프(실행·측정·수정)는 E6 이 이 모듈의 inspect 결과로 돌린다.

커널 두 가지
  builtin   : 순수 파이썬 해석 모델. 판(plate) / L 브래킷(l_bracket) / 열린 상자(open_box)를 상자·원통의
              합과 차로 표현해 부피·경계 상자·구멍·최소 벽·구멍 가장자리 여유를 정확히 계산한다.
              파일: CAD 소스(.py), 미리보기(.svg).
  build123d : `pip install build123d` 가 되어 있으면 같은 매개변수로 만든 build123d 코드를 별도 프로세스로
              실행해 STEP·STL·3MF 를 만들고, 측정 부피·경계 상자를 builtin 값과 대조한다 (C-02).
              HWCOPILOT_CAD_KERNEL=builtin 이면 설치돼 있어도 쓰지 않는다.
실행하는 코드는 항상 이 모듈이 템플릿에서 만든 코드다. AI 가 쓴 자유 형식 CAD 코드는 실행하지 않는다
(그렇게 하려면 마이크로VM·네트워크 차단·시간 제한 샌드박스가 필요 — 미구현).
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import uuid
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from . import artifacts

DATA = Path(__file__).resolve().parent.parent / "data" / "cad"
PROBE_TOL_MM = 0.05


@lru_cache(maxsize=None)
def _load(name: str) -> dict[str, Any]:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def library() -> dict[str, Any]:
    return _load("templates")


def part_rules() -> dict[str, Any]:
    return _load("part_rules")


def templates() -> dict[str, Any]:
    """cad.templates: 템플릿 목록 (이름 -> 커널·재료·기본값)."""
    return library()["templates"]


def material(key: str) -> dict[str, Any]:
    return library()["materials"][key]


# ---------------------------------------------------------------- 체결
def fastener(thread: str) -> dict[str, Any]:
    return next(f for f in library()["fasteners"] if f["thread"] == thread)


def fastener_for_hole(dia_mm: float) -> dict[str, Any] | None:
    """구매 부품 구멍에 들어가는 가장 큰 나사 (나사 호칭 지름 <= 구멍 지름)."""
    fits = [f for f in library()["fasteners"] if f["nominal"] <= dia_mm + 1e-9]
    return max(fits, key=lambda f: f["nominal"]) if fits else None


def bolt_length(grip_mm: float, nut_h: float) -> int:
    need = grip_mm + nut_h + 1.0
    for L in library()["bolt_lengths_mm"]:
        if L >= need:
            return L
    return library()["bolt_lengths_mm"][-1]


# ---------------------------------------------------------------- 해석 커널
def _box(lo: Sequence[float], hi: Sequence[float]) -> dict[str, list[float]]:
    return {"min": [float(x) for x in lo], "max": [float(x) for x in hi]}


def _hole(h: dict[str, Any], pos: Sequence[float], axis: Sequence[float], depth: float) -> dict[str, Any]:
    out = {"id": h["id"], "pos": [round(float(x), 4) for x in pos], "axis": list(axis),
           "dia_mm": float(h["dia_mm"]), "depth_mm": round(float(depth), 4)}
    for k in ("thread", "fit", "for"):
        if h.get(k) is not None:
            out[k] = h[k]
    return out


def _disc(d: float) -> float:
    return math.pi * d * d / 4.0


def _pair_ligament(holes: list[dict[str, Any]]) -> list[float]:
    out = []
    for i, a in enumerate(holes):
        for b in holes[i + 1:]:
            if a["axis"] != b["axis"] and a["axis"] != [-x for x in b["axis"]]:
                continue
            d = math.dist(a["pos"], b["pos"])
            out.append(d - a["dia_mm"] / 2 - b["dia_mm"] / 2)
    return out


def _min3(xs: list[float]) -> float | None:
    """구멍–가장자리 여유만의 최솟값 (구멍끼리 여유는 뺌 — E6 이 여백으로 고칠 수 있는지 가르는 데 씀)."""
    return round(min(xs), 3) if xs else None


def _geom(kernel: str, lo: Sequence[float], hi: Sequence[float], volume: float, holes: list[dict[str, Any]],
          bodies: list[dict[str, Any]], cyls: list[dict[str, Any]], *, flat: bool, thickness: float | None,
          min_wall: float, ligaments: list[float], bridge: float, **extra: Any) -> dict[str, Any]:
    g = {
        "kernel": kernel, "bbox_min": [round(x, 3) for x in lo], "bbox_max": [round(x, 3) for x in hi],
        "bbox_mm": [round(hi[i] - lo[i], 3) for i in range(3)], "volume_mm3": round(volume, 2),
        "flat": flat, "thickness_mm": thickness, "min_wall_mm": round(min_wall, 3),
        "min_ligament_mm": round(min(ligaments), 3) if ligaments else None,
        "max_bridge_mm": round(bridge, 3), "overhang_deg": 0, "holes": holes, "bodies": bodies, "cyls": cyls,
    }
    g.update(extra)
    return g


def _k_plate(p: dict[str, Any]) -> dict[str, Any]:
    L, W = p["size"]
    T, R = p["t"], p.get("corner_r", 0.0)
    holes = [_hole(h, (h["x"], h["y"], 0.0), [0, 0, 1], T) for h in p.get("holes", [])]
    vol = (L * W - (4 - math.pi) * R * R) * T - sum(_disc(h["dia_mm"]) * T for h in holes)
    lig = [min(L / 2 - abs(h["pos"][0]), W / 2 - abs(h["pos"][1])) - h["dia_mm"] / 2 for h in holes]
    return _geom("plate", (-L / 2, -W / 2, 0.0), (L / 2, W / 2, T), vol, holes,
                 [_box((-L / 2, -W / 2, 0), (L / 2, W / 2, T))], [], flat=True, thickness=T, min_wall=T,
                 ligaments=lig + _pair_ligament(holes), bridge=0.0,
                 outline={"type": "rounded_rect", "size": [L, W], "corner_r": R}, min_edge_ligament_mm=_min3(lig))


def _k_l_bracket(p: dict[str, Any]) -> dict[str, Any]:
    """국부 좌표: 세운 판은 x∈[0,t] (바깥면 x=t), 바닥 다리는 x∈[-a,0], 폭 y∈[-w/2,w/2], 높이 z∈[0,b]."""
    w, a, b, T = p["width"], p["base_len"], p["height"], p["t"]
    hb = [_hole(h, (h["x"], h["y"], 0.0), [0, 0, 1], T) for h in p.get("holes_base", [])]
    hu = [_hole(h, (T, h["y"], h["z"]), [-1, 0, 0], T) for h in p.get("holes_up", [])]
    vol = w * (a * T + T * b) - sum(_disc(h["dia_mm"]) * T for h in hb + hu)
    lig = [min(h["pos"][0] + a, w / 2 - abs(h["pos"][1])) - h["dia_mm"] / 2 for h in hb]
    lig += [min(b - h["pos"][2], w / 2 - abs(h["pos"][1])) - h["dia_mm"] / 2 for h in hu]
    bridge = max([h["dia_mm"] for h in hu], default=0.0)  # 바닥 다리를 베드에 놓고 출력하면 세운 판의 구멍이 수평
    return _geom("l_bracket", (-a, -w / 2, 0.0), (T, w / 2, b), vol, hb + hu,
                 [_box((-a, -w / 2, 0), (0, w / 2, T)), _box((0, -w / 2, 0), (T, w / 2, b))], [],
                 flat=False, thickness=None, min_wall=T, ligaments=lig + _pair_ligament(hb) + _pair_ligament(hu),
                 bridge=bridge, print_face="base", min_edge_ligament_mm=_min3(lig))


BOSS_EMBED_MM = 0.2  # 모서리 보스를 벽에 살짝 묻어 접선(비다양체) 접합을 피한다


def _segment_area(r: float, e: float) -> float:
    """반지름 r 원이 직선을 e 만큼 넘어간 활꼴 넓이."""
    if e <= 0:
        return 0.0
    d = r - e
    return r * r * math.acos(d / r) - d * math.sqrt(max(r * r - d * d, 0.0))


def box_face_frame(face: str, ix: float, iy: float, w: float) -> tuple[list[float], list[float], str]:
    """벽 면 -> (바깥면 위 기준점 계산용 법선, 면 안 수평축, 수평축 이름)."""
    return {"+x": ([1, 0, 0], [0, 1, 0], "y"), "-x": ([-1, 0, 0], [0, 1, 0], "y"),
            "+y": ([0, 1, 0], [1, 0, 0], "x"), "-y": ([0, -1, 0], [1, 0, 0], "x")}[face]


def _k_open_box(p: dict[str, Any]) -> dict[str, Any]:
    ix, iy, iz = p["inner"]
    w, f = p["wall"], p["floor"]
    ox, oy, H = ix + 2 * w, iy + 2 * w, f + iz
    bodies = [_box((-ox / 2, -oy / 2, 0), (ox / 2, oy / 2, f)),
              _box((ix / 2, -oy / 2, f), (ox / 2, oy / 2, H)), _box((-ox / 2, -oy / 2, f), (-ix / 2, oy / 2, H)),
              _box((-ix / 2, iy / 2, f), (ix / 2, oy / 2, H)), _box((-ix / 2, -oy / 2, f), (ix / 2, -iy / 2, H))]
    vol = ox * oy * f + 2 * w * oy * iz + 2 * ix * w * iz
    cyls, holes, lig = [], [], []
    for s in p.get("standoffs", []) + p.get("bosses", []):
        cyls.append({"id": s["id"], "pos": [s["x"], s["y"], f], "axis": [0, 0, 1], "dia_mm": s["d_outer"], "h": s["h"]})
        vol += _disc(s["d_outer"]) * s["h"]
        if s.get("corner"):
            vol -= 2 * _segment_area(s["d_outer"] / 2, BOSS_EMBED_MM) * s["h"]
        holes.append(_hole(s, (s["x"], s["y"], f + s["h"]), [0, 0, -1], s["depth"]))
        vol -= _disc(s["dia_mm"]) * s["depth"]
        lig.append((s["d_outer"] - s["dia_mm"]) / 2)
    for h in p.get("wall_holes", []):
        n, u_ax, _ = box_face_frame(h["face"], ix, iy, w)
        base = [n[0] * ox / 2, n[1] * oy / 2, 0.0]
        pos = [base[0] + u_ax[0] * h["u"], base[1] + u_ax[1] * h["u"], h["v"]]
        holes.append(_hole(h, pos, [-n[0], -n[1], -n[2]], w))
        vol -= _disc(h["dia_mm"]) * w
        half = (iy if h["face"] in ("+x", "-x") else ix) / 2
        lig.append(min(half - abs(h["u"]), H - h["v"], h["v"] - f) - h["dia_mm"] / 2)
    slots = []
    for v in p.get("vents", []):
        vol -= v["l"] * v["w"] * w
        slots.append(dict(v))
    bridge = max([h["dia_mm"] for h in p.get("wall_holes", [])] + [v["w"] for v in p.get("vents", [])], default=0.0)
    return _geom("open_box", (-ox / 2, -oy / 2, 0.0), (ox / 2, oy / 2, H), vol, holes, bodies, cyls,
                 flat=False, thickness=None, min_wall=min(w, f), ligaments=lig, bridge=bridge,
                 slots=slots, inner=[ix, iy, iz], print_face="floor")


KERNELS = {"plate": _k_plate, "l_bracket": _k_l_bracket, "open_box": _k_open_box}


def build(kernel: str, params: dict[str, Any]) -> dict[str, Any]:
    return KERNELS[kernel](params)


# ---------------------------------------------------------------- build123d 소스 (산출물 저장소에 들어가는 CAD 소스)
_SRC_BODY = {
    "plate": '''
with BuildPart() as bp:
    L, W = P["size"]
    with BuildSketch():
        if P.get("corner_r", 0) > 0:
            RectangleRounded(L, W, P["corner_r"])
        else:
            Rectangle(L, W)
    extrude(amount=P["t"])
    for h in P.get("holes", []):
        with Locations((h["x"], h["y"], P["t"] / 2)):
            Cylinder(h["dia_mm"] / 2, P["t"] + 0.2, mode=Mode.SUBTRACT)
result = bp.part
''',
    "l_bracket": '''
with BuildPart() as bp:
    w, a, b, t = P["width"], P["base_len"], P["height"], P["t"]
    with Locations((-a / 2, 0, t / 2)):
        Box(a, w, t)
    with Locations((t / 2, 0, b / 2)):
        Box(t, w, b)
    for h in P.get("holes_base", []):
        with Locations((h["x"], h["y"], t / 2)):
            Cylinder(h["dia_mm"] / 2, t + 0.2, mode=Mode.SUBTRACT)
    for h in P.get("holes_up", []):
        with Locations(Location((t / 2, h["y"], h["z"]), (0, 90, 0))):
            Cylinder(h["dia_mm"] / 2, t + 0.2, mode=Mode.SUBTRACT)
result = bp.part
''',
    "open_box": '''
with BuildPart() as bp:
    ix, iy, iz = P["inner"]
    w, f = P["wall"], P["floor"]
    ox, oy, H = ix + 2 * w, iy + 2 * w, f + iz
    with Locations((0, 0, H / 2)):
        Box(ox, oy, H)
    with Locations((0, 0, f + iz / 2 + 0.1)):
        Box(ix, iy, iz + 0.2, mode=Mode.SUBTRACT)
    for s in P.get("standoffs", []) + P.get("bosses", []):
        with Locations((s["x"], s["y"], f + s["h"] / 2)):
            Cylinder(s["d_outer"] / 2, s["h"])
        with Locations((s["x"], s["y"], f + s["h"] - s["depth"] / 2 + 0.05)):
            Cylinder(s["dia_mm"] / 2, s["depth"] + 0.1, mode=Mode.SUBTRACT)
    FACE = {"+x": ((1, 0), (0, 90, 0)), "-x": ((-1, 0), (0, 90, 0)), "+y": ((0, 1), (90, 0, 0)), "-y": ((0, -1), (90, 0, 0))}
    def at(face, u, v):
        (nx, ny), rot = FACE[face]
        x = nx * (ix / 2 + w / 2) if nx else u
        y = ny * (iy / 2 + w / 2) if ny else u
        return Location((x, y, v), rot)
    for h in P.get("wall_holes", []):
        with Locations(at(h["face"], h["u"], h["v"])):
            Cylinder(h["dia_mm"] / 2, w + 0.4, mode=Mode.SUBTRACT)
    for s in P.get("vents", []):
        (nx, ny), _ = FACE[s["face"]]
        with Locations(at(s["face"], s["u"], s["v"]).position):
            Box(w + 0.4 if nx else s["w"], w + 0.4 if ny else s["w"], s["l"], mode=Mode.SUBTRACT)
result = bp.part
''',
}

_SRC_EXPORT = '''
if __name__ == "__main__":
    import json
    bb = result.bounding_box()
    valid = result.is_valid  # build123d 0.13 부터 속성, 이전 버전은 메서드
    out = {"volume": result.volume, "valid": bool(valid() if callable(valid) else valid),
           "bbox_min": [bb.min.X, bb.min.Y, bb.min.Z], "bbox_max": [bb.max.X, bb.max.Y, bb.max.Z]}
    export_step(result, "part.step")
    export_stl(result, "part.stl")
    try:
        mesher = Mesher()
        mesher.add_shape(result)
        mesher.write("part.3mf")
    except Exception as e:  # 3MF 실패는 STL 로 대신할 수 있다
        out["3mf_error"] = str(e)
    print("HWCOPILOT_MEASURE " + json.dumps(out))
'''


def source(template: str, kernel: str, params: dict[str, Any]) -> str:
    head = (f'# 자동 생성: hwcopilot E6 템플릿 "{template}" (커널 {kernel}). 단위 mm.\n'
            f"# 직접 고치지 말고 그래프의 CadSource.params 를 바꾸세요.\n"
            f"from build123d import *\n\nP = {params!r}\n")
    return head + _SRC_BODY[kernel] + _SRC_EXPORT


@lru_cache(maxsize=1)
def kernel_available() -> bool:
    if os.environ.get("HWCOPILOT_CAD_KERNEL", "").lower() == "builtin":
        return False
    return importlib.util.find_spec("build123d") is not None


def run(template: str, kernel: str, params: dict[str, Any], name: str, timeout_s: int = 180) -> dict[str, Any]:
    """cad.run: 형상을 만들고 파일을 산출물 저장소에 넣는다."""
    return run_many([(template, kernel, params, name)], timeout_s)[0]


# 여러 부품을 build123d 프로세스 하나에서 차례로 만든다. build123d(OCP) import 가 프로세스마다 약 10초라서
# 부품마다 프로세스를 띄우면 그 비용이 부품 수만큼 든다. 부품마다 자기 폴더에서 같은 part.py 를 __main__ 으로 실행하고,
# 출력·오류는 그 폴더의 파일에 따로 남겨 결과를 부품별로 나눈다 (한 부품이 실패해도 나머지는 그대로).
_BATCH_DRIVER = '''
import contextlib, io, os, runpy, sys, traceback
for d in sys.argv[1:]:
    os.chdir(d)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            runpy.run_path("part.py", run_name="__main__")
    except BaseException:
        with open("err.txt", "w", encoding="utf-8") as f:
            f.write(buf.getvalue() + traceback.format_exc())
    with open("out.txt", "w", encoding="utf-8") as f:
        f.write(buf.getvalue())
'''


def run_many(jobs: list[tuple[str, str, dict[str, Any], str]], timeout_s: int = 180) -> list[dict[str, Any]]:
    """cad.run 여러 개를 한 번에: [(template, kernel, params, name)] → 같은 순서의 run 결과.
    결과는 부품마다 cad.run 을 따로 부른 것과 같다 (같은 소스는 저장소 캐시를 쓰고, 나머지만 한 프로세스에서 만든다)."""
    st = artifacts.store()
    outs: list[dict[str, Any]] = []
    todo: list[tuple[int, str, str, str]] = []   # (번호, 이름, 소스, 캐시 키)
    use_kernel = kernel_available()
    for template, kernel, params, name in jobs:
        geom = build(kernel, params)
        src = source(template, kernel, params)
        files = [st.put(src, f"{name}.py", "py"), st.put(render_svg(geom, name), f"{name}.svg", "svg")]
        out: dict[str, Any] = {"kernel": "builtin", "geometry": geom, "files": files, "measured": None, "error": None}
        outs.append(out)
        if not use_kernel:
            continue
        key = "cadrun-" + hashlib.sha256(src.encode("utf-8")).hexdigest()
        hit = st.recall(key)
        if hit and all(st.get(f) is not None for f in hit["files"]):  # 같은 소스는 다시 실행하지 않는다 (부품당 수 초)
            files += [{**f, "name": f"{name}.{f['format']}"} for f in hit["files"]]
            out.update(measured=hit["measured"], kernel="build123d")
            continue
        todo.append((len(outs) - 1, name, src, key))
    if not todo:
        return outs
    with tempfile.TemporaryDirectory() as root:
        dirs = []
        for k, (_i, _name, src, _key) in enumerate(todo):
            d = Path(root) / f"p{k}"
            d.mkdir()
            (d / "part.py").write_text(src, encoding="utf-8")
            dirs.append(d)
        driver = Path(root) / "driver.py"
        driver.write_text(_BATCH_DRIVER, encoding="utf-8")
        proc_err, timed_out = "", False
        try:
            pr = subprocess.run([sys.executable, str(driver), *map(str, dirs)], cwd=root, capture_output=True,
                                text=True, timeout=timeout_s * len(todo), encoding="utf-8")
            proc_err = (pr.stderr or pr.stdout or "").strip()
        except subprocess.TimeoutExpired:
            timed_out = True
        for (i, name, _src, key), d in zip(todo, dirs):
            out = outs[i]
            text = (d / "out.txt").read_text(encoding="utf-8") if (d / "out.txt").exists() else ""
            err = (d / "err.txt").read_text(encoding="utf-8") if (d / "err.txt").exists() else ""
            line = next((ln for ln in text.splitlines() if ln.startswith("HWCOPILOT_MEASURE ")), None)
            if err or line is None:
                if timed_out and not err and not text:
                    out["error"] = f"build123d 실행 시간 초과 ({timeout_s}s)"
                else:
                    out["error"] = (err or text or proc_err).strip()[-800:]
                continue
            out["measured"] = json.loads(line.split(" ", 1)[1])
            out["kernel"] = "build123d"
            made = []
            for ext in ("step", "stl", "3mf"):
                p = d / f"part.{ext}"
                if p.exists():
                    made.append(st.put(_deterministic(p.read_bytes(), ext), f"{name}.{ext}", ext))
            out["files"] += made
            st.remember(key, {"files": made, "measured": out["measured"]})
    return outs


_STEP_TIME = re.compile(rb"(FILE_NAME\('[^']*',')\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_UUID = re.compile(rb"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _deterministic(data: bytes, ext: str) -> bytes:
    """같은 형상이면 같은 바이트가 되도록 만든 시각을 지운다 (STEP 머리말, 3MF zip 항목 시각)."""
    if ext == "step":
        return _STEP_TIME.sub(rb"\g<1>1970-01-01T00:00:00", data)
    if ext == "3mf":
        src = zipfile.ZipFile(io.BytesIO(data))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
            for info in sorted(src.infolist(), key=lambda i: i.filename):
                zi = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                body = src.read(info.filename)
                if info.filename.endswith(".model"):  # lib3mf 가 매번 새로 만드는 UUID 를 순번 기반으로
                    n = iter(range(1 << 30))
                    body = _UUID.sub(lambda m: str(uuid.uuid5(uuid.NAMESPACE_URL, f"{info.filename}#{next(n)}")).encode(), body)
                out.writestr(zi, body)
        return buf.getvalue()
    return data


# ---------------------------------------------------------------- 검사 (사양 단언)
def _chk(cid: str, what: str, value: Any, limit: Any, result: str, unit: str = "mm", note: str = "") -> dict[str, Any]:
    c = {"id": cid, "what": what, "value": value, "limit": limit, "unit": unit, "result": result}
    if note:
        c["note"] = note
    return c


def _line_dist(q: Sequence[float], p: Sequence[float], a: Sequence[float]) -> float:
    d = [q[i] - p[i] for i in range(3)]
    n = math.sqrt(sum(x * x for x in a)) or 1.0
    u = [x / n for x in a]
    t = sum(d[i] * u[i] for i in range(3))
    return math.sqrt(max(sum(x * x for x in d) - t * t, 0.0))


def _bolt_play(h: dict[str, Any]) -> float:
    """여유 구멍 안에서 볼트가 옆으로 움직일 수 있는 거리 (구멍 반지름 − 나사 반지름). 탭·인서트 구멍은 0."""
    if h.get("fit") != "clearance" or not h.get("thread"):
        return 0.0
    return max(0.0, (h["dia_mm"] - fastener(h["thread"])["nominal"]) / 2 - 0.1)


def inspect(geom: dict[str, Any], limits: dict[str, Any], probes: list[dict[str, Any]] | None = None,
            measured: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """cad.inspect: 결정론적 사양 단언. 결과는 pass / warn / fail / skip.

    probes: 구매 부품(또는 다른 전용 부품) 장착 구멍을 이 부품 좌표로 옮긴 점 [{pos, axis, thread, label}].
            같은 나사 규격 구멍이 있고, 그 구멍 축에서 볼트가 들어갈 만큼(여유 구멍의 유격 − 0.1 mm, 최소 0.05 mm)
            가까워야 통과 (점 탐침).
    """
    out = [_chk("C-01", "유효한 솔리드 (부피 > 0)", geom["volume_mm3"], "> 0",
                "pass" if geom["volume_mm3"] > 0 else "fail", "mm3")]
    if measured:
        dv = abs(measured["volume"] - geom["volume_mm3"]) / max(geom["volume_mm3"], 1e-9)
        db = max(abs(a - b) for a, b in zip(measured["bbox_min"] + measured["bbox_max"],
                                             geom["bbox_min"] + geom["bbox_max"]))
        ok = dv <= 0.01 and db <= PROBE_TOL_MM and measured.get("valid", True)
        out.append(_chk("C-02", "커널 측정값 = 설계값 (부피 1%, 경계 상자 0.05 mm)",
                        {"volume_rel": round(dv, 5), "bbox": round(db, 4)}, "1% / 0.05", "pass" if ok else "fail", ""))
    else:
        out.append(_chk("C-02", "커널 측정값 = 설계값", None, None, "skip", "",
                        "builtin 해석 모델만 사용 (build123d 미설치). 값은 해석 계산값"))
    if probes:
        bad = []
        for pr in probes:
            hit = [h for h in geom["holes"]
                   if abs(abs(sum(x * y for x, y in zip(h["axis"], pr["axis"]))) - 1) < 1e-6
                   and h.get("thread") == pr["thread"]
                   and _line_dist(pr["pos"], h["pos"], h["axis"]) <= max(PROBE_TOL_MM, _bolt_play(h))]
            if not hit:
                bad.append(pr["label"])
        out.append(_chk("C-04", "장착 구멍 정렬 (점 탐침)", f"{len(probes) - len(bad)}/{len(probes)}",
                        "모두 일치", "fail" if bad else "pass", "", ("어긋남: " + ", ".join(bad)) if bad else ""))
    mw = limits.get("min_wall_mm")
    if mw is not None:
        out.append(_chk("C-05", "최소 두께·벽", geom["min_wall_mm"], mw, "pass" if geom["min_wall_mm"] >= mw - 1e-9 else "fail"))
    mh = limits.get("min_hole_mm")
    if mh is not None and geom["holes"]:
        v = min(h["dia_mm"] for h in geom["holes"])
        out.append(_chk("C-06", "최소 구멍 지름", v, mh, "pass" if v >= mh - 1e-9 else "fail"))
    ml = limits.get("min_ligament_mm")
    if ml is not None and geom["min_ligament_mm"] is not None:
        v = geom["min_ligament_mm"]
        out.append(_chk("C-07", "구멍–가장자리·구멍 사이 여유", v, ml, "pass" if v >= ml - 1e-9 else "fail"))
    bed = limits.get("bed_mm")
    if bed:
        ok = fits_bed(geom["bbox_mm"], bed)
        out.append(_chk("C-08", "출력 베드 안에 들어감", geom["bbox_mm"], bed, "pass" if ok else "fail"))
    wall_min = library()["insert_wall_min_mm"]
    inserts = [c for c in geom["cyls"]]
    if inserts:
        hole_of = {h["id"]: h for h in geom["holes"]}
        v = min((c["dia_mm"] - hole_of[c["id"]]["dia_mm"]) / 2 for c in inserts if c["id"] in hole_of)
        out.append(_chk("C-10", "인서트 보스 둘레 벽", round(v, 3), wall_min,
                        "pass" if v >= wall_min - 1e-9 else "fail", "mm", library()["insert_src"]))
    return out


def fits_bed(bbox: Sequence[float], bed: Sequence[float] | None) -> bool:
    """베드에 들어가는가. 모든 커널은 출력·절단 자세(바닥면·판 면이 아래, z 위)로 모델링되어 있으므로
    z 는 베드 높이와, 바닥 x·y 는 베드 x·y 와 (z 축으로 90° 돌려 놓는 것만 허용해) 비교한다.
    세 축을 마음대로 바꾸면 3 mm 판을 모로 세워 '들어간다'고 판정해 버린다 (FDM 설정: 가장 넓은 평면을 베드에)."""
    if not bed:
        return True
    foot, bfoot = sorted(bbox[:2]), sorted(bed[:2])
    return foot[0] <= bfoot[0] + 1e-9 and foot[1] <= bfoot[1] + 1e-9 and bbox[2] <= bed[2] + 1e-9


def failed(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in checks if c["result"] == "fail"]


# ---------------------------------------------------------------- 그림 (cad.render) — SVG, 외부 도구 없음
_STYLE = ("<style>.b{fill:#e8e6e1;stroke:#333;stroke-width:.4}.h{fill:#fff;stroke:#333;stroke-width:.3}"
          ".c{fill:#d6d3cc;stroke:#333;stroke-width:.3}.t{font:4px sans-serif;fill:#222}"
          ".d{stroke:#c33;stroke-width:.25;fill:none}.k{font:3.2px sans-serif;fill:#222}</style>")


def _view_shapes(geom: dict[str, Any], view: str) -> tuple[list[str], tuple[float, float, float, float]]:
    """view: 'top' (x→, y↑) 또는 'front' (x→, z↑). 반환: (svg 요소, 범위 x0,y0,x1,y1)."""
    ia, ib = (0, 1) if view == "top" else (0, 2)
    lo, hi = geom["bbox_min"], geom["bbox_max"]
    els = []

    def rect(a0, b0, a1, b1, cls):
        els.append(f'<rect class="{cls}" x="{a0:.2f}" y="{-b1:.2f}" width="{a1 - a0:.2f}" height="{b1 - b0:.2f}"/>')

    r = 0.0
    if view == "top" and geom.get("outline", {}).get("corner_r"):
        r = geom["outline"]["corner_r"]
    for b in geom["bodies"]:
        a0, b0, a1, b1 = b["min"][ia], b["min"][ib], b["max"][ia], b["max"][ib]
        if r:
            els.append(f'<rect class="b" x="{a0:.2f}" y="{-b1:.2f}" width="{a1 - a0:.2f}" height="{b1 - b0:.2f}" rx="{r:.2f}"/>')
        else:
            rect(a0, b0, a1, b1, "b")
    for c in geom["cyls"]:
        x, y, z = c["pos"]
        if view == "top":
            els.append(f'<circle class="c" cx="{x:.2f}" cy="{-y:.2f}" r="{c["dia_mm"] / 2:.2f}"/>')
        else:
            rect(x - c["dia_mm"] / 2, z, x + c["dia_mm"] / 2, z + c["h"], "c")
    view_axis = [0, 0, 1] if view == "top" else [0, 1, 0]
    for h in geom["holes"]:
        if [abs(v) for v in h["axis"]] == view_axis:
            a, b = h["pos"][ia], h["pos"][ib]
            els.append(f'<circle class="h" cx="{a:.2f}" cy="{-b:.2f}" r="{h["dia_mm"] / 2:.2f}"/>')
    return els, (lo[ia], lo[ib], hi[ia], hi[ib])


def render_svg(geom: dict[str, Any], title: str, drawing: dict[str, Any] | None = None) -> str:
    """윗면도 + 정면도. drawing 을 주면 치수·구멍 표·표제란을 넣은 제작 도면 (E8 export.drawing)."""
    pad, gap = 12.0, 18.0
    top, (tx0, ty0, tx1, ty1) = _view_shapes(geom, "top")
    front, (fx0, fz0, fx1, fz1) = _view_shapes(geom, "front")
    w_top, h_top = tx1 - tx0, ty1 - ty0
    w_fr, h_fr = fx1 - fx0, fz1 - fz0
    width = pad * 2 + w_top + gap + w_fr
    height = pad * 2 + max(h_top, h_fr) + 10
    table_h = 0.0
    if drawing:
        table_h = 8 + 4.5 * (len(geom["holes"]) + 1) + 22
        width = max(width, 150.0)
    height += table_h
    ox_top, oy_top = pad - tx0, pad + 6 + ty1
    ox_fr, oy_fr = pad + w_top + gap - fx0, pad + 6 + fz1
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.1f} {height:.1f}" '
             f'width="{width * 3:.0f}" height="{height * 3:.0f}">', _STYLE,
             f'<rect x="0" y="0" width="{width:.1f}" height="{height:.1f}" fill="#fff"/>',
             f'<text class="t" x="{pad}" y="7">{title}</text>',
             f'<g transform="translate({ox_top:.2f},{oy_top:.2f})">' + "".join(top) + "</g>",
             f'<g transform="translate({ox_fr:.2f},{oy_fr:.2f})">' + "".join(front) + "</g>",
             f'<text class="k" x="{pad}" y="{oy_top - ty1 - 1.5:.1f}">윗면</text>',
             f'<text class="k" x="{pad + w_top + gap}" y="{oy_fr - fz1 - 1.5:.1f}">정면</text>']
    if drawing:
        L, W, H = geom["bbox_mm"]
        yb = oy_top - ty0 + 4
        parts.append(f'<line class="d" x1="{pad}" y1="{yb:.2f}" x2="{pad + w_top:.2f}" y2="{yb:.2f}"/>')
        parts.append(f'<text class="k" x="{pad + w_top / 2 - 4:.2f}" y="{yb + 4:.2f}">{L:g}</text>')
        xb = pad + w_top + 3
        parts.append(f'<text class="k" x="{xb:.2f}" y="{oy_top - (ty0 + ty1) / 2:.2f}">{W:g}</text>')
        parts.append(f'<text class="k" x="{pad + w_top + gap + w_fr + 2:.2f}" y="{oy_fr - (fz0 + fz1) / 2:.2f}">{H:g}</text>')
        y = pad + 16 + max(h_top, h_fr)
        parts.append(f'<text class="k" x="{pad}" y="{y:.1f}">구멍 표 (원점: 경계 상자 중심 바닥, 단위 mm)</text>')
        y += 4.5
        parts.append(f'<text class="k" x="{pad}" y="{y:.1f}">ID   X   Y   Z   지름   나사·끼움</text>')
        for h in geom["holes"]:
            y += 4.5
            x0, y0, z0 = h["pos"]
            tag = (h.get("thread") or "") + (" " + h["fit"] if h.get("fit") else "")
            parts.append(f'<text class="k" x="{pad}" y="{y:.1f}">{h["id"]}   {x0:g}   {y0:g}   {z0:g}   '
                         f'Ø{h["dia_mm"]:g}   {tag}</text>')
        y += 6
        tb = drawing
        parts.append(f'<rect class="d" x="{pad}" y="{y:.1f}" width="{width - 2 * pad:.1f}" height="16" style="stroke:#333"/>')
        parts.append(f'<text class="k" x="{pad + 2}" y="{y + 5:.1f}">{tb.get("name", title)} · 재료 {tb.get("material", "")} · '
                     f'수량 {tb.get("qty", 1)} · 단위 mm</text>')
        parts.append(f'<text class="k" x="{pad + 2}" y="{y + 10:.1f}">일반 공차 {tb.get("general_tolerance", "ISO 2768-m")} · '
                     f'나사는 모델링하지 않음 (탭 구멍 + 표의 나사 표기)</text>')
        parts.append(f'<text class="k" x="{pad + 2}" y="{y + 14.5:.1f}">{tb.get("note", "")}</text>')
    parts.append("</svg>")
    return "".join(parts)


# ---------------------------------------------------------------- DXF (평판 레이저용, R12 ASCII)
def export_dxf(geom: dict[str, Any], layer: str = "CUT") -> str:
    """1:1 mm, 단일 레이어, 닫힌 윤곽(직선+호), 구멍은 원. 치수·표제란·글자 없음 (업체 반려 사유 회피)."""
    if geom["kernel"] != "plate":
        raise ValueError("DXF 는 평판(plate) 형상만 지원합니다")
    L, W = geom["outline"]["size"]
    R = geom["outline"]["corner_r"]
    sx, sy = L / 2, W / 2  # 양수 사분면으로 옮긴다
    ents: list[str] = []

    def line(x1, y1, x2, y2):
        ents.append(f"0\nLINE\n8\n{layer}\n10\n{x1 + sx:.4f}\n20\n{y1 + sy:.4f}\n30\n0.0\n"
                    f"11\n{x2 + sx:.4f}\n21\n{y2 + sy:.4f}\n31\n0.0\n")

    def arc(cx, cy, r, a0, a1):
        ents.append(f"0\nARC\n8\n{layer}\n10\n{cx + sx:.4f}\n20\n{cy + sy:.4f}\n30\n0.0\n40\n{r:.4f}\n50\n{a0:.1f}\n51\n{a1:.1f}\n")

    hx, hy = L / 2, W / 2
    line(-hx + R, -hy, hx - R, -hy)
    line(hx, -hy + R, hx, hy - R)
    line(hx - R, hy, -hx + R, hy)
    line(-hx, hy - R, -hx, -hy + R)
    if R > 0:
        arc(hx - R, hy - R, R, 0, 90)
        arc(-hx + R, hy - R, R, 90, 180)
        arc(-hx + R, -hy + R, R, 180, 270)
        arc(hx - R, -hy + R, R, 270, 360)
    for h in geom["holes"]:
        x, y, _ = h["pos"]
        ents.append(f"0\nCIRCLE\n8\n{layer}\n10\n{x + sx:.4f}\n20\n{y + sy:.4f}\n30\n0.0\n40\n{h['dia_mm'] / 2:.4f}\n")
    head = "0\nSECTION\n2\nHEADER\n9\n$ACADVER\n1\nAC1009\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n"
    return head + "0\nSECTION\n2\nENTITIES\n" + "".join(ents) + "0\nENDSEC\n0\nEOF\n"


def mass_g(volume_mm3: float, density_g_cm3: float, fill_ratio: float) -> dict[str, Any]:
    """calc.mass_from_volume: 질량 = 부피 × 밀도 × 채움 비율."""
    v = round(volume_mm3 / 1000.0 * density_g_cm3 * fill_ratio, 2)
    return {"value": v, "unit": "g", "formula": "volume_mm3/1000 * density_g_cm3 * fill_ratio",
            "inputs": {"volume_mm3": volume_mm3, "density_g_cm3": density_g_cm3, "fill_ratio": fill_ratio}}


def _register() -> None:
    from ..engines.e13_verify import register_calc
    register_calc("calc.mass_from_volume", mass_g)


_register()
