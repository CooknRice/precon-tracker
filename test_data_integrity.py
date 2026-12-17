"""Integrity tests for the data files and the page shell. Run with
`python3 -m pytest` or just `python3 test_data_integrity.py`. Needs only
jsonschema (requests too for the live freshness fallback in --gate).

Modes (plain run = every data and page test, offline, against the committed files):
  --catalog         decks.json checks only (CI runs this before scraping)
  --pending-scrape  every data test, but id sets that differ between decks.json
                    and the generated files are warnings: a catalog push lands
                    before the next scrape regenerates prices for it; so are
                    fields newer than the committed data (written_before_field)
  --page            page shell checks only: the CSP hash of the inline script,
                    and the files the manifest and the service worker name
  --gate            every data test plus the post scrape gates: coverage
                    floors, a fresh run, fresh upstream feeds, and (with
                    --previous DIR) no sharp drop against the last committed run
  --gundam-advisory a failing Gundam check (a check named for Gundam, the
                    Gundam part of a shared file included) only warns, so a
                    Gundam only problem never stops the scrape or the Magic
                    commit; Magic checks stay strict. --gate implies it, and
                    the scrape job passes it to its --catalog step. Every
                    other mode is strict for Gundam too
  --root DIR        read the files from DIR instead of this folder

Set ALLOW_PRICE_JUMPS=1 (the scrape workflow's manual input) to let a run
through where many decks or boxes moved sharply since their previous day, as
an intentional matcher fix or a sitewide sale does.

Price bands below were measured on 90 days of committed prices.json (97
snapshots, 2026-07-08 to 2026-10-07) and set with roughly 1.5 to 2 times
headroom past the extremes seen, so real market moves do not flake CI while
unit errors, doubled prices and mismatched products still fail.
"""

import ast
import base64
import hashlib
import json
import math
import os
import re
import statistics
import struct
import sys
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import jsonschema

ROOT = Path(__file__).parent
PENDING = False   # set by --pending-scrape
GUNDAM_ADVISORY = False   # set by --gundam-advisory and --gate

# Post scrape coverage floors, as shares of the catalog in decks.json, so a
# deliberate catalog edit (removing decks or whole sets, or adding preorders)
# moves the floors with it instead of blocking every scheduled run. Crack
# values and the card index need an MTGJSON decklist, which a preorder lacks
# until about its release, so those two floors count released decks only.
# Commander only sets never get booster boxes, so the box floor counts only
# the tracked sets that have had boxes within the history window.
# Steady state on 2026-10-30: TCG and CK priced 121 of 121 decks, 117 crack
# entries fully priced (all 117 released decks), 34 box sets of the 37
# tracked (the catalog's 35 plus 2 box only sets; 3 Commander only sets have
# none), 4854 index cards (41 a deck).
MIN_TCG_SHARE = 0.84
MIN_CK_SHARE = 0.84
MIN_CRACK_SHARE = 0.90    # of released decks: both vendor totals and >= 90% of cards priced
MIN_BOX_SET_SHARE = 0.75  # of the box sets that have had boxes (see boxed_sets)
MIN_INDEX_CARDS_PER_DECK = 25  # per released deck
# Crack entries allowed to break a content rule (not fully priced, no chase
# cards, not 100 cards), as a count or a share, whichever is more. Every
# entry passed all of them in all 97 snapshots.
MAX_CRACK_PARTIAL = 3
# Drop against the previous committed run that fails the gate. Every
# comparison counts only decks and sets still in decks.json, so removing
# them from the catalog is not a drop.
MAX_COVERAGE_DROP = 0.10
MAX_CRACK_MEDIAN_MOVE = 0.30
MAX_HISTORY_DROP = 0.20
# A run that applies a new one off history migration (a name added to
# prices_history.json "migrations") rewrites old entries on purpose; the
# first run of ck_sold_out_2026_10 removed about a quarter of them. A reset
# (series cut to their last entry, or emptied) still fails at this level.
MAX_HISTORY_DROP_ON_MIGRATION = 0.50
# History is compared over this many recent days, which both the previous and
# the current file must keep (the scraper keeps 90), so trimming old days
# does not read as a reset.
HISTORY_COMPARE_DAYS = 60
# Day over day moves against the previous history entry. Over 90 days of
# history no TCG deck price moved more than 1.16 times and no box more than
# 1.33 times. In stock CK asks moved up to 1.56 times (graveyard-overdrive
# and hail-caesar, restocked at a higher ask after selling out), and on
# 2026-08-25 four CK decks moved 1.25 to 1.36 times at once.
BIG_MOVE = 1.5
MAX_BIG_MOVERS = 3       # or 3% of the rows compared, whichever is more
HUGE_MOVE = 2.5          # any single row past this fails
# Freshness. TCGCSV republishes daily around 20:05 UTC, MTGJSON around 06:15 UTC.
MAX_RUN_AGE = timedelta(hours=6)
# prices.json and prices_history.json come from one scraper run (job timeout
# 25 minutes), so their updated_at stamps are minutes apart.
MAX_HISTORY_LAG = timedelta(minutes=30)
MAX_TCGCSV_AGE = timedelta(days=3)
MAX_MTGJSON_AGE = timedelta(days=7)
# The scraper carries crack values and box rows of a failed phase forward
# for at most this long (scrape_prices.CARRY_MAX_DAYS).
MAX_CARRY_AGE = timedelta(days=3, hours=1)
TCGCSV_LAST_UPDATED = "https://tcgcsv.com/last-updated.txt"
MTGJSON_META = "https://mtgjson.com/api/v5/Meta.json"
# (feed, max age, stale blocks the commit). MTGJSON only feeds crack values and
# box EV, which the scraper carries forward, so a stale MTGJSON only warns and
# never holds back the TCG and CK prices.
UPSTREAM_FEEDS = (("tcgcsv", MAX_TCGCSV_AGE, True), ("mtgjson", MAX_MTGJSON_AGE, False))

# The one host each vendor's links may use (the scraper's VENDOR_HOSTS).
VENDOR_HOSTS = {"tcgplayer": "www.tcgplayer.com", "cardkingdom": "www.cardkingdom.com"}
# Plain URL characters (RFC 3986) without "@": no user info, backslash,
# space or control character that could make a browser read another host.
_URL_CHARS = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]!$&'()*+,;=%]+")

# Box rows: the booster kinds each type may hold. Kind 'booster' is a box
# whose name names no kind (a plain 'Booster Display', as Mystery Booster
# Commander Edition sells).
BOX_KINDS = {"play": ("play", "draft", "set", "booster"), "collector": ("collector",),
             "jumpstart": ("jumpstart",)}
NAMED_KINDS = ("play", "draft", "set", "collector", "jumpstart")
# Packs per box by kind, wide enough for every format printed so far
# (Commander Masters collector boxes hold 4).
PACKS_RANGE = {"play": (24, 36), "draft": (24, 36), "set": (24, 36), "booster": (24, 36),
               "collector": (4, 12), "jumpstart": (18, 24)}
# Pack counts confirmed against MTGJSON sealed product contents, pinned so a
# regression in the box EV pack count fails (box EV is pack EV times packs).
PINNED_PACKS = {
    ("Commander Masters", "collector"): 4,
    ("Commander Masters", "play"): 24,
    ("Commander Legends: Battle for Baldur's Gate", "play"): 24,
    ("Dominaria United", "jumpstart"): 18,
    ("March of the Machine", "jumpstart"): 18,
    ("The Brothers' War", "jumpstart"): 18,
    ("Phyrexia: All Will Be One", "jumpstart"): 18,
    ("The Lord of the Rings: Tales of Middle-earth", "jumpstart"): 18,
    ("Marvel Super Heroes", "jumpstart"): 24,
    ("Murders at Karlov Manor", "play"): 36,
    ("Outlaws of Thunder Junction", "play"): 36,
    ("Modern Horizons 3", "play"): 36,
    ("Bloomburrow Commander", "play"): 36,
    ("Duskmourn: House of Horror", "play"): 36,
    ("Aetherdrift Commander", "play"): 30,
    ("Tarkir: Dragonstorm", "play"): 30,
    ("Bloomburrow Commander", "collector"): 12,
}

# The price outlier guard (the scraper's OUTLIER_RATIO and OUTLIER_FLOOR): a
# TCGplayer retail price of at least $10.00 and over 20 times Card Kingdom's
# retail for the same printing and finish is left out as unreliable. Card
# files hold prices rounded to cents, so the checks allow half a cent on
# each side (OUTLIER_SLACK) before calling a price clearly in or out.
OUTLIER_RATIO = 20.0
OUTLIER_FLOOR = 10.00
OUTLIER_SLACK = 0.005
# Box EV spread (scrape_prices.add_box_spreads): the simulated mean against
# the published EV, allowed SPREAD_MEAN_BIAS (the two models differ by at
# most 0.28%, P1b R6) plus SPREAD_MEAN_SE standard errors of the mean of
# that kind's simulated boxes (_spread_rel_se). A fixed 3% failed the gate on
# a one cent price move (rev-ops OPS-2, 2026-11-15): Smaug the Magnificent
# foil at $24,500 in 1 of 500 HOB collector boxes gives that kind a standard
# error near 2%, while most kinds sit under 0.7%. The allowance runs from
# 1.4% to 12.4% across the 70 kinds of 2026-11-15; even with the noise 15%
# above this estimate and the whole 0.28% bias, a fresh sample of all 70
# kinds strays out about once in 7,000 runs.
SPREAD_MEAN_BIAS = 0.005
SPREAD_MEAN_SE = 5.0
SPREAD_FILE_KEYS = ["boxes", "mean", "p10", "p25", "p50", "p75", "p90", "bins"]
SPREAD_ROW_KEYS = ["p10", "p50", "p90", "boxes"]
# Size caps the commit job enforces for the two optional top level files;
# the tests fail first, so a run that outgrows them never reaches it.
BOX_INDEX_MAX_BYTES = 4_000_000
HISTORY_LONG_MAX_BYTES = 8_000_000
# history_long.json: weekly points from TCGCSV's first archive (2024-02-08,
# dated one day later, as the daily run would have dated it), at least this
# many days apart. The daily run adds a point once the last one is 7 days
# old and every backfilled gap is 7 days or more (2026-11-15); the floor of
# 6 leaves a day of slack, while a duplicated or daily series still fails.
HISTORY_LONG_FIRST = "2024-02-09"
HISTORY_LONG_MIN_GAP_DAYS = 6
# history_long.json against the last committed run (gate_vs_previous): the
# daily run only appends points, moves a renamed deck's series and drops the
# series of decks and sets that left the catalog, so every series still
# tracked must still be there and begin with all of its old points. No share
# of points may be lost: a total allowance let whole series vanish.
HISTORY_LONG_BUNDLE_KEY = re.compile(r"bundle:[a-z0-9]+(?:-[a-z0-9]+)*-bundle")

# TCGplayer statuses that say a deck has no TCGplayer price today (the
# scraper's TCG_NO_PRICE_STATUSES), as opposed to a fetch that failed.
TCG_NO_PRICE_STATUSES = ("tcgcsv-no-price", "tcgcsv-no-product-match",
                         "tcgcsv-no-group-match", "tcgcsv-likely-single")


def _reject_constant(name):
    raise ValueError(f"non standard JSON number {name}")


def _finite_float(text):
    v = float(text)
    if not math.isfinite(v):
        raise ValueError(f"number out of range: {text}")
    return v


def _no_duplicate_keys(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        seen, dup = set(), set()
        for k, _ in pairs:
            (dup if k in seen else seen).add(k)
        raise ValueError(f"duplicate keys {sorted(dup)[:3]}")
    return out


def strict_loads(text: str):
    """Python's json accepts NaN, Infinity, 1e999 and repeated keys, but a
    browser either rejects the file outright or silently keeps the last key,
    so all of them fail here."""
    return json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float,
                      object_pairs_hook=_no_duplicate_keys)


@lru_cache(maxsize=None)
def _load(path: Path):
    return strict_loads(path.read_text(encoding="utf-8"))


def load(name: str):
    return _load(ROOT / name)


def on_host(url, host: str) -> bool:
    """An https link whose host is exactly `host`: no other host, subdomain,
    port or user info, and nothing a browser would parse differently."""
    if not isinstance(url, str) or not _URL_CHARS.fullmatch(url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc == host


def jumps_allowed() -> bool:
    return os.environ.get("ALLOW_PRICE_JUMPS", "").strip().lower() in ("1", "true", "yes")


def norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def decks_by_id() -> dict:
    return {d["id"]: d for d in load("decks.json")}


# Premium edition entries (SPEC_ce.md): edition "collector" (a Collector's
# Edition) or "game" (the Limit Break Game Edition) and the id of the
# regular deck they are an edition of in regularId. Vendors list one as
# "<Set> Collector's Edition Commander Deck - <Deck>", "... - <Deck>
# (Collector's Edition)" or "... - <Deck> - Game Edition", so its listings
# carry the regular deck's name and its edition's mark, never the entry's
# own name in one piece.
COLLECTOR_SUFFIX = " Collector's Edition"
COLLECTOR_MARK = "collectorsedition"  # norm("Collector's Edition")
EDITION_SUFFIX = {"collector": COLLECTOR_SUFFIX, "game": " Game Edition"}
EDITION_MARK = {"collector": COLLECTOR_MARK, "game": "gameedition"}  # norm of the suffix
# scrape_prices.VENDOR_MIN_COVERAGE: a vendor's crack total and sell figure
# are null when it prices fewer than this share of the deck's card copies,
# where an unpriced nonfoil basic land copy counts as priced (see
# free_basics).
VENDOR_MIN_COVERAGE = 0.90


def is_collector(d) -> bool:
    return (d or {}).get("edition") == "collector"


def is_edition(d) -> bool:
    """A premium edition entry (Collector's or Game Edition), not a regular deck."""
    return "edition" in (d or {})


def regular_name(d: dict, decks: dict) -> str:
    """The name vendors list a deck under: the regular deck's for an edition."""
    reg = decks.get(d.get("regularId")) if is_edition(d) else None
    return reg["name"] if reg else d["name"]


def covers(priced: int, card_count: int) -> bool:
    """scrape_prices.vendor_covers: does a vendor pricing `priced` of
    `card_count` copies get a total (VENDOR_MIN_COVERAGE, exact)?"""
    return card_count > 0 and priced > 0 and priced * 100 >= round(VENDOR_MIN_COVERAGE * 100) * card_count


def free_basics(rows: list, prices: list, vendor: int) -> int:
    """Copies of a card list's nonfoil basic land rows with no price at one
    vendor (0 TCGplayer, 1 Card Kingdom). The coverage rule counts them as
    priced (scrape_prices.VENDOR_MIN_COVERAGE): worth cents, their missing
    price cannot make a total read cheap, while one row holds up to 17."""
    return sum(r["qty"] for r, p in zip(rows, prices)
               if p[vendor] is None and r.get("finish") == "nonfoil"
               and str(r.get("type") or "").startswith("Basic"))


def catalog_sets() -> set:
    return {d["set"] for d in load("decks.json")}


@lru_cache(maxsize=None)
def _box_only_sets(path: Path) -> frozenset:
    """BOX_ONLY_SETS, read from the scraper's source without importing it
    (an import would need requests and run its module setup)."""
    if not path.is_file():
        return frozenset()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "BOX_ONLY_SETS" for t in node.targets):
            return frozenset(ast.literal_eval(node.value))
    return frozenset()


def _scraper_functions(*names: str) -> dict:
    """Pure functions of scrape_prices.py ({name: function}), compiled from
    its source alone like _box_only_sets reads BOX_ONLY_SETS, so no import
    runs. Only for functions that use nothing else of the module."""
    src = ROOT / "scrape_prices.py"
    src = src if src.is_file() else Path(__file__).parent / "scrape_prices.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    found = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {f.name for f in found} == set(names), f"scrape_prices.py lacks {set(names) - {f.name for f in found}}"
    space: dict = {}
    exec(compile(ast.Module(body=found, type_ignores=[]), str(src), "exec"), space)
    return {k: space[k] for k in names}


def test_scraper_finish_and_link_rules():
    """Two rules the card files cannot show, since they keep neither the
    printing's finishes nor its other TCGplayer products. A Collector's
    Edition row reads only its own finish (finish_order with `only`): a
    fallback read the nonfoil price of a surge foil card. A row priced in
    foil links to the printing's alternative foil product when MTGJSON has
    one (card_tcg_id): TCGplayer lists a surge or ripple foil apart, and
    MTGJSON's foil price is that product's; etched links to the etched
    product; anything else, a box entry included, to the regular one."""
    f = _scraper_functions("finish_order", "card_tcg_id")
    order, link = f["finish_order"], f["card_tcg_id"]
    assert order(True, False) == ("foil", "etched", "normal")
    assert order(True, False, True) == ("foil",)
    assert order(False, True, True) == ("etched",)
    assert order(False, False) == ("normal", "foil", "etched")
    ids = {"_tcg_ids": ("100", "200", "300")}
    assert link(ids, False, True) == "300", "a foil row must link to the alternative foil product"
    assert link(ids, False) == "100" and link(ids, False, False) == "100"
    assert link(ids, True, True) == "200"
    assert link({"_tcg_ids": ("100", None, None)}, False, True) == "100"
    assert link({"tcg_id": "400"}, False, True) == "400", "reused details keep the id chosen back then"


def test_scraper_ck_buylist_rules():
    """The Card Kingdom singles sell figure (crack sell_cardkingdom) counts
    only cards CK is buying today, from its own pricelist: an entry needs a
    cash price and copies wanted above 0, and a deck gets at most the copies
    CK wants of a card, shared across rows; a card CK is not buying, or one
    with no CK id, adds nothing. The card files keep no buylist, so the rule
    is checked on the scraper's own functions."""
    f = _scraper_functions("ck_singles_offers", "ck_buylist_total")
    offers_of, total = f["ck_singles_offers"], f["ck_buylist_total"]
    data = {"data": [
        {"id": 1, "price_buy": "2.50", "qty_buying": 4},
        {"id": 2, "price_buy": "3.00", "qty_buying": 0},    # not buying
        {"id": 3, "price_buy": "0.00", "qty_buying": 8},    # no offer
        {"id": 4, "price_buy": "Infinity", "qty_buying": 2},
        {"id": 5, "price_buy": "0.10", "qty_buying": 1},
        {"price_buy": "9.00", "qty_buying": 9},             # no id
    ]}
    offers = offers_of(data)
    assert offers == {"1": (2.5, 4), "5": (0.1, 1)}, offers
    assert offers_of({}) == {} and offers_of({"data": "x"}) == {}
    # 3 + 3 copies of card 1 share CK's 4 wanted; card 5 wants 1 of 17.
    got = total([(1, 3), ("1", 3), (2, 1), (5, 17), (None, 2), (99, 1)], offers)
    assert abs(got - (2.5 * 4 + 0.1)) < 1e-9, got
    assert total([], offers) == 0


def box_sets() -> set:
    """Every set the box phase prices (scrape_prices.box_sets): the catalog's
    sets plus BOX_ONLY_SETS, whose boxes are priced with no deck of ours."""
    src = ROOT / "scrape_prices.py"
    return catalog_sets() | _box_only_sets(src if src.is_file() else Path(__file__).parent / "scrape_prices.py")


def boxed_sets() -> set:
    """Tracked sets (box_sets) that have had box rows: a box series in
    prices_history.json, which keeps each live series' last entry for as long
    as the set is tracked, or a row in this run. Commander only sets never
    have boxes, so adding or removing them moves neither side of the box
    floor. With no box history yet (a first run) every tracked set counts."""
    wanted = box_sets()
    hist = load("prices_history.json").get("boxes") if (ROOT / "prices_history.json").exists() else None
    if not hist:
        return wanted
    seen = {box_key_parts(k)[0] for k, s in hist.items() if s} | set(load("prices.json").get("boxes", {}))
    return wanted & seen


def released_count(regular_only: bool = False) -> int:
    """Decks out by the day prices.json was written. A preorder has no
    MTGJSON decklist yet, so no crack value and no index cards. With
    regular_only, premium editions are left out."""
    run = parse_utc(load("prices.json")["updated_at"]).date()
    return sum(1 for d in load("decks.json") if date.fromisoformat(d["releaseDate"]) <= run
               and not (regular_only and is_edition(d)))


def history_day() -> str:
    """The day this run's history entries carry: the UTC date of the history
    file's updated_at (update_history dates entries by the UTC day it runs),
    else of prices.json's. Not the newest entry date: entries are written only
    when a price changes, so on a day with no change the newest entry is an
    older day."""
    h = load("prices_history.json") if (ROOT / "prices_history.json").exists() else {}
    return parse_utc(h.get("updated_at") or load("prices.json")["updated_at"]).date().isoformat()


def former_id_map() -> dict:
    """{former id: current id} from the decks.json formerIds field."""
    return {old: d["id"] for d in load("decks.json") for old in d.get("formerIds", [])}


def ids_must_match(what: str, missing=(), extra=()):
    """Deck id sets that disagree. Fatal, except under --pending-scrape where a
    decks.json change is waiting for the next scrape to regenerate the data."""
    missing, extra = sorted(missing), sorted(extra)
    if not (missing or extra):
        return
    msg = f"{what}: missing {missing[:5]} stale {extra[:5]}"
    if PENDING:
        print(f"  note {msg} (allowed until the next scrape)")
        return
    raise AssertionError(msg)


def written_before_field(what: str, present: bool) -> bool:
    """True when data that carries no `what` field anywhere is allowed to
    wait for the next scrape: only under --pending-scrape (validate.yml on a
    pull request or a push), where the committed files may still come from
    the scraper before that field existed. The scrape job's gate and a plain
    run stay strict."""
    if present or not PENDING:
        return False
    print(f"  note no record has {what} yet: written before that field, "
          f"its checks wait for the next scrape")
    return True


def parse_utc(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_ISO_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})")


def feed_time(key: str, raw) -> datetime:
    """A feed's publish time: TCGCSV gives an ISO timestamp with an offset
    ('2026-10-07T20:06:09+0000' or '+00:00'), MTGJSON a bare date. Anything
    else (an HTML error page, a new format) raises ValueError."""
    s = str(raw if raw is not None else "").strip()
    if key == "mtgjson":
        if not _ISO_DAY.fullmatch(s):
            raise ValueError(f"mtgjson date {s[:40]!r} is not YYYY-MM-DD")
        return datetime.combine(date.fromisoformat(s), datetime.min.time(), timezone.utc)
    if not _ISO_STAMP.fullmatch(s):
        raise ValueError(f"{key} time {s[:40]!r} is not an ISO timestamp with an offset")
    s = s.replace("Z", "+00:00")
    if re.search(r"[+-]\d{4}$", s):
        s = f"{s[:-2]}:{s[-2:]}"
    return datetime.fromisoformat(s).astimezone(timezone.utc)


