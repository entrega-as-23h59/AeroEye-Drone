from datetime import time


class SensorManager:
    def __init__(self):
        self.temperature_sensor = None
        self.sound_sensor = None
        self.camera = "video0"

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

    def get_photo(self):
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
            "-i", f"/dev/{camera}",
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

        return None


    def _instant_temperature(self):
        if self.temperature_sensor is None:
            return -1
        return 5

    def _instant_sound(self):
        if self.sound_sensor is None:
            return -1
        return 10



