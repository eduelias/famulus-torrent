"""qBittorrent WebUI (v2 API) and TorrentLeech access.

qBittorrent is read entirely through its WebUI API. If the WebUI's subnet
whitelist already covers famulus (the common self-hosted case behind gluetun),
no credentials are needed at all; otherwise set QBT_USERNAME / QBT_PASSWORD and
a session is negotiated on first use.

TorrentLeech has no API. The one thing famulus needs from the site itself is
the *account* ratio (the client only knows about torrents it currently holds),
and that means a logged-in session cookie — TL_COOKIE, the raw Cookie header
you copy from a browser. It expires every so often; when it does, tl_ratio
falls back to the client-derived TL ratio and says so.
"""
import os
import re

import httpx

QBT_URL = os.environ.get("QBT_URL", "http://localhost:8080").rstrip("/")
QBT_USERNAME = os.environ.get("QBT_USERNAME", "")
QBT_PASSWORD = os.environ.get("QBT_PASSWORD", "")

TL_BASE = os.environ.get("TL_BASE", "https://www.torrentleech.org").rstrip("/")
TL_COOKIE = os.environ.get("TL_COOKIE", "")
TL_USERNAME = os.environ.get("TL_USERNAME", "")  # only used to build the profile URL

_client: httpx.Client | None = None


def qbt() -> httpx.Client:
    """A logged-in (or whitelisted) qBittorrent client, reused across calls."""
    global _client
    if _client is not None:
        return _client
    c = httpx.Client(base_url=QBT_URL, timeout=25,
                     headers={"Referer": QBT_URL})  # qbt CSRF check wants a Referer
    if QBT_USERNAME:
        r = c.post("/api/v2/auth/login",
                   data={"username": QBT_USERNAME, "password": QBT_PASSWORD})
        if r.text.strip() != "Ok.":
            raise RuntimeError(
                "qBittorrent rejected the WebUI login — check QBT_USERNAME / "
                "QBT_PASSWORD, or whitelist famulus's subnet in qBittorrent → "
                "Options → WebUI → 'Bypass authentication for clients in whitelisted "
                "IP subnets'."
            )
    _client = c
    return c


def _get(path: str, params: dict | None = None):
    r = qbt().get(f"/api/v2{path}", params=params or {})
    r.raise_for_status()
    ct = r.headers.get("content-type", "")
    return r.json() if "json" in ct else r.text


def transfer_info() -> dict:
    return _get("/transfer/info")


def maindata() -> dict:
    """server_state has the all-time totals, global ratio and free space."""
    return _get("/sync/maindata", {"rid": 0})


def torrents(filter_: str = "all") -> list[dict]:
    return _get("/torrents/info", {"filter": filter_})


# --- formatting -------------------------------------------------------------

_SEEDING_STATES = {"uploading", "stalledUP", "forcedUP", "queuedUP", "checkingUP"}


def human_bytes(n: float) -> str:
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(n) < 1024 or unit == "PiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} PiB"


def human_duration(seconds: float) -> str:
    s = int(seconds or 0)
    if s < 0:
        return "—"
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, _ = divmod(s, 60)
    parts = []
    if d:
        parts.append(f"{d}d")
    if h:
        parts.append(f"{h}h")
    if m and not d:
        parts.append(f"{m}m")
    return " ".join(parts) or "<1m"


def tracker_host(url: str) -> str:
    m = re.search(r"https?://([^/:]+)", url or "")
    return m.group(1).lower() if m else ""


def is_torrentleech(t: dict) -> bool:
    host = tracker_host(t.get("tracker", ""))
    if "torrentleech" in host:
        return True
    # tracker field is blank until the first announce; fall back to hints
    hints = f"{t.get('category', '')} {t.get('tags', '')} {t.get('comment', '')}".lower()
    return "torrentleech" in hints or host.endswith("tleechreload.org")


# --- TorrentLeech account ratio (site scrape) -------------------------------

def tl_account() -> dict:
    """Scrape uploaded / downloaded / ratio / seedbonus off the TL profile.

    Returns {"ok": True, ...} on success, or {"ok": False, "reason": ...} if
    there is no cookie or the session has expired (TL bounces logged-out
    requests to /user/account/login).
    """
    if not TL_COOKIE:
        return {"ok": False, "reason": "no TL_COOKIE set"}
    url = f"{TL_BASE}/profile/{TL_USERNAME}/index" if TL_USERNAME else f"{TL_BASE}/"
    try:
        r = httpx.get(url, timeout=25, follow_redirects=True,
                      headers={"Cookie": TL_COOKIE,
                               "User-Agent": "Mozilla/5.0 (famulus)"})
    except Exception as e:
        return {"ok": False, "reason": f"request failed: {e}"}
    body = r.text
    if "/user/account/login" in str(r.url) or "login" in str(r.url).rsplit("/", 1)[-1]:
        return {"ok": False, "reason": "TL session expired — refresh TL_COOKIE"}

    def grab(label: str) -> str | None:
        # e.g. "Ratio</span> ... 1.234" or "Ratio: 1.234" — lenient, label then
        # the next number/size on the page.
        m = re.search(label + r"\s*[:<][^0-9]{0,40}?([0-9][0-9.,]*\s*(?:[KMGTP]i?B)?)",
                      body, re.IGNORECASE | re.DOTALL)
        return m.group(1).strip() if m else None

    ratio = grab("Ratio")
    up = grab("Upload(?:ed)?")
    down = grab("Download(?:ed)?")
    bonus = grab("Seed\\s*Bonus") or grab("TL\\s*Points")
    if not any([ratio, up, down]):
        return {"ok": False, "reason": "could not parse TL profile markup",
                "snippet": re.sub(r"\s+", " ", body)[:400]}
    return {"ok": True, "ratio": ratio, "uploaded": up, "downloaded": down,
            "seedbonus": bonus, "source": url}
