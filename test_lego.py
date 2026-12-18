"""Offline tests for lego.py and the committed lego.json.

Run with `python3 -I test_lego.py` (or pytest). Standard library only; no
network: Brickset and BrickLink are replaced by fakes that answer in the
shapes their documentation gives.
"""
from __future__ import annotations

import json
import math
import re
import sys
import tempfile
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
import lego  # noqa: E402

CFG = lego.load_config(ROOT / lego.CONFIG)


def raw_set(number, name, **kw):
    """A Brickset getSets record, in the field names of the v3 class docs."""
    r = {
        "setID": 1, "number": number, "numberVariant": kw.pop("variant", 1), "name": name,
        "year": kw.pop("year", 2024), "theme": kw.pop("theme", "Icons"), "themeGroup": "Model making",
        "subtheme": kw.pop("subtheme", ""), "category": kw.pop("category", "Normal"), "released": kw.pop("released", True),
        "pieces": kw.pop("pieces", 1000), "minifigs": kw.pop("minifigs", 2),
        "image": {"thumbnailURL": f"https://images.brickset.com/sets/small/{number}-1.jpg",
                  "imageURL": f"https://images.brickset.com/sets/images/{number}-1.jpg"},
        "LEGOCom": {"US": {"retailPrice": kw.pop("rrp", 99.99), "dateFirstAvailable": "2024-01-01T00:00:00Z"}},
        "launchDate": kw.pop("launch", "2024-01-01T00:00:00Z"), "exitDate": kw.pop("exit", None),
        "packagingType": kw.pop("packaging", "Box"),
    }
    r.update(kw)
    return r


# ---- OAuth ----

def test_oauth_rfc_example():
    """The signature of the widely published OAuth 1.0a worked example
    (consumer xvz1evFS4wEEPTGEFPHBog, POST statuses/update.json)."""
    h = lego.oauth_header(
        "POST", "https://api.twitter.com/1.1/statuses/update.json",
        {"include_entities": "true", "status": "Hello Ladies + Gentlemen, a signed OAuth request!"},
        "xvz1evFS4wEEPTGEFPHBog", "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
        "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb", "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE",
        "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", "1318622958")
    sig = re.search(r'oauth_signature="([^"]+)"', h).group(1)
    assert sig == "hCtSmYh%2BiHYCEqBWrE7C7hYmtUk%3D", sig
    assert h.startswith('OAuth realm=""') and 'oauth_version="1.0"' in h


# ---- catalog ----

def test_catalog_filters():
    keep = lego.catalog_entry(raw_set("10305", "Lion Knights' Castle", pieces=4514, rrp=399.99), CFG)
    assert keep and keep["id"] == "10305-1" and keep["rrp"] == 399.99 and keep["pieces"] == 4514
    assert keep["thumb"].startswith("https://images.brickset.com/") and keep["universe"] == "LEGO original"
    for bad in (raw_set("5008", "Gear", category="Gear"),
                raw_set("71045", "Minifig", theme="Collectable Minifigures"),
                raw_set("30654", "Polybag", packaging="Polybag"),
                raw_set("1", "Tiny", pieces=5),
                raw_set("75192", "Old", year=CFG["startYear"] - 1),
                raw_set("", "No number"),
                raw_set("9", "   ")):
        assert lego.catalog_entry(bad, CFG) is None, bad["name"]


def test_image_hosts():
    r = raw_set("10305", "Castle")
    r["image"] = {"thumbnailURL": "https://evil.example/x.jpg", "imageURL": "javascript:alert(1)"}
    e = lego.catalog_entry(r, CFG)
    assert e["thumb"] is None and e["img"] is None


