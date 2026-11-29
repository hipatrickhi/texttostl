import { catalog, catalogLinks } from './catalog.js';

const escape = (value) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const asPattern = (value) => escape(value).replace(/\s+/g, '\\s+').replace(/-/g, '[‐‑–-]?');
const families = [
  ['controller', '제어 보드', '제어', '마이크로\\s*컨트롤러|제어\\s*보드|MCU|아두이노|Arduino|ESP32|라즈베리\\s*파이'],
  ['distance', '거리 센서', '거리 센서', '초음파\\s*(?:거리\\s*)?센서|거리\\s*센서|ToF\\s*센서|거리\\s*측정|장애물\\s*(?:을\\s*)?(?:감지|회피|피하)|장애물\\s*인식'],
  ['imu', 'IMU 센서', 'IMU', 'IMU(?:\\s*센서)?|관성\\s*센서|자이로(?:\\s*센서)?|가속도\\s*센서|자세\\s*(?:를\\s*)?(?:측정|감지|추정)|MPU-?6050|BNO055|LSM6DSOX'],
  ['motor', '구동 모터', '구동', '(?:DC\\s*|기어드\\s*|서보\\s*|스텝\\s*|BLDC\\s*)?모터|서보|SG-?90|로봇\\s*카'],
  ['driver', '모터 드라이버', '구동', '모터\\s*드라이버|TB6612FNG'],
  ['power', '전원 부품', '전원', '배터리|전원\\s*(?:장치|모듈)|전압\\s*조정기|레귤레이터'],
  ['display', '표시 장치', '표시', 'OLED(?:\\s*디스플레이)?|LCD(?:\\s*디스플레이)?|디스플레이'],
];
const boundary = (pattern) => new RegExp(`(?<![A-Za-z0-9_+\\-])(?:${pattern})(?![A-Za-z0-9_+\\-])`, 'giu');
const modelPatterns = catalog.map((entry) => [entry, boundary([...entry.aliases].sort((a, b) => b.length - a.length).map(asPattern).join('|'))]);
const familyPatterns = families.map(([role, name, category, pattern]) => [role, name, category, boundary(pattern)]);
const beginnerModels = {
  controller: ['A000066', '제조사 자료가 있는 정품 Uno R3예요. 5V 보드로 시작하는 기본 실습에 적합해요. USB 케이블 포함 여부를 확인해 주세요.'],
  distance: ['HC-SR04', '기본 초음파 거리 측정용 5V 센서예요. 3.3V 보드에 바로 연결할 수 있다고 가정하지 마세요.'],
  imu: ['GY-521', '가속도와 각속도를 읽는 6축 실습용이에요. 지자기 측정용이 아니며 핀 헤더 장착 여부를 확인해 주세요.'],
  motor: ['SMG SG-90', '작은 부품의 각도를 움직이는 실습용 9g 서보예요. 바퀴 구동이나 큰 하중에는 이 추천을 적용하지 마세요.'],
};

