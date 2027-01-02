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
* **Logging:** Kea DHCP configured to output logs to a dedicated log file

---

## Installation

### 1. RSyslog & Logrotate Setup
Kea DHCPD has its own log rotation, so this is unnecessary. 

### 2. Clone & Python Environment
Clone the repository into `/opt/kdhcp-guard` and set up the virtual environment:

```bash
cd /opt
git clone https://github.com/markdesilva/kdhcp-guard.git
cd /opt/kdhcp-guard

apt install -y python3-venv
python3 -m venv venv
source venv/bin/activate

pip install fastapi "uvicorn[standard]" httpx aiosqlite passlib websockets pydantic bcrypt
```

### 3. Webserver Reverse Proxy (Apache / NGINX)
Configure your web server to terminate SSL and proxy both standard HTTP requests and WebSocket connections (`/ws/logs`, `/ws/leases`, `/ws/active-tiles`) to Uvicorn on port `8080`.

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

       SSLEngine on
       SSLCertificateFile /full/path/to/your/certfile
       SSLCertificateKeyFile /full/path/to/your/keyfile

       ProxyPreserveHost On

       # --- 0. Block Sensitive Files (BEFORE ProxyPass) ---
       # Block hidden files/dirs (.git, .env, etc.) except Let's Encrypt (.well-known)
       <LocationMatch "/\.(?!well-known)">
           Require all denied
       </LocationMatch>

       # Block databases, journals, Python source, and docs
       <LocationMatch "(?i)\.(db|db-journal|db-wal|db-shm|sqlite|sqlite3|py|pyc|md|txt|log)$">
           Require all denied
       </LocationMatch>

       # Block LICENSE, README, and venv directory
       <LocationMatch "(?i)^/(LICENSE|README|venv)(/|$)">
           Require all denied
       </LocationMatch>
    
       <Location /ws/logs>
           ProxyPass ws://127.0.0.1:8080/ws/logs
           ProxyPassReverse ws://127.0.0.1:8080/ws/logs
       </Location>

       <Location /ws/leases>
           ProxyPass ws://127.0.0.1:8080/ws/leases
           ProxyPassReverse ws://127.0.0.1:8080/ws/leases
       </Location>

       <Location /ws/active-tiles>
           ProxyPass ws://127.0.0.1:8080/ws/active-tiles
           ProxyPassReverse ws://127.0.0.1:8080/ws/active-tiles
       </Location>

       ProxyPass /api http://127.0.0.1:8080/api
       ProxyPassReverse /api http://127.0.0.1:8080/api

       ProxyPass / http://127.0.0.1:8080/
       ProxyPassReverse / http://127.0.0.1:8080/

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

       # Default headers (inherited by /api/ and /, NOT by /ws/* blocks below)
       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto https;

       # --- 0. Block Sensitive Files (BEFORE proxy_pass) ---
       # Block hidden files/dirs (.git, .env, etc.) except Let's Encrypt (.well-known)
       location ~ /\.(?!well-known) {
           return 403;
       }

       # Block databases, journals, Python source, and docs
       location ~* \.(db|db-journal|db-wal|db-shm|sqlite|sqlite3|py|pyc|md|txt|log)$ {
           return 403;
       }
   
       # Block LICENSE, README, and venv directory
       location ~* ^/(LICENSE|README|venv)(/|$) {
           return 403;
       }

       # --- 1. WebSocket Proxy (repeat proxy_set_header so none are dropped) ---
       location ~ ^/ws/(logs|leases|active-tiles)$ {
           proxy_pass http://127.0.0.1:8080;
           proxy_http_version 1.1;
           proxy_set_header Upgrade $http_upgrade;
           proxy_set_header Connection "upgrade";
           proxy_set_header Host $host;
           proxy_set_header X-Real-IP $remote_addr;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto https;
           proxy_read_timeout 86400;
       }

       # --- 2. Standard API Proxy ---
       location /api/ {
           proxy_pass http://127.0.0.1:8080/api/;
       }

       # --- 3. Catch-All Frontend Proxy ---
       location / {
           proxy_pass http://127.0.0.1:8080/;
       }
   }
   ```
2. Enable the site and reload NGINX:
   ```bash
   ln -s /etc/nginx/sites-available/kdhcp-guard-ssl /etc/nginx/sites-enabled/
   systemctl reload nginx
   ```
</details>

If you are using a trunk IP to manage DHCP over multiple vLANS, use the trunk IP instead of 127.0.0.1 for the proxy configuration. Remember to configure main.py to use the trunk IP for the KEA_AGENT_URL as well.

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

### Security
  * **Local Security:**
    Ensure main.py and *.db files to prevent local users from being able to read the files.
    
  * **Web Security:**
    Apache and NGINX configs already prevent the web from serving the main.py, any database files or anything under venv.

### Logging In
Navigate to `[https://your.server.fqdn](https://your.server.fqdn)` in your browser.

<img width="512" height="503" alt="6" src="https://github.com/user-attachments/assets/05376b56-5877-4d76-8c05-d51d9ca634af" />

* **Default Username:** `admin`
* **Default Password:** `password`

<img width="1487" height="894" alt="7" src="https://github.com/user-attachments/assets/0dd1547d-aa92-428f-b1c8-91c93d2b447f" />

> **Important:** Immediately go to **Admin → User Administration** in the side panel to change the default `admin` password.

### Dashboard & Live Activity
* **Service Controls:** The top-right header displays `START`, `STOP`, and `RESTART` buttons alongside a live status indicator (green when `kea-dhcp4-server` is active, red when stopped).

 <img width="191" height="48" alt="8" src="https://github.com/user-attachments/assets/3d66e850-d43f-48de-aeff-a7182cae7fcf" />

* **Live View:** Streams both the Kea DHCP log file and the active Kea lease file in real time. Includes font-size controls, stream clearing, and instant text search filtering.

  <img width="238" height="128" alt="10" src="https://github.com/user-attachments/assets/a0414350-2da6-4e03-b325-78638177116d" />
  <img width="172" height="77" alt="9" src="https://github.com/user-attachments/assets/9252f53e-1411-4c87-a11f-d033251fcd0d" />

### Network Segments & Client Tiles
* Clicking any subnet under **Network Segments** displays tiles for all leased (`LEASED`) and static (`STATIC`) hosts in that subnet, including remaining lease countdowns.
* Tiles can be sorted by **Hostname**, **IP Address**, or **Live Hosts**.

  <img width="1474" height="509" alt="11" src="https://github.com/user-attachments/assets/ea4b026c-ef70-4992-a196-a1fc289c990a" />
  
* **Ping Graphs:** Click the upper body of any client tile to view its live latency graph. *(Note: If a host blocks ICMP ping, its status icon remains red and no latency graph is plotted.)*

  <img width="422" height="496" alt="12" src="https://github.com/user-attachments/assets/3ce5921c-8fdd-44a9-9648-98470abe7646" />

* **Client Details & Deletion:** Click the **Details** footer on any tile to add or edit notes (`Description`, `Admin`, `Comments`). Clicking the trash icon deletes a static host from your Kea configuration and database—**use with caution** (dynamic leases cannot be deleted via this button).

  <img width="553" height="591" alt="13" src="https://github.com/user-attachments/assets/dd161026-95fa-4788-bdee-c3f519da6d98" />

### Static Registration & User Administration
* **Add / Modify Host:** Under **Admin → Static Registration/Modification**, select a target configuration file and enter a Hostname, IP, and MAC address. Clicking the Hostname field lets you pick an existing static host to auto-fill and update its record. Duplicate hostnames, IPs, or MACs across files are automatically flagged.

  <img width="935" height="336" alt="14" src="https://github.com/user-attachments/assets/cf84a055-07d2-4544-9d07-14d0b74facd7" />

* **User Administration:** Add new admin accounts or reset passwords under **Admin → User Administration**.

  <img width="346" height="163" alt="5" src="https://github.com/user-attachments/assets/327ac0b6-7c63-47f5-965d-4c5dfb46bf9f" />


* **Loggin Out:** Click on Admin -> Sign Out to log out - you will be prompted to confirm the log out.

  <img width="391" height="178" alt="15" src="https://github.com/user-attachments/assets/57fff67d-95f1-4036-a794-d670c2d2bc69" />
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

## Roadmap & Design Philosophy
* **To Do:** Move hardcoded paths (Kea config/lease/log file paths, SQLite paths, and refresh intervals) into an external configuration file.
* **Never To Do:** Edit global Kea DHCP server options or subnet pool definitions directly from the Web UI—this tool is strictly focused on host visibility and static reservation management.
