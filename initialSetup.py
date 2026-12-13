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
from dotenv import set_key

from tools import print_error, print_info, print_warning

SERVICE_UUID = "A07498CA-AD5B-474E-940D-16F1FBE7E8CD"
CHAR_UUID = "51FF12BB-3ED8-46E5-B4F9-D64E2FEC021B"
STATUS_UUID = "9F1D3C2A-6B4E-4A7D-8C1F-2E5B9A0D7C34"

# Payload framing: 4-byte big-endian length followed by that many UTF-8 bytes.
# A zero-length frame is a reset: it clears any half-received frame.
RESET_FRAME = b"\x00\x00\x00\x00"
MAX_FRAME_SIZE = 8192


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
        self._rx_buffer = bytearray()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: BlessServer | None = None
        self._status_char: BlessGATTCharacteristic | None = None

    def _run_quiet(self, *cmd: str, timeout: float = 10):
        try:
            subprocess.run(
                cmd,
                stderr=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def _prepare_bluetooth(self):
        # Must run at the start of every provisioning session: cleanup powers
        # the adapter down, so re-enable it here if setup is needed again.
        if shutil.which("rfkill"):
            self._run_quiet("rfkill", "unblock", "bluetooth")
        if shutil.which("bluetoothctl"):
            self._run_quiet("bluetoothctl", "power", "on")
            self._run_quiet("bluetoothctl", "discoverable", "on")
            self._run_quiet("bluetoothctl", "pairable", "on")

    def _cleanup_bluetooth(self):
        # Stop advertising and power the adapter down after provisioning.
        if shutil.which("bluetoothctl"):
            self._run_quiet("bluetoothctl", "discoverable", "off")
            self._run_quiet("bluetoothctl", "pairable", "off")
            self._run_quiet("bluetoothctl", "power", "off")
        if shutil.which("rfkill"):
            self._run_quiet("rfkill", "block", "bluetooth")

    def _save_env(self, data: dict):
        # .env only holds the API URL and refresh token. The access token stays
        # in memory and Wi-Fi credentials are stored by NetworkManager.
        api_url = str(data.get("u") or "").strip()
        refresh_token = str(data.get("r") or "").strip()

        fields = {
            "API_URL": api_url,
            "REFRESH_TOKEN": refresh_token,
        }

        tmp_path = f"{self.dotenv_path}.tmp"
        try:
            # set_key handles quoting so values containing '#', spaces or
            # quotes survive a dotenv round-trip.
            with open(tmp_path, "w", encoding="utf-8"):
                pass
            for key, value in fields.items():
                set_key(tmp_path, key, value, quote_mode="always")
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.dotenv_path)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def _connect_wifi(self, wifi_ssid: str, wifi_password: str) -> bool:
        print_info(f"Connecting to Wi-Fi '{wifi_ssid}'...")
        try:
            subprocess.run(
                ["nmcli", "connection", "delete", wifi_ssid],
                stderr=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                timeout=15,
            )
            subprocess.run(
                ["nmcli", "device", "wifi", "rescan", "ifname", self.interface],
                stderr=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                timeout=20,
            )

            cmd = [
                "nmcli",
                "--wait",
                "30",
                "device",
                "wifi",
                "connect",
                wifi_ssid,
                "ifname",
                self.interface,
            ]
            if wifi_password:
                cmd.extend(["password", wifi_password])

            result = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip()
                print_error(f"Wi-Fi connection failed: {detail}")
                return False

            print_info(f"Connected to Wi-Fi '{wifi_ssid}'.")
            return True
        except (OSError, subprocess.SubprocessError) as e:
            print_error(f"Wi-Fi connection failed: {e}")
            return False

    def _publish(self, text: str):
        """Publish a status string, safely from any thread."""
        loop = self._loop
        if loop is None or not loop.is_running():
            self._set_status(text)
            return
        loop.call_soon_threadsafe(self._set_status, text)

    def _set_status(self, text: str):
        if self._status_char is None or self._server is None:
            return
        try:
            self._status_char.value = bytearray(text.encode("utf-8"))
            self._server.update_value(SERVICE_UUID, STATUS_UUID)
        except Exception as e:
            print_warning(f"Could not publish BLE status: {e}")

    def _on_write(self, characteristic: BlessGATTCharacteristic, value: bytearray, **kwargs):
        data = bytes(value)
        # The web page sends a zero-length frame before every attempt so a
        # previous half-written frame cannot corrupt this one.
        if data.startswith(RESET_FRAME):
            self._rx_buffer.clear()
            data = data[len(RESET_FRAME) :]
            self._publish("idle")
        self._rx_buffer.extend(data)
        self._drain_buffer()

    def _on_read(self, characteristic: BlessGATTCharacteristic) -> bytearray:
        if str(characteristic.uuid).upper() == STATUS_UUID.upper():
            return bytearray(characteristic.value)
        return bytearray()

    def _drain_buffer(self):
        while self._rx_buffer:
            # Backwards compatibility: an unframed JSON object.
            if self._rx_buffer[:1] == b"{":
                raw = bytes(self._rx_buffer)
                try:
                    json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    if len(raw) > MAX_FRAME_SIZE:
                        self._rx_buffer.clear()
                        self._publish("error:frame-too-large")
                    return
                self._rx_buffer.clear()
                self._submit(raw)
                continue

            if len(self._rx_buffer) < 4:
                return

            length = int.from_bytes(self._rx_buffer[:4], "big")
            if length == 0 or length > MAX_FRAME_SIZE:
                self._rx_buffer.clear()
                self._publish("error:bad-frame")
                return
            if len(self._rx_buffer) < 4 + length:
                return

            raw = bytes(self._rx_buffer[4 : 4 + length])
            del self._rx_buffer[: 4 + length]
            self._submit(raw)

    def _submit(self, raw: bytes):
        self._publish("received")
        loop = self._loop
        if loop is not None and loop.is_running():
            # Wi-Fi setup blocks; keep the BLE event loop responsive.
            loop.run_in_executor(None, self._process_payload, raw)
        else:
            self._process_payload(raw)

    def _process_payload(self, raw: bytes):
        try:
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Payload must be a JSON object")

            api_url = str(data.get("u") or "").strip()
            wifi_ssid = str(data.get("w") or "").strip()
            wifi_password = str(data.get("c") or "")
            refresh_token = str(data.get("r") or "").strip()

            if not api_url or not wifi_ssid or not refresh_token:
                raise ValueError("Missing required keys ('u', 'w', or 'r')")

            self._publish("wifi:connecting")
            if not self._connect_wifi(wifi_ssid, wifi_password):
                self._publish("error:wifi")
                return

            # Only credentials go to .env; the Wi-Fi connection itself was
            # already created by nmcli/NetworkManager.
            self._save_env(data)
            self._publish("ok")
            self._done_event.set()
        except Exception as e:
            print_error(f"BLE provisioning error: {e}")
            self._publish(f"error:{str(e)[:80]}")

    async def _serve_ble(self):
        self._prepare_bluetooth()
        self._loop = asyncio.get_running_loop()

        # BlueZ can take a moment to power the adapter back up after cleanup.
        await asyncio.sleep(1.0)

        server: BlessServer | None = None
        started = False
        try:
            server = BlessServer(name=self.device_name)
            self._server = server
            server.write_request_func = self._on_write
            server.read_request_func = self._on_read

            await server.add_new_service(SERVICE_UUID)
            await server.add_new_characteristic(
                SERVICE_UUID,
                CHAR_UUID,
                GATTCharacteristicProperties.write | GATTCharacteristicProperties.write_without_response,
                None,
                GATTAttributePermissions.writeable,
            )
            await server.add_new_characteristic(
                SERVICE_UUID,
                STATUS_UUID,
                GATTCharacteristicProperties.read | GATTCharacteristicProperties.notify,
                bytearray(b"idle"),
                GATTAttributePermissions.readable,
            )
            self._status_char = server.get_characteristic(STATUS_UUID)

            await server.start()
            started = True
            print_info(f"BLE pairing mode active! Advertising as '{self.device_name}'...")

            while not self._done_event.is_set():
                await asyncio.sleep(0.25)
        finally:
            # Give the phone a moment to receive the final status notification.
            if self._done_event.is_set():
                await asyncio.sleep(1.0)
            if server is not None and started:
                try:
                    await server.stop()
                except Exception as e:
                    print_warning(f"Could not stop BLE server cleanly: {e}")
            # Always power Bluetooth back down, even if startup failed.
            self._cleanup_bluetooth()
            self._server = None
            self._status_char = None
            print_info("BLE pairing closed.")

    def run(self):
        self._done_event.clear()
        self._rx_buffer = bytearray()
        self._status_char = None
        asyncio.run(self._serve_ble())
