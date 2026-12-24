from requests import request
import os
import subprocess
import sys
import threading
from pathlib import Path
from time import sleep

from dotenv import dotenv_values

from initialSetup import InitialSetup
from tokenManager import AuthRevokedError, TokenManager
from sensorManager import SensorManager
from detectionManager import DetectionManager
from tools import print_error, print_info, print_warning

DOTENV_PATH = str(Path(__file__).resolve().parent.parent / ".env")
REQUIRED_KEYS = ("API_URL", "REFRESH_TOKEN")


def run_camera(token_manager: TokenManager | None):
    print_info("Starting camera stream...")
    shm_dir = "/dev/shm/aeroeye"
    os.makedirs(shm_dir, exist_ok=True)
    frame_path = os.path.join(shm_dir, "latest_frame.jpg")

    token = token_manager.get_token() if token_manager else None

    if not token:
        print_error("Could not obtain access token for camera stream.")
        return

    url = f"{token_manager.api_url.rstrip('/')}/api/drones/stream"
    response = request("GET", url, headers={"Authorization": f"Bearer {token}"})

    if response.status_code != 200:
        print_error("Could not get RTSP URL for camera stream.")
        return

    id = response.json().get("drone_id")
    if not id:
        print_error("Could not extract RTSP URL from the API response.")
        return

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel", "error",
        "-stats",
        "-f", "v4l2",
        "-input_format", "mjpeg",
        "-video_size", "1280x720",
        "-framerate", "15",
        "-i", "/dev/video0",
        "-filter_complex",
        (
            "[0:v]split=2[v_webrtc][v_ai];"
            "[v_webrtc]v360=flat:equirect:ih_fov=120:iv_fov=85:w=1280:h=640:interp=linear,format=yuv420p[out_webrtc];"
            "[v_ai]fps=1,format=yuv420p[out_ai]"
        ),
        "-map", "[out_webrtc]",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-g", "15",
        "-keyint_min", "15",
        "-sc_threshold", "0",
        "-b:v", "1500k",
        "-maxrate", "1500k",
        "-bufsize", "1500k",
        "-rtsp_transport", "tcp",
        "-f", "rtsp",
        f"rtsp://127.0.0.1:8554/drone{id}?token={token}",
        "-map", "[out_ai]",
        "-q:v", "3",
        "-update", "1",
        "-y", frame_path,
    ]

    # FFmpeg is noisy and its output would flood the application log. Keep the
    # console clean and only report whether the process exited unexpectedly.
    print_info("Camera stream started (ffmpeg output suppressed).")
    result = subprocess.run(
        cmd,
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode == 0:
        print_info("Camera stream stopped.")
    else:
        print_warning(f"Camera stream (ffmpeg) exited with code {result.returncode}.")


def run_detection(token_manager: TokenManager | None):
    print_info("Starting sensor/detection loop...")

    sensor_manager = SensorManager()
    detector_manager = DetectionManager(
        sensor_manager=sensor_manager,
        token_manager=token_manager,
        model_path="model.tflite",
        time_between_calls=1.0,
    )

    detector_manager.start_main_loop()


def get_valid_env() -> dict[str, str] | None:
    print_info("Validating .env file...")
    if os.path.isdir(DOTENV_PATH):
        print_error(
            f"{DOTENV_PATH} is a directory, not a file. "
            f"Move it away (e.g. `mv {DOTENV_PATH} {DOTENV_PATH}.bak`) and re-run setup."
        )
        return None
    vals = dotenv_values(DOTENV_PATH)
    for key in REQUIRED_KEYS:
        value = vals.get(key)
        if not value or not value.strip():
            print_warning(f"Missing required key '{key}' in {DOTENV_PATH}.")
            return None
    return {k: v.strip() for k, v in vals.items() if v is not None}


def detect_wifi_interface(default: str = "wlan0") -> str:
    try:
        out = subprocess.check_output(
            ["nmcli", "-t", "-f", "DEVICE,TYPE", "device"],
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return default

    for line in out.splitlines():
        device, _, device_type = line.partition(":")
        if device_type == "wifi" and device:
            return device
    return default


def init_token_manager(env: dict[str, str]) -> TokenManager | None | bool:
    print_info("Initializing TokenManager...")
    token_manager = TokenManager(
        api_url=env["API_URL"],
        refresh_token=env["REFRESH_TOKEN"],
        env_path=DOTENV_PATH,
    )
    try:
        token_manager.get_token()
    except AuthRevokedError as e:
        print_error(f"Refresh token rejected: {e}")
        return None
    except Exception as e:
        print_error(f"Could not refresh the access token: {e}")
        return False
    return token_manager


def prepare(interface: str) -> TokenManager | None:
    for attempt in range(2):
        env = get_valid_env()
        if env is not None:
            print_info("Validating refresh token...")
            token_manager = init_token_manager(env)
            if isinstance(token_manager, TokenManager):
                return token_manager
            if token_manager is False:
                return None
            print_warning("Invalid refresh token.")
        else:
            print_warning("Missing or invalid .env file.")

        if attempt == 0:
            print_warning("Running initial setup...")
            InitialSetup(dotenv_path=DOTENV_PATH, interface=interface).run()
        else:
            print_error("Initial setup did not produce valid credentials.")
    return None


def main(interface: str | None = None):
    interface = interface or detect_wifi_interface()
    print_info(f"Using Wi-Fi interface: {interface}")

    token_manager = prepare(interface)
    if token_manager is None:
        return

    cam_thread = threading.Thread(target=run_camera, args=(token_manager,), daemon=True)
    sleep(1)
    detection_thread = threading.Thread(target=run_detection, args=(token_manager,), daemon=True)

    cam_thread.start()
    detection_thread.start()

    cam_thread.join()
    detection_thread.join()


if __name__ == "__main__":
    main()
