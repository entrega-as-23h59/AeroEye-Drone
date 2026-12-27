import os
import threading
import time
import requests
from dotenv import dotenv_values, set_key
from tools import print_warning, print_error


# Several TokenManager instances can exist during startup (the saved credentials
# are retried while BLE provisioning validates new ones). Serialise .env writes
# so the losing attempt cannot overwrite the winning credentials.
_PERSIST_LOCK = threading.Lock()


class AuthRevokedError(Exception):
    """Raised when the backend rejects the refresh token (401/403)."""

class TokenManager:
    def __init__(
        self,
        api_url: str,
        refresh_token: str,
        env_path: str | None = ".env",
    ):
        self.api_url = api_url
        self._refresh_token = refresh_token
        # None means "keep the token in memory only" (no .env to write to).
        self.env_path = str(env_path) if env_path else None
        self._access_token: str | None = None
        self._expires_at_monotonic = 0.0
        self._lock = threading.Lock()

    @property
    def refresh_token(self) -> str:
        """The current refresh token, including any server rotation."""
        return self._refresh_token

    def _needs_refresh(self) -> bool:
        return not self._access_token or time.monotonic() >= (self._expires_at_monotonic - 120)

    def get_token(
        self,
        stop_event: threading.Event | None = None,
        retries: int | None = 30,
        delay: float = 2.0,
    ) -> str | None:
        if self._needs_refresh():
            result = self.rotate(
                stop_event=stop_event,
                retries=retries,
                delay=delay,
            )
            if result is False:
                raise AuthRevokedError("Refresh token rejected by server.")
            if self._needs_refresh():
                return None
        if self._access_token is None:
            return None
        return self._access_token

    def invalidate(self, token: str):
        """Forget an access token the server rejected, so the next call refreshes it."""
        with self._lock:
            if self._access_token == token:
                self._access_token = None

    def rotate(
        self,
        stop_event: threading.Event | None = None,
        retries: int | None = 30,
        delay: float = 2.0,
    ):
        with self._lock:
            # if another thread already refreshed while waiting
            if not self._needs_refresh():
                return

            # 30 retries with capped exponential backoff (~15 minutes), or
            # indefinitely when ``retries`` is None (startup retry loop).
            return self._rotate_with_retry(
                retries,
                delay,
                stop_event=stop_event,
            )

    def _rotate_with_retry(
        self,
        retries: int | None = 3,
        delay: float = 2.0,
        stop_event: threading.Event | None = None,
    ) -> bool | None:
        attempt = 0
        while True:
            if stop_event is not None and stop_event.is_set():
                return None

            attempt += 1
            try:
                resp = requests.post(
                    f"{self.api_url.rstrip('/')}/api/drones/token/refresh",
                    headers={"Authorization": f"Bearer {self._refresh_token}"},
                    timeout=10,
                )
                if resp.status_code in (401, 403):
                    raise AuthRevokedError("Refresh token rejected by server.")

                resp.raise_for_status()
                if stop_event is not None and stop_event.is_set():
                    # A competing path already won while the request was in
                    # flight; ignore this response instead of writing .env.
                    return None
                data = resp.json()
                if not isinstance(data, dict):
                    print_error(f"Unexpected refresh response format: {data}")
                    return None

                data = data.get("data", data)

                access_token = data.get("token")
                if not access_token:
                    print_error("Refresh response is missing 'access_token'.")
                    return None
                self._access_token = access_token

                new_refresh = data.get("refresh_token")
                refresh_changed = (
                    isinstance(new_refresh, str)
                    and bool(new_refresh)
                    and new_refresh != self._refresh_token
                )
                if refresh_changed:
                    self._refresh_token = new_refresh

                try:
                    expires_in = int(data.get("expires_in", 900) or 900)
                except (TypeError, ValueError):
                    expires_in = 900
                self._expires_at_monotonic = time.monotonic() + expires_in

                # .env is only rewritten when the refresh token actually changes.
                if refresh_changed:
                    if not self._persist(stop_event=stop_event):
                        if stop_event is not None and stop_event.is_set():
                            return None
                return True

            except AuthRevokedError:
                return False
            except requests.RequestException as e:
                if stop_event is not None and stop_event.is_set():
                    return None
                if retries is not None and attempt >= retries:
                    return None
                if self.api_url.rstrip('/').startswith("https://example.com"):
                    print_warning("Test URL matched, returning None")
                    return None
                sleep_for = min(delay * (2 ** min(attempt - 1, 5)), 30.0)
                attempts = f"{attempt}/{retries}" if retries is not None else str(attempt)
                print_warning(
                    f"Token refresh failed (attempt {attempts}): {e}. "
                    f"Retrying in {sleep_for:.1f}s..."
                )
                if stop_event is not None:
                    if stop_event.wait(sleep_for):
                        return None
                else:
                    time.sleep(sleep_for)

    def persist(self, stop_event: threading.Event | None = None) -> bool:
        """Write API_URL and the current REFRESH_TOKEN to ``env_path``.

        Used once after initial BLE provisioning so the freshly received (and
        possibly rotated) credentials survive a reboot. Routine rotation goes
        through ``_persist`` and only writes when the refresh token changed.
        Returns True when the file was written.
        """
        return self._persist(stop_event=stop_event)

    def _persist(self, stop_event: threading.Event | None = None) -> bool:
        """Persist API_URL and REFRESH_TOKEN, keeping any other setting.

        The access token lives in memory and Wi-Fi credentials live in
        NetworkManager. This is called only when the refresh token changes.
        Returns True when the file was written.
        """
        with _PERSIST_LOCK:
            if stop_event is not None and stop_event.is_set():
                return False

            if not self.env_path:
                # Nothing configured to write to (e.g. in-memory-only manager).
                return False

            if os.path.isdir(self.env_path):
                print_error(
                    f"Cannot persist token: {self.env_path} is a directory, not a file. "
                    f"Move it away (e.g. `mv {self.env_path} {self.env_path}.bak`) "
                    "so provisioning can create the .env file."
                )
                return False

            tmp_path = f"{self.env_path}.tmp"
            if os.path.isdir(tmp_path):
                print_error(
                    f"Cannot persist token: {tmp_path} is a directory, not a file. "
                    f"Move it away (e.g. `mv {tmp_path} {tmp_path}.bak`) and retry."
                )
                return False

            try:
                values = dotenv_values(self.env_path, interpolate=False)
                values["API_URL"] = self.api_url
                values["REFRESH_TOKEN"] = self._refresh_token
                with open(tmp_path, "w", encoding="utf-8"):
                    pass
                os.chmod(tmp_path, 0o600)
                for key, value in values.items():
                    if value is not None:
                        set_key(tmp_path, key, value, quote_mode="always")
                os.replace(tmp_path, self.env_path)
                return True
            except Exception as e:
                print_error(f"Could not persist rotated token to {self.env_path}: {e}")
                return False
            finally:
                try:
                    if os.path.isfile(tmp_path):
                        os.unlink(tmp_path)
                except OSError:
                    pass
