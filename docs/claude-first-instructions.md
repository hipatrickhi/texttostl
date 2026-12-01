# Claude 우선 설계로 바꾸는 작업 지시 (1~6)

"왜 기존 Claude 를 쓰는 것보다 못한가"에서 찾은 원인 6가지를 하나씩 고치는 지시입니다.
AI 코딩 도구에 **공통 머리말 + 해당 번호**를 붙여 넣어 씁니다.

| 번호 | 고치는 원인 | 실행 순서 |
|---|---|---|
| 1 | 최종 결정을 카탈로그(52개)와 규칙이 해서 Claude 의 지식이 깎인다 | 5번째 |
| 2 | 전체를 보는 Claude 가 없다 (한 번씩 따로 부르는 호출 약 10곳) | 4번째 |
| 3 | Claude 가 깊게 생각하지 않게 설정돼 있다 (effort medium, JSON 칸만) | 2번째 |
| 4 | 검증이 Claude 의 좋은 답도 버린다 | 3번째 |
| 5 | 온라인에서 AI 가 실제로 켜져 있는지 불확실하다 | **1번째** |
| 6 | 한 번 만들면 끝이다 (대화로 고칠 수 없다) | 6번째 |

실행 순서가 번호와 다른 이유: 5(켜져 있는지 확인)가 안 되면 나머지 효과를 잴 수 없고,
3·4 는 작고 위험이 낮으며, 1 은 2 의 결과(설계 초안)를 받아 쓰고, 6 은 2 의 설계자를 대화에 다시 씁니다.

---

## 공통 머리말

```
너는 이 저장소(하드웨어 프로젝트 설계 사이트 hwcopilot)의 개발자다. 아래를 모든 작업에서 지켜라.

[방향]
지금은 "규칙이 설계하고 Claude 가 빈칸을 채운다". 이것을 "Claude 가 설계하고 코드가 검사하고 표시한다"로 바꾼다.
- 코드는 Claude 의 제안을 버리지 않고 검증 수준으로 표시한다 (검증됨 / AI 추정 / 미검증).
- 버리는 것은 안전·전기 규칙 위반(전류 초과, 전압 불일치, 안전 위험)뿐이다. 버릴 때는 이유를 기록하고 Claude 에게 돌려준다.
- 검사 결과를 Claude 가 바꿀 수 없다. 저장은 검증 관문(Gate, engines/e13_verify.py)을 통과한 패치로만 한다.

[저장소 사실 — 추측하지 말고 이것을 기준으로]
- Python 3.11+, Starlette. DB 없음. 데이터·규칙은 hwcopilot/data/**/*.json (YAML 쓰지 않음, 새 규칙 파일도 JSON).
- 프로젝트는 그래프 JSON (graph/store.py ProjectGraph). 노드 ID 는 PREFIX-NNN, 변경은 Patch → Gate.submit.
- 검증 수준: graph/schema.py VERIFIED_LEVELS = (datasheet, rule, calculated, ai_estimate, unverified).
- 언어 모델: hwcopilot/llm.py 의 LLM.json() (구조화 출력 한 번) 과 cite() 뿐. 도구 호출·스트리밍 없음.
  AI 는 HWCOPILOT_USE_AI=1 일 때만 켜진다. 게이트웨이(ANTHROPIC_BASE_URL)를 쓸 수 있다.
- 엔진 순서: engines/e0_orchestrator.py STAGES. 웹 생성: site/server.py generate → web/service.py create
  → Orchestrator → site/adapter.py to_design (화면용 JSON) → frontend/src/pages/Home.tsx.
- 배포: Vercel (api/index.py, 저장 위치 /tmp/webdata — 인스턴스가 바뀌면 사라짐), 또는 Docker/Render (/data 영구).

[시험]
- 시험은 반드시 AI 를 끄고 돌린다: HWCOPILOT_USE_AI=0 python -m pytest -q  (기준선: 328 통과, 4 건너뜀)
- AI 경로는 가짜 모델로 시험한다 (tests/test_cad_ai.py 의 FakeLLM 형식). 시험에서 실제 API 를 부르지 않는다.
- 실제 API 를 불러야 하는 확인(비용 발생)은 하기 전에 사람에게 묻는다.

[일하는 방식]
- 다른 세션이 같은 저장소 main 에 동시에 커밋한다. 브랜치를 바꾸지 말고, 시작 전 git status 로 남의 수정을 확인하고,
  사람이 시키기 전에는 커밋하지 않는다.
- 시작 전에 계획(바꿀 파일, 새 파일, 시험)을 15줄 이내로 보여 준다.
- 기존 저장된 프로젝트(webdata/projects/*.json)가 깨지지 않게 한다. 구조를 바꾸면 읽을 때 옛 형식도 받는다.
- 키·토큰은 환경변수로만. 오류 메시지를 공개 API 응답에 그대로 싣지 않는다.
- 끝나면 완료 기준을 항목마다 통과/실패로 보고한다. 확인하지 못한 것은 "확인 못 함"이라고 쓴다.
- 지시에 없는 기능은 넣지 않는다.
```

