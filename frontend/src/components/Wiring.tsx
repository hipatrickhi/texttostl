import { useMemo, useState } from 'react';
import { AlertTriangle, Cable } from 'lucide-react';
import type { Connection, Design, Part } from '../lib/design';

// 핀 단위 배선도: 제어 보드를 가운데 열에 두고, 연결된 부품을 보드와의 거리 순서로 양옆 열에 놓는다.
// 부품마다 핀 패드를 그리고, 패드끼리 직각으로 꺾이는 색깔 점퍼선으로 잇는다.

const POWER = '#d64a3f', GROUND = '#2c333d';
const SIGNALS = ['#e2a720', '#3b78d4', '#2c9a6a', '#e0782a', '#8a5bc6', '#c94f8c'];
const legend = [['전원', POWER], ['접지', GROUND], ['신호·제어', SIGNALS[0]]] as const;
const headerColor: Record<string, string> = { board: '#4a6fd0', module: '#3a9a8f', battery: '#d0614f', motor: '#7d8797', printed: '#a08a5a' };

const CARD_W = 184, HEAD_H = 38, ROW_H = 24, PAD_Y = 10, GAP_Y = 26, LANE = 10, MARGIN = 24;

type Wire = { conn: number; a: string; aPin: string; b: string; bPin: string; kind: Connection['kind']; color: string };
type Pad = { part: string; pin: string; side: 'L' | 'R'; x: number; y: number };

// 글자 폭 기준으로 자르기: 한글·전각은 영문의 약 1.7배 폭으로 센다.
const cut = (s: string, n: number) => {
  let w = 0;
  for (let i = 0; i < s.length; i++) {
    w += s.charCodeAt(i) > 0x2e80 ? 1.7 : 1;
    if (w > n) return s.slice(0, Math.max(1, i - 1)) + '…';
  }
  return s;
};

// "SDA / SCL" → "SDA / SCL" 처럼 양쪽 핀 수가 같으면 선을 한 가닥씩 나눈다.
function splitPins(c: Connection): [string, string][] {
  const sp = (s: string) => s.split(/\s*[/,]\s*/).map(x => x.trim()).filter(Boolean);
  const a = sp(c.fromPin), b = sp(c.toPin);
  return a.length > 1 && a.length === b.length ? a.map((p, i) => [p, b[i]]) : [[c.fromPin || '—', c.toPin || '—']];
}

