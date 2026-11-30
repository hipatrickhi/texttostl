// 하드웨어 AI 코파일럿 — 화면 (빌드 도구 없는 순수 JS). 화면은 그래프를 읽기만 하고, 바꾸는 일은 전부 API 로.
// 모든 글자는 textContent 로 넣는다 (사용자·AI 문장을 HTML 로 해석하지 않음). 마크다운만 이스케이프 뒤 변환.

const app = document.getElementById("app");
const toastBox = document.getElementById("toast");

// ------------------------------------------------------------------ 도우미
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style") el.style.cssText = v;          // CSSOM 이라 CSP(style-src 'self')에 막히지 않음
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k in el && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
const fmt = (n) => (typeof n === "number" ? n.toLocaleString("ko-KR") : n ?? "");
const won = (r) => (Array.isArray(r) ? `${fmt(r[0])}~${fmt(r[1])}원` : "");

function toast(msg, kind = "") {
  const t = h("div", { class: `toast ${kind}`, text: msg });
  toastBox.append(t);
  setTimeout(() => t.remove(), kind === "bad" ? 9000 : 5000);
}

async function api(method, path, body) {
  const opt = { method, headers: {} };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.error) || `오류 ${r.status}`);
  return data;
}

function busy(btn, fn) {
  return async (e) => {
    e?.preventDefault?.();
    const old = btn.textContent;
    btn.disabled = true; btn.textContent = "처리 중…";
    try { await fn(); } catch (err) { toast(err.message, "bad"); } finally { btn.disabled = false; btn.textContent = old; }
  };
}

function reportResults(res) {
  const rs = (res && res.results) || [];
  const bad = rs.filter((r) => r.status === "needs_review");
  if (bad.length) toast("확인이 필요한 단계:\n" + bad.map((r) => `· ${r.engine}: ${r.message.split("\n")[0]}`).join("\n"), "bad");
  else toast("반영했습니다.", "ok");
}

const store = {
  get() { try { return JSON.parse(localStorage.getItem("hw_projects") || "[]"); } catch { return []; } },
  add(p) { try { const l = store.get().filter((x) => x.id !== p.id); l.unshift(p); localStorage.setItem("hw_projects", JSON.stringify(l.slice(0, 30))); } catch { /* 저장 안 돼도 됨 */ } },
  remove(id) { try { localStorage.setItem("hw_projects", JSON.stringify(store.get().filter((x) => x.id !== id))); } catch { /* */ } },
};

