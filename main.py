import re
import os
import glob
import json
import csv
import asyncio
import httpx
import aiosqlite
import subprocess
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from fastapi.staticfiles import StaticFiles
from passlib.context import CryptContext

# --- CONFIGURATION (KEA DHCP4) ---
MAIN_CONF = "/etc/kea/kea-dhcp4.conf"
POOL_DIR = "/etc/kea/dhcpd-pools"
LOG_FILE = "/var/log/kea/kea-dhcp4.log"
LEASES_FILE = "/var/lib/kea/kea-leases4.csv"
KEA_SERVICE = "kea-dhcp4-server"

# Kea Control Agent API
KEA_AGENT_URL = "http://127.0.0.1:8000"
KEA_API_USER = "kea-api"
KEA_API_PASS = "<kea-api-password>"

# SQLite Databases
DB_PATH = "/opt/kdhcp-guard/ping_history.db"
DETAILS_DB = "/opt/kdhcp-guard/device_details.db"
USERS_DB = "/opt/kdhcp-guard/users.db"

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
reported_macs = set()

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    asyncio.create_task(ping_scheduler())
    yield

app = FastAPI(lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_credentials=True)

class NewReservation(BaseModel):
    hostname: str
    mac: str
    ip: str
    target: str

class DeviceDetails(BaseModel):
    mac: str
    description: str = ""
    admin_name: str = ""
    comments: str = ""

class UserLogin(BaseModel):
    username: str
    password: str

# --- KEA CONTROL AGENT HELPER ---
async def kea_command(command: str, service: list = None, arguments: dict = None):
    payload = {"command": command}
    if service:
        payload["service"] = service
    if arguments:
        payload["arguments"] = arguments
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                KEA_AGENT_URL,
                json=payload,
                auth=(KEA_API_USER, KEA_API_PASS)
            )
            return resp.json()
    except Exception as e:
        return [{"result": 1, "text": str(e)}]

async def reload_kea_config():
    res = await kea_command("config-reload", service=["dhcp4"])
    if isinstance(res, list) and len(res) > 0 and res[0].get("result") == 0:
        return True
    # Fallback to systemctl if control socket path differs or agent is stopped
    os.system(f"sudo systemctl restart {KEA_SERVICE}")
    return True

# --- DATABASE & PING LOGIC ---
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS pings (ip TEXT, latency REAL, timestamp DATETIME)")
        await db.commit()
    async with aiosqlite.connect(DETAILS_DB) as db:
        await db.execute('''CREATE TABLE IF NOT EXISTS details
                          (mac TEXT PRIMARY KEY, description TEXT, admin_name TEXT, comments TEXT)''')
        await db.commit()
    async with aiosqlite.connect(USERS_DB) as db:
        await db.execute('''CREATE TABLE IF NOT EXISTS users
                          (username TEXT PRIMARY KEY, password TEXT, is_admin INTEGER)''')
        cursor = await db.execute("SELECT COUNT(*) FROM users")
        row = await cursor.fetchone()
        if row and row[0] == 0:
            hashed_pw = pwd_context.hash("password")
            await db.execute("INSERT INTO users VALUES (?, ?, ?)", ("admin", hashed_pw, 1))
        await db.commit()

async def ping_ip_full(ip):
    try:
        proc = await asyncio.create_subprocess_exec(
            'ping', '-c', '1', '-W', '1', ip,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL
        )
        stdout, _ = await proc.communicate()
        if proc.returncode == 0:
            match = re.search(r"time=([\d.]+)", stdout.decode())
            latency = float(match.group(1)) if match else 1.0
            return True, latency
        return False, 0.0
    except:
        return False, 0.0

async def ping_scheduler():
    while True:
        static_hosts = parse_kea_configs(MAIN_CONF)
        static_macs = {h['mac'].lower() for h in static_hosts}
        dynamic_leases = [l for l in get_live_leases() if l['mac'].lower() not in static_macs]
        all_hosts = static_hosts + dynamic_leases

        ips = list(set(h['ip'] for h in all_hosts if 'ip' in h))
        async with aiosqlite.connect(DB_PATH) as db:
            for ip in ips:
                online, latency = await ping_ip_full(ip)
                if online:
                    await db.execute("INSERT INTO pings VALUES (?, ?, ?)", (ip, latency, datetime.now()))
            await db.execute("DELETE FROM pings WHERE timestamp < ?", (datetime.now() - timedelta(hours=24),))
            await db.commit()
        await asyncio.sleep(60)

