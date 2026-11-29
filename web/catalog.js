// 공개 상품 페이지에서 확인한 스냅샷. 알 수 없는 항목은 비워 두고 자동 갱신으로 표시하지 않아요.
export const vendors = {
  device: { store: '디바이스마트', home: 'https://www.devicemart.co.kr/', domestic: true, status: '상품 가격 비교' },
  ele: { store: '엘레파츠', home: 'https://eleparts.co.kr/', domestic: true, status: '상품 가격 비교' },
  ic: { store: '아이씨뱅큐', home: 'https://www.icbanq.com/', domestic: true, status: '확인된 상품은 견적 문의' },
  digi: { store: 'DigiKey Korea', home: 'https://www.digikey.kr/', status: '상품 가격 비교' },
  element: { store: 'element14 Korea', home: 'https://kr.element14.com/', status: '상품 가격 비교' },
  mouser: { store: 'Mouser Korea', home: 'https://www.mouser.kr/', status: '판매처 안내 · 가격 자동 조회 미연결' },
};

const checked = '2026-11-29';
const device = { vendor: 'device', prep: '평균 준비 1~2일', delivery: '발송 후 택배 평균 1~3영업일', days: 5, shipping: '기본 2,700원 · 부가세 포함 66,000원 이상 무료 (지역 추가 요금 별도)' }; // 배송 비교에는 준비와 택배 안내의 상한을 더한 참고값을 사용해요.
const catalog = [
  {
    model: 'A000066', aliases: ['A000066', 'Arduino Uno R3', 'Arduino Uno Rev3', '아두이노 우노 R3', '1050-1024-ND'],
    title: 'Arduino Uno R3 정품',
    offers: [
      { ...device, url: 'https://www.devicemart.co.kr/goods/view?no=34404', price: 29000, taxIncluded: 31900 },
      { vendor: 'ele', url: 'https://eleparts.co.kr/goods/view?no=436488', price: 37900, prep: '평균 24시간 이내 발송', delivery: '발송 후 택배 평균 2~3일', days: 4, shipping: '기본 3,000원 · 공급가 60,000원 이상 무료 (지역 추가 요금 별도)' },
      { vendor: 'ic', url: 'https://www.icbanq.com/P012835362', quote: true },
      { vendor: 'digi', url: 'https://www.digikey.kr/ko/products/detail/arduino/A000066/2784006', price: 38894, stock: 1585, lead: '제조사 표준 18주' },
      { vendor: 'element', url: 'https://kr.element14.com/arduino/a000066/arduino-uno-evaluation-board/dp/2075382', price: 38451, stock: 1641, days: 4, delivery: '영국 재고 3~4영업일 이내 배송 안내', lead: '제조사 표준 4주' },
    ],
  },
  {
    model: 'HC-SR04', aliases: ['HC-SR04', 'SZH-EK004', '초음파 거리 센서 HC-SR04'],
    title: 'HC-SR04 초음파 거리 센서 (OEM)',
    offers: [{ ...device, url: 'https://www.devicemart.co.kr/goods/view?no=1076851', price: 1100, taxIncluded: 1210 }],
  },
];

const modelKey = (value) => value.normalize('NFKC').trim().toLowerCase().replace(/[\s()-]/g, '');
const models = new Map(catalog.flatMap((entry) => entry.aliases.map((alias) => [modelKey(alias), entry])));

export function catalogLinks(name, spec) {
  // 규격이 있으면 그 값만 사용해 호환품이나 다른 버전으로 잘못 연결하지 않아요.
  const entry = models.get(modelKey(spec || name));
  if (!entry) return [];
  return entry.offers.map((offer) => ({ ...offer, ...vendors[offer.vendor], kind: 'catalog', checked, model: entry.model, title: entry.title }));
}

const weight = { high: 4, normal: 2, low: 1 };

export function rankLinks(links, quantity, pricePriority = 'normal', deliveryPriority = 'normal') {
  const qty = /^\d+$/.test(quantity) ? Number(quantity) : 1;
  const priced = links.filter((link) => link.kind === 'catalog' && link.price != null);
  const eligible = priced.filter((link) => link.stock == null || link.stock >= qty);
  const costs = eligible.map(({ price }) => price);
  const times = eligible.flatMap(({ days }) => days == null ? [] : [days]);
  const relative = (value, values) => value == null ? 1.15 : (value - Math.min(...values)) / (Math.max(...values) || 1);
  const priceWeight = weight[pricePriority] ?? weight.normal;
  const deliveryWeight = times.length ? weight[deliveryPriority] ?? weight.normal : 0;
  const score = (link) => priceWeight * relative(link.price, costs) + deliveryWeight * relative(link.days, times);
  const balanced = pricePriority === 'normal' && deliveryPriority === 'normal';
  eligible.sort((a, b) => (balanced ? Number(Boolean(b.domestic)) - Number(Boolean(a.domestic)) : 0)
    || score(a) - score(b) || a.price - b.price);
  const ranked = new Set(eligible);
  return [...eligible.map((link, i) => ({ ...link, recommended: i === 0 })), ...links.filter((link) => !ranked.has(link))];
}
