// 공개 상품 페이지에서 확인한 스냅샷. 알 수 없는 항목은 비워 두고 자동 갱신으로 표시하지 않아요.
export const vendors = {
  device: { store: '디바이스마트', home: 'https://www.devicemart.co.kr/', domestic: true, status: '상품 가격 비교' },
  ele: { store: '엘레파츠', home: 'https://eleparts.co.kr/', domestic: true, status: '상품 가격 비교' },
  ic: { store: '아이씨뱅큐', home: 'https://www.icbanq.com/', domestic: true, status: '확인된 상품은 견적 문의' },
  digi: { store: 'DigiKey Korea', home: 'https://www.digikey.kr/', status: '상품 가격 비교' },
  element: { store: 'element14 Korea', home: 'https://kr.element14.com/', status: '상품 가격 비교' },
  mouser: { store: 'Mouser Korea', home: 'https://www.mouser.kr/', status: '판매처 안내 · 가격 자동 조회 미연결' },
  vctec: { store: '가치창조기술', home: 'https://vctec.co.kr/', domestic: true, status: '상품 가격 비교' },
  edu: { store: '에듀이노', home: 'https://eduino.kr/', domestic: true, status: '상품 가격 비교' },
  dadu: { store: '다두이노', home: 'https://daduino.co.kr/', domestic: true, status: '상품 가격 비교' },
  mecha: { store: '메카솔루션', home: 'https://www.mechasolution.com/', domestic: true, status: '상품 가격 비교' },
  es: { store: '일렉솔루션', home: 'https://www.elecsolution.co.kr/', domestic: true, status: '상품 가격 비교' },
  motorbay: { store: '모터베이', home: 'https://www.motorbay.co.kr/', domestic: true, status: '상품 가격 비교' },
};

