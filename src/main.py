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

# Local test mode: AI and backend are still under development, so both are
# disabled unless explicitly enabled. Use:
#   AEROEYE_ENABLE_AI=1 AEROEYE_ENABLE_BACKEND=1 .venv/bin/python src/main.py
# To run the camera/sensors without any .env or auth backend:
#   AEROEYE_SKIP_AUTH=1 .venv/bin/python src/main.py
ENABLE_AI = os.getenv("AEROEYE_ENABLE_AI", "0") == "1"
ENABLE_BACKEND = os.getenv("AEROEYE_ENABLE_BACKEND", "0") == "1"
SKIP_AUTH = os.getenv("AEROEYE_SKIP_AUTH", "0") == "1"


def run_camera(token_manager: TokenManager | None):
    print_info("Starting camera stream...")
    shm_dir = "/dev/shm/aeroeye"
    os.makedirs(shm_dir, exist_ok=True)
    frame_path = os.path.join(shm_dir, "latest_frame.jpg")

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-f", "v4l2",
        "-input_format", "mjpeg",
        "-video_size", "1280x720",
        "-framerate", "30",
        "-i", "/dev/video0",
        "-filter_complex",
        (
            "[0:v]split=2[v_webrtc][v_ai];"
            "[v_webrtc]v360=flat:equirect:ih_fov=120:iv_fov=85:h_fov=120:v_fov=85:w=426:h=302:interp=linear,"
            "pad=1280:640:(ow-iw)/2:(oh-ih)/2:color=black,format=yuv420p[out_webrtc];"
            "[v_ai]fps=1,format=yuv420p[out_ai]"
        ),
        "-map", "[out_webrtc]",
        "-c:v", "libvpx",
        "-deadline", "realtime",
        "-cpu-used", "8",
        "-threads", "4",
        "-slices", "4",
        "-lag-in-frames", "0",
        "-auto-alt-ref", "0",
        "-error-resilient", "1",
        "-g", "30",
        "-b:v", "1500k",
        "-maxrate", "1500k",
        "-bufsize", "1M",
        "-an",
        "-fflags", "nobuffer",
        "-flags", "low_delay",
        "-rtsp_transport", "tcp",
        "-f", "rtsp",
        "rtsp://127.0.0.1:8554/cam360",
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

def run_mediamtx():
    print_info("Starting MediaMTX server...")
    subprocess.run(["mediamtx"], check=False)


def run_detection(token_manager: TokenManager | None):
    backend_enabled = ENABLE_BACKEND and token_manager is not None

    print_info("Starting sensor/detection loop...")
    print_info(
        f"AI: {'enabled' if ENABLE_AI else 'disabled (local test mode)'} | "
        f"Backend: {'enabled' if backend_enabled else 'disabled (local test mode)'}"
    )
    print_info(
        "Set AEROEYE_ENABLE_AI=1 and/or AEROEYE_ENABLE_BACKEND=1 to enable them."
    )
    if ENABLE_BACKEND and not backend_enabled:
        print_warning("Backend was requested but auth is disabled; telemetry is off.")

    sensor_manager = SensorManager()
    detector_manager = DetectionManager(
        sensor_manager=sensor_manager,
        token_manager=token_manager,
        model_path="model.tflite",
        time_between_calls=1.0,
        enable_ai=ENABLE_AI,
        enable_backend=backend_enabled,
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

    if SKIP_AUTH:
        print_warning(
            "AEROEYE_SKIP_AUTH=1: skipping .env/token validation (local test mode)."
        )
        token_manager = None
    else:
        token_manager = prepare(interface)
        if token_manager is None:
            return

    mediamtx_thread = threading.Thread(target=run_mediamtx, daemon=True)
    sleep(1)
    cam_thread = threading.Thread(target=run_camera, args=(token_manager,), daemon=True)
    detection_thread = threading.Thread(target=run_detection, args=(token_manager,), daemon=True)

    mediamtx_thread.start()
    cam_thread.start()
    detection_thread.start()

    mediamtx_thread.join()
    cam_thread.join()
    detection_thread.join()


if __name__ == "__main__":
    main()