function beginnerModel(role, name, context) {
  const choice = beginnerModels[role];
  if (!choice) return null;
  const text = `${name}\n${context}`.normalize('NFKC');
  const plain = (pattern) => pattern.test(name.trim());
  if (role === 'controller' && (!plain(/^(?:제어\s*보드|아두이노|Arduino|MCU|마이크로\s*컨트롤러)$/i)
    || /ESP\s*\d|라즈베리\s*파이|Raspberry|Pico|STM32|Nano|Mega|Leonardo|Micro\b|Uno\s*(?:R[04-9]|Q)|3[.,]3\s*V|Wi-?Fi|BLE|블루투스|무선|ATmega\s*(?!328)\d/i.test(text))) return null;
  if (role === 'distance' && (!plain(/^(?:거리\s*센서|초음파\s*(?:거리\s*)?센서)$/i)
    || /ToF|LiDAR|라이다|레이저|적외선|방수|수중|야외|3[.,]3\s*V|ESP\s*\d|라즈베리\s*파이|Raspberry|Pico|HC[ -]?SR04[\w-]|(?:JSN|AJ|US|RCW)[ -]?[A-Z]*\d|VL\d/i.test(text))) return null;
  if (role === 'imu' && (!plain(/^(?:(?:6축\s*)?(?:IMU|관성|자이로|가속도)\s*(?:센서|모듈)?|MPU[ -]?6050)$/i)
    || /9\s*(?:축|DOF)|지자기|자력계|절대\s*(?:방위|방향)|(?:BNO|LSM|ICM|BMI)\s*\d|MPU[ -]?(?!6050\b)\d|Qwiic|STEMMA|SPI\b|납땜\s*없/i.test(text))) return null;
  if (role === 'motor' && (!/^서보(?:\s*모터)?$/i.test(name.trim()) && !/서보(?:\s*모터)?/.test(context)
    || /360\s*(?:도|°)|연속\s*회전|바퀴|휠|스텝|BLDC|기어드|DC\s*모터|고토크|금속\s*기어|MG[ -]?\d/i.test(text))) return null;
  const [model, reason] = choice;
  return { model, reason, title: catalog.find((entry) => entry.model === model).title };
}

export function draftPart({ name, spec = '', quantity = '', category = '미분류', role = '', origin = '직접 추가', context = '' }) {
  if (!role && !spec) {
    const family = familyPatterns.find(([, , , pattern]) => [...name.matchAll(pattern)].length);
    if (family) { role = family[0]; category = family[2]; }
  }
  const offers = catalogLinks(name, spec);
  const suggestion = !spec && !offers.length ? beginnerModel(role, name, context) : null;
  const links = suggestion ? catalogLinks('', suggestion.model).map((offer) => ({ ...offer, suggestedModel: true })) : offers;
  return { name, spec: offers[0]?.model || spec, quantity, category, role, origin, links, suggestion };
}

export function fromCatalog(entry, quantity = '', origin = '직접 추가') {
  return draftPart({ name: entry.title, spec: entry.model, quantity, origin, category: entry.category, role: entry.role });
}

function quantityAt(text, match) {
  const before = text.slice(Math.max(0, match.index - 24), match.index);
  const after = text.slice(match.index + match[0].length, match.index + match[0].length + 32);
  const count = after.match(/^[ \t]*(?:센서|모듈|보드)?(?:[ \t]*[():×x*])?[ \t]*(\d{1,4})[ \t]*(?:개|대|ea\b)/i)
    ?? before.match(/(?:^|[^\d.\-~])([1-9]\d{0,3})[ \t]*(?:개|대|ea)[ \t]*(?:의[ \t]*)?$/i)
    ?? after.match(/^[ \t]*[×x*][ \t]*([1-9]\d{0,3})(?![\d.\-~])/i);
  return count && Number(count[1]) > 0 ? String(Number(count[1])) : '';
}

function agreedQuantity(text, occurrences) {
  const values = new Set(occurrences.map((match) => quantityAt(text, match)).filter(Boolean));
  return values.size === 1 ? [...values][0] : '';
}

