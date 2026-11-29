"""services/fw_check.extra_checks 테스트."""
from hwcopilot.services.fw_check import _board_pins, extra_checks

UNO = "cat:mcu/arduino_uno_r3"
ESP = "cat:mcu/esp32_devkitc"
PICO = "cat:mcu/rpi_pico"


def test_board_pin_tokens():
    assert _board_pins(UNO)["3"] == "D3" and _board_pins(UNO)["A0"] == "A0"
    assert _board_pins(ESP)["21"] == "GPIO21" and "6" not in _board_pins(ESP)   # 플래시 핀 제외
    assert _board_pins(PICO)["26"] == "GP26"


def test_clean_sketch_passes():
    src = """#include <Wire.h>
#include <VL53L0X.h>
#define PIN_TRIG 5
const int PIN_ECHO = 6;
// #define PIN_X 99  (주석은 무시)
void setup() {}
void loop() {}"""
    libs = [{"name": "VL53L0X", "version": "1.3.1", "header": "VL53L0X.h"}]
    assert extra_checks(src, UNO, libs) == []


def test_missing_pinned_library():
    p = extra_checks("#include <OneWire.h>\n", UNO, [])
    assert len(p) == 1 and "OneWire" in p[0] and "고정 버전" in p[0]


def test_unknown_header():
    assert "알 수 없는 헤더" in extra_checks("#include <Magic.h>\n", UNO, [])[0]


def test_core_bundled_library_ok_on_pico():
    assert extra_checks("#include <Servo.h>\n", PICO, []) == []      # Pico 코어에 Servo 내장
    assert extra_checks("#include <ESP32Servo.h>\n", ESP,
                        [{"name": "ESP32Servo", "version": "3.0.6", "header": "ESP32Servo.h"}]) == []


def test_duplicate_and_invalid_pins():
    src = "#define PIN_A 21\n#define PIN_B 21\n#define PIN_C 6\n"
    p = extra_checks(src, ESP, [])
    assert any("함께" in x and "PIN_A" in x and "PIN_B" in x for x in p)
    assert any("PIN_C = 6" in x and "쓸 수 없는" in x for x in p)


def test_quoted_project_include_is_not_a_library():
    src = '#include "pins.h"\n#include <Wire.h>\n'
    assert extra_checks(src, UNO, []) == []                                   # 파일 목록 없으면 건너뜀
    assert extra_checks(src, UNO, [], files=["app/pins.h", "app/app.ino"]) == []
    p = extra_checks(src, UNO, [], files=["app.ino"])
    assert len(p) == 1 and "pins.h" in p[0] and "스케치에 없습니다" in p[0]


def test_uno_serial_pins_warning():
    p = extra_checks("const int PIN_RX = 0;\n", UNO, [])
    assert p and "D0" in p[0]
