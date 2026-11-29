// 아날로그 읽기 시험: 16번 평균. 0 이나 최대값에 붙어 있으면 배선 문제로 본다.
void runTest() {
  long sum = 0;
  for (int i = 0; i < 16; i++) { sum += analogRead(PIN_AIN); delay(5); }
  int raw = sum / 16;
  if (raw <= 2 || raw >= {{ADC_MAX}} - 2) { say(String("{{TEST}} FAIL raw ") + raw + " stuck at a rail (signal wire? sensor power?)"); return; }
  say(String("{{TEST}} {{OK}} ") + raw + " / {{ADC_MAX}}");
}
