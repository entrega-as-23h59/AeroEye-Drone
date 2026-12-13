import subprocess
import sys
import threading

from dotenv import dotenv_values

from initialSetup import InitialSetup
from tokenManager import AuthRevokedError, TokenManager, TokenRefreshError
from tools import print_error, print_info, print_warning

DOTENV_PATH = ".env"
REQUIRED_KEYS = ("API_URL", "REFRESH_TOKEN")


def run_camera(token_manager: TokenManager):
    # run ffmpeg command
    print_info("Starting camera stream...")
    pass


def run_AI(token_manager: TokenManager):
    print_info("Starting AI processing...")
    pass


def get_valid_env() -> dict[str, str] | None:
    print_info("Validating .env file...")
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
    except AuthRevokedError:
        return None
    except TokenRefreshError as e:
        print_error(str(e))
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
    ai_thread = threading.Thread(target=run_AI, args=(token_manager,), daemon=True)

    cam_thread.start()
    ai_thread.start()

    cam_thread.join()
    ai_thread.join()


if __name__ == "__main__":
    if "--setup" in sys.argv[1:]:
        interface = detect_wifi_interface()
        print_info(f"Using Wi-Fi interface: {interface}")
        print_info("Re-entering BLE provisioning mode (Bluetooth will be powered off again afterwards).")
        InitialSetup(dotenv_path=DOTENV_PATH, interface=interface).run()
    else:
        main()
