// ESC 시동(arming) 시험: 최저(양방향 ESC 는 중립) 신호만 보낸다. 모터를 돌리는 신호는 보내지 않는다.
// 프로펠러는 반드시 뗀 상태로 한다.
{{SERVO_INCLUDE}}
Servo esc;
const int ARM_US = {{ARM_US}};

void runTest() {
  esc.attach(PIN_SIG, 1000, 2000);
  esc.writeMicroseconds(ARM_US);
  Serial.println("# holding arm signal for 4 s (propeller OFF)");
  delay(4000);
  say(String("{{TEST}} {{OK}} arm signal ") + ARM_US + " us sent (listen for the ESC beeps)");
}
