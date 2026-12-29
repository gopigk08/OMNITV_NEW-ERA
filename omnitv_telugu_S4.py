# language: Python, file: omnitv_telugu_S4.py, runtime: GitHub Actions (Python 3.11)
import os
import re
import ssl
import time
import base64
import unicodedata
import urllib.request
from datetime import datetime, timezone
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.backends import default_backend

# ─── CONFIG (DEDICATED S4 SECRET ONLY) ──────────────────────────────
SOURCE_URL     = os.environ.get("TELUGU_S4_URL", "").strip()
EPG_URL        = os.environ.get("EPG_URL", "").strip()

TEMP_ENC_FILE  = "template.enc"
TEMP_M3U_FILE  = "template.m3u"
LOCAL_ENC_FILE = "Tel_Local.enc"
LOCAL_M3U_FILE = "Tel_Local.m3u"
OUTPUT_FILE    = "helloworld.m3u"

RETRY_COUNT = 5
RETRY_DELAY = 10

raw_header = os.environ.get("M3U_OUTPUT_HEADER", "").strip()
if raw_header:
    OUTPUT_HEADER = raw_header + "\n"
elif EPG_URL:
    OUTPUT_HEADER = f'#EXTM3U url-tvg="{EPG_URL}" x-tvg-url="{EPG_URL}"\n'
else:
    OUTPUT_HEADER = "#EXTM3U\n"

def get_master_crypto():
    hex_key = os.environ.get("OMNI_MASTER_KEY", "").strip()
    hex_iv  = os.environ.get("OMNI_MASTER_IV", "").strip()
    if not hex_key or not hex_iv:
        return None, None
    try:
        return bytes.fromhex(hex_key), bytes.fromhex(hex_iv)
    except Exception:
        return None, None

def decrypt_payload(b64_str):
    key, iv = get_master_crypto()
    if not key:
        return ""
    try:
        raw_ct = base64.b64decode(b64_str.strip())
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend())
        decryptor = cipher.decryptor()
        padded = decryptor.update(raw_ct) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8", errors="replace")
    except Exception as e:
        print(f"Decryption error: {e}")
        return ""

def make_ssl_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx

def fetch_url(url, label="S4 Playlist", retries=RETRY_COUNT):
    if not url:
        print("ERROR: TELUGU_S4_URL secret is empty!")
        return ""
    ctx = make_ssl_ctx()
    ua_list = [
        "OTT Navigator/1.6.7",
        "TiviMate/4.7.0",
        "Dalvik/2.1.0 (Linux; U; Android 11)",
        "sktechtv",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]
    for attempt in range(1, retries + 1):
        for ua in ua_list:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
                with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
                    data = resp.read().decode("utf-8", errors="replace")
                stripped = data.lstrip().lower()
                if stripped.startswith("<!doctype") or stripped.startswith("<html"):
                    continue
                if data.strip():
                    print(f"  -> Fetched {label} on attempt {attempt} ({ua.split('/')[0]})")
                    return data
            except Exception as e:
                print(f"  -> Attempt {attempt}/{retries} ({ua.split('/')[0]}) failed: {type(e).__name__}")
        if attempt < retries:
            time.sleep(RETRY_DELAY)
    return ""

def is_any_url(line):
    s = line.strip()
    return (
        s.startswith("http")
        or s.startswith("rtmp")
        or s.startswith("#http")
        or s.startswith("#rtmp")
        or s.startswith("# backup: http")
    )

def parse_source_into_blocks(content):
    lines = [l.rstrip() for l in content.splitlines()]
    blocks = []
    url_indices = [i for i, line in enumerate(lines) if is_any_url(line)]
    last_claimed_idx = -1

    for idx in url_indices:
        url_line = lines[idx].strip()
        if url_line.startswith("# backup: "):
            url_line = url_line.replace("# backup: ", "", 1)
        elif url_line.startswith("#http") or url_line.startswith("#rtmp"):
            url_line = url_line[1:]

        ua_line = None
        if "|" in url_line:
            parts = url_line.split("|")
            url_line = parts[0]
            for param in parts[1:]:
                if param.startswith("User-Agent="):
                    ua = param.split("=", 1)[1]
                    ua_line = f"#EXTVLCOPT:http-user-agent={ua}"

        block_lines = [url_line]
        if ua_line:
            block_lines.insert(0, ua_line)

        extinf_found = False
        for j in range(idx - 1, last_claimed_idx, -1):
            line = lines[j]
            if not line.strip():
                continue
            if line.upper().startswith("#EXTM3U"):
                continue
            if line.upper().startswith("#EXTINF"):
                if extinf_found:
                    break
                extinf_found = True
            block_lines.insert(0, line)

        if extinf_found:
            blocks.append(block_lines)
        last_claimed_idx = idx

    return blocks

