// 디지털 입력 변화 시험: 제한 시간 안에 입력 상태가 한 번이라도 바뀌면 통과.
void runTest() {
  pinMode(PIN_IN, INPUT);
  int first = digitalRead(PIN_IN);
  Serial.print("# start state ");
  Serial.println(first);
  unsigned long t0 = millis();
  while (millis() - t0 < {{TIMEOUT_S}}000UL) {
    int v = digitalRead(PIN_IN);
    if (v != first) { say(String("{{TEST}} {{OK}} state changed ") + first + " -> " + v); return; }
    delay(10);
  }
  say(String("{{TEST}} FAIL state stayed ") + first + " for {{TIMEOUT_S}} s (signal wire? sensitivity knob?)");
}