---

## 1 · 카탈로그 밖 부품도 쓰게 한다 (결정 권한)

```
[1 · 카탈로그 밖 부품을 "AI 제안 · 미검증"으로 살린다]

목표: Claude 가 아는 부품이 카탈로그(52개)에 없다는 이유로 빠지지 않게 한다.
없는 부품은 버리지 않고 구체적인 제안(이름, 핵심 수치, 이유, 검색어)으로 부품표에 싣고, 조사 대기열에 쌓는다.

지금 코드
- E2 의 AI 블록은 ai_estimate 로 들어간다 (engines/e2_architecture.py 134-145 근처).
- E3 는 카탈로그에 후보가 없으면 PartSpec 을 unverified=True, options=[] 로 두고 끝낸다 (engines/e3_parts.py 307-309).
  PartInstance 가 생기지 않는다. E4 는 E4-NOT-IN-CATALOG 경고만 낸다 (engines/e4_catalog.py 125 근처).
- site/adapter.py _parts 는 이런 블록을 "카탈로그에 아직 없어요 · 직접 골라 주세요"로 싣는다 (커밋 안 된 변경일 수 있음).

할 일
1. E3: 후보가 없는 블록마다(AI 가 켜져 있을 때) Claude 에게 구체적 제안을 받는다.
   스키마: {name, maker?, mpn?, key_specs:[{key, value, unit}], interfaces?, pins?:[{name, function}], why, search_query}
   한 번의 호출로 빠진 블록 전부를 묻는다 (블록마다 따로 부르지 않는다).
2. 제안을 PartInstance 로 저장한다: catalog_id=None, origin="ai_proposed", verified="ai_estimate".
   수치는 단위를 붙여 저장하고 전부 ai_estimate 로 표시한다.
3. 아래 엔진이 catalog_id 가 없는 PartInstance 를 받아도 죽지 않게 한다. 각 엔진에서 catalog_id 를 전제하는 곳을 먼저 찾아 목록으로 보고한 뒤 고친다:
   E4(카탈로그 대조), E5(services/wiring.py — part_pins.json 조회), E6/E7(외형 크기 — 없으면 기본 크기 + 추정 표시),
   E9(조립 단계), E10(펌웨어), E12(문서), site/adapter.py, site/concept.py.
   E5 는 AI 가 준 pins 를 쓰되 연결마다 "실물의 인쇄 표기를 확인하세요" 를 단다.
4. 전력·전류 계산(services/sizing.py, services/compat.py)에서 ai_estimate 수치를 쓰면 결과를 추정으로 표시한다
   (관문 G-006 하향 표시 방식, e13_verify.py 를 따른다). 안전 판정(전류 초과 등)은 보수적으로: 수치가 없으면 경고.
5. 공백 대기열: HWCOPILOT_DATA_DIR/knowledge_gaps.json 에 {text, role, project_type, count, first_seen, last_seen}.
   같은 부품이면 count 만 올린다. 재실행해도 중복으로 늘지 않게 프로젝트 ID 별로 한 번만 센다.
6. 화면(site/adapter.py, frontend/src/lib/design.ts, Home.tsx): 이 부품에 "AI 제안 · 미검증" 배지, 이유, 검색 링크.
   AI 가 꺼져 있으면 지금처럼 "직접 골라 주세요"로 둔다.

하지 말 것: 카탈로그 파일에 AI 제안을 자동으로 추가하지 않는다. ai_estimate 수치로 안전 판정을 통과시키지 않는다.

완료 기준
1. FakeLLM 으로 "USB 마우스" 요청을 돌리면 마우스 센서·스위치가 "AI 제안" 부품으로 부품표에 있고 search_query 가 있다.
2. 같은 요청을 AI 없이 돌리면 지금과 같은 결과(직접 골라 주세요)이고 기존 시험이 모두 통과한다.
3. catalog_id 가 없는 부품이 있어도 E4~E12 와 to_design 이 예외 없이 끝난다 (시험으로).
4. 같은 프로젝트를 두 번 실행해도 knowledge_gaps.json 의 count 가 두 번 오르지 않는다.
5. ai_estimate 전류 값으로 계산한 전원 예산이 "추정"으로 표시된다.
```

