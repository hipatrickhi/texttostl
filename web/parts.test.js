import { test } from 'node:test';
import assert from 'node:assert/strict';
import { decodeFile, filterParts, exportBom, exportParts, parseParts, sample } from './parts.js';
import { rankLinks, vendors } from './catalog.js';
import { draftFromPlan, draftPart, findCatalog, fromCatalog } from './bom.js';

test('reads Korean headers and fields with quoted commas and newlines', () => {
  const { parts, invalidLinks } = parseParts('\uFEFF품명,규격,수량,분류,상품 URL\r\n"나사, 스테인리스",M3,4,기구,"https://www.devicemart.co.kr/goods/view?no=1\nhttps://smartstore.naver.com/test/products/2"');
  assert.equal(parts[0].name, '나사, 스테인리스');
  assert.equal(parts[0].links.filter((x) => x.kind === 'direct').length, 2);
  assert.equal(invalidLinks, 0);
  const search = parts[0].links.find((x) => x.kind === 'search' && x.store === '디바이스마트');
  assert.equal(new URL(search.url).searchParams.get('search_text'), '나사, 스테인리스 M3');
});

test('filters matching link rows and exports only filtered links', () => {
  const { parts } = parseParts(sample);
  const filtered = filterParts(parts, { query: '센서 sr04', category: '센서', store: '디바이스마트', kind: 'search' });
  assert.equal(filtered.length, 1);
  assert.equal(filtered[0].links.length, 1);
  assert.match(exportParts(filtered), /devicemart/);
  assert.doesNotMatch(exportParts(filtered), /Arduino|naver/);
});

test('rejects unsafe links and escapes spreadsheet formulas', () => {
  const { parts, invalidLinks, skipped } = parseParts('name,url\n=5,javascript:alert(1)\n,https://example.com');
  assert.equal(invalidLinks, 1);
  assert.equal(skipped, 1);
  assert.equal(parts[0].links.length, 2);
  assert.ok(exportParts(parts).includes("'=5"));
  assert.throws(() => parseParts('wrong,header\nA,B'), /품명/);
});

test('reads legacy Korean encoding and tabs', () => {
  assert.equal(decodeFile(Uint8Array.from([0xc7, 0xd1, 0xb1, 0xdb]).buffer), '한글');
  assert.equal(parseParts('name\tqty\nM3\t4').parts[0].quantity, '4');
});

test('matches known MPNs exactly and separates catalog pricing from search links', () => {
  const { parts } = parseParts('품명,규격,MPN\n보드,5V,A000066\n센서,HC-SR04P,\n보드,,A000066-X\n센서,HC-SR04,');
  assert.ok(Object.values(vendors).filter((vendor) => vendor.domestic).length >= 9);
  assert.ok(parts[0].links.some((link) => link.kind === 'catalog' && link.vendor === 'edu'));
  assert.equal(parts[0].links.find((link) => link.vendor === 'ic').price, undefined);
  assert.equal(parts[1].links.some((link) => link.kind === 'catalog'), false);
  assert.equal(parts[2].links.some((link) => link.kind === 'catalog'), false);
  assert.equal(parts[3].links[0].price, 1100);
  assert.match(exportParts(parts), /"A000066","29000","31900"/);
});

test('ranks by priorities and never recommends quote-only, search, or insufficient stock', () => {
  const offers = parseParts(sample).parts[0].links;
  const best = (...priorities) => rankLinks(offers, '1', ...priorities).find((link) => link.recommended).vendor;
  assert.equal(best('normal', 'normal'), 'edu');
  const synthetic = [{ kind: 'catalog', vendor: 'cheap', price: 1000, days: 5 }, { kind: 'catalog', vendor: 'fast', price: 2000, days: 1 }];
  assert.equal(rankLinks(synthetic, '1', 'high', 'low')[0].vendor, 'cheap');
  assert.equal(rankLinks(synthetic, '1', 'low', 'high')[0].vendor, 'fast');
  const ineligible = offers.filter((link) => !['ele', 'device', 'edu'].includes(link.vendor));
  assert.ok(rankLinks(ineligible, '2000', 'low', 'high').every((link) => !link.recommended));
});

