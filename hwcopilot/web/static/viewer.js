// 가벼운 STL 미리보기 (외부 라이브러리 없음). 드래그: 회전, 휠·두 손가락: 확대.
// 삼각형을 깊이 순으로 그리는 화가 알고리즘 + 면 법선 조명. 수만 개 삼각형까지 무난하다.

function parseSTL(buf) {
  const dv = new DataView(buf);
  if (buf.byteLength >= 84) {
    const n = dv.getUint32(80, true);
    if (84 + n * 50 === buf.byteLength) {           // 이진 STL
      const tri = new Float32Array(n * 9);
      for (let i = 0; i < n; i++) {
        const o = 84 + i * 50 + 12;
        for (let k = 0; k < 9; k++) tri[i * 9 + k] = dv.getFloat32(o + k * 4, true);
      }
      return tri;
    }
  }
  const text = new TextDecoder().decode(buf);         // 문자 STL
  const nums = [];
  const re = /vertex\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s+([-+\d.eE]+)/g;
  let m;
  while ((m = re.exec(text))) nums.push(+m[1], +m[2], +m[3]);
  return new Float32Array(nums);
}

export async function openViewer(canvas, url, onInfo) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`STL 을 불러오지 못했습니다 (${res.status})`);
  const tri = parseSTL(await res.arrayBuffer());
  const n = tri.length / 9;
  if (!n) throw new Error("삼각형이 없는 STL 입니다");

  const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < tri.length; i += 3) for (let k = 0; k < 3; k++) {
    min[k] = Math.min(min[k], tri[i + k]); max[k] = Math.max(max[k], tri[i + k]);
  }
  const c = min.map((v, k) => (v + max[k]) / 2);
  const size = Math.max(max[0] - min[0], max[1] - min[1], max[2] - min[2]) || 1;
  if (onInfo) onInfo({ triangles: n, size_mm: max.map((v, k) => +(v - min[k]).toFixed(1)) });

  const ctx = canvas.getContext("2d");
  let yaw = -0.7, pitch = 0.55, zoom = 1;
  const order = new Uint32Array(n), depth = new Float32Array(n);
  const P = new Float32Array(n * 9);
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;

  function draw() {
    const dpr = window.devicePixelRatio || 1;
    const W = canvas.clientWidth, H = canvas.clientHeight;
    if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
    const s = (Math.min(W, H) * 0.78 / size) * zoom;
    for (let i = 0; i < tri.length; i += 3) {       // Z 위가 화면 위 (CAD 좌표)
      const x = tri[i] - c[0], y = tri[i + 1] - c[1], z = tri[i + 2] - c[2];
      const x1 = x * cy - y * sy, y1 = x * sy + y * cy;
      const y2 = y1 * cp - z * sp, z2 = y1 * sp + z * cp;
      P[i] = W / 2 + x1 * s; P[i + 1] = H / 2 - z2 * s; P[i + 2] = y2;
    }
    for (let t = 0; t < n; t++) { order[t] = t; depth[t] = P[t * 9 + 2] + P[t * 9 + 5] + P[t * 9 + 8]; }
    order.sort((a, b) => depth[b] - depth[a]);
    for (let j = 0; j < n; j++) {
      const t = order[j] * 9;
      const ax = P[t + 3] - P[t], ay = P[t + 4] - P[t + 1], az = P[t + 5] - P[t + 2];
      const bx = P[t + 6] - P[t], by = P[t + 7] - P[t + 1], bz = P[t + 8] - P[t + 2];
      let nx = ay * bz - az * by, ny = az * bx - ax * bz, nz = ax * by - ay * bx;
      const len = Math.hypot(nx, ny, nz) || 1;
      nx /= len; ny /= len; nz /= len;
      const light = Math.abs(nx * 0.3 - ny * 0.55 - nz * 0.78);
      const v = Math.round((dark ? 70 : 110) + light * (dark ? 150 : 130));
      ctx.fillStyle = `rgb(${v},${v + 8},${Math.min(255, v + 30)})`;
      ctx.beginPath();
      ctx.moveTo(P[t], P[t + 1]); ctx.lineTo(P[t + 3], P[t + 4]); ctx.lineTo(P[t + 6], P[t + 7]);
      ctx.closePath(); ctx.fill();
    }
  }

  let raf = 0;
  const later = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; draw(); }); };
  let drag = null;
  canvas.addEventListener("pointerdown", (e) => { drag = [e.clientX, e.clientY]; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag) return;
    yaw += (e.clientX - drag[0]) * 0.01; pitch = Math.max(-1.5, Math.min(1.5, pitch + (e.clientY - drag[1]) * 0.01));
    drag = [e.clientX, e.clientY]; later();
  });
  canvas.addEventListener("pointerup", () => { drag = null; });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault(); zoom = Math.max(0.3, Math.min(6, zoom * (e.deltaY < 0 ? 1.12 : 0.89))); later();
  }, { passive: false });
  new ResizeObserver(later).observe(canvas);
  draw();
}
