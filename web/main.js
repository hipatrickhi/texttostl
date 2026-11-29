import './style.css';
import { exportBom, exportParts, filterParts } from './parts.js';
import { rankLinks, vendors } from './catalog.js';
import { draftFromPlan, draftPart, findCatalog, fromCatalog } from './bom.js';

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
  if (analyzed && draftEdited && !window.confirm('다시 분석하면 계획서에서 만든 부품 초안을 새로 만들어요. 직접 추가한 부품은 남아요. 다시 분석할까요?')) return;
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
    loadDraft(draftFromPlan(content, result.blocks));
    showResult(result);
  } catch (error) {
    message('design-error', ['TypeError', 'TimeoutError', 'AbortError'].includes(error.name) ? '분석에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.' : error.message);
    $('design-status').textContent = '';
  } finally {
    start.disabled = false;
    start.replaceChildren(startLabel, Object.assign(el('span', '→'), { ariaHidden: 'true' }));
  }
});

const filters = { query: $('part-query'), category: $('part-category'), store: $('part-store'), kind: $('part-type') };
const size = 30;
let parts = [], visible = [], page = 1, nextId = 1, analyzed = false, draftEdited = false;
const priorities = [$('part-price'), $('part-delivery')];
const picker = $('part-picker');
const catalogQuery = $('catalog-query');
let editing = null;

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
  const { title, model, store, url, quote, recommended, price, taxIncluded, tax, stock, availability, prep, delivery, shipping, lead, checked, note } = offer;
  const card = el('li', null, recommended ? 'offer recommended' : 'offer');
  const head = el('div', null, 'offer-head');
  head.append(external(url, store, `${title} ${quote ? '견적 문의' : '상품'} 페이지`));
  if (price != null) head.append(el('strong', `${number.format(taxIncluded ?? price)}원`, 'offer-price'));
  if (recommended) head.append(el('span', '추천 구매처', 'offer-badge'));
  card.append(head, el('small', `${title} · ${model}`));
  if (quote) card.append(el('small', '견적 문의 · 가격 및 재고 미확인'));
  else {
    const taxLabel = tax === 'unknown' ? '판매처 표시가 · 부가세 포함 여부 미확인'
      : tax === 'included' || taxIncluded != null ? '부가세 포함'
        : offer.domestic ? '부가세 별도' : '판매처 표시가 · 세금 확인 필요';
    card.append(el('small', `${taxLabel} / 1개`));
    card.append(el('small', stock == null ? availability || '재고 미확인' : stock === 0 ? '재고 0개 · 추천 제외' : `재고 ${number.format(stock)}개${/^\d+$/.test(quantity) && Number(quantity) > stock ? ' · 요청 수량 부족' : ''}`));
    card.append(el('small', `배송: ${delivery || '도착 소요 시간 미확인'}`));
    for (const detail of [prep, shipping && `배송비: ${shipping}`, lead && `조달: ${lead}`].filter(Boolean)) card.append(el('small', detail));
  }
  if (note) card.append(el('small', note));
  card.append(el('small', `${checked} 확인`));
  return card;
}

