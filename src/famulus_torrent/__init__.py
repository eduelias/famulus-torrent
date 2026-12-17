"""famulus-torrent: qBittorrent seeding stats and your TorrentLeech ratio.

Everything here is read-only — it reports, it never adds, pauses or deletes a
torrent — so nothing is gated. qBittorrent is reached over its WebUI API (no
credentials when famulus's subnet is whitelisted); the TorrentLeech *account*
ratio is scraped from the site with a session cookie, since the client only
knows about torrents it currently holds.
"""
import logging

from famulus.plugins import BasePlugin, spec

from .client import (
    _SEEDING_STATES,
    clean_cookie,
    fetch_tl,
    human_bytes,
    human_duration,
    is_torrentleech,
    maindata,
    save_cookie,
    tl_account,
    torrents,
    tracker_host,
    transfer_info,
)

__version__ = "0.1.0"

__all__ = ["TorrentPlugin"]


def qbt_stats() -> dict:
    """Overall qBittorrent health: all-time ratio, totals, speeds, counts."""
    ti = transfer_info()
    ss = (maindata().get("server_state") or {})
    all_ = torrents("all")
    seeding = [t for t in all_ if t.get("state") in _SEEDING_STATES]
    downloading = [t for t in all_
                   if t.get("state") in {"downloading", "stalledDL", "forcedDL",
                                         "metaDL", "queuedDL", "checkingDL"}]
    return {
        "all_time_ratio": ss.get("global_ratio", "?"),
        "all_time_uploaded": human_bytes(ss.get("alltime_ul", 0)),
        "all_time_downloaded": human_bytes(ss.get("alltime_dl", 0)),
        "up_speed": human_bytes(ti.get("up_info_speed", 0)) + "/s",
        "down_speed": human_bytes(ti.get("dl_info_speed", 0)) + "/s",
        "session_uploaded": human_bytes(ti.get("up_info_data", 0)),
        "session_downloaded": human_bytes(ti.get("dl_info_data", 0)),
        "torrents_total": len(all_),
        "seeding": len(seeding),
        "downloading": len(downloading),
        "connection": ti.get("connection_status"),
        "dht_nodes": ti.get("dht_nodes"),
        "free_space": human_bytes(ss.get("free_space_on_disk", 0)),
    }


def qbt_seeding(tracker: str = "torrentleech", limit: int = 15) -> dict:
    """Active seeding torrents, plus a client-side aggregate ratio.

    tracker: substring to filter on (default 'torrentleech'); 'all' shows
    every seeding torrent. The aggregate ratio is uploaded/downloaded summed
    over the matched torrents — the closest the client alone can get to a TL
    account ratio.
    """
    want_tl = tracker.lower() in ("torrentleech", "tl")
    seeding = [t for t in torrents("all") if t.get("state") in _SEEDING_STATES]

    def matches(t: dict) -> bool:
        if tracker.lower() == "all":
            return True
        if want_tl:
            return is_torrentleech(t)
        return tracker.lower() in tracker_host(t.get("tracker", ""))

    matched = [t for t in seeding if matches(t)]
    matched.sort(key=lambda t: t.get("upspeed", 0), reverse=True)

    up_sum = sum(t.get("uploaded", 0) for t in matched)
    down_sum = sum(t.get("downloaded", 0) for t in matched)
    rows = [{
        "name": (t.get("name") or "")[:70],
        "ratio": round(t.get("ratio", 0), 2),
        "uploaded": human_bytes(t.get("uploaded", 0)),
        "up_speed": human_bytes(t.get("upspeed", 0)) + "/s",
        "seeders": t.get("num_complete"),
        "leechers": t.get("num_incomplete"),
        "seeding_for": human_duration(t.get("seeding_time", 0)),
        "size": human_bytes(t.get("size", 0)),
        "tracker": tracker_host(t.get("tracker", "")) or "(not announced)",
        "state": t.get("state"),
    } for t in matched[:max(1, min(int(limit), 40))]]

    return {
        "filter": "torrentleech" if want_tl else tracker,
        "active_seeding_count": len(matched),
        "client_uploaded_total": human_bytes(up_sum),
        "client_downloaded_total": human_bytes(down_sum),
        "client_side_ratio": round(up_sum / down_sum, 3) if down_sum else "inf (nothing downloaded)",
        "currently_uploading": sum(1 for t in matched if t.get("upspeed", 0) > 0),
        "torrents": rows,
        "note": ("client_side_ratio only counts torrents still in the client; "
                 "for the true account ratio use tl_ratio."),
    }


def tl_ratio() -> dict:
    """Your TorrentLeech *account* ratio, scraped from the site.

    Falls back to the client-derived TL ratio if there is no valid session
    cookie, so this always returns something useful.
    """
    acct = tl_account()
    if acct.get("ok"):
        if not (acct.get("uploaded") and acct.get("downloaded")):
            logging.getLogger("famulus.torrent").info(
                "tl_ratio parse gap (up/down/bonus): diag=%s", acct.get("diag"))
        out = {
            "source": "torrentleech.org (account)",
            "ratio": acct.get("ratio"),
            "uploaded": acct.get("uploaded"),
            "downloaded": acct.get("downloaded"),
            "tl_points": acct.get("seedbonus"),
            "buffer": acct.get("buffer"),
        }
        return {k: v for k, v in out.items() if v is not None}
    fallback = qbt_seeding("torrentleech", limit=1)
    return {
        "source": "qBittorrent (client-side estimate)",
        "reason_no_account_data": acct.get("reason"),
        "client_side_ratio": fallback.get("client_side_ratio"),
        "client_uploaded_total": fallback.get("client_uploaded_total"),
        "active_seeding_count": fallback.get("active_seeding_count"),
        "hint": ("set TL_COOKIE (and optionally TL_USERNAME) in famulus's "
                 "environment to report the real account ratio"),
        **({"parse_snippet": acct["snippet"]} if acct.get("snippet") else {}),
    }


