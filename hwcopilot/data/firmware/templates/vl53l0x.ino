// VL53L0X 거리 시험 (Pololu VL53L0X 라이브러리). 5번 재서 평균을 cm 로 찍는다.
#include <Wire.h>
#include <VL53L0X.h>
VL53L0X sensor;

void runTest() {
  {{I2C_BEGIN}}
  sensor.setBus(&{{WIRE}});
  sensor.setTimeout(500);
  if (!sensor.init()) { say("{{TEST}} FAIL init (I2C 0x29 not answering: SDA/SCL/VIN?)"); return; }
  float sum = 0;
  int n = 0;
  for (int i = 0; i < 5; i++) {
    uint16_t mm = sensor.readRangeSingleMillimeters();
    if (!sensor.timeoutOccurred() && mm < 8000) { sum += mm; n++; }
    delay(100);
  }
  if (n == 0) { say("{{TEST}} FAIL no reading (nothing in front within 2 m, or timeout)"); return; }
  say(String("{{TEST}} {{OK}} ") + String(sum / n / 10.0, 1) + " cm");
}