# --- KEA JSON PARSING & FILE MANIPULATION ---
def strip_kea_comments(text: str) -> str:
    """Removes // and /* */ comments while preserving strings (e.g., URLs)."""
    pattern = r'("[^"\\]*(?:\\.[^"\\]*)*")|(/\*[\s\S]*?\*/|//[^\r\n]*)'
    return re.sub(pattern, lambda m: m.group(1) if m.group(1) else "", text)

def parse_json_fragment(content: str) -> list:
    """Parses a Kea JSON include file (comma-separated objects without outer brackets)."""
    cleaned = strip_kea_comments(content).strip()
    if not cleaned:
        return []
    # Remove trailing comma if present before wrapping in []
    cleaned = re.sub(r',\s*$', '', cleaned)
    try:
        data = json.loads(f"[{cleaned}]")
        return data if isinstance(data, list) else []
    except Exception as e:
        print(f"JSON Fragment Parse Error: {e}")
        return []

def get_all_config_files():
    files = [MAIN_CONF]
    if os.path.exists(POOL_DIR):
        files.extend(glob.glob(os.path.join(POOL_DIR, "*.json")))
    return list(set(files))

def parse_kea_configs(main_path):
    hosts = []
    files_to_read = [main_path]
    processed_files = set()

    while files_to_read:
        current_file = files_to_read.pop()
        if current_file in processed_files or not os.path.exists(current_file):
            continue
        try:
            with open(current_file, 'r', encoding='utf-8', errors='ignore') as f:
                raw_content = f.read()

            if current_file == main_path:
                # Find <?include "/path/to/file.json" ?>
                includes = re.findall(r'<\?include\s+"([^"]+)"\s*\?>', raw_content)
                for inc in includes:
                    if "*" in inc:
                        files_to_read.extend(glob.glob(inc))
                    else:
                        files_to_read.append(inc)

                # Replace <?include ... ?> with dummy objects so main config parses as valid JSON
                sanitized = re.sub(r'<\?include\s+"[^"]+"\s*\?>', '{}', raw_content)
                sanitized = strip_kea_comments(sanitized)
                sanitized = re.sub(r',(\s*[}\]])', r'\1', sanitized)
                data = json.loads(sanitized)
                dhcp4 = data.get("Dhcp4", {})

                # Check global reservations in main file
                for res in dhcp4.get("reservations", []):
                    if "hostname" in res and "hw-address" in res and "ip-address" in res:
                        hosts.append({
                            "name": res["hostname"],
                            "mac": res["hw-address"].lower(),
                            "ip": res["ip-address"],
                            "source": os.path.basename(current_file)
                        })
                # Check subnet-level reservations if any exist
                for sn in dhcp4.get("shared-networks", []):
                    for sub in sn.get("subnet4", []):
                        for res in sub.get("reservations", []):
                            if "hostname" in res and "hw-address" in res and "ip-address" in res:
                                hosts.append({
                                    "name": res["hostname"],
                                    "mac": res["hw-address"].lower(),
                                    "ip": res["ip-address"],
                                    "source": os.path.basename(current_file)
                                })
            else:
                # Included JSON fragment file (e.g., mobile.json)
                items = parse_json_fragment(raw_content)
                for res in items:
                    if isinstance(res, dict) and "hostname" in res and "hw-address" in res and "ip-address" in res:
                        hosts.append({
                            "name": res["hostname"],
                            "mac": res["hw-address"].lower(),
                            "ip": res["ip-address"],
                            "source": os.path.basename(current_file)
                        })
        except Exception as e:
            print(f"Error parsing {current_file}: {e}")

        processed_files.add(current_file)

    return hosts

