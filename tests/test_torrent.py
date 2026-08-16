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


def _tmp_cookie(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(client, "COOKIE_FILE", str(tmp_path / "tl_cookie.json"))


def test_cookie_roundtrip_and_permissions(monkeypatch, tmp_path):
    _tmp_cookie(monkeypatch, tmp_path)
    monkeypatch.setattr(client, "TL_COOKIE", "envfallback")
    client.save_cookie("tluid=abc; tlpass=xyz", "neo")
    cookie, user = client.load_cookie()
    assert cookie == "tluid=abc; tlpass=xyz"
    assert user == "neo"
    import os
    assert oct(os.stat(client.COOKIE_FILE).st_mode)[-3:] == "600"


def test_load_cookie_env_fallback_when_no_file(monkeypatch, tmp_path):
    _tmp_cookie(monkeypatch, tmp_path)
    monkeypatch.setattr(client, "TL_COOKIE", "envseed")
    monkeypatch.setattr(client, "TL_USERNAME", "envuser")
    cookie, user = client.load_cookie()
    assert cookie == "envseed" and user == "envuser"


def test_set_cookie_valid_saves_and_reports_ratio(monkeypatch, tmp_path):
    _tmp_cookie(monkeypatch, tmp_path)
    monkeypatch.setattr(ft, "fetch_tl", lambda c, u="": {
        "ok": True, "authenticated": True, "ratio": "1.42",
        "uploaded": "9 TiB", "downloaded": "6 TiB", "seedbonus": "1000"})
    r = ft.set_tl_cookie("tluid=good", "neo")
    assert r["saved"] is True and r["validated"] is True and r["ratio"] == "1.42"
    assert (tmp_path / "tl_cookie.json").exists()


def test_set_cookie_rejected_is_not_saved(monkeypatch, tmp_path):
    _tmp_cookie(monkeypatch, tmp_path)
    monkeypatch.setattr(ft, "fetch_tl", lambda c, u="": {
        "ok": False, "authenticated": False, "reason": "cookie rejected / session expired"})
    r = ft.set_tl_cookie("tluid=stale", "neo")
    assert r["saved"] is False and r["validated"] is False
    assert not (tmp_path / "tl_cookie.json").exists()   # a bad cookie must not overwrite a good one


def test_set_cookie_authenticated_but_unparsed_is_saved(monkeypatch, tmp_path):
    _tmp_cookie(monkeypatch, tmp_path)
    monkeypatch.setattr(ft, "fetch_tl", lambda c, u="": {
        "ok": False, "authenticated": True, "reason": "logged in, but could not parse"})
    r = ft.set_tl_cookie("tluid=validbutweird")
    assert r["saved"] is True and r["validated"] == "partial"
    assert (tmp_path / "tl_cookie.json").exists()


def test_set_cookie_empty_raises():
    import pytest
    with pytest.raises(ValueError):
        ft.set_tl_cookie("   ")


# --- the TL auth heuristic (the live bug: a login-form homepage is NOT auth) ---

_LOGGED_OUT_HOME = """
<html><body><form action="/user/account/login/">
  <input name="username"><input type="password" name="password">
  <button>Log in</button></form>
  <div>Welcome to TorrentLeech</div></body></html>
"""

# TL's real markup: stats in title="…" menu divs, up/down inside a span, TL
# points in .total-TL-points, and the login name in a /profile/<name> link.
_LOGGED_IN_PROFILE = """
<html><body><a href="/user/account/logout/">Logout</a>
  <a href="/profile/neo/index">neo</a>
  <div title="Ratio" class="div-menu-item"> <i class="fa fa-percent"></i> 1.234 </div>
  <div title="Buffer" class="div-menu-item"> <i class="fa fa-refresh"></i> 2.5 GB </div>
  <div title="Uploaded (Seeding)" class="div-menu-item"> <i class="fa"></i>
      <span class="link" onclick="x">12.5 GB</span></div>
  <div title="Downloaded (Leeching)" class="div-menu-item"> <i class="fa"></i>
      <span class="link" onclick="y">4.0 GB</span></div>
  <span class="total-TL-points">88,000</span></body></html>
"""


def test_interpret_login_form_home_is_not_authenticated():
    r = client._interpret_tl(_LOGGED_OUT_HOME, "https://www.torrentleech.org/", "src")
    assert r["ok"] is False and r["authenticated"] is False


def test_interpret_redirect_to_login_is_not_authenticated():
    r = client._interpret_tl("whatever", "https://www.torrentleech.org/user/account/login/", "src")
    assert r["authenticated"] is False


def test_interpret_logged_in_profile_parses_stats():
    r = client._interpret_tl(_LOGGED_IN_PROFILE, "https://www.torrentleech.org/profile/neo/index", "src")
    assert r["ok"] is True and r["authenticated"] is True
    assert r["ratio"] == "1.234"
    assert r["uploaded"] == "12.5 GB"
    assert r["downloaded"] == "4.0 GB"
    assert r["seedbonus"] == "88,000"
    assert r["buffer"] == "2.5 GB"


def test_derive_username_from_profile_link():
    assert client._derive_username(_LOGGED_IN_PROFILE) == "neo"
    assert client._derive_username("<html>no link</html>") == ""


def test_parse_stats_ignores_uploader_menu_link():
    # regression: the word 'Uploader' in a menu must not be read as 'Uploaded'
    body = '<a href="/staff/list#Uploader">Staff</a><div title="Ratio"> <i></i> 0.5 </div>'
    s = client._parse_stats(body)
    assert s["uploaded"] is None and s["ratio"] == "0.5"


def _fake_resp(text, url, status=200):
    return type("R", (), {"text": text, "url": url, "status_code": status})()


def test_set_cookie_rejects_when_only_login_form(monkeypatch, tmp_path):
    """End-to-end guard for the live bug: a bad cookie that lands on the login
    home must be rejected and not saved."""
    _tmp_cookie(monkeypatch, tmp_path)
    monkeypatch.setattr(client.httpx, "get", lambda *a, **k: _fake_resp(
        _LOGGED_OUT_HOME, "https://www.torrentleech.org/"))
    r = ft.set_tl_cookie("tluid=bogus")
    assert r["saved"] is False
    assert not (tmp_path / "tl_cookie.json").exists()


def test_fetch_tl_non_200_is_reported_not_parsed(monkeypatch):
    """The real failure: TL 500'd on the profile URL and we must not treat the
    error page as a login page — just report the HTTP status."""
    monkeypatch.setattr(client.httpx, "get", lambda *a, **k: _fake_resp(
        "<html>server error</html>", "https://www.torrentleech.org/", status=500))
    r = client.fetch_tl("tluid=whatever")
    assert r["ok"] is False and r["authenticated"] is False
    assert "HTTP 500" in r["reason"]


def test_clean_cookie_strips_label_quotes_and_newlines():
    assert client.clean_cookie("tluid=abc; tlpass=xyz") == "tluid=abc; tlpass=xyz"
    assert client.clean_cookie("Cookie: tluid=abc; tlpass=xyz") == "tluid=abc; tlpass=xyz"
    assert client.clean_cookie('"tluid=abc; tlpass=xyz"') == "tluid=abc; tlpass=xyz"
    assert client.clean_cookie("  tluid=abc;\n  tlpass=xyz \n") == "tluid=abc; tlpass=xyz"
    assert client.clean_cookie("COOKIE:tluid=abc") == "tluid=abc"


def test_fetch_tl_homepage_navbar_authenticates(monkeypatch):
    """A logged-in homepage with a navbar ratio + logout link should parse."""
    monkeypatch.setattr(client.httpx, "get", lambda *a, **k: _fake_resp(
        _LOGGED_IN_PROFILE, "https://www.torrentleech.org/"))
    r = client.fetch_tl("tluid=good")
    assert r["ok"] is True and r["ratio"] == "1.234"
