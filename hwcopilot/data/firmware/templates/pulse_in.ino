// 펄스 입력 시험 (RC 수신기 PPM·PWM): 400~2600 us 펄스가 20번 중 5번 이상 잡히면 통과.
void runTest() {
  pinMode(PIN_IN, INPUT);
  int good = 0;
  unsigned long last = 0;
  for (int i = 0; i < 20; i++) {
    unsigned long us = pulseIn(PIN_IN, HIGH, 30000UL);
    if (us >= 400 && us <= 2600) { good++; last = us; }
  }
  if (good < 5) { say(String("{{TEST}} FAIL only ") + good + "/20 valid pulses (transmitter on? bound? signal wire?)"); return; }
  say(String("{{TEST}} {{OK}} ") + good + "/20 pulses, last " + last + " us");
}