def scan_for_conflicts(hostname, mac, ip):
    mac = mac.lower()
    for host in parse_kea_configs(MAIN_CONF):
        file_path = MAIN_CONF if host["source"] == os.path.basename(MAIN_CONF) else os.path.join(POOL_DIR, host["source"])
        if host["name"].lower() == hostname.lower():
            return True, file_path, "HOSTNAME", host["name"]
        if host["mac"].lower() == mac:
            return True, file_path, "MAC", host["mac"]
        if host["ip"] == ip:
            return True, file_path, "IP", host["ip"]
    return False, None, None, None

def modify_kea_json_block(content: str, hostname: str, new_obj_dict: dict = None) -> tuple[str, bool]:
    """
    Safely finds and removes or replaces a JSON reservation object in a Kea fragment file
    by tracking { and } depth while preserving header comments and formatting.
    """
    lines = content.split('\n')
    blocks = []
    header_lines = []
    current_block = []
    brace_depth = 0
    in_string = False
    escape = False
    started_blocks = False

    for line in lines:
        stripped = line.strip()
        if not started_blocks and (stripped.startswith('//') or stripped == ''):
            header_lines.append(line)
            continue

        started_blocks = True
        current_block.append(line)

        # Count braces outside strings & comments
        i = 0
        while i < len(line):
            ch = line[i]
            if escape:
                escape = False
            elif ch == '\\' and in_string:
                escape = True
            elif ch == '"':
                in_string = not in_string
            elif not in_string:
                if ch == '/' and i + 1 < len(line) and line[i + 1] == '/':
                    break
                elif ch == '{':
                    brace_depth += 1
                elif ch == '}':
                    brace_depth -= 1
            i += 1

        if brace_depth == 0 and any('{' in l for l in current_block):
            blocks.append('\n'.join(current_block))
            current_block = []

    found = False
    updated_blocks = []

    for blk in blocks:
        # Check if this block matches the target hostname
        match = re.search(r'"hostname"\s*:\s*"([^"]+)"', blk, re.IGNORECASE)
        if match and match.group(1).lower() == hostname.lower():
            found = True
            if new_obj_dict:
                formatted = json.dumps(new_obj_dict, indent=4)
                indented = '\n'.join('  ' + l for l in formatted.split('\n'))
                updated_blocks.append(indented)
        else:
            # Strip trailing comma from existing block; we'll re-join cleanly with ",\n"
            clean_blk = re.sub(r',\s*$', '', blk.rstrip())
            updated_blocks.append(clean_blk)

    if not found:
        return content, False

    out = '\n'.join(header_lines)
    if out and not out.endswith('\n'):
        out += '\n'
    if updated_blocks:
        out += ',\n'.join(updated_blocks) + '\n'
    return out, True

def get_live_leases():
    """Parses Kea CSV lease file (/var/lib/kea/kea-leases4.csv)."""
    active_by_mac = {}
    if not os.path.exists(LEASES_FILE):
        return []
    try:
        with open(LEASES_FILE, "r", encoding="utf-8", errors="ignore") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ip = row.get("address", "").strip()
                mac = row.get("hwaddr", "").strip().lower()
                state = row.get("state", "0").strip()
                hostname = row.get("hostname", "").strip() or "Dynamic Device"
                expire_ts = row.get("expire", "").strip()

                if not ip or not mac:
                    continue

                # Kea state: 0 = default/active, 1 = declined, 2 = expired-reclaimed
                if state == "0":
                    ends_str = None
                    if expire_ts.isdigit():
                        dt = datetime.fromtimestamp(int(expire_ts), tz=timezone.utc)
                        ends_str = dt.strftime("%Y/%m/%d %H:%M:%S")
                    active_by_mac[mac] = {
                        "ip": ip,
                        "mac": mac,
                        "hostname": hostname,
                        "state": "active",
                        "ends": ends_str
                    }
                elif mac in active_by_mac:
                    del active_by_mac[mac]
    except Exception as e:
        print(f"Error reading Kea leases CSV: {e}")

    return list(active_by_mac.values())