def priced(vendor: str) -> dict:
    """{deck id: price} for one vendor's priced entries."""
    return {did: e["price"] for did, e in load("prices.json")["vendors"].get(vendor, {}).items()
            if num((e or {}).get("price"))}


def crack_best(c: dict):
    vals = [v for v in (c.get("tcg"), c.get("cardkingdom")) if num(v) and v > 0]
    return max(vals) if vals else None


def crack_full(c: dict) -> bool:
    """Both vendor totals present and at least 90% of the list priced."""
    p, m = c.get("priced"), c.get("missing")
    return (num(c.get("tcg")) and c["tcg"] > 0 and num(c.get("cardkingdom")) and c["cardkingdom"] > 0
            and isinstance(p, int) and isinstance(m, int) and p > 0 and p >= 0.9 * (p + m))


def allowed_misses(n: int) -> int:
    return max(MAX_CRACK_PARTIAL, int(0.03 * n))


def box_key_parts(key: str) -> tuple:
    """(set, type, archived kind or None) of a box history key: the live key
    '<set>::<type>' or the archive key '<set>::<type>@<kind>'."""
    set_name, _, rest = key.partition("::")
    box_type, at, kind = rest.partition("@")
    return set_name, box_type, (kind if at else None)


def names_kind(text: str, kind: str) -> bool:
    """A product name or CK slug names this booster kind. Kind 'booster'
    means a plain booster box: 'Booster Display' or 'Booster Box' with no
    kind word before it."""
    t = re.sub(r"[^a-z0-9]+", " ", (text or "").lower())
    if kind != "booster":
        return f"{kind} booster" in t
    return bool(re.search(r"\bbooster (display|box)\b", t)) and \
        not any(f"{k} booster" in t for k in NAMED_KINDS)


def check_carried(where: str, value, updated_at: str):
    """carried_from (a value carried from an earlier run because this run's
    phase failed) is a real time, not after this run, and not older than the
    scraper's carry limit."""
    if value is None:
        return
    assert isinstance(value, str), f"{where}: carried_from {value!r} is not a timestamp"
    when, run = parse_utc(value), parse_utc(updated_at)
    assert when <= run + timedelta(minutes=5), f"{where}: carried_from {value} is after the run {updated_at}"
    assert run - when <= MAX_CARRY_AGE, f"{where}: carried_from {value} is older than the carry limit"


# ---------------------------------------------------------------------------
# Catalog (decks.json)
# ---------------------------------------------------------------------------

def test_decks_schema():
    jsonschema.validate(load("decks.json"), load("decks.schema.json"),
                        format_checker=jsonschema.FormatChecker())


def test_unique_deck_ids():
    decks = load("decks.json")
    ids = [d["id"] for d in decks]
    assert len(ids) == len(set(ids)), "duplicate deck ids in decks.json"


def test_id_slug_format():
    decks = load("decks.json")
    for d in decks:
        assert re.fullmatch(r"[a-z0-9-]+", d["id"]), f"bad id slug: {d['id']!r}"


def test_decks_dates():
    """Real calendar dates (the schema regex alone takes 2026-02-30), and no
    release far in the future (preorders are fine, a typo'd year is not)."""
    latest = date.today() + timedelta(days=366)
    for d in load("decks.json"):
        rel = date.fromisoformat(d["releaseDate"])
        assert date(1993, 8, 5) <= rel <= latest, f"{d['id']}: releaseDate {rel} out of range"
        # A premium edition has an msrp only where Wizards published one
        # (none for the Warhammer 40,000 and Modern Horizons 3 editions).
        if "msrp" in d or not is_edition(d):
            assert num(d.get("msrp")) and d["msrp"] > 0, f"{d['id']}: msrp must be positive"


def test_former_ids():
    """formerIds (deck renames): never a live id, never claimed twice."""
    current = {d["id"] for d in load("decks.json")}
    seen = {}
    for d in load("decks.json"):
        for old in d.get("formerIds", []):
            assert old != d["id"], f"{d['id']} lists itself in formerIds"
            assert old not in current, f"{d['id']}: former id {old} is still a live deck id"
            assert old not in seen, f"former id {old} claimed by {seen[old]} and {d['id']}"
            seen[old] = d["id"]


def test_commanders():
    """commander is the face commander; partner is the second card in the
    command zone; altCommanders are the other cards that can lead the deck.
    No card holds two of these roles."""
    for d in load("decks.json"):
        cmd, partner, alts = d.get("commander"), d.get("partner"), d.get("altCommanders") or []
        if partner is not None:
            assert cmd, f"{d['id']}: partner {partner!r} without a commander"
            assert partner != cmd, f"{d['id']}: partner is the commander {cmd!r}"
            assert partner not in alts, f"{d['id']}: partner {partner!r} is also in altCommanders"
        assert cmd not in alts, f"{d['id']}: commander {cmd!r} is also in altCommanders"


def test_editions():
    """Premium edition entries: edition (collector or game) and regularId
    come as a pair; regularId names a regular deck (no edition) of the same
    set, at most one entry of each edition per deck; the id is the regular
    id plus -collectors-edition or -game-edition and the name the regular
    name plus " Collector's Edition" or " Game Edition"; set, setType,
    colors and commanders are the regular deck's; a regular deck's name
    never ends with a suffix. A Game Edition holds the regular decklist, so
    its power fields are the regular deck's and its desc says what its
    singles value leaves out (the promo card and the game code)."""
    decks = load("decks.json")
    by_id = {d["id"]: d for d in decks}
    seen = {}
    for d in decks:
        did = d["id"]
        assert ("edition" in d) == ("regularId" in d), f"{did}: edition and regularId must be set together"
        if "edition" not in d:
            for suffix in EDITION_SUFFIX.values():
                assert not d["name"].endswith(suffix), \
                    f"{did}: {d['name']!r} reads as a premium edition but has no edition"
            continue
        ed = d["edition"]
        assert ed in EDITION_SUFFIX, f"{did}: unknown edition {ed!r}"
        suffix = EDITION_SUFFIX[ed]
        reg = by_id.get(d["regularId"])
        assert reg is not None, f"{did}: regularId {d['regularId']!r} is not a deck in decks.json"
        assert "edition" not in reg, f"{did}: regularId {reg['id']} is itself an edition"
        assert reg["set"] == d["set"], f"{did}: regularId {reg['id']} is of set {reg['set']!r}, not {d['set']!r}"
        assert (d["regularId"], ed) not in seen, \
            f"{did}: {d['regularId']} already has a {suffix.strip()}, {seen.get((d['regularId'], ed))}"
        seen[(d["regularId"], ed)] = did
        want_id = f"{reg['id']}-{norm_slug(suffix)}"
        assert did == want_id, f"{did}: id should be {want_id}"
        assert d["name"].endswith(suffix), f"{did}: name {d['name']!r} must end with {suffix!r}"
        assert d["name"] == reg["name"] + suffix, f"{did}: name {d['name']!r} should be {reg['name'] + suffix!r}"
        for k in ("setType", "colors", "commander", "partner", "altCommanders"):
            assert d.get(k) == reg.get(k), f"{did}: {k} {d.get(k)!r} differs from {reg['id']}'s {reg.get(k)!r}"
        assert d.get("desc") != reg.get("desc"), f"{did}: desc is a copy of {reg['id']}'s"
        if ed == "game":
            for k in ("power", "powerScore", "powerBracket", "scryCheckSlug"):
                assert d.get(k) == reg.get(k), f"{did}: {k} {d.get(k)!r} differs from {reg['id']}'s {reg.get(k)!r}"
            text = (d.get("desc") or "").lower()
            assert "promo" in text and "code" in text and "singles value" in text, \
                f"{did}: desc must say the promo card and the game code are not in the singles value"


def norm_slug(text: str) -> str:
    """' Collector's Edition' -> 'collectors-edition', ' Game Edition' -> 'game-edition'."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower().replace("'", "")).strip("-")


# ---------------------------------------------------------------------------
# Gundam Card Game catalog (gundam.json)
# ---------------------------------------------------------------------------
# The Gundam phase (gundam.py) never blocks the Magic commit for a Gundam
# only problem: data in the wrong shape fails (the catalog, prices.json
# "gundam", its card files and history), while a Gundam source that could
# not be read only warns (gate_gundam_coverage) and a price far from MSRP is
# a note (test_gundam_price_vs_msrp).
GUNDAM_COLORS = ("Blue", "Green", "Red", "White", "Purple")   # Bandai's names and order
GUNDAM_DECK_CARDS = 50
GUNDAM_NUMBER_RE = re.compile(r"^[A-Z]{2}[0-9]{2}-[0-9]{3}$")
GUNDAM_PRODUCT_URL = "https://www.tcgplayer.com/product/{}"
GUNDAM_BANDAI_PAGE = "https://www.gundam-gcg.com/en/products/{}.html"
GUNDAM_BANDAI_CARD = "https://www.gundam-gcg.com/en/cards/detail.php?detailSearch={}"


def gundam_catalog() -> list:
    """gundam.json's products, [] when there is no catalog."""
    return load("gundam.json")["products"] if (ROOT / "gundam.json").exists() else []


def gundam_by_id() -> dict:
    return {p["id"]: p for p in gundam_catalog()}


def gundam_decklist(p: dict) -> list:
    return [tuple(c) for c in (p.get("decklist") or {}).get("cards") or []]


def test_gundam_schema():
    """gundam.json validates against gundam.schema.json."""
    if not (ROOT / "gundam.json").exists():
        return
    jsonschema.validate(load("gundam.json"), load("gundam.schema.json"),
                        format_checker=jsonschema.FormatChecker())


def test_gundam_catalog():
    """gundam.json: unique ids (gundam- plus the lower case code), codes and
    TCGplayer products; a kind that fits the code (ST is a deck, an Ultimate
    Deck is ST too); real release dates, newest first with the decks of a
    day before its boxes; msrpSource the product's own Bandai page, where a
    deck's MSRP or a box's packs and pack MSRP are read once Bandai publishes
    them (until then they are left out); colours in Bandai's names and
    order; a decklist of 50 copies of unique card numbers, checked on a real
    day against at least two sources, with extras only beside an Ultimate
    Deck's 50."""
    products = gundam_catalog()
    if not products:
        return
    latest = date.today() + timedelta(days=366)
    seen_ids, seen_codes, seen_pids = set(), set(), set()
    prev = None
    for p in products:
        pid, code = p["id"], p["code"]
        assert pid == f"gundam-{code.lower()}", f"{pid}: id should be gundam-{code.lower()}"
        assert pid not in seen_ids and code not in seen_codes, f"{pid}: id or code {code} twice"
        tcg = p["tcgplayer"]["productId"]
        assert tcg not in seen_pids, f"{pid}: TCGplayer product {tcg} twice"
        seen_ids.add(pid)
        seen_codes.add(code)
        seen_pids.add(tcg)
        deck = p["kind"] != "box"
        assert deck == code.startswith("ST"), f"{pid}: kind {p['kind']!r} does not fit code {code}"
        rel = date.fromisoformat(p["releaseDate"])
        assert date(2024, 1, 1) <= rel <= latest, f"{pid}: releaseDate {rel} out of range"
        key = (p["releaseDate"], 0 if deck else 1)
        assert prev is None or key[0] < prev[0] or (key[0] == prev[0] and key[1] >= prev[1]), \
            f"{pid}: not newest release first, decks before boxes of the same day"
        prev = key
        assert p.get("msrpSource") == GUNDAM_BANDAI_PAGE.format(code.lower()), \
            f"{pid}: msrpSource should be its Bandai page {GUNDAM_BANDAI_PAGE.format(code.lower())}"
        if deck:
            assert "msrp" not in p or (num(p["msrp"]) and p["msrp"] > 0), f"{pid}: msrp {p.get('msrp')!r}"
            colors = p.get("colors") or []
            assert colors == [c for c in GUNDAM_COLORS if c in colors], f"{pid}: colours {colors} not in Bandai's order"
        else:
            assert "packs" not in p or (isinstance(p["packs"], int) and p["packs"] > 0), f"{pid}: packs {p.get('packs')!r}"
            assert "packMsrp" not in p or (num(p["packMsrp"]) and p["packMsrp"] > 0), \
                f"{pid}: packMsrp {p.get('packMsrp')!r}"
        dl = p.get("decklist")
        if dl is None:
            continue
        assert deck, f"{pid}: a box has no decklist"
        cards = gundam_decklist(p)
        numbers = [n for n, _ in cards]
        assert all(GUNDAM_NUMBER_RE.match(n) for n in numbers), f"{pid}: card number format"
        assert len(numbers) == len(set(numbers)), f"{pid}: a card number listed twice"
        total = sum(q for _, q in cards)
        assert total == GUNDAM_DECK_CARDS, f"{pid}: decklist holds {total} cards, not {GUNDAM_DECK_CARDS}"
        assert "extras" not in dl or p["kind"] == "ultimate", f"{pid}: extras beside a starter deck"
        assert len(dl["sources"]) >= 2 and all(s.startswith("https://") for s in dl["sources"]), \
            f"{pid}: decklist needs at least two https sources"
        assert date(2025, 1, 1) <= date.fromisoformat(dl["checked"]) <= date.today() + timedelta(days=1), \
            f"{pid}: decklist checked {dl['checked']} out of range"


CATALOG_TESTS = (test_decks_schema, test_unique_deck_ids, test_id_slug_format,
                 test_decks_dates, test_former_ids, test_commanders, test_editions,
                 test_gundam_schema, test_gundam_catalog)


# ---------------------------------------------------------------------------
# Generated data: shape
# ---------------------------------------------------------------------------

def test_strict_json():
    """Every data file the page loads is standard JSON a browser accepts: no
    NaN, Infinity, out of range numbers or repeated keys."""
    for name in ("decks.json", "prices.json", "prices_history.json", "cards_index.json",
                 "box_index.json", "history_long.json"):
        if (ROOT / name).exists():
            load(name)


def test_prices_schema():
    """prices.json validates against prices.schema.json (the machine generated
    file most likely to drift). Its "gundam" block is test_gundam_schema's."""
    jsonschema.validate({k: v for k, v in load("prices.json").items() if k != "gundam"},
                        load("prices.schema.json"), format_checker=jsonschema.FormatChecker())


def test_prices_header():
    prices = load("prices.json")
    parse_utc(prices["updated_at"])
    if PENDING:
        return
    assert prices.get("deck_count") == len(load("decks.json")), \
        f"deck_count {prices.get('deck_count')} != {len(load('decks.json'))} decks"


def test_prices_match_decks():
    """Every deck in decks.json has a corresponding entry in each vendor map."""
    deck_ids = set(decks_by_id())
    for vendor, entries in load("prices.json")["vendors"].items():
        ids_must_match(f"vendors.{vendor}", deck_ids - set(entries), set(entries) - deck_ids)


def test_prices_shape():
    """Each vendor entry has the expected keys."""
    prices = load("prices.json")
    for vendor, entries in prices["vendors"].items():
        for did, entry in entries.items():
            assert "price" in entry, f"{vendor}/{did} missing price key"
            assert "url" in entry, f"{vendor}/{did} missing url key"
            assert "status" in entry, f"{vendor}/{did} missing status key"
            if entry["price"] is not None:
                assert num(entry["price"]), f"{vendor}/{did} non numeric price"
                assert entry["price"] > 0, f"{vendor}/{did} non-positive price {entry['price']}"


def test_vendor_listing_is_the_deck():
    """A priced listing lives on its vendor's site and names the deck.

    The TCG matcher requires the deck name inside the product name, and every
    priced TCG and CK listing over the last 90 days passed this. It catches a
    vendor map rotated onto the wrong decks, swapped vendor maps, and swapped
    deck names."""
    decks = decks_by_id()
    renamed = set()
    for vendor, entries in load("prices.json")["vendors"].items():
        host = VENDOR_HOSTS.get(vendor)
        for did, e in entries.items():
            if e.get("url") and host:
                assert on_host(e["url"], host), f"{vendor}/{did} url is not on {host}: {e['url']!r}"
            if not num(e.get("price")) or did not in decks:
                continue
            # A Collector's Edition listing names the regular deck and says
            # Collector's Edition (test_no_wrong_product_matches checks the mark).
            name = norm(regular_name(decks[did], decks))
            text = norm(f"{e.get('snippet') or ''} {e.get('url') or ''}")
            if name in text:
                continue
            # CK's matcher also accepts a CK deck name contained in ours.
            slug = (urlsplit(e.get("url") or "").path.rstrip("/").rsplit("/", 1)[-1])
            tail = norm(re.split(r"commander-decks?-", slug)[-1])
            if vendor == "cardkingdom" and tail and tail in name:
                continue
            assert PENDING, \
                f"{vendor}/{did} listing does not name '{decks[did]['name']}': {e.get('snippet') or e.get('url')}"
            renamed.add(did)
    if renamed:
        print(f"  note listings still carry old names for {sorted(renamed)[:5]} (allowed until the next scrape)")


def test_crack_shape():
    """crack map: keys are real deck ids; buy/sell numbers non-negative;
    sell never exceeds buy for the same vendor, and a vendor with no total
    (it priced under VENDOR_MIN_COVERAGE of the copies) has no sell figure
    either; counts add up; an entry with at least that share of its cards
    priced has a vendor total (the page drops a zero total silently); a
    carried entry is recent."""
    prices = load("prices.json")
    deck_ids = set(decks_by_id())
    crack = prices.get("crack", {})
    ids_must_match("crack", extra=set(crack) - deck_ids)
    for did, c in crack.items():
        for k in ("tcg", "cardkingdom", "sell_tcg", "sell_cardkingdom"):
            v = c.get(k)
            if v is not None:
                assert num(v) and v >= 0, f"crack {did}.{k} bad: {v}"
        # Sell must not exceed buy for the same vendor (economically impossible).
        if c.get("sell_cardkingdom") is not None and c.get("cardkingdom") is not None:
            assert c["sell_cardkingdom"] <= c["cardkingdom"] + 1e-6, f"crack {did}: CK sell > buy"
        if c.get("sell_tcg") is not None and c.get("tcg") is not None:
            assert c["sell_tcg"] <= c["tcg"] + 1e-6, f"crack {did}: TCG sell > buy"
        for buy, sell in (("tcg", "sell_tcg"), ("cardkingdom", "sell_cardkingdom")):
            assert not (c.get(buy) is None and c.get(sell) is not None), \
                f"crack {did}: {sell} {c.get(sell)} without a {buy} total (vendor coverage rule)"
        n, p, m = c.get("card_count"), c.get("priced"), c.get("missing")
        if all(isinstance(x, int) for x in (n, p, m)):
            assert n > 0 and p + m <= n, f"crack {did}: priced {p} + missing {m} > card_count {n}"
        # priced counts the copies of the vendor that prices more, so at
        # least that vendor covers the deck and has a total.
        if isinstance(p, int) and isinstance(n, int) and covers(p, n):
            assert crack_best(c) is not None, \
                f"crack {did}: {p} of {n} cards priced but no positive TCG or CK total"
        best = crack_best(c)
        for card in c.get("top_cards") or []:
            if best is None:
                continue  # no vendor covers the deck: chase cards without a total
            assert card.get("price", 0) <= best + 1e-6, \
                f"crack {did}: chase card {card.get('name')} ${card.get('price')} exceeds the deck total"
        check_carried(f"crack {did}", c.get("carried_from"), prices["updated_at"])


# Premium edition crack entries one vendor does not cover (no total under
# the vendor coverage rule), as a share of the edition entries. On the
# 2026-11-14 files, 10 of the 21: Card Kingdom priced 2 of the 100 surge
# foil cards of each Warhammer 40,000 Collector's Edition, 76 of Creative
# Energy's and 88 of Eldrazi Incursion's, and TCGplayer 51 to 68 of each Star
# Trek Collector's Edition (released the day before, while most of their
# surge foils had no market price yet). The four Warhammer ones lack Card
# Kingdom every day, and each new premium release can add its decks for its
# first days, so the cap leaves room for one such release; a vendor lost for
# every edition still fails it.
MAX_EDITION_ONE_VENDOR_SHARE = 0.75


def test_crack_content():
    """Crack entries carry real totals and their chase cards, not just a
    count. All but a few regular decks (MAX_CRACK_PARTIAL, or 3%) have both
    vendor totals and 90% or more of their cards priced, list 1 to 4 chase
    cards, and count 100 cards (card copies, a Commander deck); 95% of all
    entries have no card missing. Every entry met all of these on
    2026-10-08. A premium edition prints cards a vendor may not price yet
    (all surge foil, new extended art), so its entries are counted apart:
    all but a few (MAX_CRACK_PARTIAL, or 3%) have at least one vendor total,
    since a new release can lack both in its first days (the Warhammer
    40,000 ones never get Card Kingdom prices, so a short TCGplayer day
    leaves them with none), and at most MAX_EDITION_ONE_VENDOR_SHARE of them
    lack the other."""
    crack = load("prices.json").get("crack", {})
    if not crack:
        return
    decks = decks_by_id()
    regular = {did: c for did, c in crack.items() if not is_edition(decks.get(did))}
    editions = {did: c for did, c in crack.items() if is_edition(decks.get(did))}
    allowed = allowed_misses(len(regular))
    rules = (
        ("are not fully priced (TCG and CK totals, 90% of cards)", lambda c: not crack_full(c)),
        ("have no chase cards (top_cards)", lambda c: crack_full(c) and not (c.get("top_cards") or [])),
        ("do not count 100 cards", lambda c: c.get("card_count") != 100),
    )
    for what, broken in rules:
        bad = sorted(did for did, c in regular.items() if broken(c))
        assert len(bad) <= allowed, f"{len(bad)} of {len(regular)} regular crack entries {what}, e.g. {bad[:5]}"
    for what, broken in rules[1:]:
        bad = sorted(did for did, c in editions.items() if broken(c))
        assert len(bad) <= allowed, f"{len(bad)} of {len(editions)} edition crack entries {what}, e.g. {bad[:5]}"
    none = sorted(did for did, c in editions.items() if crack_best(c) is None)
    assert len(none) <= allowed_misses(len(editions)), \
        f"{len(none)} of {len(editions)} premium edition crack entries have no vendor total: {none[:6]}"
    if none:
        print(f"  note premium edition crack entries with no vendor total today: {none}")
    one = sorted(did for did, c in editions.items() if not crack_full(c))
    assert len(one) <= MAX_EDITION_ONE_VENDOR_SHARE * len(editions), \
        f"{len(one)} of {len(editions)} premium edition crack entries lack a vendor total, e.g. {one[:6]}"
    missing = sorted(did for did, c in crack.items() if c.get("missing") != 0)
    assert len(missing) <= 0.05 * len(crack), \
        f"{len(missing)} of {len(crack)} crack entries have unpriced cards, e.g. {missing[:5]}"


