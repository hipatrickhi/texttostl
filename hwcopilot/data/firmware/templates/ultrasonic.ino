// 초음파 거리 시험 (HC-SR04 류). 5번 재서 평균을 cm 로 찍는다.
void runTest() {
  pinMode(PIN_TRIG, OUTPUT);
  pinMode(PIN_ECHO, INPUT);
  float sum = 0;
  int n = 0;
  for (int i = 0; i < 5; i++) {
    digitalWrite(PIN_TRIG, LOW);
    delayMicroseconds(2);
    digitalWrite(PIN_TRIG, HIGH);
    delayMicroseconds(10);
    digitalWrite(PIN_TRIG, LOW);
    unsigned long us = pulseIn(PIN_ECHO, HIGH, 30000UL);
    if (us > 0) {
      float cm = us / 58.0;
      if (cm >= 2 && cm <= 400) { sum += cm; n++; }
    }
    delay(60);
  }
  if (n == 0) { say("{{TEST}} FAIL no echo (TRIG/ECHO swapped? 5V power? level divider on ECHO?)"); return; }
  say(String("{{TEST}} {{OK}} ") + String(sum / n, 1) + " cm");
}
