# System Pulse

System Pulse is a small web dashboard for monitoring a Linux machine. It shows current CPU, memory, swap, disk, network, temperature, fan, and voltage readings. The page refreshes every two seconds. It also shows simple health checks for high CPU use, memory use, disk space use, and temperature. A Top services panel lists running systemd services by current CPU use, with memory and process counts.

The dashboard is read only. It does not offer a shell, process controls, or remote administration.

## What we built

This project was built for a Kali Linux server. The Python service gathers resource data with `psutil` and hardware readings with `sensors -j`. The browser keeps the last 60 seconds of CPU and memory readings for its chart. Missing sensor readings are marked **Unavailable**. On the original server, temperature sensors work, but the hardware exposes no voltage readings.

The service listens on `0.0.0.0:8765`, so it accepts connections on every IPv4 interface. It serves HTTPS with a locally generated certificate and requires a dashboard password. It can run as a persistent systemd user service. The interface uses a plain admin dashboard style, with a custom pulse favicon.

During setup, a strict login origin check caused a **Forbidden** error for some browser or proxy requests. We removed that check; the password check and login rate limit remain in place. We also prepared a public `.cer` copy of the certificate for Brave on Windows. These generated files are specific to each machine and are excluded from Git.

## Install on a Linux machine

You need Python 3, `pip`, OpenSSL, and `lm-sensors` (`sensors`). Clone the repository into `~/system-health-dashboard`, then run:

```sh
cd ~/system-health-dashboard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python setup.py --ip YOUR_SERVER_IP
cat credentials.txt
.venv/bin/python server.py
```

Open `https://YOUR_SERVER_IP:8765` and sign in with the generated password. The certificate is self signed, so the browser will warn until you trust it. The `--ip` value must match the address you use in the browser. Running `setup.py` again will not overwrite existing credentials.

The included `system-pulse.service` shows the service configuration used on the original machine. Adjust its paths if you install elsewhere. To run it as a user service:

```sh
mkdir -p ~/.config/systemd/user
cp system-pulse.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now system-pulse
```

The service file uses `/usr/bin/python3`, which must have `psutil` installed. If you used the virtual environment above, change `ExecStart` to point to the virtual environment's Python with an absolute path before starting the service.

## Certificate trust on Brave for Windows 11

Copy `system-pulse.cer` from the server to the Windows computer. In an Administrator PowerShell window, import it into the local machine's **Trusted People** store:

```powershell
Import-Certificate -FilePath "$env:USERPROFILE\Downloads\system-pulse.cer" -CertStoreLocation Cert:\LocalMachine\TrustedPeople
```

Restart Brave and use the same IP address included when the certificate was generated. Do not copy or import `key.pem`; it is the server's private key. The generated certificate lasts one year and must be replaced after it expires.

## Security and limits

- `config.json`, `credentials.txt`, and `key.pem` stay on the server with owner-only permissions. They are ignored by Git.
- Remote access still depends on the host firewall, router, and network route. Listening on `0.0.0.0` does not itself open those paths.
- Disk health checks measure free space, not drive SMART status.
- Available voltage and fan readings depend on the hardware and Linux drivers.
- Browser history charts are temporary; the service does not store metric history.
- Service figures are approximate process totals grouped by systemd cgroup. CPU percentages use one core as 100%. Services without a visible running process are not listed.
