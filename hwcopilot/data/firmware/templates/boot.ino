// 보드 기본 시험: 직렬 출력이 되고 코드가 올라가는지 확인한다.
void runTest() {
#ifdef LED_BUILTIN
  pinMode(LED_BUILTIN, OUTPUT);
  for (int i = 0; i < 6; i++) { digitalWrite(LED_BUILTIN, i % 2); delay(150); }
#endif
  say("{{TEST}} {{OK}} {{BOARD}}");
}