test('draft extracts explicit models and quantities, not similar suffixes or unconfirmed IMU models', () => {
  const draft = draftFromPlan('Arduino Uno R3 1개, HC-SR04 2개와 IMU 센서가 필요합니다. Adafruit 2472는 제외합니다.');
  assert.deepEqual(draft.map(({ spec, quantity }) => [spec, quantity]), [['A000066', '1'], ['HC-SR04', '2'], ['', '']]);
  assert.equal(draftFromPlan('HC-SR04P 1개')[0]?.spec, undefined);
  assert.equal(draftFromPlan('A000066\n2개 부품 추가')[0].quantity, '');
  assert.equal(draftFromPlan('HC-SR04 2~3개')[0].quantity, '');
  assert.equal(draftFromPlan('HC-SR04 2개\nHC-SR04 3개')[0].quantity, '');
  assert.ok(draftFromPlan('장애물을 피하는 로봇카를 만들어요.', ['제어']).some((part) => part.role === 'controller'));
});

test('reads a plan parts table and retains unregistered parts without inventing prices', () => {
  const draft = draftFromPlan('계획\n| 부품명 | 모델명 | 수량 |\n|---|---|---|\n| 제어 보드 | A000005 | 1 |\n| 케이블 | ABC-17 | 2개 |\n| IMU | 미정 | 확인 필요 |');
  assert.deepEqual(draft.map(({ spec, quantity }) => [spec, quantity]), [['A000005', '1'], ['ABC-17', '2'], ['', '']]);
  assert.deepEqual(draft[1].links, []);
  assert.match(exportBom(draft), /"케이블","ABC-17","2"/);
  assert.match(exportBom(draft), /모델 · 수량/);
});

test('recommends concrete models with direct offers without replacing the draft', () => {
  const parts = draftFromPlan('제어 보드 1개, 초음파 거리 센서 2개, IMU 센서 1개로 실내 시제품을 만들어요.');
  assert.deepEqual(parts.map((part) => [part.spec, part.suggestion?.model, part.quantity]), [['', 'A000066', '1'], ['', 'HC-SR04', '2'], ['', 'GY-521', '1']]);
  const imu = parts.find((part) => part.role === 'imu');
  const offers = rankLinks(imu.links, imu.quantity);
  assert.ok(offers.every((offer) => offer.suggestedModel && offer.kind === 'catalog'));
  assert.match(offers[0].url, /^https:\/\/eduino\.kr\/product\//);
  assert.equal(offers[0].price, 3500);
  assert.equal(offers.find((offer) => offer.vendor === 'dadu').recommended, undefined);
  assert.match(exportParts(parts), /추천 모델 · 미적용/);
  assert.doesNotMatch(exportBom(parts), /GY-521/);
});

test('abstains when plan constraints conflict and preserves exact seller SKU', () => {
  for (const plan of ['ESP32 제어 보드가 필요해요.', '거리 센서는 ToF 센서를 사용해요.', '9축 IMU 센서와 지자기 측정이 필요해요.', '바퀴 구동용 모터 2개가 필요해요.']) {
    const draft = draftFromPlan(plan);
    assert.ok(draft.length > 0);
    assert.ok(draft.every((part) => !part.suggestion && !part.links.length));
  }
  assert.equal(draftPart({ name: 'IMU', spec: 'ICM-42688-P' }).suggestion, null);
  const [exact] = draftFromPlan('SZH-EK004 2개를 사용해요.');
  assert.equal(exact.spec, 'SZH-EK004');
  assert.deepEqual(exact.links.map((link) => link.vendor), ['device']);
});

test('finds several IMUs and exports a BOM without repeating a part by seller', () => {
  const entries = findCatalog('imu');
  assert.equal(entries.length, 4);
  const part = fromCatalog(entries.find((item) => item.model === 'Adafruit 2472'), '2');
  assert.equal(part.links.filter(({ price }) => price != null).length, 2);
  assert.ok(part.links.some(({ store }) => store === 'DigiKey Korea'));
  assert.equal(exportBom([part]).split('\r\n').length, 2);
  assert.match(exportBom([draftPart({ name: '=danger' })]), /'=danger/);
});