// 안전한 작은 마크다운 변환 (문서 미리보기용): 먼저 HTML 이스케이프, 그다음 서식만 태그로.
function esc(s) { return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function inline(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|\s)_([^_]+)_(?=\s|$)/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, (m, t, u) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${t}</a>`);
}
function markdown(src) {
  const out = []; const lines = String(src).split(/\r?\n/); let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^#{1,4}\s/.test(l)) { const n = l.match(/^#+/)[0].length; out.push(`<h${n}>${inline(l.slice(n + 1))}</h${n}>`); i++; continue; }
    if (/^\|/.test(l)) {
      const rows = []; while (i < lines.length && /^\|/.test(lines[i])) rows.push(lines[i++]);
      const cells = (r) => r.replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((c) => inline(c.trim().replace(/\\\|/g, "|")));
      const body = rows.filter((r, k) => !(k === 1 && /^\|[\s:|-]+\|?$/.test(r)));
      out.push(`<div class="tablewrap"><table><thead><tr>${cells(body[0]).map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${body.slice(1).map((r) => `<tr>${cells(r).map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
      continue;
    }
    if (/^>\s?/.test(l)) { const q = []; while (i < lines.length && /^>\s?/.test(lines[i])) q.push(inline(lines[i++].replace(/^>\s?/, ""))); out.push(`<blockquote>${q.join("<br>")}</blockquote>`); continue; }
    if (/^\s*([-*]|\d+\.)\s/.test(l)) {
      const ordered = /^\s*\d+\./.test(l); const items = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s/.test(lines[i])) {
        let t = lines[i++].replace(/^\s*([-*]|\d+\.)\s/, "");
        t = t.replace(/^\[x\]\s/, "✅ ").replace(/^\[ \]\s/, "⬜ ");
        items.push(`<li>${inline(t)}</li>`);
      }
      out.push(ordered ? `<ol>${items.join("")}</ol>` : `<ul>${items.join("")}</ul>`); continue;
    }
    if (!l.trim()) { i++; continue; }
    const p = []; while (i < lines.length && lines[i].trim() && !/^(#|\||>|\s*([-*]|\d+\.)\s)/.test(lines[i])) p.push(inline(lines[i++]));
    out.push(`<p>${p.join("<br>")}</p>`);
  }
  const d = h("div", { class: "md" }); d.innerHTML = out.join("\n"); return d;   // 위에서 모두 이스케이프함
}

// ------------------------------------------------------------------ 표시 이름
const VERIFIED = {
  datasheet: ["출처 확인", "b-ok"], rule: ["규칙", "b-info"], calculated: ["계산", "b-info"],
  ai_estimate: ["추정", "b-est"], unverified: ["미검증", "b-mute"],
};
const vbadge = (v) => { const [t, c] = VERIFIED[v] || [v || "-", "b-mute"]; return h("span", { class: `badge ${c}`, title: "출처 수준", text: t }); };
const STATE = { 완료: "b-ok", "확인 필요": "b-bad", 대기: "b-mute", 미구현: "b-mute" };
const SEV = { error: ["오류", "b-bad"], warning: ["경고", "b-warn"], info: ["안내", "b-info"], confirm: ["확인 필요", "b-warn"], major: ["경고", "b-warn"] };
const sevBadge = (s) => { const [t, c] = SEV[s] || [s, "b-mute"]; return h("span", { class: `badge ${c}`, text: t }); };
const PROCESS = { buy: "구매", fdm: "FDM 3D 프린트", sla: "SLA 3D 프린트", laser: "레이저 커팅", cnc: "CNC 가공", sheet: "판금" };
const STEP_STATE = { done: ["완료", "b-ok"], ready: ["할 차례", "b-info"], locked: ["잠김", "b-mute"], failed: ["실패", "b-bad"] };
const ROLES = ["지도교사", "보호자"];
const QNAME = { speed: "속도", runtime: "동작 시간", flight_time: "비행 시간", depth: "깊이", mass: "질량", payload: "탑재 하중",
  incline: "경사", reach: "도달 거리", distance: "거리", temperature: "온도", humidity: "습도", pressure: "기압",
  acceleration: "가속도", voltage_v: "전압", current_a: "전류", inference_time: "추론 시간", accuracy: "정확도",
  adc_raw: "ADC 값", sample_rate: "측정 주기" };
const UNIT = { degC: "°C", percent: "%", "m/s^2": "m/s²" };
const qn = (q) => QNAME[q] || q;
const un = (u) => UNIT[u] || u || "";
const uniq = (list, key) => list.filter((x, i) => list.findIndex((y) => key(y) === key(x)) === i);
const PHASE = { safety: "안전 확인", order: "주문", fabricate: "출력·가공", bench: "책상 위 시험", assemble: "조립",
  close: "덮기", wire: "배선 정리", final: "최종 시험" };
const mount = (...kids) => app.replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));

const TABS = [
  ["overview", "개요"], ["req", "1·2 요구사항"], ["arch", "3 시스템 구성"], ["parts", "4 부품"], ["wiring", "5 배선"],
  ["mech", "6 3D·배치"], ["mfg", "7 제작 경로"], ["build", "8 조립"], ["tests", "8 시험·코드"], ["analysis", "10 분석"],
  ["safety", "안전"], ["docs", "문서"], ["history", "기록"],
];
const STAGE_TAB = { describe: "req", requirements: "req", architecture: "arch", parts: "parts", wiring: "wiring",
  custom_parts: "mech", manufacturing: "mfg", build: "build", support: "build", research: "analysis" };

// ------------------------------------------------------------------ 첫 화면
const EXAMPLES = [
  "라인을 따라가는 로봇카, 예산 15만원, 2026-12-20까지",
  "수심 3 m 까지 내려가는 수중 드론(ROV), 예산 40만원",
  "온도와 습도를 1분마다 기록하는 계측 장치, 예산 10만원",
  "카메라로 쓰레기 종류를 분류하는 분리수거함, 예산 30만원",
  "3축 로봇팔로 작은 물체 옮기기, 예산 20만원",
];
const EQUIP = [["fdm", "FDM 3D 프린터"], ["sla", "SLA 3D 프린터"], ["laser", "레이저 커터"], ["soldering", "납땜 인두"], ["multimeter", "멀티미터"]];

function landing() {
  document.title = "하드웨어 AI 코파일럿";
  const brief = h("textarea", { class: "prose", placeholder: "예) 장애물을 피해 다니는 로봇카를 만들고 싶어요. 속도는 1 m/s 정도, 예산 15만원, 12월 20일까지.", maxlength: 2000, required: true });
  const budget = h("input", { type: "number", min: 0, step: 1000, placeholder: "예: 150000" });
  const deadline = h("input", { type: "date" });
  const env = h("select", {}, h("option", { value: "" , text: "선택 안 함" }), ["실내 책상", "실외", "물속", "공중"].map((x) => h("option", { value: x, text: x })));
  const skill = h("select", {}, h("option", { value: "", text: "선택 안 함" }), ["처음", "아두이노 조금 해 봄", "납땜·CAD 가능"].map((x) => h("option", { value: x, text: x })));
  const eq = EQUIP.map(([v, t]) => h("label", {}, h("input", { type: "checkbox", value: v }), t));
  const go = h("button", { class: "primary", type: "submit", text: "설계 시작" });
  const form = h("form", { class: "card stack" },
    h("h2", { text: "무엇을 만들고 싶나요?" }),
    brief,
    h("div", { class: "examples" }, h("span", { class: "muted small", text: "예시:" }),
      EXAMPLES.map((x) => h("button", { type: "button", text: x, onclick: () => { brief.value = x; brief.focus(); } }))),
    h("details", {}, h("summary", { text: "더 알려 주기 (선택 — 나중에 질문으로 물어봅니다)" }),
      h("div", { class: "row", style: "margin-top:.6rem" },
        h("div", { class: "field" }, h("span", { text: "예산 (원)" }), budget),
        h("div", { class: "field" }, h("span", { text: "마감일" }), deadline),
        h("div", { class: "field" }, h("span", { text: "사용 환경" }), env),
        h("div", { class: "field" }, h("span", { text: "경험" }), skill)),
      h("fieldset", { style: "margin-top:.6rem" }, h("legend", { text: "쓸 수 있는 장비" }), h("div", { class: "row" }, eq))),
    h("div", { class: "row" }, go, h("span", { class: "muted small", text: "규칙 기반 계산으로 몇 초 안에 1차 설계가 나옵니다." })));
  form.addEventListener("submit", busy(go, async () => {
    const answers = {};
    if (budget.value) answers.budget_krw = Number(budget.value);
    if (deadline.value) answers.deadline = deadline.value;
    if (env.value) answers.environment = env.value;
    if (skill.value) answers.skill = skill.value;
    const e = eq.map((l) => l.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
    if (e.length) answers.equipment = e;
    const r = await api("POST", "/api/projects", { brief: brief.value, answers });
    store.add({ id: r.id, name: brief.value.slice(0, 60), at: new Date().toISOString().slice(0, 10) });
    history.pushState({}, "", `/p/${r.id}`);
    route();
  }));
  const mine = store.get();
  mount(
    h("section", { class: "hero" },
      h("h1", { text: "말로 설명하면, 만들 수 있는 설계로" }),
      h("p", { class: "muted", text: "요구사항 → 시스템 구성 → 부품 → 배선 → 3D 파일 → 제작 경로 → 조립·시험 → 오차 분석까지. 모든 결과는 검증 관문을 통과해야 반영되고, 출처가 없는 값은 '추정'으로 표시됩니다." })),
    form,
    mine.length ? h("div", { class: "card" }, h("h3", { text: "이 브라우저에서 연 프로젝트" }),
      h("ul", {}, mine.map((p) => h("li", {}, h("a", { href: `/p/${p.id}`, text: p.name || p.id }), h("span", { class: "muted small", text: `  ${p.at || ""}` }))))) : null,
    h("div", { class: "card" }, h("h3", { text: "이렇게 진행됩니다" }),
      h("ol", { class: "steps10" }, ["설명 입력", "요구사항 확정", "시스템 구성", "부품 선정", "배선", "전용 부품 3D 설계", "제작 경로", "조립 지침과 시험 코드", "제작 중 지원", "연구: 오차 분석·연구일지"].map((t, i) => h("li", {}, h("b", { text: `${i + 1}. ` }), t)))));
}

// ------------------------------------------------------------------ 작업 화면
let V = null; let PID = null;

async function workspace(pid) {
  PID = pid;
  try { V = await api("GET", `/api/p/${pid}`); }
  catch (e) { mount(h("div", { class: "banner bad" }, e.message), h("a", { href: "/", text: "처음으로" })); return; }
  store.add({ id: pid, name: (V.brief || V.name).slice(0, 60), at: new Date().toISOString().slice(0, 10) });
  document.title = `${(V.brief || "프로젝트").slice(0, 30)} — 하드웨어 AI 코파일럿`;
  render();
}
async function refresh(res) { if (res) reportResults(res); V = await api("GET", `/api/p/${PID}`); render(); }
const tab = () => (location.hash || "#overview").slice(1);

function render() {
  const cur = TABS.some(([k]) => k === tab()) ? tab() : "overview";
  const stageState = {};
  for (const s of V.status.stages) {
    const t = STAGE_TAB[s.stage];
    const worst = s.states.includes("확인 필요") ? "확인 필요" : s.states.every((x) => x === "완료") ? "완료" : s.states.includes("미구현") ? "미구현" : "대기";
    if (!stageState[t] || worst === "확인 필요") stageState[t] = worst;
  }
  const sf = V.status.safety || {};
  if ((sf.blocked || []).length || (sf.pending_confirm || []).length) stageState.safety = (sf.blocked || []).length ? "확인 필요" : "대기";
  const side = h("nav", { class: "side" }, TABS.map(([k, t], i) => [
    i === 10 ? h("hr") : null,
    h("a", { href: `#${k}`, class: k === cur ? "on" : "" }, t, stageState[k] ? h("span", { class: `badge ${STATE[stageState[k]] || "b-mute"}`, text: stageState[k] }) : null),
  ]));
  mount(header(), safetyBanner(), h("div", { class: "ws" }, side, h("section", {}, PANELS[cur]())));
}