function layout(design: Design) {
  let sig = 0;
  const wires: Wire[] = design.connections.flatMap((c, i) =>
    splitPins(c).map(([ap, bp]) => ({ conn: i, a: c.from, aPin: ap, b: c.to, bPin: bp, kind: c.kind,
      color: c.kind === 'power' ? POWER : c.kind === 'ground' ? GROUND : SIGNALS[sig++ % SIGNALS.length] })));
  const ids = [...new Set(design.connections.flatMap(c => [c.from, c.to]))];
  const part = (id: string): Part | undefined => design.parts.find(p => p.id === id);
  const degree = (id: string) => wires.filter(w => w.a === id || w.b === id).length;
  const nbrs = (id: string) => [...new Set(wires.flatMap(w => (w.a === id ? [w.b] : w.b === id ? [w.a] : [])))];

  // 1) 열 배치: 보드(없으면 연결이 가장 많은 부품)가 0열, 이웃은 좌우로 나누고 그 너머는 같은 쪽 바깥 열로.
  const col = new Map<string, number>();
  const order: string[] = [];
  const pending = [...ids].sort((x, y) => degree(y) - degree(x));
  while (pending.length) {
    const hub = pending.find(id => part(id)?.kind === 'board') ?? pending[0];
    const base = col.size ? Math.max(...col.values()) + 50 : 0; // 떨어진 묶음은 오른쪽에 따로 (열 번호가 겹치지 않게)
    col.set(hub, base); order.push(hub);
    const queue = [hub];
    let flip = 0;
    while (queue.length) {
      const cur = queue.shift()!;
      const c = col.get(cur)!;
      const next = nbrs(cur).filter(n => !col.has(n)).sort((x, y) => degree(y) - degree(x));
      for (const n of next) {
        let side: number;
        if (c !== base) side = Math.sign(c - base);
        else if (part(n)?.kind === 'battery') side = -1;               // 전원은 왼쪽
        else side = flip++ % 2 ? -1 : 1;
        col.set(n, c + side); order.push(n); queue.push(n);
      }
    }
    pending.splice(0, pending.length, ...pending.filter(id => !col.has(id)));
  }
  const cols = [...new Set(col.values())].sort((a, b) => a - b);

  // 2) 핀 목록과 방향: 상대 부품이 왼쪽 열이면 왼쪽 패드, 오른쪽이거나 같은 열이면 바깥쪽 패드.
  const sideOf = (me: string, other: string): 'L' | 'R' => {
    const a = col.get(me)!, b = col.get(other)!;
    if (a !== b) return b < a ? 'L' : 'R';
    return a < 0 ? 'L' : 'R';
  };
  const pins = new Map<string, { pin: string; sides: Set<'L' | 'R'>; others: string[] }[]>();
  const addPin = (id: string, pin: string, other: string) => {
    const list = pins.get(id) ?? []; pins.set(id, list);
    let p = list.find(x => x.pin === pin);
    if (!p) { p = { pin, sides: new Set(), others: [] }; list.push(p); }
    p.sides.add(sideOf(id, other)); p.others.push(other);
  };
  for (const w of wires) { addPin(w.a, w.aPin, w.b); addPin(w.b, w.bPin, w.a); }

  // 3) 열 안에서 위아래로 쌓기.
  const height = (id: string) => HEAD_H + PAD_Y * 2 + Math.max(1, pins.get(id)!.length) * ROW_H - ROW_H + 12;
  const colIds = cols.map(c => order.filter(id => col.get(id) === c));
  const colH = colIds.map(list => list.reduce((s, id) => s + height(id), 0) + GAP_Y * (list.length - 1));
  const totalH = Math.max(...colH, 200);
  const top = new Map<string, number>();
  colIds.forEach((list, i) => { let y = MARGIN + (totalH - colH[i]) / 2; for (const id of list) { top.set(id, y); y += height(id) + GAP_Y; } });
  const centerY = (id: string) => top.get(id)! + height(id) / 2;
  // 핀 순서: 상대 부품이 위에 있을수록 위로 (선 꼬임 줄이기)
  for (const list of pins.values()) list.sort((p, q) => avg(p.others.map(centerY)) - avg(q.others.map(centerY)));

  // 4) 열 사이 통로 폭: 그 통로를 지나는 선 수만큼 차선을 둔다.
  const channelOf = (w: Wire) => {
    const ca = col.get(w.a)!, cb = col.get(w.b)!;
    if (ca === cb) return ca < 0 ? ca - 0.5 : ca + 0.5;       // 같은 열이면 바깥 통로
    const [lo] = ca < cb ? [ca, cb] : [cb, ca];
    // 인접하지 않은 열이면 보드 쪽 통로를 쓴다
    return Math.abs(ca - cb) === 1 ? lo + 0.5 : (Math.abs(ca) < Math.abs(cb) ? ca + Math.sign(cb - ca) * 0.5 : cb + Math.sign(ca - cb) * 0.5);
  };
  const lanes = new Map<number, number>();
  const laneOf = wires.map(w => { const ch = channelOf(w); const n = lanes.get(ch) ?? 0; lanes.set(ch, n + 1); return { ch, n }; });
  const chW = (ch: number) => Math.max(70, (lanes.get(ch) ?? 0) * LANE + 40);
  const colX = new Map<number, number>();
  let x = MARGIN + (lanes.has(cols[0] - 0.5) ? chW(cols[0] - 0.5) : 0);
  cols.forEach((c, i) => {
    colX.set(c, x); x += CARD_W;
    const nx = cols[i + 1];
    if (nx === undefined) return;
    x += nx === c + 1 ? chW(c + 0.5) : (lanes.has(c + 0.5) ? chW(c + 0.5) : 0) + (lanes.has(nx - 0.5) ? chW(nx - 0.5) : 0) || 70;
  });
  const width = x + (lanes.has(cols[cols.length - 1] + 0.5) ? chW(cols[cols.length - 1] + 0.5) : 0) + MARGIN;

  // 5) 패드 좌표와 선 경로
  const pads: Pad[] = [];
  const padAt = (id: string, pin: string, side: 'L' | 'R') => {
    const list = pins.get(id)!; const i = list.findIndex(p => p.pin === pin);
    return { x: colX.get(col.get(id)!)! + (side === 'L' ? 0 : CARD_W), y: top.get(id)! + HEAD_H + PAD_Y + 6 + i * ROW_H };
  };
  for (const [id, list] of pins) for (const p of list) for (const s of p.sides) pads.push({ part: id, pin: p.pin, side: s, ...padAt(id, p.pin, s) });
  const chX = (ch: number) => {
    const left = Math.floor(ch);
    const start = colX.has(left) ? colX.get(left)! + CARD_W : colX.get(left + 1)! - chW(ch);
    return start + 20;
  };
  const paths = wires.map((w, i) => {
    const A = padAt(w.a, w.aPin, sideOf(w.a, w.b)), B = padAt(w.b, w.bPin, sideOf(w.b, w.a));
    const lx = chX(laneOf[i].ch) + laneOf[i].n * LANE;
    const r = 6, dy = Math.sign(B.y - A.y) || 0;
    if (!dy) return { d: `M${A.x},${A.y} H${B.x}`, mid: { x: lx, y: A.y } };
    const sa = Math.sign(lx - A.x) || 1, sb = Math.sign(B.x - lx) || 1;
    return {
      d: `M${A.x},${A.y} H${lx - sa * r} Q${lx},${A.y} ${lx},${A.y + dy * r} V${B.y - dy * r} Q${lx},${B.y} ${lx + sb * r},${B.y} H${B.x}`,
      mid: { x: lx, y: (A.y + B.y) / 2 },
    };
  });
  return { wires, ids, col, top, height, pins, pads, paths, colX, width, totalH: totalH + MARGIN * 2, part };
}

