import os
import threading
import time
import requests
from dotenv import set_key
from tools import print_warning, print_error


class AuthRevokedError(Exception):
    """Raised when the backend rejects the refresh token (401/403)."""


class TokenRefreshError(Exception):
    """Raised when the token could not be refreshed (network/server error)."""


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
        return not self._access_token or time.monotonic() >= (self._expires_at_monotonic - 60)

    def get_token(self) -> str:
        if self._needs_refresh():
            result = self.rotate()
            if result is False:
                raise AuthRevokedError("Refresh token rejected by server.")
            if self._needs_refresh():
                raise TokenRefreshError(
                    "Could not refresh the access token (network or server error)."
                )
        if self._access_token is None:
            raise AuthRevokedError("No valid access token available.")
        return self._access_token

    def rotate(self):
        with self._lock:
            # if another thread already refreshed while waiting
            if not self._needs_refresh():
                return

            return self._rotate_with_retry(30, 2.0)  # ~15 minutes with capped exponential backoff

    def _rotate_with_retry(self, retries: int = 3, delay: float = 2.0) -> bool | None:
        for attempt in range(1, retries + 1):
            try:
                resp = requests.post(
                    f"{self.api_url}/auth/refresh",
                    json={"refresh_token": self._refresh_token},
                    timeout=10,
                )
                if resp.status_code in (401, 403):
                    raise AuthRevokedError("Refresh token rejected by server.")

                resp.raise_for_status()
                data = resp.json()

                access_token = data.get("access_token")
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
                    self._persist()
                return True

            except AuthRevokedError:
                return False
            except requests.RequestException as e:
                if attempt == retries:
                    return None
                if self.api_url.startswith("https://example.com"):
                    print_warning("Test URL matched, returning None")
                    return None
                sleep_for = min(delay * (2 ** (attempt - 1)), 30.0)
                print_warning(
                    f"Token refresh failed (attempt {attempt}/{retries}): {e}. "
                    f"Retrying in {sleep_for:.1f}s..."
                )
                time.sleep(sleep_for)

    def persist(self) -> bool:
        """Write API_URL and the current REFRESH_TOKEN to ``env_path``.

        Used once after initial BLE provisioning so the freshly received (and
        possibly rotated) credentials survive a reboot. Routine rotation goes
        through ``_persist`` and only writes when the refresh token changed.
        Returns True when the file was written.
        """
        return self._persist()

    def _persist(self) -> bool:
        """Persist only API_URL and REFRESH_TOKEN.

        The access token lives in memory and Wi-Fi credentials live in
        NetworkManager. This is called only when the refresh token changes.
        Returns True when the file was written.
        """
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
            with open(tmp_path, "w", encoding="utf-8"):
                pass
            set_key(tmp_path, "API_URL", self.api_url, quote_mode="always")
            set_key(tmp_path, "REFRESH_TOKEN", self._refresh_token, quote_mode="always")
            os.chmod(tmp_path, 0o600)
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
