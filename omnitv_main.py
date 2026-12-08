import os
import sys
import json
import base64
import urllib.request
import ssl
import re
import glob
import shutil
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.backends import default_backend

# ---------------------------------------------------------
# 1. READ MASTER KEY & IV FROM SECRETS (NO EXPOSED BYTES)
# ---------------------------------------------------------
MASTER_KEY_HEX = os.environ.get('OMNI_MASTER_KEY')
MASTER_IV_HEX  = os.environ.get('OMNI_MASTER_IV')

if not MASTER_KEY_HEX:
    raise ValueError("CRITICAL: OMNI_MASTER_KEY environment variable is not set!")
if not MASTER_IV_HEX:
    raise ValueError("CRITICAL: OMNI_MASTER_IV environment variable is not set!")

MASTER_KEY = bytes.fromhex(MASTER_KEY_HEX.strip())
MASTER_IV  = bytes.fromhex(MASTER_IV_HEX.strip())

def decrypt_with_master_key(encrypted_b64):
    """Decrypts local repository .enc files using the Master Key."""
    try:
        raw_ct = base64.b64decode(encrypted_b64.strip())
        cipher = Cipher(algorithms.AES(MASTER_KEY), modes.CBC(MASTER_IV), backend=default_backend())
        decryptor = cipher.decryptor()
        padded = decryptor.update(raw_ct) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return (unpadder.update(padded) + unpadder.finalize()).decode('utf-8', errors='replace')
    except Exception as e:
        print(f"Error decrypting local enc file: {e}")
        return ""

# ---------------------------------------------------------
# 2. GENERATE ROTATING SESSION KEY (Changes every run)
# ---------------------------------------------------------
SESSION_KEY = os.urandom(32)
SESSION_IV = os.urandom(16)

def encrypt_with_session_key(data_string):
    padder = padding.PKCS7(128).padder()
    padded_data = padder.update(data_string.encode('utf-8')) + padder.finalize()
    cipher = Cipher(algorithms.AES(SESSION_KEY), modes.CBC(SESSION_IV), backend=default_backend())
    encryptor = cipher.encryptor()
    ct = encryptor.update(padded_data) + encryptor.finalize()
    return base64.b64encode(SESSION_IV + ct).decode('utf-8')

def encrypt_session_key():
    payload = base64.b64encode(SESSION_KEY + SESSION_IV).decode('utf-8')
    padder = padding.PKCS7(128).padder()
    padded_data = padder.update(payload.encode('utf-8')) + padder.finalize()
    cipher = Cipher(algorithms.AES(MASTER_KEY), modes.CBC(MASTER_IV), backend=default_backend())
    encryptor = cipher.encryptor()
    ct = encryptor.update(padded_data) + encryptor.finalize()
    return base64.b64encode(ct).decode('utf-8')

# ---------------------------------------------------------
# 3. M3U HEADER & EPG SOURCES (READ STRICTLY FROM SECRETS)
# ---------------------------------------------------------
EPG_URL    = os.environ.get("EPG_URL", "").strip()
raw_header = os.environ.get("M3U_OUTPUT_HEADER", "").strip()

def build_m3u_header():
    if raw_header and ("x-tvg-url" in raw_header or "url-tvg" in raw_header):
        return raw_header.rstrip() + "\n"
    elif EPG_URL:
        return f'#EXTM3U x-tvg-url="{EPG_URL}" url-tvg="{EPG_URL}"\n'
    elif raw_header:
        return raw_header.rstrip() + "\n"
    else:
        return "#EXTM3U\n"

OUTPUT_HEADER = build_m3u_header()

# ---------------------------------------------------------
# 4. PREPARE CLOUDFLARE DISTRIBUTION DIRECTORY
# ---------------------------------------------------------
DIST_DIR = "cloudflare_dist"
if os.path.exists(DIST_DIR):
    # Clean previous build to prevent leftover unwanted files
    shutil.rmtree(DIST_DIR)
os.makedirs(DIST_DIR, exist_ok=True)

# ---------------------------------------------------------
# 5. PLAYLIST CONFIGURATION (CANONICAL OMNITV SERVERS S1 - S8 + DYNAMIC)
# ---------------------------------------------------------
BASE_PLAYLISTS = [
    {
        "id": "main",
        "name": "S1-JIO TV",
        "local_file": "gio.m3u"
    },
    {
        "id": "backup",
        "name": "S2-JIO TV+",
        "local_file": "gioplus.m3u"
    },
    {
        "id": "only_4K",
        "name": "S3-STAR SHARE",
        "local_file": "star_share.enc",
        "fallback_file": "star_share.m3u"
    },
    {
        "id": "server4",
        "name": "S4-ONLY-TELUGU",
        "local_file": "helloworld.m3u"
    },
    {
        "id": "server5",
        "name": "S5-ALL MIX",
        "local_file": "All_Mix_S5.enc",
        "fallback_file": "All_Mix_S5.enc"
    },
    {
        "id": "server6",
        "name": "S6-FANCODE LIVE",
        "local_file": "fcliv.m3u"
    },
    {
        "id": "server7",
        "name": "S7-JIOSTAR - SONYLIV",
        "local_file": "mixed_live.m3u"
    },
    {
        "id": "server8",
        "name": "S8-SUNNXT - ZEE5",
        "local_file": "zsun.m3u"
    }
]