# --- AUTHENTICATION ROUTES ---
@app.post("/api/login")
async def login(user: UserLogin):
    async with aiosqlite.connect(USERS_DB) as db:
        cursor = await db.execute("SELECT password FROM users WHERE username = ?", (user.username,))
        row = await cursor.fetchone()
        if row and pwd_context.verify(user.password, row[0]):
            return {"status": "success"}
        raise HTTPException(status_code=401, detail="Invalid credentials")

@app.get("/api/settings/list-users")
async def list_users():
    async with aiosqlite.connect(USERS_DB) as db:
        cursor = await db.execute("SELECT username FROM users")
        rows = await cursor.fetchall()
        return [r[0] for r in rows]

@app.post("/api/settings/add-user")
async def add_user(user: UserLogin):
    hashed_pw = pwd_context.hash(user.password)
    try:
        async with aiosqlite.connect(USERS_DB) as db:
            await db.execute("INSERT INTO users (username, password, is_admin) VALUES (?, ?, ?)", (user.username, hashed_pw, 0))
            await db.commit()
        return {"status": "success", "message": f"User {user.username} created"}
    except:
        return {"status": "error", "message": "User already exists"}

@app.post("/api/settings/update-password")
async def update_password(user: UserLogin):
    hashed_pw = pwd_context.hash(user.password)
    async with aiosqlite.connect(USERS_DB) as db:
        await db.execute("UPDATE users SET password = ? WHERE username = ?", (hashed_pw, user.username))
        await db.commit()
    return {"status": "success", "message": "Password updated successfully"}

# --- STANDARD ROUTES ---
@app.get("/api/hostnames")
async def get_all_hostnames():
    hosts = parse_kea_configs(MAIN_CONF)
    return sorted(list(set(h["name"] for h in hosts)))

@app.get("/api/config-schema")
async def get_config_schema():
    if not os.path.exists(MAIN_CONF):
        return {"subnets": [], "includes": []}
    subnets = []
    active_includes = []
    try:
        with open(MAIN_CONF, "r", encoding="utf-8", errors="ignore") as f:
            raw_content = f.read()

        # Extract JSON include files
        raw_inc = re.findall(r'<\?include\s+"/etc/kea/dhcpd-pools/([^"]+)"\s*\?>', raw_content)
        active_includes = sorted(list(set(inc for inc in raw_inc if inc.endswith('.json'))))

        # Parse Kea JSON for subnets and pools
        sanitized = re.sub(r'<\?include\s+"[^"]+"\s*\?>', '{}', raw_content)
        sanitized = strip_kea_comments(sanitized)
        sanitized = re.sub(r',(\s*[}\]])', r'\1', sanitized)
        data = json.loads(sanitized)
        dhcp4 = data.get("Dhcp4", {})

        all_subnet_objs = list(dhcp4.get("subnet4", []))
        for sn in dhcp4.get("shared-networks", []):
            all_subnet_objs.extend(sn.get("subnet4", []))

        for sub in all_subnet_objs:
            cidr = sub.get("subnet", "")
            net_ip = cidr.split('/')[0] if '/' in cidr else cidr
            prefix = ".".join(net_ip.split('.')[:3]) + "."
            pools = sub.get("pools", [])
            if pools:
                pool_range = pools[0].get("pool", "")
            else:
                pool_range = f"{prefix}1 - {prefix}254"
            subnets.append({
                "network": cidr,
                "range": pool_range,
                "prefix": prefix
            })
    except Exception as e:
        print(f"Schema parse error: {e}")

    return {"subnets": subnets, "includes": active_includes}

@app.get("/api/data")
async def get_data():
    static_hosts = parse_kea_configs(MAIN_CONF)
    static_macs = {h['mac'].lower() for h in static_hosts}
    dynamic_leases = [l for l in get_live_leases() if l['mac'].lower() not in static_macs]
    all_hosts = static_hosts + dynamic_leases

    ips = [h['ip'] for h in all_hosts]
    results = await asyncio.gather(*(ping_ip_full(ip) for ip in ips))
    for i, (online, _) in enumerate(results):
        all_hosts[i]['status'] = "online" if online else "offline"
    return {"hosts": all_hosts, "alerts_count": len(reported_macs)}

