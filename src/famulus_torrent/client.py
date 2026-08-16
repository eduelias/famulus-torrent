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
import json
import os
import re

import httpx

QBT_URL = os.environ.get("QBT_URL", "http://localhost:8080").rstrip("/")
QBT_USERNAME = os.environ.get("QBT_USERNAME", "")
QBT_PASSWORD = os.environ.get("QBT_PASSWORD", "")

TL_BASE = os.environ.get("TL_BASE", "https://www.torrentleech.org").rstrip("/")
TL_COOKIE = os.environ.get("TL_COOKIE", "")  # env seed / fallback
TL_USERNAME = os.environ.get("TL_USERNAME", "")  # only used to build the profile URL

# The cookie the user pastes over WhatsApp is persisted here so it survives
# restarts and image rebuilds. It lives in famulus's private DATA_DIR alongside
# the other credentials — never in the shell sidecar.
DATA_DIR = os.environ.get("DATA_DIR", "/data")
COOKIE_FILE = os.environ.get("TL_COOKIE_FILE", os.path.join(DATA_DIR, "tl_cookie.json"))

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


# --- TorrentLeech cookie persistence ----------------------------------------

def clean_cookie(raw: str) -> str:
    """Normalise a pasted cookie into a bare Cookie-header value.

    People paste the whole devtools line — 'Cookie: tluid=…; tlpass=…', often
    wrapped in quotes or with stray newlines. TL then reads it as logged-out.
    Strip a leading 'cookie:' label, surrounding quotes, and fold whitespace/
    newlines into single spaces.
    """
    c = (raw or "").strip().strip('"').strip("'").strip()
    c = re.sub(r"^cookie\s*:\s*", "", c, flags=re.IGNORECASE)
    c = re.sub(r"\s*[\r\n]+\s*", " ", c).strip()
    return c


def load_cookie() -> tuple[str, str]:
    """(cookie, username). The runtime-set file wins; otherwise the env seed."""
    try:
        with open(COOKIE_FILE) as f:
            d = json.load(f)
        if d.get("cookie"):
            return d["cookie"], (d.get("username") or TL_USERNAME)
    except (OSError, ValueError):
        pass
    return TL_COOKIE, TL_USERNAME


def save_cookie(cookie: str, username: str = "") -> None:
    """Persist the cookie 0600 in DATA_DIR, written atomically."""
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = COOKIE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"cookie": cookie.strip(), "username": username.strip()}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, COOKIE_FILE)


def cookie_fingerprint() -> str:
    """A safe-to-echo hint (last 6 chars) so a stored cookie is never surfaced."""
    c, _ = load_cookie()
    return f"…{c[-6:]}" if len(c) > 6 else ("(none)" if not c else "set")


# --- TorrentLeech account ratio (site scrape) -------------------------------

def _parse_stats(body: str) -> dict:
    """Pull the stats off TL's navbar / profile markup (whitespace-folded).

    TL renders each stat as `<div title="Ratio" ...> <i icon></i> VALUE </div>`,
    with Uploaded/Downloaded values inside a `<span class="link">`, and TL points
    in `<span class="total-TL-points">`. Uploaded/Downloaded only appear on the
    profile page; Ratio and Buffer are on every logged-in page.
    """
    b = re.sub(r"\s+", " ", body)

    def nav_num(title: str) -> str | None:
        # `title="Ratio" ...> <i ...></i> 0.498 </div>`
        m = re.search(r'title="' + title + r'"[^>]*>\s*<i[^>]*>\s*</i>\s*'
                      r'([0-9][0-9.,]*\s*(?:[KMGTP]i?B)?)', b)
        return m.group(1).strip() if m else None

    def nav_span(title: str) -> str | None:
        # `title="Uploaded (Seeding)" ...> <i></i> <span ...>81.57 GB</span>`
        m = re.search(r'title="' + title + r'[^"]*"[^>]*>.*?<span[^>]*>([^<]+)</span>', b)
        return m.group(1).strip() if m else None

    pts = re.search(r'class="total-TL-points">\s*([^<]+?)\s*</span>', b)
    return {"ratio": nav_num("Ratio"),
            "uploaded": nav_span("Uploaded"),
            "downloaded": nav_span("Downloaded"),
            "seedbonus": pts.group(1).strip() if pts else None,
            "buffer": nav_num("Buffer")}


