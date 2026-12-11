import threading
from dotenv import dotenv_values
from tokenManager import TokenManager
from initialSetup import InitialSetup

DOTENV_PATH = ".env"
REQUIRED_KEYS = ("API_URL", "REFRESH_TOKEN")


def run_camera():
    # run ffmpeg command
    pass


def run_AI(): pass


def get_valid_env() -> dict[str, str] | None:
    vals = dotenv_values(DOTENV_PATH)
    for key in REQUIRED_KEYS:
        value = vals.get(key)
        if not value or not value.strip():
            return None
    return {k: v.strip() for k, v in vals.items() if v is not None}


def init_token_manager(env: dict[str, str]) -> TokenManager | None:
    token_manager = TokenManager(
        api_url=env["API_URL"],
        refresh_token=env["REFRESH_TOKEN"],
        env_path=DOTENV_PATH,
    )
    resp = token_manager.get_token()
    if resp is None:
        return None
    return token_manager


def main(interface, port=80):
    env = get_valid_env()

    token_manager = None
    if not env:
        InitialSetup(DOTENV_PATH, interface=interface, port=port).run()
        main(interface)
        return

    token_manager = init_token_manager(env)

    if token_manager == None:
        InitialSetup(DOTENV_PATH, interface=interface, port=port).run()
        main(interface)
        return

    cam_thread = threading.Thread(target=run_camera, args=(token_manager,), daemon=True)
    ai_thread = threading.Thread(target=run_AI, args=(token_manager,), daemon=True)

    cam_thread.start()
    ai_thread.start()

    cam_thread.join()
    ai_thread.join()


if __name__ == "__main__":
    main("wlp1s0", 8080)