function header() {
  const copy = h("button", { text: "링크 복사" });
  copy.onclick = async () => { try { await navigator.clipboard.writeText(location.origin + `/p/${PID}`); toast("링크를 복사했습니다. 이 링크를 아는 사람은 누구나 이 프로젝트를 열고 고칠 수 있습니다."); } catch { toast(location.origin + `/p/${PID}`); } };
  const rerun = h("button", { text: "전체 다시 계산" });
  rerun.onclick = busy(rerun, async () => refresh(await api("POST", `/api/p/${PID}/rerun`, {})));
  const del = h("button", { class: "danger", text: "삭제" });
  del.onclick = busy(del, async () => {
    if (!confirm("이 프로젝트를 서버에서 완전히 지울까요? 되돌릴 수 없습니다.")) return;
    await api("DELETE", `/api/p/${PID}`); store.remove(PID); history.pushState({}, "", "/"); route();
  });
  const b = V.status.bom;
  return h("div", { class: "card proj-head" },
    h("div", { class: "title" }, h("h1", { text: V.brief }), h("div", { class: "muted small", text: `버전 rev ${V.rev}${V.ai_enabled ? " · AI 켜짐" : " · 규칙 기반 (AI 꺼짐)"}` })),
    h("div", { class: "stats" },
      h("div", { class: "stat" }, h("span", { class: "muted small", text: "부품" }), h("b", { text: `${V.parts.length}종` })),
      h("div", { class: "stat" }, h("span", { class: "muted small", text: "예상 비용" }), h("b", { text: b.total_krw[1] ? won(b.total_krw) : "-" })),
      h("div", { class: "stat" }, h("span", { class: "muted small", text: "조립 단계" }), h("b", { text: `${V.steps.length}` }))),
    h("div", { class: "row" }, copy, rerun, h("a", { class: "btn", href: `/api/p/${PID}/export.zip`, text: "문서·재현 패키지 받기" }), del));
}

function safetyBanner() {
  const s = V.status.safety || {};
  if ((s.blocked || []).length) return h("div", { class: "banner bad" }, h("b", { text: "⛔ 차단된 위험 — 설계를 바꿔야 합니다" }), h("ul", {}, s.blocked.map((x) => h("li", { text: `${x.title}: ${x.message}` }))));
  if ((s.pending_confirm || []).length) return h("div", { class: "banner warn" }, h("b", { text: `⚠ 보호자·지도교사 확인이 필요한 위험 ${s.pending_confirm.length}건` }), " ", h("a", { href: "#safety", text: "안전 탭에서 확인하기" }));
  return null;
}

const nodeName = (id) => {
  const all = [...V.parts, ...V.blocks, ...V.custom_parts, ...V.requirements];
  const n = all.find((x) => x.id === id); return n ? (n.name || n.purpose || n.text || id) : id;
};
const table = (head, rows) => h("div", { class: "tablewrap" }, h("table", {}, h("thead", {}, h("tr", {}, head.map((x) => h("th", { text: x })))), h("tbody", {}, rows)));
const empty = (t) => h("p", { class: "muted", text: t });
const card = (title, ...kids) => h("div", { class: "card" }, title ? h("h3", { text: title }) : null, ...kids);
const issueList = (list) => list.length ? h("ul", {}, list.map((i) => h("li", {}, sevBadge(i.severity), " ", i.message))) : null;
const fileLink = (f, label) => h("a", { href: `/api/p/${PID}/file/${f.sha256}?download=1`, text: label || f.name, download: f.name });

