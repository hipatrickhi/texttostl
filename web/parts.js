import { catalogLinks, vendors } from './catalog.js';

const columns = {
  name: ['품명', '부품명', '품목명', '품목', '상품명', '물품명', '부품', '이름', 'part', 'partname', 'name', 'item', 'itemname', 'description', 'partnumber', 'mpn'],
  spec: ['규격', '사양', '모델', '모델명', '부품번호', '모델번호', '모델규격', 'spec', 'specification', 'model', 'partnumber', 'mpn', 'value'],
  mpn: ['제조사부품번호', '부품번호', 'partnumber', 'manufacturerpartnumber', 'mpn'],
  quantity: ['수량', '개수', 'qty', 'quantity', 'count'],
  category: ['분류', '부품분류', '종류', '카테고리', 'category', 'type', 'group'],
  url: ['링크', '구매링크', '상품링크', '상품url', '구매url', 'url', 'link', 'producturl', 'purchaseurl'],
};

export const sample = `품명,규격,수량,분류\n마이크로컨트롤러 보드,Arduino Uno R3,1,제어\n초음파 거리 센서,HC-SR04,1,센서\n육각 너트,M3,8,기구`;
const shops = [
  ['네이버 플러스스토어', 'https://search.shopping.naver.com/ns/search', 'query'],
  ['디바이스마트', 'https://www.devicemart.co.kr/goods/search', 'search_text'],
];

export function decodeFile(buffer) {
  const bytes = new Uint8Array(buffer);
  if (bytes[0] === 255 && bytes[1] === 254) return new TextDecoder('utf-16le').decode(bytes);
  if (bytes[0] === 254 && bytes[1] === 255) return new TextDecoder('utf-16be').decode(bytes);
  try { return new TextDecoder('utf-8', { fatal: true }).decode(bytes); }
  catch { return new TextDecoder('euc-kr').decode(bytes); }
}

function readRows(text) {
  const first = text.match(/^(?:"(?:[^"]|"")*"|[^"\r\n])*/)?.[0] ?? '';
  const delimiter = !first.includes(',') && first.includes('\t') ? '\t' : ',';
  let row = [], value = '', quoted = false, closed = false;
  const rows = [];
  function cell() { row.push(value.trim()); value = ''; closed = false; }
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (quoted) {
      if (char !== '"') value += char;
      else if (text[i + 1] === '"') { value += '"'; i++; }
      else { quoted = false; closed = true; }
    } else if (char === delimiter) cell();
    else if (char === '\n' || char === '\r') {
      if (char === '\r' && text[i + 1] === '\n') i++;
      cell(); if (row.some(Boolean)) rows.push(row); row = [];
    } else if (closed && char !== ' ') throw new Error('따옴표로 감싼 셀의 형식을 확인해 주세요.');
    else if (char === '"' && !value.trim()) { value = ''; quoted = true; }
    else if (!closed) value += char;
  }
  if (quoted) throw new Error('닫히지 않은 따옴표가 있어요. CSV를 확인해 주세요.');
  cell(); if (row.some(Boolean)) rows.push(row);
  return rows;
}

const normalize = (value) => value.toLowerCase().normalize('NFKC').replace(/[\s_\-()/]/g, '');
const maxItems = 1000;

