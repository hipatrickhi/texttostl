# 작업 분담 — 하드웨어 과제연구 AI 코파일럿

설계서: `하드웨어 과제연구 AI 코파일럿 — 제품·엔진 상세 설계서.pdf`

> PDF에는 공통 설계(엔진 표, 그래프 스키마, 에이전트 규칙, 엔진 사이의 계약)만 들어 있습니다.
> '엔진 ① 설계', '엔진 ② 형상·제작', '엔진 ③ 연구·안전', '구현 순서', '부록: 시험 사례' 탭은 내보내면서 빠졌습니다.
> 엔진별 세부 동작은 각 담당이 정하고, 정한 내용은 자기 엔진 파일 맨 위 설명(docstring)에 적어 주세요.

## 1. 누가 무엇을 맡나

| 담당 | 엔진 | 만들 파일 | 상태 |
|---|---|---|---|
| Claude | E0 오케스트레이터 | `hwcopilot/engines/e0_orchestrator.py` | ✅ 완료 |
| Claude | E1 요구사항 | `hwcopilot/engines/e1_requirements.py` | ✅ 완료 |
| Claude | E2 시스템 구성 | `hwcopilot/engines/e2_architecture.py` | ✅ 완료 |
| 공통 (Claude가 기반 작성) | 프로젝트 그래프, 뷰 | `hwcopilot/graph/` | ✅ 완료 |
| **팀원 A** | E3 부품 추천 | `hwcopilot/engines/e3_parts.py` | ✅ 1차 (Claude) — 남은 일: 카탈로그 확장, 사이징 계수 검증 |
| **팀원 A** | E4 카탈로그·구매 | `hwcopilot/engines/e4_catalog.py`, `hwcopilot/data/catalog/` | ✅ 1차 (Claude) — 남은 일: 견본 사양·가격을 데이터시트·실제 링크로 확인 |
| **팀원 B** | E5 배선 | `hwcopilot/engines/e5_wiring.py` | ✅ 1차 (Claude) — 남은 일: 보드·모듈 핀 표 실물 확인, 보드 추가 |
| **본인** | E6 Text-to-CAD | `hwcopilot/engines/e6_cad.py` | ✅ 1차 (템플릿 7종·커널 3종 `services/cad.py`, builtin 해석 커널 + build123d STEP·STL·3MF, 점 탐침·수정 루프, 원칙 9 구매 판정) — 남은 일: 판금 전개, 스냅핏, 실제 부품으로 출력 검증 |
| **본인** | E7 배치·물리 검사 | `hwcopilot/engines/e7_layout.py` | ✅ 1차 (조립 트리·간섭·커넥터 여유 `services/layout.py`, 질량·전도·토크·추력·부력·관절 `services/physics.py`) — 남은 일: 로봇팔·드론 실제 기구 배치 (지금은 근사) |
| **본인** | E8 제작 경로 | `hwcopilot/engines/e8_manufacturing.py` | ✅ 1차 (공정 판정·공정별 검사 `services/mfg.py`, 규칙표 `data/mfg/`, DXF·도면, 업체·메이크올 안내) — 남은 일: 슬라이서 실측, DWG 변환, 판금 |
| **본인** | E9 조립 지침 | `hwcopilot/engines/e9_assembly.py` | ✅ 1차 (단계 DAG·그림·직렬 로그 판정 `services/steps.py`, 템플릿 `data/assembly/steps.json`, CLI `step`) — 남은 일: 사진 판독(보조), 단계 그림 3D 선화 |
| **본인** | E10 펌웨어·AI 모델 | `hwcopilot/engines/e10_firmware.py` | ✅ 1차 (Claude) — 전체 테스트 218 통과·3 건너뜀 (2026-11-29). 실제 컴파일은 arduino-cli/pio 가 없는 PC 에서 '검사 못 함' |
| **본인** | E11 한계·오차 분석 | `hwcopilot/engines/e11_analysis.py` | ✅ 완료 (GUM 불확도 전파·판정 규칙·보완 실험 계획 `services/uncertainty.py`, 도구·센서 표 `data/research/uncertainty.json`) |
| **본인** | E12 연구 문서화 | `hwcopilot/engines/e12_docs.py` | ✅ 완료 (연구일지·AI 사용 내역서·보고서 골격·체크리스트·재현 패키지 `services/docs.py`, 본문은 쓰지 않음) |
| **본인** | E13 검증·출처 계층 | `hwcopilot/engines/e13_verify.py` | ✅ 완료 (Evidence 검사, 추정 전파, AI용 반려 사유, update/remove 되돌리기) |
| **본인** | E14 안전·규정 | `hwcopilot/engines/e14_safety.py` | ✅ 완료 (위험 규칙표 `data/safety/hazards.json`, 220 V 차단 규칙, 보호자·지도교사 확인, 단계 잠금 `services/safety.py`) |