dynamic_cfg_raw = os.environ.get("DYNAMIC_SERVERS_JSON", "").strip()
dynamic_cfg = {}
if dynamic_cfg_raw:
    try:
        dynamic_cfg = json.loads(dynamic_cfg_raw)
    except Exception as e:
        print(f"⚠️ Warning: Could not parse DYNAMIC_SERVERS_JSON: {e}")
        dynamic_cfg = {}

disabled_ids = set(dynamic_cfg.get("disabled_ids", []) or [])
overrides = dynamic_cfg.get("overrides", {}) or {}
extra_servers = dynamic_cfg.get("extra_servers", []) or []

PLAYLISTS_TO_PROCESS = []
seen_pl_ids = set()
for pl in BASE_PLAYLISTS:
    pid = pl["id"]
    if pid in disabled_ids:
        print(f"⏸️ Skipping disabled server: {pl['name']} ({pid})")
        continue
    merged = dict(pl)
    if pid in overrides and isinstance(overrides[pid], dict):
        if overrides[pid].get("name"):
            merged["name"] = overrides[pid]["name"]
        if overrides[pid].get("url"):
            merged["remote_url"] = overrides[pid]["url"]
        if overrides[pid].get("local_file"):
            merged["local_file"] = overrides[pid]["local_file"]
    PLAYLISTS_TO_PROCESS.append(merged)
    seen_pl_ids.add(pid)

for ext in extra_servers:
    if not isinstance(ext, dict):
        continue
    pid = str(ext.get("id", "")).strip()
    pname = str(ext.get("name", "")).strip()
    if not pid or not pname or pid in disabled_ids or pid in seen_pl_ids:
        continue
    if ext.get("enabled") is False:
        continue
    PLAYLISTS_TO_PROCESS.append({
        "id": pid,
        "name": pname,
        "local_file": str(ext.get("local_file", "")).strip(),
        "remote_url": str(ext.get("url") or ext.get("remote_url") or "").strip(),
        "headers": ext.get("headers") if isinstance(ext.get("headers"), dict) else {}
    })
    seen_pl_ids.add(pid)

def fetch_remote_playlist_safe(url, extra_headers=None):
    """Fetches a remote M3U/ENC playlist safely, rotating player/browser UAs if HTML decoy is returned."""
    ua_candidates = [
        "TiviMate/4.7.0",
        "OTT Navigator/1.6.7",
        "Dalvik/2.1.0 (Linux; U; Android 11)",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]
    ctx = ssl.create_default_context()
    last_body = ""
    for ua in ua_candidates:
        try:
            hdrs = {"User-Agent": ua, "Accept": "*/*"}
            if isinstance(extra_headers, dict):
                hdrs.update({str(k): str(v) for k, v in extra_headers.items()})
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=25, context=ctx) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            stripped = body.lstrip().lower()
            # Reject HTML decoy/redirect pages so player UA can retry cleanly
            if stripped.startswith("<!doctype") or stripped.startswith("<html"):
                last_body = body
                continue
            if "#EXTM3U" in body or "#EXTINF:" in body or len(body.strip()) > 32:
                return body
            last_body = body
        except Exception as e:
            print(f"⚠️ Remote fetch attempt ({ua.split('/')[0]}) failed: {type(e).__name__}")
    return "" if last_body.lstrip().lower().startswith(("<html", "<!doctype")) else last_body

# ---------------------------------------------------------
# 6. PROCESS & ENCRYPT PLAYLISTS (EXACTLY 1 ENCRYPTED FILE PER SERVER)
# ---------------------------------------------------------
print("=" * 70)
print("              OmniTV Cloudflare Master Deployer")
print("=" * 70)
if EPG_URL:
    print("[EPG Engine] ✅ EPG Attached: [PROTECTED ENDPOINT]")
else:
    print("[EPG Engine] ⚠️ No EPG_URL secret provided. Default header applied.")

config_playlists = []
report_summary = []
priority_counter = 1