// ------------------------------------------------------------------ 패널
const PANELS = {
  overview() {
    const q = V.questions.map((qq) => {
      const inp = h("input", { placeholder: "답", style: "flex:1;min-width:180px" });
      const b = h("button", { class: "primary", text: "답하기" });
      b.onclick = busy(b, async () => refresh(await api("POST", `/api/p/${PID}/answer`, { key: qq.key, value: inp.value })));
      return h("div", { class: "stack", style: "margin-bottom:.8rem" }, h("div", { text: qq.text }), h("div", { class: "row" }, inp, b));
    });
    const inf = V.status.infeasible.map((r) => h("li", { text: `${r.text}: ${(r.shrink && (r.shrink.reason || `축소안 ${r.shrink.target}`)) || "실현 어려움"}` }));
    const next = V.steps.find((s) => s.state === "ready");
    const msg = h("textarea", { class: "prose", placeholder: "예) 속도를 1.5 m/s 로 바꿔줘 / 모터가 안 돌아요", maxlength: 2000 });
    const send = h("button", { text: "보내기" });
    send.onclick = busy(send, async () => { await refresh(await api("POST", `/api/p/${PID}/message`, { text: msg.value })); });
    const asm = V.assumptions.find((a) => a.key === "domain_pack");
    return [
      card("열린 질문", q.length ? q : empty("지금은 답할 질문이 없습니다.")),
      inf.length ? h("div", { class: "banner warn" }, h("b", { text: "실현이 어려운 목표" }), h("ul", {}, inf), h("div", { class: "small", text: "요구사항 탭에서 목표를 바꾸거나, 위 질문에서 축소안을 받아들일 수 있습니다." })) : null,
      card("요약",
        h("p", {}, asm ? asm.text : "분야를 정하지 못했습니다 (검증 범위 밖 — 결과는 미검증)"),
        next ? h("p", {}, "다음 할 일: ", h("a", { href: "#build", text: `${next.order}. ${next.action}` })) : null,
        h("div", { class: "row" }, V.status.stages.map((s) => h("span", { class: "badge b-mute", title: s.engines.join(", "), text: `${s.label} · ${s.states.join("/")}` })))),
      card("메시지 남기기", h("p", { class: "muted small", text: "질문·고장 보고·변경 요청을 기록합니다. 값을 정확히 바꾸려면 각 탭의 입력을 쓰세요." }), msg, h("div", { class: "row", style: "margin-top:.5rem" }, send)),
      V.issues.length ? card("엔진이 남긴 점검 결과", issueList(V.issues.filter((i) => i.severity !== "info").slice(0, 30)) || empty("경고 없음 (안내만 있음)")) : null,
    ];
  },

  req() {
    const rows = V.requirements.map((r) => {
      const inp = h("input", { type: "number", value: r.target, step: "any", style: "width:7em" });
      const b = h("button", { text: "저장" });
      b.onclick = busy(b, async () => refresh(await api("POST", `/api/p/${PID}/change`, { node_id: r.id, fields: { target: Number(inp.value) } })));
      const locked = (r.locked_fields || []).includes("target");
      return h("tr", {},
        h("td", { text: r.id }), h("td", {}, r.text, r.feasible === false ? h("div", { class: "small", style: "color:var(--bad)", text: `실현 어려움${r.shrink && r.shrink.target != null ? ` → 축소안 ${r.shrink.target}` : ""}` }) : null),
        h("td", {}, typeof r.target === "number" ? h("span", { class: "row" }, inp, h("span", { text: r.unit }), b) : String(r.target ?? "")),
        h("td", { text: r.tolerance != null ? `±${r.tolerance}` : "-" }), h("td", { text: r.priority }),
        h("td", {}, vbadge(r.verified), locked ? h("span", { title: "내가 정한 값 (엔진이 바꾸지 않음)", text: " 🔒" }) : null, r.status === "stale" ? h("span", { class: "badge b-warn", text: "다시 확인" }) : null));
    });
    return [card("요구사항", h("p", { class: "muted small", text: "목표를 바꾸면 그 값은 잠기고(🔒), 영향받는 뒤 단계만 다시 계산됩니다." }),
      rows.length ? table(["ID", "요구사항", "목표", "허용오차", "우선순위", "출처"], rows) : empty("아직 요구사항이 없습니다."))];
  },

  arch() {
    return [card("기능 블록", V.blocks.length ? h("div", { class: "grid" }, V.blocks.map((b) => h("div", { class: "card" },
      h("b", { text: b.name || b.role }), h("div", { class: "muted small", text: `${b.id} · ${b.role}` }),
      b.added_by_rule ? h("p", { class: "small" }, h("span", { class: "badge b-info", text: "자동 추가" }), " ", b.why) : null))) : empty("아직 없음")),
    card("블록 연결", V.links.length ? h("ul", {}, V.links.map((l) => h("li", { text: `${nodeName(l.src)} → ${nodeName(l.dst)} (${l.kind})` }))) : empty("없음"))];
  },

  parts() {
    const b = V.status.bom;
    const bom = b.rows.map((r) => h("tr", {}, h("td", { text: r.id }), h("td", { text: r.name }), h("td", { text: `×${r.qty}` }),
      h("td", { text: won(r.price_krw) }), h("td", { text: r.domestic === true ? "국내" : r.domestic === false ? `해외 ${r.lead_days ?? "?"}일` : "판매처 미정" }), h("td", {}, vbadge(r.verified))));
    const instByBlock = Object.fromEntries(V.parts.map((p) => [p.block, p]));
    const specs = V.specs.map((s) => {
      const inst = instByBlock[s.block];
      const rows = (s.options || []).map((o) => {
        const chosen = inst && inst.catalog_id === o.catalog_id;
        const pick = h("button", { text: "이 안으로", disabled: chosen || !inst });
        pick.onclick = busy(pick, async () => refresh(await api("POST", `/api/p/${PID}/change`, { node_id: inst.id, fields: { catalog_id: o.catalog_id } })));
        return h("tr", { class: chosen ? "chosen" : "" }, h("td", { text: { recommended: "권장", budget: "저예산", performance: "고성능" }[o.tier] || o.tier }),
          h("td", { text: o.name }), h("td", { text: `×${o.qty}` }), h("td", { text: won(o.price_krw) }),
          h("td", {}, o.url ? h("a", { href: o.url, target: "_blank", rel: "noopener noreferrer", text: o.seller }) : (o.seller || "-")),
          h("td", { class: "small", text: o.why || "" }), h("td", {}, chosen ? h("span", { class: "badge b-ok", text: "선택됨" }) : pick));
      });
      return h("div", { class: "card" }, h("h3", { text: `${nodeName(s.block)}` }),
        s.make ? h("p", {}, h("span", { class: "badge b-info", text: "전용 설계" }), ` ${s.reason || "3D 설계(E6)로 만듭니다"}`) : null,
        s.unverified ? h("p", {}, h("span", { class: "badge b-mute", text: "사람 검토 필요" }), ` ${s.reason || "카탈로그에 후보가 없습니다"}`) : null,
        s.explanation ? h("p", { class: "small", text: s.explanation }) : null,
        rows.length ? table(["안", "부품", "수량", "가격(추정)", "판매처", "이유", ""], rows) : null,
        (s.compat || []).length ? h("ul", { class: "small" }, s.compat.map((c) => h("li", { text: c.message || JSON.stringify(c) }))) : null);
    });
    return [
      card("부품표", b.affiliate_disclosure ? h("p", { class: "small", text: `※ ${b.affiliate_disclosure}` }) : null,
        bom.length ? table(["ID", "부품", "수량", "가격(추정 범위)", "조달", "출처"], bom) : empty("아직 부품이 없습니다."),
        h("p", {}, h("b", { text: `합계 ${won(b.total_krw)}` }), h("span", { class: "muted small", text: "  — 견적이 아니라 추정 범위입니다. 구매 전에 판매처에서 확인하세요." })),
        b.needs_review.length ? h("p", { class: "small", text: `사람 검토 필요(카탈로그에 없음): ${b.needs_review.map(nodeName).join(", ")}` }) : null),
      ...specs,
    ];
  },

  wiring() {
    const nets = V.nets.map((n) => h("tr", {}, h("td", { text: n.name || n.id }), h("td", { text: n.cls }), h("td", { text: n.protocol || "" }),
      h("td", { text: n.mcu_pin || "" }), h("td", { class: "small", text: (n.members || []).join("  ") }),
      h("td", {}, n.wire ? [h("span", { class: "wire-dot", style: `background:${n.wire.color || "transparent"}` }), `${n.wire.color || ""} ${n.wire.gauge_awg ? n.wire.gauge_awg + "AWG" : ""} ${n.wire.length_mm ? n.wire.length_mm + "mm" : ""}`] : "")));
    const rails = V.rails.map((r) => h("tr", {}, h("td", { text: r.name || r.id }), h("td", { text: `${r.nominal_v} V` }), h("td", { text: nodeName(r.source) }),
      h("td", { text: `${r.i_load ?? "?"} / ${r.i_max} A` }), h("td", { text: r.protection ? JSON.stringify(r.protection) : "없음" })));
    const adapters = V.bindings.filter((b) => b.adapter).map((b) => h("li", { text: `${b.a} ↔ ${b.b}: ${b.adapter} ${b.adapter_detail ? JSON.stringify(b.adapter_detail) : ""}` }));
    const e5 = V.issues.filter((i) => i.owner === "E5");
    return [
      V.has_wiring_svg ? card("배선도", h("img", { class: "figure", src: `/api/p/${PID}/wiring.svg?rev=${V.rev}`, alt: "배선도" })) : null,
      card("전원 레일", rails.length ? table(["레일", "전압", "공급", "전류(부하/최대)", "보호"], rails) : empty("아직 배선 전입니다.")),
      card("연결표 (넷)", nets.length ? table(["넷", "종류", "프로토콜", "보드 핀", "연결", "전선"], nets) : empty("없음")),
      adapters.length ? card("사이에 넣는 부품 (어댑터)", h("ul", {}, adapters)) : null,
      e5.length ? card("전기 규칙 검사", issueList(e5)) : null,
    ];
  },

  mech() {
    const parts = V.custom_parts.map((c) => {
      const stl = (c.files || []).find((f) => f.format === "stl");
      const svg = (c.files || []).find((f) => f.format === "svg");
      const view = h("div");
      const btn = stl ? h("button", { text: "3D 보기" }) : null;
      if (btn) btn.onclick = busy(btn, async () => {
        const cv = h("canvas", { class: "viewer" }); const info = h("div", { class: "muted small" });
        view.replaceChildren(cv, info);
        const { openViewer } = await import("/static/viewer.js");
        await openViewer(cv, `/api/p/${PID}/file/${stl.sha256}`, (i) => { info.textContent = `삼각형 ${fmt(i.triangles)}개 · 크기 ${i.size_mm.join(" × ")} mm · 드래그로 회전, 휠로 확대`; });
      });
      const checks = (c.checks || []).map((k) => h("tr", {}, h("td", { text: k.id }), h("td", { text: k.what }), h("td", { text: typeof k.value === "object" ? JSON.stringify(k.value) : `${k.value} ${k.unit || ""}` }),
        h("td", { text: typeof k.limit === "object" ? JSON.stringify(k.limit) : String(k.limit) }), h("td", {}, h("span", { class: `badge ${k.result === "pass" ? "b-ok" : "b-bad"}`, text: k.result === "pass" ? "통과" : "실패" }))));
      return h("div", { class: "card" }, h("h3", { text: `${c.purpose || c.key} (${c.id})` }),
        h("div", { class: "muted small", text: `재료 ${c.material || "-"} · ${c.qty || 1}개 · 질량 ${c.mass_g ?? "?"} g · 가정 공정 ${PROCESS[c.process_assumed] || c.process_assumed || "-"} · 커널 ${c.kernel || "-"}` }),
        h("div", { class: "row", style: "margin:.5rem 0" }, (c.files || []).map((f) => fileLink(f, `${f.format.toUpperCase()} 받기`)), btn),
        svg && !stl ? h("img", { class: "figure", src: `/api/p/${PID}/file/${svg.sha256}`, alt: "도면" }) : null,
        view,
        checks.length ? h("details", {}, h("summary", { text: "형상 검사" }), table(["ID", "검사", "값", "기준", "결과"], checks)) : null,
        (c.notes || []).length ? h("ul", { class: "small" }, c.notes.map((n) => h("li", { text: n }))) : null);
    });
    const e7 = V.issues.filter((i) => i.owner === "E7");
    return [
      parts.length ? h("div", {}, parts) : card("전용 부품", empty("전용으로 만들 부품이 없습니다 (사는 부품으로 충분하거나 아직 계산 전).")),
      card("배치·물리 검사", h("p", { class: "small", text: `배치 ${V.placements.length}개, 결합 ${V.mates.length}개` }), issueList(e7) || empty("문제 없음")),
    ];
  },

  mfg() {
    const rows = V.plans.map((p) => h("tr", {}, h("td", { text: nodeName(p.part) }), h("td", {}, h("b", { text: PROCESS[p.process] || p.process })),
      h("td", { text: p.where || "" }), h("td", { text: p.material || "" }), h("td", { text: p.cost_est ? `${fmt(p.cost_est.min)}~${fmt(p.cost_est.max)}원` : "" }),
      h("td", { text: p.lead_days != null ? `${p.lead_days}일` : "" }), h("td", { class: "small", text: [p.why, ...(p.notes || [])].filter(Boolean).join(" / ") })));
    const e8 = V.issues.filter((i) => i.owner === "E8");
    return [
      card("부품별 제작 경로", rows.length ? table(["부품", "방법", "어디서", "재료", "비용(추정)", "기간", "이유"], rows) : empty("아직 없음")),
      V.vendor_guides.length ? card("외주·공간 이용 안내", V.vendor_guides.map((g) => h("div", { class: "stack" }, h("b", { text: PROCESS[g.process] || g.process }), markdown(g.text || "")))) : null,
      e8.length ? card("제조성 검사", issueList(e8)) : null,
    ];
  },

  build() {
    if (!V.steps.length) return [card("조립 지침", empty("아직 단계가 없습니다."))];
    return V.steps.map((s) => {
      const [stt, scls] = STEP_STATE[s.state] || [s.state || "-", "b-mute"];
      const gate = s.gate || { banners: [], locked: false };
      const v = s.verify || {};
      const ctl = h("div", { class: "stack" });
      const disabled = s.state === "locked";
      if (v.method === "serial") {
        const ta = h("textarea", { placeholder: "직렬 모니터 출력을 붙여 넣으세요 (TEST ... 줄)" });
        const b = h("button", { class: "primary", text: "로그로 판정", disabled });
        b.onclick = busy(b, async () => refresh(await api("POST", `/api/p/${PID}/step`, { step_id: s.id, log: ta.value })));
        ctl.append(h("div", { class: "small muted", text: `기대 줄: ${(v.expect || []).join(" / ")}` }), ta, b);
      } else if (v.method === "measure") {
        const inp = h("input", { type: "number", step: "any", placeholder: "잰 값" });
        const b = h("button", { class: "primary", text: "기록", disabled });
        b.onclick = busy(b, async () => refresh(await api("POST", `/api/p/${PID}/step`, { step_id: s.id, value: inp.value })));
        ctl.append(h("div", { class: "row" }, inp, h("span", { class: "muted small", text: v.target != null ? `목표 ${v.target}${v.tol != null ? ` ±${v.tol}` : ""}${v.tol_pct != null ? ` ±${v.tol_pct}%` : ""} ${v.unit || ""}` : "" }), b));
      } else {
        const needsAdult = v.by === "guardian_or_teacher";
        const who = h("input", { placeholder: "확인한 분 이름" });
        const role = h("select", {}, ROLES.map((r) => h("option", { value: r, text: r })));
        const b = h("button", { class: "primary", text: needsAdult ? "보호자·지도교사 확인" : "완료", disabled });
        b.onclick = busy(b, async () => refresh(await api("POST", `/api/p/${PID}/step`, { step_id: s.id, done: true, ...(needsAdult ? { by: who.value, role: role.value } : {}) })));
        ctl.append(needsAdult ? h("div", { class: "row" }, who, role, b) : b);
      }
      const res = s.result;
      const fig = Object.values(s).find((x) => x && typeof x === "object" && x.sha256 && x.format === "svg");
      return h("div", { class: `card step s-${s.state}` },
        h("div", { class: "head" }, h("b", { text: `${s.order ?? ""}.` }), h("span", { class: "badge b-mute", text: PHASE[s.phase] || s.phase || s.kind }), h("span", { class: `badge ${scls}`, text: stt }),
          s.minutes ? h("span", { class: "muted small", text: `약 ${s.minutes}분` }) : null),
        gate.banners && gate.banners.length ? h("div", { class: `banner ${gate.blocked && gate.blocked.length ? "bad" : "warn"}` },
          gate.banners.map((bn) => h("div", {}, h("b", { text: `${bn.label || "주의"}: ${bn.title}` }), h("ul", {}, (bn.controls || []).map((c) => h("li", { text: c }))))),
          gate.locked ? h("div", { class: "small", text: "→ 안전 탭에서 보호자·지도교사 확인 후 진행할 수 있습니다." }) : null) : null,
        s.warning && !(gate.banners || []).length ? h("div", { class: "banner warn small", text: s.warning }) : null,
        h("p", { text: s.action }), h("p", { class: "muted small", text: `확인: ${s.expected || ""}` }),
        (s.wires || []).length ? h("ul", { class: "small" }, s.wires.map((w) => h("li", {}, h("span", { class: "wire-dot", style: `background:${w.color || "transparent"}` }), typeof w === "string" ? w : `${w.from || w.a || ""} → ${w.to || w.b || ""} ${w.color || ""}`))) : null,
        fig ? h("img", { class: "figure", src: `/api/p/${PID}/file/${fig.sha256}`, alt: "단계 그림" }) : null,
        res ? h("div", { class: `banner ${res.pass ? "info" : "bad"} small`, text: res.pass ? "통과" : `실패: ${res.diagnosis || ""}` }) : null,
        s.state !== "done" ? ctl : null,
        disabled ? h("div", { class: "muted small", text: `앞 단계(${(s.after || []).join(", ")})를 먼저 끝내야 열립니다.` }) : null);
    });
  },

  tests() {
    const tests = V.tests.filter((t) => !t.retired).map((t) => {
      const form = h("div", { class: "stack" });
      const cond = h("input", { placeholder: "조건 (예: 평지, 밝음)" });
      const ns = t.quantity === "accuracy" ? h("input", { type: "number", min: 1, placeholder: "시험 이미지 수" }) : null;
      if (t.method === "serial") {
        const ta = h("textarea", { placeholder: "직렬 모니터 출력을 붙여 넣으세요" });
        const b = h("button", { class: "primary", text: "기록·판정" });
        b.onclick = busy(b, async () => refresh(await api("POST", `/api/p/${PID}/record`, { test_id: t.id, log: ta.value, condition: cond.value || undefined })));
        form.append(ta, h("div", { class: "row" }, t.quantity ? cond : null, b));
      } else {
        const vals = h("input", { placeholder: "잰 값들 (쉼표로: 0.93, 0.95, 0.91)", style: "flex:1;min-width:220px" });
        const b = h("button", { class: "primary", text: "기록" });
        b.onclick = busy(b, async () => {
          const values = vals.value.split(/[,\s]+/).filter(Boolean).map(Number);
          if (!values.length || values.some(isNaN)) throw new Error("숫자를 쉼표로 구분해 넣어 주세요.");
          await refresh(await api("POST", `/api/p/${PID}/record`, { test_id: t.id, values, quantity: t.quantity, unit: t.unit, condition: cond.value || "기본", n_samples: ns ? ns.value : undefined }));
        });
        form.append(h("div", { class: "row" }, vals, cond, ns, b));
      }
      const results = (Array.isArray(t.result) ? t.result : t.result ? [t.result] : []).filter((r) => r && r.values);
      return h("div", { class: "card" },
        h("div", { class: "head row" }, h("b", { text: t.name || t.key }), h("span", { class: "badge b-mute", text: t.method === "serial" ? "직렬 시험" : "측정" }),
          t.passed === true ? h("span", { class: "badge b-ok", text: "통과" }) : t.passed === false ? h("span", { class: "badge b-bad", text: "실패" }) : null,
          h("span", { class: "muted small", text: nodeName(t.target) })),
        h("details", {}, h("summary", { text: "방법" }), h("p", { class: "small", text: t.procedure })),
        h("p", { class: "small" }, "기대: ", Array.isArray(t.expected) ? t.expected.join(" / ") : (t.expected || "")),
        t.judgement && t.judgement.diagnosis ? h("div", { class: "banner bad small", text: t.judgement.diagnosis }) : null,
        results.length ? h("ul", { class: "small" }, results.map((r) => h("li", { text: `${r.condition}: ${r.values.join(", ")} ${un(r.unit)} (${r.values.length}회)` }))) : null,
        form);
    });
    const code = V.code.map((c) => {
      const box = h("div");
      return h("div", { class: "card" }, h("h3", { text: c.kind === "ml_guide" ? "AI 모델 학습·배포 안내" : `코드 ${c.key || c.id}` }),
        h("div", { class: "muted small", text: `${c.board || ""} ${c.compile_ok === true ? "· 컴파일 통과" : c.compile_ok === false ? "· 컴파일 실패" : "· 컴파일 검사 못 함"}` }),
        h("div", { class: "row", style: "margin:.4rem 0" }, (c.files || []).map((f) => {
          const b = h("button", { text: f.path || f.name });
          b.onclick = busy(b, async () => {
            const r = await fetch(`/api/p/${PID}/file/${f.sha256}`); const txt = await r.text();
            box.replaceChildren(f.format === "md" ? markdown(txt) : h("pre", { text: txt }), fileLink(f, "파일 받기"));
          });
          return b;
        })),
        box);
    });
    return [card("시험", h("p", { class: "muted small", text: "보드에 시험 코드를 올리고 직렬 모니터 출력을 붙여 넣으면 자동 판정합니다. 측정 시험은 조건마다 여러 번 재서 기록하면 '분석' 탭에서 오차를 계산합니다." })),
      ...(tests.length ? tests : [card(null, empty("아직 시험이 없습니다."))]), ...code];
  },

  analysis() {
    const budgets = V.budgets.map((b) => {
      const vd = b.verdict || {};
      const comps = (b.components || []).map((c) => h("tr", {}, h("td", { text: c.name }), h("td", { text: c.type }), h("td", { text: c.u }), h("td", { text: un(c.unit || b.unit) })));
      const meas = (b.measured || []).map((m) => h("tr", {}, h("td", { text: m.condition }), h("td", { text: m.n }), h("td", { text: m.mean }), h("td", { text: m.s ?? "-" }), h("td", { text: m.u })));
      return h("div", { class: "card" },
        h("div", { class: "row" }, h("h3", { text: qn(b.quantity), style: "margin:0" }), vbadge(b.verified),
          vd.can_verify === true ? h("span", { class: "badge b-ok", text: "측정으로 판정 가능" }) : vd.can_verify === false ? h("span", { class: "badge b-bad", text: "판정 불가" }) : null),
        h("p", {}, `${b.method} · 확장 불확도 U = ${b.U} ${un(b.unit)} (k=${b.k})`, vd.tolerance != null ? ` · 허용오차 ±${vd.tolerance}` : ""),
        b.explanation ? h("p", { class: "small", text: b.explanation }) : null,
        comps.length ? h("details", {}, h("summary", { text: "불확도 성분" }), table(["성분", "형", "표준 불확도", "단위"], comps)) : null,
        meas.length ? table(["조건", "n", "평균", "표준편차", "합성 u"], meas) : null,
        (b.comparisons || []).length ? h("ul", {}, b.comparisons.map((c) => h("li", { text: `${c.a} vs ${c.b}: 차이 ${c.diff} ${c.significant ? ">" : "≤"} 한계 ${c.limit} → ${c.significant ? "의미 있는 차이" : "결론 내릴 수 없음"}` }))) : null,
        (b.questions || []).length ? h("details", {}, h("summary", { text: "예상 질문" }), h("ul", {}, b.questions.map((q) => h("li", { text: q })))) : null);
    });
    return [
      ...(budgets.length ? budgets : [card("측정 불확도", empty("아직 분석할 측정이 없습니다."))]),
      V.limitations.length ? card("한계", h("ul", {}, uniq(V.limitations, (l) => l.text).map((l) => h("li", {}, sevBadge(l.severity), " ", l.text)))) : null,
      V.mitigations.length ? card("보완 실험 계획", V.mitigations.map((m) => h("div", { class: "stack", style: "margin-bottom:.6rem" },
        h("b", { text: m.text }), m.expected_U != null ? h("span", { class: "small", text: `예상 U ${m.expected_U}${m.meets_tolerance ? " (허용오차 만족)" : ""}` }) : null,
        h("ul", { class: "small" }, (m.actions || []).map((a) => h("li", { text: a })))))) : null,
    ];
  },

  safety() {
    const items = V.safety_issues.map((i) => {
      const blocked = i.severity === "error";
      const who = h("input", { placeholder: "확인한 분 이름" });
      const role = h("select", {}, ROLES.map((r) => h("option", { value: r, text: r })));
      const b = h("button", { class: "primary", text: "읽고 대비책을 확인했습니다" });
      b.onclick = busy(b, async () => refresh(await api("POST", `/api/p/${PID}/confirm`, { issue_id: i.id, by: who.value, role: role.value })));
      return h("div", { class: `card` },
        h("div", { class: "row" }, h("span", { class: `badge ${blocked ? "b-bad" : i.confirm_required ? "b-warn" : "b-info"}`, text: i.level_label || i.level }), h("h3", { text: i.title, style: "margin:0" })),
        h("p", { text: i.message }),
        (i.controls || []).length ? h("ul", {}, i.controls.map((c) => h("li", { text: c }))) : null,
        i.regulation ? h("p", { class: "small" }, "규정: ", h("a", { href: i.regulation.url, target: "_blank", rel: "noopener noreferrer", text: i.regulation.source }), ` — ${i.regulation.verify_note || ""}`) : null,
        i.verify_note ? h("p", { class: "small muted", text: i.verify_note }) : null,
        blocked ? h("div", { class: "banner bad small", text: "차단 항목은 확인으로 풀 수 없습니다. 설계를 바꿔야 합니다." })
          : i.confirm_required ? (i.state === "confirmed" ? h("div", { class: "banner info small", text: `확인됨: ${i.confirmed_role || ""} ${i.confirmed_by || ""} (${i.confirmed_on || ""})` })
            : h("div", { class: "row" }, who, role, b)) : null);
    });
    return [card("안전 확인", h("p", { class: "small", text: "위험한 단계는 보호자 또는 지도교사가 내용을 함께 읽고 확인해야 열립니다. 확인 기록은 연구일지에 남습니다." })),
      ...(items.length ? items : [card(null, empty("찾은 위험이 없습니다."))])];
  },

  docs() {
    const view = h("div");
    const btns = V.docs.map((name) => {
      const b = h("button", { text: { "research_log.md": "연구일지", "ai_usage.md": "AI 사용 내역서", "report_skeleton.md": "보고서 골격·체크리스트", "ai_usage.json": "AI 기록(JSON)", "repro/manifest.json": "재현 패키지 목록", "repro/bom.csv": "부품표 CSV", "repro/wiring.csv": "배선표 CSV" }[name] || name });
      b.onclick = busy(b, async () => {
        const txt = await api("GET", `/api/p/${PID}/doc?name=${encodeURIComponent(name)}`);
        const s = typeof txt === "string" ? txt : JSON.stringify(txt, null, 1);
        view.replaceChildren(name.endsWith(".md") ? markdown(s) : h("pre", { text: s }));
      });
      return b;
    });
    const cl = (V.status.checklist || []).map((c) => h("li", {}, c.done === true ? "✅ " : "⬜ ", c.text, h("span", { class: "muted small", text: ` — ${c.detail}` })));
    return [
      card("제출 체크리스트", h("ul", { class: "checklist" }, cl)),
      card("문서", h("p", { class: "small", text: "설계 기록에서 자동으로 만든 문서입니다. 초록·결론·보고서 본문은 만들지 않습니다 — 학생이 직접 씁니다." }),
        h("div", { class: "row" }, btns, h("a", { class: "btn primary", href: `/api/p/${PID}/export.zip`, text: "전부 받기 (.zip)" })), view),
    ];
  },

  history() {
    const items = [...V.log].reverse().map((e) => {
      const b = h("button", { class: "small", text: "이 변경 되돌리기" });
      b.onclick = busy(b, async () => {
        if (!confirm(`rev ${e.rev} 의 변경을 되돌릴까요? (되돌리기도 새 변경으로 기록됩니다)`)) return;
        try { await refresh(await api("POST", `/api/p/${PID}/revert`, { rev: e.rev })); }
        catch (err) {
          if (/충돌/.test(err.message) && confirm(`${err.message}\n\n이후 변경을 덮어쓰고 강제로 되돌릴까요?`)) await refresh(await api("POST", `/api/p/${PID}/revert`, { rev: e.rev, force: true }));
          else throw err;
        }
      });
      return h("li", {}, h("div", { class: "row" }, h("b", { text: `rev ${e.rev}` }), h("span", { class: "muted small", text: (e.time || "").replace("T", " ") }),
        e.student ? h("span", { class: "badge b-ok", text: "학생" }) : null, e.ai ? h("span", { class: "badge b-est", text: "AI 제안" }) : null,
        h("span", { text: e.who }), b),
        e.why ? h("div", { class: "small", text: e.why }) : null,
        h("ul", { class: "small muted" }, e.what.slice(0, 6).map((w) => h("li", { text: w }))));
    });
    return [card("변경 기록", h("p", { class: "small muted", text: "모든 변경은 검증 관문을 통과한 것만 기록됩니다. 되돌리기는 반대 방향의 새 변경으로 처리되어 기록이 지워지지 않습니다." }),
      h("ul", { class: "timeline" }, items))];
  },
};

// ------------------------------------------------------------------ 라우터
function route() {
  const m = location.pathname.match(/^\/p\/([A-Za-z0-9_-]{20,64})$/);
  document.getElementById("topnav").replaceChildren(h("a", { class: "btn", href: "/", text: "새 프로젝트" }));
  if (m) workspace(m[1]); else landing();
}
window.addEventListener("popstate", route);
window.addEventListener("hashchange", () => { if (V && PID) { render(); window.scrollTo(0, 0); } });
document.addEventListener("click", (e) => {
  const a = e.target.closest("a");
  if (a && a.getAttribute("href") && /^\/(p\/|$)/.test(a.getAttribute("href")) && !a.hasAttribute("download") && !e.ctrlKey && !e.metaKey) {
    e.preventDefault(); history.pushState({}, "", a.getAttribute("href")); route();
  }
});
route();