def _derive_username(body: str) -> str:
    """TL profile URLs key on the login name — read it off a /profile/<name> link."""
    m = re.search(r"/profile/([A-Za-z0-9_.-]+)", body)
    return m.group(1) if m else ""


def _interpret_tl(body: str, final_url: str, source: str) -> dict:
    """Classify a fetched TL page: authenticated? parseable stats?

    Pure (no I/O) so it can be unit-tested against synthetic HTML.

    Detecting "logged in" is the subtle part: TL does NOT redirect a logged-out
    request — it serves the homepage *with a login form* (HTTP 200). So the
    signal is a logged-in marker (a /user/account/logout link, or a parsed stat
    bar) and the ABSENCE of a password field, not the absence of a redirect.
    """
    low = body.lower()
    if "/user/account/login" in final_url:
        return {"ok": False, "authenticated": False,
                "reason": "cookie rejected / session expired"}

    has_logout = "account/logout" in low
    has_password_field = ('type="password"' in low or "type='password'" in low
                          or 'name="password"' in low)

    stats = _parse_stats(body)
    stats_found = any([stats["ratio"], stats["uploaded"], stats["downloaded"]])

    diag = {"has_logout": has_logout, "has_password_field": has_password_field,
            "len": len(body), "stats": stats}

    # authenticated iff a real logged-in marker is present; a page still showing
    # the login form is logged-out no matter what else it contains.
    authenticated = has_logout or (stats_found and not has_password_field)
    if not authenticated:
        return {"ok": False, "authenticated": False,
                "reason": "cookie rejected / session expired (still seeing the login page)",
                "diag": diag}
    if not stats_found:
        return {"ok": False, "authenticated": True,
                "reason": "logged in, but could not parse the stats off the page",
                "snippet": re.sub(r"\s+", " ", body)[:400], "diag": diag}
    return {"ok": True, "authenticated": True, "source": source, "diag": diag, **stats}


def _get_tl(cookie: str, url: str) -> httpx.Response:
    return httpx.get(url, timeout=25, follow_redirects=True,
                     headers={"Cookie": cookie, "User-Agent": "Mozilla/5.0 (famulus)",
                              "Accept": "text/html,application/xhtml+xml"})


def fetch_tl(cookie: str, username: str = "") -> dict:
    """Authenticate on the homepage, then enrich from the profile page.

    The homepage confirms the cookie (logout link) and reveals the login name
    via its own /profile/<name> link; the profile page then yields the full
    uploaded/downloaded/points. A numeric "username" is ignored — TL profiles
    key on the login name, so we derive it rather than trust a passed id.
    """
    if not cookie:
        return {"ok": False, "authenticated": False, "reason": "no cookie stored"}
    try:
        r = _get_tl(cookie, f"{TL_BASE}/")
    except Exception as e:
        return {"ok": False, "authenticated": False, "reason": f"request failed: {e}"}
    if r.status_code != 200:
        return {"ok": False, "authenticated": False,
                "reason": f"TL returned HTTP {r.status_code} for the homepage"}
    home = _interpret_tl(r.text, str(r.url), f"{TL_BASE}/")
    if not home.get("authenticated"):
        return home                       # cookie rejected / expired

    uname = username if (username and not username.isdigit()) else _derive_username(r.text)
    if uname:
        try:
            pr = _get_tl(cookie, f"{TL_BASE}/profile/{uname}/index")
            if pr.status_code == 200:
                prof = _interpret_tl(pr.text, str(pr.url), f"{TL_BASE}/profile/{uname}/index")
                if prof.get("ok"):
                    prof["username"] = uname
                    return prof           # full stats
        except Exception:
            pass                          # fall back to the homepage result
    home["username"] = uname
    return home


def tl_account() -> dict:
    """Account stats using the currently stored cookie."""
    cookie, username = load_cookie()
    return fetch_tl(cookie, username)
