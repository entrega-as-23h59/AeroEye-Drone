import os
import queue
import subprocess
import threading
from collections import deque
from pathlib import Path
from time import monotonic, sleep

import requests
from dotenv import dotenv_values

from commandSocket import CommandSocket, clear_commands_file, get_setting
from initialSetup import InitialSetup
from tokenManager import AuthRevokedError, TokenManager
from sensorManager import SensorManager
from detectionManager import DetectionManager
from tools import print_error, print_info, print_warning

DOTENV_PATH = str(Path(__file__).resolve().parent.parent / ".env")
MODEL_PATH = str(Path(__file__).resolve().parent.parent / "model" / "model.tflite")
REQUIRED_KEYS = ("API_URL", "REFRESH_TOKEN")
TOKEN_STARTUP_GRACE_SECONDS = 30.0
SETUP_STOP_TIMEOUT_SECONDS = 10.0
CAMERA_RETRY_SECONDS = 5.0
CAMERA_POLL_SECONDS = 1.0
# ffmpeg saves a frame every second. Restart it if they stop coming.
CAMERA_START_TIMEOUT_SECONDS = 60.0
CAMERA_STALL_TIMEOUT_SECONDS = 30.0
FRAME_PATH = "/dev/shm/aeroeye/latest_frame.jpg"
# Where mediamtx runs, e.g. rtsp://192.168.1.10:8554
RTSP_URL_ENV = "AEROEYE_RTSP_URL"
DEFAULT_RTSP_URL = "rtsp://127.0.0.1:8554"


def find_camera() -> str | None:
    """Return the connected camera's device path, or None if there is none.

    A USB camera can come back as /dev/video1 after a disconnect, so prefer its
    stable by-id name.
    """
    usb_cameras = sorted(Path("/dev/v4l/by-id").glob("*-video-index0"))
    for device in [*usb_cameras, Path("/dev/video0")]:
        if device.exists():
            return str(device)
    return None


def wait_for_camera() -> str:
    device = find_camera()
    if device is None:
        print_warning("Camera disconnected; waiting for it to come back...")
        while device is None:
            sleep(CAMERA_POLL_SECONDS)
            device = find_camera()
        print_info(f"Camera connected: {device}")
    return device


def remove_last_frame():
    """Keep detection from analysing an old picture while there is no camera."""
    Path(FRAME_PATH).unlink(missing_ok=True)


def run_camera(token_manager: TokenManager):
    """Keep the camera stream running, restarting it whenever it stops."""
    while True:
        try:
            stream_camera(token_manager, wait_for_camera())
        except Exception as e:
            print_error(f"Camera stream failed: {e}")
        sleep(CAMERA_RETRY_SECONDS)


def stop_ffmpeg(process: subprocess.Popen):
    """Let ffmpeg release the camera and the stream before forcing it."""
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def run_ffmpeg(cmd: list[str], secret: str):
    """Run ffmpeg until it exits, or stop it if frames stop arriving."""
    remove_last_frame()
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    # FFmpeg can be noisy, so only its last errors are logged, when it stops.
    errors = deque(maxlen=8)
    reader = threading.Thread(
        target=lambda: errors.extend(process.stderr), daemon=True
    )
    reader.start()
    started = monotonic()
    try:
        last_frame = None
        deadline = monotonic() + CAMERA_START_TIMEOUT_SECONDS
        while True:
            try:
                code = process.wait(timeout=CAMERA_POLL_SECONDS)
                print_warning(
                    f"Camera stream (ffmpeg) exited with code {code} "
                    f"after {monotonic() - started:.0f}s."
                )
                return
            except subprocess.TimeoutExpired:
                pass

            try:
                frame = os.stat(FRAME_PATH).st_mtime_ns
            except FileNotFoundError:
                frame = None
            if frame != last_frame:
                last_frame = frame
                deadline = monotonic() + CAMERA_STALL_TIMEOUT_SECONDS
            elif monotonic() >= deadline:
                print_warning("No new camera frames; restarting the stream.")
                return
    finally:
        if process.poll() is None:
            stop_ffmpeg(process)
        remove_last_frame()
        reader.join(timeout=2)
        for line in list(errors):
            print_warning(f"ffmpeg: {line.strip().replace(secret, '***')}")


