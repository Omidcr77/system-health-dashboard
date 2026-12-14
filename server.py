#!/usr/bin/env python3
"""Small, read-only HTTPS dashboard for the local Linux host."""

import hashlib
import hmac
import http.server
import json
import os
import secrets
import ssl
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs

import psutil

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
SECRET = bytes.fromhex(CONFIG["session_secret"])
SESSIONS = {}
FAILURES = {}
LOCK = threading.Lock()
SERVICE_LOCK = threading.Lock()
SERVICE_SAMPLE = {"time": None, "cpu": {}}
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))


def sensor_data():
    result = {"temperatures": [], "fans": [], "voltages": []}
    try:
        raw = json.loads(subprocess.check_output(["sensors", "-j"], timeout=2, stderr=subprocess.DEVNULL))
        for chip, groups in raw.items():
            for name, values in groups.items():
                if not isinstance(values, dict):
                    continue
                for key, value in values.items():
                    if not key.endswith("_input") or not isinstance(value, (int, float)):
                        continue
                    kind = "temperatures" if key.startswith("temp") else "fans" if key.startswith("fan") else "voltages" if key.startswith("in") else None
                    if kind:
                        result[kind].append({"name": name, "chip": chip, "value": round(value, 1)})
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return result


def service_unit(cgroup_text):
    """Return the systemd service unit named in a process's cgroup."""
    for line in cgroup_text.splitlines():
        path = line.split(":", 2)[-1]
        for component in reversed(path.split("/")):
            if component.endswith(".service"):
                return component
    return None


def top_services():
    """Aggregate process resource use by service, using one CPU core as 100%."""
    groups = {}
    for process in psutil.process_iter(["pid", "cpu_times", "memory_info"]):
        try:
            cgroup = Path(f"/proc/{process.pid}/cgroup").read_text()
            unit = service_unit(cgroup)
            if not unit:
                continue
            info = process.info
            times = info["cpu_times"]
            memory = info["memory_info"]
            if times is None or memory is None:
                continue
            group = groups.setdefault(unit, {"name": unit, "memory": 0, "processes": 0, "cpu_time": 0.0})
            group["cpu_time"] += times.user + times.system
            group["memory"] += memory.rss
            group["processes"] += 1
        except (OSError, psutil.Error):
            continue
    now = time.monotonic()
    cpu_totals = {name: group["cpu_time"] for name, group in groups.items()}
    with SERVICE_LOCK:
        previous_time = SERVICE_SAMPLE["time"]
        previous_cpu = SERVICE_SAMPLE["cpu"]
        elapsed = now - previous_time if previous_time is not None else 0
        for name, group in groups.items():
            old = previous_cpu.get(name)
            group["cpu"] = round(max(0, (group["cpu_time"] - old) / elapsed * 100), 1) if old is not None and elapsed > 0 else 0.0
            del group["cpu_time"]
        SERVICE_SAMPLE["time"] = now
        SERVICE_SAMPLE["cpu"] = cpu_totals
    return sorted(groups.values(), key=lambda item: (-item["cpu"], -item["memory"], item["name"]))[:8]