---

## 2 · 전체를 보는 설계자 Claude 를 둔다

```
[2 · 설계자: Claude 한 번이 전체 초안을 쓰고, 엔진이 그 초안을 검사·보완한다]

목표: 요구사항·구성·부품·핵심 연결을 한 문맥에서 함께 생각하는 단계를 E1 과 E2 사이에 둔다.
Claude 는 도구로 카탈로그와 계산기를 직접 조회하며 초안을 쓰고, E2·E3 는 처음부터 만들지 않고 이 초안을 받아 검사·보완한다.

지금 코드
- LLM 호출은 llm.json() 한 번짜리 구조화 출력뿐 (llm.py 107). tools/tool_use 반복이 없다.
- E2 는 도메인 팩 + 키워드 + AI 블록 제안 + 완전성 규칙 (e2_architecture.py 113-156).
- E3 는 sizing → catalog.search → 조합 탐색 → compat (e3_parts.py 269 근처).

할 일
1. llm.py 에 도구 호출 반복을 추가한다: run_tools(system, prompt, tools, handlers, final_schema, max_turns=8, effort).
   - 도구 결과는 다음 턴에 넣고, 마지막에는 final_schema 로 구조화 출력을 받는다.
   - 호출마다 graph.ai_log 에 {engine, turn, tool, ok/error, 소요 시간, 토큰 수} 를 남긴다.
   - 게이트웨이가 이 기능을 거부하면(400) 한 번 기록하고 None 을 돌려 규칙 경로로 간다 (지금 _create 의 대체 방식과 같게).
2. 설계자에게 줄 도구 (모두 순수 함수, 읽기 전용):
   catalog_search(role, tags) / catalog_get(id) — services/catalog.py
   size(metric, inputs) — services/sizing.py 의 계산
   check_power(parts) / check_compat(parts) — services/compat.py
   completeness(blocks) — e2_architecture.completeness
   웹 검색은 넣지 않는다 (별도 작업. 게이트웨이 지원 여부 확인 못 함).
3. 새 엔진 또는 E2 앞단계 "설계 초안" (engines/e2_architecture.py 안 또는 새 engines/e15_designer.py — 어느 쪽이 맞는지 먼저 제안):
   입력: Brief, 요구사항, 답변, 분야 팩. 출력 노드 DesignDraft:
   {functions:[{id, name, requirement}], blocks:[{role, name, why}], parts:[{block_role, catalog_id | proposal, why, alternatives_rejected}],
    key_connections:[{from_role, to_role, kind, why}], open_risks:[]}
   schema.py NODE_TYPES 에 추가하고 소유 엔진을 정한다.
4. E2: DesignDraft 가 있으면 그 블록을 기본으로 쓰고, 완전성 규칙으로 빠진 것만 채운다. 없으면 지금처럼.
5. E3: 초안의 catalog_id 가 compat 를 통과하면 그것을 고르고 이유를 Decision 에 남긴다. 통과 못 하면 지금 탐색으로 고르고
   "초안과 다르게 고른 이유"를 남긴다. proposal(카탈로그 밖)은 1번 지시의 ai_proposed 경로로 넘긴다 (1번 전이면 지금처럼 unverified).
6. 시간: 생성 전체가 Vercel 300초(vercel.json maxDuration) 안에 끝나야 한다. 설계자 단계에 시간 상한(기본 90초)을 두고 넘으면 규칙 경로.

완료 기준
1. FakeLLM 이 도구 호출 2번(catalog_search, check_power) 후 초안을 내는 시나리오에서 DesignDraft 가 저장되고 E2·E3 가 그것을 쓴다.
2. 초안이 compat 를 어기는 부품을 고르면 E3 가 다른 부품을 고르고 이유가 Decision 에 남는다.
3. AI 가 꺼져 있거나 도구 호출이 실패하면 결과가 지금과 같다 (기존 시험 전부 통과).
4. ai_log 에 도구 호출 기록이 턴별로 남는다.
5. (사람 승인 후 실제 API 로) 예시 요청 3개의 전체 생성 시간과 설계자 단계 시간을 보고한다.
```

---

## 3 · Claude 가 충분히 생각하게 한다

