import os
import subprocess
from time import monotonic, sleep
import board
import adafruit_dht
from gpiozero import DigitalInputDevice


class SensorManager:
    MAX_PULSOS_ESPERADOS = 80  # Adjust this value according to the maximum noise

    def __init__(self, camera: str = "video0"):
        self.temperature_sensor = adafruit_dht.DHT11(board.D4)
        self.noise_sensor = DigitalInputDevice(17)
        self.camera = camera
        self._last_temperature: float | None = None

    def get_temperature(self, measure_time: float = 2.0) -> float | None:
        """
        Returns the average temperature over `measure_time` seconds, or None if no new readings are available.
        """
        if self.temperature_sensor is None:
            return None

        start = monotonic()
        readings = []

        while True:
            try:
                temp = self.temperature_sensor.temperature
                if temp is not None:
                    readings.append(float(temp))
                    self._last_temperature = float(temp)
            except RuntimeError:
                pass

            if (monotonic() - start) >= measure_time:
                break
            sleep(.5)

        if readings:
            return round(sum(readings) / len(readings), 1)
        return None

    def get_sound(self, measure_time: float = 0.5) -> dict:
        """
        Returns a dictionary with the number of pulses, percentage of maximum expected pulses,
        and estimated sound level in decibels (40–95 dB).
        """
        if self.noise_sensor is None:
            return {"pulses": 0, "percent": 0, "db": 0}

        start = monotonic()
        pulsos = 0
        estado_anterior = self.noise_sensor.value

        while (monotonic() - start) < measure_time:
            estado_atual = self.noise_sensor.value
            if estado_atual != estado_anterior:
                pulsos += 1
                estado_anterior = estado_atual
            sleep(0.001)

        max_pulsos = self.MAX_PULSOS_ESPERADOS * (measure_time / 0.5)
        percentagem = min(100, int((pulsos / max_pulsos) * 100)) if max_pulsos > 0 else 0
        db_estimado = int(40 + (percentagem / 100) * 55)

        return {
            "pulses": pulsos,
            "percent": percentagem,
            "db": db_estimado,
        }

    def get_photo(self) -> str | None:
        shm_dir = "/dev/shm/aeroeye"
        os.makedirs(shm_dir, exist_ok=True)
        frame_path = os.path.join(shm_dir, "latest_frame.jpg")

        cmd = [
            "ffmpeg",
            "-loglevel", "error",
            "-f", "v4l2",
            "-input_format", "mjpeg",
            "-video_size", "1280x720",
            "-framerate", "30",
            "-i", f"/dev/{self.camera}",
            "-frames:v", "1",
            "-q:v", "3",
            "-y", frame_path,
        ]

        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            return frame_path
        except subprocess.CalledProcessError as e:
            print(f"[!] FFmpeg failed (exit code {e.returncode}): {e.stderr.strip()}")
            return None
        except FileNotFoundError:
            print("[!] FFmpeg binary not found on system.")
            return None

    def close(self):
        """Cleanly releases GPIO and DHT11 hardware resources on exit."""
        if self.temperature_sensor is not None:
            self.temperature_sensor.exit()
        if self.noise_sensor is not None:
            self.noise_sensor.close()