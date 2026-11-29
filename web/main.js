import './style.css';
import { decodeFile, exportParts, filterParts, parseParts, sample } from './parts.js';
import { rankLinks, vendors } from './catalog.js';

const $ = (id) => document.getElementById(id);
function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function message(id, text = '') {
  $(id).textContent = text;
  $(id).hidden = !text;
}

const form = $('design-form');
const brief = $('brief');
const planFile = $('plan-file');
const start = $('start');
const startLabel = '설계 분석 시작';
const number = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 4 });
let sourceDirty = false;
let hasOwnParts = false;
window.addEventListener('beforeunload', (event) => {
  if (sourceDirty || hasOwnParts) { event.preventDefault(); event.returnValue = ''; }
});

function setMode() {
  const isFile = form.elements.mode.value === 'file';
  $('plan-input').hidden = !isFile;
  $('text-input').hidden = isFile;
  message('design-error');
}
form.querySelectorAll('[name=mode]').forEach((radio) => radio.addEventListener('change', setMode));
brief.addEventListener('input', () => { sourceDirty = Boolean(brief.value.trim() || planFile.files.length); message('design-error'); });
planFile.addEventListener('change', () => { sourceDirty = Boolean(brief.value.trim() || planFile.files.length); message('design-error'); });
$('fill-example').addEventListener('click', () => {
  if (brief.value.trim() && !window.confirm('입력한 설계 내용을 예시로 바꿀까요?')) return;
  brief.value = '장애물을 피하는 실내 로봇카를 만들고 싶어요. 예산은 15만원이고 20분 이상 작동하면 좋겠어요.';
  sourceDirty = true;
  message('design-error');
  brief.focus();
});

function setStage(id, outcome) {
  const tag = $(id);
  const ok = outcome?.status === 'ok';
  tag.textContent = ok ? '분석 완료' : '추가 확인';
  tag.classList.toggle('pending', !ok);
}
function resultGroup(title, items, empty, className) {
  const section = el('section', null, className);
  section.append(el('h3', title));
  if (!items.length) section.append(el('p', empty, 'muted'));
  else { const ul = el('ul'); ul.append(...items.map((item) => el('li', item))); section.append(ul); }
  return section;
}
function reqText(item) {
  const unit = item.unit === 'KRW' ? '원' : item.unit;
  const target = item.target == null ? '미정' : typeof item.target === 'number' ? number.format(item.target) : item.target;
  const value = item.target == null || !unit ? target : `${target}${unit === '원' ? '' : ' '}${unit}`;
  const marks = [item.verified === 'unverified' || item.verified === 'ai_estimate' ? '추정' : '', item.feasible === false ? '실현 가능성 확인' : ''].filter(Boolean);
  return `${item.text}: ${value}${marks.length ? ` (${marks.join(' · ')})` : ''}`;
}
function showResult(result) {
  const req = result.outcomes.find((x) => x.engine === 'E1');
  const sys = result.outcomes.find((x) => x.engine === 'E2');
  setStage('stage-req', req); setStage('stage-sys', sys);
  const summary = `요구사항 ${number.format(result.requirements.length)}개 · 기능 블록 ${number.format(result.blocks.length)}개. 규칙으로 만든 초안이에요.`;
  $('result-summary').textContent = summary;
  $('result-content').replaceChildren(
    resultGroup('요구사항', result.requirements.map(reqText), '정리된 요구사항이 없어요.'),
    resultGroup('필요한 기능', result.blocks, '정리된 기능 블록이 없어요.'),
    resultGroup('기능 블록 연결', result.links.map(({ from, to, kind }) => `${from} → ${to}${kind ? ` (${({ power: '전원', signal: '신호', mechanical: '기계 연결' })[kind] || kind})` : ''}`), '정리된 기능 연결이 없어요.'),
    resultGroup('확인이 필요한 조건', result.questions, '추가로 남은 질문이 없어요.', 'warnings'),
  );
  $('results').hidden = false;
  $('design-status').textContent = summary;
  $('result-title').focus();
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  message('design-error');
  const isFile = form.elements.mode.value === 'file';
  if (!isFile && brief.value.trim().length < 3) {
    message('design-error', '만들고 싶은 기계를 3자 이상 적어 주세요.'); brief.focus(); return;
  }
  if (isFile && !planFile.files[0]) {
    message('design-error', '분석할 계획서를 선택해 주세요.'); planFile.focus(); return;
  }
  start.disabled = true;
  start.textContent = '설계 분석 중…';
  $('design-status').textContent = '설계를 분석하고 있어요.';
  try {
    const content = (isFile ? await (await import('./plan.js')).extractPlan(planFile.files[0]) : brief.value).trim();
    if (content.length < 3 || content.length > 12000) throw new Error('계획서에서 읽은 내용을 3~12,000자로 줄여서 올려 주세요.');
    const response = await fetch('/api/analyze', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ brief: content }), signal: AbortSignal.timeout(25000),
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result?.outcomes) throw new Error(result?.error || '설계 분석을 마치지 못했어요. 잠시 후 다시 시도해 주세요.');
    showResult(result);
  } catch (error) {
    message('design-error', ['TypeError', 'TimeoutError', 'AbortError'].includes(error.name) ? '분석에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.' : error.message);
    $('design-status').textContent = '';
  } finally {
    start.disabled = false;
    start.replaceChildren(startLabel, Object.assign(el('span', '→'), { ariaHidden: 'true' }));
  }
});

