// SPI ID 읽기 시험: JEDEC ID(0x9F) 명령. 다른 칩이면 데이터시트의 ID 레지스터로 바꾼다.
#include <SPI.h>

void runTest() {
  {{SPI_BEGIN}}
  pinMode(PIN_CS, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  {{SPI}}.beginTransaction(SPISettings(1000000, MSBFIRST, SPI_MODE0));
  digitalWrite(PIN_CS, LOW);
  {{SPI}}.transfer(0x9F);
  uint8_t a = {{SPI}}.transfer(0);
  uint8_t b = {{SPI}}.transfer(0);
  uint8_t c = {{SPI}}.transfer(0);
  digitalWrite(PIN_CS, HIGH);
  {{SPI}}.endTransaction();
  char buf[80];
  bool none = (a == 0x00 && b == 0x00 && c == 0x00) || (a == 0xFF && b == 0xFF && c == 0xFF);
  if (none) snprintf(buf, sizeof(buf), "{{TEST}} FAIL id %02X %02X %02X (no answer: CS/MISO wire?)", a, b, c);
  else snprintf(buf, sizeof(buf), "{{TEST}} {{OK}} id %02X %02X %02X", a, b, c);
  say(buf);
}