function options(select, title, values) {
  const before = select.value;
  select.replaceChildren(new Option(title, ''), ...[...values].sort((a, b) => a.localeCompare(b, 'ko')).map((v) => new Option(v, v)));
  select.value = values.has(before) ? before : '';
}
function rankPart(part) {
  return { ...part, links: rankLinks(part.links, part.quantity, ...priorities.map((node) => node.value)) };
}
function filteredParts(items = parts) {
  return filterParts(items.map(rankPart), Object.fromEntries(Object.entries(filters).map(([key, node]) => [key, node.value])));
}
function fillVendors(cell, { id, links, spec, quantity, suggestion }) {
  cell.replaceChildren();
  const offers = links.filter(({ kind }) => kind === 'catalog');
  if (suggestion) {
    const box = el('div', null, 'suggestion');
    box.append(el('small', '초보자 추천 모델 · 아직 목록에 미적용'), el('strong', `${suggestion.title} · ${suggestion.model}`), el('p', suggestion.reason));
    const apply = el('button', '이 모델 적용', 'secondary');
    apply.type = 'button';
    apply.setAttribute('aria-label', `${suggestion.model} 추천 모델 적용`);
    const entry = findCatalog(suggestion.model).find((item) => item.model === suggestion.model);
    const used = parts.some((part) => part.spec === suggestion.model);
    if (used) apply.disabled = true;
    if (used) box.append(el('small', '이미 목록에 있는 모델이에요. 기존 항목과 수량을 확인해 주세요.'));
    apply.addEventListener('click', () => choosePart(fromCatalog(entry), parts.find((part) => part.id === id)));
    box.append(apply);
    cell.append(box);
  }
  if (offers.length) {
    const list = el('ul', null, 'offers');
    list.append(...offers.map((offer) => offerCard(offer, quantity)));
    cell.append(list);
  } else cell.append(el('small', spec ? '이 모델의 가격을 확인한 상품이 없어요.' : '조건에 맞는 모델을 추천할 근거가 아직 없어요. 모델과 필수 사양을 확인해 주세요.'));
}
function renderParts() {
  visible = filteredParts();
  const count = visible.reduce((sum, part) => sum + part.links.filter((link) => link.price != null).length, 0);
  $('parts-count').textContent = `${number.format(visible.length)} / ${number.format(parts.length)}개 품목 · 가격 확인 ${number.format(count)}건`;
  $('download-parts').disabled = !visible.length;
  const last = Math.max(1, Math.ceil(visible.length / size));
  page = Math.min(last, page);
  $('part-pages').hidden = last < 2;
  $('page-status').textContent = `${page} / ${last}쪽`;
  $('prev-parts').disabled = page === 1;
  $('next-parts').disabled = page === last;
  const rows = visible.slice((page - 1) * size, page * size).map((part) => {
    const { id, name, spec, quantity, category, origin } = part;
    const row = el('tr'); row.setAttribute('role', 'row');
    row.dataset.partId = id;
    const item = el('td'); item.append(el('strong', name), el('small', spec || '모델 확인 필요'), el('small', origin));
    const actions = el('div', null, 'part-row-actions');
    const change = el('button', spec ? '모델 변경' : '모델 선택', 'text-button');
    const remove = el('button', '삭제', 'text-button remove-part');
    change.type = remove.type = 'button';
    change.setAttribute('aria-label', `${name} ${change.textContent}`);
    remove.setAttribute('aria-label', `${name} 삭제`);
    change.addEventListener('click', () => openPicker(part));
    remove.addEventListener('click', () => {
      if (!window.confirm(`“${name}” 부품을 목록에서 뺄까요?`)) return;
      if (origin !== '직접 추가') draftEdited = true;
      parts = parts.filter((entry) => entry.id !== id);
      updateParts('부품을 목록에서 뺐어요.');
      $('add-part').focus();
    });
    actions.append(change, remove); item.append(actions);
    const vendorCell = el('td');
    fillVendors(vendorCell, part);
    const countCell = el('td', null, 'quantity');
    const input = el('input');
    Object.assign(input, { type: 'text', name: 'quantity', inputMode: 'numeric', value: quantity, maxLength: 4, placeholder: '—', autocomplete: 'off' });
    input.setAttribute('aria-label', `${name} 수량`);
    const quantityNote = el('small', '확인 필요'); quantityNote.hidden = Boolean(quantity);
    input.addEventListener('input', () => {
      input.value = input.value.replace(/\D/g, '').slice(0, 4);
      const original = parts.find((entry) => entry.id === id);
      original.quantity = Number(input.value) > 0 ? String(Number(input.value)) : '';
      if (origin !== '직접 추가') draftEdited = true;
      quantityNote.hidden = Boolean(original.quantity);
      const [filtered] = filteredParts([original]);
      if (filtered) fillVendors(vendorCell, filtered);
    });
    input.addEventListener('blur', () => { input.value = parts.find((entry) => entry.id === id)?.quantity || ''; });
    countCell.append(input, quantityNote);
    row.append(item, el('td', category), countCell, vendorCell);
    for (const cell of row.children) cell.setAttribute('role', 'cell');
    return row;
  });
  if (!rows.length) { const row = el('tr'), cell = el('td', '조건에 맞는 품목이 없어요. 검색어나 필터를 바꿔 주세요.'); cell.colSpan = 4; row.append(cell); rows.push(row); }
  $('parts-body').replaceChildren(...rows);
}
function updateParts(announcement = '') {
  hasOwnParts = parts.length > 0;
  $('download-bom').disabled = !hasOwnParts;
  $('parts-list').hidden = !hasOwnParts;
  const status = !analyzed ? (hasOwnParts ? '직접 추가한 부품을 비교하고 있어요. 계획서를 분석하면 부품 초안을 더할 수 있어요.' : '계획서를 분석하면 부품 초안이 여기에 표시돼요. 부품을 바로 추가할 수도 있어요.')
    : hasOwnParts ? '계획서 초안과 추가한 부품을 비교해요. 모델과 수량이 비어 있으면 직접 확인해 주세요.' : '자동으로 찾은 부품이 없거나 목록이 비어 있어요. 필요한 부품을 직접 추가해 주세요.';
  if ($('bom-status').textContent !== status) $('bom-status').textContent = status;
  $('bom-announcement').textContent = announcement;
  options(filters.category, '전체 분류', new Set(parts.map((part) => part.category)));
  options(filters.store, '전체 구매처', new Set(parts.flatMap((part) => part.links.map((link) => link.store))));
  renderParts();
}
function loadDraft(draft) {
  analyzed = true;
  draftEdited = false;
  const retained = parts.filter((part) => part.origin === '직접 추가');
  const additions = draft.filter((part) => !retained.some((item) => samePart(item, part)));
  parts = [...additions.map((part) => ({ ...part, id: nextId++ })), ...retained];
  page = 1;
  for (const control of Object.values(filters)) control.value = '';
  $('result-parts-link').textContent = additions.length ? `부품 초안 ${additions.length}개 보기` : '부품 목록 보기';
  updateParts();
}
const samePart = (a, b) => a.spec && b.spec ? a.spec.toLowerCase() === b.spec.toLowerCase() : !a.spec && !b.spec && a.name.toLowerCase() === b.name.toLowerCase();
function choosePart(part, previous = editing) {
  const already = parts.find((item) => item.id !== previous?.id && samePart(item, part));
  if (already) return false;
  if (previous) {
    if (previous.origin !== '직접 추가') draftEdited = true;
    parts = parts.map((item) => item.id === previous.id ? { ...part, id: item.id, origin: item.origin, quantity: item.quantity } : item);
  } else parts.push({ ...part, id: nextId++ });
  const target = previous ? parts.findIndex((item) => item.id === previous.id) : parts.length - 1;
  for (const control of Object.values(filters)) control.value = '';
  page = Math.floor(target / size) + 1;
  const updating = Boolean(previous);
  if (picker.open) picker.close();
  updateParts(`${part.name} ${updating ? '모델을 바꿨어요.' : '부품을 추가했어요.'}`);
  if (updating) $('parts-body').querySelector(`[data-part-id="${previous.id}"] .text-button`)?.focus();
  return true;
}
function renderCatalog() {
  const entries = findCatalog(catalogQuery.value, catalogQuery.value.trim() ? '' : editing?.role);
  $('catalog-status').textContent = entries.length ? `등록된 부품 ${entries.length}개` : '일치하는 부품이 없어요. 다른 이름으로 검색하거나 아래에서 직접 입력해 주세요.';
  $('catalog-results').replaceChildren(...entries.map((entry) => {
    const item = el('li');
    const info = el('div');
    const prices = entry.offers.flatMap(({ price, taxIncluded, stock, substitute }) => price == null || stock === 0 || substitute ? [] : [taxIncluded ?? price]);
    info.append(el('strong', entry.title), el('small', `${entry.model} · ${prices.length ? `${number.format(Math.min(...prices))}원${prices.length > 1 ? `부터 · ${prices.length}곳` : ' · 1곳'}` : '가격 미확인'}`));
    const already = parts.some((part) => part.spec === entry.model);
    const select = el('button', already ? '추가됨' : editing ? '선택' : '추가', 'secondary');
    select.type = 'button'; select.disabled = already;
    select.setAttribute('aria-label', `${entry.title} ${select.textContent}`);
    select.addEventListener('click', () => choosePart(fromCatalog(entry)));
    item.append(info, select);
    return item;
  }));
}
function openPicker(part = null) {
  editing = part;
  $('picker-title').textContent = part ? '부품 모델 선택' : '부품 추가';
  $('custom-form').reset(); $('custom-part').open = false;
  $('custom-name').value = part?.name || '';
  $('custom-model').value = part?.spec || '';
  $('submit-custom').textContent = part ? '직접 입력한 모델 적용' : '직접 입력한 부품 추가';
  catalogQuery.value = '';
  message('custom-error'); renderCatalog(); picker.showModal();
  if (matchMedia('(pointer: fine)').matches) catalogQuery.focus();
}
$('add-part').addEventListener('click', () => openPicker());
$('close-picker').addEventListener('click', () => picker.close());
catalogQuery.addEventListener('input', renderCatalog);
$('custom-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const name = $('custom-name').value.trim();
  if (!name) { message('custom-error', '품명을 입력해 주세요.'); $('custom-name').focus(); return; }
  const part = draftPart({ name, spec: $('custom-model').value.trim(), role: editing?.role, category: editing?.category });
  if (!choosePart(part)) message('custom-error', '같은 부품이 이미 목록에 있어요. 기존 항목에서 수량을 바꿔 주세요.');
});
for (const [key, node] of Object.entries(filters)) node.addEventListener(key === 'query' ? 'input' : 'change', () => { page = 1; renderParts(); });
for (const control of priorities) control.addEventListener('change', renderParts);
$('prev-parts').addEventListener('click', () => { page--; renderParts(); if ($('prev-parts').disabled) $('next-parts').focus(); });
$('next-parts').addEventListener('click', () => { page++; renderParts(); if ($('next-parts').disabled) $('prev-parts').focus(); });
function download(data, filename) {
  const url = URL.createObjectURL(new Blob([data], { type: 'text/csv;charset=utf-8' }));
  const anchor = el('a'); Object.assign(anchor, { href: url, download: filename });
  document.body.append(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
$('download-bom').addEventListener('click', () => download(exportBom(parts), '부품-목록.csv'));
$('download-parts').addEventListener('click', () => download(exportParts(filteredParts()), '부품-구매처.csv'));
setMode();
