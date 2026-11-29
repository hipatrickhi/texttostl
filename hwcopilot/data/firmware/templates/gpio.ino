// 입출력 시험: 출력 핀을 한 번에 하나씩 잠깐 켜고, 입력 핀은 읽어서 찍는다.
// EN 핀이 따로 있는 모터 드라이버(L298N·TB6612)는 핀 하나만 켜져서는 바퀴가 돌지 않는다.
const int OUT_PINS[] = { {{OUT_PINS}} };
const char* OUT_NAMES[] = { {{OUT_NAMES}} };
const int N_OUT = {{N_OUT}};
const int IN_PINS[] = { {{IN_PINS}} };
const char* IN_NAMES[] = { {{IN_NAMES}} };
const int N_IN = {{N_IN}};

void runTest() {
  for (int i = 0; i < N_OUT; i++) { pinMode(OUT_PINS[i], OUTPUT); digitalWrite(OUT_PINS[i], LOW); }
  for (int i = 0; i < N_IN; i++) pinMode(IN_PINS[i], INPUT);
  for (int i = 0; i < N_OUT; i++) {
    Serial.print("# HIGH ");
    Serial.println(OUT_NAMES[i]);
    digitalWrite(OUT_PINS[i], HIGH);
    delay(300);
    digitalWrite(OUT_PINS[i], LOW);
    delay(100);
  }
  for (int i = 0; i < N_IN; i++) {
    Serial.print("# read ");
    Serial.print(IN_NAMES[i]);
    Serial.print(" = ");
    Serial.println(digitalRead(IN_PINS[i]));
  }
  say(String("{{TEST}} {{OK}} ") + N_OUT + " outputs toggled, " + N_IN + " inputs read");
}
