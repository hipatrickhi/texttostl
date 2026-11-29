// UART 시험: 상대 장치에서 온 글자를 받아 되돌려 보낸다(에코). 60초 안에 1바이트라도 오면 통과.
{{UART_DECL}}

void runTest() {
  {{UART_BEGIN}}
#ifdef PIN_DIR
  pinMode(PIN_DIR, OUTPUT);
  digitalWrite(PIN_DIR, LOW);   // RS-485: LOW = 받기, HIGH = 보내기
#endif
  Serial.println("# {{HINT}}");
  unsigned long t0 = millis();
  unsigned long first = 0;
  int n = 0;
  while (millis() - t0 < 60000UL) {
    while (DEV.available()) {
      int c = DEV.read();
#ifdef PIN_DIR
      digitalWrite(PIN_DIR, HIGH);
      DEV.write(c);
      DEV.flush();
      digitalWrite(PIN_DIR, LOW);
#else
      DEV.write(c);
#endif
      if (n == 0) first = millis();
      n++;
    }
    if (n > 0 && millis() - first > 500) break;
  }
  if (n == 0) { say("{{TEST}} FAIL no bytes in 60 s (TX->RX crossed? baud {{UART_BAUD}}? paired?)"); return; }
  say(String("{{TEST}} {{OK}} received ") + n + " bytes and echoed back");
}
