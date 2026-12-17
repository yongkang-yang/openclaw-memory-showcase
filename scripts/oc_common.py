"""Shared helpers for the automation scripts in this folder.

Scripts print the text to deliver (the automation runner sends it to the right
Telegram bot) or print NO_REPLY to stay silent. Use send() only when a script
must deliver media or reach a chat other than its own job's target.
"""
import fcntl
import json
import math
import os
import subprocess
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("OPENCLAW_TZ", "UTC"))
SHARED = Path(os.environ.get("OPENCLAW_HOME", Path.home() / ".openclaw")) / "shared"
STATE_DIR = SHARED / "state"
LOCATION = STATE_DIR / "location.json"
OWNER_CHAT = os.environ.get("OPENCLAW_OWNER_CHAT", "000000000")  # 用户本人的 Telegram chat id
BIN = Path.home() / ".npm-global" / "bin"
ENV = dict(os.environ, PATH=f"{BIN}:{Path.home()}/.local/bin:/usr/local/bin:/usr/bin:/bin")
SILENT = "NO_REPLY"

# Saved places live in shared/state/places.json so a bot can correct them without code changes.
PLACES_FILE = STATE_DIR / "places.json"
DEFAULT_PLACES = {
    # 示例坐标（虚构）。真实地点只写在本机的 state/places.json，不进 Git。
    "home": {"label": "家", "lat": 0.0000, "lon": 0.0000, "r": 300, "home": True},
    "office": {"label": "办公室", "lat": 0.0100, "lon": 0.0200, "r": 250, "work": True},
}


def places():
    data = load(PLACES_FILE, None)
    if not data:
        save(PLACES_FILE, DEFAULT_PLACES)
        data = DEFAULT_PLACES
    return data


def now():
    fake = os.environ.get("OC_NOW")
    return datetime.fromisoformat(fake).astimezone(TZ) if fake else datetime.now(TZ)


def load(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    tmp.chmod(0o600)
    tmp.replace(path)


@contextmanager
def locked(name, blocking=True):
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE_DIR / f"{name}.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB))
        yield


def location(max_age_min=15):
    """Latest Telegram live-location fix, or None when missing or stale."""
    fix = load(LOCATION, None)
    if not fix or fix.get("latitude") is None:
        return None
    received = datetime.fromisoformat(fix["receivedAt"].replace("Z", "+00:00"))
    fix["ageMin"] = (datetime.now(timezone.utc) - received).total_seconds() / 60
    if max_age_min is not None and fix["ageMin"] > max_age_min:
        return None
    return fix


def metres(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(a))


def place_of(lat, lon):
    for key, place in places().items():
        if metres(lat, lon, place["lat"], place["lon"]) <= place["r"]:
            return key
    return None


def run(argv, timeout=60, input=None):
    out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=ENV, input=input)
    if out.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} exit {out.returncode}: {out.stderr.strip()[-300:]}")
    return out.stdout


def run_json(argv, timeout=60):
    text = run(argv, timeout)
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise RuntimeError(f"{Path(argv[0]).name}: no JSON in output")
    return json.loads(text[start:])


def send(account, text=None, media=None, silent=False, *, idempotency_key=None):
    """Send directly through a Telegram bot (root|sameen|harold|reese|fusco).

    The gateway does the sending because only it holds the bot tokens (from the credential vault); this also works
    from scripts running outside the gateway, such as systemd services.
    """
    params = {"to": OWNER_CHAT, "channel": "telegram", "accountId": account, "idempotencyKey": idempotency_key or str(uuid.uuid4())}
    if text:
        params["message"] = text
    files = [str(item) for item in ([media] if isinstance(media, (str, Path)) else media or [])]
    if files:
        params.update(mediaUrls=files, forceDocument=True)
    if silent:
        params["silent"] = True
    run([str(BIN / "openclaw"), "gateway", "call", "send", "--json", "--timeout", "110000",
         "--params", json.dumps(params, ensure_ascii=False)], timeout=120)


def archive_to_drive(path, kind):
    """Copy a generated report to cloud storage under $OPENCLAW_REPORTS_REMOTE/<kind>/<YYYY-MM>/ (an rclone remote:path, default drive:OpenClaw-Reports)."""
    month = now().strftime("%Y-%m")
    run(["rclone", "copy", str(path), f"{os.environ.get('OPENCLAW_REPORTS_REMOTE', 'drive:OpenClaw-Reports')}/{kind}/{month}/"], timeout=300)


def card(title, rows, badge=None, footer=None):
    """Render a Telegram Markdown card (bold header + monospace pill + blockquote body + italic footer)."""
    head = f"{title} · `{badge}`" if badge else title
    body_lines = []
    for line in rows:
        if line is None:
            continue
        for sub in str(line).splitlines():
            body_lines.append(f"> {sub}" if sub else ">")
    parts = [head]
    if body_lines:
        parts.append("\n".join(body_lines))
    out = "\n".join(parts)
    if footer:
        out += f"\n\n_{footer}_"
    return out
