"""Receives drone commands over a Pusher/Reverb WebSocket."""

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
import websocket
from dotenv import dotenv_values

from tokenManager import TokenManager
from tools import print_error, print_info, print_warning

ROOT = Path(__file__).resolve().parent.parent
COMMANDS_FILE = ROOT / "commands.txt"
DOTENV_PATH = ROOT / ".env"

WS_URL_ENV = "AEROEYE_WS_URL"
WS_KEY_ENV = "AEROEYE_WS_KEY"
WS_PORT_ENV = "AEROEYE_WS_PORT"
WS_HOST_ENV = "AEROEYE_WS_HOST"
WS_KEY_ENVS = (WS_KEY_ENV, "REVERB_APP_KEY", "PUSHER_APP_KEY", "WS_KEY")

# In production Reverb sits behind its own hostname; locally it listens on 8080.
PRODUCTION_DOMAIN = "redylab.dpdns.org"
PRODUCTION_WS_HOST = f"ws.{PRODUCTION_DOMAIN}"
LOCAL_WS_PORT = "8080"
# Public identifier (the Unity app ships it too); the secret stays on the server.
PRODUCTION_APP_KEY = "401155b054f85e6ad85a9d7c020844af"

CONNECT_TIMEOUT_SECONDS = 15.0
POLL_SECONDS = 1.0
DEFAULT_ACTIVITY_TIMEOUT_SECONDS = 30.0
PONG_TIMEOUT_SECONDS = 30.0
MIN_RETRY_SECONDS = 2.0
MAX_RETRY_SECONDS = 30.0


def get_setting(name: str) -> str:
    """Read a setting from the environment, falling back to ``.env``."""
    value = os.environ.get(name)
    if value is None:
        value = dotenv_values(DOTENV_PATH).get(name)
    return (value or "").strip()


def _is_production(host: str) -> bool:
    return host == PRODUCTION_DOMAIN or host.endswith(f".{PRODUCTION_DOMAIN}")


def _app_key(api_host: str) -> str:
    key = next((value for value in map(get_setting, WS_KEY_ENVS) if value), "")
    return key or (PRODUCTION_APP_KEY if _is_production(api_host) else "")


def _with_pusher_query(url: str) -> str:
    parts = urlsplit(url)
    query = {"protocol": "7", "client": "py", "version": "1.0"}
    query.update(parse_qsl(parts.query, keep_blank_values=True))
    return urlunsplit(parts._replace(query=urlencode(query)))


def build_websocket_url(api_url: str) -> str | None:
    """Return the Reverb WebSocket URL, or None if no app key is configured.

    With the API on the production domain this is ``wss://ws.<domain>``;
    otherwise it is port 8080 on the API's host. ``AEROEYE_WS_HOST`` and
    ``AEROEYE_WS_PORT`` override those parts, and ``AEROEYE_WS_URL`` replaces
    the whole URL (the ``/app/<key>`` path is added when missing).
    """
    api = urlsplit(api_url)
    api_host = api.hostname or "localhost"
    key = _app_key(api_host)
    explicit = get_setting(WS_URL_ENV)
    if explicit:
        parts = urlsplit(explicit)
        if parts.path in ("", "/"):
            if not key:
                return None
            explicit = urlunsplit(parts._replace(path=f"/app/{key}"))
        return _with_pusher_query(explicit)

    if not key:
        return None

    if _is_production(api_host):
        scheme, host, port = "wss", PRODUCTION_WS_HOST, ""
    else:
        scheme = "wss" if api.scheme == "https" else "ws"
        host, port = api_host, LOCAL_WS_PORT

    host = get_setting(WS_HOST_ENV) or host
    port = get_setting(WS_PORT_ENV) or port
    if host == PRODUCTION_WS_HOST and not get_setting(WS_PORT_ENV):
        scheme, port = "wss", ""

    netloc = f"{host}:{port}" if port else host
    return _with_pusher_query(f"{scheme}://{netloc}/app/{key}")


def clear_commands_file(path: Path = COMMANDS_FILE):
    """Start each run with an empty received-commands file."""
    try:
        path.write_text("", encoding="utf-8")
        print_info(f"Command file cleared: {path}")
    except OSError as e:
        print_error(f"Could not clear command file '{path}': {e}")


