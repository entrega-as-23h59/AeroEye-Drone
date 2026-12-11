import os
import shutil
import subprocess
import threading
from flask import Flask, make_response, redirect, render_template_string, request
from werkzeug.serving import make_server

HTML_PAGE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>AeroEye Setup</title>
    <style>
        body { font-family: system-ui, sans-serif; background: #121212; color: #eee;
               display: flex; justify-content: center; align-items: center; min-height: 100vh; margin: 0; }
        .card { background: #1e1e1e; padding: 2rem; border-radius: 8px; border: 1px solid #333;
                width: 90%; max-width: 360px; }
        h2 { margin-top: 0; font-size: 1.2rem; }
        hr { border: none; border-top: 1px solid #333; margin: 1.2rem 0; }
        label { display: block; margin-bottom: 0.3rem; font-size: 0.85rem; color: #aaa; }
        input { width: 100%; padding: 0.6rem; margin-bottom: 1rem; background: #121212;
                border: 1px solid #333; border-radius: 4px; color: #fff; box-sizing: border-box; }
        button { width: 100%; padding: 0.7rem; background: #2563eb; color: #fff; border: none;
                 border-radius: 4px; font-weight: 600; cursor: pointer; }
    </style>
</head>
<body>
    <div class="card">
        <h2>AeroEye Provisioning</h2>
        <form method="POST" action="/save">
            <label for="wifi_ssid">Wi-Fi Network (SSID)</label>
            <input type="text" id="wifi_ssid" name="wifi_ssid" placeholder="Factory_WiFi" required>

            <label for="wifi_password">Wi-Fi Password</label>
            <input type="password" id="wifi_password" name="wifi_password" placeholder="Leave blank if open network">

            <hr>

            <label for="api_url">API URL</label>
            <input type="url" id="api_url" name="api_url" placeholder="https://api.aeroeye.pt" required>

            <label for="refresh_token">Refresh Token</label>
            <input type="text" id="refresh_token" name="refresh_token" placeholder="Paste token..." required>

            <button type="submit">Save & Connect</button>
        </form>
    </div>
</body>
</html>
"""


class InitialSetup:
    DNSMASQ_CONF = "/etc/NetworkManager/dnsmasq-shared.d/aeroeye-captive.conf"

    def __init__(
        self,
        dotenv_path: str,
        interface: str = "wlan0",
        ssid: str = "AeroEye-Setup",
        password: str = "aeroeye123",
        port: int = 80,
    ):
        self.dotenv_path = dotenv_path
        self.interface = interface
        self.ssid = ssid
        self.password = password
        self.port = port
        self.con_name = "AeroEye-Hotspot"
        self.portal_url = f"http://10.42.0.1:{self.port}/" if self.port != 80 else "http://10.42.0.1/"
        self._has_firewalld = shutil.which("firewall-cmd") is not None
        self.target_wifi_ssid: str | None = None
        self.target_wifi_password: str | None = None

    def _configure_captive_dns(self, enable: bool):
        """Configures NetworkManager's shared dnsmasq to resolve all domains to 10.42.0.1."""
        try:
            if enable:
                os.makedirs(os.path.dirname(self.DNSMASQ_CONF), exist_ok=True)
                with open(self.DNSMASQ_CONF, "w") as f:
                    f.write("address=/#/10.42.0.1\n")
            elif os.path.exists(self.DNSMASQ_CONF):
                os.remove(self.DNSMASQ_CONF)
        except PermissionError:
            pass

    def _set_firewall_port(self, allow: bool):
        """Opens or closes the port in firewalld's nm-shared zone if firewalld is installed."""
        if not self._has_firewalld:
            return
        action = "--add-port" if allow else "--remove-port"
        subprocess.run(
            ["firewall-cmd", "--zone=nm-shared", f"{action}={self.port}/tcp"],
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )

    def _enable_hotspot(self):
        self._configure_captive_dns(enable=True)
        subprocess.run(["nmcli", "device", "disconnect", self.interface], stderr=subprocess.DEVNULL)
        subprocess.run(["nmcli", "connection", "delete", self.con_name], stderr=subprocess.DEVNULL)
        subprocess.run(
            [
                "nmcli", "device", "wifi", "hotspot",
                "ifname", self.interface,
                "con-name", self.con_name,
                "ssid", self.ssid,
                "band", "bg",
                "channel", "6",
                "password", self.password,
            ],
            check=True,
        )
        self._set_firewall_port(allow=True)

    def _disable_hotspot(self):
        self._set_firewall_port(allow=False)
        self._configure_captive_dns(enable=False)
        subprocess.run(["nmcli", "connection", "down", self.con_name], stderr=subprocess.DEVNULL)
        subprocess.run(["nmcli", "connection", "delete", self.con_name], stderr=subprocess.DEVNULL)

        if self.target_wifi_ssid:
            subprocess.run(["nmcli", "connection", "delete", self.target_wifi_ssid], stderr=subprocess.DEVNULL)
            subprocess.run(["nmcli", "device", "wifi", "rescan", "ifname", self.interface], stderr=subprocess.DEVNULL)
            cmd = ["nmcli", "device", "wifi", "connect", self.target_wifi_ssid, "ifname", self.interface]
            if self.target_wifi_password:
                cmd.extend(["password", self.target_wifi_password])
            subprocess.run(cmd, check=False)
        else:
            subprocess.run(["nmcli", "device", "connect", self.interface], stderr=subprocess.DEVNULL)

    def _save_env(self, api_url: str, refresh_token: str, wifi_ssid: str, wifi_password: str):
        tmp_path = f"{self.dotenv_path}.tmp"
        with open(tmp_path, "w") as f:
            f.write(
                f"API_URL={api_url}\n"
                f"REFRESH_TOKEN={refresh_token}\n"
                f"WIFI_SSID={wifi_ssid}\n"
                f"WIFI_PASSWORD={wifi_password}\n"
            )
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self.dotenv_path)

    def run(self):
        app = Flask(__name__)
        done_event = threading.Event()

        @app.route("/", methods=["GET"])
        def index():
            resp = make_response(render_template_string(HTML_PAGE), 200)
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            return resp

        # Explicit OS Captive Portal endpoints (iOS, Android, Windows, Firefox)
        @app.route("/hotspot-detect.html", methods=["GET"])
        @app.route("/library/test/success.html", methods=["GET"])
        @app.route("/generate_204", methods=["GET"])
        @app.route("/gen_204", methods=["GET"])
        @app.route("/connecttest.txt", methods=["GET"])
        @app.route("/ncsi.txt", methods=["GET"])
        @app.route("/canonical.html", methods=["GET"])
        def captive_probe():
            # Returning 200 HTML (without Apple's "Success" token) forces iOS/Android/Windows
            # to recognize a captive portal and pop open the setup page automatically.
            resp = make_response(render_template_string(HTML_PAGE), 200)
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            return resp

        @app.route("/save", methods=["POST"])
        def save():
            wifi_ssid = request.form.get("wifi_ssid", "").strip()
            wifi_password = request.form.get("wifi_password", "").strip()
            api_url = request.form.get("api_url", "").strip()
            refresh_token = request.form.get("refresh_token", "").strip()

            if not wifi_ssid or not api_url or not refresh_token:
                return "Missing required fields", 400

            self.target_wifi_ssid = wifi_ssid
            self.target_wifi_password = wifi_password
            self._save_env(api_url, refresh_token, wifi_ssid, wifi_password)

            threading.Timer(1.0, done_event.set).start()
            return "<body style='background:#121212;color:#4ade80;font-family:sans-serif;display:flex;justify-content:center;align-items:center;height:100vh;'><h3>Saved! Connecting to Wi-Fi...</h3></body>"

        @app.route("/<path:subpath>", methods=["GET"])
        def captive_redirect(subpath):
            return redirect(self.portal_url, code=302)

        self._enable_hotspot()
        print(f"[*] Pairing mode active on '{self.ssid}' ({self.portal_url})")

        httpd = make_server("0.0.0.0", self.port, app)
        server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        server_thread.start()

        try:
            done_event.wait()
        finally:
            httpd.shutdown()
            self._disable_hotspot()
            print(f"[+] Hotspot closed. Connected to '{self.target_wifi_ssid or 'default Wi-Fi'}'.")