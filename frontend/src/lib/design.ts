export type PartKind = 'board' | 'module' | 'battery' | 'motor' | 'printed' | '';
export type Part = { id: string; name: string; quantity: number; category: string; spec: string; query: string; sources?: { title: string; url: string }[]; role?: string; kind?: PartKind; aiProposed?: boolean; unlisted?: boolean; noPurchase?: boolean; why?: string };
export type Primitive = { partId: string; shape: 'box' | 'cylinder' | 'sphere' | 'wheel'; size: [number, number, number]; position: [number, number, number]; rotation?: [number, number, number]; color: string };
export type Connection = { from: string; fromPin: string; to: string; toPin: string; kind: 'power' | 'ground' | 'signal'; note: string };
export type Design = { title: string; summary: string; dimensions: string; difficulty: string; assumptions: string[]; parts: Part[]; primitives: Primitive[]; connections: Connection[]; steps: { title: string; detail: string }[]; warnings: string[]; ai?: AiReport };
/** 이번 설계에서 AI 가 실제로 쓰였는지 (site/adapter.py ai_report). 옛 설계·예시에는 없다. */
export type AiReport = { used: boolean; reason: string | null; reason_code?: string | null; failed: string[] };
export type Project = { id: string; prompt: string; design: Design; created_at: string };