def buyable(vendors: dict, did: str) -> dict:
    """{vendor: price} a buyer can act on for a deck: TCG, and CK while it has
    stock (an unknown count counts as in stock, as on the page)."""
    out = {}
    t = (vendors.get("tcgplayer", {}).get(did) or {})
    if num(t.get("price")):
        out["tcgplayer"] = t["price"]
    k = (vendors.get("cardkingdom", {}).get(did) or {})
    if num(k.get("price")) and (k.get("qty") is None or k["qty"] > 0):
        out["cardkingdom"] = k["price"]
    return out


def tcg_pay(rec: dict) -> float | None:
    """The TCGplayer price a buyer can pay for a record with price and
    price_low: the lowest listing when Market sits below every listing, else
    the recorded price. scrape_prices.tcg_pay_price and the page's
    tcgBuyPrice apply the same rule."""
    p = rec.get("price")
    if not num(p):
        return None
    low = rec.get("price_low")
    return low if num(low) and low > p else p


def payable(vendors: dict, did: str) -> dict:
    """Like buyable, but TCG at tcg_pay: the prices behind individual_basis
    cheapest_payable."""
    out = buyable(vendors, did)
    if "tcgplayer" in out:
        out["tcgplayer"] = tcg_pay(vendors["tcgplayer"][did])
    return out


# Kinds a bundle component may name (scrape_prices.cheapest_payable).
COMPONENT_KINDS = {"Market", "lowest listing", "Mid", "in stock"}


def check_bundle_components(bid: str, b: dict, vendors: dict):
    """`components` names the vendor and price behind each part of
    individual_total. Each must be that vendor's live price for the deck
    while it can be bought; under individual_basis cheapest_payable a TCG
    part is the price you can pay (tcg_pay) and each part is the deck's
    cheapest payable price, under the older cheapest_buyable the cheapest
    buyable one. The total must be their sum."""
    comps = b["components"]
    assert isinstance(comps, list) and [c.get("deck_id") for c in comps] == list(b["deck_ids"]), \
        f"bundle {bid}: components do not list its decks {b['deck_ids']}"
    total = b.get("individual_total")
    basis = b.get("individual_basis")
    for c in comps:
        did, v, p = c["deck_id"], c.get("vendor"), c.get("price")
        if p is None:
            assert total is None, f"bundle {bid}: {did} has no price but individual_total is {total}"
            continue
        assert v in VENDOR_HOSTS, f"bundle {bid}: {did} priced from unknown vendor {v!r}"
        live = (vendors.get(v, {}).get(did) or {})
        want = tcg_pay(live) if (basis == "cheapest_payable" and v == "tcgplayer") else live.get("price")
        assert num(want) and abs(want - p) <= 0.011, \
            f"bundle {bid}: {did} {v} ${p} is not that vendor's live price {want}"
        opts = payable(vendors, did) if basis == "cheapest_payable" else buyable(vendors, did)
        assert v in opts, f"bundle {bid}: {did} counted at {v} ${p}, which has no stock"
        if basis in ("cheapest_payable", "cheapest_buyable"):
            assert p <= min(opts.values()) + 0.011, \
                f"bundle {bid}: {did} counted at {v} ${p}, but {min(opts, key=opts.get)} has it for ${min(opts.values())}"
        if c.get("kind") is not None:
            assert c["kind"] in COMPONENT_KINDS, f"bundle {bid}: {did} has unknown price kind {c['kind']!r}"
    if total is not None:
        parts = sum(c["price"] for c in comps)
        assert abs(parts - total) <= 0.05, \
            f"bundle {bid} individual_total {total} != its components' sum {parts:.2f}"


def test_bundles_shape():
    """bundles: deck_ids reference real decks of the bundle's set and match
    deck_count; the product is a set of Commander decks on tcgplayer.com;
    price positive; savings>0 or null; the individual total is the sum of its
    components (or, for data written before components existed, of the
    member decks' TCG prices)."""
    prices = load("prices.json")
    decks = decks_by_id()
    tcg = priced("tcgplayer")
    for bid, b in prices.get("bundles", {}).items():
        assert num(b.get("price")) and b["price"] > 0, f"bundle {bid} bad price"
        if b.get("url") is not None:
            assert on_host(b["url"], VENDOR_HOSTS["tcgplayer"]), \
                f"bundle {bid} url is not on {VENDOR_HOSTS['tcgplayer']}: {b['url']!r}"
        ids = list(b.get("deck_ids", []))
        ids_must_match(f"bundle {bid}", extra=set(ids) - set(decks))
        assert len(ids) == len(set(ids)), f"bundle {bid} lists a deck twice"
        if b.get("deck_count") is not None:
            assert b["deck_count"] == len(ids), f"bundle {bid} deck_count {b['deck_count']} != {len(ids)} deck_ids"
        if b.get("set"):
            other = sorted(d for d in ids if d in decks and decks[d]["set"] != b["set"])
            assert not other, f"bundle {bid} of {b['set']!r} lists decks of another set: {other}"
        # A case of Collector's Editions holds Collector's Edition entries
        # only, and a regular case no edition at all (SPEC_ce.md 3; a Game
        # Edition case holds copies of one deck and is not tracked).
        collector = b.get("edition") == "collector"
        assert b.get("edition") in (None, "collector"), f"bundle {bid} unknown edition {b.get('edition')!r}"
        mixed = sorted(d for d in ids if d in decks and decks[d].get("edition") != b.get("edition"))
        assert not mixed, f"bundle {bid} ({'Collector' if collector else 'regular'} edition) lists {mixed}"
        for text in (b.get("name"), b.get("snippet")):
            if text:
                assert (COLLECTOR_MARK in norm(text)) == collector, \
                    f"bundle {bid} {text!r} does not match its edition {b.get('edition')!r}"
        if b.get("name"):
            assert "commander" in norm(b["name"]), f"bundle {bid} {b['name']!r} is not a Commander deck product"
        if b.get("savings") is not None:
            assert b["savings"] > 0, f"bundle {bid} non-positive savings stored: {b['savings']}"
        # Savings arithmetic must be self consistent when a total is recorded.
        # Under cheapest_payable the bundle side is the price you can pay too.
        paid = tcg_pay(b) if b.get("individual_basis") == "cheapest_payable" else b["price"]
        if b.get("savings") is not None and b.get("individual_total") is not None:
            expected = round(b["individual_total"] - paid, 2)
            assert abs(expected - b["savings"]) <= 0.02, \
                f"bundle {bid} savings {b['savings']} != total minus price paid {expected}"
        total = b.get("individual_total")
        if b.get("components") is not None:
            check_bundle_components(bid, b, prices["vendors"])
        elif total is not None and all(d in tcg for d in ids):
            parts = sum(tcg[d] for d in ids)
            assert abs(parts - total) <= 0.05, \
                f"bundle {bid} individual_total {total} != member TCG sum {parts:.2f}"
        if total is not None:
            assert num(total) and total > 0, f"bundle {bid} bad individual_total {total}"
            # Observed 0.72 to 1.70 over 90 days.
            ratio = paid / total
            assert 0.3 <= ratio <= 3.0, f"bundle {bid} price is {ratio:.2f} times its decks"


def test_boxes_shape():
    """boxes: rows of catalog sets or BOX_ONLY_SETS; each has type/price, no
    duplicate type per set; kind fits the type and the product name names
    it; the TCG link is on tcgplayer.com; set_release (the page orders box
    sets by it) is a real date shared by the set's rows; a carried row is
    recent."""
    prices = load("prices.json")
    ids_must_match("boxes (sets)", extra=set(prices.get("boxes", {})) - box_sets())
    latest = parse_utc(prices["updated_at"]).date() + timedelta(days=366)
    for set_name, rows in prices.get("boxes", {}).items():
        seen = set()
        releases = set()
        for r in rows:
            where = f"box {set_name}/{r.get('type')}"
            assert r.get("type") in BOX_KINDS, f"box {set_name} bad type {r.get('type')}"
            assert r["type"] not in seen, f"box {set_name} duplicate type {r['type']}"
            seen.add(r["type"])
            assert num(r.get("price")) and r["price"] > 0, f"{where} bad price"
            if r.get("url") is not None:
                assert on_host(r["url"], VENDOR_HOSTS["tcgplayer"]), \
                    f"{where} url is not on {VENDOR_HOSTS['tcgplayer']}: {r['url']!r}"
            kind = r.get("kind")
            if kind is not None:
                assert kind in BOX_KINDS[r["type"]], f"{where}: kind {kind!r} does not fit the type"
                if r.get("name"):
                    assert names_kind(r["name"], kind), \
                        f"{where}: product {r['name']!r} is not a {kind} booster box"
            assert "set_release" in r, f"{where}: no set_release"
            rel = r["set_release"]
            if rel is not None:
                assert isinstance(rel, str) and _ISO_DAY.fullmatch(rel), f"{where}: set_release {rel!r}"
                assert date(1993, 8, 5) <= date.fromisoformat(rel) <= latest, f"{where}: set_release {rel} out of range"
            releases.add(rel)
            check_carried(where, r.get("carried_from"), prices["updated_at"])
        assert len(releases) <= 1, f"box {set_name}: rows disagree on set_release {sorted(map(str, releases))}"


def test_history_shape():
    """prices_history.json: dated series in date order, prices positive, best
    on every priced deck entry ({date} alone marks a day with no buyable
    price), box keys '<set>::<type>' or the archive '<set>::<type>@<kind>'
    holding one booster kind each, and only the window plus one carry in
    entry per live series."""
    p = ROOT / "prices_history.json"
    if not p.exists():
        return  # built up over time by the scraper
    history = load("prices_history.json")
    assert isinstance(history.get("decks"), dict), "history has no decks map"
    migrations = history.get("migrations", [])
    assert isinstance(migrations, list) and all(isinstance(m, str) and m for m in migrations) \
        and len(migrations) == len(set(migrations)), f"bad migrations list {migrations!r}"
    window = history.get("window_days")
    cutoff = None
    if window is not None:
        assert isinstance(window, int) and not isinstance(window, bool) and window > 0, f"bad window_days {window!r}"
        last = [s[-1]["date"] for s in history["decks"].values() if s]
        ref = (parse_utc(history["updated_at"]).date() if history.get("updated_at")
               else date.fromisoformat(max(last)) if last else None)
        # One day of slack for a run that crosses midnight UTC.
        cutoff = (ref - timedelta(days=window + 1)).isoformat() if ref else None

    def dated(where, series):
        assert isinstance(series, list), f"{where}: not a list"
        prev_date = None
        for entry in series:
            assert isinstance(entry, dict) and isinstance(entry.get("date"), str) \
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry["date"]), f"{where}: bad entry {entry!r}"
            date.fromisoformat(entry["date"])
            assert prev_date is None or entry["date"] > prev_date, \
                f"{where}: dates not strictly increasing ({prev_date} -> {entry['date']})"
            prev_date = entry["date"]

    def window_ok(where, series, carry_in):
        if cutoff is None:
            return
        old = sum(1 for e in series if e["date"] < cutoff)
        assert old <= (1 if carry_in else 0), \
            f"{where}: {old} entries older than the {window} day window"

    deck_ids = set(decks_by_id())
    ids_must_match("history", extra=set(history["decks"]) - deck_ids)
    for did, series in history["decks"].items():
        dated(f"history {did}", series)
        window_ok(f"history {did}", series, carry_in=True)
        for entry in series:
            for k, v in entry.items():
                if k in ("tcg", "ck", "best"):
                    assert num(v) and v > 0, f"history {did} {entry['date']}: bad {k} {v!r}"
                elif k != "date":
                    # Room for optional per day extras (stock counts and the
                    # like); vendor prices must use the keys above.
                    assert v is None or isinstance(v, bool) or num(v), \
                        f"history {did} {entry['date']}: unexpected value {k}={v!r}"
            if "tcg" in entry or "ck" in entry:
                assert "best" in entry, f"history {did} {entry['date']}: priced entry without best"
    boxes = history.get("boxes") or {}
    stale = set()
    for key, series in boxes.items():
        set_name, box_type, archived = box_key_parts(key)
        assert set_name and box_type in BOX_KINDS, f"bad box history key: {key}"
        if set_name not in box_sets():
            stale.add(set_name)
        dated(f"box history {key}", series)
        window_ok(f"box history {key}", series, carry_in=archived is None)
        kinds = set()
        for entry in series:
            assert num(entry.get("price")) and entry["price"] > 0, f"box history {key} {entry['date']}: bad price"
            if "kind" in entry:
                assert entry["kind"] in BOX_KINDS[box_type], f"box history {key}: kind {entry['kind']!r}"
                kinds.add(entry["kind"])
        # The scraper keeps one product per series, so a chart never joins
        # two booster kinds; other kinds wait under '@<kind>'.
        assert len(kinds) <= 1, f"box history {key} mixes kinds {sorted(kinds)}"
        if archived is not None:
            assert archived in BOX_KINDS[box_type] and kinds <= {archived}, \
                f"box history {key} holds kinds {sorted(kinds)}"
            live = boxes.get(f"{set_name}::{box_type}") or []
            assert not (live and live[-1].get("kind") == archived), \
                f"box history {key} archives the kind its live series shows"
    ids_must_match("box history (sets)", extra=stale)


def test_history_matches_prices():
    """History was written by the run that wrote prices.json, and the
    history's price in force is the live one: a deck's last entry holds the
    live TCG Market price, and the live CK price while in stock (no CK when
    sold out); a box's live series ends at the live price and kind. A value
    written only into history would otherwise be committed, and then block
    every later run through the day over day check.

    Freshness compares the two files' updated_at (the scraper writes both in
    one run, minutes apart), not the newest entry date: an entry is added
    only when a price changes, so a run where no deck price moved (TCGCSV
    serving the same snapshot again) leaves the newest entry days old."""
    if not (ROOT / "prices_history.json").exists():
        return
    prices, history = load("prices.json"), load("prices_history.json")
    series = {d: s for d, s in history.get("decks", {}).items() if s}
    run_at = parse_utc(prices["updated_at"])
    if history.get("updated_at"):
        h_at = parse_utc(history["updated_at"])
        assert abs(h_at - run_at) <= MAX_HISTORY_LAG, \
            f"prices_history.json updated_at {history['updated_at']} is not from the run that wrote " \
            f"prices.json ({prices['updated_at']})"
    newest = max((s[-1]["date"] for s in series.values()), default=None)
    assert newest is None or date.fromisoformat(newest) <= (run_at + MAX_HISTORY_LAG).date(), \
        f"history has entries dated {newest}, after prices.json updated_at {prices['updated_at']}"
    tcg = prices["vendors"].get("tcgplayer", {})
    ck = prices["vendors"].get("cardkingdom", {})
    wrong = []
    for did, s in series.items():
        last = s[-1]
        t = tcg.get(did) or {}
        if num(t.get("price")) and (t.get("price_source") or "Market") == "Market":
            if not (num(last.get("tcg")) and abs(last["tcg"] - t["price"]) < 0.011):
                wrong.append(f"{did} tcg {last.get('tcg')} != live {t['price']}")
        elif t.get("price") is None and t.get("status") in TCG_NO_PRICE_STATUSES and "tcg" in last:
            wrong.append(f"{did} tcg {last['tcg']} still in force with no TCG price")
        k = ck.get(did) or {}
        if num(k.get("price")) and (k.get("qty") is None or k["qty"] > 0):
            if not (num(last.get("ck")) and abs(last["ck"] - k["price"]) < 0.011):
                wrong.append(f"{did} ck {last.get('ck')} != live {k['price']}")
        elif (num(k.get("price")) or k.get("status") in ("no-match", "out-of-stock")) and "ck" in last:
            wrong.append(f"{did} ck {last['ck']} in force while Card Kingdom has none in stock")
    boxes = history.get("boxes") or {}
    for set_name, rows in prices.get("boxes", {}).items():
        for r in rows:
            # A carried row was not observed this run, and a Low or Mid
            # fallback is not recorded: the box series is TCGplayer Market.
            if r.get("carried_from") or (r.get("price_source") or "Market") != "Market" or not num(r.get("price")):
                continue
            key = f"{set_name}::{r.get('type')}"
            last = (boxes.get(key) or [{}])[-1]
            if not (num(last.get("price")) and abs(last["price"] - r["price"]) < 0.011):
                wrong.append(f"box {key} {last.get('price')} != live {r['price']}")
            elif r.get("kind") and last.get("kind") not in (None, r["kind"]):
                wrong.append(f"box {key} series is {last.get('kind')}, the row is {r['kind']}")
    assert not wrong, f"{len(wrong)} history values differ from prices.json: " + "; ".join(wrong[:5])


def test_crack_top_cards():
    """top_cards (chase card breakdown, F1): list of {name, price}, prices
    positive and sorted descending, capped at a small N."""
    prices = load("prices.json")
    for did, c in prices.get("crack", {}).items():
        tc = c.get("top_cards")
        if tc is None:
            continue
        assert isinstance(tc, list), f"crack {did}.top_cards not a list"
        assert len(tc) <= 4, f"crack {did}.top_cards too long: {len(tc)}"
        prev = None
        for card in tc:
            assert isinstance(card.get("name"), str) and card["name"], f"crack {did} top card missing name"
            p = card.get("price")
            assert num(p) and p > 0, f"crack {did} top card bad price {p}"
            if prev is not None:
                assert p <= prev + 1e-6, f"crack {did} top_cards not sorted desc"
            prev = p


SCRYFALL_ID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


def test_crack_face():
    """crack[deck].face, the art on the deck's tile (scrape_prices.deck_face):
    optional; when present a Scryfall id and, when MTGJSON names one, the
    artist the page credits beside the art crop."""
    for did, c in load("prices.json").get("crack", {}).items():
        f = c.get("face")
        if f is None:
            continue
        assert isinstance(f, dict) and set(f) <= {"img", "artist"}, f"crack {did}.face bad shape: {f}"
        assert isinstance(f.get("img"), str) and SCRYFALL_ID_RE.match(f["img"]), f"crack {did}.face.img not a Scryfall id"
        if "artist" in f:
            assert isinstance(f["artist"], str) and 0 < len(f["artist"]) <= 120, f"crack {did}.face.artist bad: {f['artist']!r}"


def test_scraper_deck_face_rule():
    """deck_face: the card named like decks.json commander wins, looked for
    among the display commanders, then the commanders, then the main board
    (a two faced card matches on its front face); else the first display
    commander, else the first commander; no Scryfall id, no face."""
    f = _scraper_functions("deck_face", "norm")
    space = f["deck_face"].__globals__
    space["re"] = re
    space["_UUID_RE"] = SCRYFALL_ID_RE
    face = f["deck_face"]
    ids = ["%08d-0000-0000-0000-%012d" % (i, i) for i in range(5)]

    def card(name, i, artist="A. Artist"):
        return {"name": name, "artist": artist, "identifiers": {"scryfallId": ids[i]}}

    body = {"displayCommander": [card("Other", 0)], "commander": [card("Leader", 1), card("Other", 2)],
            "mainBoard": [card("Hidden Lead", 3)]}
    assert face({"commander": "Leader"}, body) == {"img": ids[1], "artist": "A. Artist"}
    assert face({"commander": "Other"}, body)["img"] == ids[0], "the display commander printing comes first"
    assert face({"commander": "Hidden Lead"}, body)["img"] == ids[3]
    assert face({"commander": "Nobody"}, body)["img"] == ids[0]
    assert face({"commander": "Nobody"}, {"commander": [card("Leader", 1)]})["img"] == ids[1]
    assert face({"commander": "Front"}, {"commander": [card("Front // Back", 4, "  ")]}) == {"img": ids[4]}
    assert face({"commander": "X"}, {"commander": [{"name": "X", "identifiers": {}}]}) is None
    assert face({"commander": "X"}, {}) is None


def test_boxes_ev():
    """box EV (F3): when present, a positive estimate under the published
    box_ev_basis rules, backed by real card prices for at least min_coverage
    of its value, over a real pack count (pinned where MTGJSON confirmed it)."""
    prices = load("prices.json")
    rows = [(s, r) for s, rs in prices.get("boxes", {}).items() for r in rs]
    with_ev = [(s, r) for s, r in rows if r.get("ev") is not None]
    if not with_ev:
        return
    basis = prices.get("box_ev_basis")
    assert isinstance(basis, dict), "box EV values without box_ev_basis (the rule the page states)"
    min_cov = basis.get("min_coverage")
    assert num(min_cov) and 0 < min_cov <= 1, f"box_ev_basis min_coverage {min_cov!r}"
    assert num(basis.get("bulk_threshold")) and basis["bulk_threshold"] >= 0, \
        f"box_ev_basis bulk_threshold {basis.get('bulk_threshold')!r}"
    for set_name, r in with_ev:
        where = f"box {set_name}/{r.get('type')}"
        assert num(r["ev"]) and r["ev"] > 0, f"{where} bad ev {r['ev']}"
        cov = r.get("ev_coverage")
        if "ev_coverage" in r or "packs" in r or "kind" in r:
            # Rows written by the box EV rules of 2026-10 carry all three.
            assert num(cov) and min_cov - 1e-9 <= cov <= 1, \
                f"{where}: EV published at coverage {cov!r}, under the {min_cov} minimum"
            packs = r.get("packs")
            assert isinstance(packs, int) and not isinstance(packs, bool), f"{where}: EV without a pack count"
            kind = r.get("kind") or r["type"]
            lo, hi = PACKS_RANGE.get(kind, (1, 36))
            assert lo <= packs <= hi, f"{where}: {packs} packs is outside {lo} to {hi} for a {kind} box"
    for (set_name, box_type), packs in PINNED_PACKS.items():
        for r in prices.get("boxes", {}).get(set_name, []):
            if r.get("type") == box_type and r.get("packs") is not None:
                assert r["packs"] == packs, \
                    f"box {set_name}/{box_type}: {r['packs']} packs, MTGJSON says {packs}"


def test_cards_index():
    """cards_index.json (F2 reverse staple finder): if present, maps card name
    keys to {name, decks:[real deck ids]}, and agrees with the crack chase
    cards it was built from."""
    p = ROOT / "cards_index.json"
    if not p.exists():
        return  # produced alongside prices.json by the scraper
    idx = load("cards_index.json")
    cards = idx.get("cards")
    assert isinstance(cards, dict) and cards, "cards_index has no cards map"
    deck_ids = set(decks_by_id())
    unknown = set()
    by_name = {}
    for key, entry in cards.items():
        assert isinstance(entry.get("name"), str) and entry["name"], f"card {key!r} missing name"
        decks = entry.get("decks")
        assert isinstance(decks, list) and decks, f"card {key!r} has no decks"
        unknown |= set(decks) - deck_ids
        assert len(decks) == len(set(decks)), f"card {key!r} has duplicate deck ids"
        by_name.setdefault(entry["name"], set()).update(decks)
    ids_must_match("cards_index", extra=unknown)
    # Every chase card is a non basic card of its deck, so the index must list
    # that deck for it. A shifted index fails this.
    chase = [(did, t["name"]) for did, c in load("prices.json").get("crack", {}).items()
             for t in c.get("top_cards") or []]
    wrong = [(did, n) for did, n in chase if did not in by_name.get(n, ())]
    assert len(wrong) <= 0.05 * max(1, len(chase)), \
        f"{len(wrong)} of {len(chase)} chase cards are not indexed under their deck, e.g. {wrong[:3]}"


