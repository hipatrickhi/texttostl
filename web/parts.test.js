import { test } from 'node:test';
import assert from 'node:assert/strict';
import { decodeFile, filterParts, exportParts, parseParts, sample } from './parts.js';
import { rankLinks, vendors } from './catalog.js';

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
  assert.equal(Object.keys(vendors).length, 6);
  assert.equal(parts[0].links.filter((link) => link.kind === 'catalog').length, 5);
  assert.equal(parts[0].links.find((link) => link.vendor === 'ic').price, undefined);
  assert.equal(parts[1].links.some((link) => link.kind === 'catalog'), false);
  assert.equal(parts[2].links.some((link) => link.kind === 'catalog'), false);
  assert.equal(parts[3].links[0].price, 1100);
  assert.match(exportParts(parts), /"A000066","29000","31900"/);
});

test('ranks by priorities and never recommends quote-only, search, or insufficient stock', () => {
  const offers = parseParts(sample).parts[0].links;
  const best = (...priorities) => rankLinks(offers, '1', ...priorities).find((link) => link.recommended).vendor;
  assert.equal(best('normal', 'normal'), 'device');
  assert.equal(best('high', 'low'), 'device');
  assert.equal(best('low', 'high'), 'ele');
  const ineligible = offers.filter((link) => !['ele', 'device'].includes(link.vendor));
  assert.ok(rankLinks(ineligible, '2000', 'low', 'high').every((link) => !link.recommended));
});
