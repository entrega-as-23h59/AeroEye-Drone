import asyncio
import json
import os
import shutil
import subprocess
import threading
from bless import (
    BlessGATTCharacteristic,
    BlessServer,
    GATTAttributePermissions,
    GATTCharacteristicProperties,
)

SERVICE_UUID = "A07498CA-AD5B-474E-940D-16F1FBE7E8CD"
CHAR_UUID = "51FF12BB-3ED8-46E5-B4F9-D64E2FEC021B"


class InitialSetup:
    def __init__(
        self,
        dotenv_path: str,
        interface: str = "wlan0",
        device_name: str = "AeroEye-Setup",
    ):
        self.dotenv_path = dotenv_path
        self.interface = interface
        self.device_name = device_name
        self._done_event = threading.Event()
        self._rx_buffer = ""

    def _prepare_bluetooth(self):
        if shutil.which("rfkill"):
            subprocess.run(["rfkill", "unblock", "bluetooth"], stderr=subprocess.DEVNULL)
        if shutil.which("bluetoothctl"):
            subprocess.run(["bluetoothctl", "power", "on"], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            subprocess.run(["bluetoothctl", "discoverable", "on"], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            subprocess.run(["bluetoothctl", "pairable", "on"], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    def _cleanup_bluetooth(self):
        if shutil.which("bluetoothctl"):
            subprocess.run(["bluetoothctl", "discoverable", "off"], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    def _save_env(self, data: dict):
        api_url = str(data.get("u", "")).strip()
        wifi_ssid = str(data.get("w", "")).strip()
        wifi_password = str(data.get("c", "")).strip()
        access_token = str(data.get("t", "")).strip()
        refresh_token = str(data.get("r", "")).strip()
        expires_in = int(data.get("e", 900))

        tmp_path = f"{self.dotenv_path}.tmp"
        with open(tmp_path, "w") as f:
            f.write(
                f"API_URL={api_url}\n"
                f"ACCESS_TOKEN={access_token}\n"
                f"REFRESH_TOKEN={refresh_token}\n"
                f"EXPIRES_IN={expires_in}\n"
                f"WIFI_SSID={wifi_ssid}\n"
                f"WIFI_PASSWORD={wifi_password}\n"
            )
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self.dotenv_path)

    def _connect_wifi(self, wifi_ssid: str, wifi_password: str):
        print(f"[+] Connecting to Wi-Fi '{wifi_ssid}'...")
        subprocess.run(["nmcli", "connection", "delete", wifi_ssid], stderr=subprocess.DEVNULL)
        subprocess.run(["nmcli", "device", "wifi", "rescan", "ifname", self.interface], stderr=subprocess.DEVNULL)

        cmd = ["nmcli", "device", "wifi", "connect", wifi_ssid, "ifname", self.interface]
        if wifi_password:
            cmd.extend(["password", wifi_password])
        subprocess.run(cmd, check=False)

    def _handle_payload(self, raw_text: str):
        data = json.loads(raw_text)

        api_url = str(data.get("u", "")).strip()
        wifi_ssid = str(data.get("w", "")).strip()
        wifi_password = str(data.get("c", "")).strip()
        refresh_token = str(data.get("r", "")).strip()

        if not api_url or not wifi_ssid or not refresh_token:
            raise ValueError("Missing required keys ('u', 'w', or 'r') in payload.")

        self._save_env(data)
        self._connect_wifi(wifi_ssid, wifi_password)
        self._done_event.set()

    def _on_write(self, characteristic: BlessGATTCharacteristic, value: bytearray, **kwargs):
        try:
            self._rx_buffer += value.decode("utf-8")
            candidate = self._rx_buffer.strip()
            if candidate.startswith("{") and candidate.endswith("}"):
                self._handle_payload(candidate)
                self._rx_buffer = ""
        except json.JSONDecodeError:
            pass
        except Exception as e:
            print(f"[!] BLE Provisioning error: {e}")
            self._rx_buffer = ""

    async def _serve_ble(self):
        self._prepare_bluetooth()

        server = BlessServer(name=self.device_name)
        server.write_request_func = self._on_write

        await server.add_new_service(SERVICE_UUID)
        await server.add_new_characteristic(
            SERVICE_UUID,
            CHAR_UUID,
            GATTCharacteristicProperties.write | GATTCharacteristicProperties.write_without_response,
            None,
            GATTAttributePermissions.writeable,
        )

        await server.start()
        print(f"[*] BLE Pairing mode active! Advertising as '{self.device_name}'...")

        try:
            while not self._done_event.is_set():
                await asyncio.sleep(0.25)
        finally:
            await server.stop()
            self._cleanup_bluetooth()
            print("[+] BLE Pairing closed.")

    def run(self):
        self._done_event.clear()
        self._rx_buffer = ""
        asyncio.run(self._serve_ble())