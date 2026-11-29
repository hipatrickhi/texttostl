"""build123d 커널로 STL·STEP·3MF 를 실제로 만드는지 확인 (cad.run 의 build123d 경로).

템플릿마다 CAD 프로세스를 하나씩 띄워 느리므로(부품당 약 6초) 원할 때만 돈다:
    $env:HWCOPILOT_TEST_CAD = "1"; python -m pytest tests/test_cad_kernel.py -q
build123d 가 없으면 건너뛴다 (`pip install -e .[cad]`).
"""
import os
import struct
from collections import Counter

import pytest

from hwcopilot.services import artifacts, cad

pytestmark = [
    pytest.mark.skipif(os.environ.get("HWCOPILOT_TEST_CAD") != "1",
                       reason="느린 CAD 테스트: HWCOPILOT_TEST_CAD=1 일 때만 실행"),
    pytest.mark.skipif(__import__("importlib").util.find_spec("build123d") is None,
                       reason="build123d 미설치 (pip install -e .[cad])"),
]

CASES = {
    "plate": ("base_plate", {
        "size": [80.0, 60.0], "t": 3.0, "corner_r": 4.0,
        "holes": [{"id": "H1", "x": -30.0, "y": -20.0, "dia_mm": 3.4, "thread": "M3"},
                  {"id": "H2", "x": 30.0, "y": 20.0, "dia_mm": 3.4, "thread": "M3"}]}),
    "l_bracket": ("sensor_bracket", {
        "width": 20.0, "base_len": 22.0, "height": 30.0, "t": 3.0,
        "holes_base": [{"id": "B1", "x": -11.0, "y": 0.0, "dia_mm": 3.4, "thread": "M3"}],
        "holes_up": [{"id": "U1", "y": 0.0, "z": 20.0, "dia_mm": 3.4, "thread": "M3"}]}),
    "open_box": ("enclosure", {
        "inner": [60.0, 40.0, 25.0], "wall": 2.0, "floor": 2.0,
        "standoffs": [{"id": "S1", "x": -20.0, "y": -10.0, "d_outer": 7.0, "h": 5.0, "dia_mm": 3.9, "depth": 4.5}],
        "bosses": [],
        "wall_holes": [{"id": "W1", "face": "+x", "u": 0.0, "v": 12.0, "dia_mm": 10.0}],
        "vents": [{"face": "-y", "u": 0.0, "v": 15.0, "l": 16.0, "w": 2.0}]}),
}


@pytest.fixture
def build123d_kernel(monkeypatch):
    """conftest 가 켜 둔 builtin 강제를 이 테스트에서만 끈다."""
    monkeypatch.delenv("HWCOPILOT_CAD_KERNEL", raising=False)
    cad.kernel_available.cache_clear()
    yield
    cad.kernel_available.cache_clear()


def _stl_triangles(data: bytes) -> list[tuple]:
    n = struct.unpack_from("<I", data, 80)[0]
    assert len(data) == 84 + 50 * n, "이진 STL 길이가 삼각형 수와 맞지 않음"
    return [struct.unpack_from("<12f", data, 84 + 50 * i)[3:] for i in range(n)]


def _mesh_check(tris: list[tuple]) -> tuple[int, float]:
    """(짝이 안 맞는 모서리 수, 메시 부피). 닫힌 다양체면 모든 모서리가 정확히 두 삼각형에 속한다."""
    edges: Counter = Counter()
    vol = 0.0
    for t in tris:
        a, b, c = t[0:3], t[3:6], t[6:9]
        for e in ((a, b), (b, c), (c, a)):
            edges[tuple(sorted(e))] += 1
        vol += (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
                + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return sum(1 for v in edges.values() if v != 2), vol


@pytest.mark.parametrize("kernel", list(CASES))
def test_build123d_exports_watertight_stl(build123d_kernel, kernel):
    template, params = CASES[kernel]
    run = cad.run(template, kernel, params, f"t_{kernel}")
    assert run["error"] is None, run["error"]
    assert run["kernel"] == "build123d"

    formats = {f["format"] for f in run["files"]}
    assert {"py", "svg", "step", "stl", "3mf"} <= formats

    geom = run["geometry"]
    c02 = next(c for c in cad.inspect(geom, {}, None, run["measured"]) if c["id"] == "C-02")
    assert c02["result"] == "pass", c02

    stl = next(f for f in run["files"] if f["format"] == "stl")
    bad_edges, vol = _mesh_check(_stl_triangles(artifacts.store().get(stl)))
    assert bad_edges == 0
    assert abs(vol - geom["volume_mm3"]) / geom["volume_mm3"] < 0.005
