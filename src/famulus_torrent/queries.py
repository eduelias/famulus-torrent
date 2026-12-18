"""Fixed read-only API views. Model arguments never become API paths or credentials."""
import json
import re
from datetime import UTC, datetime
from urllib.parse import urlencode, urlsplit

from . import arr

TORRENT_FIELDS = ("hash", "name", "state", "progress", "dlspeed", "upspeed", "num_seeds",
                  "num_leechs", "availability", "eta", "category", "ratio", "size")
VIEWS = {
    "qbittorrent": {"torrents", "torrent", "trackers", "peers", "settings", "version"},
    "sonarr": {"queue", "history", "media", "profiles", "disk", "version"},
    "radarr": {"queue", "history", "media", "profiles", "disk", "version"},
}


def _fields(row, fields):
    if not isinstance(row, dict):
        raise TypeError("Malformed API record")
    return {k: arr._text(row[k]) if isinstance(row[k], str) else row[k]
            for k in fields if k in row and (row[k] is None or type(row[k]) in
                                            (str, int, float, bool))}


def query(plugin, args):
    if set(args) - {"service", "view", "id", "page", "filter", "search", "season"}:
        raise ValueError("Unknown query argument")
    service, view = args.get("service"), args.get("view")
    if not isinstance(service, str) or service not in VIEWS \
            or not isinstance(view, str) or view not in VIEWS[service]:
        raise ValueError("Unsupported service/view; use a named read-only view")
    page = args.get("page", 1)
    if type(page) is not int or not 1 <= page <= 1000:
        raise ValueError("page must be an integer from 1 to 1000")
    search = args.get("search", "")
    if not isinstance(search, str) or len(search) > 100:
        raise ValueError("search must be at most 100 characters")
    ident = args.get("id")
    if ident is not None:
        pattern = r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})" if service == "qbittorrent" else r"[1-9][0-9]{0,9}"
        if not isinstance(ident, str) or not re.fullmatch(pattern, ident):
            raise ValueError("id must be a torrent hash or positive media ID from a previous result")
    if view in {"torrent", "trackers", "peers"} and ident is None:
        raise ValueError("This view requires a torrent hash id")
    if ident is not None and view not in {"torrent", "trackers", "peers", "media", "history"}:
        raise ValueError("id is not supported for this view")
    season = args.get("season")
    if season is not None and (type(season) is not int or not 0 <= season <= 999
                               or service != "sonarr" or view != "history" or ident is None):
        raise ValueError("season requires Sonarr history with a series id (0–999)")
    filter_ = args.get("filter", "all")
    if not isinstance(filter_, str) or filter_ not in {
            "all", "downloading", "seeding", "stalled", "active", "inactive", "errored"}:
        raise ValueError("Unsupported torrent filter")
    if "filter" in args and view != "torrents":
        raise ValueError("filter is only supported for torrents")
    params = {}
    server_paged = False
    if service == "qbittorrent":
        if view == "torrents":
            path = "/api/v2/torrents/info"
            params = {"filter": filter_, "limit": 20, "offset": (page - 1) * 20,
                      "sort": "name"}
            fields, server_paged = TORRENT_FIELDS, True
        elif view == "torrent":
            path, params, fields = "/api/v2/torrents/info", {"hashes": ident}, TORRENT_FIELDS
        elif view in {"trackers", "peers"}:
            path = "/api/v2/torrents/trackers" if view == "trackers" else "/api/v2/sync/torrentPeers"
            params, fields = {"hash": ident}, ("status", "num_peers", "num_seeds", "num_leeches")
        elif view == "settings":
            path = "/api/v2/app/preferences"
            fields = ("dl_limit", "up_limit", "alt_dl_limit", "alt_up_limit", "max_connec",
                      "max_connec_per_torrent", "max_active_downloads", "max_active_uploads",
                      "max_active_torrents", "queueing_enabled", "dht", "pex", "lsd",
                      "listen_port", "random_port", "upnp", "scheduler_enabled")
        else:
            path, fields = "/api/v2/app/buildInfo", ("qt", "libtorrent", "boost", "openssl", "bitness")
    else:
        endpoints = {"queue": "queue", "history": "history", "media": "series" if service == "sonarr" else "movie",
                     "profiles": "qualityprofile", "disk": "diskspace", "version": "system/status"}
        path = "/api/v3/" + endpoints[view]
        if view == "history" and search and ident is None:
            # one page of all history never holds an older title: resolve the title, read its history
            media = plugin._request(service, "/api/v3/" + endpoints["media"])
            found = [m for m in media if search.casefold() in str(m.get("title", "")).casefold()]
            if len(found) != 1:
                raise ValueError(
                    f"No {service} title matches {search!r}; it is not in the library." if not found
                    else "Several titles match; repeat with id: " + ", ".join(
                        f'{arr._text(m["title"])} (id {m["id"]})' for m in found[:5]))
            ident, search = str(found[0]["id"]), ""
        if view == "media" and ident:
            path += "/" + ident
        if view in {"queue", "history"}:
            params = {"page": page, "pageSize": 20, "sortKey": "id" if view == "queue" else "date",
                      "sortDirection": "descending"}
            server_paged = True
        if view == "history" and ident:
            path += "/series" if service == "sonarr" else "/movie"
            params = {"seriesId" if service == "sonarr" else "movieId": ident}
            if season is not None:
                params["seasonNumber"] = season
            server_paged = False
        fields = {
            "queue": ("id", "title", "status", "trackedDownloadStatus", "trackedDownloadState",
                      "size", "sizeleft", "downloadId", "movieId", "seriesId", "episodeId"),
            "history": ("id", "date", "eventType", "sourceTitle", "movieId", "seriesId", "episodeId", "downloadId"),
            "media": ("id", "title", "year", "status", "monitored", "qualityProfileId", "hasFile", "runtime"),
            "profiles": ("id", "name", "upgradeAllowed", "cutoff", "minFormatScore", "cutoffFormatScore"),
            "disk": ("path", "freeSpace", "totalSpace"),
            "version": ("appName", "version", "osName", "osVersion", "isDocker", "startTime"),
        }[view]
    if view == "queue" and search:
        # a title on a later page was reported as "not queued": search the whole queue
        # shortcut: stops after 50 pages (1000 rows); raise it if a queue ever gets that long
        seen = {}
        for n in range(1, 51):
            pages = plugin._request(service, path + "?" + urlencode({**params, "page": n}))
            for row in pages["records"]:
                # a season pack is one queue row per episode; one row per download is enough
                seen.setdefault(row.get("downloadId") or row["id"], row)
            if n * 20 >= pages["totalRecords"]:
                break
        raw, server_paged = list(seen.values()), False
    else:
        raw = plugin._request(service, path + ("?" + urlencode(params) if params else ""))
    total = None
    if view == "peers":
        if not isinstance(raw, dict) or not isinstance(raw.get("peers"), dict):
            raise ValueError("Malformed peer data")
        # No peer IPs, tracker passkeys or arbitrary status messages in model context.
        rows = list(raw["peers"].values())
        fields = ("client", "connection", "progress", "dl_speed", "up_speed", "flags")
    elif service != "qbittorrent" and server_paged:
        if not isinstance(raw, dict) or not isinstance(raw.get("records"), list) \
                or type(raw.get("totalRecords")) is not int:
            raise ValueError("Malformed paginated data")
        rows, total = raw["records"], raw["totalRecords"]
    else:
        rows = raw if isinstance(raw, list) else [raw]
    if not server_paged:
        if search:
            rows = [r for r in rows if search.casefold() in str(r.get("title", r.get("name", ""))).casefold()]
        total = len(rows)
        rows = rows[(page - 1) * 20:page * 20]
    page_count = len(rows)
    rows = rows[:20]
    items = [_fields(row, fields) for row in rows]
    if view == "history":
        for row, item in zip(rows, items, strict=True):
            item["details"] = _fields(row.get("data", {}), ("reason", "message", "indexer", "downloadClient"))
    if view == "media":
        for row, item in zip(rows, items, strict=True):
            if "statistics" in row:
                item["statistics"] = _fields(row["statistics"], ("episodeFileCount", "episodeCount", "totalEpisodeCount", "percentOfEpisodes"))
            if "seasons" in row:
                item["seasons"] = [{**_fields(s, ("seasonNumber", "monitored")),
                    "statistics": _fields(s.get("statistics", {}), ("episodeFileCount", "episodeCount", "percentOfEpisodes"))}
                    for s in row["seasons"][:50]]
    if view == "trackers":
        for row, item in zip(rows, items, strict=True):
            try:
                item["host"] = urlsplit(row.get("url", "")).hostname or "DHT/PeX/local"
            except ValueError:
                item["host"] = "invalid tracker URL"
    if search and server_paged:
        items = [r for r in items if search.casefold() in str(r.get("title", r.get("name", r.get("sourceTitle", "")))).casefold()]
    result = {"service": service, "view": view, "page": page, "items": items,
              "observed_at": datetime.now(UTC).isoformat(), "total": total,
              "next_page": page + 1 if (page_count == 20 if total is None else page * 20 < total) else None}
    if view in {"torrents", "torrent", "peers", "trackers"}:
        result["evidence_limits"] = (
            "Snapshot only: zero seeds means none currently observed, not permanently dead. "
            "Connected peers exclude this client. Availability below 1 suggests missing pieces "
            "among currently available peers, not proof they are unavailable everywhere. "
            "A seed can return later; do not promise a restart or declare it can never finish.")
    if view == "settings":
        result["limit_units"] = "Bytes/second; 0 means unlimited, not blocked. Alternate limits apply only in alternate mode."
    if view == "trackers":
        result["status_guide"] = "0=disabled, 1=not contacted, 2=working, 3=updating, 4=not working. Host only; credentials/messages omitted."
    if view == "peers":
        result["scope"] = "Currently connected peers only; IP addresses omitted."
    if search and server_paged:
        result["search_scope"] = "Current page only; follow next_page to continue searching."
    while items and len(json.dumps(result)) > 9500:
        items.pop()
        result["truncated"] = True
    return result
