// 모터 정·역회전 시험 (H 브리지 드라이버 한 채널). 앞으로 → 멈춤 → 뒤로. 방향은 눈으로 확인한다.
const int SPEED = 180;  // 0~255. 처음에는 낮게.

void drive(int dir) {
#ifdef PIN_PWM
  digitalWrite(PIN_IN_A, dir > 0 ? HIGH : LOW);
  digitalWrite(PIN_IN_B, dir < 0 ? HIGH : LOW);
  analogWrite(PIN_PWM, dir == 0 ? 0 : SPEED);
#else
  analogWrite(PIN_IN_A, dir > 0 ? SPEED : 0);
  analogWrite(PIN_IN_B, dir < 0 ? SPEED : 0);
#endif
}

void runTest() {
#ifdef PIN_STBY
  pinMode(PIN_STBY, OUTPUT);
  digitalWrite(PIN_STBY, HIGH);
#endif
#ifdef PIN_PWM
  pinMode(PIN_PWM, OUTPUT);
#endif
  pinMode(PIN_IN_A, OUTPUT);
  pinMode(PIN_IN_B, OUTPUT);
  drive(0);
  delay(500);
  Serial.println("# forward");
  drive(1);
  delay(1500);
  Serial.println("# stop");
  drive(0);
  delay(700);
  Serial.println("# reverse");
  drive(-1);
  delay(1500);
  drive(0);
  say("{{TEST}} {{OK}} forward-stop-reverse done (check the direction by eye)");
}
