"""좌표계와 자세 (E6·E7·E9 공용, 같은 입력 → 같은 출력).

규약 (E4 형식 확정 전까지의 제안 — tests/fixtures/sample_part.json 과 맞춤):
  - 길이 단위 mm, 각도 단위 도(°).
  - 세계 좌표: x 앞(차량 진행 방향), y 왼쪽, z 위.
  - 구매 부품 좌표: 외형 상자(mech.envelope_mm)의 바닥면 중심이 원점, z 위.
  - mount_hole 의 pos 는 구멍이 장착면과 만나는 점, axis 는 장착면에서 부품 안쪽으로 들어가는 방향.
    (견본의 서보 구멍 pos z=28, axis +z = 날개 아랫면에 놓고 위로 나사를 넣는다)
  - 자세(rot)는 [rx, ry, rz] 오일러각, R = Rz·Ry·Rx. 90° 단위만 쓴다.
    조립체의 대부분이 직각으로 붙고, 직각만 쓰면 간섭 검사를 축 정렬 상자로 정확히 할 수 있다.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Sequence

Vec = tuple[float, float, float]
Mat = tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]

_CS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def _cs(deg: float) -> tuple[int, int]:
    d = int(round(deg)) % 360
    if d not in _CS:
        raise ValueError(f"90° 단위 회전만 지원합니다: {deg}")
    return _CS[d]


def _rx(d: float) -> Mat:
    c, s = _cs(d)
    return ((1, 0, 0), (0, c, -s), (0, s, c))


def _ry(d: float) -> Mat:
    c, s = _cs(d)
    return ((c, 0, s), (0, 1, 0), (-s, 0, c))


def _rz(d: float) -> Mat:
    c, s = _cs(d)
    return ((c, -s, 0), (s, c, 0), (0, 0, 1))


def mat_mul(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> Mat:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3))  # type: ignore[return-value]


def mat_vec(m: Sequence[Sequence[float]], v: Sequence[float]) -> Vec:
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


def rot_matrix(rot: Sequence[float]) -> Mat:
    rx, ry, rz = rot
    return mat_mul(_rz(rz), mat_mul(_ry(ry), _rx(rx)))


@lru_cache(maxsize=1)
def all_rotations() -> tuple[tuple[tuple[int, int, int], Mat], ...]:
    """직각 회전 24가지. 같은 행렬은 처음 나온 오일러각으로 대표한다 (결정론적)."""
    seen: dict[Mat, tuple[int, int, int]] = {}
    for rz in (0, 90, 180, 270):
        for ry in (0, 90, 180, 270):
            for rx in (0, 90, 180, 270):
                m = rot_matrix((rx, ry, rz))
                seen.setdefault(m, (rx, ry, rz))
    return tuple((e, m) for m, e in seen.items())


def euler_of(m: Mat) -> list[int]:
    for e, mm in all_rotations():
        if mm == m:
            return list(e)
    raise ValueError("직각 회전 행렬이 아닙니다")


def _ivec(v: Sequence[float]) -> tuple[int, int, int]:
    return tuple(int(round(x)) for x in v)  # type: ignore[return-value]


def choose_rotation(a_local: Sequence[float], a_to: Sequence[float],
                    pref_local: Sequence[float] | None = None, pref_to: Sequence[float] | None = None) -> Mat:
    """R·a_local = a_to 를 만족하는 회전 중 R·pref_local 이 pref_to 에 가장 가까운 것."""
    a, to = _ivec(a_local), _ivec(a_to)
    best: tuple[float, Mat] | None = None
    for _e, m in all_rotations():
        if _ivec(mat_vec(m, a)) != to:
            continue
        score = 0.0
        if pref_local is not None and pref_to is not None:
            score = sum(x * y for x, y in zip(mat_vec(m, pref_local), pref_to))
        if best is None or score > best[0] + 1e-9:
            best = (score, m)
    if best is None:
        raise ValueError(f"축 {a_local} 를 {a_to} 로 보내는 직각 회전이 없습니다")
    return best[1]


# ---------------------------------------------------------------- 변환 (R, t): world = R·v + t
Transform = tuple[Mat, Vec]
IDENTITY: Transform = (rot_matrix((0, 0, 0)), (0.0, 0.0, 0.0))


def make(rot: Sequence[float], pos: Sequence[float]) -> Transform:
    return rot_matrix(rot), (float(pos[0]), float(pos[1]), float(pos[2]))


def apply(tf: Transform, v: Sequence[float]) -> Vec:
    r, t = tf
    x = mat_vec(r, v)
    return (x[0] + t[0], x[1] + t[1], x[2] + t[2])


def apply_dir(tf: Transform, v: Sequence[float]) -> Vec:
    return mat_vec(tf[0], v)


def compose(parent: Transform, child: Transform) -> Transform:
    """parent 좌표계 안에 놓인 child 의 세계 변환."""
    return mat_mul(parent[0], child[0]), apply(parent, child[1])


def box_corners(bmin: Sequence[float], bmax: Sequence[float]) -> list[Vec]:
    return [(x, y, z) for x in (bmin[0], bmax[0]) for y in (bmin[1], bmax[1]) for z in (bmin[2], bmax[2])]


def aabb(bmin: Sequence[float], bmax: Sequence[float], tf: Transform) -> tuple[Vec, Vec]:
    pts = [apply(tf, c) for c in box_corners(bmin, bmax)]
    lo = tuple(min(p[i] for p in pts) for i in range(3))
    hi = tuple(max(p[i] for p in pts) for i in range(3))
    return lo, hi  # type: ignore[return-value]


def rnd(v: Sequence[float], nd: int = 3) -> list[float]:
    return [round(float(x) + 0.0, nd) + 0.0 for x in v]


def envelope_box(mech: dict) -> tuple[Vec, Vec]:
    """구매 부품 외형 상자 (바닥면 중심 원점)."""
    ex, ey, ez = mech["envelope_mm"]
    return (-ex / 2, -ey / 2, 0.0), (ex / 2, ey / 2, float(ez))