def stream_camera(token_manager: TokenManager, device: str):
    print_info("Starting camera stream...")
    os.makedirs(os.path.dirname(FRAME_PATH), exist_ok=True)

    token = token_manager.get_token()

    if not token:
        print_error("Could not obtain access token for camera stream.")
        return

    url = f"{token_manager.api_url.rstrip('/')}/api/drones/stream"
    response = requests.get(
        url, headers={"Authorization": f"Bearer {token}"}, timeout=10
    )

    if response.status_code != 200:
        print_error("Could not get RTSP URL for camera stream.")
        return

    id = response.json().get("drone_id")
    if not id:
        print_error("Could not extract RTSP URL from the API response.")
        return

    rtsp_url = (get_setting(RTSP_URL_ENV) or DEFAULT_RTSP_URL).rstrip("/")
    print_info(f"Streaming camera to {rtsp_url}/drone{id}")

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel", "error",
        "-f", "v4l2",
        "-input_format", "mjpeg",
        "-video_size", "1280x720",
        "-framerate", "15",
        "-i", device,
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
        f"{rtsp_url}/drone{id}?token={token}",
        "-map", "[out_ai]",
        "-q:v", "3",
        "-update", "1",
        "-y", FRAME_PATH,
    ]

    run_ffmpeg(cmd, secret=token)


