#!/usr/bin/env python3
"""Create local credentials and a self-signed TLS certificate once."""

import argparse
import hashlib
import ipaddress
import json
import secrets
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", help="IP address used to open the dashboard from another device")
    args = parser.parse_args()
    if args.ip:
        ipaddress.ip_address(args.ip)
    outputs = [ROOT / name for name in ("config.json", "credentials.txt", "key.pem", "cert.pem")]
    if any(path.exists() for path in outputs):
        parser.error("Setup files already exist. Keep them, or move them aside before generating new credentials.")

    password = secrets.token_urlsafe(18)
    salt = secrets.token_bytes(16)
    config = {
        "salt": salt.hex(),
        "password_hash": hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex(),
        "session_secret": secrets.token_hex(32),
    }
    san = "IP:127.0.0.1,DNS:localhost,DNS:" + socket.gethostname()
    if args.ip:
        san += ",IP:" + args.ip
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:3072", "-sha256", "-days", "365", "-nodes",
        "-keyout", str(ROOT / "key.pem"), "-out", str(ROOT / "cert.pem"),
        "-subj", "/CN=System Pulse", "-addext", "subjectAltName=" + san,
        "-addext", "basicConstraints=critical,CA:FALSE",
        "-addext", "keyUsage=critical,digitalSignature,keyEncipherment",
        "-addext", "extendedKeyUsage=serverAuth",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (ROOT / "config.json").write_text(json.dumps(config) + "\n")
    (ROOT / "credentials.txt").write_text("Dashboard password: " + password + "\n")
    for path in (ROOT / "config.json", ROOT / "credentials.txt", ROOT / "key.pem"):
        path.chmod(0o600)
    subprocess.run([
        "openssl", "x509", "-in", str(ROOT / "cert.pem"), "-outform", "DER",
        "-out", str(ROOT / "system-pulse.cer"),
    ], check=True)
    print("Setup complete. Read credentials.txt for the dashboard password.")


if __name__ == "__main__":
    main()
