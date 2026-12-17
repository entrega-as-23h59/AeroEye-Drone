import json
import os
import threading
import uuid
from enum import Enum
from time import sleep

import requests
from PIL import Image
from pyzbar.pyzbar import decode

from sensorManager import SensorManager
from tokenManager import TokenManager
from tools import print_error, print_info, print_warning


class DetectedType(Enum):
    # visual
    SMOKE = "smoke"
    OIL_LEAK = "oil_leak"

    # sensors
    TEMPERATURE = "temperature"
    NOISE = "noise"


class DetectionManager:
    def __init__(
            self,
            sensor_manager: SensorManager,
            token_manager: TokenManager | None,
            model_path: str,
            time_between_calls: float = 1.0,
            photo_path: str | None = "/dev/shm/aeroeye/latest_frame.jpg",
    ):
        self.model_path = model_path
        self.time_between_calls = time_between_calls
        self.photo_path = photo_path
        self.sensor_manager = sensor_manager
        self.token_manager = token_manager
        self._anomalies_cell = []
        self._max_anomalies_on_cell = 3
        self._min_to_detect_on_anomalies_cell = 2
        self._min_confidence = 0.8
        self._pending_data_json = "./pending_data.json"
        self._lock = threading.RLock()

        print_info(
            f"DetectionManager initialized with model_path='{self.model_path}', "
            f"time_between_calls={self.time_between_calls:.1f}s, "
            f"photo_path='{self.photo_path}', "
        )

    def start_main_loop(self):
        print_info(f"Detection loop started (every {self.time_between_calls:.1f}s).")
        while True:
            sleep(self.time_between_calls)
            print_info("--- detection cycle ---")

            qr = self._read_qr_code()

            if qr is None:
                self._check_pending_data()
                continue

            img_path = None
            if self.photo_path:
                try:
                    image_dir = "./pending_images"
                    os.makedirs(image_dir, exist_ok=True)
                    img_path = os.path.abspath(
                        os.path.join(image_dir, f"{uuid.uuid4().hex}.jpg")
                    )
                    with Image.open(self.photo_path) as img:
                        img.convert("RGB").save(img_path, format="JPEG")
                except OSError as e:
                    print_error(f"Could not save image for telemetry: {e}")
                    img_path = None

            ai_res = self.get_ai_results()

            confirmed_visual_anomalies = []
            if ai_res is not None:
                visual_anomalies = self._parse_ai_results(ai_res)
                if self._add_to_anomalies_cell(visual_anomalies, int(qr.split('_')[-1])):
                    confirmed_visual_anomalies = visual_anomalies

            sensor_data = self._get_sensors_data()

            self._check_pending_data()

            self._send_data(qr, confirmed_visual_anomalies, sensor_data, img_path)

    def get_ai_results(self) -> list[dict] | None:
        """
        Returns a list of dictionaries with the AI detection results.
        """

        if self.photo_path is None:
            print_warning("No photo_path is configured.")
            return None

        # TODO: run the TFLite model on self.photo_path.

        # example return
        results = [
            {
                "label": "oil_leak",
                "confidence": 0.45,
            },
            {
                "label": "smoke",
                "confidence": 0.84,
            },
        ]
        print_info(f"AI results: {results}")
        return results

    def _parse_ai_results(self, results: list[dict]) -> list[DetectedType]:
        anomalies = []

        for result in results:
            label = result.get("label")
            confidence = result.get("confidence", 0)

            if label is None:
                print_warning(f"Ignoring AI result without a label: {result}")
                continue

            if confidence < self._min_confidence:
                print_info(
                    f"Ignoring '{label}' (confidence {confidence:.2f} "
                    f"< {self._min_confidence:.2f})."
                )
                continue

            if label == DetectedType.SMOKE.value:
                anomalies.append(DetectedType.SMOKE)
                print_info(f"Visual anomaly detected: {label} ({confidence:.2f}).")
            elif label == DetectedType.OIL_LEAK.value:
                anomalies.append(DetectedType.OIL_LEAK)
                print_info(f"Visual anomaly detected: {label} ({confidence:.2f}).")
            else:
                print_warning(f"Unknown AI label: {label}")

        return anomalies

    def _get_sensors_data(self):
        print_info("Collecting sensor data...")
        sensor_data = {
            "temperature": self.sensor_manager.get_temperature(2),
            "noise": self.sensor_manager.get_sound(2),
        }
        print_info(f"Sensor data: {sensor_data}")
        return sensor_data

    def _read_qr_code(self) -> str | None:
        if self.photo_path is None:
            print_warning("No photo_path configured; skipping QR scan.")
            return None

        if not os.path.exists(self.photo_path):
            print_warning(f"Photo '{self.photo_path}' not found; waiting for the camera.")
            return None

        try:
            img = Image.open(self.photo_path)
            decoded_objects = decode(img)
        except (OSError, ValueError) as e:
            print_error(f"Could not read QR code from '{self.photo_path}': {e}")
            return None

        codes = [
            obj.data.decode("utf-8", errors="replace")
            for obj in decoded_objects
            if obj.type == "QRCODE"
        ]

        if not codes:
            print_info("No QR code found in the current frame.")
            return None

        if len(codes) > 1:
            print_warning(f"Multiple QR codes found, using the first one: {codes}")

        print_info(f"QR code detected: {codes[0]}")
        return codes[0]

    def _send_data(
            self,
            qr: str | None,
            visual_anomalies: list[DetectedType] | None,
            sensor_data: dict,
            img_path: str | None = None
    ) -> dict | None:
        payload = {
            "qr": qr,
            "visual_anomalies": (
                [item.value for item in visual_anomalies] if visual_anomalies else []
            ),
            "sensor_data": sensor_data,
        }
        pending_data = {**payload, "image_path": img_path}

        print_info(
            "Backend payload:\n"
            + json.dumps(payload, indent=2, ensure_ascii=False)
        )

        if self.token_manager is None:
            print_error("Backend enabled but no TokenManager is available.")
            return None

        url = f"{self.token_manager.api_url.rstrip('/')}/api/telemetry"
        print_info(f"Sending telemetry to {url}...")

        try:
            token = self.token_manager.get_token()
        except Exception as e:
            print_error(f"Could not get an access token: {e}")
            self._store_pending_data(pending_data)
            return None

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        try:
            if img_path:
                with open(img_path, "rb") as image_file:
                    response = requests.post(
                        url,
                        data={
                            "qr": qr or "",
                            "visual_anomalies": json.dumps(
                                payload["visual_anomalies"]
                            ),
                            "sensor_data": json.dumps(sensor_data),
                        },
                        files={
                            "image": (
                                os.path.basename(img_path),
                                image_file,
                                "image/jpeg",
                            )
                        },
                        headers={
                            key: value
                            for key, value in headers.items()
                            if key.lower() != "content-type"
                        },
                        timeout=10,
                    )
            else:
                response = requests.post(
                    url, json=payload, headers=headers, timeout=10
                )
            response.raise_for_status()
            print_info(f"Telemetry sent successfully (HTTP {response.status_code}).")
            if img_path:
                try:
                    os.remove(img_path)
                except FileNotFoundError:
                    pass
            return response.json() if response.content else {}
        except (requests.RequestException, OSError) as e:
            print_warning(f"Failed to send data to server: {e}. Storing data locally.")
            self._store_pending_data(pending_data)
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

            print_info(f"Retrying {len(pending_data)} pending telemetry item(s)...")

            for data in pending_data[:]:
                qr = data.get("qr")
                visual_anomalies = [
                    DetectedType(item) for item in data.get("visual_anomalies", [])
                ]
                sensor_data = data.get("sensor_data", {})
                img_path = data.get("image_path")

                response = self._send_data(
                    qr, visual_anomalies, sensor_data, img_path
                )

                if response is not None:
                    pending_data.remove(data)
                    print_info("Pending telemetry item sent.")

            with open(self._pending_data_json, "w") as f:
                json.dump(pending_data, f, indent=4)

            print_info(f"{len(pending_data)} pending telemetry item(s) remaining.")

    def _store_pending_data(self, data: dict):
        with self._lock:
            try:
                with open(self._pending_data_json, "r") as f:
                    pending_data = json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                pending_data = []

            pending_data.append(data)
            print_warning(f"Stored telemetry locally ({len(pending_data)} pending).")

            with open(self._pending_data_json, "w") as f:
                json.dump(pending_data, f, indent=4)

    def _add_to_anomalies_cell(self, anomalies: list[DetectedType], machine: int):
        if not anomalies:
            return False

        anomaly_group = frozenset(anomalies)

        with self._lock:
            self._anomalies_cell.append([machine, list(anomalies)])
            if len(self._anomalies_cell) > self._max_anomalies_on_cell:
                self._anomalies_cell.pop(0)

            print_info(
                f"Anomalies '{', '.join(anomaly.value for anomaly in anomalies)}' "
                "added to anomalies cell."
            )

            anomaly_count = sum(
                1
                for cell_machine, cell_anomalies in self._anomalies_cell
                if cell_machine == machine
                and frozenset(cell_anomalies) == anomaly_group
            )

            if anomaly_count >= self._min_to_detect_on_anomalies_cell:
                anomaly_names = ", ".join(
                    anomaly.value for anomaly in anomaly_group
                )
                print_info(
                    f"Anomalies '{anomaly_names}' detected {anomaly_count} "
                    f"times for machine '{machine}' in anomalies cell."
                )
                self._anomalies_cell = [
                    item
                    for item in self._anomalies_cell
                    if not (
                        item[0] == machine
                        and frozenset(item[1]) == anomaly_group
                    )
                ]
                return True

            return False
