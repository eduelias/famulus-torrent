# famulus-torrent

Lets the assistant answer *"what's my TorrentLeech ratio?"*, *"what am I
seeding to TL right now?"* and *"how's my seedbox doing?"* — read-only, over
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

Everything is read-only — it never adds, pauses or removes a torrent — so
nothing is gated.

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