export function parseParts(text) {
  const [head = [], ...rows] = readRows(text.replace(/^\uFEFF/, '').trimStart());
  const index = Object.fromEntries(Object.entries(columns).map(([key, names]) => [key, head.findIndex((h) => names.includes(normalize(h)))]));
  if (index.name < 0) throw new Error('첫 줄에 “품명”, “부품명” 또는 “name” 열을 넣어 주세요.');
  if (rows.length > maxItems) throw new Error('CSV 하나에 품목을 1,000개까지 올릴 수 있어요.');
  let skipped = 0, invalidLinks = 0;
  const parts = rows.flatMap((row) => {
    const get = (key) => row[index[key]] ?? '';
    const name = get('name');
    if (!name) { skipped++; return []; }
    const spec = index.spec === index.name ? '' : get('spec');
    const mpn = get('mpn');
    const search = [...new Set([name, spec, mpn].filter(Boolean))].join(' ').replace(/\s+/g, ' ').slice(0, 160);
    const links = shops.map(([store, base, param]) => {
      const url = new URL(base);
      url.searchParams.set(param, search);
      return { store, kind: 'search', url: url.href };
    });
    if (get('url')) for (const value of get('url').split(/\r?\n|\s*\|\s*/).map((s) => s.trim()).filter(Boolean)) {
      try {
        const url = new URL(value);
        if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw new Error();
        const host = url.hostname.replace(/^www\./, '');
        const vendor = Object.values(vendors).find(({ home }) => new URL(home).hostname.replace(/^www\./, '') === host);
        const store = vendor?.store ?? (/^(?:smartstore|brand|shopping|search\.shopping)\.naver\.com$/.test(host) ? '네이버 플러스스토어' : host);
        if (!links.some((link) => link.url === url.href)) links.unshift({ store, kind: 'direct', url: url.href });
      } catch { invalidLinks++; }
    }
    const matched = catalogLinks(name, mpn || spec);
    return [{ name, spec: [...new Set([spec, mpn === name ? '' : mpn].filter(Boolean))].join(' · '), quantity: get('quantity'), category: get('category') || '미분류', links: [...matched, ...links.filter((link) => !matched.some((offer) => offer.url === link.url))] }];
  });
  if (!parts.length) throw new Error('품명이 있는 부품을 한 줄 이상 넣어 주세요.');
  return { parts, skipped, invalidLinks };
}

export function filterParts(parts, { query, category, store, kind }) {
  const tokens = query.trim().toLowerCase().normalize('NFKC').split(/\s+/).filter(Boolean);
  return parts.flatMap((part) => {
    if (category && part.category !== category) return [];
    const haystack = `${part.name} ${part.spec} ${part.suggestion?.title || ''} ${part.suggestion?.model || ''}`.toLowerCase().normalize('NFKC');
    if (!tokens.every((token) => haystack.includes(token))) return [];
    const links = part.links.filter((link) => (!store || link.store === store) && (!kind || link.kind === kind));
    return links.length || (!store && !kind) ? [{ ...part, links }] : [];
  });
}

function csvRows(rows) {
  const csv = (input) => {
    const value = String(input ?? '');
    const safe = /^[\s\uFEFF]*[=+\-@]|^[\t\r\n]/.test(value) ? `'${value}` : value;
    return `"${safe.replaceAll('"', '""')}"`;
  };
  return '\uFEFF' + rows.map((row) => row.map(csv).join(',')).join('\r\n');
}

export function exportBom(parts) {
  return csvRows([['품명', '규격', '수량', '분류', '출처', '확인 필요'], ...parts.map((part) => [part.name, part.spec, part.quantity, part.category, part.origin,
    [!part.spec && '모델', !part.quantity && '수량'].filter(Boolean).join(' · ')])]);
}

export function exportParts(parts) {
  const rows = [['품명', '규격', '수량', '분류', '구매처', '링크 유형', '링크', '모델', '판매처 표시 단가(원)', '부가세 포함 확인 단가(원)', '재고', '준비·발송 안내', '배송 안내', '배송비 안내', '제조사 조달 안내', '확인일', '추천', '모델 적용 상태', '상품 참고사항']];
  for (const { name, spec, quantity, category, links } of parts) for (const link of links) {
    const { store, kind, url, model, price, taxIncluded, tax, stock, prep, delivery, shipping, lead, checked, quote, recommended, suggestedModel, note } = link;
    rows.push([name, spec, quantity, category, store, kind === 'catalog' ? quote ? '견적 문의' : '확인된 상품' : kind === 'direct' ? 'CSV 상품 링크' : '쇼핑몰 검색', url, model, price, taxIncluded ?? (tax === 'included' ? price : ''), stock, prep, delivery, shipping, lead, checked, recommended ? '추천 구매처' : '', suggestedModel ? '추천 모델 · 미적용' : '', note].map((value) => String(value ?? '')));
  }
  return csvRows(rows);
}