const fileInput = $('parts-file');
const filters = { query: $('part-query'), category: $('part-category'), store: $('part-store'), kind: $('part-type') };
const size = 30;
let parts = [], visible = [], fromSample = false, page = 1, skipped = 0, invalidLinks = 0;
const priorities = [$('part-price'), $('part-delivery')];

function external(url, label, context) {
  const link = el('a', label);
  Object.assign(link, { href: url, target: '_blank', rel: 'noopener noreferrer' });
  link.setAttribute('aria-label', `${context ? `${context} · ` : ''}${label} (새 탭)`);
  return link;
}

$('vendor-list').replaceChildren(...Object.values(vendors).map(({ store, home, status }) => {
  const item = el('li');
  item.append(external(home, store), el('span', status));
  return item;
}));

function offerCard(offer, quantity) {
  const { title, model, store, url, quote, recommended, price, taxIncluded, stock, prep, delivery, shipping, lead, checked } = offer;
  const card = el('li', null, recommended ? 'offer recommended' : 'offer');
  const head = el('div', null, 'offer-head');
  head.append(external(url, store, `${title} ${quote ? '견적 문의' : '상품'} 페이지`));
  if (recommended) head.append(el('span', '추천', 'offer-badge'));
  if (price != null) head.append(el('strong', `${number.format(price)}원`, 'offer-price'));
  card.append(head, el('small', `${title} · ${model}`));
  if (quote) card.append(el('small', '견적 문의 · 가격 및 재고 미확인'));
  else {
    card.append(el('small', `부가세 별도 / 1개${taxIncluded == null ? '' : ` · 포함 ${number.format(taxIncluded)}원`}`));
    card.append(el('small', stock == null ? '재고 미확인' : `재고 ${number.format(stock)}개${/^\d+$/.test(quantity) && Number(quantity) > stock ? ' · 요청 수량 부족' : ''}`));
    card.append(el('small', `배송: ${delivery || '도착 소요 시간 미확인'}`));
    for (const detail of [prep, shipping && `배송비: ${shipping}`, lead && `조달: ${lead}`].filter(Boolean)) card.append(el('small', detail));
  }
  card.append(el('small', `${checked} 확인`));
  return card;
}