```
[3 · 생각의 깊이: effort 와 이유 칸]

목표: 설계 판단을 하는 호출은 깊게, 문장 다듬기 같은 호출은 가볍게. 값은 코드에 박지 않고 설정 파일에 둔다.

지금 코드
- llm.json() 기본 effort="medium" (llm.py 107-108). E6 AI CAD 만 high (e6_cad.py 676, 696), 3D 개념 모델은 low (site/concept.py 293).
- 스키마가 답 칸만 있어서 이유를 쓸 자리가 없는 호출이 있다.

할 일
1. data/ai_settings.json: 엔진별 {effort, max_tokens, timeout_s}. 초기값 제안:
   설계 판단(E2 블록 제안, E3 설명, 2번의 설계자, E14 안전) = high / 추출(E1) = medium / 문장 다듬기(E9, 문서) = low.
   llm.json() 호출부는 engine 이름으로 이 파일 값을 읽는다. 호출부에 effort 를 직접 쓰지 않는다 (지금 쓴 곳도 옮긴다).
2. 판단을 하는 스키마(E2, E3, E14, 설계자)에 맨 앞 칸으로 reasoning(문자열, 600자 이하)을 둔다.
   reasoning 은 ai_log 와 Decision 근거에만 저장하고 화면 본문에는 싣지 않는다.
3. ai_log 항목에 effort, 소요 시간, 입력·출력 토큰 수를 남긴다 (응답 usage 에서).
4. 엔진별 시간 합계가 Vercel 300초를 넘지 않는지 계산하는 도우미를 만들고, 넘을 것 같으면 low 쪽으로 낮추는 규칙을 설정 파일에 둔다.

완료 기준
1. 설정 파일 값을 바꾸면 해당 엔진의 호출 effort 가 바뀐다 (FakeLLM 이 받은 인자로 시험).
2. 호출부 코드에 effort 문자열이 남아 있지 않다 (grep).
3. ai_log 에 effort·시간·토큰이 있다.
4. 기존 시험 전부 통과.
5. (사람 승인 후 실제 API 로) 예시 요청 1개의 엔진별 시간·토큰 표를 보고한다.
```

---

## 4 · 좋은 답을 버리지 않게 한다

```
[4 · 버리는 곳을 찾아 "표시하고 남기기"로 바꾼다]

목표: AI 결과를 버리는 곳을 모두 찾아, 안전·전기 위반만 버리고 나머지는 ai_estimate 로 남겨 사용자가 고칠 수 있게 한다.
버린 것은 반드시 이유와 함께 기록하고 화면에서 셀 수 있게 한다.

지금 버리는 곳 (먼저 이 목록을 코드에서 확인하고, 빠진 곳을 더 찾아 보고한다)
- E1 verify_ai_item (engines/e1_requirements.py 261): 인용이 원문에 없거나 숫자가 다르면 버린다.
  → 원문에서 뽑은 값은 이 검사가 맞다. 그러나 Claude 가 "추론한" 요구(예: 마우스 → 무게 100 g 안팎, 연속 사용 시간)도 같이 버려진다.
- E2 AI 블록: role 형식이 틀리면 버린다 (e2_architecture.py 140 근처).
- E9 _polish (engines/e9_assembly.py 422): 숫자가 하나라도 다르면 그 문장을 버린다. (이 검사는 유지한다)
- 관문 거부 후 조용히 규칙 결과로 돌아가는 곳 (base.py MAX_RETRIES 이후).
- site/concept.py, services/cad_ai.py 의 검증 실패.

할 일
1. E1 스키마에 inferred_requirements 칸을 따로 둔다: {metric, value, unit, why}. 인용은 요구하지 않는다.
   이것은 Requirement 로 저장하되 origin="ai_inferred", verified="ai_estimate", Assumption 노드로도 남겨
   화면의 가정 목록("바꿀 수 있어요")에 보이게 한다. 사용자 답변·원문 값이 있으면 그것이 이긴다.
   원문 인용(values)은 지금 검사를 그대로 둔다.
2. E2 role 형식이 틀리면 버리지 말고 snake_case 로 정규화한 뒤, 그래도 안 되면 기록만 한다.
3. 버리는 모든 곳에서 graph.ai_log 에 {engine, kind:"discarded", item 요약, reason} 를 남긴다 (공통 함수 하나로).
4. to_design 요약에 "AI 제안 n개 중 m개 사용, k개 보류(이유 보기)"를 넣는다. 보류 목록은 상세 화면에서 볼 수 있게 한다.
5. 안전 관련(E14 위험, 전류·전압 규칙)은 지금처럼 막는다. 이 지시로 안전 검사를 느슨하게 하지 않는다.

완료 기준
1. FakeLLM 이 "원문 인용 값 1개 + 추론 요구 2개"를 내면 3개 모두 저장되고, 추론 2개는 ai_estimate 이며 가정 목록에 보인다.
2. 인용이 틀린 원문 값은 지금처럼 버려지고 ai_log 에 discarded 기록이 있다.
3. 사용자 답변이 추론 값을 덮어쓴다.
4. 안전 규칙 위반 시험(기존 E14·compat 시험)이 모두 그대로 통과한다.
5. 요약 문장에 사용·보류 개수가 나온다.
```

