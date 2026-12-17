# famulus-torrent

Lets the assistant answer *"what's my TorrentLeech ratio?"*, *"what am I
seeding to TL right now?"* and *"how's my seedbox doing?"* over
WhatsApp.

Two data sources, because they answer different questions:

- **qBittorrent WebUI API** — everything the client knows: live upload speeds,
  per-torrent ratio, seeders/leechers, all-time totals, free disk. This is the
  ground truth for *what is actually seeding this minute*.
- **TorrentLeech (the site)** — your **account** ratio, which the client can't
  know, because it includes torrents you've long since removed. This needs a
  logged-in session cookie.

## Tools

| tool | what it reports | credentials |
|------|-----------------|-------------|
| `qbt_stats` | all-time ratio, up/down totals, live speeds, seeding vs downloading counts, free space | none, if whitelisted |
| `qbt_seeding` | active seeding torrents (TL-only by default), sorted by upload speed, + a client-side aggregate ratio | none, if whitelisted |
| `tl_ratio` | your real **account** ratio, uploaded, downloaded, seed bonus | `TL_COOKIE` |

These reporting tools are read-only. The existing `tl_set_cookie` tool stores
the supplied TorrentLeech session cookie. The separate owner-only `arr` domain
adds diagnostics and one confirmed setting change, described below.

## Arr specialist (requires famulus 0.5.1 or newer for automatic confirmation)

The package also registers an `arr` plugin:

| Tool | Behavior |
|---|---|
| `arr_inspect(service)` | Sonarr/Radarr health and first 20 queue entries, or qBittorrent downloading torrents, connection and cap state |
| `arr_query(service, view, ...)` | Autonomous read-only investigation with paging, title filtering and IDs; no confirmation |
| `arr_plan_download_limit(mib_per_second)` | Read current state and store one 5-minute proposal; integer 1–100 MiB/s |
| `arr_apply_download_limit(plan_id)` | Owner YES required; recheck prior state, consume the plan, apply the normal download cap once and read it back |

Example: “Why is my download stuck?” → inspect queue/import evidence.
“Cap downloads at 10 MiB/s” → preview current → proposed value → owner YES →
`verified` or `not_verified`, with previous value for manual rollback. Planning
automatically opens the core confirmation flow; prose asking for YES is not approval.

No upload changes, torrent deletion, VPN changes or alternate-speed toggles.
If alternate mode is active, planning/applying is refused. Restarting Famulus
loses proposals. A timeout never automatically retries the write: read-back
determines the outcome. Restoring a previous unlimited cap is a manual WebUI action.
These diagnostics cover the first queue page, not the complete media library.

### Room to investigate

The specialist may make several targeted read-only queries and follow IDs from
results without asking permission. It still operates within the normal six-round
agent budget. Views are fixed API GETs, not arbitrary URLs or commands:

- **qBittorrent:** `torrents` (all/downloading/seeding/stalled/active/inactive/errored),
  `torrent`, `trackers`, `peers`, `settings`, `version`.
- **Sonarr/Radarr:** `queue`, `history`, `media`, `profiles`, `disk`, `version`.

`id` selects a torrent hash for torrent/trackers/peers or a numeric media ID.
`page` returns 20 records at a time with `next_page`; `search` filters the current
page for torrents/queue/history and the bounded fetched collection for media.
Large unpaginated API responses fail explicitly at 512 KiB rather than silently
returning incomplete results. Views expose selected diagnostic fields only:
tracker passkeys/URLs, peer IPs, passwords and raw service configuration are omitted.

Examples:
- “Investigate why NCIS is stuck. Check connected peers and trackers.”
- “What are my current qBittorrent limits and queue settings?”
- “Check Sonarr's recent download history and disk space.” (requires its API key)

Additional deployment configuration:

```text
SONARR_URL=<configured Sonarr origin>
SONARR_API_KEY=<injected through 1Password>
RADARR_URL=<configured Radarr origin>
RADARR_API_KEY=<injected through 1Password>
```

Alternatively, with the existing `OVERSEERR_URL` and `OVERSEERR_API_KEY`, configure
only `SONARR_URL`/`RADARR_URL`. Missing service keys are resolved in memory from
Seerr's administrator settings, only for an exact matching configured URL. The
model never receives those settings or keys; ambiguous/mismatched destinations
fail closed. Explicit service keys take precedence. This avoids duplicating keys.

For TV history use Sonarr, not Radarr: find the series with `media` + `search`,
then `history` + `id` + optional `season`. This uses `/history/series` rather than
the global history endpoint (which ignores `seriesId`). History includes selected
failure/import reasons; media includes episode counts and seasonal completeness.

`QBT_URL` and optional `QBT_USERNAME`/`QBT_PASSWORD` are shared with the torrent
plugin. URLs are administrator configuration; tools cannot supply paths or URLs.
Redirects are refused, response bodies are bounded to 512 KiB, and diagnostic
results are kept below Famulus's tool-output limit. Use HTTPS for authenticated
services; HTTP is supported for existing trusted-LAN deployments.

Trust boundary: authenticated WhatsApp owner → validated named tool arguments →
server-held plan → exact owner confirmation context → fresh state check → one
API POST → GET read-back. No shell is involved. Action logs contain plan IDs and
numeric before/target/observed values, never credentials. Run the tests against
famulus main/0.5.1; the fake HTTP API exercises the real client without touching
production settings.

## Configuration

```bash
# qBittorrent
QBT_URL=http://192.168.2.68:8080     # the WebUI, default http://localhost:8080
# QBT_USERNAME / QBT_PASSWORD          # only if the WebUI is NOT subnet-whitelisted

# TorrentLeech account ratio (optional — tl_ratio degrades gracefully without it)
TL_COOKIE=tluid=...; tlpass=...        # the raw Cookie header from a logged-in browser
TL_USERNAME=yourname                   # optional; targets /profile/<name>/index
```

### No qBittorrent password (the common case)

If qBittorrent's **Options → WebUI → "Bypass authentication for clients in
whitelisted IP subnets"** already covers the host famulus reaches it from
(e.g. `192.168.0.0/16`, `172.16.0.0/12`), you need **no credentials** — leave
`QBT_USERNAME` unset. Otherwise set the WebUI username/password.

### The TorrentLeech cookie

TL has no API and sits behind Cloudflare, so the account ratio is scraped from
your profile page with a session cookie. Copy the `Cookie:` header from a
logged-in browser request into `TL_COOKIE`. It expires every so often; when it
does, `tl_ratio` automatically falls back to the client-side TL ratio from
qBittorrent and tells you to refresh the cookie. No credential is ever written
back to the site — this is read-only.

## License

Apache-2.0.
