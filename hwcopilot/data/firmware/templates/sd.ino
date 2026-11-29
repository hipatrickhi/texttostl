// microSD 시험: 카드에 파일을 쓰고 다시 읽는다.
#include <SPI.h>
#include <SD.h>

void runTest() {
  {{SPI_BEGIN}}
  if (!SD.begin(PIN_CS)) { say("{{TEST}} FAIL SD.begin (card inserted? FAT32? CS/SCK/MOSI/MISO wires?)"); return; }
  File f = SD.open("/hwtest.txt", FILE_WRITE);
  if (!f) { say("{{TEST}} FAIL cannot open file for write"); return; }
  f.println("hwcopilot");
  f.close();
  f = SD.open("/hwtest.txt");
  bool ok = f && f.size() > 0;
  if (f) f.close();
  say(ok ? "{{TEST}} {{OK}} card write/read ok" : "{{TEST}} FAIL read back");
}
