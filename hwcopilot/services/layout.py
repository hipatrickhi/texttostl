"""배치 서비스 — layout.pack / layout.mount_on_face / layout.solve / collide.check (E6·E7 공용).

E6 은 전용 부품을 설계하면서 구매 부품이 놓일 자리(site)를 정해 CustomPart.mates_with 에 적고,
E7 은 그 자리를 따라 조립 트리를 풀어 세계 좌표 Placement 를 만들고 간섭·여유를 검사한다.
두 엔진이 같은 함수를 쓰므로, E6 이 뚫은 구멍과 E7 이 놓은 부품 위치가 어긋날 수 없다.
좌표 규약은 frames.py 참고. 간섭 검사는 축 정렬 상자(AABB) 기준 — 직각 자세만 쓰므로 외형 상자끼리는 정확하다.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Sequence

from . import frames as fr

TOUCH_TOL_MM = 0.05          # 이보다 얕게 겹치면 '닿음'으로 본다
CONNECTOR_HALF_WIDTH_MM = 5.0  # 커넥터 여유 공간의 단면 반폭 (connector.width_mm 가 없을 때 default)


# ---------------------------------------------------------------- 부품 특징
def features(mech: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [f for f in mech.get("features", []) if f.get("kind") == kind]


def mount_group(mech: dict[str, Any]) -> tuple[tuple[int, int, int], list[dict[str, Any]]] | None:
    """장착 구멍을 축 방향별로 묶어 가장 큰 묶음을 고른다 (같으면 +z 우선)."""
    holes = features(mech, "mount_hole")
    if not holes:
        return None
    cnt = Counter(tuple(int(round(a)) for a in h["axis"]) for h in holes)
    axis = max(cnt, key=lambda a: (cnt[a], a == (0, 0, 1), a))
    return axis, [h for h in holes if tuple(int(round(x)) for x in h["axis"]) == axis]


def mating_center(mech: dict[str, Any], axis: Sequence[int], holes: list[dict[str, Any]]) -> fr.Vec:
    """외형 중심을 장착면(구멍 시작점이 놓인 면)으로 투영한 점."""
    c = (0.0, 0.0, mech["envelope_mm"][2] / 2)
    h0 = holes[0]["pos"]
    d = sum((h0[i] - c[i]) * axis[i] for i in range(3))
    return (c[0] + d * axis[0], c[1] + d * axis[1], c[2] + d * axis[2])


def mount_on_face(mech: dict[str, Any], normal: Sequence[int], pref_local: Sequence[float] = (1, 0, 0),
                  pref_to: Sequence[float] | None = None, at: Sequence[float] = (0.0, 0.0, 0.0),
                  axis: Sequence[int] | None = None) -> dict[str, Any] | None:
    """부품의 장착면을 부모 면(바깥 법선 normal) 위 점 at 에 붙이는 자세와 위치.

    반환: {"rot", "pos", "tf", "holes": [{id, pos(부모 좌표), axis(부모 좌표), dia_mm}]}
    """
    grp = mount_group(mech)
    if grp is None:
        return None
    a, holes = grp
    if axis is not None:
        a = tuple(axis)
        holes = [h for h in features(mech, "mount_hole") if tuple(int(round(x)) for x in h["axis"]) == a]
    R = fr.choose_rotation(a, normal, pref_local, pref_to if pref_to is not None else pref_local)
    mc = mating_center(mech, a, holes)
    rmc = fr.mat_vec(R, mc)
    pos = (at[0] - rmc[0], at[1] - rmc[1], at[2] - rmc[2])
    tf = (R, pos)
    return {"rot": fr.euler_of(R), "pos": fr.rnd(pos), "tf": tf,
            "holes": [{"id": h["id"], "pos": fr.rnd(fr.apply(tf, h["pos"])), "axis": list(fr.apply_dir(tf, h["axis"])),
                       "dia_mm": h["dia_mm"], "depth_mm": h.get("depth_mm")} for h in holes]}


def body_box(mech_or_geom: dict[str, Any]) -> tuple[fr.Vec, fr.Vec]:
    if "envelope_mm" in mech_or_geom:
        return fr.envelope_box(mech_or_geom)
    return tuple(mech_or_geom["bbox_min"]), tuple(mech_or_geom["bbox_max"])  # type: ignore[return-value]


def keepout_points(mech: dict[str, Any]) -> list[fr.Vec]:
    pts = []
    for c in features(mech, "connector"):
        k = c.get("keepout_mm", 0)
        d = c.get("exit_dir", [0, 0, 0])
        pts.append((c["pos"][0] + d[0] * k, c["pos"][1] + d[1] * k, c["pos"][2] + d[2] * k))
    return pts


def extent(mech: dict[str, Any], tf: fr.Transform, with_keepout: bool = True) -> tuple[fr.Vec, fr.Vec]:
    """부모 좌표에서 외형(+ 커넥터 여유) 범위."""
    lo, hi = fr.aabb(*fr.envelope_box(mech), tf)
    if with_keepout:
        for p in keepout_points(mech):
            q = fr.apply(tf, p)
            lo = tuple(min(lo[i], q[i]) for i in range(3))  # type: ignore[assignment]
            hi = tuple(max(hi[i], q[i]) for i in range(3))  # type: ignore[assignment]
    return lo, hi


def shaft_mate(motor_tf: fr.Transform, motor_mech: dict[str, Any], wheel_mech: dict[str, Any],
               gap_mm: float = 1.0) -> fr.Transform | None:
    """바퀴 구멍(bore)을 모터 축(shaft)에 끼운 바퀴의 변환 (motor_tf 와 같은 좌표계)."""
    sh, bo = features(motor_mech, "shaft"), features(wheel_mech, "bore")
    if not sh or not bo:
        return None
    s, b = sh[0], bo[0]
    ax = fr.apply_dir(motor_tf, s["axis"])
    R = fr.choose_rotation(b["axis"], ax, (0, 0, 1), fr.apply_dir(motor_tf, (0, 0, 1)))
    p = fr.apply(motor_tf, s["pos"])
    p = (p[0] + ax[0] * gap_mm, p[1] + ax[1] * gap_mm, p[2] + ax[2] * gap_mm)
    rb = fr.mat_vec(R, b["pos"])
    return R, (p[0] - rb[0], p[1] - rb[1], p[2] - rb[2])


def flip_about_x(tf: fr.Transform, yc: float, zc: float) -> fr.Transform:
    """부모 좌표의 x 축에 평행하고 (yc, zc) 를 지나는 축으로 180° 돌린 변환 (좌우 대칭 장착용)."""
    flip = (fr.rot_matrix((180, 0, 0)), (0.0, 2 * yc, 2 * zc))
    return fr.compose(flip, tf)


# ---------------------------------------------------------------- 판 위 배치 (layout.pack)
ZONE_ORDER = ("front", "center", "rear")


def pack_rows(items: list[dict[str, Any]], max_width: float, gap: float, margin: float,
              min_size: float = 0.0) -> dict[str, Any]:
    """앞(+x)에서 뒤로 줄을 채우는 결정론적 배치.

    items: [{"key", "dx", "dy", "zone", "flush_front"?}]  (dx: 앞뒤 길이, dy: 좌우 폭)
    반환: {"size": [L, W], "at": {key: [x, y]}}  (항목 범위 상자의 중심)
    """
    rows: list[list[dict[str, Any]]] = []
    for zone in ZONE_ORDER:
        cur: list[dict[str, Any]] = []
        zitems = [i for i in items if i.get("zone", "center") == zone]
        if not rows:  # 앞에 붙이는 항목(flush_front)은 맨 앞 줄에만 놓을 수 있다: 먼저 놓고, 넘쳐도 줄을 접지 않는다 (판 폭이 늘어남)
            zitems = [i for i in zitems if i.get("flush_front")] + [i for i in zitems if not i.get("flush_front")]
        for it in zitems:
            width = sum(c["dy"] for c in cur) + gap * len(cur) + it["dy"]
            if cur and width > max_width and not (not rows and it.get("flush_front")):
                rows.append(cur)
                cur = []
            cur.append(it)
        if cur:
            rows.append(cur)
    depths = [max(i["dx"] for i in r) for r in rows]
    widths = [sum(i["dy"] for i in r) + gap * (len(r) - 1) for r in rows]
    L = max(sum(depths) + gap * max(len(rows) - 1, 0) + 2 * margin, min_size)
    W = max((max(widths) if widths else 0) + 2 * margin, min_size)
    at: dict[str, list[float]] = {}
    x = L / 2 - margin
    for ri, (r, depth, width) in enumerate(zip(rows, depths, widths)):
        cx = x - depth / 2
        y = width / 2
        for it in r:
            ix = (L / 2 - it["dx"] / 2) if it.get("flush_front") and ri == 0 else cx
            at[it["key"]] = [round(ix, 3), round(y - it["dy"] / 2, 3)]
            y -= it["dy"] + gap
        x -= depth + gap
    return {"size": [round(L, 3), round(W, 3)], "at": at}


# ---------------------------------------------------------------- 조립 트리 풀기 (layout.solve)
def site_transform(site: dict[str, Any]) -> fr.Transform:
    return fr.make(site["rot"], site["pos"])


def solve(custom: dict[str, dict[str, Any]], parts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """CustomPart.mates_with 를 따라 세계 변환을 구한다.

    바탕(carrier) 전용 부품을 원점에 두고, 자리(site)마다 자식 단위의 변환 = 부모 변환 ∘ 자리 변환.
    site.unit 이 "same" 이면 부모와 같은 번호의 자식 단위.
    반환: {"tf": {(id, unit): Transform}, "parent": {(id, unit): (부모 id, 부모 unit, site)}, "unplaced": [...]}.
    """
    tf: dict[tuple[str, int], fr.Transform] = {}
    parent: dict[tuple[str, int], tuple[str, int, dict[str, Any]]] = {}
    roots = sorted(cid for cid, c in custom.items() if c.get("carrier"))
    for r in roots:
        tf[(r, 0)] = fr.IDENTITY
    frontier = [(r, 0) for r in roots]
    while frontier:
        nxt = []
        for pid, pu in frontier:
            node = custom.get(pid) or parts.get(pid) or {}
            for site in node.get("mates_with", []):
                if "parent_unit" in site and int(site["parent_unit"]) != pu:
                    continue
                cu = pu if site.get("unit") == "same" else int(site.get("unit", 0))
                key = (site["part"], cu)
                if key in tf:
                    continue
                tf[key] = fr.compose(tf[(pid, pu)], site_transform(site))
                parent[key] = (pid, pu, site)
                nxt.append(key)
        frontier = nxt
    units = [(pid, u) for pid, p in parts.items() for u in range(int(p.get("qty", 1)))]
    units += [(cid, u) for cid, c in custom.items() for u in range(int(c.get("qty", 1)))]
    unplaced = sorted(k for k in units if k not in tf)
    return {"tf": tf, "parent": parent, "unplaced": unplaced}


def place_loose(boxes: list[tuple[tuple[str, int], fr.Vec, fr.Vec]], start_x: float, gap: float = 10.0
                ) -> dict[tuple[str, int], fr.Transform]:
    """고정 위치가 없는 부품을 조립체 뒤쪽 바닥에 한 줄로 늘어놓는다 (질량 계산용, 근사)."""
    out = {}
    x = start_x
    for key, lo, hi in boxes:
        dx = hi[0] - lo[0]
        out[key] = (fr.IDENTITY[0], (x - dx / 2 - (lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]))
        x -= dx + gap
    return out


# ---------------------------------------------------------------- 간섭·여유 (collide.check)
def overlap(a: tuple[Sequence[float], Sequence[float]], b: tuple[Sequence[float], Sequence[float]]) -> list[float]:
    return [min(a[1][i], b[1][i]) - max(a[0][i], b[0][i]) for i in range(3)]


def collide(bodies: list[dict[str, Any]], keepouts: Iterable[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    """bodies: [{"key", "box": (lo, hi), "skip": bool}]. 서로 TOUCH_TOL 보다 깊게 겹치면 간섭.

    keepouts: [{"key"(주인), "box", "label"}] — 커넥터를 꽂을 자리에 다른 몸체가 들어오면 여유 부족.
    """
    out = []
    live = [b for b in bodies if not b.get("skip")]
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            if a["key"] == b["key"]:  # 한 부품의 몸체끼리는 보지 않는다
                continue
            ov = overlap(a["box"], b["box"])
            if not all(o > TOUCH_TOL_MM for o in ov):
                continue
            if any(x["kind"] == "collision" and {x["a"], x["b"]} == {a["key"], b["key"]} for x in out):
                continue  # 같은 두 부품의 다른 몸체끼리 겹침은 한 번만
            out.append({"kind": "collision", "a": a["key"], "b": b["key"],
                        "depth_mm": round(min(ov), 2), "volume_mm3": round(ov[0] * ov[1] * ov[2], 1)})
    for k in keepouts:
        for b in live:
            if b["key"] in (k["key"], k.get("parent")):
                continue
            ov = overlap(k["box"], b["box"])
            if all(o > TOUCH_TOL_MM for o in ov):
                out.append({"kind": "keepout", "a": k["key"], "b": b["key"], "label": k["label"],
                            "depth_mm": round(min(ov), 2)})
    return out


def connector_boxes(mech: dict[str, Any], tf: fr.Transform) -> list[tuple[str, tuple[fr.Vec, fr.Vec]]]:
    out = []
    for c in features(mech, "connector"):
        h = c.get("width_mm", 2 * CONNECTOR_HALF_WIDTH_MM) / 2
        k = c.get("keepout_mm", 0)
        if not k:
            continue
        d = c.get("exit_dir", [0, 0, 0])
        p0 = c["pos"]
        p1 = [p0[i] + d[i] * k for i in range(3)]
        lo = [min(p0[i], p1[i]) - (0 if d[i] else h) for i in range(3)]
        hi = [max(p0[i], p1[i]) + (0 if d[i] else h) for i in range(3)]
        # 부품 표면에서 조금 떨어진 곳부터 본다 (자기 몸체와 맞닿은 부분 제외)
        for i in range(3):
            if d[i] > 0:
                lo[i] += TOUCH_TOL_MM * 2
            elif d[i] < 0:
                hi[i] -= TOUCH_TOL_MM * 2
        out.append((c["id"], fr.aabb(lo, hi, tf)))
    return out
