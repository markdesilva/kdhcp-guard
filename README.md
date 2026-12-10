# KDHCP-GUARD

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

**Web-Based Management & Real-Time Monitoring for Kea DHCP (`kea-dhcp4`)**

KDHCP-Guard is a modern, lightweight FastAPI web application designed to provide a real-time dashboard and management interface for Linux **Kea DHCP** servers, supporting both dynamic leases and static IP client reservations.

> *Looking for the legacy ISC-DHCP version? Check out the original [dhcp-guard](https://github.com/markdesilva/dhcp-guard) repository.*

---

## Table of Contents
- [Features](#features)
- [History & Credits](#history--credits)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
  - [1. RSyslog & Logrotate Setup](#1-rsyslog--logrotate-setup)
  - [2. Clone & Python Environment](#2-clone--python-environment)
  - [3. Webserver Reverse Proxy (Apache / NGINX)](#3-webserver-reverse-proxy-apache--nginx)
  - [4. Systemd Service](#4-systemd-service)
- [Kea DHCP Configuration Structure](#kea-dhcp-configuration-structure)
- [Running & Usage Guide](#running--usage-guide)
- [Customizing Ping & Refresh Intervals](#customizing-ping--refresh-intervals)
- [Database & Backup Notes](#database--backup-notes)
- [Changelog](#changelog)
- [Roadmap & Design Philosophy](#roadmap--design-philosophy)

---

## Features
* **Live Log & Lease Streaming:** Real-time visibility into Kea DHCP activity (`DHCPDISCOVER`, `DHCPOFFER`, `DHCPREQUEST`, `DHCPACK`) and active lease files via WebSockets, complete with color-coding, font sizing, and live search filtering.
* **Dynamic Grid & Uptime Monitoring:** Automatic ping scheduler tracks device availability and latency with live-updating graphs—no page reloads required.
* **Static Reservations Management:** Easily add, modify, or delete static host reservations through the UI with built-in conflict detection across configuration files.
* **Multi-Subnet & Shared-Network Support:** Automatically parses your Kea subnet configuration to categorize leased and static devices by network segment.
* **Client Metadata Tracking:** Attach custom descriptions, assigned admins, and notes to any client (stored independently in SQLite).
* **Service Control & Auth:** Start, stop, and restart the Kea DHCP service directly from the browser, protected by built-in Bcrypt user authentication.

---

## History & Credits
This project started as [dhcp-guard](https://github.com/markdesilva/dhcp-guard) for `isc-dhcp-server`. While ISC introduced Kea DHCP along with their own Stork UI, it didn't quite fit my workflow—and existing community UIs lacked straightforward management for fixed IP reservations, which we rely on heavily since users must register their machines for DHCP.

With ISC-DHCP reaching end-of-life, I migrated the backend to support **Kea DHCP** (`kdhcp-guard`) while retaining all the speed, simplicity, and functionality of the original tool.

The codebase was built through an intensive "vibe-coding" collaboration—and plenty of debugging battles—with AI. Credit where credit is due: **Gemini** is credited as code author, with **Mark de Silva** as designer, architect, and editor.

---

## Prerequisites
* **OS:** Linux Server (Ubuntu, Debian, etc.)
* **DHCP Server:** Kea DHCP (`kea-dhcp4-server`)
* **Web Server:** Apache2 or NGINX (configured as an HTTPS reverse proxy)
* **Python:** Python 3.10+ (`python3-venv`, `pip3`)
* **Logging:** `rsyslog` configured to output Kea DHCP logs to a dedicated log file

---

## Installation

### 1. RSyslog & Logrotate Setup
Configure `rsyslog` to route Kea DHCP logs to `/var/log/kea-dhcp4.log` (or the log path configured in your `main.py` and `kea-dhcp4.conf`).

1. Create/edit `/etc/rsyslog.d/kea-dhcp4.conf`:
   ```text
   if ($programname == 'kea-dhcp4' or $syslogfacility-text == 'local7') then {
       action(type="omfile" file="/var/log/kea-dhcp4.log")
       # Comment out 'stop' below if you also want logs written to /var/log/syslog
       stop
   }
   ```
2. Set up log rotation in `/etc/logrotate.d/kea-dhcp4`:
   ```text
   /var/log/kea-dhcp4.log {
       rotate 7
       daily
       missingok
       notifempty
       compress
       delaycompress
       sharedscripts
       postrotate
           /usr/lib/rsyslog/rsyslog-rotate
       endscript
   }
   ```
3. Restart `rsyslog` and Kea:
   ```bash
   systemctl restart rsyslog
   systemctl restart kea-dhcp4-server
   ```

### 2. Clone & Python Environment
Clone the repository into `/opt/kdhcp-guard` and set up the virtual environment:

```bash
cd /opt
git clone https://github.com/markdesilva/kdhcp-guard.git
cd /opt/kdhcp-guard

apt install -y python3-venv
python3 -m venv venv
source venv/bin/activate

pip install fastapi uvicorn httpx websockets aiosqlite pydantic "bcrypt==4.0.1"
```

### 3. Webserver Reverse Proxy (Apache / NGINX)
Configure your web server to terminate SSL and proxy both standard HTTP requests and WebSocket connections (`/ws/logs`, `/ws/leases`, `/ws/active-tiles`) to Uvicorn on port `8000`.

<details>
<summary><strong>Option A: Apache2 Configuration</strong></summary>

1. Enable required modules:
   ```bash
   a2enmod ssl proxy proxy_http proxy_wstunnel rewrite headers
   systemctl restart apache2
   ```
2. Create `/etc/apache2/sites-available/kdhcp-guard-ssl.conf`:
   ```apache
   <VirtualHost *:443>
       ServerName your.server.fqdn
       DocumentRoot /opt/kdhcp-guard

       SSLEngine on
       SSLCertificateFile /full/path/to/your/certfile
       SSLCertificateKeyFile /full/path/to/your/keyfile

       <Directory /opt/kdhcp-guard>
           Options FollowSymLinks
           AllowOverride None
           Require all granted
       </Directory>

       ProxyPreserveHost On

       <Location /ws/logs>
           ProxyPass ws://127.0.0.1:8000/ws/logs
           ProxyPassReverse ws://127.0.0.1:8000/ws/logs
       </Location>

       <Location /ws/leases>
           ProxyPass ws://127.0.0.1:8000/ws/leases
           ProxyPassReverse ws://127.0.0.1:8000/ws/leases
       </Location>

       <Location /ws/active-tiles>
           ProxyPass ws://127.0.0.1:8000/ws/active-tiles
           ProxyPassReverse ws://127.0.0.1:8000/ws/active-tiles
       </Location>

       ProxyPass /api http://127.0.0.1:8000/api
       ProxyPassReverse /api http://127.0.0.1:8000/api

       ProxyPass / http://127.0.0.1:8000/
       ProxyPassReverse / http://127.0.0.1:8000/

       Header always set Strict-Transport-Security "max-age=63072000"
       RequestHeader set X-Forwarded-Proto "https"
   </VirtualHost>
   ```
3. Enable the site and reload Apache:
   ```bash
   a2ensite kdhcp-guard-ssl.conf
   systemctl reload apache2
   ```
</details>

<details>
<summary><strong>Option B: NGINX Configuration</strong></summary>

1. Create `/etc/nginx/sites-available/kdhcp-guard-ssl`:
   ```nginx
   server {
       listen 443 ssl;
       server_name your.server.fqdn;

       ssl_certificate /full/path/to/your/certfile;
       ssl_certificate_key /full/path/to/your/keyfile;

       add_header Strict-Transport-Security "max-age=63072000" always;
       root /opt/kdhcp-guard;

       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto https;

       location /ws/logs {
           proxy_pass http://127.0.0.1:8000/ws/logs;
           proxy_http_version 1.1;
           proxy_set_header Upgrade $http_upgrade;
           proxy_set_header Connection "upgrade";
           proxy_read_timeout 86400;
       }

       location /ws/leases {
           proxy_pass http://127.0.0.1:8000/ws/leases;
           proxy_http_version 1.1;
           proxy_set_header Upgrade $http_upgrade;
           proxy_set_header Connection "upgrade";
           proxy_read_timeout 86400;
       }

       location /ws/active-tiles {
           proxy_pass http://127.0.0.1:8000/ws/active-tiles;
           proxy_http_version 1.1;
           proxy_set_header Upgrade $http_upgrade;
           proxy_set_header Connection "upgrade";
           proxy_read_timeout 86400;
       }

       location /api/ {
           proxy_pass http://127.0.0.1:8000/api/;
       }

       location / {
           proxy_pass http://127.0.0.1:8000/;
       }
   }
   ```
2. Enable the site and reload NGINX:
   ```bash
   ln -s /etc/nginx/sites-available/kdhcp-guard-ssl /etc/nginx/sites-enabled/
   systemctl reload nginx
   ```
</details>

### 4. Systemd Service
1. Create `/etc/systemd/system/kdhcp-guard.service`:
   ```ini
   [Unit]
   Description=KDHCP Guard Web UI Backend
   After=network.target kea-dhcp4-server.service

   [Service]
   User=root
   WorkingDirectory=/opt/kdhcp-guard
   ExecStart=/opt/kdhcp-guard/venv/bin/python3 main.py
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
2. Enable and start the service:
   ```bash
   systemctl daemon-reload
   systemctl enable --now kdhcp-guard
   ```

---

## Kea DHCP Configuration Structure
KDHCP-Guard expects your Kea configuration in `/etc/kea/kea-dhcp4.conf` to define `shared-networks` or `subnet4` blocks, with static host reservations either defined inline or pulled in via Kea `<?include "..."?>` directives:

```json
{
  "Dhcp4": {
    "lease-database": {
      "type": "memfile",
      "persist": true,
      "name": "/var/lib/kea/kea-leases4.csv"
    },
    "shared-networks": [
      {
        "name": "YOUR-NETWORK-NAME",
        "subnet4": [
          {
            "subnet": "192.168.10.0/24",
            "pools": [ { "pool": "192.168.10.100 - 192.168.10.200" } ],
            "reservations": [
              "<?include \"/etc/kea/reservations-subnet1.json\"?>"
            ]
          }
        ]
      }
    ],
    "loggers": [
      {
        "name": "kea-dhcp4",
        "output_options": [
          { "output": "/var/log/kea-dhcp4.log" }
        ],
        "severity": "INFO"
      }
    ]
  }
}
```

And your included reservation files structured as JSON reservation arrays:
```json
[
  {
    "hostname": "host-1",
    "hw-address": "aa:bb:cc:dd:ee:01",
    "ip-address": "192.168.10.10"
  },
  {
    "hostname": "host-2",
    "hw-address": "aa:bb:cc:dd:ee:02",
    "ip-address": "192.168.10.11"
  }
]
```
> **Note:** KDHCP-Guard only scans included reservation files matching the expected configuration extension for the **Add Host** dropdown, allowing you to keep separate include files for other Kea options without cluttering the UI.

---

## Running & Usage Guide

### Service & CLI Commands
* **Start / Stop / Restart service:**
  ```bash
  systemctl start kdhcp-guard
  systemctl stop kdhcp-guard
  systemctl restart kdhcp-guard
  ```
* **Run manually in CLI (for debugging/development):**
  ```bash
  cd /opt/kdhcp-guard
  source ./venv/bin/activate
  python3 main.py
  ```
  *(Press `Ctrl+C` **twice** to stop the server, then type `deactivate` to exit the virtual environment.)*

### Logging In
Navigate to `[https://your.server.fqdn](https://your.server.fqdn)` in your browser.

<img width="512" height="503" alt="Login Screen" src="[https://github.com/user-attachments/assets/3f6a4c0d-0eeb-4404-af36-72925f1182be](https://github.com/user-attachments/assets/3f6a4c0d-0eeb-4404-af36-72925f1182be)" />

* **Default Username:** `admin`
* **Default Password:** `password`

> **Important:** Immediately go to **Admin → User Administration** in the side panel to change the default `admin` password.

### Dashboard & Live Activity
* **Service Controls:** The top-right header displays `START`, `STOP`, and `RESTART` buttons alongside a live status indicator (green when `kea-dhcp4-server` is active, red when stopped).

  <img width="191" height="48" alt="Service Controls" src="[https://github.com/user-attachments/assets/117269dc-f296-4711-85df-8ec19dcac42e](https://github.com/user-attachments/assets/117269dc-f296-4711-85df-8ec19dcac42e)" />

* **Live View:** Streams both the Kea DHCP log file and the active Kea lease file in real time. Includes font-size controls, stream clearing, and instant text search filtering.

  <img width="1487" height="894" alt="Live Activity View" src="[https://github.com/user-attachments/assets/26c401e0-942c-4107-bea6-ac204ffd87f9](https://github.com/user-attachments/assets/26c401e0-942c-4107-bea6-ac204ffd87f9)" />

  <img width="172" height="77" alt="Font Controls" src="[https://github.com/user-attachments/assets/fcf59de3-c928-4288-9c20-0fba61913e2e](https://github.com/user-attachments/assets/fcf59de3-c928-4288-9c20-0fba61913e2e)" /> <img width="238" height="128" alt="Stream Search" src="[https://github.com/user-attachments/assets/b90729f8-a52e-4005-980b-2ab11c6152b1](https://github.com/user-attachments/assets/b90729f8-a52e-4005-980b-2ab11c6152b1)" />

### Network Segments & Client Tiles
* Clicking any subnet under **Network Segments** displays tiles for all leased (`LEASED`) and static (`STATIC`) hosts in that subnet, including remaining lease countdowns.
* Tiles can be sorted by **Hostname**, **IP Address**, or **Live Hosts**.

  <img width="321" height="105" alt="Sort Options" src="[https://github.com/user-attachments/assets/109ba1d2-dbbc-42a6-8816-35e503b135b6](https://github.com/user-attachments/assets/109ba1d2-dbbc-42a6-8816-35e503b135b6)" />

* **Ping Graphs:** Click the upper body of any client tile to view its live latency graph. *(Note: If a host blocks ICMP ping, its status icon remains red and no latency graph is plotted.)*

  <img width="1474" height="509" alt="Network Segments Grid" src="[https://github.com/user-attachments/assets/dfc960fa-84e1-45e0-a8f0-a7a4ef60872b](https://github.com/user-attachments/assets/dfc960fa-84e1-45e0-a8f0-a7a4ef60872b)" />

* **Client Details & Deletion:** Click the **Details** footer on any tile to add or edit notes (`Description`, `Admin`, `Comments`). Clicking the trash icon deletes a static host from your Kea configuration and database—**use with caution** (dynamic leases cannot be deleted via this button).

  <img width="422" height="496" alt="Client Details Modal" src="[https://github.com/user-attachments/assets/efd03ac4-0f5a-4fd8-a7cc-b8c3cc011315](https://github.com/user-attachments/assets/efd03ac4-0f5a-4fd8-a7cc-b8c3cc011315)" />

### Static Registration & User Administration
* **Add / Modify Host:** Under **Admin → Static Registration/Modification**, select a target configuration file and enter a Hostname, IP, and MAC address. Clicking the Hostname field lets you pick an existing static host to auto-fill and update its record. Duplicate hostnames, IPs, or MACs across files are automatically flagged.

  <img width="553" height="591" alt="Static Registration Form" src="[https://github.com/user-attachments/assets/b01af275-584f-44d2-bfb5-85a63974199e](https://github.com/user-attachments/assets/b01af275-584f-44d2-bfb5-85a63974199e)" />

* **User Administration:** Add new admin accounts or reset passwords under **Admin → User Administration**.

  <img width="935" height="336" alt="User Administration" src="[https://github.com/user-attachments/assets/a6fb9387-accb-4e8c-8469-a0627d7c0830](https://github.com/user-attachments/assets/a6fb9387-accb-4e8c-8469-a0627d7c0830)" />

---

## Customizing Ping & Refresh Intervals
By default, tiles refresh every **10 seconds**, and clients are pinged every **1 minute** across a **30-minute** rolling graph window. To adjust these intervals (for example, pinging every 2 minutes over a 60-minute window):

1. **`main.py`:**
   ```python
   # In ping_scheduler():
   await asyncio.sleep(60)   # Change to 120

   # In get_ping_history(ip):
   timedelta(minutes=30)     # Change to minutes=60
   ```
2. **`index.html`** *(just before the closing `</script>` tag)*:
   ```javascript
   }, 60000);                // Change to 120000
   ```
3. **Restart the backend service** *(required after editing `main.py`)*:
   ```bash
   systemctl restart kdhcp-guard
   ```

---

## Database & Backup Notes
Ping history, user credentials, and client metadata are stored in local SQLite databases inside `/opt/kdhcp-guard`:
* **Forgot Admin Password:** Replace `user.db` with a fresh copy from this repository to reset credentials back to `admin` / `password`.
* **Client Descriptions:** Back up your client metadata SQLite file via a daily `cron` job—if lost, descriptions cannot be recovered from Kea config files.
* **Ping History:** Auto-generated on startup; if deleted, a fresh database is created automatically.

---

## Changelog

### 29 March 2026
* Tiles and ping graphs now update dynamically via WebSockets without full-page reloads.
* Newly leased dynamic clients automatically appear in the subnet grid; static reservation status icons automatically switch between red and green based on reachability.
* Updated default ping frequency to 1-minute intervals over a 30-minute window, with tile state checks every 10 seconds.

### 27 March 2026
* Added remaining lease time countdowns directly onto leased client tiles.

  <img width="603" height="169" alt="Remaining Lease Time" src="[https://github.com/user-attachments/assets/96c89d8a-527f-4f90-8efc-95517b0c0171](https://github.com/user-attachments/assets/96c89d8a-527f-4f90-8efc-95517b0c0171)" />

### 26 March 2026
* Added live lease file streaming under **Live Activity**.
* Added **Sort by Live Hosts** option under **Network Segments**.
* Renamed *Static Registration* to **Static Registration/Modification** and *Systems Administration* to **User Administration**.

---

## Roadmap & Design Philosophy
* **To Do:** Move hardcoded paths (Kea config/lease/log file paths, SQLite paths, and refresh intervals) into an external configuration file.
* **Never To Do:** Edit global Kea DHCP server options or subnet pool definitions directly from the Web UI—this tool is strictly focused on host visibility and static reservation management.
