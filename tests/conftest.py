import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# build123d 가 설치돼 있어도 테스트는 기본으로 빠른 builtin 해석 커널을 쓴다 (테스트마다 CAD 프로세스를 띄우지 않게).
# build123d 로 STL·STEP·3MF 를 실제로 만드는 경로는 tests/test_cad_kernel.py 에서만 확인한다.
os.environ.setdefault("HWCOPILOT_CAD_KERNEL", "builtin")
# .env 에 HWCOPILOT_USE_AI=1 과 API 키를 넣어 두어도 테스트는 실제 Claude API 를 부르지 않는다 (과금·비결정성 방지).
# AI 경로는 각 테스트의 FakeLLM 으로 확인한다. hwcopilot.llm 은 이미 있는 환경변수를 .env 로 덮지 않는다.
os.environ["HWCOPILOT_USE_AI"] = "0"
