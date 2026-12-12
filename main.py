from tools import print_warning
from tools import print_info
import threading
from dotenv import dotenv_values
from tokenManager import TokenManager
from initialSetup import InitialSetup
from tools import print_info, print_warning, print_error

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
            return None
    return {k: v.strip() for k, v in vals.items() if v is not None}


def init_token_manager(env: dict[str, str]) -> TokenManager | None:
    print_info("Initializing TokenManager...")
    token_manager = TokenManager(
        api_url=env["API_URL"],
        refresh_token=env["REFRESH_TOKEN"],
        env_path=DOTENV_PATH,
    )
    resp = token_manager.get_token()
    if resp is None:
        return None
    return token_manager


def main(interface):
    env = get_valid_env()

    token_manager = None
    if not env:
        print_warning("Missing or invalid .env file. Running initial setup...")
        InitialSetup(dotenv_path=DOTENV_PATH, interface=interface).run()
        main(interface)
        return

    token_manager = init_token_manager(env)

    print_info("Validating refresh token...")
    if token_manager == None:
        print_warning("Invalid refresh token. Running initial setup...")
        InitialSetup(dotenv_path=DOTENV_PATH, interface=interface).run()
        main(interface)
        return

    cam_thread = threading.Thread(target=run_camera, args=(token_manager,), daemon=True)
    ai_thread = threading.Thread(target=run_AI, args=(token_manager,), daemon=True)

    cam_thread.start()
    ai_thread.start()

    cam_thread.join()
    ai_thread.join()


if __name__ == "__main__":
    main("wlp1s0")