---

## 5 · AI 가 실제로 켜져 있는지 보이게 한다 (가장 먼저)

```
[5 · AI 상태를 정확히 알고, 사용자에게도 정직하게 보여 준다]

목표: 배포에서 AI 가 켜져 있는지, 이번 설계에서 AI 가 실제로 성공했는지 정확히 알 수 있게 한다.
AI 없이 나온 결과를 AI 결과처럼 보이게 하지 않는다.

지금 코드
- /api/meta 가 ai_enabled 와 ai_status(꺼진 이유 문자열)를 낸다 (web/app.py meta — 커밋 안 된 변경일 수 있음).
  꺼진 이유에 예외 메시지 원문이 들어갈 수 있다 (llm.py 82 "클라이언트를 만들지 못함: {e}").
- site/adapter.py to_design 은 g.ai_log 가 비어 있지 않으면 "AI 와 규칙 기반 엔진이"라고 쓴다.
  그런데 ai_log 에는 실패한 호출도 남는다 (llm.py json() 의 error 기록). 모든 호출이 실패해도 "AI" 라고 쓴다. ← 버그
- 3D 개념 모델(HWCOPILOT_AI_3D), AI CAD(HWCOPILOT_AI_CAD)는 플래그가 따로 있다. E0 의도 판단은 정규식이다.

할 일
1. llm.py 에 상태 요약 함수: {ai: on|off, reason_code: off_flag|no_package|no_key|bad_key|client_error, gateway: bool,
   features: {ai_3d, ai_cad, build123d}}. reason_code 는 고정 문자열만 쓰고 예외 원문은 서버 로그에만 남긴다.
   /api/meta 는 이 요약만 낸다.
2. 프로젝트마다 AI 사용 통계: ai_log 에서 엔진별 {성공, 실패, 버림} 을 세는 함수 (graph 또는 adapter).
   to_design 요약의 "AI 와 규칙 기반 엔진이" 판정을 "성공한 호출이 1개 이상"으로 바꾼다.
3. 화면 (Home.tsx): AI 가 꺼져 있거나 이번 설계에서 성공한 호출이 0개면 결과 위에 고정 안내
   "AI 없이 규칙만으로 만든 결과예요 (이유: …)". 일부 엔진만 실패했으면 어느 단계가 규칙으로 대신했는지 한 줄.
4. DEPLOY.md 에 Vercel 환경변수 점검표를 추가한다: HWCOPILOT_USE_AI=1, ANTHROPIC_API_KEY 또는
   (ANTHROPIC_BASE_URL + ANTHROPIC_AUTH_TOKEN), 선택 HWCOPILOT_AI_3D. 값은 쓰지 않는다.
5. 수동 점검 명령(CLI): python -m hwcopilot ai-check — 키 유무·게이트웨이 여부·짧은 시험 호출 1번(effort low).
   이미 llm.py 에 ping 이 있으면(274 근처) 그것을 쓴다. 실행 전에 비용이 든다고 출력한다.

완료 기준
1. 모든 AI 호출이 실패하는 FakeLLM 시나리오에서 요약에 "AI" 라는 말이 없고 화면 안내가 나온다.
2. 일부 엔진만 성공하면 실패한 엔진 이름이 안내에 나온다.
3. /api/meta 응답에 예외 원문·키·URL 이 없다 (시험으로).
4. 기존 시험 전부 통과.
5. 사람이 배포 주소의 /api/meta 를 열어 ai 가 on 인지 확인하는 방법이 DEPLOY.md 에 있다.
```

---

## 6 · 대화로 묻고 고치게 한다

