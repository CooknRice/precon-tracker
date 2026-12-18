"""LEGO set prices: the LEGO tab's daily data.

Runs on its own (python3 -I lego.py), in its own job of the scrape workflow,
so it never shares run time, packages or a failure with the Magic and
Gundam scrape. Standard library only.

Inputs
  lego.config.json  hand kept: which sets count (start year, smallest size,
                    themes and packaging left out), the universe table, the
                    BrickLink call budget.
  Brickset API v3   https://brickset.com/api/v3.asmx/getSets, one call per
                    500 sets (about 20 a day of the key's 100): the catalog.
                    Name, year, theme (the product line), subtheme, pieces,
                    minifigs, picture, LEGO's US retail price, launch and exit
                    dates. Needs BRICKSET_API_KEY.
  BrickLink API     https://api.bricklink.com/api/store/v1/items/SET/<no>/price
                    with guide_type=sold, new_or_used=N, country_code=US,
                    currency_code=USD: one call per set, the last six months
                    of new sales by US stores. OAuth 1.0 (HMAC-SHA1). Needs
                    BRICKLINK_CONSUMER_KEY, BRICKLINK_CONSUMER_SECRET,
                    BRICKLINK_TOKEN and BRICKLINK_TOKEN_SECRET.

Output
  lego.json         {"schema": 1, "updated_at", "catalog": {...},
                     "prices": {...}, "sets": [one set per line]}

Rules (see DATA-SOURCES.md, LEGO sets)
  - No Brickset key: nothing is written, the committed file stays.
  - Brickset fails: the previous catalog is kept (marked carried) and only
    the prices are refreshed.
  - BrickLink keys missing or refused: the catalog is written with no
    BrickLink figures at all.
  - A BrickLink figure is never carried from an earlier run: every figure in
    the file was fetched by this run, and the page hides them all once the
    run is more than 24 hours old (BrickLink's API terms limit how far shown
    data may lag its site). No BrickLink history is kept.
  - Sets are priced in priority order (out now, then retired, newest first)
    up to the daily budget; unreleased sets are not priced.

The helpers above run() are pure and tested offline (test_lego.py).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

CONFIG = "lego.config.json"
OUTPUT = "lego.json"
UA = "precon-tracker/1.5 (+https://github.com/CooknRice/precon-tracker)"
BRICKSET_URL = "https://brickset.com/api/v3.asmx/getSets"
BRICKSET_PAGE = 500                 # the API's largest page
BRICKSET_MAX_CALLS = 60             # of the key's 100 a day; a runaway loop stops here
BRICKLINK_BASE = "https://api.bricklink.com/api/store/v1"
IMAGE_RE = re.compile(r"^https://images\.brickset\.com/sets/[A-Za-z0-9_/.-]+\.(?:jpg|jpeg|png)$")
SET_ID_RE = re.compile(r"^[0-9A-Za-z]{1,12}-[0-9]{1,3}$")
PRICE_CAP = 100000.0                # a price at or above this is a placeholder
TIMEOUT = 30
BL_ENV = ("BRICKLINK_CONSUMER_KEY", "BRICKLINK_CONSUMER_SECRET", "BRICKLINK_TOKEN", "BRICKLINK_TOKEN_SECRET")


def log(msg: str) -> None:
    print(msg, flush=True)


# ---- config ----

def load_config(path) -> dict:
    """lego.config.json, checked enough that a bad edit fails loudly here."""
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(cfg, dict) or cfg.get("schema") != 1:
        raise ValueError("lego.config.json: schema 1 object expected")
    year = cfg.get("startYear")
    if not (isinstance(year, int) and 1949 <= year <= 2100):
        raise ValueError("lego.config.json: startYear must be a year")
    for key in ("excludeThemes", "excludePackaging"):
        if not (isinstance(cfg.get(key), list) and all(isinstance(t, str) for t in cfg[key])):
            raise ValueError(f"lego.config.json: {key} must be a list of names")
    for u in cfg.get("universes", []):
        if not (isinstance(u, dict) and isinstance(u.get("name"), str) and u["name"].strip()
                and isinstance(u.get("match"), list) and isinstance(u.get("names", []), list)):
            raise ValueError(f"lego.config.json: bad universe {str(u)[:60]}")
    for key, lo, hi in (("bricklinkDailyBudget", 0, 5000), ("bricklinkWorkers", 1, 8), ("minPieces", 0, 100000)):
        v = cfg.get(key)
        if not (isinstance(v, int) and lo <= v <= hi):
            raise ValueError(f"lego.config.json: {key} must be a whole number from {lo} to {hi}")
    return cfg


# ---- catalog (Brickset) ----

def _fold(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().casefold()


def universe_of(theme: str, subtheme: str, name: str, universes: list) -> str:
    """The story world a set belongs to: the first universe whose `match`
    equals the theme or subtheme (case folded), else whose `names` appears in
    the set name as whole words; else "LEGO original". BrickHeadz, Icons,
    Ideas and Technic sets get theirs from the subtheme or the name, so a
    Star Wars BrickHeadz figure is Star Wars in the Universe filter and
    BrickHeadz in the Product line filter."""
    t, s, n = _fold(theme), _fold(subtheme), _fold(name)
    for u in universes:
        if any(_fold(m) in (t, s) for m in u.get("match", []) if m):
            return u["name"]
    for u in universes:
        for word in u.get("names", []):
            w = _fold(word)
            if w and re.search(r"(?<![\w])" + re.escape(w) + r"(?![\w])", n):
                return u["name"]
    return "LEGO original"


def money(v) -> float | None:
    """A positive finite price below PRICE_CAP, rounded to cents, else None.
    Takes numbers and BrickLink's fixed point strings ("162.3401")."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or x <= 0 or x >= PRICE_CAP:
        return None
    return round(x, 2)


