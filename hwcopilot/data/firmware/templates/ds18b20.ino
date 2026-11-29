// DS18B20 1-Wire 온도 시험: 장치를 찾고 온도를 한 번 읽는다. DQ 와 VDD 사이 4.7 kΩ 풀업이 필요하다.
#include <OneWire.h>
#include <DallasTemperature.h>
OneWire ow(PIN_DQ);
DallasTemperature temp(&ow);

void runTest() {
  temp.begin();
  int n = temp.getDeviceCount();
  if (n == 0) { say("{{TEST}} FAIL no 1-Wire device (4.7k pull-up between DQ and VDD?)"); return; }
  temp.requestTemperatures();
  float c = temp.getTempCByIndex(0);
  if (c == DEVICE_DISCONNECTED_C || c < -20 || c > 80) { say(String("{{TEST}} FAIL reading ") + String(c, 1) + " C"); return; }
  say(String("{{TEST}} {{OK}} ") + String(c, 1) + " C");
}