const checked = '2026-11-29';
const device = { vendor: 'device', prep: '평균 준비 1~2일', delivery: '발송 후 택배 평균 1~3영업일', days: 5, shipping: '기본 2,700원 · 부가세 포함 66,000원 이상 무료 (지역 추가 요금 별도)' }; // 배송 비교에는 준비와 택배 안내의 상한을 더한 참고값을 사용해요.
const ele = { vendor: 'ele', prep: '평균 24시간 이내 발송', delivery: '발송 후 택배 평균 2~3일', days: 4, shipping: '기본 3,000원 · 공급가 60,000원 이상 무료 (지역 추가 요금 별도)' };
const overseasDevice = { ...device, domestic: false, prep: '해외 상품 · 평균 준비 2주', days: undefined };
const edu = { vendor: 'edu', delivery: '판매처 안내 1~2일', days: 2, shipping: '기본 3,000원 · 결제 시 확인', tax: 'unknown', beginner: true };
const dadu = { vendor: 'dadu', delivery: '판매처 안내 2~3일', days: 3, shipping: '기본 3,000원 · 100,000원 이상 무료 (지역 추가 요금 별도)', tax: 'unknown' };
export const catalog = [
  {
    model: 'A000066', aliases: ['A000066', 'Arduino Uno R3', 'Arduino Uno Rev3', '아두이노 우노 R3', '1050-1024-ND'],
    title: 'Arduino Uno R3 정품', role: 'controller', category: '제어',
    offers: [
      { ...edu, url: 'https://eduino.kr/product/arduino-uno-r3-dip-정품-아두이노-우노-dip-보드/925/', price: 31900, note: '정품 모델 번호와 제조사 자료 제공' },
      { ...device, url: 'https://www.devicemart.co.kr/goods/view?no=34404', price: 29000, taxIncluded: 31900 },
      { ...ele, url: 'https://eleparts.co.kr/goods/view?no=436488', price: 37900 },
      { vendor: 'mecha', url: 'https://www.mechasolution.com/goods/goods_view.php?goodsNo=194', price: 36000, tax: 'included', stock: 0, note: 'USB 케이블 별도' },
      { vendor: 'ic', url: 'https://www.icbanq.com/P012835362', quote: true },
      { vendor: 'digi', url: 'https://www.digikey.kr/ko/products/detail/arduino/A000066/2784006', price: 38894, stock: 1585, lead: '제조사 표준 18주' },
      { vendor: 'element', url: 'https://kr.element14.com/arduino/a000066/arduino-uno-evaluation-board/dp/2075382', price: 38451, stock: 1641, days: 4, delivery: '영국 재고 3~4영업일 이내 배송 안내', lead: '제조사 표준 4주' },
    ],
  },
  {
    model: 'HC-SR04', aliases: ['HC-SR04', 'SZH-EK004', '초음파 거리 센서 HC-SR04'],
    title: 'HC-SR04 초음파 거리 센서 (OEM)', role: 'distance', category: '거리 센서',
    offers: [
      { ...edu, url: 'https://eduino.kr/product/아두이노-초음파센서-hc-sr04-arduino-ultrasonic/39/', price: 1100, note: '예제 코드 제공' },
      { ...device, url: 'https://www.devicemart.co.kr/goods/view?no=1076851', price: 1100, taxIncluded: 1210, sku: 'SZH-EK004' },
      { ...dadu, url: 'https://daduino.co.kr/product/detail.html?product_no=2464', price: 1200 },
      { vendor: 'es', url: 'https://www.elecsolution.co.kr/product/detail.html?product_no=19608', price: 1300, tax: 'unknown', delivery: '판매처 안내 3~7일', days: 7, shipping: '기본 3,000원 · 60,000원 이상 무료 (지역 추가 요금 별도)' },
      { vendor: 'motorbay', url: 'https://www.motorbay.co.kr/goods/goods_view.php?goodsNo=1000001237', price: 3000, tax: 'unknown', stock: 800, shipping: '상품 상단 3,500원 · 하단 공통 안내와 달라 결제 전 확인' },
      { vendor: 'mecha', url: 'https://www.mechasolution.com/goods/goods_view.php?goodsNo=119', price: 1200, tax: 'included', stock: 0 },
      { vendor: 'vctec', url: 'https://vctec.co.kr/product/detail.html?product_no=1583', price: 19000, delivery: '판매처 공통 안내 1~10일', days: 10, shipping: '100,000원 미만 기본 3,500원 (지역 추가 요금 별도)' },
    ],
  },
  {
    model: 'GY-521', aliases: ['GY-521', 'MPU-6050 GY-521', 'SZH-EK007'],
    title: 'GY-521 MPU-6050 6축 IMU 모듈', role: 'imu', category: 'IMU',
    offers: [
      { ...edu, url: 'https://eduino.kr/product/아두이노-기울기센서6축-가속도자이로-mpu-6050-mpu6050/54/', price: 3500, note: '라이브러리 설치법과 예제 제공 · 핀 헤더 장착 여부 확인' },
      { ...device, url: 'https://www.devicemart.co.kr/goods/view?no=1247052', prep: '평균 준비 2~3일', days: 6, price: 4500, taxIncluded: 4950, sku: 'SZH-EK007' },
      { ...ele, url: 'https://eleparts.co.kr/goods/view?no=3217898', price: 4900, taxIncluded: 5390 },
      { ...dadu, url: 'https://daduino.co.kr/product/detail.html?product_no=712', price: 6400, substitute: true, note: '판매처 안내: 재고에 따라 동일 사양 대체품이 올 수 있어요.' },
      { vendor: 'mecha', url: 'https://www.mechasolution.com/goods/goods_view.php?goodsNo=6', price: 2500, tax: 'included', stock: 6, note: '핀 헤더 납땜 필요' },
      { vendor: 'ic', url: 'https://www.icbanq.com/P008113488', quote: true, sku: 'SZH-EK007' },
    ],
  },
  {
    model: 'Adafruit 2472', aliases: ['Adafruit 2472', 'ADA-2472', '1528-1426-ND'],
    title: 'Adafruit BNO055 9축 IMU 보드', role: 'imu', category: 'IMU',
    offers: [
      { ...overseasDevice, url: 'https://www.devicemart.co.kr/goods/view?no=1271885', price: 63500, taxIncluded: 69850 },
      { vendor: 'digi', url: 'https://www.digikey.kr/ko/products/detail/adafruit-industries-llc/2472/5699182', price: 48706, stock: 1414, lead: '제조사 표준 4주' },
    ],
  },
  {
    model: 'Adafruit 4517', aliases: ['Adafruit 4517', 'ADA-4517', '1528-4517-ND'],
    title: 'Adafruit LSM6DSOX + LIS3MDL 9축 IMU 보드', role: 'imu', category: 'IMU',
    offers: [
      { ...overseasDevice, url: 'https://www.devicemart.co.kr/goods/view?no=15547012', price: 36200, taxIncluded: 39820 },
      { vendor: 'digi', url: 'https://www.digikey.kr/ko/products/detail/adafruit-industries-llc/4517/11684812', price: 27802, stock: 261, lead: '제조사 표준 18주' },
    ],
  },
  {
    model: 'Adafruit 4438', aliases: ['Adafruit 4438', 'ADA-4438', 'P0000YEV'],
    title: 'Adafruit LSM6DSOX 6축 IMU 보드', role: 'imu', category: 'IMU',
    offers: [{ vendor: 'vctec', url: 'https://vctec.co.kr/product/detail.html?product_no=16349', price: 22900, delivery: '판매처 공통 안내: 1~10일', shipping: '기본 3,500원 · 구매 총액 100,000원 미만 택배 기준 (지역 추가 요금 별도)' }],
  },
  {
    model: 'A000005', aliases: ['A000005', 'Arduino Nano v3.0', '1050-1001-ND'],
    title: 'Arduino Nano 정품', role: 'controller', category: '제어',
    offers: [
      { ...device, url: 'https://www.devicemart.co.kr/goods/view?no=34411', price: 34000, taxIncluded: 37400 },
      { ...ele, url: 'https://eleparts.co.kr/goods/view?no=2688495', price: 33500 },
      { vendor: 'digi', url: 'https://www.digikey.kr/ko/products/detail/arduino/A000005/2638989', price: 35816, stock: 1722, lead: '제조사 표준 22주' },
      { vendor: 'element', url: 'https://kr.element14.com/arduino/a000005/arduino-nano-evaluation-board/dp/1848691', price: 35805, availability: '재고 있음 · 수량 미확인' },
    ],
  },
  {
    model: 'SMG SG-90', aliases: ['SMG SG-90', 'SMG SG90'],
    title: 'SMG SG-90 9g 서보모터 (호환품)', role: 'motor', category: '구동',
    offers: [{ ...device, url: 'https://www.devicemart.co.kr/goods/view?no=1128421', price: 1900, taxIncluded: 2090 }],
  },
  {
    model: 'DRI0044', aliases: ['DRI0044'],
    title: 'DFRobot TB6612FNG 모터 드라이버', role: 'driver', category: '구동',
    offers: [{ ...device, url: 'https://www.devicemart.co.kr/goods/view?no=1378221', price: 7300, taxIncluded: 8030, prep: '평균 준비 1주', days: undefined, note: '판매처 안내: 주문 후 취소·반품 불가' }],
  },
];