@app.get("/api/ping-history/{ip}")
async def get_ping_history(ip: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT latency, timestamp FROM pings WHERE ip = ? AND timestamp > ? ORDER BY timestamp ASC", (ip, datetime.now() - timedelta(minutes=30)))
        rows = await cursor.fetchall()
        return [{"y": r[0], "x": r[1]} for r in rows]

@app.get("/api/get-details/{mac}")
async def get_details(mac: str):
    async with aiosqlite.connect(DETAILS_DB) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM details WHERE mac = ?", (mac.lower(),))
        row = await cursor.fetchone()
        return dict(row) if row else {"description": "", "admin_name": "", "comments": ""}

@app.post("/api/save-details")
async def save_details(det: DeviceDetails):
    async with aiosqlite.connect(DETAILS_DB) as db:
        await db.execute('''INSERT INTO details (mac, description, admin_name, comments)
                          VALUES (?,?,?,?) ON CONFLICT(mac)
                          DO UPDATE SET description=excluded.description, admin_name=excluded.admin_name, comments=excluded.comments''',
                          (det.mac.lower(), det.description, det.admin_name, det.comments))
        await db.commit()
    return {"status": "success"}

@app.post("/api/service/{action}")
async def service_control(action: str):
    if action not in ["start", "stop", "restart", "reload"]:
        return {"status": "error", "message": "Invalid action"}
    try:
        if action == "reload":
            await reload_kea_config()
            return {"status": "success", "message": "Kea DHCP4 config reloaded"}
        os.system(f"sudo systemctl {action} {KEA_SERVICE}")
        return {"status": "success", "message": f"Kea DHCP4 service {action}ed"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.get("/api/service/status")
async def get_service_status():
    try:
        result = subprocess.run(["systemctl", "is-active", KEA_SERVICE], capture_output=True, text=True)
        is_active = result.stdout.strip() == "active"
        return {"active": is_active}
    except:
        return {"active": False}

@app.post("/api/add-host")
async def add_host(res: NewReservation):
    ip_pattern = r"^(?:[0-9]{1,3}\.){3}[0-9]{1,3}$"
    mac_pattern = r"^([0-9a-fA-F]{2}[:-]){5}([0-9a-fA-F]{2})$"
    if not re.match(ip_pattern, res.ip) or any(int(o) > 255 for o in res.ip.split('.')):
        return {"status": "error", "message": "Invalid IP Address format or range"}
    if not re.match(mac_pattern, res.mac):
        return {"status": "error", "message": "Invalid MAC Address format"}

    exists, source_path, m_type, m_val = scan_for_conflicts(res.hostname, res.mac, res.ip)
    target_path = os.path.join(POOL_DIR, res.target)

    new_reservation = {
        "hostname": res.hostname,
        "hw-address": res.mac.lower(),
        "ip-address": res.ip
    }

    if exists:
        source_name = os.path.basename(source_path)
        if source_name != res.target:
            return {"status": "error", "message": f"CONFLICT: {m_type} ({m_val}) exists in {source_name}"}

        with open(source_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        new_content, found = modify_kea_json_block(content, res.hostname, new_obj_dict=new_reservation)
        if found:
            with open(source_path, 'w', encoding='utf-8') as f:
                f.write(new_content)
            await reload_kea_config()
            return {"status": "success", "message": f"Updated {res.hostname} in {source_name}"}
        else:
            return {"status": "error", "message": f"CONFLICT: {m_type} ({m_val}) already exists in {source_name}"}

    # Append new reservation to the JSON fragment file
    if not os.path.exists(target_path):
        return {"status": "error", "message": f"Target file {res.target} not found"}

    with open(target_path, "r", encoding='utf-8', errors='ignore') as f:
        existing_content = f.read().rstrip()

    formatted = json.dumps(new_reservation, indent=4)
    indented = '\n'.join('  ' + l for l in formatted.split('\n'))

    # Check if there is an existing JSON object in the file (ignoring comments)
    if '{' in strip_kea_comments(existing_content):
        last_brace = existing_content.rfind('}')
        after_brace = existing_content[last_brace + 1:]
        # Only add a comma after the last '}' if one isn't already there
        if not after_brace.lstrip().startswith(','):
            existing_content = existing_content[:last_brace + 1] + ',' + after_brace
        updated_content = f"{existing_content}\n{indented}\n"
    else:
        updated_content = f"{existing_content}\n\n{indented}\n" if existing_content else f"{indented}\n"

    with open(target_path, "w", encoding='utf-8') as f:
        f.write(updated_content)
    await reload_kea_config()
    return {"status": "success", "message": "Host successfully registered!"}

@app.delete("/api/delete-host/{hostname}")
async def delete_host(hostname: str):
    found = False
    for file_path in get_all_config_files():
        if file_path == MAIN_CONF or not os.path.exists(file_path):
            continue

        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        new_content, block_found = modify_kea_json_block(content, hostname)
        if block_found:
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(new_content)
            found = True

    if found:
        await reload_kea_config()
        return {"status": "success", "message": f"Deleted {hostname} and reloaded Kea"}
    return {"status": "error", "message": f"Host {hostname} not found in any pool file"}

# --- WEBSOCKETS ---
@app.websocket("/ws/logs")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                'tail', '-n', '200', LOG_FILE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await proc.communicate()
            if stdout:
                for line in stdout.decode('utf-8', errors='ignore').splitlines():
                    if line.strip():
                        await websocket.send_text(line + '\n')
        except Exception as e:
            print(f"History load error: {e}")

        while True:
            try:
                current_ino = os.stat(LOG_FILE).st_ino
                with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
                    f.seek(0, os.SEEK_END)
                    while True:
                        line = f.readline()
                        if line:
                            await websocket.send_text(line)
                        else:
                            await asyncio.sleep(0.5)
                            if os.stat(LOG_FILE).st_ino != current_ino:
                                break
            except FileNotFoundError:
                await asyncio.sleep(0.5)
    except Exception:
        pass

@app.websocket("/ws/leases")
async def websocket_leases_endpoint(websocket: WebSocket):
    await websocket.accept()
    try:
        try:
            with open(LEASES_FILE, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
                if content:
                    await websocket.send_text(content)
        except FileNotFoundError:
            pass

        while True:
            try:
                current_ino = os.stat(LEASES_FILE).st_ino
                with open(LEASES_FILE, "r", encoding="utf-8", errors="ignore") as f:
                    f.seek(0, os.SEEK_END)
                    while True:
                        line = f.readline()
                        if line:
                            await websocket.send_text(line)
                        else:
                            await asyncio.sleep(1)
                            current_stats = os.stat(LEASES_FILE)
                            if current_stats.st_ino != current_ino or current_stats.st_size < f.tell():
                                await websocket.send_text("__CLEAR_STREAM__")
                                with open(LEASES_FILE, "r", encoding="utf-8", errors="ignore") as new_f:
                                    new_content = new_f.read()
                                    if new_content:
                                        await websocket.send_text(new_content)
                                break
            except FileNotFoundError:
                await asyncio.sleep(1)
    except Exception as e:
        print(f"Lease WS Error: {e}")

@app.websocket("/ws/active-tiles")
async def websocket_tiles_endpoint(websocket: WebSocket):
    await websocket.accept()
    try:
        await websocket.send_json(get_live_leases())
        try:
            current_ino = os.stat(LEASES_FILE).st_ino
            current_size = os.stat(LEASES_FILE).st_size
        except FileNotFoundError:
            current_ino, current_size = 0, 0

        while True:
            await asyncio.sleep(1)
            try:
                stats = os.stat(LEASES_FILE)
                if stats.st_ino != current_ino or stats.st_size != current_size:
                    await websocket.send_json(get_live_leases())
                    current_ino = stats.st_ino
                    current_size = stats.st_size
            except FileNotFoundError:
                pass
    except Exception as e:
        print(f"Tiles WS Error: {e}")

app.mount("/", StaticFiles(directory="/opt/kdhcp-guard", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