def _day(v) -> str | None:
    """yyyy-mm-dd from a Brickset date ("2022-08-03T00:00:00Z"), else None."""
    if isinstance(v, str) and re.match(r"^\d{4}-\d{2}-\d{2}", v):
        try:
            return date.fromisoformat(v[:10]).isoformat()
        except ValueError:
            return None
    return None


def _count(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def catalog_entry(raw: dict, cfg: dict) -> dict | None:
    """One Brickset set as a lego.json entry, or None when the config leaves
    it out (not a regular set, too small, an excluded theme or packaging,
    before startYear, or no usable number or name)."""
    if not isinstance(raw, dict):
        return None
    number, variant = raw.get("number"), raw.get("numberVariant")
    if not isinstance(number, str) or not isinstance(variant, int):
        return None
    sid = f"{number}-{variant}"
    name = raw.get("name")
    if not SET_ID_RE.match(sid) or not isinstance(name, str) or not name.strip():
        return None
    if raw.get("category") != "Normal":
        return None
    year = raw.get("year")
    if not isinstance(year, int) or year < cfg["startYear"]:
        return None
    theme = raw.get("theme") if isinstance(raw.get("theme"), str) else ""
    if _fold(theme) in {_fold(t) for t in cfg["excludeThemes"]}:
        return None
    if _fold(raw.get("packagingType")) in {_fold(p) for p in cfg["excludePackaging"]}:
        return None
    pieces = _count(raw.get("pieces"))
    if pieces is None or pieces < cfg.get("minPieces", 0):
        return None
    sub = raw.get("subtheme") if isinstance(raw.get("subtheme"), str) and raw["subtheme"].strip() else None
    img = raw.get("image") if isinstance(raw.get("image"), dict) else {}
    big = img.get("imageURL") if isinstance(img.get("imageURL"), str) and IMAGE_RE.match(img["imageURL"]) else None
    thumb = img.get("thumbnailURL") if isinstance(img.get("thumbnailURL"), str) and IMAGE_RE.match(img["thumbnailURL"]) else None
    us = ((raw.get("LEGOCom") or {}).get("US") or {}) if isinstance(raw.get("LEGOCom"), dict) else {}
    launch = _day(raw.get("launchDate")) or _day(us.get("dateFirstAvailable") if isinstance(us, dict) else None)
    exit_ = _day(raw.get("exitDate"))
    entry = {
        "id": sid,
        "name": name.strip(),
        "year": year,
        "theme": theme.strip() or "Other",
        "subtheme": sub.strip() if sub else None,
        "universe": universe_of(theme, sub or "", name, cfg.get("universes", [])),
        "pieces": pieces,
        "minifigs": _count(raw.get("minifigs")),
        "rrp": money(us.get("retailPrice")) if isinstance(us, dict) else None,
        "launch": launch,
        "exit": exit_,
        "released": bool(raw.get("released")) if isinstance(raw.get("released"), bool) else None,
        "thumb": thumb,
        "img": big,
    }
    return entry


def merge_catalog(entries: list) -> list:
    """One entry per set id (the later one wins), sorted newest year first,
    then by set number as a number, so the file and the page agree."""
    by_id = {}
    for e in entries:
        by_id[e["id"]] = e

    def key(e):
        num = e["id"].split("-")[0]
        digits = int(num) if num.isdigit() else 10 ** 9
        return (-e["year"], digits, e["id"])
    return sorted(by_id.values(), key=key)


def fetch_catalog(api_key: str, cfg: dict, http, this_year: int) -> list:
    """Every Brickset set from startYear to next year, one year at a time,
    500 to a page. Raises on any refused or malformed answer, so the run keeps
    the previous catalog rather than half of a new one."""
    raws, calls = [], 0
    for year in range(cfg["startYear"], this_year + 2):
        page = 1
        while True:
            calls += 1
            if calls > BRICKSET_MAX_CALLS:
                raise RuntimeError("Brickset: call cap reached before the catalog was complete")
            params = json.dumps({"year": str(year), "pageSize": BRICKSET_PAGE, "pageNumber": page, "orderBy": "Number"})
            body = urllib.parse.urlencode({"apiKey": api_key, "userHash": "", "params": params}).encode()
            doc = http("POST", BRICKSET_URL, body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
            if not isinstance(doc, dict) or doc.get("status") != "success" or not isinstance(doc.get("sets"), list):
                msg = doc.get("message") if isinstance(doc, dict) else None
                raise RuntimeError(f"Brickset refused getSets for {year}: {str(msg)[:80]}")
            raws.extend(doc["sets"])
            if len(doc["sets"]) < BRICKSET_PAGE:
                break
            page += 1
    log(f"LEGO: Brickset gave {len(raws)} records in {calls} calls")
    return raws


# ---- prices (BrickLink) ----

def _pct(s: str) -> str:
    """RFC 3986 percent encoding, as OAuth 1.0 signs it."""
    return urllib.parse.quote(str(s), safe="~-._")


def oauth_header(method: str, url: str, query: dict, consumer_key: str, consumer_secret: str,
                 token: str, token_secret: str, nonce: str, timestamp: str) -> str:
    """The Authorization header of an OAuth 1.0 HMAC-SHA1 request (RFC 5849
    3.4): the query and oauth_* parameters, encoded, sorted and joined, signed
    with consumer_secret&token_secret over METHOD&url&parameters."""
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp,
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    pairs = sorted((_pct(k), _pct(v)) for k, v in list(query.items()) + list(oauth.items()))
    param_str = "&".join(f"{k}={v}" for k, v in pairs)
    base = "&".join((method.upper(), _pct(url), _pct(param_str)))
    key = f"{_pct(consumer_secret)}&{_pct(token_secret)}".encode()
    sig = base64.b64encode(hmac.new(key, base.encode(), hashlib.sha1).digest()).decode()
    oauth["oauth_signature"] = sig
    return "OAuth realm=\"\", " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


PRICE_QUERY = {"guide_type": "sold", "new_or_used": "N", "country_code": "US", "currency_code": "USD"}


def bl_entry(doc) -> dict | None:
    """BrickLink's price guide answer as the set's `bl` block: avg, min and
    max of the last six months of new sales by US stores, sales (how many
    times it sold) and units (how many sold). A set nobody sold has sales 0
    and no prices. None when the answer is not a price guide."""
    if not isinstance(doc, dict) or not isinstance(doc.get("meta"), dict):
        return None
    if doc["meta"].get("code") != 200 or not isinstance(doc.get("data"), dict):
        return None
    d = doc["data"]
    if d.get("currency_code") not in (None, "USD") or d.get("new_or_used") not in (None, "N"):
        return None
    sales = d.get("unit_quantity") if isinstance(d.get("unit_quantity"), int) and d["unit_quantity"] >= 0 else 0
    units = d.get("total_quantity") if isinstance(d.get("total_quantity"), int) and d["total_quantity"] >= 0 else 0
    out = {"avg": money(d.get("avg_price")), "min": money(d.get("min_price")), "max": money(d.get("max_price")),
           "sales": sales, "units": units}
    if not sales or out["avg"] is None:
        return {"avg": None, "min": None, "max": None, "sales": 0, "units": 0}
    if out["min"] is None or out["min"] > out["avg"]:
        out["min"] = None
    if out["max"] is None or out["max"] < out["avg"]:
        out["max"] = None
    return out


def status_of(e: dict, today: str) -> str:
    """upcoming, available or retired, from the Brickset dates on `today`."""
    if e.get("released") is False or (e.get("launch") and e["launch"] > today):
        return "upcoming"
    if e.get("exit") and e["exit"] <= today:
        return "retired"
    return "available"


def price_order(sets: list, today: str) -> list:
    """The ids to price, most wanted first: sets on sale now, then retired
    ones, each newest year first; unreleased sets are left out (no sales)."""
    rank = {"available": 0, "retired": 1}
    todo = [e for e in sets if status_of(e, today) in rank]
    todo.sort(key=lambda e: (rank[status_of(e, today)], -e["year"]))
    return [e["id"] for e in todo]


class AuthRefused(Exception):
    pass


def fetch_prices(ids: list, creds: dict, http, workers: int) -> tuple:
    """BrickLink price guide for each id, `workers` at a time. Returns
    ({id: bl block}, calls made, note). A refused key (401 or 403, or
    BrickLink's own auth codes) stops the run with no prices at all; a 429
    or a daily limit answer stops it and keeps what was fetched."""
    out, note = {}, ""
    stop = {"why": ""}
    made, lock = [0], threading.Lock()

    def one(sid):
        if stop["why"]:
            return sid, None
        with lock:
            made[0] += 1
        url = f"{BRICKLINK_BASE}/items/SET/{urllib.parse.quote(sid, safe='-')}/price"
        header = oauth_header("GET", url, PRICE_QUERY, creds["BRICKLINK_CONSUMER_KEY"], creds["BRICKLINK_CONSUMER_SECRET"],
                              creds["BRICKLINK_TOKEN"], creds["BRICKLINK_TOKEN_SECRET"],
                              uuid.uuid4().hex, str(int(time.time())))
        try:
            doc = http("GET", url + "?" + urllib.parse.urlencode(PRICE_QUERY), headers={"Authorization": header})
        except urllib.error.HTTPError as err:
            if err.code in (401, 403):
                stop["why"] = f"auth refused (HTTP {err.code})"
            elif err.code == 429:
                stop["why"] = "rate limited (HTTP 429)"
            return sid, None
        except Exception:
            return sid, None
        meta = doc.get("meta") if isinstance(doc, dict) and isinstance(doc.get("meta"), dict) else {}
        code, msg = meta.get("code"), str(meta.get("message") or "")
        if code in (401, 403):
            stop["why"] = f"auth refused ({msg[:40]})"
            return sid, None
        if code == 429 or (code != 200 and "limit" in msg.lower()):
            stop["why"] = "daily call limit reached"
            return sid, None
        return sid, bl_entry(doc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for sid, block in pool.map(one, ids):
            if block is not None:
                out[sid] = block
    calls = made[0]
    if stop["why"].startswith("auth"):
        raise AuthRefused(stop["why"])
    if stop["why"]:
        note = stop["why"]
    return out, calls, note


# ---- files ----

def previous_doc(root: Path) -> dict:
    try:
        doc = json.loads((root / OUTPUT).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) and isinstance(doc.get("sets"), list) else {}
    except (OSError, ValueError):
        return {}


def dump(doc: dict) -> str:
    """lego.json text: the header on one line each, then one set per line,
    strict JSON (no NaN), so a diff shows which sets changed."""
    head = {k: v for k, v in doc.items() if k != "sets"}
    lines = ["{"]
    for k, v in head.items():
        lines.append(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False, allow_nan=False)},")
    sets = [json.dumps(s, ensure_ascii=False, allow_nan=False, separators=(",", ":")) for s in doc["sets"]]
    lines.append('  "sets": [')
    lines.append(",\n".join("    " + s for s in sets))
    lines.append("  ]")
    lines.append("}")
    return "\n".join(lines) + "\n"


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    json.loads(tmp.read_text(encoding="utf-8"))
    os.replace(tmp, path)


# ---- network ----

def make_http(user_agent: str = UA):
    """A tiny JSON client: urllib with three tries on 5xx and network errors
    (1, 2, 4 seconds apart). A 4xx is raised at once as HTTPError."""
    def http(method, url, body=None, headers=None):
        hdrs = {"User-Agent": user_agent, "Accept": "application/json"}
        hdrs.update(headers or {})
        delay = 1
        for attempt in range(4):
            req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
                    raw = res.read(8_000_000)
                return json.loads(raw.decode("utf-8"), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
            except urllib.error.HTTPError as err:
                if err.code < 500 or attempt == 3:
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == 3:
                    raise
            time.sleep(delay)
            delay *= 2
        raise RuntimeError("unreachable")
    return http


# ---- the run ----

def run(root: Path, env: dict, http=None, now: datetime | None = None) -> int:
    """Build lego.json. Returns 0 when it wrote the file or had nothing to do
    (no Brickset key and no catalog yet), 1 when it could not write it."""
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    today = now.date().isoformat()
    http = http or make_http()
    cfg = load_config(root / CONFIG)
    prev = previous_doc(root)

    sets, catalog = None, {}
    key = (env.get("BRICKSET_API_KEY") or "").strip()
    if key:
        try:
            raws = fetch_catalog(key, cfg, http, now.year)
            sets = merge_catalog([e for e in (catalog_entry(r, cfg) for r in raws) if e])
            if not sets:
                raise RuntimeError("Brickset gave no set the config keeps")
            catalog = {"source": "Brickset", "fetched_at": stamp, "carried": False}
        except Exception as err:   # keep the previous catalog
            log(f"::warning::LEGO: Brickset catalog not refreshed: {type(err).__name__}: {str(err)[:120]}")
            sets = None
    else:
        log("LEGO: no BRICKSET_API_KEY, the catalog is not refreshed")
    if sets is None:
        old = [s for s in prev.get("sets", []) if isinstance(s, dict) and isinstance(s.get("id"), str)]
        if not old:
            log("LEGO: no catalog yet and none could be fetched; lego.json left as it is")
            return 0
        sets = [{k: v for k, v in s.items() if k != "bl"} for s in old]
        pc = prev.get("catalog") if isinstance(prev.get("catalog"), dict) else {}
        catalog = {"source": "Brickset", "fetched_at": pc.get("fetched_at"), "carried": True}
    catalog.update({"startYear": cfg["startYear"], "count": len(sets)})

    prices = {"source": "BrickLink", "guide": "Last 6 months sales", "condition": "New", "country": "US",
              "currency": "USD", "fetched_at": None, "priced": 0, "attempted": 0, "note": ""}
    creds = {k: (env.get(k) or "").strip() for k in BL_ENV}
    if all(creds.values()):
        order = price_order(sets, today)
        budget = cfg["bricklinkDailyBudget"]
        todo = order[:budget]
        if len(order) > budget:
            prices["note"] = f"{len(order) - budget} sets over the daily call budget are not priced"
        try:
            found, calls, note = fetch_prices(todo, creds, http, cfg["bricklinkWorkers"])
            for s in sets:
                if s["id"] in found:
                    s["bl"] = found[s["id"]]
            prices.update({"fetched_at": stamp, "priced": sum(1 for b in found.values() if b["sales"]),
                           "attempted": calls})
            if note:
                prices["note"] = "; ".join(x for x in (prices["note"], note) if x)
            log(f"LEGO: BrickLink priced {prices['priced']} of {calls} sets ({len(found)} answered)")
        except AuthRefused as err:
            log(f"::warning::LEGO: BrickLink refused the keys ({err}); no BrickLink prices this run")
            prices["note"] = "BrickLink refused the API keys"
    else:
        log("LEGO: BrickLink keys not set, no BrickLink prices this run")
        prices["note"] = "BrickLink keys not set"

    doc = {"schema": 1, "updated_at": stamp, "catalog": catalog, "prices": prices, "sets": sets}
    try:
        write_atomic(root / OUTPUT, dump(doc))
    except (OSError, ValueError) as err:
        log(f"::error::LEGO: could not write {OUTPUT}: {err}")
        return 1
    log(f"LEGO: wrote {OUTPUT} with {len(sets)} sets")
    return 0


def main(argv) -> int:
    root = Path(argv[argv.index("--root") + 1]) if "--root" in argv else Path(__file__).parent
    return run(root, dict(os.environ))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