CARD_NAME_RE = re.compile(r"^[a-z0-9-]+\.json$")
CARD_UUID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
CARD_FINISHES = ("nonfoil", "foil", "etched")
CARD_KINDS = {"play", "draft", "set", "collector", "jumpstart", "booster"}
DECK_FILE_KEYS = ["schema", "deck_id", "name", "source", "updated_at", "totals", "fetched", "cards", "prices"]
BOX_FILE_KEYS = ["schema", "set", "code", "updated_at", "kinds", "fetched", "cards", "prices"]


def _file_keys(rel: str, doc: dict, keys: list):
    """A card file's header keys in order. `outliers` (the TCGplayer prices
    the outlier guard left out) may follow `fetched`, only when non empty."""
    want = list(keys)
    if "outliers" in doc:
        want.insert(want.index("fetched") + 1, "outliers")
        assert isinstance(doc["outliers"], list) and doc["outliers"], f"{rel}: outliers is empty or not a list"
    assert list(doc) == want, f"{rel}: keys {list(doc)}"


def _flags(c: dict, where: str, allowed: tuple):
    """The optional flags of a card (deck rows: new and gc; box cards: gc)
    are written only when true, after keywords and before tcg_id."""
    keys = list(c)
    for flag in ("new", "gc"):
        if flag not in c:
            continue
        assert flag in allowed, f"{where}: unexpected key {flag}"
        assert c[flag] is True, f"{where}: {flag} is {c[flag]!r}, written only when true"
        i = keys.index(flag)
        assert "keywords" not in keys or keys.index("keywords") < i, f"{where}: {flag} before keywords"
        assert "tcg_id" not in keys or i < keys.index("tcg_id"), f"{where}: {flag} after tcg_id"


def clearly_outlier(tcg, ck) -> bool:
    """A TCGplayer price `tcg` the guard must have left out against Card
    Kingdom's `ck` in the same finish, whatever rounding to cents hid."""
    return num(tcg) and num(ck) and tcg >= OUTLIER_FLOOR + OUTLIER_SLACK \
        and tcg > OUTLIER_RATIO * (ck + OUTLIER_SLACK) + OUTLIER_SLACK


def clearly_not_outlier(tcg, ck) -> bool:
    """A TCGplayer price the guard could not have left out (the opposite
    test, with the same rounding allowance)."""
    return not (num(tcg) and num(ck) and ck >= 0) or tcg < OUTLIER_FLOOR - OUTLIER_SLACK \
        or tcg < OUTLIER_RATIO * (ck - OUTLIER_SLACK) - OUTLIER_SLACK


def _box_finish_prices() -> dict:
    """{(uuid, finish): (tcg, ck, updated_at)} over every box card file: the
    TCGplayer and Card Kingdom retail of one printing in one finish, both
    read in exactly that finish (scrape_prices.finish_prices)."""
    out = {}
    folder = ROOT / "cards" / "boxes"
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        doc = _load(f)
        for c, p in zip(doc.get("cards") or [], doc.get("prices") or []):
            fins = [x for x in CARD_FINISHES if any(x in o for o in (c.get("odds") or {}).values())]
            for x, pair in zip(fins, p):
                if isinstance(pair, list) and len(pair) == 2:
                    out[(c.get("uuid"), x)] = (pair[0], pair[1], doc.get("updated_at"))
    return out


def _card_file(rel: str) -> dict:
    """One card file (cards/decks or cards/boxes), strict JSON, with its two
    parallel lists checked to line up: prices[i] belongs to cards[i]."""
    f = ROOT / rel
    assert f.is_file() and not f.is_symlink(), f"{rel} is missing"
    doc = _load(f)
    assert isinstance(doc, dict) and doc.get("schema") == 1, f"{rel}: not a schema 1 card file"
    assert isinstance(doc.get("cards"), list) and isinstance(doc.get("prices"), list) \
        and len(doc["cards"]) == len(doc["prices"]), f"{rel}: cards and prices differ in length"
    return doc


def _card_shared(c, where: str):
    assert isinstance(c, dict), f"{where}: not an object"
    assert isinstance(c.get("uuid"), str) and CARD_UUID_RE.match(c["uuid"]), f"{where}: uuid"
    for k in ("name", "type", "mana", "text", "rarity", "set", "num"):
        assert isinstance(c.get(k), str), f"{where}: {k}"
    assert c["name"], f"{where}: empty name"
    assert c.get("img") is None or (isinstance(c["img"], str) and CARD_UUID_RE.match(c["img"])), \
        f"{where}: img is not a Scryfall id"
    assert c.get("tcg_id") is None or (isinstance(c["tcg_id"], str) and c["tcg_id"].isdigit()), \
        f"{where}: tcg_id is not digits"
    assert c.get("colors") == [x for x in "WUBRG" if x in (c.get("colors") or [])], f"{where}: colors"
    assert num(c.get("mv")), f"{where}: mv"
    assert c.get("back", True) is True, f"{where}: back"
    faces = c.get("faces")
    assert faces is None or (isinstance(faces, list) and len(faces) >= 2 and all(
        isinstance(x, dict) and all(isinstance(x.get(k), str) for k in ("name", "type", "mana", "text"))
        for x in faces)), f"{where}: faces"
    assert isinstance(c.get("keywords"), list), f"{where}: keywords"


def _price_pair(p, where: str):
    assert isinstance(p, list) and len(p) == 2, f"{where}: price line {p!r}"
    for v in p:
        assert v is None or (num(v) and 0 < v < 100000 and round(v, 2) == v), f"{where}: price {v!r}"


def _deck_outliers(rel: str, doc: dict, cr: dict, box_prices: dict):
    """The outlier guard in a deck card list. A row's Card Kingdom price can
    be in another finish than its TCGplayer price (Card Kingdom does not
    sell that finish), so the rule is checked only where the finish is known:
    each `outliers` record ({i, tcg, ck}, the prices the guard compared) is
    an outlier and its row has no TCGplayer price; and a row whose printing
    and finish a box card list of the same run also prices (both prices read
    in that very finish) carries the box list's TCGplayer price and is not
    an outlier against the box list's Card Kingdom price. No chase card
    shows a price that was left out."""
    rows, prices = doc["cards"], doc["prices"]
    seen = []
    for o in doc.get("outliers") or []:
        where = f"{rel} outlier {o!r}"
        assert isinstance(o, dict) and list(o) == ["i", "tcg", "ck"], f"{where}: keys"
        i = o["i"]
        assert isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(rows), f"{where}: no such row"
        assert not seen or i > seen[-1], f"{where}: rows not in order or listed twice"
        seen.append(i)
        assert num(o["tcg"]) and num(o["ck"]) and not clearly_not_outlier(o["tcg"], o["ck"]), \
            f"{where}: ${o['tcg']} against ${o['ck']} is not over {OUTLIER_RATIO:g} times and at least ${OUTLIER_FLOOR:.2f}"
        assert prices[i][0] is None, f"{where}: row {i} still has the TCGplayer price {prices[i][0]}"
        for t in cr.get("top_cards") or []:
            assert not (t.get("name") == rows[i]["name"] and abs(t.get("price", 0) - o["tcg"]) < 0.006), \
                f"{where}: chase card {t['name']} shows the price left out"
    for i, (r, p) in enumerate(zip(rows, prices)):
        b = box_prices.get((r["uuid"], r["finish"]))
        if not b or b[2] != doc["updated_at"]:
            continue
        where = f"{rel} row {i} ({r['name']}, {r['finish']})"
        assert p[0] == b[0], f"{where}: TCGplayer {p[0]} but a box card list of the same run says {b[0]}"
        assert not clearly_outlier(p[0], b[1]), \
            f"{where}: TCGplayer ${p[0]} is over {OUTLIER_RATIO:g} times Card Kingdom's ${b[1]}, an outlier left in"


def _deck_profile(rel: str, doc: dict, cr: dict, updated_at: str, old_format: bool = False):
    """crack[deck].profile (new cards and Game Changers) from the deck's own
    card list: `new` is the qty of the rows marked new, `new_share` the
    share of the crack TCGplayer total those rows carry (2 decimals, null
    without a total), `gc` the sorted names of the rows marked gc. Every
    deck whose list this run wrote has one, unless `old_format` (no crack
    entry has a profile yet, see written_before_field)."""
    prof = cr.get("profile")
    if prof is None:
        assert old_format or cr.get("carried_from") or doc["updated_at"] != updated_at, \
            f"{rel}: written by this run but its crack entry has no profile"
        return
    assert isinstance(prof, dict) and list(prof) == ["new", "new_share", "gc"], f"{rel}: profile keys {prof!r}"
    rows, prices = doc["cards"], doc["prices"]
    new = sum(r["qty"] for r in rows if r.get("new"))
    assert prof["new"] == new, f"{rel}: profile.new {prof['new']}, the new rows hold {new} copies"
    gc = sorted({r["name"] for r in rows if r.get("gc")})
    assert prof["gc"] == gc, f"{rel}: profile.gc {prof['gc']}, the rows marked gc are {gc}"
    total = cr.get("tcg")
    if not total:
        assert prof["new_share"] is None, f"{rel}: new_share {prof['new_share']} without a TCGplayer total"
    else:
        share = sum((p[0] or 0) * r["qty"] for r, p in zip(rows, prices) if r.get("new")) / total
        assert num(prof["new_share"]) and 0 <= prof["new_share"] <= 1 and abs(prof["new_share"] - share) <= 0.0051, \
            f"{rel}: new_share {prof['new_share']}, the new rows carry {share:.4f} of ${total}"


def test_card_files_decks():
    """Deck card lists (cards/decks/<deck id>.json): every crack entry points
    at its file, the file lines up (one price line per card) and adds up to
    the crack value: card count, both vendor totals, missing cards. The
    outlier guard holds where the finish of both prices is known (see
    _deck_outliers), and the crack profile counts the file's new cards and
    Game Changers. The list is the deck's own: it holds the deck's commander
    and alternate commanders from decks.json (a list priced off another
    deck of the same set does not). A Collector's Edition list comes from a
    Collector's Edition decklist and every row is in a foil finish, since
    the deck holds every card in surge or ripple foil (a nonfoil row means
    a nonfoil price, see scrape_prices.finish_order); a regular deck's list
    never comes from a Collector's Edition decklist."""
    prices = load("prices.json")
    crack = prices.get("crack", {})
    folder = ROOT / "cards" / "decks"
    on_disk = {f.name for f in folder.iterdir()} if folder.is_dir() else set()
    pointed = set()
    box_prices = _box_finish_prices()
    old_profiles = written_before_field("crack profile", any("profile" in c for c in crack.values()))
    decks = decks_by_id()
    for did, cr in crack.items():
        rel = cr.get("cards_file")
        if rel is None:
            continue
        assert rel == f"cards/decks/{did}.json", f"crack {did}: cards_file {rel!r}"
        pointed.add(rel.rsplit("/", 1)[1])
        doc = _card_file(rel)
        _file_keys(rel, doc, DECK_FILE_KEYS)
        assert doc["deck_id"] == did, f"{rel}: deck_id {doc['deck_id']!r}"
        deck = decks.get(did) or {}
        # Card names as the page and decks.json give them: a two faced
        # card's full name and its front face's.
        names = {r.get("name") for r in doc["cards"]} | {str(r.get("name")).split(" // ")[0] for r in doc["cards"]}
        wanted = [deck.get("commander")] + list(deck.get("altCommanders") or [])
        absent = [c for c in wanted if c and c not in names]
        assert not absent, f"{rel}: lacks the deck's commanders {absent} (source {doc.get('source')!r})"
        ce_source = COLLECTOR_MARK in norm(str(doc.get("source") or ""))
        if is_collector(deck):
            assert ce_source, f"{rel}: a Collector's Edition priced off {doc.get('source')!r}, not its own decklist"
            nonfoil = [r.get("name") for r in doc["cards"] if r.get("finish") == "nonfoil"]
            assert not nonfoil, f"{rel}: {len(nonfoil)} nonfoil rows in an all foil deck, e.g. {nonfoil[:3]}"
        else:
            assert not ce_source, f"{rel}: priced off the Collector's Edition decklist {doc.get('source')!r}"
        if not cr.get("carried_from"):
            assert doc["updated_at"] == prices["updated_at"], f"{rel}: written by another run"
        boards = [r.get("board") for r in doc["cards"]]
        assert set(boards) <= {"commander", "main"} and boards == sorted(boards, key=lambda b: b != "commander"), \
            f"{rel}: boards out of order"
        qty = tcg = ck = 0
        missing = tcg_n = ck_n = 0
        for i, (r, p) in enumerate(zip(doc["cards"], doc["prices"])):
            where = f"{rel} row {i}"
            _card_shared(r, where)
            _price_pair(p, where)
            _flags(r, where, ("new", "gc"))
            assert r.get("finish") in CARD_FINISHES, f"{where}: finish"
            assert isinstance(r.get("qty"), int) and r["qty"] > 0, f"{where}: qty"
            qty += r["qty"]
            tcg += r["qty"] * (p[0] or 0)
            ck += r["qty"] * (p[1] or 0)
            missing += r["qty"] if p[0] is None and p[1] is None else 0
            tcg_n += r["qty"] if p[0] is not None else 0
            ck_n += r["qty"] if p[1] is not None else 0
        t = doc["totals"]
        assert qty == t["cards"] == cr["card_count"], f"{rel}: {qty} cards, totals {t['cards']}, crack {cr['card_count']}"
        assert missing == t["missing"] == cr["missing"], f"{rel}: missing {missing}, crack {cr['missing']}"
        for key, total, n in (("tcg", tcg, tcg_n), ("cardkingdom", ck, ck_n)):
            assert t[key] == cr.get(key), f"{rel}: totals {key} {t[key]} is not the crack entry's {cr.get(key)}"
            if cr.get(key) is not None:
                assert abs(total - cr[key]) < 0.01, \
                    f"{rel}: {key} rows add up to {total:.2f}, crack says {cr[key]}"
            # The vendor coverage rule: a total exactly when the vendor prices
            # VENDOR_MIN_COVERAGE of the copies (not checked on a carried
            # entry, which an older run may have written).
            if not cr.get("carried_from"):
                free = free_basics(doc["cards"], doc["prices"], 0 if key == "tcg" else 1)
                assert (cr.get(key) is not None) == covers(n + free, qty), \
                    (f"{rel}: {key} prices {n} of {qty} copies ({free} unpriced nonfoil basic lands "
                     f"count as priced) but the crack total is {cr.get(key)} "
                     f"(a total only at {VENDOR_MIN_COVERAGE:.0%} or more)")
        _deck_outliers(rel, doc, cr, box_prices)
        _deck_profile(rel, doc, cr, prices["updated_at"], old_profiles)
    stray = sorted(n for n in on_disk - pointed if not PENDING)
    assert not stray, f"deck card files nothing points at: {stray}"
    assert all(CARD_NAME_RE.match(n) for n in on_disk), f"odd names in cards/decks: {sorted(on_disk)}"


def test_card_files_boxes():
    """Box card lists (cards/boxes/<set code>.json): every pointer names a
    file and a kind in it; the price lines line up with the finishes that
    have odds; odds are probabilities; per kind the expected copies add up to
    the pack size, and the cards worth $1 or more rebuild the published EV.
    Both prices of a price pair are in the same finish, so no pair holds a
    TCGplayer outlier, and each `outliers` record is one whose card lost its
    TCGplayer price."""
    prices = load("prices.json")
    folder = ROOT / "cards" / "boxes"
    on_disk = {f.name for f in folder.iterdir()} if folder.is_dir() else set()
    bulk = (prices.get("box_ev_basis") or {}).get("bulk_threshold", 1.0)
    pointed = {}
    for set_name, rows in prices.get("boxes", {}).items():
        for r in rows:
            if "cards_file" not in r and "cards_kind" not in r:
                continue
            rel, kind = r.get("cards_file"), r.get("cards_kind")
            assert isinstance(rel, str) and re.fullmatch(r"cards/boxes/[a-z0-9-]+\.json", rel), \
                f"box {set_name}/{r.get('type')}: cards_file {rel!r}"
            assert kind in CARD_KINDS, f"box {set_name}/{r.get('type')}: cards_kind {kind!r}"
            pointed.setdefault(rel, []).append((set_name, kind, r))
    for rel, users in pointed.items():
        doc = _card_file(rel)
        _file_keys(rel, doc, BOX_FILE_KEYS)
        assert {u[0] for u in users} == {doc["set"]}, f"{rel}: set {doc['set']!r} vs rows of {sorted({u[0] for u in users})}"
        kinds = doc["kinds"]
        uuids = set()
        price = {}
        ck_of = {}
        for i, (c, p) in enumerate(zip(doc["cards"], doc["prices"])):
            where = f"{rel} card {i}"
            _card_shared(c, where)
            _flags(c, where, ("gc",))
            assert c["uuid"] not in uuids, f"{where}: uuid twice"
            uuids.add(c["uuid"])
            odds = c.get("odds")
            assert isinstance(odds, dict) and odds and set(odds) <= set(kinds), f"{where}: odds kinds"
            fins = [f for f in CARD_FINISHES if any(f in o for o in odds.values())]
            assert isinstance(p, list) and len(p) == len(fins), f"{where}: {len(p)} price pairs for finishes {fins}"
            for f, pair in zip(fins, p):
                _price_pair(pair, where)
                price[(c["uuid"], f)] = pair[0]
                # Both prices are in this finish, so the guard always applies.
                assert not clearly_outlier(pair[0], pair[1]), \
                    f"{where} {f}: TCGplayer ${pair[0]} is over {OUTLIER_RATIO:g} times Card Kingdom's ${pair[1]}, an outlier left in"
                ck_of[(c["uuid"], f)] = pair[1]
            for o in odds.values():
                for f, v in o.items():
                    assert f in CARD_FINISHES and num(v.get("pack")) and num(v.get("copies")), f"{where}: odds {o}"
                    assert 0 < v["pack"] <= 1 and v["pack"] <= v["copies"] * (1 + 1e-5), f"{where}: odds {v}"
        seen = set()
        for o in doc.get("outliers") or []:
            where = f"{rel} outlier {o!r}"
            assert isinstance(o, dict) and list(o) == ["uuid", "finish", "tcg", "ck"], f"{where}: keys"
            key = (o["uuid"], o["finish"])
            assert key in price, f"{where}: no such card and finish in the file"
            assert key not in seen, f"{where}: listed twice"
            seen.add(key)
            assert price[key] is None, f"{where}: the card still has the TCGplayer price {price[key]}"
            assert num(o["tcg"]) and num(o["ck"]) and not clearly_not_outlier(o["tcg"], o["ck"]), \
                f"{where}: ${o['tcg']} against ${o['ck']} is not over {OUTLIER_RATIO:g} times and at least ${OUTLIER_FLOOR:.2f}"
            assert ck_of[key] is not None and abs(ck_of[key] - o["ck"]) < 0.006, \
                f"{where}: Card Kingdom ${o['ck']} compared, the file lists {ck_of[key]} in that finish"
        for set_name, kind, r in users:
            k = kinds.get(kind)
            where = f"{rel} kind {kind}"
            assert isinstance(k, dict), f"{where}: not in the file"
            entries = [(c["uuid"], f, v) for c in doc["cards"] for f, v in (c["odds"].get(kind) or {}).items()]
            if k.get("unresolved") == 0:
                total = sum(v["copies"] for _, _, v in entries)
                assert abs(total - k["pack_size"]) <= 1e-5 * k["pack_size"], \
                    f"{where}: copies add up to {total}, pack size {k['pack_size']}"
            if not r.get("carried_from") and r.get("ev") is not None and k.get("packs"):
                assert k["ev"] == r["ev"], f"{where}: ev {k['ev']} vs prices.json {r['ev']}"
                ev = k["packs"] * sum(v["copies"] * price[(u, f)] for u, f, v in entries
                                      if price[(u, f)] is not None and price[(u, f)] >= bulk)
                assert abs(ev - r["ev"]) <= 0.005 * r["ev"], f"{where}: cards rebuild an EV of {ev:.2f}, published {r['ev']}"
    names = {rel.rsplit("/", 1)[1] for rel in pointed}
    assert PENDING or on_disk == names, f"box card files nothing points at: {sorted(on_disk - names)}"
    assert all(CARD_NAME_RE.match(n) for n in on_disk), f"odd names in cards/boxes: {sorted(on_disk)}"


def spread_step(p90) -> int:
    """The rounding step of a row spread (scrape_prices.row_spread): $1 while
    p90 is under $150, $5 under $1,500, else $10."""
    return 1 if p90 < 150 else 5 if p90 < 1500 else 10


def rounded_spread(full: dict) -> dict:
    """A box row's spread from its box file's (scrape_prices.row_spread)."""
    step = spread_step(full["p90"])
    out = {p: int(math.floor(full[p] / step + 0.5) * step) for p in ("p10", "p50", "p90")}
    out["boxes"] = full["boxes"]
    return out


def test_box_spread():
    """Box EV spread (10,000 simulated boxes per box type). A box file's
    kinds[kind].spread has its keys in order, ordered quantiles, a 20 bin
    histogram that counts every box, and a mean within SPREAD_MEAN_BIAS
    plus SPREAD_MEAN_SE standard errors of the kind's EV. A prices.json
    row's spread (keys p10, p50, p90, boxes)
    sits on a row with an EV and a pack count, is ordered and rounded by the
    step rule, and equals its box file's spread rounded the same way. A row
    with an EV but no spread is fine (the run skips the spread when its time
    budget runs short)."""
    prices = load("prices.json")
    bulk = (prices.get("box_ev_basis") or {}).get("bulk_threshold", 1.0)
    files = {}
    for set_name, rows in prices.get("boxes", {}).items():
        for r in rows:
            where = f"box {set_name}/{r.get('type')}"
            sp = r.get("spread")
            full = None
            rel, kind = r.get("cards_file"), r.get("cards_kind")
            if isinstance(rel, str) and (ROOT / rel).is_file():
                if rel not in files:
                    files[rel] = _load(ROOT / rel)
                    for kname, k in (files[rel].get("kinds") or {}).items():
                        if "spread" in k:
                            _check_file_spread(f"{rel} kind {kname}", k,
                                               _spread_rel_se(files[rel], kname, k, bulk))
                full = ((files[rel].get("kinds") or {}).get(kind) or {}).get("spread")
            if sp is None:
                continue
            assert isinstance(sp, dict) and list(sp) == SPREAD_ROW_KEYS, f"{where}: spread keys {sp!r}"
            assert all(isinstance(sp[k], int) and not isinstance(sp[k], bool) for k in SPREAD_ROW_KEYS), \
                f"{where}: spread values must be whole numbers: {sp}"
            assert 0 <= sp["p10"] <= sp["p50"] <= sp["p90"] and sp["boxes"] >= 1, f"{where}: spread out of order {sp}"
            assert num(r.get("ev")) and r.get("packs"), f"{where}: a spread without an EV and a pack count"
            # The step follows the unrounded p90, which can round up across a
            # step boundary ($149.60 rounds to $150 at a step of $1).
            steps = {spread_step(sp["p90"])} | ({1} if sp["p90"] == 150 else {5} if sp["p90"] == 1500 else set())
            assert any(all(sp[k] % st == 0 for k in ("p10", "p50", "p90")) for st in steps), \
                f"{where}: spread {sp} is not rounded to ${min(steps)}"
            if r.get("carried_from"):
                continue
            assert full is not None, f"{where}: a spread, but its box file kind has none"
            assert sp == rounded_spread(full), f"{where}: spread {sp}, its box file's rounds to {rounded_spread(full)}"


