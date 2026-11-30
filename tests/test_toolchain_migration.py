"""Protect configured behavior; compilation and bench checks qualify higher claims."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MigrationTests(unittest.TestCase):
    def test_sdk_identity_and_behavior(self):
        config = (ROOT / 'sdkconfig').read_text()
        self.assertIn('Espressif IoT Development Framework (ESP-IDF) 6.1.1', config)
        expected = {
            'IDF_TARGET': '"esp32"', 'ESPTOOLPY_FLASHSIZE': '"4MB"',
            'BT_ENABLED': 'y', 'BT_CONTROLLER_ONLY': 'y', 'BT_CONTROLLER_ENABLED': 'y',
            'BLUEPAD32_PLATFORM_CUSTOM': 'y', 'BLUEPAD32_MAX_DEVICES': '1',
            'BLUEPAD32_LOG_LEVEL': '2', 'BLUEPAD32_ENABLE_BLE_BY_DEFAULT': 'y',
            'ESP_WIFI_ENABLED': 'y', 'HTTPD_WS_SUPPORT': 'y',
            'PARTITION_TABLE_SINGLE_APP_LARGE': 'y',
            'PARTITION_TABLE_FILENAME': '"partitions_singleapp_large.csv"',
            'PARTITION_TABLE_OFFSET': '0x8000', 'PARTITION_TABLE_MD5': 'y',
            'LOG_DEFAULT_LEVEL': '3', 'FREERTOS_HZ': '100',
            'LWIP_MAX_SOCKETS': '10', 'LWIP_TCPIP_TASK_STACK_SIZE': '3072',
            # IDF 6 raises the minimum by one byte; runtime acceptance is pending.
            'LWIP_DHCP_OPTIONS_LEN': '69',
        }
        actual = dict(re.findall(r'^CONFIG_(\w+)=(.*)$', config, re.M))
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(actual.get(key), value)
        for key in ['BTSTACK_AUDIO', 'BT_BLUEDROID_ENABLED', 'BT_NIMBLE_ENABLED']:
            self.assertIn(f'# CONFIG_{key} is not set', config)

    def test_generated_lock(self):
        lock = (ROOT / 'dependencies.lock').read_text()
        self.assertRegex(lock, r'(?m)^    version: 6\.1\.1$')
        self.assertRegex(lock, r'(?m)^version: 3\.0\.0$')
        self.assertRegex(lock, r'(?m)^target: esp32$')

    def test_direct_drivers(self):
        for component in ['btstack', 'controller_transport']:
            cmake = (ROOT / 'components' / component / 'CMakeLists.txt').read_text()
            self.assertIn('esp_driver_uart', cmake)
            self.assertIn('esp_driver_gpio', cmake)
        btstack = (ROOT / 'components/btstack/CMakeLists.txt').read_text()
        self.assertIn('"btstack_audio_esp32_v5.c" "es8388.c"', btstack)

    def test_controller_contract(self):
        code = (ROOT / 'components/controller_transport/controller_transport.c').read_text()
        for invariant in ['HEARTBEAT_PERIOD_MS = 100', 'SEND_PERIOD_MS = 50',
                          'CONTROLLER_UART_BAUD = 115200',
                          'CONTROLLER_UART_TX_PIN = GPIO_NUM_25',
                          'CONTROLLER_UART_RX_PIN = GPIO_NUM_26',
                          'SNAPSHOT_PAYLOAD_LEN = 26', 'FRAME_VERSION = 0x01']:
            self.assertIn(invariant, code)

    def test_idf6_handshake_lifecycle(self):
        config = (ROOT / 'sdkconfig').read_text()
        for name in ['PRE', 'POST']:
            self.assertIn(f'CONFIG_HTTPD_WS_{name}_HANDSHAKE_CB_SUPPORT=y', config)
        code = (ROOT / 'components/network/bridge_network.c').read_text()
        self.assertIn('.ws_pre_handshake_cb = ws_pre_handshake', code)
        self.assertIn('.ws_post_handshake_cb = ws_post_handshake', code)
        self.assertNotIn('BRIDGE_POST_HANDSHAKE_DELAY_MS', code)