class CommandSocket:
    """Keeps a subscription to the drone's private command channel alive.

    ``run()`` blocks and reconnects with exponential backoff until ``stop()``
    is called. Each received command is appended to ``commands_file``.
    """

    def __init__(
        self,
        token_manager: TokenManager,
        commands_file: Path = COMMANDS_FILE,
    ):
        self._token_manager = token_manager
        self._api_url = token_manager.api_url.rstrip("/")
        self._commands_file = commands_file
        self._stop = threading.Event()
        self._subscribed = False
        self._activity_timeout = DEFAULT_ACTIVITY_TIMEOUT_SECONDS

    def stop(self):
        self._stop.set()

    def run(self):
        url = build_websocket_url(self._api_url)
        if url is None:
            print_error(
                "Command socket not started: no Reverb app key. "
                f"Set one of {'/'.join(WS_KEY_ENVS)}."
            )
            return

        retry_delay = MIN_RETRY_SECONDS
        while not self._stop.is_set():
            self._subscribed = False
            try:
                self._run_session(url)
            except Exception as e:
                # A connection that worked is not a repeated failure.
                if self._subscribed:
                    retry_delay = MIN_RETRY_SECONDS
                print_warning(
                    f"Command socket error: {e}. Reconnecting in {retry_delay:.0f}s..."
                )
                self._stop.wait(retry_delay)
                retry_delay = min(retry_delay * 2, MAX_RETRY_SECONDS)

    def _run_session(self, url: str):
        token = self._token_manager.get_token(stop_event=self._stop)
        if not token:
            raise RuntimeError("could not obtain an access token")
        try:
            channel = f"private-drones.{self._get_drone_id(token)}.commands"
            self._connect_and_listen(url, channel, token)
        except requests.HTTPError as e:
            # A revoked token would otherwise be reused until it expires.
            if e.response is not None and e.response.status_code == 401:
                self._token_manager.invalidate(token)
            raise

    def _connect_and_listen(self, url: str, channel: str, token: str):
        print_info(f"Connecting command socket to {urlsplit(url).netloc}...")
        ws = websocket.create_connection(url, timeout=CONNECT_TIMEOUT_SECONDS)
        try:
            ws.settimeout(POLL_SECONDS)
            socket_id = self._handshake(ws)
            if socket_id is None:
                return
            auth = self._authenticate(token, socket_id, channel)
            self._send(ws, "pusher:subscribe", {"channel": channel, "auth": auth})
            self._listen(ws, channel)
        finally:
            ws.close()

    # --- protocol ---------------------------------------------------------

    @staticmethod
    def _send(ws, event: str, data: dict):
        ws.send(json.dumps({"event": event, "data": data}))

    @staticmethod
    def _receive(ws) -> dict | None:
        """Return the next message, or None if nothing usable arrived."""
        try:
            raw = ws.recv()
        except websocket.WebSocketTimeoutException:
            return None
        if not raw:
            raise ConnectionError("connection closed by the server")
        try:
            message = json.loads(raw)
        except ValueError:
            message = None
        if not isinstance(message, dict):
            print_warning(f"Ignoring unexpected socket message: {raw!r}")
            return None
        return message

    def _handshake(self, ws) -> str | None:
        """Return the socket id, or None if stopped while waiting."""
        deadline = time.monotonic() + CONNECT_TIMEOUT_SECONDS
        while not self._stop.is_set():
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for the socket id")
            message = self._receive(ws)
            if message is None:
                continue
            event, data = message.get("event"), message.get("data")
            if event == "pusher:error":
                raise ConnectionError(f"server refused the connection: {data}")
            if event == "pusher:connection_established":
                data = json.loads(data) if isinstance(data, str) else data
                self._activity_timeout = float(
                    data.get("activity_timeout") or DEFAULT_ACTIVITY_TIMEOUT_SECONDS
                )
                return str(data["socket_id"])
        return None

    def _listen(self, ws, channel: str):
        last_activity = time.monotonic()
        ping_sent_at = None
        subscribe_deadline = last_activity + CONNECT_TIMEOUT_SECONDS

        while not self._stop.is_set():
            message = self._receive(ws)
            now = time.monotonic()

            if message is not None:
                last_activity = now
                ping_sent_at = None
                self._handle_message(ws, channel, message)
            elif ping_sent_at is not None:
                # Without this, a dropped Wi-Fi link looks like a quiet channel.
                if now - ping_sent_at >= PONG_TIMEOUT_SECONDS:
                    raise TimeoutError("server stopped responding to pings")
            elif now - last_activity >= self._activity_timeout:
                self._send(ws, "pusher:ping", {})
                ping_sent_at = now

            if not self._subscribed and now >= subscribe_deadline:
                raise TimeoutError(f"subscription to '{channel}' was not confirmed")

    def _handle_message(self, ws, channel: str, message: dict):
        event = str(message.get("event") or "")
        data = message.get("data")

        if event == "pusher:ping":
            self._send(ws, "pusher:pong", {})
        elif event == "pusher_internal:subscription_succeeded":
            self._subscribed = True
            print_info(f"Subscribed to command channel '{channel}'.")
        elif event == "pusher:subscription_error":
            raise ConnectionError(f"subscription to '{channel}' rejected: {data}")
        elif event == "pusher:error":
            print_warning(f"Command channel error: {data}")
        elif not event.startswith(("pusher:", "pusher_internal:")):
            command = message if data is None else data
            self._store_command(command)
            print_info(f"Command received ({event}): {command}")

    def _store_command(self, command):
        if not isinstance(command, str):
            command = json.dumps(command, ensure_ascii=False)
        try:
            with open(self._commands_file, "a", encoding="utf-8") as f:
                f.write(command.rstrip("\n") + "\n")
        except OSError as e:
            print_error(f"Could not write command to '{self._commands_file}': {e}")

    # --- backend ----------------------------------------------------------

    def _get_drone_id(self, token: str) -> str:
        response = requests.get(
            f"{self._api_url}/api/drones/stream",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=10,
        )
        response.raise_for_status()
        drone_id = str(response.json().get("drone_id") or "").strip()
        if not drone_id:
            raise RuntimeError("the API response has no drone_id")
        return drone_id

    def _authenticate(self, token: str, socket_id: str, channel: str) -> str:
        response = requests.post(
            f"{self._api_url}/api/broadcasting/auth",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            data={"socket_id": socket_id, "channel_name": channel},
            timeout=15,
        )
        response.raise_for_status()
        auth = response.json().get("auth")
        if not auth:
            raise RuntimeError("the broadcasting auth response has no 'auth'")
        return auth