def normalize_text(text):
    return unicodedata.normalize("NFKD", text).encode("ASCII", "ignore").decode("utf-8").lower().strip()

def get_channel_name(extinf_line):
    parts = extinf_line.split(",")
    return parts[-1].strip() if len(parts) > 1 else ""

def set_group_title_telugu(extinf_line):
    line = re.sub(r'group-title="[^"]*"', "", extinf_line).strip()
    line = re.sub(r"\s+", " ", line)
    line = re.sub(r"\s*,([^,]*)$", r' group-title="Telugu",\1', line)
    return line

def parse_temp_order():
    content = ""
    if os.path.exists(TEMP_ENC_FILE):
        print(f"Reading template from {TEMP_ENC_FILE}...")
        with open(TEMP_ENC_FILE, "r", encoding="utf-8", errors="replace") as f:
            content = decrypt_payload(f.read())
    elif os.path.exists(TEMP_M3U_FILE):
        print(f"Reading template from {TEMP_M3U_FILE}...")
        with open(TEMP_M3U_FILE, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    else:
        print("Template file not found (checked template.enc and template.m3u).")
        return []

    names = []
    seen = set()
    for line in content.splitlines():
        if re.match(r"#\s*EXTINF", line.strip(), re.IGNORECASE):
            name = normalize_text(get_channel_name(line))
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names

def build_dict(blocks):
    d = {}
    for b in blocks:
        extinf = next((l for l in b if l.upper().startswith("#EXTINF")), "")
        name = normalize_text(get_channel_name(extinf))
        if name and name not in d:
            d[name] = b
    return d

def main():
    current_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"Run time: {current_time}")

    temp_order = parse_temp_order()
    print(f"Found {len(temp_order)} channels in template for ordering.")

    print("Fetching S4 Source URL: [PROTECTED SECRET TELUGU_S4_URL]...")
    raw_content = fetch_url(SOURCE_URL, label="TELUGU_S4_URL")
    if raw_content and "#EXTM3U" not in raw_content and "#EXTINF" not in raw_content:
        decrypted = decrypt_payload(raw_content)
        if decrypted:
            raw_content = decrypted

    source_blocks = parse_source_into_blocks(raw_content) if raw_content else []
    print(f"Parsed {len(source_blocks)} total channels from TELUGU_S4_URL.")

    source_dict = build_dict(source_blocks)
    ordered_blocks = []

    if temp_order:
        for name in temp_order:
            if name in source_dict:
                ordered_blocks.append([
                    set_group_title_telugu(line) if line.upper().startswith("#EXTINF") else line
                    for line in source_dict[name]
                ])
        print(f"Matched {len(ordered_blocks)}/{len(temp_order)} channels in template order.")
    else:
        for block in source_blocks:
            ordered_blocks.append([
                set_group_title_telugu(line) if line.upper().startswith("#EXTINF") else line
                for line in block
            ])
        print(f"No template order applied; keeping all {len(ordered_blocks)} channels.")

    local_content = ""
    try:
        local_src = LOCAL_ENC_FILE if os.path.exists(LOCAL_ENC_FILE) else (LOCAL_M3U_FILE if os.path.exists(LOCAL_M3U_FILE) else None)
        if local_src:
            with open(local_src, "r", encoding="utf-8", errors="replace") as f:
                raw_local = f.read()
            local_content = decrypt_payload(raw_local) if local_src.endswith(".enc") else raw_local
            print(f"Successfully read local source from {local_src}.")
        else:
            print("No local file found (checked Tel_Local.enc and Tel_Local.m3u).")
    except Exception as e:
        print(f"Could not read local source: {e}")

    local_blocks = parse_source_into_blocks(local_content) if local_content else []
    print(f"Local source: {len(local_blocks)} blocks found")

    if not ordered_blocks and not local_blocks:
        print("All sources failed! Writing keep-alive placeholder.")
        final_text = f"{OUTPUT_HEADER}\n# Last Attempted: {current_time}\n# ERROR: TELUGU_S4_URL unavailable. Will retry next run.\n"
    else:
        final_text = f"{OUTPUT_HEADER}\n# Last Auto-Updated: {current_time}\n\n"
        for block in ordered_blocks:
            final_text += "\n".join(block) + "\n"
        for block in local_blocks:
            final_text += "\n".join(block) + "\n"

    with open(OUTPUT_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write(final_text)
    print(f"Successfully generated {OUTPUT_FILE} ({len(ordered_blocks)} template + {len(local_blocks)} local = {len(ordered_blocks) + len(local_blocks)} channels)")

if __name__ == "__main__":
    main()
