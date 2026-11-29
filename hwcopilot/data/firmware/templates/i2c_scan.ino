// I2C 스캔 + (있으면) 칩 ID 레지스터 확인. 주소가 같은 다른 칩(예: 0x68 RTC·IMU)을 구별한다.
#include <Wire.h>
const uint8_t EXPECT_ADDR[] = { {{ADDRS}} };
const uint8_t N_EXPECT = {{N_ADDRS}};
const int CHIP_REG = {{CHIP_REG}};   // -1 이면 칩 ID 확인 안 함
const int CHIP_VAL = {{CHIP_VAL}};

int readReg(uint8_t addr, uint8_t reg) {
  {{WIRE}}.beginTransmission(addr);
  {{WIRE}}.write(reg);
  if ({{WIRE}}.endTransmission(false) != 0) return -1;
  if ({{WIRE}}.requestFrom((int)addr, 1) != 1) return -1;
  return {{WIRE}}.read();
}

void runTest() {
  {{I2C_BEGIN}}
  bool seen[128] = {false};
  int found = 0;
  char buf[80];
  for (uint8_t a = 1; a < 127; a++) {
    {{WIRE}}.beginTransmission(a);
    if ({{WIRE}}.endTransmission() == 0) {
      seen[a] = true;
      found++;
      snprintf(buf, sizeof(buf), "{{TEST}} FOUND 0x%02X", a);
      say(buf);
    }
  }
  if (found == 0) { say("{{TEST}} FAIL no device (check SDA/SCL swap, power, pull-ups)"); return; }
  bool bad = false;
  for (uint8_t i = 0; i < N_EXPECT; i++) {
    uint8_t a = EXPECT_ADDR[i];
    if (!seen[a]) {
      snprintf(buf, sizeof(buf), "{{TEST}} FAIL missing 0x%02X (address pin SDO/ADDR?)", a);
      say(buf);
      bad = true;
    } else if (CHIP_REG >= 0) {
      int v = readReg(a, (uint8_t)CHIP_REG);
      if (v != CHIP_VAL) { snprintf(buf, sizeof(buf), "{{TEST}} FAIL chip_id 0x%02X expected 0x%02X (other chip on same address?)", v & 0xFF, CHIP_VAL); bad = true; }
      else snprintf(buf, sizeof(buf), "{{TEST}} CHIPID 0x%02X OK", v);
      say(buf);
    }
  }
  // emits 의 PASS: 기대 주소가 모두 있고 칩 ID 도 맞으면 (기대 줄이 'TEST i2c_scan PASS' 인 경우)
  if (!bad) say("{{TEST}} PASS all expected devices answered");
}
