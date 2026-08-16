"""Unit tests — no live qBittorrent or TorrentLeech needed; the network edges
are monkeypatched so the aggregation, filtering and formatting are what's under
test."""
import famulus_torrent as ft
from famulus_torrent import client


def test_human_bytes():
    assert client.human_bytes(0) == "0 B"
    assert client.human_bytes(1024) == "1.00 KiB"
    assert client.human_bytes(1536) == "1.50 KiB"
    assert client.human_bytes(1024 ** 4) == "1.00 TiB"


def test_human_duration():
    assert client.human_duration(0) == "<1m"
    assert client.human_duration(90) == "1m"
    assert client.human_duration(3600) == "1h"
    assert client.human_duration(90000) == "1d 1h"


def test_tracker_host_and_tl_detection():
    assert client.tracker_host("https://tracker.torrentleech.org/announce") == \
        "tracker.torrentleech.org"
    assert client.is_torrentleech({"tracker": "https://x.torrentleech.org/announce"})
    assert client.is_torrentleech({"tracker": "", "category": "TorrentLeech-movies"})
    assert not client.is_torrentleech({"tracker": "https://tracker.other.org/announce"})


_TORRENTS = [
    {"name": "TL seed A", "state": "uploading", "ratio": 2.5, "uploaded": 3000,
     "downloaded": 1000, "upspeed": 500, "size": 1000, "seeding_time": 3600,
     "num_complete": 10, "num_incomplete": 2,
     "tracker": "https://tracker.torrentleech.org/announce"},
    {"name": "TL seed B (stalled)", "state": "stalledUP", "ratio": 1.0,
     "uploaded": 1000, "downloaded": 1000, "upspeed": 0, "size": 500,
     "seeding_time": 100, "num_complete": 1, "num_incomplete": 0,
     "tracker": "https://tracker.torrentleech.org/announce"},
    {"name": "other tracker seed", "state": "uploading", "ratio": 0.5,
     "uploaded": 50, "downloaded": 100, "upspeed": 10, "size": 100,
     "seeding_time": 10, "tracker": "https://tracker.other.org/announce"},
    {"name": "downloading", "state": "downloading", "ratio": 0.0,
     "uploaded": 0, "downloaded": 500, "upspeed": 0,
     "tracker": "https://tracker.torrentleech.org/announce"},
]


def _patch(monkeypatch):
    monkeypatch.setattr(ft, "torrents", lambda f="all": _TORRENTS)
    monkeypatch.setattr(ft, "transfer_info", lambda: {
        "up_info_speed": 510, "dl_info_speed": 0, "up_info_data": 4050,
        "dl_info_data": 2600, "connection_status": "connected", "dht_nodes": 300})
    monkeypatch.setattr(ft, "maindata", lambda: {"server_state": {
        "global_ratio": "1.55", "alltime_ul": 4050, "alltime_dl": 2600,
        "free_space_on_disk": 1024 ** 4}})


def test_qbt_stats(monkeypatch):
    _patch(monkeypatch)
    s = ft.qbt_stats()
    assert s["all_time_ratio"] == "1.55"
    assert s["seeding"] == 3  # two TL + one other are in seeding states
    assert s["downloading"] == 1
    assert s["free_space"] == "1.00 TiB"
    assert s["up_speed"] == "510 B/s"


def test_qbt_seeding_filters_to_tl_and_aggregates(monkeypatch):
    _patch(monkeypatch)
    r = ft.qbt_seeding("torrentleech")
    assert r["active_seeding_count"] == 2          # only the two seeding TL torrents
    assert r["client_uploaded_total"] == "3.91 KiB"  # 4000 B = 3000 + 1000
    assert r["client_side_ratio"] == 2.0           # 4000 / 2000
    assert r["currently_uploading"] == 1           # only seed A has upspeed>0
    assert r["torrents"][0]["name"] == "TL seed A"  # sorted by upspeed desc


def test_qbt_seeding_all(monkeypatch):
    _patch(monkeypatch)
    r = ft.qbt_seeding("all")
    assert r["active_seeding_count"] == 3          # includes the other-tracker seed


def test_tl_ratio_uses_account_when_cookie_valid(monkeypatch):
    monkeypatch.setattr(ft, "tl_account", lambda: {
        "ok": True, "ratio": "3.21", "uploaded": "10 TiB",
        "downloaded": "3 TiB", "seedbonus": "50000"})
    r = ft.tl_ratio()
    assert r["source"].startswith("torrentleech.org")
    assert r["ratio"] == "3.21"


def test_tl_ratio_falls_back_without_cookie(monkeypatch):
    _patch(monkeypatch)
    monkeypatch.setattr(ft, "tl_account", lambda: {"ok": False, "reason": "no TL_COOKIE set"})
    r = ft.tl_ratio()
    assert r["source"].startswith("qBittorrent")
    assert r["reason_no_account_data"] == "no TL_COOKIE set"
    assert r["client_side_ratio"] == 2.0
