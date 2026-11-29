// 서보 왕복 시험: 90 → 0 → 90 → 180 → 90 도. 떨림·걸림은 눈으로 확인한다.
{{SERVO_INCLUDE}}
Servo sv;

void runTest() {
  sv.attach(PIN_SIG);
  int seq[] = {90, 0, 90, 180, 90};
  for (int i = 0; i < 5; i++) {
    sv.write(seq[i]);
    Serial.print("# angle ");
    Serial.println(seq[i]);
    delay(700);
  }
  sv.detach();
  say("{{TEST}} {{OK}} sweep 0-90-180 done (check smooth motion by eye)");
}