export function draftFromPlan(text, blocks = []) {
  const plan = text.normalize('NFKC');
  const { rows: draft, prose } = readPartTables(plan);
  const excluded = /(?:제외|미사용|사용\s*(?:안|하지\s*않)|필요\s*없|대신|또는|비교\s*대상)/;
  const clauses = prose.split(/\r?\n|[;!?。]|\.(?=\s|$)/).filter((line) => !excluded.test(line));
  const source = clauses.join('\n');
  for (const [entry, pattern] of modelPatterns) {
    const matches = [...source.matchAll(pattern)];
    if (matches.length) {
      const spec = matches.map((match) => catalogLinks('', match[0])[0]?.model).find((model) => model && model !== entry.model) || entry.model;
      if (!draft.some((part) => part.spec === spec || part.links.some((link) => !link.suggestedModel && link.title === entry.title))) {
        draft.push(draftPart({ name: entry.title, spec, quantity: agreedQuantity(source, matches), origin: '계획서 명시', category: entry.category, role: entry.role }));
      }
    }
  }
  const roles = new Set(draft.map((part) => part.role));
  for (const [role, name, category, pattern] of familyPatterns) {
    if (roles.has(role)) continue;
    const matches = [...source.matchAll(pattern)].filter((match) => role !== 'motor' || !/^\s*드라이버/.test(source.slice(match.index + match[0].length)));
    if (matches.length) draft.push(draftPart({ name, category, role, quantity: agreedQuantity(source, matches), origin: '계획서 초안', context: plan }));
  }
  if (!roles.has('controller') && !draft.some((part) => part.role === 'controller') && draft.length && blocks.some((block) => /제어|controller/i.test(block)) && !excluded.test(plan)) {
    draft.push(draftPart({ name: '제어 보드', category: '제어', role: 'controller', origin: '기능에서 추정', context: plan }));
  }
  return draft;
}

function readPartTables(plan) {
  const rows = [], other = [];
  let header = null;
  for (const line of plan.split(/\r?\n/)) {
    const cells = line.trim().replace(/^\||\|$/g, '').split(line.includes('|') ? '|' : '\t').map((cell) => cell.trim().replaceAll('**', ''));
    if (cells.length < 2) { header = null; other.push(line); continue; }
    const nameIndex = cells.findIndex((cell) => /^(품명|부품명|부품|품목|품목명|part|name)$/i.test(cell));
    const specIndex = cells.findIndex((cell) => /^(모델(?:명)?|규격|사양|MPN|부품번호|제조사\s*부품번호)$/i.test(cell));
    const qtyIndex = cells.findIndex((cell) => /^(수량(?:\s*\(개\))?|개수|qty|quantity)$/i.test(cell));
    if (nameIndex >= 0 && (specIndex >= 0 || qtyIndex >= 0)) { header = { nameIndex, specIndex, qtyIndex, width: cells.length }; continue; }
    if (!header || cells.length !== header.width) { header = null; other.push(line); continue; }
    if (cells.every((cell) => /^:?-{2,}:?$/.test(cell))) continue;
    const name = cells[header.nameIndex].slice(0, 100);
    if (!name || /^[-—]$/.test(name)) continue;
    const spec = (cells[header.specIndex] || '').replace(/^(?:[-—]|미정|미확정|확인 필요)$/i, '').slice(0, 80);
    const qty = (cells[header.qtyIndex] || '').match(/^([1-9]\d{0,3})\s*(?:개|대|ea)?$/i);
    const offer = catalogLinks(name, spec)[0];
    const entry = catalog.find((item) => item.title === offer?.title);
    const family = familyPatterns.find(([, , , pattern]) => [...name.matchAll(pattern)].length > 0);
    const part = draftPart({ name: entry?.title || name, spec: offer?.model || spec, quantity: qty?.[1], origin: '계획서 명시', role: entry?.role || family?.[0], category: entry?.category || family?.[2], context: plan });
    const duplicate = rows.find((item) => part.spec ? item.spec.toLowerCase() === part.spec.toLowerCase() : !item.spec && item.name === part.name);
    if (!duplicate) rows.push(part);
    else if (duplicate.quantity !== part.quantity) duplicate.quantity = '';
  }
  return { rows, prose: other.join('\n') };
}

const searchKey = (value) => value.normalize('NFKC').toLowerCase().replace(/[\s‐‑–-]/g, '');
export function findCatalog(query, role = '') {
  const tokens = query.trim().split(/\s+/).filter(Boolean).map(searchKey);
  return catalog.filter((entry) => {
    const haystack = searchKey([entry.title, entry.model, entry.category, ...entry.aliases].join(' '));
    return (!role || role === entry.role) && tokens.every((token) => haystack.includes(token));
  });
}