def _spread_rel_se(doc: dict, kname: str, k: dict, bulk: float) -> float:
    """The standard error of a kind's simulated mean box, as a share of its
    EV, from the box file alone. Each card and finish worth `bulk` or more
    (TCGplayer price v, expected copies c per pack) counts as an independent
    count per pack: Var(pack) = sum(v^2 c) - sum((v c)^2), Var(box) = packs
    times that, SE = sqrt(Var(box) / boxes). Against 40 reseeded runs on
    2026-11-15 it overstated HOB collector (2.4% against 1.9% observed) and
    was within 13% for five other kinds (DFT collector 0.82% against 0.94%)."""
    have_odds = lambda c: [f for f in CARD_FINISHES if any(f in o for o in (c.get("odds") or {}).values())]
    e2 = sq = 0.0
    for c, p in zip(doc.get("cards") or [], doc.get("prices") or []):
        price = {f: pair[0] for f, pair in zip(have_odds(c), p) if isinstance(pair, list)}
        for f, o in ((c.get("odds") or {}).get(kname) or {}).items():
            v = price.get(f)
            if num(v) and v >= bulk and num(o.get("copies")):
                e2 += v * v * o["copies"]
                sq += (v * o["copies"]) ** 2
    packs, boxes = k.get("packs") or 0, (k.get("spread") or {}).get("boxes") or 0
    if not (num(k.get("ev")) and k["ev"] > 0 and boxes > 0):
        return 0.0
    return math.sqrt(max(packs * (e2 - sq), 0.0) / boxes) / k["ev"]


def _check_file_spread(where: str, k: dict, rel_se: float = 0.0):
    sp = k["spread"]
    assert isinstance(sp, dict) and list(sp) == SPREAD_FILE_KEYS, f"{where}: spread keys {list(sp or {})}"
    qs = [sp[q] for q in ("p10", "p25", "p50", "p75", "p90")]
    assert all(num(v) and v >= 0 and round(v, 2) == v for v in qs + [sp["mean"]]), f"{where}: spread values {sp}"
    assert qs == sorted(qs), f"{where}: quantiles out of order {qs}"
    n = sp["boxes"]
    assert isinstance(n, int) and not isinstance(n, bool) and n >= 1000, f"{where}: {n!r} simulated boxes"
    bins = sp["bins"]
    assert isinstance(bins, dict) and list(bins) == ["start", "width", "counts"], f"{where}: bins keys"
    counts = bins["counts"]
    assert num(bins["start"]) and num(bins["width"]) and bins["width"] > 0, f"{where}: bins {bins}"
    assert isinstance(counts, list) and len(counts) == 20 and all(
        isinstance(c, int) and not isinstance(c, bool) and c >= 0 for c in counts), f"{where}: bin counts"
    assert sum(counts) == n, f"{where}: bins count {sum(counts)} boxes of {n}"
    assert bins["start"] <= sp["p10"] + 0.01, f"{where}: histogram starts at {bins['start']}, above p10 {sp['p10']}"
    assert num(k.get("ev")) and k["ev"] > 0, f"{where}: a spread without an EV"
    slack = SPREAD_MEAN_BIAS + SPREAD_MEAN_SE * rel_se
    assert abs(sp["mean"] / k["ev"] - 1) <= slack, \
        f"{where}: simulated mean ${sp['mean']} is more than {slack:.1%} from the EV ${k['ev']} " \
        f"({SPREAD_MEAN_BIAS:.1%} plus {SPREAD_MEAN_SE:g} standard errors of {rel_se:.2%})"


def _sig4(v: float) -> float:
    return float(f"{v:.4g}")


def index_name(name: str) -> str:
    """scrape_prices.index_name: a reversible card whose MTGJSON name repeats
    its faces ("Blood Crypt // Blood Crypt") counts as one copy of them."""
    faces = name.split(" // ")
    half = len(faces) // 2
    if len(faces) % 2 == 0 and faces[:half] == faces[half:]:
        return " // ".join(faces[:half])
    return name


def _expected_box_index() -> dict:
    """box_index.json rebuilt from the box card lists prices.json points at,
    as scrape_prices.build_box_index builds it: for every kind a row points
    at, each card name (index_name) and finish, the chance one pack holds
    it; printings of one name in one file, kind and finish merge as
    1 - prod(1 - pack), rounded to 4 significant digits, and a fifth value,
    the sum of their expected copies per pack, follows when it differs."""
    kinds_of = {}
    for rows in load("prices.json").get("boxes", {}).values():
        for r in rows:
            rel = r.get("cards_file")
            if isinstance(r.get("cards_kind"), str) and isinstance(rel, str) \
                    and re.fullmatch(r"cards/boxes/[a-z0-9-]+\.json", rel) and (ROOT / rel).is_file():
                kinds_of.setdefault(rel, set()).add(r["cards_kind"])
    chance, copies, names = {}, {}, {}
    for rel in sorted(kinds_of):
        stem = Path(rel).stem
        for c in _load(ROOT / rel).get("cards") or []:
            name = index_name(c["name"])
            key = norm(name)
            for kind in sorted(kinds_of[rel]):
                for fin, o in (c["odds"].get(kind) or {}).items():
                    if fin not in CARD_FINISHES or not num(o.get("pack")) or o["pack"] <= 0:
                        continue
                    none = chance.setdefault(key, {})
                    none[(stem, kind, fin)] = none.get((stem, kind, fin), 1.0) * (1 - min(o["pack"], 1.0))
                    cp = copies.setdefault(key, {})
                    cp[(stem, kind, fin)] = cp.get((stem, kind, fin), 0.0) + o["copies"]
                    names.setdefault(key, set()).add(name)

    def entry(key, at):
        out = [*at, _sig4(1 - chance[key][at])]
        n = _sig4(copies[key][at])
        return out + [n] if n != out[3] else out

    cards = {key: {"name": min(names[key]), "in": sorted(entry(key, at) for at in chance[key])}
             for key in sorted(chance)}
    aliases = {}
    for key, e in cards.items():
        if " // " in e["name"]:
            front = norm(e["name"].split(" // ")[0])
            if front and front not in cards and (front not in aliases or key < aliases[front]):
                aliases[front] = key
    return {"aliases": aliases, "cards": cards, "kinds_of": kinds_of}


def _same_sig4(a, b) -> bool:
    """Equal to 4 significant digits, allowing one unit in the last digit
    (a sum of float products can round either way at a tie)."""
    if a == b:
        return True
    unit = 10 ** (math.floor(math.log10(max(abs(a), abs(b)))) - 3)
    return abs(a - b) <= unit * 1.0001


def test_box_index():
    """box_index.json (card to box index, built from the box card lists): if
    present, header keys in order and under BOX_INDEX_MAX_BYTES; every card
    key is norm of its name; every `in` entry [stem, kind, finish, pack]
    or [stem, kind, finish, pack, copies] names an existing box file and a
    kind a prices.json row points at, a finish, a chance in (0, 1] and, only
    when they differ, the expected copies per pack (at least the chance:
    a pack can hold several copies), sorted and listed once; and the whole
    index matches the box files' odds (_expected_box_index). Aliases map a
    front face that is not a card key itself to its card's key."""
    p = ROOT / "box_index.json"
    if not p.exists():
        return  # written by the scraper from the box card lists
    assert p.stat().st_size <= BOX_INDEX_MAX_BYTES, f"box_index.json is {p.stat().st_size} bytes, over the commit cap"
    idx = load("box_index.json")
    assert isinstance(idx, dict) and list(idx) == ["schema", "aliases", "cards"] and idx["schema"] == 1, \
        "box_index.json header must be schema, aliases, cards (schema 1)"
    cards, aliases = idx["cards"], idx["aliases"]
    assert isinstance(cards, dict) and cards and isinstance(aliases, dict), "box_index.json has no cards"
    want = _expected_box_index()
    pointed = {(Path(rel).stem, k) for rel, ks in want["kinds_of"].items() for k in ks}
    for key, e in cards.items():
        where = f"box_index {key!r}"
        assert isinstance(e, dict) and list(e) == ["name", "in"], f"{where}: keys"
        assert isinstance(e["name"], str) and norm(e["name"]) == key, f"{where}: name {e.get('name')!r}"
        ins = e["in"]
        assert isinstance(ins, list) and ins, f"{where}: no boxes"
        for x in ins:
            assert isinstance(x, list) and len(x) in (4, 5), f"{where}: entry {x!r}"
            stem, kind, fin, pack = x[:4]
            if len(x) == 5:
                assert num(x[4]) and _sig4(x[4]) == x[4] and x[4] != pack and x[4] >= pack * 0.999, \
                    f"{where}: copies per pack {x[4]!r} against the chance {pack!r}"
            assert isinstance(stem, str) and (ROOT / "cards" / "boxes" / f"{stem}.json").is_file(), \
                f"{where}: box file {stem!r} does not exist"
            assert (stem, kind) in pointed, f"{where}: no prices.json row points at kind {kind!r} of {stem}"
            assert fin in CARD_FINISHES, f"{where}: finish {fin!r}"
            assert num(pack) and 0 < pack <= 1 and _sig4(pack) == pack, f"{where}: pack chance {pack!r}"
        heads = [x[:3] for x in ins]
        assert heads == sorted(heads) and len({tuple(h) for h in heads}) == len(heads), \
            f"{where}: entries not sorted or listed twice"
    for front, key in aliases.items():
        assert front not in cards and key in cards, f"box_index alias {front!r} -> {key!r}"
        assert norm(cards[key]["name"].split(" // ")[0]) == front, f"box_index alias {front!r} is not the front face of {key!r}"
    exp = want["cards"]
    # An index written before the copies value existed compares on the
    # chances only, under --pending-scrape (written_before_field).
    old_format = written_before_field("box_index copies per pack",
                                      any(len(x) == 5 for e in cards.values() for x in e["in"]))
    missing, extra = sorted(set(exp) - set(cards)), sorted(set(cards) - set(exp))
    assert not (missing or extra), f"box_index cards differ from the box files: missing {missing[:5]}, extra {extra[:5]}"
    wrong = []
    for key, e in exp.items():
        got = cards[key]
        cps = lambda x: x[4] if len(x) == 5 else x[3]
        if got["name"] != e["name"] or [x[:3] for x in got["in"]] != [x[:3] for x in e["in"]] \
                or not all(_same_sig4(a[3], b[3]) and (old_format or _same_sig4(cps(a), cps(b)))
                           for a, b in zip(got["in"], e["in"])):
            wrong.append(f"{key}: {got} != {e}")
    assert not wrong, f"{len(wrong)} box_index cards do not match their box files' odds, e.g. {wrong[:2]}"
    assert aliases == want["aliases"], \
        f"box_index aliases differ from the box files: {sorted(set(aliases) ^ set(want['aliases']))[:5]}"


def history_long_tracked(key: str, decks: set, sets: set, fmap: dict | None = None,
                         gundam: set | None = None) -> bool:
    """Is a history_long.json series key one the daily run keeps? Deck keys
    name a deck in decks.json (formerIds mapped when `fmap` is given), box
    keys a tracked set, Gundam keys a product of gundam.json (`gundam`, read
    from the catalog when not given), bundle keys are checked by pattern
    only."""
    kind, _, rest = key.partition(":")
    if kind == "deck":
        return (fmap or {}).get(rest, rest) in decks
    if kind == "box":
        return box_key_parts(rest)[0] in sets
    if kind == "gundam":
        return rest in (set(gundam_by_id()) if gundam is None else gundam)
    return kind == "bundle"


def _history_long_points(v) -> list:
    """A series' valid [date, price] points, ascending, one per date (the
    last wins): history_long._clean_series, which load() applies, so a
    malformed point the daily run drops is not counted as a loss."""
    by_date = {}
    for pt in v if isinstance(v, list) else []:
        if isinstance(pt, list) and len(pt) == 2 and isinstance(pt[0], str) and _ISO_DAY.fullmatch(pt[0]) \
                and num(pt[1]) and pt[1] > 0:
            by_date[pt[0]] = round(float(pt[1]), 2)
    return [[d, by_date[d]] for d in sorted(by_date)]


def _history_long_kept(was: dict, now: dict, decks: set, sets: set, fmap: dict) -> list:
    """Problems with history_long.json against the last committed one: every
    series the daily run keeps (decks mapped through formerIds, tracked box
    sets, every bundle) must still exist and start with all of its old
    points, since update_weekly only appends. A deck series that a rename
    merges with another one is merged and thinned to one point a week
    (history_long.move_renamed), so it only has to exist."""
    old = {}
    for k, v in ((was or {}).get("series") or {}).items():
        pts = _history_long_points(v)
        if isinstance(k, str) and not k.startswith("gundam:") and pts \
                and history_long_tracked(k, decks, sets, fmap):
            kind, _, rest = k.partition(":")
            key = f"deck:{fmap.get(rest, rest)}" if kind == "deck" else k
            old.setdefault(key, []).append((k, pts))
    cur = (now or {}).get("series") or {}
    gone, cut = [], []
    for key in sorted(old):
        pts = _history_long_points(cur.get(key))
        if not pts:
            gone.append(key)
        elif len(old[key]) == 1 and pts[:len(old[key][0][1])] != old[key][0][1]:
            cut.append(key)
    out = []
    if gone:
        out.append(f"history_long.json lost {len(gone)} tracked series {gone[:5]}: "
                   f"the long history was likely reset or replaced")
    if cut:
        out.append(f"history_long.json changed or lost old points of {len(cut)} series {cut[:5]}: "
                   f"the daily run only appends")
    return out


def test_history_long():
    """history_long.json (one TCGplayer Market point a week since 2024): if
    present, under HISTORY_LONG_MAX_BYTES, header keys in order; series keys
    'deck:<id in decks.json>', 'box:<tracked set>::<type>' or
    'bundle:<slug>-bundle' (the 'gundam:<id>' series are
    test_gundam_history_long's); each series a non empty list of [date,
    price] with real dates ascending at least HISTORY_LONG_MIN_GAP_DAYS
    apart, none before HISTORY_LONG_FIRST or after the run, and prices
    positive and in cents."""
    p = ROOT / "history_long.json"
    if not p.exists():
        return  # the first daily run starts it
    assert p.stat().st_size <= HISTORY_LONG_MAX_BYTES, \
        f"history_long.json is {p.stat().st_size} bytes, over the commit cap"
    doc = load("history_long.json")
    assert isinstance(doc, dict) and list(doc) == ["schema", "source", "series"] and doc["schema"] == 1 \
        and isinstance(doc["source"], str) and doc["source"], "history_long.json header must be schema, source, series"
    series = doc["series"]
    assert isinstance(series, dict) and series, "history_long.json has no series"
    assert list(series) == sorted(series), "history_long.json series keys are not sorted"
    decks, sets = set(decks_by_id()), box_sets()
    last_day = parse_utc(load("prices.json")["updated_at"]).date() + timedelta(days=1)
    stale = []
    for key, pts in series.items():
        where = f"history_long {key}"
        kind, _, rest = key.partition(":")
        if kind == "gundam":
            continue  # test_gundam_history_long
        if kind == "deck":
            assert re.fullmatch(r"[a-z0-9-]+", rest), f"{where}: bad deck id"
        elif kind == "box":
            set_name, box_type, archived = box_key_parts(rest)
            assert set_name and box_type in BOX_KINDS and archived is None, f"{where}: bad box key"
        else:
            assert HISTORY_LONG_BUNDLE_KEY.fullmatch(key), f"{where}: not a deck, box, bundle or Gundam key"
        if not history_long_tracked(key, decks, sets):
            stale.append(key)
        _history_long_series(where, pts, last_day)
    # The daily run drops series of decks and sets that left the catalog; a
    # catalog edit is allowed to wait for it under --pending-scrape.
    ids_must_match("history_long series", extra=stale)


def _history_long_series(where: str, pts, last_day: date):
    """One history_long.json series: a non empty list of [date, price], real
    dates ascending at least HISTORY_LONG_MIN_GAP_DAYS apart, none before
    HISTORY_LONG_FIRST or after `last_day`, prices positive and in cents."""
    assert isinstance(pts, list) and pts, f"{where}: no points"
    prev = None
    for pt in pts:
        assert isinstance(pt, list) and len(pt) == 2 and isinstance(pt[0], str) \
            and _ISO_DAY.fullmatch(pt[0]), f"{where}: bad point {pt!r}"
        day = date.fromisoformat(pt[0])
        assert HISTORY_LONG_FIRST <= pt[0] and day <= last_day, f"{where}: point dated {pt[0]} out of range"
        assert num(pt[1]) and 0 < pt[1] < 100000 and round(pt[1], 2) == pt[1], f"{where} {pt[0]}: price {pt[1]!r}"
        if prev is not None:
            assert day > prev, f"{where}: dates not ascending ({prev} then {pt[0]})"
            assert (day - prev).days >= HISTORY_LONG_MIN_GAP_DAYS, \
                f"{where}: {prev} and {pt[0]} are under {HISTORY_LONG_MIN_GAP_DAYS} days apart"
        prev = day


def test_keywords_file():
    """keywords.json, the glossary behind the keyword tooltips: every term
    has a known kind, a short definition and a pattern Python can compile
    (the page skips a term its browser cannot read)."""
    kw = load("keywords.json")
    assert kw.get("schema") == 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", kw.get("rules_date") or ""), "keywords.json header"
    terms = kw.get("terms")
    assert isinstance(terms, dict) and len(terms) >= 300, "keywords.json terms"
    for key, t in terms.items():
        where = f"keywords.json {key!r}"
        assert key == t.get("name", "").lower(), f"{where}: key is not the lowercase name"
        assert t.get("kind") in ("ability", "action", "ability word", "token"), f"{where}: kind"
        assert t.get("rule") is None or re.fullmatch(r"\d{3}\.\d+[a-z]?", t["rule"]), f"{where}: rule"
        assert isinstance(t.get("text"), str) and 0 < len(t["text"]) <= 240, f"{where}: text"
        assert not re.search("[\u2013\u2014]", t["text"]), f"{where}: dash in the definition"
        assert isinstance(t.get("forms"), list) and all(isinstance(x, str) and x for x in t["forms"]), f"{where}: forms"
        assert isinstance(t.get("basic"), bool), f"{where}: basic"
        if t.get("pattern") is not None:
            assert "(?<" not in t["pattern"], f"{where}: lookbehind"
            re.compile(t["pattern"])


def check_ck_offer(where: str, rec: dict, buy: str, qty: str, retail: str, old_format: bool = False):
    """A Card Kingdom sealed offer: `buy` is its live cash offer, set only
    while Card Kingdom buys (null otherwise), with `qty` the most copies it
    takes (an integer of at least 1, present only alongside the offer), and
    below Card Kingdom's own retail price when both exist (an offer at or
    above it is stale and the scraper leaves it out). With `old_format`
    (data written before `qty` existed, see written_before_field) only the
    offer itself is checked: that scraper kept stale offers and no qty."""
    b = rec.get(buy)
    if b is None:
        assert qty not in rec, f"{where}: {qty} {rec[qty]!r} without a {buy} offer"
        return
    assert num(b) and b > 0, f"{where}: bad {buy} {b!r}"
    if old_format:
        return
    n = rec.get(qty)
    assert isinstance(n, int) and not isinstance(n, bool) and n >= 1, f"{where}: {buy} ${b} with {qty} {n!r}"
    if num(rec.get(retail)):
        assert b < rec[retail], f"{where}: {buy} ${b} is not below Card Kingdom's retail ${rec[retail]}"


def test_vendors_cardkingdom():
    """CK vendor map (re-enabled via CK's public pricelist API): keys are real
    deck ids; price positive or null; url present; status from a known set;
    a live sealed offer has its quantity (check_ck_offer)."""
    prices = load("prices.json")
    deck_ids = set(decks_by_id())
    ck = prices["vendors"].get("cardkingdom", {})
    assert ck, "vendors.cardkingdom missing"
    ids_must_match("vendors.cardkingdom", extra=set(ck) - deck_ids)
    old = written_before_field("vendors.cardkingdom buy_qty", any("buy_qty" in e for e in ck.values()))
    for did, e in ck.items():
        assert "url" in e, f"CK {did} missing url"
        # Status is informational: a non empty string rather than a brittle
        # whitelist that drifts from the scraper's actual values.
        if e.get("status") is not None:
            assert isinstance(e["status"], str) and e["status"], f"CK {did} bad status {e['status']!r}"
        p = e.get("price")
        if p is not None:
            assert num(p) and p > 0, f"CK {did} bad price {p}"
        check_ck_offer(f"CK {did}", e, "buy", "buy_qty", "price", old)
        if e.get("qty") is not None:
            assert isinstance(e["qty"], int) and e["qty"] >= 0, f"CK {did} bad qty"


def test_boxes_ck():
    """CK box prices (when present): positive number; qty int>=0; url on
    www.cardkingdom.com and, for a product page, the row's booster kind; a
    live sealed offer has its quantity (check_ck_offer); in the same ballpark
    as TCG per box and across boxes."""
    prices = load("prices.json")
    ratios = []
    old = written_before_field("box ck_buy_qty", any("ck_buy_qty" in r for rows in prices.get("boxes", {}).values()
                                                     for r in rows))
    for set_name, rows in prices.get("boxes", {}).items():
        for r in rows:
            where = f"box {set_name}/{r.get('type')}"
            if r.get("ck_price") is not None:
                assert num(r["ck_price"]) and r["ck_price"] > 0, f"{where} bad ck_price {r['ck_price']}"
            if r.get("ck_qty") is not None:
                assert isinstance(r["ck_qty"], int) and r["ck_qty"] >= 0, f"{where} bad ck_qty"
            if r.get("ck_url") is not None:
                assert on_host(r["ck_url"], VENDOR_HOSTS["cardkingdom"]), \
                    f"{where} ck_url is not on {VENDOR_HOSTS['cardkingdom']}: {r['ck_url']!r}"
                path = urlsplit(r["ck_url"]).path
                if r.get("kind") and path.startswith("/mtg-sealed/"):
                    assert names_kind(path.rsplit("/", 1)[-1], r["kind"]), \
                        f"{where}: CK product {path} is not the row's {r['kind']} booster box"
            check_ck_offer(where, r, "ck_buy", "ck_buy_qty", "ck_price", old)
            # Sanity: CK retail and TCG market should be in the same ballpark
            # (a mismatched product would be wildly off). Observed 0.78 to 2.05.
            if r.get("ck_price") is not None and r.get("price"):
                ratio = r["ck_price"] / r["price"]
                ratios.append(ratio)
                assert 0.2 <= ratio <= 5.0, f"{where} CK/TCG ratio {ratio:.2f} out of range"
    # The median ran 1.14 to 1.20 over 90 days; one vendor's box prices
    # doubled or halved moves it far outside.
    _check_median("box CK/TCG", ratios, 0.75, 1.75)


