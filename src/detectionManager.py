from tools import print_warning
from enum import Enum
from time import sleep
from PIL import Image
from pyzbar.pyzbar import decode
import requests
import json
import threading

from sensorManager import SensorManager
from tokenManager import TokenManager


class DetectedType(Enum):
    # visual
    SMOKE = "smoke"
    OIL_LEAK = "oil_leak"

    # sensors
    TEMPERATURE = "temperature"
    NOISE = "noise"


class DetectionManager:
    def __init__(self, sensor_manager: SensorManager, token_manager: TokenManager, model_path: str, time_between_calls: float = 1.0,
                 photo_path: str | None = "/dev/shm/aeroeye", ):
        self.model_path = model_path
        self.time_between_calls = time_between_calls
        self.photo_path = photo_path
        self.sensor_manager = sensor_manager
        self.token_manager = token_manager
        self._anomalies_cell = []
        self._min_confidence = 0.8
        self._pending_data_json = "./pending_data.json"
        self._lock = threading.Lock()


    def start_main_loop(self):
        while True:
            sleep(self.time_between_calls)

            qr = self._read_qr_code()

            if qr is None:
                self._check_pending_data()
                continue

            ai_res = self.get_ai_results()

            visual_anomalies = None
            if ai_res is not None:
                visual_anomalies = self._parse_ai_results(ai_res)

            sensor_data = self._get_sensors_data()

            self._check_pending_data()
            self._send_data(qr, visual_anomalies, sensor_data)

    def get_ai_results(self) -> list[dict] | None:
        """
        Returns a list of dictionaries with the AI detection results.
        """
        if self.photo_path is None:
            return None

        # TODO

        # example return
        return [
            {
                "label": "oil_leak",
                "confidence": 0.45
            },
            {
                "label": "smoke",
                "confidence": 0.84
            }
        ]

    def _parse_ai_results(self, results: list[dict]) -> list[DetectedType]:
        anomalies = []

        for result in results:
            label = result.get("label")
            confidence = result.get("confidence", 0)

            if label is None:
                continue

            if confidence < self._min_confidence:
                continue

            if label == DetectedType.SMOKE.value:
                anomalies.append(DetectedType.SMOKE)
            elif label == DetectedType.OIL_LEAK.value:
                anomalies.append(DetectedType.OIL_LEAK)

        return anomalies


    def _get_sensors_data(self):
        return {
            "temperature": self.sensor_manager.get_temperature(2),
            "noise": self.sensor_manager.get_sound(2),
        }

    def _read_qr_code(self) -> str | None:
        img = Image.open(self.photo_path)
        decoded_objects = decode(img)
        return [obj.data.decode("utf-8") for obj in decoded_objects if obj.type == "QRCODE"]

    def _send_data(self, qr: str | None, visual_anomalies: list[DetectedType] | None, sensor_data: dict) -> dict | None:
        url = r"http://example.com/api/telemetry"
        token = self.token_manager.get_token()

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        payload = {
            "qr": qr,
            "visual_anomalies": [item.value for item in visual_anomalies] if visual_anomalies else [],
            "sensor_data": sensor_data,
        }

        try:
            response = requests.post(url, json=payload, headers=headers, timeout=10)
            response.raise_for_status()
            return response.json() if response.content else None
        except requests.RequestException as e:
            print_warning(f"Failed to send data to server: {e}. Storing data locally.")
            self._store_pending_data(payload)
            return None


    def _check_pending_data(self):
        with self._lock:
            try:
                with open(self._pending_data_json, "r") as f:
                    pending_data = json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                pending_data = []

            if not pending_data:
                return

            for data in pending_data[:]:
                qr = data.get("qr")
                visual_anomalies = [DetectedType(item) for item in data.get("visual_anomalies", [])]
                sensor_data = data.get("sensor_data", {})

                response = self._send_data(qr, visual_anomalies, sensor_data)

                if response is not None:
                    pending_data.remove(data)

            with open(self._pending_data_json, "w") as f:
                json.dump(pending_data, f, indent=4)

    def _store_pending_data(self, data: dict):
        with self._lock:
            try:
                with open(self._pending_data_json, "r") as f:
                    pending_data = json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                pending_data = []

            pending_data.append(data)

            with open(self._pending_data_json, "w") as f:
                json.dump(pending_data, f, indent=4)