def metrics():
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    disks = []
    seen = set()
    for partition in psutil.disk_partitions(all=False):
        if partition.mountpoint in seen or partition.fstype in {"squashfs", "tmpfs", "devtmpfs", "overlay"}:
            continue
        seen.add(partition.mountpoint)
        try:
            usage = psutil.disk_usage(partition.mountpoint)
            disks.append({"mount": partition.mountpoint, "device": partition.device, "fstype": partition.fstype,
                          "total": usage.total, "used": usage.used, "free": usage.free, "percent": usage.percent})
        except (PermissionError, OSError):
            continue
    net = psutil.net_io_counters()
    sensors = sensor_data()
    battery = psutil.sensors_battery()
    temps = sensors["temperatures"]
    cpu_temp = next((x["value"] for x in temps if x["name"].startswith("Package")), None)
    if cpu_temp is None:
        cpu_temp = max((x["value"] for x in temps), default=None)
    cpu = psutil.cpu_percent(interval=None)
    disk_peak = max((x["percent"] for x in disks), default=0)
    checks = [
        {"name": "CPU load", "state": "warning" if cpu >= 90 else "healthy", "detail": f"{cpu:.0f}% utilization"},
        {"name": "Memory", "state": "critical" if vm.percent >= 95 else "warning" if vm.percent >= 85 else "healthy", "detail": f"{vm.percent:.0f}% used"},
        {"name": "Disk space", "state": "critical" if disk_peak >= 95 else "warning" if disk_peak >= 85 else "healthy", "detail": f"{disk_peak:.0f}% highest usage"},
        {"name": "Temperature", "state": "unavailable" if cpu_temp is None else "critical" if cpu_temp >= 90 else "warning" if cpu_temp >= 80 else "healthy", "detail": "Sensor unavailable" if cpu_temp is None else f"{cpu_temp:.1f} °C"},
    ]
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(), "hostname": os.uname().nodename,
        "uptime": int(time.time() - psutil.boot_time()), "processes": len(psutil.pids()),
        "cpu": {"percent": cpu, "per_core": psutil.cpu_percent(interval=None, percpu=True), "count": psutil.cpu_count(), "load": list(os.getloadavg()), "temperature": cpu_temp},
        "memory": {"total": vm.total, "used": vm.used, "available": vm.available, "percent": vm.percent},
        "swap": {"total": swap.total, "used": swap.used, "percent": swap.percent},
        "disks": disks, "network": {"sent": net.bytes_sent, "received": net.bytes_recv},
        "sensors": sensors,
        "battery": None if battery is None else {"percent": battery.percent, "plugged": battery.power_plugged},
        "checks": checks,
        "services": top_services(),
    }


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "SystemHealth/1.0"

    def log_message(self, format, *args):
        # Keep credentials and session tokens out of logs.
        print("%s - %s" % (self.address_string(), format % args), flush=True)

    def send(self, code, body, content_type="text/html; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def authenticated(self):
        cookie = self.headers.get("Cookie", "")
        token = next((part.strip()[8:] for part in cookie.split(";") if part.strip().startswith("session=")), "")
        if not token:
            return False
        with LOCK:
            expiry = SESSIONS.get(token, 0)
            if expiry < time.time():
                SESSIONS.pop(token, None)
                return False
        return True

    def do_GET(self):
        if self.path == "/favicon.ico":
            return self.send(200, (ROOT / "favicon.ico").read_bytes(), "image/x-icon")
        if self.path == "/login":
            return self.send(200, (ROOT / "login.html").read_bytes())
        if self.path == "/app.css":
            return self.send(200, (ROOT / "app.css").read_bytes(), "text/css; charset=utf-8")
        if not self.authenticated():
            return self.send(302, b"", headers={"Location": "/login"})
        if self.path == "/":
            return self.send(200, (ROOT / "index.html").read_bytes())
        if self.path == "/app.js":
            return self.send(200, (ROOT / "app.js").read_bytes(), "text/javascript; charset=utf-8")
        if self.path == "/api/metrics":
            try:
                return self.send(200, json.dumps(metrics()).encode(), "application/json")
            except Exception:
                return self.send(503, '{"error":"Metrics temporarily unavailable"}', "application/json")
        return self.send(404, "Not found")

    def do_POST(self):
        if self.path == "/logout":
            cookie = self.headers.get("Cookie", "")
            token = next((part.strip()[8:] for part in cookie.split(";") if part.strip().startswith("session=")), "")
            with LOCK:
                SESSIONS.pop(token, None)
            return self.send(302, b"", headers={"Location": "/login", "Set-Cookie": "session=; Max-Age=0; HttpOnly; Secure; SameSite=Strict; Path=/"})
        if self.path != "/login":
            return self.send(404, "Not found")
        # Proxies may rewrite Host while browsers retain the public Origin.
        # Login only creates a session for this dashboard; a strict Host/Origin
        # comparison would reject legitimate sign-ins through such proxies.
        size = int(self.headers.get("Content-Length", "0"))
        if size < 1 or size > 4096:
            return self.send(400, "Invalid request")
        address = self.client_address[0]
        with LOCK:
            recent = [t for t in FAILURES.get(address, []) if t > time.time() - 300]
            FAILURES[address] = recent
            blocked = len(recent) >= 10
        if blocked:
            return self.send(429, "Too many attempts. Try again in five minutes.")
        password = parse_qs(self.rfile.read(size).decode(errors="replace")).get("password", [""])[0]
        candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(CONFIG["salt"]), n=2**14, r=8, p=1).hex()
        if not hmac.compare_digest(candidate, CONFIG["password_hash"]):
            with LOCK:
                FAILURES[address].append(time.time())
            return self.send(401, (ROOT / "login.html").read_bytes().replace(b"<!--ERROR-->", b'<p class="error">Incorrect password</p>'))
        token = secrets.token_urlsafe(32)
        with LOCK:
            FAILURES.pop(address, None)
            SESSIONS[token] = time.time() + 12 * 3600
        return self.send(302, b"", headers={"Location": "/", "Set-Cookie": f"session={token}; Max-Age=43200; HttpOnly; Secure; SameSite=Strict; Path=/"})


if __name__ == "__main__":
    psutil.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None, percpu=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(ROOT / "cert.pem", ROOT / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    print(f"System health dashboard listening on https://0.0.0.0:{PORT}", flush=True)
    server.serve_forever()