def test_history_best_is_min():
    """`best` must equal the cheapest buyable vendor recorded that day: it
    drives the all time low badge, so a wrong value misleads directly. A CK
    value flagged out of stock (ck_qty 0) is not buyable."""
    p = ROOT / "prices_history.json"
    if not p.exists():
        return
    history = load("prices_history.json")
    for did, series in history.get("decks", {}).items():
        for e in series:
            keys = ("tcg",) if e.get("ck_qty") == 0 else ("tcg", "ck")
            vals = [e[k] for k in keys if num(e.get(k))]
            if not vals or "best" not in e:
                continue
            assert abs(e["best"] - min(vals)) < 0.011, (
                f"history {did} {e.get('date')}: best={e['best']} != min{vals}")


def test_no_wrong_product_matches():
    """A vendor listing must be the same KIND of product as the deck.

    Regression guard: name-only matching once priced Urza's Iron Alliance off a
    *prerelease pack* (-74%) and Lorehold Legacies off a "(Deck Only)" SKU
    (-61%). Because those are cheaper, they won the best-price headline and
    pointed buyers at the wrong product.
    """
    prices = load("prices.json")
    decks = decks_by_id()
    markers = ("prerelease", "brawl", "booster", "bundle", "display", "case",
               "deck only", "commander kit", "collector", "jumpstart",
               "starter kit", "sample", "art series")
    for vendor, entries in prices["vendors"].items():
        for did, e in entries.items():
            if not e.get("price"):
                continue
            deck_name = (decks.get(did, {}).get("name") or "").lower()
            # Both the human snippet and the product URL leak the product kind.
            text = f"{e.get('snippet') or ''} {e.get('url') or ''}".lower()
            for m in markers:
                assert not (m in text and m not in deck_name), (
                    f"{vendor}/{did} looks like a different product ('{m}'): "
                    f"{e.get('snippet') or e.get('url')}")
            # A premium edition entry priced off the regular deck's SKU would
            # read as a 60% discount, and a regular deck priced off a premium
            # SKU as a markup. Each entry's listing carries its own edition's
            # mark and no other ('collector' above already fails a Collector's
            # Edition SKU for any other entry).
            ed = (decks.get(did) or {}).get("edition")
            for other, mark in EDITION_MARK.items():
                assert (mark in norm(text)) == (other == ed), (
                    f"{vendor}/{did} ({ed or 'regular'}) has a listing that "
                    f"{'lacks' if other == ed else 'says'} {EDITION_SUFFIX[other].strip()}: "
                    f"{e.get('snippet') or e.get('url')}")


# Markup and invisible characters no product, card or set name contains:
# angle brackets, C0 and C1 controls (tab and newline included), line and
# paragraph separators, and the bidi overrides that can reorder shown text.
_UNSAFE_TEXT = re.compile(r"[<>\x00-\x1f\x7f-\x9f  ‪-‮⁦-⁩]")