const avg = (xs: number[]) => xs.reduce((a, b) => a + b, 0) / Math.max(1, xs.length);

export default function Wiring({ design }: { design: Design }) {
  const [active, setActive] = useState<number | null>(null);
  const [hover, setHover] = useState<number | null>(null);
  const L = useMemo(() => layout(design), [design]);
  const on = hover ?? active;
  const name = (id: string) => L.part(id)?.name ?? id;
  const lit = (conn: number) => on === null || on === conn;
  const padLit = (part: string, pin: string) => on === null || L.wires.some(w => w.conn === on && ((w.a === part && w.aPin === pin) || (w.b === part && w.bPin === pin)));

  return <div className="wiring-page"><div className="section-intro"><div><h3>핀 단위 배선도</h3><p>선을 누르거나 아래 목록을 고르면 그 연결만 강조돼요.</p></div><Cable size={24}/></div>
    <div className="wiring-diagram">{L.ids.length ? <div className="wiring-scroll"><svg viewBox={`0 0 ${L.width} ${L.totalH}`} style={{ minWidth: Math.min(L.width, 760) * 0.8 }} role="img" aria-label="부품 핀 사이의 배선도">
      {L.ids.map(id => {
        const p = L.part(id); const x = L.colX.get(L.col.get(id)!)!, y = L.top.get(id)!, h = L.height(id);
        return <g key={id}>
          <rect x={x} y={y} width={CARD_W} height={h} rx="9" fill="white" stroke="#c9d4e3"/>
          <path d={`M${x},${y + 9} a9,9 0 0 1 9,-9 h${CARD_W - 18} a9,9 0 0 1 9,9 v${HEAD_H - 9} h-${CARD_W} z`} fill={headerColor[p?.kind ?? ''] ?? '#5d6f8c'}/>
          <text x={x + 12} y={y + 17} fill="white" fontSize="12" fontWeight="600">{cut(name(id), 22)}</text>
          <text x={x + 12} y={y + 31} fill="white" fillOpacity=".8" fontSize="9.5">{cut(p?.spec?.split(/[·,]/)[0]?.trim() || id, 28)}</text>
          {L.pins.get(id)!.map((pn, i) => { const py = y + HEAD_H + PAD_Y + 6 + i * ROW_H; const left = pn.sides.has('L') && !pn.sides.has('R');
            return <g key={pn.pin} opacity={padLit(id, pn.pin) ? 1 : .3}>
              <rect x={x + 8} y={py - 9} width={CARD_W - 16} height="18" rx="4" fill="#f3f6fb"/>
              <text x={left ? x + 14 : x + CARD_W - 14} y={py + 3.5} textAnchor={left ? 'start' : 'end'} fill="#33445c" fontSize="10.5" fontFamily="ui-monospace, Consolas, monospace">{cut(pn.pin, 22)}</text>
            </g>; })}
        </g>;
      })}
      {L.wires.map((w, i) => <g key={i} opacity={lit(w.conn) ? 1 : .12} style={{ cursor: 'pointer' }} onMouseEnter={() => setHover(w.conn)} onMouseLeave={() => setHover(null)} onClick={() => setActive(active === w.conn ? null : w.conn)}>
        <path d={L.paths[i].d} fill="none" stroke="transparent" strokeWidth="12"/>
        <path d={L.paths[i].d} fill="none" stroke="#1d2530" strokeOpacity=".35" strokeWidth={on === w.conn ? 7 : 5.5} strokeLinecap="round"/>
        <path d={L.paths[i].d} fill="none" stroke={w.color} strokeWidth={on === w.conn ? 4.5 : 3.2} strokeLinecap="round"/>
      </g>)}
      {L.pads.map((p, i) => <circle key={i} cx={p.x} cy={p.y} r="4.5" fill="#d9a441" stroke="#8a6a24" strokeWidth="1.2" opacity={padLit(p.part, p.pin) ? 1 : .3}/>)}
    </svg></div> : <p className="empty-state">이 설계에는 전기 연결이 없어요.</p>}
      <div className="wire-legend">{legend.map(([label, color]) => <span key={label}><i style={{ background: color }}/>{label}</span>)}<span>· 신호선은 구분하기 쉽게 색을 바꿔 그려요</span></div></div>
    <div className="safety-note"><AlertTriangle size={17}/><span>설계 단계의 배선도예요. 정확한 핀 번호·전압·전류와 공통 접지 조건은 부품 데이터시트로 검증한 뒤 연결해 주세요.</span></div>
    <div className="connection-list">{design.connections.map((c, i) => { const color = L.wires.find(w => w.conn === i)?.color ?? SIGNALS[0];
      return <button key={i} className={active === i ? 'selected' : ''} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} onClick={() => setActive(active === i ? null : i)}><i style={{ background: color }}/><div><b>{name(c.from)} <span>{c.fromPin}</span> → {name(c.to)} <span>{c.toPin}</span></b><p>{c.note}</p></div></button>; })}</div>
  </div>;
}