def test_universe():
    u = CFG["universes"]
    assert lego.universe_of("BrickHeadz", "Star Wars", "Darth Vader", u) == "Star Wars"
    assert lego.universe_of("Star Wars", "Ultimate Collector Series", "Millennium Falcon", u) == "Star Wars"
    assert lego.universe_of("Marvel Super Heroes", "", "Avengers Tower", u) == "Marvel"
    assert lego.universe_of("Icons", "", "Batman: The Animated Series Gotham City", u) == "DC"
    assert lego.universe_of("Ideas", "", "Sonic the Hedgehog - Green Hill Zone", u) == "Sonic the Hedgehog"
    assert lego.universe_of("Icons", "", "Titanic", u) == "LEGO original"
    # Whole words only: "Disneyland" is not "Disney", "Starship" is not "Star Wars".
    assert lego.universe_of("City", "", "Disneyland Train Starship", u) == "LEGO original"


def test_merge_order():
    a = lego.catalog_entry(raw_set("10305", "A", year=2022), CFG)
    b = lego.catalog_entry(raw_set("75313", "B", year=2021), CFG)
    c = lego.catalog_entry(raw_set("10316", "C", year=2022), CFG)
    c2 = dict(c, name="C new")
    out = lego.merge_catalog([b, a, c, c2])
    assert [e["id"] for e in out] == ["10305-1", "10316-1", "75313-1"] and out[1]["name"] == "C new"


# ---- prices ----

MANUAL_EXAMPLE = {"meta": {"code": 200, "message": "OK", "description": "OK"},
                  "data": {"item": {"no": "7644-1", "type": "SET"}, "new_or_used": "N", "currency_code": "USD",
                           "min_price": "96.0440", "max_price": "695.9884", "avg_price": "162.3401",
                           "qty_avg_price": "155.3686", "unit_quantity": 298, "total_quantity": 359, "price_detail": []}}


def test_bl_entry():
    assert lego.bl_entry(MANUAL_EXAMPLE) == {"avg": 162.34, "min": 96.04, "max": 695.99, "sales": 298, "units": 359}
    none = json.loads(json.dumps(MANUAL_EXAMPLE))
    none["data"].update({"unit_quantity": 0, "total_quantity": 0, "avg_price": "0.0000", "min_price": "0.0000", "max_price": "0.0000"})
    assert lego.bl_entry(none) == {"avg": None, "min": None, "max": None, "sales": 0, "units": 0}
    eur = json.loads(json.dumps(MANUAL_EXAMPLE)); eur["data"]["currency_code"] = "EUR"
    assert lego.bl_entry(eur) is None
    assert lego.bl_entry({"meta": {"code": 404}}) is None and lego.bl_entry("x") is None
    assert lego.money("1e400") is None and lego.money("NaN") is None and lego.money("100000") is None


def test_status_and_order():
    t = "2026-12-18"
    on = {"id": "a", "year": 2025, "launch": "2025-01-01", "exit": None, "released": True}
    old = {"id": "b", "year": 2026, "launch": "2026-01-01", "exit": "2026-06-30", "released": True}
    soon = {"id": "c", "year": 2027, "launch": "2027-01-01", "exit": None, "released": False}
    new = {"id": "d", "year": 2026, "launch": "2026-03-01", "exit": "2027-12-31", "released": True}
    assert [lego.status_of(x, t) for x in (on, old, soon, new)] == ["available", "retired", "upcoming", "available"]
    assert lego.price_order([on, old, soon, new], t) == ["d", "a", "b"]


# ---- whole runs against fakes ----

