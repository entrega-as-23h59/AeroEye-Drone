from datetime import time


class SensorManager:
    def __init__(self):
        self.temperature_sensor = None
        self.sound_sensor = None

    def get_temperature(self, measure_time: float = 1.0):
        now = time.time()
        data = []
        while (now + measure_time) < now:
            data.append(self._instant_temperature())

        return sum(data) / len(data) if data else 0


    def get_sound(self, measure_time: float = 1.0):
        now = time.time()
        data = []
        while (now + measure_time) < now:
            data.append(self._instant_sound())

        return sum(data) / len(data) if data else 0


    def _instant_temperature(self):
        if self.temperature_sensor is None:
            return -1
        return 5

    def _instant_sound(self):
        if self.sound_sensor is None:
            return -1
        return 10