for pl in PLAYLISTS_TO_PROCESS:
    target_file = pl.get("local_file")
    fallback = pl.get("fallback_file")
    remote_url = pl.get("remote_url")

    file_to_read = None
    if target_file and os.path.exists(target_file):
        file_to_read = target_file
    elif fallback and os.path.exists(fallback):
        file_to_read = fallback

    channel_count = 0
    status_str = ""
    raw_content = ""
    is_enc_payload = False

    if remote_url:
        raw_content = fetch_remote_playlist_safe(remote_url, pl.get("headers"))
        if raw_content and "#EXTM3U" not in raw_content and "#EXTINF" not in raw_content:
            is_enc_payload = True
    elif file_to_read:
        with open(file_to_read, "r", encoding="utf-8", errors="replace") as f:
            raw_content = f.read()
        is_enc_payload = file_to_read.endswith(".enc")

    if raw_content:
        if is_enc_payload:
            raw_m3u = decrypt_with_master_key(raw_content)
        else:
            raw_m3u = raw_content

        channel_count = raw_m3u.count("#EXTINF:")

        lines = raw_m3u.splitlines()
        # Cleanly strip leading empty lines and any existing #EXTM3U
        while lines and (not lines[0].strip() or lines[0].strip().upper().startswith("#EXTM3U")):
            lines.pop(0)

        all_m3u = OUTPUT_HEADER + "\n".join(lines) + "\n"
        status_str = f"✅ OK ({channel_count:,} channels)" if channel_count > 0 else "❌ FAILED (0 channels - Empty)"
    else:
        src_desc = "[SECRET REMOTE URL]" if remote_url else f"File '{target_file}' not found"
        status_str = f"❌ FAILED ({src_desc})"
        all_m3u = OUTPUT_HEADER

    if channel_count == 0:
        # Fallback dummy placeholder to maintain valid M3U structure
        all_m3u += '#EXTINF:-1 tvg-id="" tvg-name="No Channels",No Channels Available\n#placeholder\n'

    # Output strictly as playlist_<id>.enc
    output_filename = f"playlist_{pl['id']}.enc"
    encrypted_data = encrypt_with_session_key(all_m3u)
    with open(os.path.join(DIST_DIR, output_filename), "w", encoding="utf-8") as f:
        f.write(encrypted_data)

    config_playlists.append({
        "id": pl["id"],
        "name": pl["name"],
        "url": output_filename,
        "priority": priority_counter
    })

    report_summary.append({
        "num": priority_counter,
        "name": pl["name"],
        "source": "[SECRET REMOTE URL]" if remote_url else (file_to_read or str(target_file)),
        "output": output_filename,
        "channels": channel_count,
        "status": status_str
    })
    priority_counter += 1

# ---------------------------------------------------------
# 7. BUILD & ENCRYPT UNIFIED REMOTE CONFIG
# ---------------------------------------------------------
remote_config = {
    "playlists": config_playlists
}
if EPG_URL:
    remote_config["epgUrl"] = EPG_URL
    remote_config["epg_url"] = EPG_URL

with open(os.path.join(DIST_DIR, "remote_config.enc"), "w", encoding="utf-8") as f:
    f.write(encrypt_with_session_key(json.dumps(remote_config)))

# ---------------------------------------------------------
# 8. EXPORT ENCRYPTED SESSION TOKEN
# ---------------------------------------------------------
with open(os.path.join(DIST_DIR, "session_token.enc"), "w", encoding="utf-8") as f:
    f.write(encrypt_session_key())

# ---------------------------------------------------------
# 9. COPY index.html IF PRESENT
# ---------------------------------------------------------
if os.path.exists("index.html"):
    shutil.copy("index.html", os.path.join(DIST_DIR, "index.html"))

# ---------------------------------------------------------
# 10. GENERATE CLEAN REPORT & DIAGNOSTICS DASHBOARD
# ---------------------------------------------------------
print("\n" + "=" * 70)
print("                   OmniTV Deployment Summary")
print("=" * 70)
print(f"{'#':<3} {'Server Name':<23} {'Channels':<12} {'Status'}")
print("-" * 70)

has_failures = False
for item in report_summary:
    ch_text = f"{item['channels']:,}" if item['channels'] > 0 else "0"
    print(f"{item['num']:<3} {item['name']:<23} {ch_text:<12} {item['status']}")
    if item['channels'] == 0:
        has_failures = True

print("-" * 70)
if has_failures:
    print("⚠️  DIAGNOSTICS / ISSUES DETECTED:")
    for item in report_summary:
        if item['channels'] == 0:
            print(f"   -> [{item['name']}]: Source '{item['source']}' is empty or missing.")
            print(f"      Check if secret URL or syncer script failed for {item['name']}.")
print("-" * 70)

dist_files = sorted(os.listdir(DIST_DIR))
print(f"📦 Files Ready to Deploy to Cloudflare Pages ({len(dist_files)} total):")
for f in dist_files:
    size = os.path.getsize(os.path.join(DIST_DIR, f))
    print(f"   • {f:<25} ({size:,} bytes)")
print("=" * 70)