def fake_net(sets_by_year, prices, fail_brickset=False, auth=False):
    calls = {"brickset": 0, "bricklink": 0, "auth_headers": []}

    def http(method, url, body=None, headers=None):
        if url == lego.BRICKSET_URL:
            calls["brickset"] += 1
            if fail_brickset:
                return {"status": "error", "message": "API limit exceeded"}
            form = dict(x.split("=", 1) for x in body.decode().split("&"))
            params = json.loads(__import__("urllib.parse").parse.unquote_plus(form["params"]))
            assert form["apiKey"] == "bk" and "userHash" in form
            year, page = int(params["year"]), params["pageNumber"]
            rows = sets_by_year.get(year, [])
            chunk = rows[(page - 1) * lego.BRICKSET_PAGE: page * lego.BRICKSET_PAGE]
            return {"status": "success", "matches": len(rows), "sets": chunk}
        assert url.startswith(lego.BRICKLINK_BASE + "/items/SET/"), url
        assert "guide_type=sold" in url and "new_or_used=N" in url and "country_code=US" in url and "currency_code=USD" in url
        calls["bricklink"] += 1
        calls["auth_headers"].append(headers["Authorization"])
        if auth == "meta":   # what api.bricklink.com sent on 2026-12-18 for an unknown key
            return {"meta": {"description": "CONSUMER_KEY_UNKNOWN: consumer_key: ck", "message": "BAD_OAUTH_REQUEST", "code": 401}}
        if auth:
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        sid = url.split("/items/SET/")[1].split("/")[0]
        if sid not in prices:
            return {"meta": {"code": 404, "message": "RESOURCE_NOT_FOUND"}}
        doc = json.loads(json.dumps(MANUAL_EXAMPLE))
        doc["data"]["avg_price"] = f"{prices[sid]:.4f}"
        doc["data"]["min_price"] = f"{prices[sid] * 0.8:.4f}"
        doc["data"]["max_price"] = f"{prices[sid] * 1.3:.4f}"
        return doc
    return http, calls


ENV = {"BRICKSET_API_KEY": "bk", "BRICKLINK_CONSUMER_KEY": "ck", "BRICKLINK_CONSUMER_SECRET": "cs",
       "BRICKLINK_TOKEN": "tk", "BRICKLINK_TOKEN_SECRET": "ts"}
NOW = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)


def make_root(tmp, prev=None):
    root = Path(tmp)
    (root / lego.CONFIG).write_text((ROOT / lego.CONFIG).read_text(encoding="utf-8"), encoding="utf-8")
    if prev is not None:
        (root / lego.OUTPUT).write_text(prev, encoding="utf-8")
    return root


SETS = {2024: [raw_set("10305", "Castle", rrp=399.99), raw_set("40000", "Pin", category="Gear")],
        2026: [raw_set("75400", "Falcon", theme="Star Wars", year=2026, launch="2026-03-01T00:00:00Z"),
               raw_set("75500", "Future", theme="Star Wars", year=2026, launch="2027-02-01T00:00:00Z", released=False)]}


def test_run_full():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_root(tmp)
        http, calls = fake_net(SETS, {"10305-1": 350.0, "75400-1": 120.5})
        assert lego.run(root, ENV, http, NOW) == 0
        doc = json.loads((root / lego.OUTPUT).read_text())
        check_doc(doc)
        ids = [s["id"] for s in doc["sets"]]
        assert ids == ["75400-1", "75500-1", "10305-1"], ids
        by = {s["id"]: s for s in doc["sets"]}
        assert by["10305-1"]["bl"]["avg"] == 350.0 and by["75400-1"]["universe"] == "Star Wars"
        assert "bl" not in by["75500-1"], "an unreleased set is not priced"
        assert calls["bricklink"] == 2 and doc["prices"]["priced"] == 2
        assert doc["prices"]["fetched_at"] == "2026-12-18T03:00:00Z" and doc["catalog"]["carried"] is False
        # No key or secret in the file.
        text = (root / lego.OUTPUT).read_text()
        for v in ENV.values():
            assert f'"{v}"' not in text


def test_run_no_keys_no_file():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_root(tmp)
        http, calls = fake_net(SETS, {})
        assert lego.run(root, {}, http, NOW) == 0
        assert not (root / lego.OUTPUT).exists() and calls["brickset"] == 0 and calls["bricklink"] == 0


def test_run_brickset_down_keeps_catalog_not_prices():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_root(tmp)
        http, _ = fake_net(SETS, {"10305-1": 350.0, "75400-1": 120.5})
        lego.run(root, ENV, http, NOW)
        http, calls = fake_net(SETS, {"75400-1": 99.0}, fail_brickset=True)
        assert lego.run(root, ENV, http, NOW.replace(day=19)) == 0
        doc = json.loads((root / lego.OUTPUT).read_text())
        check_doc(doc)
        by = {s["id"]: s for s in doc["sets"]}
        assert doc["catalog"]["carried"] is True and len(doc["sets"]) == 3
        assert by["75400-1"]["bl"]["avg"] == 99.0
        assert "bl" not in by["10305-1"], "a BrickLink figure is never carried from an earlier run"