파일 이름은 위 표 그대로 만들어 주세요. E0가 이름으로 엔진을 찾습니다. 파일 끝에 `ENGINE = <엔진 클래스>`를 두면 자동으로 연결되고, 파일이 없으면 그 단계는 "미구현"으로 표시됩니다.

## 2. 꼭 지킬 규칙 (설계서 원칙)

1. **그래프는 패치로만 고친다.** `self.new_patch()`로 패치를 만들고 `self.propose(patch)`로 제출합니다. 그래프를 직접 고치면 안 됩니다.
2. **자기 소유 노드만 쓴다.** 소유 표는 `hwcopilot/graph/schema.py`의 `NODE_TYPES`에 있습니다. 다른 엔진이 고쳐야 할 문제는 `self.change_request("E5", [노드ID], "이유")`로 남깁니다.
3. **엔진끼리 서로 import 해서 부르지 않는다.** 필요한 정보는 `self.read_view()`나 `self.graph`에서 읽습니다. 공용 계산기와 규칙은 `hwcopilot/services/`에 둡니다.
4. **계산은 코드로 한다.** 계산 결과를 패치에 쓸 때는 `patch.calcs`에 `{"fn", "inputs", "output"}`을 적습니다. 계산기는 `register_calc("calc.이름", 함수)`로 등록해 두면 검증 관문이 다시 계산해 확인합니다.
5. **숫자에는 출처를 붙인다.** 데이터시트 값은 `Evidence` 노드(문서, 쪽, 조건)로 연결합니다. 출처가 없는 사양 숫자는 관문이 자동으로 "추정"(`ai_estimate`)으로 바꿉니다.
6. **사용자가 정한 값(`locked_fields`)은 바꾸지 않는다.** 바꿔야 하면 `OpenQuestion`으로 사용자에게 묻습니다.
7. **한 번 실행에 도구 호출은 12회까지.** 서비스 호출은 `self.tool("이름", 함수, ...)`로 감싸야 호출 수가 세집니다.
8. **분야 지식은 데이터로 둔다.** 분야별 수치와 규칙은 `hwcopilot/data/` 아래 JSON에 두고 코드에 박아 넣지 않습니다.
9. **AI는 선택이다.** AI 없이도 규칙 기반으로 돌아가야 합니다. AI는 `self.llm.json(...)`으로만 부르고, AI가 만든 값은 `ai=True` 패치로 제출합니다.

엔진 하나의 기본 틀:

```python
from .base import Engine, RunResult, Task

class WiringEngine(Engine):
    code = "E5"
    name = "배선"
    view = "electrical"          # 읽을 뷰 (graph/views.py 의 8가지 중 하나)
    recomputes_all = True        # 매번 전부 다시 계산하면 True

    def execute(self, task: Task) -> RunResult:
        view = self.read_view(task.targets)
        p = self.new_patch("왜 바꾸는지")
        p.add_node({"id": "$rail", "type": "Rail", "nominal_v": 5.0, "source": "BLK-008",
                    "i_max": 2.0, "loads": []})
        res = self.propose(p)
        if not res.ok:
            return RunResult(self.code, "needs_review", res.errors_text(), issues=res.issues)
        return RunResult(self.code, "ok", "레일 1개", revs=[res.rev])

ENGINE = WiringEngine
```

## 3. 엔진 사이의 계약 필드 (설계서 표)

한 엔진이 쓰고 다른 엔진이 읽는 필드입니다. **형식을 바꾸려면 읽는 쪽 담당과 먼저 합의하고, 읽는 엔진의 테스트가 모두 통과해야 합니다.**