export const sample: Design = {
  title: '화성 탐사 로버',
  summary: '낯선 지형을 탐험하는 작은 로버예요. 6개의 바퀴와 센서 마스트를 갖춘 지상 실험용 구조로 아이디어를 구체화했어요.',
  dimensions: '320 × 260 × 235 mm · 예시', difficulty: '중급 · 예시',
  assumptions: ['지상에서 주행하는 교육용 모형이에요.', '치수와 장착 위치는 개념을 설명하는 예시예요.', '카메라와 자율 주행 기능은 후속 설계가 필요해요.'],
  parts: [
    { id: 'chassis', name: '로버 섀시', quantity: 1, category: '구조', spec: '예시: 220 × 160 mm 상판, 맞춤 제작', query: 'robot rover chassis plate' },
    { id: 'wheels', name: '오프로드 휠', quantity: 6, category: '구조', spec: '예시: 지름 64 mm, 축·허브 규격 확인 필요', query: 'robot wheel 65mm 3mm D shaft' },
    { id: 'motors', name: '마이크로 메탈 기어모터', quantity: 6, category: '구동', spec: 'Pololu 제품군 참고 · 감속비·토크·전류 선정 필요', query: 'Pololu 6V LP micro metal gearmotor 100 1', sources: [{ title: 'Pololu 공식 모터 제품군', url: 'https://www.pololu.com/category/60/micro-metal-gearmotors' }] },
    { id: 'controller', kind: 'board', name: '마이크로컨트롤러 보드', quantity: 1, category: '제어', spec: '예시: I²C 지원 보드, 드라이버와 호환 검증 필요', query: 'Arduino Uno R3 official' },
    { id: 'driver', kind: 'module', name: '4채널 모터 실드', quantity: 2, category: '제어', spec: 'Adafruit #1438 · 6개 모터 독립 제어 시 2장 후보. 주소·전류 확인 필요', query: 'Adafruit motor shield 1438', sources: [{ title: 'Adafruit 공식 상품 #1438', url: 'https://www.adafruit.com/product/1438' }] },
    { id: 'sensor', name: '거리 센서와 마스트', quantity: 1, category: '센서', spec: '예시: 전방 장애물 감지, 센서 모델 미선정', query: 'robot time of flight distance sensor breakout' },
    { id: 'power', kind: 'battery', name: '전원·보호 회로', quantity: 1, category: '전원', spec: '예시: 정전압 전원, 퓨즈·스위치·배선 전류 설계 필요', query: 'robot regulated power supply fuse switch' },
    { id: 'mounts', name: '브래킷·배선·체결 부품', quantity: 1, category: '구조', spec: '예시: 1세트, 모터 브래킷·허브·스페이서 포함', query: 'robot motor bracket 3mm shaft hub standoff' },
  ],
  primitives: [
    { partId: 'chassis', shape: 'box', size: [220, 26, 160], position: [0, 92, 0], color: '#e2e5df' },
    { partId: 'chassis', shape: 'box', size: [194, 9, 142], position: [0, 111, 0], color: '#b8c2bf' },
    { partId: 'power', shape: 'box', size: [85, 30, 77], position: [53, 132, 0], color: '#d8a86c' },
    { partId: 'controller', shape: 'box', size: [65, 9, 50], position: [-47, 125, 8], color: '#3b7270' },
    { partId: 'controller', shape: 'box', size: [20, 5, 22], position: [-47, 133, 8], color: '#3b4350' },
    { partId: 'driver', shape: 'box', size: [55, 8, 46], position: [-45, 146, 8], color: '#4f8e84' },
    { partId: 'driver', shape: 'box', size: [55, 8, 46], position: [-45, 163, 8], color: '#4f8e84' },
    { partId: 'sensor', shape: 'cylinder', size: [6, 91, 6], position: [-72, 161, -46], color: '#8b979e' },
    { partId: 'sensor', shape: 'box', size: [45, 27, 24], position: [-72, 218, -46], color: '#d9dedc' },
    { partId: 'sensor', shape: 'cylinder', size: [8, 7, 8], position: [-72, 218, -61], rotation: [Math.PI / 2, 0, 0], color: '#263a4a' },
    ...[-1, 1].flatMap(side => [-95, 0, 95].flatMap((x): Primitive[] => [
      { partId: 'wheels', shape: 'wheel', size: [32, 28, 32], position: [x, 39, side * 116], rotation: [Math.PI / 2, 0, 0], color: '#39414b' },
      { partId: 'motors', shape: 'cylinder', size: [10, 35, 10], position: [x, 39, side * 83], rotation: [Math.PI / 2, 0, 0], color: '#a5aab0' },
      { partId: 'mounts', shape: 'box', size: [12, 62, 10], position: [x, 67, side * 82], rotation: [0, 0, x > 0 ? -0.35 : 0.35], color: '#b0b9be' },
    ])),
    ...[-1, 1].map((s): Primitive => ({ partId: 'mounts', shape: 'box', size: [205, 10, 12], position: [0, 72, s * 87], color: '#a4aeb4' })),
  ],
  connections: [
    { from: 'controller', fromPin: 'SDA / SCL', to: 'driver', toPin: 'SDA / SCL', kind: 'signal', note: 'I²C 신호 흐름 예시. 실드 2장의 주소를 다르게 설정해야 해요.' },
    { from: 'power', fromPin: '정전압 출력', to: 'driver', toPin: '모터 전원', kind: 'power', note: '극성·전압·총 전류·보호 회로를 먼저 선정해야 해요. 연결 확정도가 아니에요.' },
    { from: 'driver', fromPin: '모터 출력 6채널', to: 'motors', toPin: '모터 단자', kind: 'signal', note: '모터마다 독립 채널을 사용해요. 최대 구속 전류와 채널 허용 전류를 비교해야 해요.' },
    { from: 'controller', fromPin: 'GND', to: 'driver', toPin: 'GND', kind: 'ground', note: '비절연 구성의 공통 접지 개념이에요. 전원 회로 확정 후 검토하세요.' },
  ],
  steps: [
    { title: '주행 조건 정하기', detail: '총중량, 바닥 재질, 경사, 목표 속도를 정해요. 이 값으로 모터 토크·감속비·전류를 선정해요.' },
    { title: '기구 간섭 검토하기', detail: '실제 부품 도면을 받아 축, 허브, 구멍 간격을 검토해요. 표시된 모델에는 조립 공차와 체결 구멍이 없어요.' },
    { title: '전원과 제어 설계하기', detail: '모터 구속 전류 기준으로 드라이버와 전원 용량을 검토하고 퓨즈·배선 굵기를 선정해요.' },
    { title: '한 채널부터 검증하기', detail: '검토된 배선도로 전류 제한 전원에서 모터 1개를 먼저 시험해요. 바퀴를 바닥에서 띄운 상태에서 확인해요.' },
  ],
  warnings: ['실제 화성 환경에서 사용할 수 있는 설계가 아니에요.', '3D 모델은 외형 배치용이에요. 출력·가공용 완성 도면이 아니에요.', '구매 전 전압·구속 전류·축 규격·논리 전압을 확인해 주세요. 배선은 모델별 데이터시트 검토 후 확정해야 해요.'],
};

export type PinLink = { pin: string; otherId: string; otherName: string; otherPin: string; kind: Connection['kind']; note: string };
/** 이 부품의 어느 핀을 어디에 연결하는지 (배선 연결에서 이 부품 쪽 핀만 모음). */
export function pinsFor(design: Design, id: string): PinLink[] {
  const name = (pid: string) => design.parts.find(p => p.id === pid)?.name ?? pid;
  return design.connections.flatMap((c): PinLink[] =>
    c.from === id ? [{ pin: c.fromPin, otherId: c.to, otherName: name(c.to), otherPin: c.toPin, kind: c.kind, note: c.note }]
      : c.to === id ? [{ pin: c.toPin, otherId: c.from, otherName: name(c.from), otherPin: c.fromPin, kind: c.kind, note: c.note }] : []);
}
export const kindLabel: Record<string, string> = { board: '제어 보드 (두뇌)', module: '모듈', battery: '전원', motor: '모터', printed: '3D 출력 부품' };