```
[6 · 최소 대화형 수정: 묻기·바꾸기·미리보기·적용·되돌리기]

목표: 한 번 만들면 끝인 흐름을, 만든 뒤 대화로 묻고 고칠 수 있게 한다. 수정안 06번의 전체 기능 중
가장 작은 쓸 수 있는 형태를 먼저 만든다. (ID 붙은 9개 묶음, 13개 연산 전체는 이후 작업)

전제 (먼저 확인하고 안 되면 멈추고 보고)
- 대화와 프로젝트가 새로고침 뒤에도 남으려면 영구 저장소가 필요하다. Vercel 은 /tmp 라 사라진다 (api/index.py 12).
  이 작업은 로컬과 Render(/data) 에서 동작하게 만들고, Vercel 용 저장소는 사람에게 선택지(KV, Blob, 외부 DB)를 묻는다.

지금 코드
- E0 handle (engines/e0_orchestrator.py 155): 의도를 정규식으로 나누고, 질문·변경 요청은 OpenQuestion 으로 기록만 한다.
- 되돌리기: graph/store.py revert_patch(334) 는 변경 하나를 되돌린다. 버전(rev)과 변경 기록(events)이 있다.
- 미리 적용: 관문 G-007 이 사본에 패치를 적용해 규칙을 돌린다 (e13_verify.py 650 근처).
- 화면용 JSON 은 생성할 때 한 번만 저장된다 (site/server.py 127). 그래프가 바뀌어도 갱신되지 않는다.
- Home.tsx 의 대화 칸은 고정 문구다.

할 일
1. API (site/server.py): POST /api/designs/projects/{id}/chat {message, context_refs[]} → NDJSON 스트림.
   응답 종류: answer(설명) / question(선택지 2~4개 + 추천) / proposal(미리보기) / error.
   POST .../apply {proposal_id} → 적용, POST .../revert {rev} → 그 버전으로 복원.
2. 한 턴 (새 hwcopilot/agent/chat.py): 문맥 = 요약(graph/views.py build_view) + 누른 항목 + 최근 대화 10개.
   2번의 설계자 Claude(도구 호출)에 다음 도구를 더 준다: explain(node_id) — Decision 근거 반환,
   propose(changes) — 아래 연산으로만. 상태를 직접 쓰는 도구는 주지 않는다.
   연산(처음엔 5개): set_requirement, swap_part, add_block, remove_block, set_assumption.
3. 미리보기: 그래프 사본에 연산을 패치로 적용하고 Orchestrator 를 사본에서 돌려 {바뀌는 부품 전→후, 연결 수 변화,
   새 경고, 가격 차이(Orchestrator.bom)} 를 만든다. 사본 실행에서는 AI 3D·AI CAD 를 끈다 (비용).
4. 적용: 같은 패치를 Gate 로 제출 → stale 엔진만 다시 실행(enqueue_stale) → to_design(ai=False) 로 화면 JSON 갱신 저장.
   변경 기록에 사용자 원문과 연산 이름을 남긴다.
5. 되돌리기: rev N 까지 복원 — 현재부터 N+1 까지 revert_patch 를 거꾸로 적용하거나, 적용 전 스냅샷을 저장해 두고 복원
   (둘 중 하나를 고르고 이유를 보고). 복원 뒤 state_hash 가 그 rev 와 같아야 한다.
6. 대화 기록: HWCOPILOT_DATA_DIR/chats/{id}.json (추가만).
7. 화면 (Home.tsx): 왼쪽 대화 칸을 실제 대화로, 부품 카드마다 "이것에 대해 묻기", 미리보기 카드 [적용][취소], 변경 기록과 되돌리기.
8. 질문 규칙: 초안 전 질문은 3개 이하, 한 번에 하나, "모르겠다"는 추천값, "그냥 만들어 줘"는 질문 0개.
   규칙은 data/rules/ask.json 에 두고 규칙마다 통과·위반 시험.

완료 기준 (FakeLLM 시나리오 시험)
1. "모터를 더 센 것으로" → 미리보기에 모터와 드라이버(또는 전원)의 변화가 함께 나오고, 적용 전에는 그래프가 그대로다.
2. 적용 뒤 관계없는 부품의 ID 와 내용이 그대로다.
3. "왜 이 드라이버야?" → 저장된 근거로 답하고 그래프 rev 가 바뀌지 않는다.
4. 적용 후 rev N 으로 되돌리면 state_hash 가 rev N 과 같다.
5. 관문에 걸리는 변경은 적용되지 않고 이유가 대화에 나온다.
6. 로컬에서 서버를 다시 켜도 대화와 프로젝트가 이어진다.
7. 기존 시험 전부 통과.
```
