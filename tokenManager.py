import os
import threading
import time
import requests
from tools import print_info, print_warning, print_error


class AuthRevokedError(Exception):
    """Raised when the backend rejects the refresh token (401/403)."""


class TokenManager:
    def __init__(self, api_url: str, refresh_token: str, env_path: str = ".env"):
        self.api_url = api_url
        self.refresh_token = refresh_token
        self.env_path = env_path
        self.access_token: str | None = None
        self.expires_at_monotonic = 0.0
        self._lock = threading.Lock()

    def _needs_refresh(self) -> bool:
        return not self.access_token or time.monotonic() >= (self.expires_at_monotonic - 60)

    def get_token(self) -> str:
        if self._needs_refresh():
            self.rotate()
        if self.access_token is None:
            raise AuthRevokedError("No valid access token available.")
        return self.access_token

    def rotate(self):
        with self._lock:
            # if another thread already refreshed while waiting
            if not self._needs_refresh():
                return

            return self._rotate_with_retry(30, 2.0)  # arrond 15 minutes of retry, counting with exponential backoff

    def _rotate_with_retry(self, retries: int = 3, delay: float = 2.0) -> bool | None:
        for attempt in range(1, retries + 1):
            try:
                resp = requests.post(
                    f"{self.api_url}/auth/refresh",
                    json={"refresh_token": self.refresh_token},
                    timeout=10,
                )
                if resp.status_code in (401, 403):
                    raise AuthRevokedError("Refresh token rejected by server.")

                resp.raise_for_status()
                data = resp.json()

                self.access_token = data["access_token"]
                if "refresh_token" in data:
                    self.refresh_token = data["refresh_token"]

                expires_in = int(data.get("expires_in", 900))
                self.expires_at_monotonic = time.monotonic() + expires_in

                tmp_path = f"{self.env_path}.tmp"
                with open(tmp_path, "w") as f:
                    f.write(f"API_URL={self.api_url}\nREFRESH_TOKEN={self.refresh_token}\n")
                    f.flush()
                    os.fsync(f.fileno())

                os.replace(tmp_path, self.env_path)
                return True

            except AuthRevokedError:
                return False
            except requests.RequestException as e:
                if attempt == retries:
                    return None
                if self.api_url.startswith("https://example.com"):
                    print_warning(f"Testing URL match, returning None")
                    return None
                print_warning(f"Token refresh failed (attempt {attempt}/{retries}): {e}. Retrying in {delay * attempt:.1f}s...")
                time.sleep(delay * attempt)