def set_tl_cookie(cookie: str, username: str = "") -> dict:
    """Store a TorrentLeech session cookie — but only after it authenticates.

    A cookie that TL rejects is never saved (so a bad paste can't silently
    disable tl_ratio). A cookie that logs in but whose page we can't fully
    parse IS saved (it's valid; the markup is just unexpected).
    """
    raw_len = len((cookie or "").strip())
    cookie = clean_cookie(cookie)
    if not cookie:
        raise ValueError("empty cookie — paste the raw Cookie header from a "
                         "logged-in torrentleech.org tab")
    probe = fetch_tl(cookie, username)
    # log the outcome + a cookie-free diagnostic (never the cookie value itself)
    logging.getLogger("famulus.torrent").info(
        "tl_set_cookie probe: raw_len=%s clean_len=%s names=%s ok=%s auth=%s reason=%s diag=%s",
        raw_len, len(cookie),
        sorted({p.split("=", 1)[0].strip() for p in cookie.split(";") if "=" in p}),
        probe.get("ok"), probe.get("authenticated"), probe.get("reason"),
        probe.get("diag"))
    if probe.get("ok"):
        # persist the resolved login name so later reads go straight to the profile
        save_cookie(cookie, probe.get("username") or username)
        return {"saved": True, "validated": True,
                "ratio": probe.get("ratio"), "uploaded": probe.get("uploaded"),
                "downloaded": probe.get("downloaded"), "tl_points": probe.get("seedbonus"),
                "message": f"TorrentLeech cookie saved and working — ratio {probe.get('ratio')}."}
    if probe.get("authenticated"):
        save_cookie(cookie, probe.get("username") or username)
        return {"saved": True, "validated": "partial", "reason": probe.get("reason"),
                "message": "Cookie saved — you're logged in, but I couldn't read "
                           "the ratio off the page yet."}
    return {"saved": False, "validated": False, "reason": probe.get("reason"),
            "message": "That cookie didn't authenticate with TorrentLeech, so I "
                       "didn't save it. Copy a fresh Cookie header from a "
                       "logged-in tab and try again."}


class TorrentPlugin(BasePlugin):
    name = "torrent"
    router_hint = ("ONLY TorrentLeech ACCOUNT ratio and SEEDING reports. "
                   "CANNOT inspect downloads, trackers or peers. "
                   "For those ALWAYS choose arr instead.")
    tools = [
        spec("qbt_stats",
             "Overall qBittorrent status: all-time ratio, uploaded/downloaded "
             "totals, current up/down speed, how many torrents are seeding vs "
             "downloading, connection health and free disk. Use for 'how's my "
             "seedbox' / 'qbittorrent stats'.",
             {}, []),
        spec("qbt_seeding",
             "List the torrents currently seeding (default: only TorrentLeech "
             "ones), sorted by upload speed, with per-torrent ratio, uploaded, "
             "seeders/leechers and seeding time — plus an aggregate client-side "
             "ratio. Use for 'what am I seeding to TL' / 'active seeding'. "
             "tracker: 'torrentleech' (default), 'all', or any tracker substring.",
             {"tracker": {"type": "string",
                          "description": "'torrentleech' (default), 'all', or a substring"},
              "limit": {"type": "integer", "description": "1-40, default 15"}}, []),
        spec("tl_ratio",
             "Your TorrentLeech ACCOUNT ratio, uploaded, downloaded and seed "
             "bonus, read from the TorrentLeech site itself. Use for 'what's my "
             "torrentleech ratio' / 'my TL ratio'.",
             {}, []),
        spec("tl_set_cookie",
             "Save/update the TorrentLeech login cookie so tl_ratio can read the "
             "real account ratio. Use when the owner pastes a Cookie header (a "
             "string like 'tluid=...; tlpass=...') or says the TL ratio stopped "
             "working / the cookie expired. The cookie is validated against the "
             "site before it is stored, and a rejected cookie is not saved.",
             {"cookie": {"type": "string",
                         "description": "the raw Cookie header from a logged-in "
                                        "torrentleech.org browser tab"},
              "username": {"type": "string",
                           "description": "optional; the TL login name is auto-detected, "
                                          "so this is rarely needed"}},
             ["cookie"]),
    ]
    # Not gated: the owner pasting their own cookie shouldn't need a second
    # confirmation, and a bad/rejected cookie is never saved anyway.

    def execute(self, tool: str, args: dict) -> object:
        if tool == "qbt_stats":
            return qbt_stats()
        if tool == "qbt_seeding":
            return qbt_seeding(str(args.get("tracker", "torrentleech")),
                               int(args.get("limit", 15)))
        if tool == "tl_ratio":
            return tl_ratio()
        if tool == "tl_set_cookie":
            return set_tl_cookie(str(args["cookie"]), str(args.get("username", "")))
        raise ValueError(f"unknown tool {tool}")