function options(select, title, values) {
  select.replaceChildren(new Option(title, ''), ...[...values].sort((a, b) => a.localeCompare(b, 'ko')).map((v) => new Option(v, v)));
}
function renderParts() {
  const ranked = parts.map((part) => ({ ...part, links: rankLinks(part.links, part.quantity, ...priorities.map((node) => node.value)) }));
  visible = filterParts(ranked, Object.fromEntries(Object.entries(filters).map(([key, node]) => [key, node.value])));
  const count = visible.reduce((sum, part) => sum + part.links.filter((link) => link.price != null).length, 0);
  $('parts-count').textContent = `${fromSample ? '예시 · ' : ''}${number.format(visible.length)} / ${number.format(parts.length)}개 품목 · 가격 확인 ${number.format(count)}건${skipped ? ` · 품명 누락 ${number.format(skipped)}행 제외` : ''}${invalidLinks ? ` · 잘못된 링크 ${number.format(invalidLinks)}개 제외` : ''}`;
  $('download-parts').disabled = !visible.length;
  const last = Math.max(1, Math.ceil(visible.length / size));
  page = Math.min(last, page);
  $('part-pages').hidden = last < 2;
  $('page-status').textContent = `${page} / ${last}쪽`;
  $('prev-parts').disabled = page === 1;
  $('next-parts').disabled = page === last;
  const rows = visible.slice((page - 1) * size, page * size).map(({ name, spec, quantity, category, links }) => {
    const row = el('tr'); row.setAttribute('role', 'row');
    const item = el('td'); item.append(el('strong', name)); if (spec) item.append(el('small', spec));
    const vendorCell = el('td');
    const offers = links.filter(({ kind }) => kind === 'catalog');
    if (offers.length) {
      const list = el('ul', null, 'offers');
      list.append(...offers.map((offer) => offerCard(offer, quantity)));
      vendorCell.append(list);
    } else {
      vendorCell.append(el('small', '이 조건에서 확인된 상품 가격이 없어요.'));
    }
    const other = links.filter(({ kind }) => kind !== 'catalog');
    if (other.length) {
      const wrapper = el('div', null, 'links');
      wrapper.append(...other.map(({ kind, store, url }) => external(url, `${store} ${kind === 'direct' ? 'CSV 링크' : '검색'}`, name)));
      if (offers.length) {
        const details = el('details', null, 'other-links');
        details.append(el('summary', '가격 미확인 링크'), wrapper);
        vendorCell.append(details);
      } else vendorCell.append(wrapper);
    }
    row.append(item, el('td', category), el('td', quantity || '—', 'quantity'), vendorCell);
    for (const cell of row.children) cell.setAttribute('role', 'cell');
    return row;
  });
  if (!rows.length) { const row = el('tr'), cell = el('td', '조건에 맞는 품목이 없어요. 검색어나 필터를 바꿔 주세요.'); cell.colSpan = 4; row.append(cell); rows.push(row); }
  $('parts-body').replaceChildren(...rows);
}
function loadParts(csv, isSample) {
  ({ parts, skipped, invalidLinks } = parseParts(csv));
  fromSample = isSample;
  hasOwnParts = !isSample;
  page = 1;
  options(filters.category, '전체 분류', new Set(parts.map((part) => part.category)));
  options(filters.store, '전체 구매처', new Set(parts.flatMap((part) => part.links.map((link) => link.store))));
  filters.query.value = ''; filters.kind.value = '';
  $('parts-list').hidden = false;
  renderParts();
}
fileInput.addEventListener('change', async () => {
  message('parts-error');
  const file = fileInput.files[0];
  if (!file) return;
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error('2 MB 이하인 CSV만 올릴 수 있어요.');
    loadParts(decodeFile(await file.arrayBuffer()), false);
  } catch (error) { message('parts-error', error.message); fileInput.value = ''; }
});
$('sample-parts').addEventListener('click', () => {
  if (hasOwnParts && !window.confirm('올려 둔 부품 목록을 예시로 바꿀까요?')) return;
  message('parts-error'); fileInput.value = ''; loadParts(sample, true);
});
for (const [key, node] of Object.entries(filters)) node.addEventListener(key === 'query' ? 'input' : 'change', () => { page = 1; renderParts(); });
for (const control of priorities) control.addEventListener('change', renderParts);
$('prev-parts').addEventListener('click', () => { page--; renderParts(); if ($('prev-parts').disabled) $('next-parts').focus(); });
$('next-parts').addEventListener('click', () => { page++; renderParts(); if ($('next-parts').disabled) $('prev-parts').focus(); });
$('download-parts').addEventListener('click', () => {
  const url = URL.createObjectURL(new Blob([exportParts(visible)], { type: 'text/csv;charset=utf-8' }));
  const anchor = el('a'); Object.assign(anchor, { href: url, download: fromSample ? '부품-구매처-예시.csv' : '부품-구매처.csv' });
  document.body.append(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
setMode();