def test_run_auth_refused():
    for mode in (True, "meta"):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            http, _ = fake_net(SETS, {"10305-1": 350.0}, auth=mode)
            assert lego.run(root, ENV, http, NOW) == 0
            doc = json.loads((root / lego.OUTPUT).read_text())
            assert not any("bl" in s for s in doc["sets"]) and doc["prices"]["fetched_at"] is None, mode
            assert "refused" in doc["prices"]["note"], mode


def test_run_budget():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_root(tmp)
        cfg = json.loads((root / lego.CONFIG).read_text())
        cfg["bricklinkDailyBudget"] = 1
        (root / lego.CONFIG).write_text(json.dumps(cfg))
        http, calls = fake_net(SETS, {"10305-1": 350.0, "75400-1": 120.5})
        lego.run(root, ENV, http, NOW)
        doc = json.loads((root / lego.OUTPUT).read_text())
        assert calls["bricklink"] == 1 and "over the daily call budget" in doc["prices"]["note"]
        assert [s["id"] for s in doc["sets"] if "bl" in s] == ["75400-1"], "the newest set on sale goes first"


# ---- lego.json shape (also run against the committed file) ----

def check_doc(doc):
    assert isinstance(doc, dict) and doc.get("schema") == 1, "schema 1"
    assert isinstance(doc.get("updated_at"), str) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", doc["updated_at"])
    pr, cat = doc.get("prices"), doc.get("catalog")
    assert isinstance(pr, dict) and isinstance(cat, dict)
    sets = doc.get("sets")
    assert isinstance(sets, list) and sets, "sets"
    seen = set()
    for s in sets:
        sid = s.get("id")
        assert isinstance(sid, str) and lego.SET_ID_RE.match(sid) and sid not in seen, sid
        seen.add(sid)
        assert isinstance(s.get("name"), str) and s["name"].strip() and "<" not in s["name"], sid
        assert isinstance(s.get("year"), int) and isinstance(s.get("theme"), str) and isinstance(s.get("universe"), str), sid
        assert isinstance(s.get("pieces"), int) and s["pieces"] >= 0, sid
        for k in ("thumb", "img"):
            assert s.get(k) is None or lego.IMAGE_RE.match(s[k]), (sid, k)
        assert s.get("rrp") is None or (isinstance(s["rrp"], (int, float)) and 0 < s["rrp"] < 10000), sid
        bl = s.get("bl")
        if bl is not None:
            assert pr.get("fetched_at"), "BrickLink figures need the run's fetch time"
            assert isinstance(bl.get("sales"), int) and bl["sales"] >= 0, sid
            for k in ("avg", "min", "max"):
                v = bl.get(k)
                assert v is None or (isinstance(v, (int, float)) and math.isfinite(v) and 0 < v < lego.PRICE_CAP), (sid, k)
            if bl["sales"]:
                assert bl["avg"] is not None, sid
                assert bl["min"] is None or bl["min"] <= bl["avg"], sid
                assert bl["max"] is None or bl["max"] >= bl["avg"], sid
    if pr.get("fetched_at") is None:
        assert not any("bl" in s for s in sets), "figures without a fetch time"


def test_committed_file():
    path = ROOT / lego.OUTPUT
    if not path.exists():
        return   # before the first run with keys
    check_doc(json.loads(path.read_text(encoding="utf-8")))


def test_config():
    assert CFG["bricklinkDailyBudget"] <= 5000 and CFG["startYear"] >= 1949
    names = [u["name"] for u in CFG["universes"]]
    assert len(names) == len(set(names)) and "LEGO original" not in names


if __name__ == "__main__":
    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as err:   # report every failure, then exit 1
            failed += 1
            print(f"FAIL  {name}: {type(err).__name__}: {err}")
    print(f"{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