def run_detection(token_manager: TokenManager | None):
    print_info("Starting sensor/detection loop...")

    sensor_manager = SensorManager()
    detector_manager = DetectionManager(
        sensor_manager=sensor_manager,
        token_manager=token_manager,
        model_path=MODEL_PATH,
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


def init_token_manager(
    env: dict[str, str],
    stop_event: threading.Event | None = None,
    retries: int | None = 30,
    delay: float = 2.0,
) -> TokenManager | None | bool:
    print_info("Initializing TokenManager...")
    token_manager = TokenManager(
        api_url=env["API_URL"],
        refresh_token=env["REFRESH_TOKEN"],
        env_path=DOTENV_PATH,
    )
    try:
        token = token_manager.get_token(
            stop_event=stop_event,
            retries=retries,
            delay=delay,
        )
    except AuthRevokedError as e:
        print_error(f"Refresh token rejected: {e}")
        return None
    except Exception as e:
        print_error(f"Could not refresh the access token: {e}")
        return False
    if not token:
        if stop_event is not None and stop_event.is_set():
            print_info("Token connection attempt cancelled.")
            return False
        print_error("Could not obtain an access token from the server.")
        return False
    return token_manager


def _validate_after_setup() -> TokenManager | None:
    env = get_valid_env()
    if env is None:
        print_warning("Missing or invalid .env file.")
        print_error("Initial setup did not produce valid credentials.")
        return None

    print_info("Validating refresh token...")
    token_manager = init_token_manager(env)
    if isinstance(token_manager, TokenManager):
        return token_manager
    if token_manager is None:
        print_warning("Invalid refresh token.")
    print_error("Initial setup did not produce valid credentials.")
    return None


def _run_initial_setup(interface: str) -> TokenManager | None:
    print_warning("Running initial setup...")
    InitialSetup(dotenv_path=DOTENV_PATH, interface=interface).run()
    return _validate_after_setup()


def _connect_or_setup(env: dict[str, str], interface: str) -> TokenManager | None:
    """Connect with saved credentials, falling back to BLE provisioning.

    The saved token keeps retrying in the background for a short grace period.
    If it still has no internet after that, BLE provisioning starts in parallel
    so the device remains usable without waiting for the full retry budget.
    Whichever path succeeds first wins.
    """
    worker_stop = threading.Event()
    events: queue.Queue = queue.Queue()

    def token_worker():
        try:
            result = init_token_manager(
                env,
                stop_event=worker_stop,
                retries=None,  # keep retrying while BLE setup is active
            )
        except Exception as e:
            print_error(f"Token startup attempt failed: {e}")
            result = False
        events.put(("token", result))

    token_thread = threading.Thread(
        target=token_worker,
        name="token-startup",
        daemon=True,
    )
    token_thread.start()

    first_event = None
    try:
        first_event = events.get(timeout=TOKEN_STARTUP_GRACE_SECONDS)
    except queue.Empty:
        pass

    if first_event is not None:
        kind, result = first_event
        if kind == "token":
            if isinstance(result, TokenManager):
                return result
            if result is None:
                print_warning("Invalid refresh token.")
            else:
                print_warning("Could not connect with the saved credentials.")
            return _run_initial_setup(interface)
        raise RuntimeError(f"Unexpected startup event: {kind}")

    print_warning(
        f"No access token after {TOKEN_STARTUP_GRACE_SECONDS:.0f}s. "
        "Starting BLE setup while the token connection keeps retrying..."
    )

    decision_lock = threading.Lock()
    token_won = threading.Event()
    setup_committed = threading.Event()
    setup_done = threading.Event()

    setup = InitialSetup(dotenv_path=DOTENV_PATH, interface=interface)

    def on_setup_success():
        with decision_lock:
            if token_won.is_set():
                return False
            setup_committed.set()
            # Stop the losing token request before writing the new .env so it
            # cannot overwrite the freshly provisioned credentials.
            worker_stop.set()
        print_info(
            "BLE provisioning obtained valid credentials; "
            "ignoring the pending token connection attempt."
        )
        return True

    # Assign after construction so simple stand-ins/fakes still work.
    setup.on_success = on_setup_success

    def setup_worker():
        try:
            setup.run()
        except Exception as e:
            print_error(f"BLE provisioning failed: {e}")
        finally:
            setup_done.set()
            events.put(("setup_done", None))

    setup_thread = threading.Thread(
        target=setup_worker,
        name="ble-setup",
        daemon=True,
    )
    setup_thread.start()

    while True:
        kind, result = events.get()

        if kind == "token":
            if isinstance(result, TokenManager):
                with decision_lock:
                    setup_won = setup_committed.is_set()
                    if not setup_won:
                        token_won.set()
                if setup_won:
                    print_info(
                        "Ignoring token refresh result because BLE provisioning "
                        "already succeeded."
                    )
                    continue

                print_info(
                    "Access token available; stopping BLE provisioning and "
                    "continuing with the saved credentials."
                )
                stop = getattr(setup, "stop", None)
                if callable(stop):
                    stop()
                if not setup_done.wait(timeout=SETUP_STOP_TIMEOUT_SECONDS):
                    print_warning(
                        "BLE setup is still shutting down; continuing with the "
                        "access token."
                    )
                return result

            if result is None:
                print_warning(
                    "Saved refresh token was rejected while BLE setup is active."
                )
            elif not worker_stop.is_set():
                print_warning(
                    "Saved token connection attempt finished without a token; "
                    "waiting for BLE setup."
                )
            continue

        if kind == "setup_done":
            if setup_committed.is_set():
                worker_stop.set()
                return _validate_after_setup()
            print_error("Initial setup did not produce valid credentials.")
            token_won.set()
            worker_stop.set()
            return None


def prepare(interface: str) -> TokenManager | None:
    env = get_valid_env()
    if env is None:
        print_warning("Missing or invalid .env file.")
        return _run_initial_setup(interface)

    print_info("Validating refresh token...")
    return _connect_or_setup(env, interface)


def main(interface: str | None = None):
    clear_commands_file()
    interface = interface or detect_wifi_interface()
    print_info(f"Using Wi-Fi interface: {interface}")

    token_manager = prepare(interface)
    if token_manager is None:
        return

    cam_thread = threading.Thread(target=run_camera, args=(token_manager,), daemon=True)
    command_thread = threading.Thread(
        target=CommandSocket(token_manager).run,
        daemon=True,
    )
    sleep(1)
    detection_thread = threading.Thread(target=run_detection, args=(token_manager,), daemon=True)

    cam_thread.start()
    command_thread.start()
    detection_thread.start()

    # The other threads retry forever. If detection ends, exit so that systemd
    # restarts the service.
    detection_thread.join()


if __name__ == "__main__":
    main()