| 공유 필드 | 쓰는 쪽 | 읽는 쪽 | 읽어서 하는 일 |
|---|---|---|---|
| 부품 외형·장착 구멍 (`mech.envelope_mm`, `mount_hole`) | E4 (팀원 A) | E6, E7 (본인) | 마운트·케이스를 실제 치수에 맞춤 |
| 커넥터 위치·방향·여유 (`connector`, `keepout_mm`) | E4 (팀원 A) | E5 (팀원 B), E6, E7 (본인) | 케이블 구멍, 배치 방향, 전선 길이 |
| 네트 구성원·전선 굵기 (`Net.members`, `wire.gauge`) | E5 (팀원 B) | E6, E9 (본인) | 케이블 통로, 배선 단계 |
| 부품 위치·자세 (`Placement`) | E7 (본인) | E5 (팀원 B), E9 | 전압 강하·버스 길이 검사, 조립 순서 |
| 레일 전류·발열 (`Rail.i_max`, 소비 전력) | E5 (팀원 B) | E6, E7, E14 (본인) | 통풍·방열, 안전 등급 |
| 공정·설비 한계 (`ProcessPlan.process`, 베드, 최소 벽, 공차) | E8 (본인) | E6 (본인) | 형상 생성 시 공정 제약 적용 |
| 전용 부품 형상·질량 (`CustomPart.geometry`, `mass_g`) | E6 (본인) | E7, E8 (본인), E3 (팀원 A) | 무게중심, 모터·배터리 사이징 재검증 |
| 핀 배정 (`Net`과 보드 핀 대응) | E5 (팀원 B) | E10, E9 (본인) | 코드의 핀 정의, 배선 단계 핀 번호 |
| 단계 선후 (`Step.after`) | E9 (본인) | E10, E0 | 단계별 시험 코드, 다음 단계 잠금 해제 |
| 시험 결과 (`Test.result`, `evidence`) | E10, 사용자 | E0, E11, E12 | 진행 상태, 불확도 실측값, 연구일지 |

부품 노드의 형식 견본은 `tests/fixtures/sample_part.json`에 있습니다 (설계서 예시 그대로). **팀원 A는 첫 주에 이 형식을 확정해 주세요.** 그동안 팀원 B와 본인은 이 견본으로 개발하면 됩니다.

## 4. 담당별 할 일

### 팀원 A — E3 부품 추천, E4 카탈로그·구매
- E4 (서비스): 부품 DB(`hwcopilot/data/catalog/*.json`), `catalog.search / get / offers / spec`, `compat.check`, 부품 동일성 검증, 가격·재고 캐시. 데이터시트 사양 추출(AI 배치 작업)은 선택.
  - 부품마다 `interfaces`(전기), `mech`(외형, 장착 구멍, 커넥터) 필드가 있어야 합니다 (위 계약 표).
  - 사양 숫자마다 `Evidence`(문서, 쪽, 조건)를 붙입니다. 출처를 못 찾은 값은 비워 두면 관문이 "추정"으로 표시합니다.
  - 카탈로그에 없는 부품은 "미검증 부품"으로 표시합니다 (원칙 5).
- E3 (에이전트, 뷰 `architecture`): `FunctionBlock`마다 `PartSpec`(권장·저예산·고성능 3안 + 계산 근거·가격·재고·도착일)과 `PartInstance` 작성. `PartInstance -implements-> FunctionBlock` 연결.
  - 사이징 계산기(`calc.sizing`: 주행 토크, 전류, 배터리 시간, 추력, 부력, 관절 토크)는 `hwcopilot/services/`에 만들고 `register_calc`로 등록합니다.
  - 카탈로그 사본을 `PartInstance` 아래 복사해 둡니다 (카탈로그가 바뀌어도 진행 중인 프로젝트가 조용히 바뀌지 않게).
  - 읽을 요구사항: `Requirement`(speed, mass, runtime, incline, payload, depth …), `budget`, `deadline`.

### 팀원 B — E5 배선
- 뷰 `electrical`. 쓰는 노드: `Rail`, `Net`, `Binding`, 어댑터 추가 요청(E3에 `change_request`).
- 서비스: `wiring.power_tree`(전원 트리), `wiring.solve_pins`(제약 풀이로 핀 배정), `erc.run`(전기 규칙 검사), `wiring.render`(배선도 SVG + 핀 연결표).
- 전기 규칙은 `register_rule("erc.xxx", 함수)`로 관문에 꽂습니다. 그러면 새 전기 오류를 만드는 패치는 자동으로 거부됩니다 (차별화 2번). 최소한 다음은 잡아야 합니다:
  전압 범위 밖 / 5 V 출력 → 3.3 V 입력(레벨 시프터 없음) / 레일 전류 초과 / 모터·서보를 보드 전원에 직결 / I2C 주소 충돌 / 공통 접지 누락 / 연결 안 된 필수 인터페이스 / 핀 중복 배정 / 입력 전용 핀을 출력으로 사용.
