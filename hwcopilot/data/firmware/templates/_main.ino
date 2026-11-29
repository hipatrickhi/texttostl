{{HEADER}}
{{PINS}}

String report;
void say(const String& line) {
  report += line;
  report += "\n";
}

{{BODY}}

void setup() {
  Serial.begin({{BAUD}});
  unsigned long t0 = millis();
  while (!Serial && millis() - t0 < 3000) { }
  delay(300);
  Serial.println("# hwcopilot test {{NAME}} start");
  runTest();
  Serial.print(report);
}

void loop() {
  delay(3000);
  Serial.print(report);  // 직렬 창을 늦게 열어도 결과 줄을 볼 수 있게 다시 찍는다
}