const modelKey = (value) => value.normalize('NFKC').trim().toLowerCase().replace(/[\s()-]/g, '');
const models = new Map(catalog.flatMap((entry) => entry.aliases.map((alias) => [modelKey(alias), entry])));

export function catalogLinks(name, spec) {
  // 규격이 있으면 그 값만 사용해 호환품이나 다른 버전으로 잘못 연결하지 않아요.
  const entry = models.get(modelKey(spec || name));
  if (!entry) return [];
  const requested = modelKey(spec || name);
  const exactSku = entry.offers.find(({ sku }) => sku && modelKey(sku) === requested)?.sku;
  return entry.offers.filter(({ sku }) => !exactSku || sku === exactSku)
    .map((offer) => ({ ...vendors[offer.vendor], ...offer, kind: 'catalog', checked, model: exactSku || entry.model, title: entry.title }));
}

const weight = { high: 4, normal: 2, low: 1 };

export function rankLinks(links, quantity, pricePriority = 'normal', deliveryPriority = 'normal') {
  const qty = /^\d+$/.test(quantity) ? Number(quantity) : 1;
  const priced = links.filter((link) => link.kind === 'catalog' && link.price != null);
  const eligible = priced.filter((link) => !link.quote && !link.substitute && (link.stock == null || link.stock >= qty));
  const cost = ({ price, taxIncluded }) => taxIncluded ?? price;
  const costs = eligible.map(cost);
  const times = eligible.flatMap(({ days }) => days == null ? [] : [days]);
  const relative = (value, values) => value == null ? 1.15 : (value - Math.min(...values)) / (Math.max(...values) || 1);
  const priceWeight = weight[pricePriority] ?? weight.normal;
  const deliveryWeight = times.length ? weight[deliveryPriority] ?? weight.normal : 0;
  const score = (link) => priceWeight * relative(cost(link), costs) + deliveryWeight * relative(link.days, times);
  const balanced = pricePriority === 'normal' && deliveryPriority === 'normal';
  eligible.sort((a, b) => (balanced ? Number(Boolean(b.domestic)) - Number(Boolean(a.domestic))
    || Number(Boolean(b.beginner)) - Number(Boolean(a.beginner)) : 0) || score(a) - score(b) || cost(a) - cost(b));
  const ranked = new Set(eligible);
  return [...eligible.map((link, i) => ({ ...link, recommended: i === 0 })), ...links.filter((link) => !ranked.has(link))];
}