- E2가 만든 `BlockLink`(전원·신호 연결)를 시작점으로 씁니다.

### 본인 — E6~E14
- **E13 (먼저 하세요, 모두가 씀):** 지금은 최소 버전입니다 (스키마, 소유권, 잠금, 버전 충돌, 연결, 추정 표시, 규칙·계산 재검증 틀). 추가할 것:
  - Evidence 검사: `cites` 연결과 출처 문서 해시·쪽 확인
  - 추정값이 섞인 계산 결과를 "추정"으로 전파
  - 반려 사유를 AI가 고칠 수 있는 형식으로 정리 (재시도 3회용)
  - `update_fields` / `remove_node` 되돌리기 (지금 `revert_patch`는 추가된 노드와 연결만 되돌림)
  - 관문 코드에는 엔진별 규칙을 넣지 말고, 각 엔진이 `register_rule` / `register_calc`로 꽂게 합니다.
- E6 CAD: 템플릿 + 파라미터(`CadSource`) → 커널 실행 → 형상 검사 → STL/3MF/STEP/DXF.
- E7 배치·물리: `layout.solve`, `collide.check`, `physics.mass_props`, 도메인 팩의 `physics_checks`.
- E8 제작 경로: 부품별 구매/FDM/SLA/레이저/CNC/판금 판정, 공정 규칙표(데이터), 슬라이서 추정, 외주 안내.
- E9 조립 지침: `steps.build_dag`, "연결 → 시험 → 통과해야 다음" 단계, 사진 판독(AI, 선택).
- E10 펌웨어: 핀맵 주입(E5 결과), 시험 코드, 컴파일 검사.
- E11 분석: 불확도 전파, 판정 규칙, 보완 실험 계획.
- E12 문서화: 이벤트 기록(`graph.events`)과 AI 호출 기록(`graph.ai_log`)으로 연구일지·AI 사용 내역서 생성. **초록, 결론, 논문 본문은 쓰지 않습니다** (ISEF 규정). 골격과 체크리스트만 만듭니다.
- E14 안전: 위험 규칙표(데이터), 경고와 보호자·지도교사 확인 절차. 도메인 팩의 `hazards` 이름(`lithium_battery`, `propeller`, `water_electric`, `pinch_rotating`, `flight_rules`)을 씁니다.

## 5. 순서와 의존 관계

```
1주차   팀원 A: 부품 노드 형식 확정 (E4)   |  본인: E13 확장   |  팀원 B: 견본 부품으로 E5 시작
2주차~  E3 ─▶ E5 ─▶ E10              E3 ─▶ E6 ─▶ E7 ─▶ E8 ─▶ E9
```

- E5는 E3의 `PartInstance`가, E6·E7은 E4의 `mech`가, E10은 E5의 핀 배정이 있어야 끝까지 돌아갑니다. 그 전에는 `tests/fixtures/sample_part.json`으로 개발합니다.

## 6. Git 작업 방법

```bash
git pull
git switch -c feature/e5-wiring        # 담당 엔진별 브랜치 (예: feature/e3-e4-parts, feature/e6-cad)
# ... 작업 ...
python -m pytest -q                    # 모든 테스트 통과 확인
git add . && git commit -m "E5: 전원 트리"
git push -u origin feature/e5-wiring   # GitHub에서 Pull Request 열기
```

- **공용 파일**(`hwcopilot/graph/*`, `engines/base.py`, `engines/e13_verify.py`, `engines/e0_orchestrator.py`, `data/domain_packs/_common.json`)을 고칠 때는 PR에 이유를 적고 다른 두 명의 확인을 받습니다.
- 자기 엔진 테스트는 `tests/test_<엔진>.py`에 둡니다.

## 7. 실행해 보기

```bash
python -m hwcopilot new "라인을 따라가는 로봇카, 예산 15만원, 2026-12-20까지" --out project.json
python -m hwcopilot answer equipment '["fdm","soldering"]' --out project.json
python -m hwcopilot change REQ-003 target=60 --out project.json
python -m pytest -q
```