def test_no_markup_in_generated_text():
    """Every string (and key) in the generated files is plain text. The page
    escapes them all, but this gate is the one place a compromised or broken
    upstream response (a TCGplayer snippet, a box name, a top card or index
    name) can be refused before it is published. None of 549 committed
    snapshots held one."""
    def walk(x, where):
        if isinstance(x, dict):
            for k, v in x.items():
                yield from walk(k, f"{where} key")
                yield from walk(v, f"{where}.{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x):
                yield from walk(v, f"{where}[{i}]")
        elif isinstance(x, str) and _UNSAFE_TEXT.search(x):
            yield f"{where}: {x[:60]!r}"
    for name in ("prices.json", "cards_index.json", "prices_history.json", "box_index.json",
                 "history_long.json"):
        if (ROOT / name).exists():
            bad = list(walk(without_gundam(name, load(name)), name))
            assert not bad, f"{len(bad)} strings with markup or control characters, e.g. {bad[:3]}"


def without_gundam(name: str, doc):
    """A generated file without its Gundam part (prices.json and
    prices_history.json "gundam", history_long.json "gundam:<id>" series),
    which the Gundam checks read on their own."""
    if not isinstance(doc, dict):
        return doc
    if name == "history_long.json" and isinstance(doc.get("series"), dict):
        return dict(doc, series={k: v for k, v in doc["series"].items() if not str(k).startswith("gundam:")})
    return {k: v for k, v in doc.items() if k != "gundam"} if name in ("prices.json", "prices_history.json") else doc


def walk_text(x, where):
    """Every string (and key) of a JSON value that holds markup or a
    control character (test_no_markup_in_generated_text's rule)."""
    if isinstance(x, dict):
        for k, v in x.items():
            yield from walk_text(k, f"{where} key")
            yield from walk_text(v, f"{where}.{k}")
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from walk_text(v, f"{where}[{i}]")
    elif isinstance(x, str) and _UNSAFE_TEXT.search(x):
        yield f"{where}: {x[:60]!r}"


# ---------------------------------------------------------------------------
# Generated data: price sanity (both directions)
# ---------------------------------------------------------------------------

def _check_median(label, ratios, lo, hi, min_n=20):
    if len(ratios) < min_n:
        return
    m = statistics.median(ratios)
    assert lo <= m <= hi, f"median {label} is {m:.2f}, outside {lo} to {hi}: a unit or matching error across many decks"


def test_vendor_price_sanity():
    """Card Kingdom and TCGplayer must be quoting the same product for a deck.

    The two legitimately drift apart: Card Kingdom keeps fixed retail asks
    (often for sold out stock) while TCGplayer Market moves. Over 90 days the
    TCG/CK ratio per deck ran from 0.52 to 1.78, so each deck gets a wide band
    (0.3 to 3.3). The median across decks ran 0.89 to 0.92, so it gets a tight
    one (0.6 to 1.4): one vendor doubled, tripled or cut to a third moves it far
    outside while no real market does. The median counts regular decks only,
    the decks it was measured on; the premium editions (Collector's
    Editions 0.42 to 1.06, median 0.79 on 2026-11-14; the Game Edition 0.77)
    keep the per deck band.
    """
    tcg, ck = priced("tcgplayer"), priced("cardkingdom")
    decks = decks_by_id()
    ratios = []
    for did in tcg.keys() & ck.keys():
        t, c = tcg[did], ck[did]
        if not is_edition(decks.get(did)):
            ratios.append(t / c)
        for name, p, other in (("tcgplayer", t, c), ("cardkingdom", c, t)):
            assert p >= other * 0.3, (
                f"{name}/{did} = ${p:.2f} is under 0.3 times the other vendor "
                f"(${other:.2f}), likely a wrong product")
    _check_median("TCG/CK", ratios, 0.6, 1.4)


def _retail_cents(p) -> bool:
    """Card Kingdom sets retail asks ending in .99 or .49."""
    return round(p * 100) % 100 in (99, 49)


def test_vendor_signature():
    """Each vendor's prices look like that vendor's. Over 90 days every CK deck
    and box ask ended in .99 or .49, against at most 6% of TCG Market deck
    prices and 8% of box prices. Swapped vendor values, or one vendor's prices
    copied into the other, fail this even when every ratio still looks sane."""
    boxes = [r for rows in load("prices.json").get("boxes", {}).values() for r in rows]
    groups = (
        ("cardkingdom deck", list(priced("cardkingdom").values()), True),
        ("tcgplayer deck", list(priced("tcgplayer").values()), False),
        ("cardkingdom box", [r["ck_price"] for r in boxes if num(r.get("ck_price")) and r["ck_price"] > 0], True),
        ("tcgplayer box", [r["price"] for r in boxes if num(r.get("price"))], False),
    )
    for label, prices, retail in groups:
        if len(prices) < 20:
            continue
        share = sum(map(_retail_cents, prices)) / len(prices)
        if retail:
            assert share >= 0.8, f"only {share:.0%} of {label} prices end in .99 or .49: not Card Kingdom asks"
        else:
            assert share <= 0.3, f"{share:.0%} of {label} prices end in .99 or .49: these look like Card Kingdom asks"


def test_price_vs_msrp():
    """Every quote stays within 0.2 to 15 times MSRP per deck (observed 0.47 to
    8.9, Warhammer and Baldur's Gate decks sit near the top), and the median per
    vendor stays in a band around the observed 1.7 to 2.1. This is the only
    check for a deck quoted by a single vendor. The median counts regular
    decks only: Collector's Editions sell far closer to their higher MSRP
    (TCG 0.46 to 1.54, median 0.83; CK 0.62 to 2.00, median 1.13, the 12 with
    an MSRP on 2026-11-14), and like the Game Edition (TCG 0.85, CK 1.10)
    keep the per deck band."""
    decks = decks_by_id()
    for vendor, (lo, hi) in (("tcgplayer", (0.9, 3.5)), ("cardkingdom", (1.0, 4.0))):
        ratios = []
        for did, p in priced(vendor).items():
            msrp = (decks.get(did) or {}).get("msrp")
            if not (num(msrp) and msrp > 0):
                continue
            r = p / msrp
            if not is_edition(decks.get(did)):
                ratios.append(r)
            assert 0.2 <= r <= 15, f"{vendor}/{did} ${p:.2f} is {r:.2f} times MSRP ${msrp:.2f}"
        _check_median(f"{vendor}/MSRP", ratios, lo, hi)


def test_crack_vs_price():
    """Singles value against the sealed TCG price, for fully priced lists:
    0.2 to 10 per deck (observed 0.54 to 4.2) and a median of 1.0 to 3.5
    (observed 1.77 to 1.93). Catches crack totals scaled by a unit error or
    wiped to cents, and a TCG side scaled against them.

    Card Kingdom singles also cost more than TCG Market: the median CK/TCG
    singles total ran 1.39 to 1.46, so it gets 1.0 to 2.2, which swapped
    vendor totals (about 0.7) fail.

    Both medians count regular decks only. The premium editions keep the
    per deck band (Collector's Edition singles 1.01 to 3.44 times the deck on
    2026-11-14, the Game Edition 1.32, its regular decklist against a price
    that includes the promo and the game code), but their CK/TCG singles
    ratio says little: MTGJSON has Card Kingdom prices for only 2% of the
    Warhammer 40,000 Collector's Edition printings, so the vendor coverage
    rule leaves those Card Kingdom totals out."""
    tcg = priced("tcgplayer")
    decks = decks_by_id()
    ratios, vendor_ratios = [], []
    for did, c in load("prices.json").get("crack", {}).items():
        if not crack_full(c):
            continue
        regular = not is_edition(decks.get(did))
        if regular:
            vendor_ratios.append(c["cardkingdom"] / c["tcg"])
        if did not in tcg:
            continue
        r = crack_best(c) / tcg[did]
        if regular:
            ratios.append(r)
        assert 0.2 <= r <= 10, f"crack {did}: singles ${crack_best(c):.2f} is {r:.2f} times the deck price ${tcg[did]:.2f}"
    _check_median("singles/TCG", ratios, 1.0, 3.5)
    _check_median("singles CK/TCG", vendor_ratios, 1.0, 2.2)


# A Collector's Edition against its regular deck, same vendor. In the
# weekly TCGplayer history of history_long.json since each release, the
# sealed price ran 1.20 to 5.08 times the regular deck's (the Warhammer
# 40,000 ones at 1.20 to 1.24 from March to July 2026); on 2026-11-14 (all
# 20) it ran 1.86 to 4.45 at TCGplayer and 1.50 to 3.75 at Card Kingdom,
# and the TCGplayer singles total 2.05 to 5.76 times. An edition priced off
# the regular SKU or the regular decklist reads 1.0. The bottom of the
# sealed band is only 17% under a real value, so one vendor at or under it
# is a note and the test fails when every vendor that prices both is
# there: a single wrong match is caught by the listing marks
# (test_no_wrong_product_matches).
COLLECTOR_SEALED_BAND = (1.0, 9.0)    # exclusive at the bottom
COLLECTOR_SINGLES_BAND = (1.3, 12.0)


def _sealed_vs_regular(edition: str, band: tuple, inclusive_low: bool) -> None:
    """Sealed price of each `edition` entry over its regular deck's, per
    vendor that prices both: above band[1] fails; under band[0] (at it too,
    unless `inclusive_low`) fails when every such vendor is under it, and
    is a note when only some are."""
    decks = decks_by_id()
    lo, hi = band
    low: dict = {}
    for vendor in ("tcgplayer", "cardkingdom"):
        p = priced(vendor)
        for did, price in p.items():
            d = decks.get(did)
            if (d or {}).get("edition") != edition or d.get("regularId") not in p:
                continue
            r = price / p[d["regularId"]]
            assert r <= hi, (f"{vendor}/{did} ${price:.2f} is {r:.2f} times its regular deck "
                             f"(${p[d['regularId']]:.2f}), over {hi}")
            low.setdefault(did, []).append((vendor, r, r < lo or (r == lo and not inclusive_low)))
    for did, seen in sorted(low.items()):
        under = [f"{v} {r:.2f}" for v, r, bad in seen if bad]
        if not under:
            continue
        msg = f"{did} is {', '.join(under)} times its regular deck, under {lo}"
        assert len(under) < len(seen), msg + " at every vendor that prices both"
        print(f"  note {msg} at one vendor only (the other agrees with the band)")


def test_collector_vs_regular():
    """A Collector's Edition costs more than its regular deck at the same
    vendor, sealed and as singles (all foil printings), within the measured
    bands above, so a match onto the regular product or decklist fails.
    Sealed, a price at or under the regular deck's fails only when every
    vendor pricing both shows it (_sealed_vs_regular)."""
    decks = decks_by_id()
    crack = load("prices.json").get("crack", {})
    _sealed_vs_regular("collector", COLLECTOR_SEALED_BAND, inclusive_low=False)
    for did, c in crack.items():
        d = decks.get(did)
        reg = crack.get((d or {}).get("regularId")) if is_collector(d) else None
        if not reg or not (num(c.get("tcg")) and num(reg.get("tcg")) and reg["tcg"] > 0):
            continue
        r = c["tcg"] / reg["tcg"]
        lo, hi = COLLECTOR_SINGLES_BAND
        assert lo <= r <= hi, (f"crack {did}: TCG singles ${c['tcg']:.2f} is {r:.2f} times the regular "
                               f"deck's ${reg['tcg']:.2f}, outside {lo} to {hi}")


# The Limit Break Game Edition against the regular deck, same vendor: its
# TCGplayer price ran 1.11 to 1.97 times the regular deck's in the 52 weekly
# points of history_long.json since its release (2025-12-05), and Card
# Kingdom's 1.47 on 2026-11-14. Its preorder listings ran up to 3.30. A
# case of four lands near 7. Matching onto the regular SKU is caught by the
# listing marks (test_no_wrong_product_matches), since the two can trade
# close together. Under the bottom of the band at one vendor alone is a
# note, as for the Collector's Editions (_sealed_vs_regular).
GAME_SEALED_BAND = (0.8, 4.0)


def test_game_edition_vs_regular():
    """A Game Edition is its regular deck plus a promo card and a game code:
    sealed, it stays within GAME_SEALED_BAND of the regular deck at the same
    vendor; as singles it is the regular decklist at the same prices, so its
    crack entry (card count, both totals and sell figures, missing) equals
    the regular deck's whenever neither is carried from an older run."""
    decks = decks_by_id()
    games = {did: d for did, d in decks.items() if (d or {}).get("edition") == "game"}
    _sealed_vs_regular("game", GAME_SEALED_BAND, inclusive_low=True)
    crack = load("prices.json").get("crack", {})
    for did, d in games.items():
        c, reg = crack.get(did), crack.get(d["regularId"])
        if not c or not reg or c.get("carried_from") or reg.get("carried_from"):
            continue
        for k in ("card_count", "tcg", "cardkingdom", "sell_tcg", "sell_cardkingdom", "missing"):
            assert c.get(k) == reg.get(k), \
                f"crack {did}: {k} {c.get(k)} is not its regular deck's {reg.get(k)} (same decklist)"


def test_box_ev_vs_price():
    """Box EV within 0.05 to 10 times the box price per box. Since 2026-10 EV
    counts only cards worth $1 or more over the real pack count, so it sits
    below the price for most boxes: 0.29 to 1.6 on 2026-10-08, median 0.75.
    The median band (0.3 to 1.6) still fails EV or box prices doubled or
    cut to a third."""
    ratios = []
    for set_name, rows in load("prices.json").get("boxes", {}).items():
        for r in rows:
            if num(r.get("ev")) and num(r.get("price")) and r["price"] > 0:
                x = r["ev"] / r["price"]
                ratios.append(x)
                assert 0.05 <= x <= 10, f"box {set_name}/{r['type']}: EV ${r['ev']:.2f} is {x:.2f} times price ${r['price']:.2f}"
    _check_median("box EV/price", ratios, 0.3, 1.6)


def _previous_entry(series: list, today: str, key: str):
    """The last history entry before `today` (this run's day) with a price
    under `key`, or None."""
    prev = [e for e in series if e["date"] < today and num(e.get(key)) and e[key] > 0]
    return prev[-1] if prev else None


def _check_moves(label: str, moves: dict, presale: dict | None = None):
    """{row: today / previous}. Over 90 days the median never left 1.00 to
    1.01 (see BIG_MOVE for single rows). A median outside 0.8 to 1.25 is a
    scaling bug. More than a few rows past BIG_MOVE, or any row past
    HUGE_MOVE, is prices landing on the wrong products. An intentional
    matcher fix or a sitewide sale does that too, so ALLOW_PRICE_JUMPS lets
    it pass; so does --pending-scrape, since committed data already passed
    the gate.

    `presale` ({row: release date}) holds rows whose previous entry predates
    their release: a preorder price. A whole Commander set (4 or 5 decks)
    can reprice on release day, so those rows count toward the median and
    HUGE_MOVE but not the BIG_MOVE cap, and a big move is only noted.
    Otherwise one release would fail every later run until a manual
    allow_price_jumps dispatch, since a failed run commits nothing."""
    presale = presale or {}
    problems = []
    if len(moves) >= 20:
        m = statistics.median(moves.values())
        if not 0.8 <= m <= 1.25:
            problems.append(f"median {label} today/previous is {m:.2f}, outside 0.8 to 1.25 (a unit or matching error)")
    size = {k: max(r, 1 / r) for k, r in moves.items()}
    over = sorted((k for k in size if size[k] > BIG_MOVE), key=lambda k: -size[k])
    huge = [k for k in over if size[k] > HUGE_MOVE]
    big = [k for k in over if k not in presale]
    released = [k for k in over if k in presale]
    cap = max(MAX_BIG_MOVERS, int(0.03 * len(moves)))
    show = lambda ks: ", ".join(f"{k} {moves[k]:.2f}x" for k in ks[:5])
    if released:
        print(f"  note {len(released)} {label} moved more than {BIG_MOVE} times from a preorder price at "
              f"release ({show(released)}); not counted toward the cap of {cap}")
    if huge:
        problems.append(f"{len(huge)} {label} moved more than {HUGE_MOVE} times since their previous day ({show(huge)})")
    if len(big) > cap:
        problems.append(f"{len(big)} of {len(moves)} {label} moved more than {BIG_MOVE} times since their previous day ({show(big)})")
    if not problems:
        return
    msg = "; ".join(problems)
    if PENDING or jumps_allowed():
        print(f"  note {msg} (allowed: {'ALLOW_PRICE_JUMPS' if jumps_allowed() else '--pending-scrape'})")
        return
    raise AssertionError(msg + ". If a matcher fix or a sitewide sale moved them, run the scrape workflow by hand"
                         " with allow_price_jumps (ALLOW_PRICE_JUMPS=1 locally)")


def test_price_moves_vs_previous_day():
    """Deck prices (TCG, and CK while in stock) against each deck's last
    history entry before this run's day. See _check_moves for the limits; a
    previous entry dated before the deck's releaseDate is a preorder price."""
    if not (ROOT / "prices_history.json").exists():
        return
    series = {d: s for d, s in load("prices_history.json").get("decks", {}).items() if s}
    if not series:
        return
    today = history_day()
    decks = decks_by_id()
    ck = load("prices.json")["vendors"].get("cardkingdom", {})
    in_stock = {d: p for d, p in priced("cardkingdom").items()
                if ck[d].get("qty") is None or ck[d]["qty"] > 0}
    for vendor, key, live in (("tcgplayer", "tcg", priced("tcgplayer")), ("cardkingdom", "ck", in_stock)):
        moves, presale = {}, {}
        for did, price in live.items():
            before = _previous_entry(series.get(did) or [], today, key)
            if not before:
                continue
            moves[did] = price / before[key]
            rel = (decks.get(did) or {}).get("releaseDate")
            if rel and before["date"] < rel <= today:
                presale[did] = rel
        _check_moves(f"{vendor} decks", moves, presale)


def test_box_moves_vs_previous_day():
    """TCG box prices against each box's last history entry before this
    run's day (boxes in prices_history.json, keyed "<set>::<type>"). See
    _check_moves."""
    if not (ROOT / "prices_history.json").exists():
        return
    series = {k: s for k, s in (load("prices_history.json").get("boxes") or {}).items() if s}
    if not series:
        return
    today = history_day()
    moves = {}
    for set_name, rows in load("prices.json").get("boxes", {}).items():
        for r in rows:
            key = f"{set_name}::{r.get('type')}"
            # Only the same booster kind is the same product.
            same = [e for e in series.get(key) or []
                    if not (r.get("kind") and e.get("kind")) or e["kind"] == r["kind"]]
            before = _previous_entry(same, today, "price")
            if num(r.get("price")) and before:
                moves[key] = r["price"] / before["price"]
    _check_moves("boxes", moves)


def test_upstream_dates():
    """Upstream snapshot dates (the `upstream` block the scraper writes): a
    real TCGCSV timestamp and MTGJSON date, not after the run, and not stale
    relative to it (a stale MTGJSON only warns, see UPSTREAM_FEEDS)."""
    prices = load("prices.json")
    up = prices.get("upstream")
    if not up:
        return
    run = parse_utc(prices["updated_at"])
    for key, max_age, blocking in UPSTREAM_FEEDS:
        if not up.get(key):
            continue
        when = feed_time(key, up[key])
        assert when <= run + timedelta(hours=1), f"upstream {key} {up[key]} is after the run {prices['updated_at']}"
        if run - when > max_age:
            msg = f"upstream {key} {up[key]} was already stale at the run {prices['updated_at']}"
            assert not blocking, msg
            print(f"::warning::{msg}")


# ---------------------------------------------------------------------------
# Gundam Card Game data: prices.json "gundam", cards/gundam, history
# ---------------------------------------------------------------------------
GUNDAM_PRODUCT_KEYS = ["price", "price_low", "price_market", "price_source", "url", "status"]
GUNDAM_STATUSES = ("ok", "no-price", "unavailable")
GUNDAM_FILE_KEYS = ["product_id", "name", "code", "updated_at", "sources", "totals", "cards", "prices"]
GUNDAM_ROW_KEYS = ["number", "name", "type", "color", "level", "cost", "ap", "hp",
                   "rarity", "qty", "tcg_id", "bandai"]
GUNDAM_CARD_FILE = re.compile(r"^gundam-[a-z0-9]+\.json$")
# A sealed price outside this many times its MSRP (a deck's msrp, a box's
# packs times packMsrp) is a note, never a failure: on 2026-12-16 the 22
# products ran 0.58 (ST14) to 4.42 (ST03) times MSRP, the boxes 0.67 (GD06)
# to 2.56 (GD01).
GUNDAM_MSRP_BAND = (0.1, 25.0)
# gundam.PRICE_CAP: a TCGCSV price at or above it is read as none (a
# placeholder listing); test_gundam_rules checks the two agree.
GUNDAM_PRICE_CAP = 100000.0
# Share of the catalog with a sealed price this run below which the gate
# warns. It never blocks the Magic commit (all 22 were priced on 2026-12-16;
# the preorder GD07 too).
MIN_GUNDAM_SHARE = 0.75


_NOTED: set = set()


def note_once(msg: str) -> None:
    """Print a note the first time only (several Gundam checks share one)."""
    if msg not in _NOTED:
        _NOTED.add(msg)
        print(f"  note {msg}")


def gundam_block():
    """prices.json "gundam", or None (noted) when the scraper wrote none: a
    Gundam only problem, which never fails the Magic data. With a block, its
    shape is checked strictly."""
    block = load("prices.json").get("gundam")
    if block is None and gundam_catalog():
        note_once("prices.json has no gundam block yet (the Gundam phase has not written one)")
    return block


def _gundam_module():
    """gundam.py (ROOT's, else the one beside this file), imported from its
    path. It needs only the standard library and opens no connection."""
    import importlib.util
    src = ROOT / "gundam.py"
    src = src if src.is_file() else Path(__file__).parent / "gundam.py"
    spec = importlib.util.spec_from_file_location("gundam_under_test", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gundam_rules():
    """Rules of gundam.py that its output alone cannot show. A sealed price
    is what a buyer pays (scrape_prices.tcg_pay_price): Market, or the
    lowest listing when Market sits below it or is missing, and no-price
    when TCGplayer has neither. A deck's cards are base printings (a "+"
    rarity is a parallel print, never in a starter deck), taken from the
    deck's own group before the group of the card's set. A carried,
    unavailable or listing only product records nothing in history; a
    product with no price at all ends the price in force."""
    g = _gundam_module()
    f = _scraper_functions("tcg_pay_price", "_finite")
    f["_finite"].__globals__["math"] = math  # the one module _finite uses
    pay = f["tcg_pay_price"]
    cases = (({"marketPrice": 40.0, "lowPrice": 38.0}, (40.0, "Market", 40.0, "ok")),
             ({"marketPrice": 40.0, "lowPrice": 45.5}, (45.5, "Lowest listing", 40.0, "ok")),
             ({"marketPrice": None, "lowPrice": 12.0}, (12.0, "Lowest listing", None, "ok")),
             ({"marketPrice": 0, "lowPrice": None}, (None, None, None, "no-price")),
             (None, (None, None, None, "no-price")))
    for row, want in cases:
        e = g.sealed_entry(row, 7, pay)
        assert (e["price"], e["price_source"], e["price_market"], e["status"]) == want, (row, e)
        assert list(e) == GUNDAM_PRODUCT_KEYS and e["url"] == GUNDAM_PRODUCT_URL.format(7), e

    def single(pid, number, rarity, name="X"):
        return {"productId": pid, "name": name,
                "extendedData": [{"name": "Number", "value": number}, {"name": "Rarity", "value": rarity},
                                 {"name": "Level", "value": "3"}, {"name": "Color", "value": "Blue"},
                                 {"name": "CardType", "value": "Unit"}]}

    by_group = {1: [single(10, "ST05-001", "Legend Rare"), single(11, "ST05-001", "LR+"),
                    single(12, "ST01-014", "Common", "Reprint here")],
                2: [single(20, "ST01-014", "Common"), single(21, "ST01-015", "Common", "Only there")]}

    class Net:
        products = staticmethod(lambda gid: by_group.get(gid))
        prices = staticmethod(lambda gid: {10: {"marketPrice": 3.0}, 12: {"marketPrice": 1.0},
                                           20: {"marketPrice": 9.0}, 21: {"marketPrice": None}})
        groups = staticmethod(lambda: {})

    deck = {"id": "gundam-st05", "tcgplayer": {"groupId": 1},
            "decklist": {"cards": [["ST05-001", 2], ["ST01-014", 4], ["ST01-015", 4]]}}
    rows, prices, entry = g.build_deck(deck, Net, {"ST05": 1, "ST01": 2}, {}, covers)
    assert [r["tcg_id"] for r in rows] == ["10", "12", "21"], rows
    assert prices == [[3.0], [1.0], [None]], prices
    assert (entry["card_count"], entry["priced"], entry["missing"], entry["tcg"]) == (10, 6, 4, None), entry
    assert entry["top_cards"] == [{"name": "X", "price": 3.0}, {"name": "Reprint here", "price": 1.0}]
    # Card names are Bandai's: TCGplayer's added number or rarity code goes,
    # brackets of the real name stay.
    name = g.card_name
    assert name("Gundam Exia (ST07-001)", "ST07-001", "Legend Rare") == "Gundam Exia"
    assert name("GQuuuuuuX (Omega Psycommu) (LR)", "ST06-001", "Legend Rare") == "GQuuuuuuX (Omega Psycommu)"
    assert name("Gundam (MA Form)", "ST01-002", "Common") == "Gundam (MA Form)"
    assert name("Gundam Heavyarms Custom (EW)", "ST14-008", "Common") == "Gundam Heavyarms Custom (EW)"
    assert name("Zaku II (C)", "ST03-008", "Common") == "Zaku II" and name("", "ST01-001", None) == "ST01-001"
    assert g.history_state({"price_market": 5.0, "status": "ok"}) == ({"tcg": 5.0}, set())
    for rec in ({"price_market": 5.0, "status": "ok", "carried_from": "2026-12-15T01:00:00+00:00"},
                {"price_market": None, "price_low": 4.0, "status": "ok"}, {"status": "unavailable"}, None):
        assert g.history_state(rec) == ({}, set()), rec
    assert g.history_state({"price_market": None, "status": "no-price"}) == ({}, {"tcg"})
    # A price at or above the cap is a placeholder listing, read as none.
    assert g.PRICE_CAP == GUNDAM_PRICE_CAP, f"gundam.PRICE_CAP {g.PRICE_CAP} vs the tests' {GUNDAM_PRICE_CAP}"
    assert g.money(99999.99) == 99999.99 and g.money(GUNDAM_PRICE_CAP) is None and g.money(1e308) is None
    assert g.sealed_entry({"marketPrice": None, "lowPrice": GUNDAM_PRICE_CAP}, 7, pay)["status"] == "no-price"
    # The daily series under the deck rules: a product with no price for 90
    # days never opens its series with a bare marker, and a series left with
    # markers only goes (the clean after the trim, update_history_block).
    h = _scraper_functions("clean_deck_series", "_deck_entry", "record_deck_entry", "trim_to_window", "_finite")
    h["_finite"].__globals__.update(math=math, HISTORY_VENDORS=("tcg", "ck"),
                                    _ISO_DATE=re.compile(r"^\d{4}-\d{2}-\d{2}$"))
    day, series = date(2026, 1, 1), {}
    for i in range(130):
        rec = {"price_market": 20.0, "status": "ok"} if i < 10 else {"price_market": None, "status": "no-price"}
        today = (day + timedelta(days=i)).isoformat()
        cutoff = (day + timedelta(days=i - 90)).isoformat()
        series = g.update_history_block(series, {"gundam-st01": rec}, ["gundam-st01"], today, cutoff,
                                        h["clean_deck_series"], h["record_deck_entry"], h["trim_to_window"])
        s1 = series.get("gundam-st01")
        assert not s1 or "tcg" in s1[0], f"{today}: series opens with a marker {s1}"
    assert series == {}, f"a series of markers only should go: {series}"
    assert g.update_history_block({"gundam-xx01": [{"date": "2026-12-01", "tcg": 1.0, "best": 1.0}]}, {}, [],
                                  "2026-12-16", "2026-09-17", h["clean_deck_series"], h["record_deck_entry"],
                                  h["trim_to_window"]) == {}, "an empty catalog drops every series"


def test_gundam_prices():
    """prices.json "gundam".products: one entry per gundam.json product
    (catalog ids not scraped yet are allowed under --pending-scrape), keys
    in the order the page reads them. An ok entry's price is the price a
    buyer pays (tcg_pay: the lowest listing when Market sits below it or is
    missing) and price_source names it; an entry of any other status has no
    price. Prices in cents; the url is the catalog product's TCGplayer
    page; a carried entry is recent."""
    block = gundam_block()
    if block is None:
        return
    prices, cat = load("prices.json"), gundam_by_id()
    products = block.get("products")
    assert isinstance(products, dict) and isinstance(block.get("crack"), dict), \
        "prices.json gundam needs its products and crack maps"
    ids_must_match("gundam products", set(cat) - set(products), set(products) - set(cat))
    for gid, e in products.items():
        where = f"gundam {gid}"
        keys = [k for k in e if k != "carried_from"]
        assert keys == GUNDAM_PRODUCT_KEYS, f"{where}: keys {list(e)}"
        for k in ("price", "price_low", "price_market"):
            v = e[k]
            assert v is None or (num(v) and 0 < v < GUNDAM_PRICE_CAP and round(v, 2) == v), f"{where}: {k} {v!r}"
        assert e["status"] in GUNDAM_STATUSES, f"{where}: status {e['status']!r}"
        m, low = e["price_market"], e["price_low"]
        if e["status"] == "ok":
            lowest = m is None or (low is not None and low > m)
            want, src = (low, "Lowest listing") if lowest else (m, "Market")
            assert e["price"] == want and e["price_source"] == src, \
                f"{where}: price {e['price']} ({e['price_source']}) but Market {m} and lowest listing {low} give {want} ({src})"
        else:
            assert e["price"] is None and e["price_source"] is None, f"{where}: {e['status']} with a price"
            assert e["status"] == "unavailable" or (m is None and low is None), \
                f"{where}: no-price, yet Market {m} or lowest listing {low}"
        p = cat.get(gid)
        if p:
            assert e["url"] == GUNDAM_PRODUCT_URL.format(p["tcgplayer"]["productId"]), \
                f"{where}: url {e['url']!r} is not product {p['tcgplayer']['productId']}"
        assert on_host(e["url"], VENDOR_HOSTS["tcgplayer"]), f"{where}: url not on tcgplayer.com"
        check_carried(where, e.get("carried_from"), prices["updated_at"])


def test_gundam_prices_schema():
    """prices.json "gundam" validates against its part of prices.schema.json
    (properties.gundam with the schema's definitions)."""
    block = gundam_block()
    if block is None:
        return
    schema = load("prices.schema.json")
    sub = dict(schema["properties"]["gundam"], definitions=schema.get("definitions", {}))
    jsonschema.validate(block, sub, format_checker=jsonschema.FormatChecker())


def test_gundam_history_long():
    """history_long.json "gundam:<id>" series: an id of gundam.json (series
    of products that left the catalog are dropped by the daily run; a
    catalog edit may wait for it under --pending-scrape) and the weekly
    series rules of test_history_long."""
    if not (ROOT / "history_long.json").exists():
        return
    series = load("history_long.json").get("series") or {}
    ids = set(gundam_by_id())
    last_day = parse_utc(load("prices.json")["updated_at"]).date() + timedelta(days=1)
    stale = []
    for key, pts in series.items():
        if not str(key).startswith("gundam:"):
            continue
        assert re.fullmatch(r"gundam-[a-z0-9]+", key[7:]), f"history_long {key}: bad Gundam product id"
        if key[7:] not in ids:
            stale.append(key)
        _history_long_series(f"history_long {key}", pts, last_day)
    ids_must_match("history_long Gundam series", extra=stale)


def test_gundam_text():
    """The Gundam parts of the generated files (prices.json and
    prices_history.json "gundam", history_long.json "gundam:<id>" series,
    the cards/gundam lists) are plain text, as
    test_no_markup_in_generated_text asks of the rest."""
    parts = []
    for name in ("prices.json", "prices_history.json"):
        if (ROOT / name).exists() and load(name).get("gundam") is not None:
            parts.append((f"{name} gundam", load(name)["gundam"]))
    if (ROOT / "history_long.json").exists():
        parts.append(("history_long.json gundam", {k: v for k, v in (load("history_long.json").get("series") or {}).items()
                                                   if str(k).startswith("gundam:")}))
    folder = ROOT / "cards" / "gundam"
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        parts.append((f"cards/gundam/{f.name}", _load(f)))
    bad = [b for where, doc in parts for b in walk_text(doc, where)]
    assert not bad, f"{len(bad)} Gundam strings with markup or control characters, e.g. {bad[:3]}"


def _gundam_tally(rows: list, key: str) -> dict:
    out: dict = {}
    for r in rows:
        if r.get(key) is not None:
            out[r[key]] = out.get(r[key], 0) + r["qty"]
    return out


def test_gundam_card_files():
    """Gundam singles values (prices.json gundam.crack) and card lists
    (cards/gundam/<id>.json). Only decks with a verified decklist have an
    entry (a deck whose prices could not be read is noted). Each entry
    points at its file, which has its header keys in order and one [tcg]
    price line per card, and adds up to the entry: copies (the catalog's
    50), priced and missing copies, a total exactly when at least 90% of the
    copies are priced (the vendor coverage rule), the dearest four cards and
    the copies per level (in level order), type and colour. Written by this
    run (unless carried), the file lists the catalog decklist (numbers,
    copies and order, the same sources) and its cards' colours are the
    catalog colours. Each row has the row keys in order, its Bandai card
    page, plain text, and its TCGplayer product id as digits. A file
    nothing points at fails (outside --pending-scrape)."""
    block = gundam_block()
    folder = ROOT / "cards" / "gundam"
    on_disk = {f.name for f in folder.iterdir()} if folder.is_dir() else set()
    assert all(GUNDAM_CARD_FILE.match(n) for n in on_disk), f"odd names in cards/gundam: {sorted(on_disk)}"
    if block is None:
        assert PENDING or not on_disk, f"card files in cards/gundam but no prices.json gundam block: {sorted(on_disk)}"
        return
    prices, cat = load("prices.json"), gundam_by_id()
    crack = block.get("crack") or {}
    with_list = {pid for pid, p in cat.items() if p.get("decklist")}
    ids_must_match("gundam crack", extra=set(crack) - with_list)
    if with_list - set(crack):
        print(f"  note Gundam decks without a singles value this run: {sorted(with_list - set(crack))}")
    pointed = set()
    for did, c in crack.items():
        where = f"gundam crack {did}"
        n, p, m = c["card_count"], c["priced"], c["missing"]
        assert p + m == n, f"{where}: priced {p} + missing {m} != {n}"
        assert (c["tcg"] is not None) == covers(p, n), \
            f"{where}: {p} of {n} copies priced but the total is {c['tcg']} (a total only at 90% or more)"
        tops = [t["price"] for t in c["top_cards"]]
        assert tops == sorted(tops, reverse=True) and len(tops) <= 4, f"{where}: top_cards not dearest first"
        if c["tcg"] is not None:
            assert all(t <= c["tcg"] + 1e-6 for t in tops), f"{where}: a chase card above the total"
        assert list(c["levels"]) == sorted(c["levels"], key=lambda k: (not k.isdigit(), int(k) if k.isdigit() else 0, k)), \
            f"{where}: levels not in level order"
        rel = c.get("cards_file")
        if rel is None:
            continue
        assert rel == f"cards/gundam/{did}.json", f"{where}: cards_file {rel!r}"
        pointed.add(rel.rsplit("/", 1)[1])
        f = ROOT / rel
        assert f.is_file() and not f.is_symlink(), f"{rel} is missing"
        doc = _load(f)
        assert isinstance(doc, dict) and list(doc) == GUNDAM_FILE_KEYS, f"{rel}: keys {list(doc) if isinstance(doc, dict) else doc}"
        rows, lines = doc["cards"], doc["prices"]
        assert isinstance(rows, list) and isinstance(lines, list) and len(rows) == len(lines), \
            f"{rel}: cards and prices differ in length"
        p_cat = cat.get(did) or {}
        assert doc["product_id"] == did and doc["code"] == p_cat.get("code") and doc["name"] == p_cat.get("name"), \
            f"{rel}: product_id, code or name is not the catalog's"
        assert doc["totals"] == {"tcg": c["tcg"]}, f"{rel}: totals {doc['totals']} vs the entry's tcg {c['tcg']}"
        fresh = not c.get("carried_from")
        if fresh:
            assert doc["updated_at"] == prices["updated_at"], f"{rel}: written by another run"
            assert [(r.get("number"), r.get("qty")) for r in rows] == gundam_decklist(p_cat), \
                f"{rel}: cards are not the catalog decklist"
            assert doc["sources"] == p_cat["decklist"]["sources"], f"{rel}: sources are not the decklist's"
        check_carried(where, c.get("carried_from"), prices["updated_at"])
        total, priced = 0.0, 0
        for i, (r, line) in enumerate(zip(rows, lines)):
            at = f"{rel} row {i}"
            assert isinstance(r, dict) and list(r) == GUNDAM_ROW_KEYS, f"{at}: keys {list(r) if isinstance(r, dict) else r}"
            assert GUNDAM_NUMBER_RE.match(str(r["number"])), f"{at}: number {r['number']!r}"
            assert isinstance(r["name"], str) and r["name"] and not _UNSAFE_TEXT.search(r["name"]), f"{at}: name {r['name']!r}"
            for k in ("type", "color", "level", "cost", "ap", "hp", "rarity"):
                assert r[k] is None or (isinstance(r[k], str) and r[k] and not _UNSAFE_TEXT.search(r[k])), f"{at}: {k} {r[k]!r}"
            assert "+" not in (r["rarity"] or ""), f"{at}: rarity {r['rarity']} is a parallel print"
            assert isinstance(r["qty"], int) and not isinstance(r["qty"], bool) and 1 <= r["qty"] <= 4, f"{at}: qty"
            assert r["tcg_id"] is None or (isinstance(r["tcg_id"], str) and r["tcg_id"].isdigit()), f"{at}: tcg_id"
            assert r["bandai"] == GUNDAM_BANDAI_CARD.format(r["number"]), f"{at}: bandai {r['bandai']!r}"
            assert isinstance(line, list) and len(line) == 1, f"{at}: price line {line!r}"
            v = line[0]
            assert v is None or (num(v) and 0 < v < GUNDAM_PRICE_CAP and round(v, 2) == v), f"{at}: price {v!r}"
            if v is not None:
                total += v * r["qty"]
                priced += r["qty"]
        qty = sum(r["qty"] for r in rows)
        assert qty == n and (not fresh or n == GUNDAM_DECK_CARDS), f"{rel}: {qty} cards, the entry says {n}"
        assert priced == p, f"{rel}: {priced} copies priced, the entry says {p}"
        if c["tcg"] is not None:
            assert abs(total - c["tcg"]) < 0.01, f"{rel}: rows add up to {total:.2f}, the entry says {c['tcg']}"
        priced_rows = sorted((line[0] for line in lines if line[0] is not None), reverse=True)
        assert tops == priced_rows[:4], f"{rel}: top_cards {tops} are not the dearest rows {priced_rows[:4]}"
        for key, part in (("level", "levels"), ("type", "types"), ("color", "colors")):
            assert _gundam_tally(rows, key) == c[part], f"{rel}: {part} {c[part]} vs the rows {_gundam_tally(rows, key)}"
        colors = {r["color"] for r in rows}
        if fresh and None not in colors:
            assert [x for x in GUNDAM_COLORS if x in colors] == p_cat.get("colors"), \
                f"{did}: catalog colours {p_cat.get('colors')} but its cards are {sorted(colors)}"
    stray = sorted(on_disk - pointed)
    assert PENDING or not stray, f"Gundam card files nothing points at: {stray}"


def test_gundam_history():
    """prices_history.json "gundam": one series per catalog product that has
    had a price, under the deck rules: dates strictly increasing, entries
    {date, tcg, best} (best equal to tcg, TCGplayer Market) or a bare
    {date} when no price is left, and the 90 day window plus one carry in
    entry. The price in force is the live Market price of every product
    observed this run, and none after a day with no price, as
    test_history_matches_prices asks of the decks. Every product with a
    Market price this run also has its weekly history_long.json series once
    the run added a Gundam point (a product with no series is always due
    one); with no Gundam point of the run's day the long history update did
    not run, which only notes, as Magic has no such check."""
    if not (ROOT / "prices_history.json").exists():
        return
    history = load("prices_history.json")
    gh = history.get("gundam")
    block = gundam_block()
    if gh is None:
        if block is not None:
            note_once("prices_history.json has no gundam block yet")
        return
    assert isinstance(gh, dict), "prices_history.json gundam is not an object"
    cat = gundam_by_id()
    ids_must_match("gundam history", extra=set(gh) - set(cat))
    window = history.get("window_days")
    cutoff = (parse_utc(history["updated_at"]).date() - timedelta(days=window + 1)).isoformat() \
        if isinstance(window, int) and history.get("updated_at") else None
    for pid, series in gh.items():
        where = f"gundam history {pid}"
        assert isinstance(series, list) and series, f"{where}: empty or not a list"
        prev = None
        for e in series:
            assert isinstance(e, dict) and isinstance(e.get("date"), str) and _ISO_DAY.fullmatch(e["date"]), \
                f"{where}: bad entry {e!r}"
            date.fromisoformat(e["date"])
            assert prev is None or e["date"] > prev, f"{where}: dates not strictly increasing"
            prev = e["date"]
            assert set(e) in ({"date"}, {"date", "tcg", "best"}), f"{where} {e['date']}: keys {sorted(e)}"
            if "tcg" in e:
                assert num(e["tcg"]) and e["tcg"] > 0 and round(e["tcg"], 2) == e["tcg"] and e["best"] == e["tcg"], \
                    f"{where} {e['date']}: tcg {e['tcg']!r} best {e['best']!r}"
        assert "tcg" in series[0], f"{where}: starts with a bare marker"
        if cutoff:
            old = sum(1 for e in series if e["date"] < cutoff)
            assert old <= 1, f"{where}: {old} entries older than the {window} day window"
    if block is None:
        return
    wrong = []
    for pid, e in (block.get("products") or {}).items():
        if not isinstance(e, dict) or e.get("carried_from") or e.get("status") == "unavailable":
            continue
        last = (gh.get(pid) or [{}])[-1]
        if num(e.get("price_market")):
            if not (num(last.get("tcg")) and abs(last["tcg"] - e["price_market"]) < 0.011):
                wrong.append(f"{pid} tcg {last.get('tcg')} != live Market {e['price_market']}")
        elif e.get("status") == "no-price" and "tcg" in last:
            wrong.append(f"{pid} tcg {last['tcg']} still in force with no TCGplayer price")
    assert not wrong, f"{len(wrong)} Gundam history values differ from prices.json: " + "; ".join(wrong[:5])
    if not (ROOT / "history_long.json").exists():
        return
    weekly = {k[7:]: v for k, v in (load("history_long.json").get("series") or {}).items()
              if k.startswith("gundam:")}
    run_day = parse_utc(load("prices.json")["updated_at"]).date().isoformat()
    took = any(v and v[-1][0] == run_day for v in weekly.values())
    lacking = sorted(pid for pid, e in (block.get("products") or {}).items()
                     if isinstance(e, dict) and not e.get("carried_from") and num(e.get("price_market"))
                     and pid not in weekly)
    if lacking and not took:
        print(f"  note no Gundam weekly point of {run_day}: the long history update did not run for {lacking[:3]}")
        return
    assert not lacking, f"Gundam products priced this run without a history_long.json series: {lacking[:5]}"


def test_gundam_price_vs_msrp():
    """A sealed Gundam price far from its MSRP (a deck's msrp, a box's packs
    times packMsrp, where Bandai published them) is noted, never failed:
    GUNDAM_MSRP_BAND. A note means a wrong product id or a price unit error
    worth a look."""
    block = gundam_block()
    if block is None:
        return
    cat = gundam_by_id()
    for pid, e in (block.get("products") or {}).items():
        p = cat.get(pid) or {}
        msrp = p.get("msrp") or ((p.get("packs") or 0) * (p.get("packMsrp") or 0))  # 0: no MSRP yet
        if num(e.get("price")) and num(msrp) and msrp > 0:
            r = e["price"] / msrp
            lo, hi = GUNDAM_MSRP_BAND
            if not lo <= r <= hi:
                print(f"::warning::Gundam {pid}: ${e['price']:.2f} is {r:.2f} times its MSRP ${msrp:.2f}, "
                      f"outside {lo} to {hi}")


# ---------------------------------------------------------------------------
# Page shell (--page): index.html, manifest.webmanifest, sw.js
# ---------------------------------------------------------------------------

class _PageParser(HTMLParser):
    """Inline scripts (raw text, as the browser hashes it), meta tags and
    link tags of a page."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts, self.metas, self.links, self._cur = [], [], [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self._cur = (a, [])
        elif tag == "meta":
            self.metas.append(a)
        elif tag == "link":
            self.links.append(a)

    def handle_endtag(self, tag):
        if tag == "script" and self._cur is not None:
            self.scripts.append((self._cur[0], "".join(self._cur[1])))
            self._cur = None

    def handle_data(self, data):
        if self._cur is not None:
            self._cur[1].append(data)


def _page() -> _PageParser:
    p = _PageParser()
    p.feed((ROOT / "index.html").read_text(encoding="utf-8"))
    p.close()
    return p


def _local_file(ref: str):
    """The repo file a same origin relative reference names, or None for a
    reference to another origin."""
    if re.match(r"^[a-z][a-z0-9+.-]*:|^//", ref, re.I):
        return None
    path = urlsplit(ref).path
    return ROOT / (path[2:] if path.startswith("./") else path.lstrip("/"))


def test_page_csp_script_hash():
    """index.html's Content-Security-Policy allows its inline script by hash
    only, so any edit to the script without a new hash blanks the page in
    every browser. Each executable inline script's sha256 (base64, over the
    text between the tags with newlines normalized as the HTML parser does)
    must be in script-src, and script-src must list no other hash."""
    page = _page()
    csp = [m.get("content") or "" for m in page.metas
           if (m.get("http-equiv") or "").lower() == "content-security-policy"]
    assert len(csp) == 1, f"index.html has {len(csp)} Content-Security-Policy meta tags, expected 1"
    directives = {}
    for part in csp[0].split(";"):
        words = part.split()
        if words:
            directives.setdefault(words[0].lower(), words[1:])
    sources = directives.get("script-src", directives.get("default-src"))
    assert sources is not None, "the CSP has no script-src"
    inline = [body for attrs, body in page.scripts if "src" not in attrs
              and (attrs.get("type") or "text/javascript").lower()
              in ("text/javascript", "application/javascript", "module")]
    assert inline, "index.html has no inline script"
    want = []
    for body in inline:
        text = body.replace("\r\n", "\n").replace("\r", "\n")
        want.append("'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'")
    missing = [w for w in want if w not in sources]
    assert not missing, f"script-src lacks {missing}: update the CSP hash in index.html after editing the script"
    stale = [s for s in sources if s.lower().startswith("'sha") and s not in want]
    assert not stale, f"script-src lists hashes of no inline script: {stale}"


def test_page_offline_assets():
    """Every file the page shell names exists: manifest icons (PNG sizes as
    declared), the service worker's precache list (shell, ASSETS, startup
    JSON), and the page's own icon, manifest and preload links. A missing
    file fails the worker's install (the shell) or quietly drops out of the
    offline cache (the rest)."""
    missing = []
    manifest = strict_loads((ROOT / "manifest.webmanifest").read_text(encoding="utf-8"))
    icons = manifest.get("icons") or []
    assert icons, "manifest.webmanifest lists no icons"
    for icon in icons:
        f = _local_file(icon.get("src") or "")
        if f is None or not f.is_file():
            missing.append(f"manifest icon {icon.get('src')}")
            continue
        size = re.fullmatch(r"(\d+)x(\d+)", icon.get("sizes") or "")
        if f.suffix.lower() == ".png" and size:
            head = f.read_bytes()[:24]
            assert head[:8] == b"\x89PNG\r\n\x1a\n", f"{icon['src']} is not a PNG"
            w, h = struct.unpack(">II", head[16:24])
            assert (w, h) == (int(size[1]), int(size[2])), f"{icon['src']} is {w}x{h}, the manifest says {icon['sizes']}"
    sw = (ROOT / "sw.js").read_text(encoding="utf-8")
    listed = []
    for name in ("SHELL_KEY",):
        m = re.search(rf"\bconst\s+{name}\s*=\s*([\"'])(.*?)\1", sw)
        assert m, f"sw.js has no {name}"
        listed.append(m[2])
    for name in ("ASSETS", "DATA_PRECACHE"):
        m = re.search(rf"\bconst\s+{name}\s*=\s*\[(.*?)\]", sw, re.S)
        assert m, f"sw.js has no {name} list"
        listed += [s for _, s in re.findall(r"([\"'])(.*?)\1", m[1])]
    for ref in listed:
        f = _local_file(ref)
        if f is None or not f.is_file():
            missing.append(f"sw.js precache {ref}")
    for link in _page().links:
        rel = (link.get("rel") or "").lower().split()
        if {"icon", "apple-touch-icon", "manifest", "preload"} & set(rel) and link.get("href"):
            f = _local_file(link["href"])
            if f is not None and not f.is_file():
                missing.append(f"index.html link {link['href']}")
    assert not missing, f"missing files: {missing}"


# ---------------------------------------------------------------------------
# Post scrape gates (--gate): CI only, right after scrape_prices.py
# ---------------------------------------------------------------------------

def gate_coverage():
    """Floors as shares of the catalog, so a partial loss fails, not just an
    outage, while a catalog edit moves them along with it. Crack and index
    floors count released decks, since a preorder has no decklist yet; the
    box floor counts sets that have had boxes (boxed_sets)."""
    prices = load("prices.json")
    n, released = len(load("decks.json")), released_count()
    # A premium edition adds no card name to the index (same decklist as its
    # regular deck), so the index floor counts regular decks only, and so
    # does the crack floor (see `full`).
    released_regular = released_count(regular_only=True)
    wanted_sets = boxed_sets()
    tcg, ck = len(priced("tcgplayer")), len(priced("cardkingdom"))
    crack = prices.get("crack", {})
    decks = decks_by_id()
    # The crack floor too: a premium edition often lacks one vendor's total
    # by nature (the Warhammer 40,000 ones at Card Kingdom), and
    # test_crack_content bounds those entries on their own.
    full = sum(1 for did, c in crack.items() if crack_full(c) and not is_edition(decks.get(did)))
    boxes = set(prices.get("boxes", {})) & box_sets()
    assert (ROOT / "cards_index.json").exists(), "cards_index.json missing"
    index = len(load("cards_index.json").get("cards", {}))
    if any(r.get("cards_file") for rows in prices.get("boxes", {}).values() for r in rows):
        assert (ROOT / "box_index.json").exists(), "box_index.json missing although box rows point at card lists"
    print(f"  coverage: {tcg} TCG, {ck} CK, {full} regular crack entries fully priced of {len(crack)}, "
          f"{len(boxes)}/{len(wanted_sets)} box sets ({len(box_sets())} tracked), {index} index cards "
          f"({n} decks, {released} released, in {len(catalog_sets())} sets)")
    floors = (
        (tcg, math.floor(MIN_TCG_SHARE * n), "TCG prices", f"{n} decks", "TCGCSV matching likely broke"),
        (ck, math.floor(MIN_CK_SHARE * n), "Card Kingdom prices", f"{n} decks", "CK pricing likely broke"),
        (full, math.floor(MIN_CRACK_SHARE * released_regular), "fully priced regular crack entries",
         f"{released_regular} released regular decks", "singles pricing likely broke"),
        (len(boxes), math.floor(MIN_BOX_SET_SHARE * len(wanted_sets)), "box sets",
         f"{len(wanted_sets)} sets that have had boxes", "box pricing likely broke"),
        (index, MIN_INDEX_CARDS_PER_DECK * released_regular, "cards in index",
         f"{released_regular} released regular decks", "reverse index likely broke"),
    )
    for got, floor, what, base, cause in floors:
        assert got >= floor, f"only {got} {what} (floor {floor} for {base}): {cause}"


def gate_fresh_run():
    """prices.json and history were written by this run, not left over."""
    now = datetime.now(timezone.utc)
    for name in ("prices.json", "prices_history.json"):
        if (ROOT / name).exists() and load(name).get("updated_at"):
            at = parse_utc(load(name)["updated_at"])
            assert now - at <= MAX_RUN_AGE and at <= now + timedelta(minutes=5), \
                f"{name} updated_at {at.isoformat()} is not from this run"


def _fetch_upstream() -> dict:
    """{feed: raw publish date} read live. A feed that cannot be reached, or
    answers with something that is not a date (an error page, a new format),
    is left out with a warning, never an error."""
    import requests
    out = {}
    headers = {"User-Agent": "precon-tracker-ci (freshness check)"}
    reads = (("tcgcsv", TCGCSV_LAST_UPDATED, lambda r: r.text.strip()),
             ("mtgjson", MTGJSON_META, lambda r: r.json()["meta"]["date"]))
    for key, url, read in reads:
        try:
            r = requests.get(url, headers=headers, timeout=20)
            r.raise_for_status()
            raw = read(r)
            feed_time(key, raw)
            out[key] = raw
        except Exception as e:
            print(f"::warning::could not read a publish date from {url}: {type(e).__name__}: {str(e)[:120]}")
    return out


def gate_upstream_fresh():
    """A frozen feed still answers 200, so check its own publish date. Uses the
    scraper's recorded `upstream` block, and asks a feed directly for any date
    the block lacks, holds as null or holds in a form that does not parse
    (test_upstream_dates fails that last case on its own). A stale TCGCSV
    blocks the commit; a stale MTGJSON only warns (see UPSTREAM_FEEDS)."""
    up = {}
    for key, value in (load("prices.json").get("upstream") or {}).items():
        try:
            feed_time(key, value)
            up[key] = value
        except ValueError:
            pass
    if any(not up.get(key) for key, _, _ in UPSTREAM_FEEDS):
        live = _fetch_upstream()
        for key, _, _ in UPSTREAM_FEEDS:
            up[key] = up.get(key) or live.get(key)
    now = datetime.now(timezone.utc)
    for key, max_age, blocking in UPSTREAM_FEEDS:
        raw = up.get(key)
        if not raw:
            print(f"::warning::no publish date for {key}, its freshness is unchecked")
            continue
        age = now - feed_time(key, raw)
        print(f"  upstream {key}: {raw} ({age.total_seconds() / 3600:.0f} h old)")
        if age > max_age:
            msg = f"{key} has not published since {raw}"
            assert not blocking, f"{msg}: refusing to commit frozen prices"
            print(f"::warning::{msg}: crack values and box EV may be stale")
        elif age > timedelta(days=2):
            print(f"::warning::{key} last published {raw}")


def gate_vs_previous(prev_dir: Path):
    """Compare with the last committed run. Previous ids are mapped through
    formerIds, and every count covers only decks and sets that are in
    decks.json now, so a deliberate catalog edit never reads as a drop.
    history_long.json keeps every tracked series with its old points first
    (_history_long_kept)."""
    prev_path = prev_dir / "prices.json"
    if not prev_path.exists():
        print("  no previous prices.json, skipping the drift check")
        return
    prev = _load(prev_path)
    cur = load("prices.json")
    fmap = former_id_map()
    current, sets = set(decks_by_id()), box_sets()
    remap = lambda m: {fmap.get(k, k): v for k, v in m.items() if fmap.get(k, k) in current}
    problems = []

    def no_drop(what, was, now, limit=MAX_COVERAGE_DROP, cause="matching likely broke"):
        if now < was * (1 - limit):
            problems.append(f"{what} fell from {was} to {now}: {cause}")

    for vendor in ("tcgplayer", "cardkingdom"):
        p_map = remap(prev["vendors"].get(vendor, {}))
        c_map = cur["vendors"].get(vendor, {})
        shared = p_map.keys() & c_map.keys()
        no_drop(f"{vendor} priced decks",
                sum(1 for d in shared if num((p_map[d] or {}).get("price"))),
                sum(1 for d in shared if num((c_map[d] or {}).get("price"))))
    p_crack, c_crack = remap(prev.get("crack", {})), cur.get("crack", {})
    no_drop("fully priced crack entries",
            sum(1 for c in p_crack.values() if crack_full(c)),
            sum(1 for d in p_crack if crack_full(c_crack.get(d) or {})), cause="singles pricing likely broke")
    shared = [d for d in p_crack.keys() & c_crack.keys() if crack_best(p_crack[d]) and crack_best(c_crack[d])]
    if len(shared) >= 20:
        m_was = statistics.median(crack_best(p_crack[d]) for d in shared)
        m_now = statistics.median(crack_best(c_crack[d]) for d in shared)
        if abs(m_now / m_was - 1) > MAX_CRACK_MEDIAN_MOVE:
            problems.append(f"median singles value moved from ${m_was:.2f} to ${m_now:.2f} in one run")
    rows = lambda p: sum(len(r) for s, r in p.get("boxes", {}).items() if s in sets)
    no_drop("box rows of tracked sets", rows(prev), rows(cur), cause="box pricing likely broke")
    i_prev = prev_dir / "cards_index.json"
    if i_prev.exists() and (ROOT / "cards_index.json").exists():
        listed = lambda idx, ids: sum(1 for e in (idx.get("cards") or {}).values()
                                      if any(fmap.get(d, d) in ids for d in e.get("decks") or []))
        old_ids = {fmap.get(d, d) for e in (_load(i_prev).get("cards") or {}).values()
                   for d in e.get("decks") or []} & current
        no_drop("index cards of catalog decks", listed(_load(i_prev), old_ids),
                listed(load("cards_index.json"), old_ids), cause="reverse index likely broke")
    h_prev = prev_dir / "prices_history.json"
    if h_prev.exists() and (ROOT / "prices_history.json").exists():
        # Count only recent entries, which both files keep: trimming days past
        # the window then barely moves the count, while a reset (series cut to
        # their last entry, or emptied) still fails.
        h_was, h_now = _load(h_prev), load("prices_history.json")
        last = [s[-1]["date"] for h in (h_now, h_was) for s in (h.get("decks") or {}).values() if s]
        ref = date.fromisoformat(max(last)) if last else datetime.now(timezone.utc).date()
        cutoff = (ref - timedelta(days=HISTORY_COMPARE_DAYS)).isoformat()
        new_migrations = sorted(set(h_now.get("migrations") or []) - set(h_was.get("migrations") or []))
        limit = MAX_HISTORY_DROP_ON_MIGRATION if new_migrations else MAX_HISTORY_DROP
        keep = {"decks": lambda k: fmap.get(k, k) in current,
                "boxes": lambda k: box_key_parts(k)[0] in sets}
        for part in ("decks", "boxes"):
            count = lambda h: sum(1 for k, s in (h.get(part) or {}).items() if keep[part](k)
                                  for e in s if e.get("date", "") >= cutoff)
            no_drop(f"{part} history entries since {cutoff}", count(h_was), count(h_now), limit=limit,
                    cause="history was likely reset" + (f" (this run applied {new_migrations})" if new_migrations else ""))
        if new_migrations:
            print(f"  history migrations applied this run: {new_migrations}")
    l_prev = prev_dir / "history_long.json"
    if l_prev.exists():
        now = load("history_long.json") if (ROOT / "history_long.json").exists() else {}
        problems.extend(_history_long_kept(_load(l_prev), now, current, sets, fmap))
    assert not problems, "; ".join(problems)
    print("  drift vs previous run: ok")


def gate_gundam_vs_previous(prev_dir: Path):
    """The Gundam weekly series against the last committed run: every one
    of a product still in gundam.json is still there and starts with all of
    its old points (update_weekly only appends)."""
    l_prev = prev_dir / "history_long.json"
    if not l_prev.exists():
        return
    ids = set(gundam_by_id())
    was = {k: _history_long_points(v) for k, v in (_load(l_prev).get("series") or {}).items()
           if isinstance(k, str) and k.startswith("gundam:") and k[7:] in ids}
    now = (load("history_long.json").get("series") or {}) if (ROOT / "history_long.json").exists() else {}
    gone = sorted(k for k, pts in was.items() if pts and not _history_long_points(now.get(k)))
    cut = sorted(k for k, pts in was.items() if pts and _history_long_points(now.get(k))
                 and _history_long_points(now.get(k))[:len(pts)] != pts)
    assert not gone and not cut, f"history_long.json Gundam series lost {gone[:5]} or changed old points {cut[:5]}"


def gate_gundam_coverage():
    """Gundam floor: most catalog products have a sealed price this run
    (MIN_GUNDAM_SHARE), and every deck with a verified decklist a singles
    value. Below it the run warns and still commits: a Gundam only problem
    (TCGCSV's Gundam groups down, the Gundam phase failing) never holds back
    the Magic data, and the scraper keeps the last Gundam values meanwhile."""
    cat = gundam_catalog()
    if not cat:
        return
    block = load("prices.json").get("gundam") or {}
    products = block.get("products") or {}
    fresh = sum(1 for p in cat if (products.get(p["id"]) or {}).get("price") is not None
                and not products[p["id"]].get("carried_from"))
    carried = sum(1 for p in cat if (products.get(p["id"]) or {}).get("carried_from"))
    decks = [p["id"] for p in cat if p.get("decklist")]
    valued = sum(1 for d in decks if (block.get("crack") or {}).get(d, {}).get("tcg") is not None)
    floor = math.ceil(MIN_GUNDAM_SHARE * len(cat))
    print(f"  gundam: {fresh} of {len(cat)} products priced this run ({carried} carried), "
          f"{valued} of {len(decks)} decklists valued")
    if fresh < floor:
        print(f"::warning::Gundam: only {fresh} of {len(cat)} products priced this run (floor {floor}); "
              f"TCGCSV's Gundam groups or the Gundam phase likely broke. The Magic data is committed anyway.")
    if valued < len(decks):
        print(f"::warning::Gundam: {len(decks) - valued} of {len(decks)} decklists have no singles value this run")


GATES = (gate_coverage, gate_fresh_run, gate_upstream_fresh, gate_gundam_coverage)


def is_gundam_check(check) -> bool:
    """A Gundam check: named for Gundam (test_gundam_*, gate_gundam_*).
    Shared files are split so a Magic check never reads Gundam data or
    gundam.json, and a Gundam check never reads only Magic data."""
    return "gundam" in check.__name__


def main(argv) -> int:
    global ROOT, PENDING, GUNDAM_ADVISORY
    args = list(argv)
    prev_dir = None
    if "--root" in args:
        i = args.index("--root")
        ROOT = Path(args[i + 1]).resolve()
        del args[i:i + 2]
    if "--previous" in args:
        i = args.index("--previous")
        prev_dir = Path(args[i + 1]).resolve()
        del args[i:i + 2]
    PENDING = "--pending-scrape" in args
    GUNDAM_ADVISORY = "--gundam-advisory" in args or "--gate" in args
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    page = [t for t in tests if t.__name__.startswith("test_page_")]
    data = [t for t in tests if t not in page]
    if "--catalog" in args:
        checks = list(CATALOG_TESTS)
    elif "--page" in args:
        checks = page
    elif "--gate" in args or PENDING:
        # The scrape gate and the pending run check data only; the page
        # shell has its own step in validate.yml.
        checks = data
        if "--gate" in args:
            checks = checks + list(GATES)
            if prev_dir:
                for gate in (gate_vs_previous, gate_gundam_vs_previous):
                    checks.append(lambda gate=gate: gate(prev_dir))
                    checks[-1].__name__ = gate.__name__
    else:
        checks = data + page
    failures = warned = 0
    for t in checks:
        try:
            t()
            print(f"  ok  {t.__name__}")
        except Exception as e:
            if GUNDAM_ADVISORY and is_gundam_check(t):
                # A Gundam only problem: shown on the run summary, while the
                # scrape and the Magic commit go on.
                warned += 1
                print(f"  WARN {t.__name__}: {type(e).__name__}: {e}")
                print(f"::warning::Gundam check {t.__name__} failed (advisory, the Magic data goes on): "
                      f"{type(e).__name__}: {str(e)[:300]}")
                continue
            failures += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(checks) - failures - warned}/{len(checks)} checks passed"
          + (f", {warned} Gundam checks only warned" if warned else ""))
    return failures


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
