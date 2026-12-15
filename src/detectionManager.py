from enum import Enum
from time import sleep

from sensorManager import SensorManager


class DetectedType(Enum):
    CHAIR = "chair"
    BACKPACK = "backpack"
    PC = "pc"
    EXTINGUISHER = "extinguisher"
    SMOKE = "smoke"
    OIL_LEAK = "oil_leak"

    TYPE_MACHINES = {CHAIR, BACKPACK, PC, EXTINGUISHER}
    TYPE_ANOMALIES = {SMOKE, OIL_LEAK}


class DetectionManager:
    def __init__(self, sensor_manager: SensorManager, model_path: str, time_between_calls: float = 1.0,
                 photo_path: str | None = "/dev/shm/aeroeye", ):
        self.model_path = model_path
        self.time_between_calls = time_between_calls
        self.photo_path = photo_path
        self.sensor_manager = sensor_manager
        self._anomalies_cell = []

    def start_main_loop(self):
        while True:
            sleep(self.time_between_calls)

            res = self.get_ai_results()
            if res is None:
                continue

            parsed = self._parse_ai_results(res)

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
                "label": "chair",
                "confidence": 0.92
            },
            {
                "label": "smoke",
                "confidence": 0.84
            }
        ]

    def _parse_ai_results(self, results: list[dict]) -> dict:
        machine_detected = []
        anomalies = []

        def _add_to_results(label, confidence):
            if confidence < 0.8:
                return

            for type in DetectedType.TYPE_MACHINES.value:
                if type == label:
                    if len(machine_detected) >= 1:
                        if machine_detected[-1]["confidence"] > confidence:
                            break

                    machine_detected.append([label, confidence])
                    break

            for type in DetectedType.TYPE_ANOMALIES.value:
                if type == label:
                    anomalies.append([label, confidence])
                    break

        for result in results:
            label = result.get("label")
            confidence = result.get("confidence", 0)

            if label is None:
                continue

            _add_to_results(label, confidence)


        return {
            "machine": machine_detected,
            "anomalies": anomalies
        }


    def _associate_anomalies(self):
        pass
