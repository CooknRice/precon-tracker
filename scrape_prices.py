"""
Scrape precon prices.

v1.5 changes:
  - Smarter group matching: token-set instead of substring. "Bloomburrow
    Commander" now matches a TCGCSV group named "Commander: Bloomburrow".
  - Distinctive-token fallback: if full token-set match fails (e.g.
    "Strixhaven: School of Mages (Commander 2021)" has too many tokens
    for any group to satisfy), retry on the longest single distinctive
    token.
  - Group-type preference: prefer groups whose name contains "deck" /
    "decks" over those containing "kit". Tarkir Dragonstorm precons land
    on the regular Commander Deck group instead of the Commander Kit
    bundle group (which has no market price in TCGCSV).
  - $5 price floor: reject any product whose Market Price is under $5
    as almost certainly a single card, not a precon. Fixes false matches
    like Limit Break -> "Cloud's Limit Break" and Riders of Rohan ->
    the single card of the same name.
  - Product preference: prefer products whose name contains "deck",
    "kit", or "commander" over bare names — further reduces single-card
    matches even when the price floor doesn't catch them.
"""

import bisect
import gzip
import io
import itertools
import json
import math
import random
import re
import statistics
import sys
import time
import traceback
import urllib.parse
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

TCGCSV_BASE = "https://tcgcsv.com/tcgplayer"
MAGIC_CATEGORY = 1
TIMEOUT = (10, 30)  # (connect, read) seconds per attempt
TCGCSV_UA = "precon-tracker/1.5 (+https://github.com/CooknRice/precon-tracker)"
PRICE_FLOOR = 5.0  # USD; any "deck" priced below this is rejected as a single
HISTORY_DAYS = 90  # calendar days of price history kept per deck and box
# Below this share of the catalog with a TCGPlayer price, a run is treated
# as degraded: the scraper refuses to overwrite an existing good prices.json
# or pollute history. A share, not a count, so removing decks from
# decks.json never makes every later run look degraded (see min_tcg_hits).
MIN_TCG_HIT_SHARE = 0.4


def min_tcg_hits(n_decks: int) -> int:
    """TCGPlayer hits a run needs to count as healthy, for a catalog of
    n_decks: MIN_TCG_HIT_SHARE of it, rounded up. A normal run prices nearly
    every deck, so the floor sits far below it."""
    return max(1, math.ceil(MIN_TCG_HIT_SHARE * n_decks))

# Run time budget. The workflow kills the job at 25 minutes and then commits
# nothing, so the fetch phases share one deadline: every request checks it
# first (budget_left, or a PhaseGuard), so once it passes no phase starts
# another request. The one request in flight can still overrun it by its own
# worst case (4 attempts at TIMEOUT, backoff, capped Retry-After, capped body
# read), about 4 minutes, which leaves room for setup, tests and the commit.
RUN_BUDGET_SECONDS = 15 * 60
REQUEST_MAX_SECONDS = 120   # wall clock cap on reading one response body
RETRY_AFTER_CAP = 10        # seconds; a server's Retry-After is honoured up to this
BREAKER_FAILS = 5           # consecutive failures that end a phase early
# A phase cut short (or failed) keeps the previous run's crack and box values
# for what it did not reach, marked with carried_from, for at most this long.
CARRY_MAX_DAYS = 3

# Tokens to ignore when comparing set names. Common English fillers plus
# Magic-specific noise that appears in different positions across naming
# conventions (decks.json vs TCGCSV groups).
STOPWORDS = {
    "the", "of", "a", "and", "an", "in", "to", "with", "for", "on", "at",
}
# Treated as semi-noise: not required for match, but tracked for scoring.
# "universes"/"beyond" let a deck set ("Assassin's Creed") match its TCGCSV
# group ("Universes Beyond: Assassin's Creed"), which otherwise fails the
# bidirectional token check and silently drops that set's box pricing.
SEMI_NOISE = {"commander", "kit", "deck", "decks", "precon", "starter",
              "universes", "beyond"}


# -------------------------------------------------------------------------
# TCGCSV helpers
# -------------------------------------------------------------------------

def norm(s: str) -> str:
    """Lowercase + strip all non-alphanumeric. For fuzzy product-name match."""
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def tokenize(s: str) -> set:
    """Lowercase, split on non-alphanumeric, drop pure stopwords."""
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if t not in STOPWORDS}


class _CappedRetry(Retry):
    """Retry that honours Retry-After only up to RETRY_AFTER_CAP seconds.
    urllib3 would otherwise sleep for whatever the server asks (up to 6 h)."""

    def get_retry_after(self, response):
        v = super().get_retry_after(response)
        return None if v is None else min(v, RETRY_AFTER_CAP)


def make_session(user_agent: str) -> requests.Session:
    """Session with exponential-backoff retry on transient failures.

    Retries on 429 (rate limit) and 5xx, with backoff 1s, 2s, 4s. urllib3
    honours Retry-After headers, capped at RETRY_AFTER_CAP. Connection errors
    get the same treatment via `connect=` and `read=`.
    """
    session = requests.Session()
    session.headers.update({"User-Agent": user_agent, "Accept": "application/json"})
    retry = _CappedRetry(
        total=4,
        connect=3,
        read=3,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


# ---- Run clock and phase circuit breaker ----

_RUN_DEADLINE: float | None = None


def start_run_clock(budget: float = RUN_BUDGET_SECONDS) -> None:
    global _RUN_DEADLINE
    _RUN_DEADLINE = time.monotonic() + budget


def budget_left() -> float:
    """Seconds left in the run budget (infinite when no clock was started)."""
    return math.inf if _RUN_DEADLINE is None else _RUN_DEADLINE - time.monotonic()


class PhaseGuard:
    """Stops a fetch loop early when the run budget is spent or after
    BREAKER_FAILS failures in a row, so one slow or broken source cannot hold
    the whole job past its timeout. `cut_short` says why it stopped (None
    while the phase runs normally); `trip()` marks a phase that failed.
    A failure passed a `key` (a group or a set) counts once per key, so
    several decks hitting the same broken group or set count as one failure,
    and only failures across distinct keys stop the phase."""

    def __init__(self, name: str, max_fails: int = BREAKER_FAILS):
        self.name = name
        self.max_fails = max_fails
        self.fails = 0
        self.failed_keys: set = set()
        self.cut_short: str | None = None

    def ok(self) -> bool:
        if self.cut_short is None and budget_left() <= 0:
            self.trip("run time budget spent")
        return self.cut_short is None

    def success(self) -> None:
        self.fails = 0

    def failure(self, key=None) -> None:
        if key is not None:
            if key in self.failed_keys:
                return
            self.failed_keys.add(key)
        self.fails += 1
        if self.cut_short is None and self.fails >= self.max_fails:
            self.trip(f"{self.fails} failures in a row")

    def trip(self, reason: str) -> None:
        if self.cut_short is None:
            self.cut_short = reason
            print(f"  {self.name}: stopping early ({reason})", flush=True)


def _finite(v) -> float | None:
    """v as a float when it is a finite number, else None. Upstream JSON can
    carry 1e999 or NaN, which Python reads as inf/nan and a browser cannot."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: an int too large for a float (a 330 digit literal).
        return None
    return f if math.isfinite(f) else None


def _parse_finite_float(s: str) -> float | None:
    return _finite(float(s))


def _parse_finite_int(s: str) -> int | None:
    """JSON integer as an int, or None when no float can hold it (or it is
    past Python's int string length limit), like an out of range float."""
    try:
        n = int(s)
    except ValueError:
        return None
    return n if _finite(n) is not None else None


# Shared by every upstream JSON parse: NaN, Infinity and numbers out of the
# float range (1e999, a 400 digit integer) all read as None.
_FINITE_JSON = {"parse_float": _parse_finite_float, "parse_int": _parse_finite_int,
                "parse_constant": lambda _name: None}


def loads_finite(text) -> object:
    """json.loads that reads NaN, Infinity and out of range numbers as None."""
    return json.loads(text, **_FINITE_JSON)


def _get_body(url: str, session: requests.Session) -> bytes:
    """GET url and return the body, reading it under a wall clock cap.
    TIMEOUT bounds each socket read, not the whole body, so a server that
    drips bytes could otherwise hold a request open indefinitely."""
    started = time.monotonic()
    with session.get(url, timeout=TIMEOUT, stream=True) as r:
        r.raise_for_status()
        # read1 returns whatever one socket read brings, so the clock is
        # checked at least every TIMEOUT seconds; iter_content would block
        # until a whole chunk arrived. urllib3 1.x has no read1.
        read1 = getattr(r.raw, "read1", None)
        chunks = iter(lambda: read1(1 << 16, decode_content=True) or b"", b"") if read1 \
            else r.iter_content(chunk_size=1 << 16)
        body = []
        for chunk in chunks:
            body.append(chunk)
            if time.monotonic() - started > REQUEST_MAX_SECONDS:
                raise TimeoutError(f"{url}: body not read within {REQUEST_MAX_SECONDS}s")
        return b"".join(body)


def fetch_tcgcsv_json(path: str, session: requests.Session) -> dict:
    url = f"{TCGCSV_BASE}/{path}"
    data = loads_finite(_get_body(url, session))
    # Guard against an HTTP-200 non-JSON / wrong-shape body (e.g. a Cloudflare
    # interstitial) sneaking past raise_for_status as valid-but-useless data.
    if not isinstance(data, dict):
        raise ValueError(f"TCGCSV {path}: expected a JSON object, got {type(data).__name__}")
    return data


def load_magic_groups(session: requests.Session) -> list:
    data = fetch_tcgcsv_json(f"{MAGIC_CATEGORY}/groups", session)
    results = data.get("results")
    if not isinstance(results, list):
        raise ValueError("TCGCSV groups: 'results' missing or not a list")
    return results


def score_group(group: dict) -> tuple:
    """Sortable preference score for a group. Higher = more preferred.

    Order of priorities:
      1. Has 'commander' in name (it's a precon group, not a singles set).
      2. Has 'deck' or 'decks' (regular precon, not a Kit/Bundle).
      3. Does NOT have 'kit' (Kits often have no market price in TCGCSV).
      4. Shorter name (more canonical / less specific variant).
    """
    name = (group.get("name") or "").lower()
    has_cmdr = "commander" in name
    has_deck = "deck" in name  # matches both "deck" and "decks"
    has_kit = "kit" in name
    return (has_cmdr, has_deck, not has_kit, -len(name))


# Deck set name -> TCGCSV groupId, for sets the token rules can't resolve.
# Checked before any matching, and ignored if the group ever disappears.
GROUP_OVERRIDES = {
    # The 2021 Strixhaven precons live in group 'Commander 2021' (C21), whose
    # name shares no word with ours but the year. Without this the token
    # fallback once picked the 2026 'Commander: Secrets of Strixhaven' group.
    "Strixhaven: School of Mages (Commander 2021)": 2801,
}
# A group first published this many days AFTER the decks came out is a later
# release, however well the names match (Strixhaven 2021 vs 2026). Only that
# direction is checked: an older group can gain products later (the Foundations
# Commander decks of 2026 sit in the 2024 'Commander: Foundations' group).
GROUP_MAX_DAYS_AFTER_RELEASE = 90
_YEAR_RE = re.compile(r"^(19|20)\d\d$")


def _days_after(later: str | None, earlier: str | None) -> int | None:
    """Days from `earlier` to `later` (ISO dates or datetimes); None if unusable."""
    try:
        dl = datetime.fromisoformat((later or "")[:10])
        de = datetime.fromisoformat((earlier or "")[:10])
    except ValueError:
        return None
    return (dl - de).days


def _group_matches_pins(group: dict, pins: set) -> bool:
    """A pin (a year like '2021', or a set code written in parentheses) must
    appear in the group's name or be its set code."""
    if not pins:
        return True
    name_tokens = tokenize(group.get("name") or "")
    abbr = (group.get("abbreviation") or "").lower()
    return all(p in name_tokens or p == abbr for p in pins)


def pick_group_for_set(groups: list, deck_set: str,
                       release_date: str | None = None) -> dict | None:
    """Token set group matching with release guards and fallbacks.

    Order: explicit override, then strict token containment, then the
    parenthetical alone ('(Commander 2021)'), then the longest distinctive
    token. Every pass honours two release guards so a newer set that reuses a
    word cannot win: pinned tokens (a year, or a set code in parentheses) must
    appear in the group, and when `release_date` is known the group must not
    have been published more than GROUP_MAX_DAYS_AFTER_RELEASE days after it.
    """
    override = GROUP_OVERRIDES.get(deck_set)
    if override is not None:
        for g in groups:
            if g.get("groupId") == override:
                return g

    deck_tokens = tokenize(deck_set)
    if not deck_tokens:
        return None

    paren = " ".join(re.findall(r"\(([^)]*)\)", deck_set or ""))
    pins = {t for t in deck_tokens if _YEAR_RE.match(t)}
    pins |= tokenize(paren) - SEMI_NOISE

    def in_release(g: dict) -> bool:
        if not _group_matches_pins(g, pins):
            return False
        gap = _days_after(g.get("publishedOn"), release_date)
        return gap is None or gap <= GROUP_MAX_DAYS_AFTER_RELEASE

    def containing(required: set) -> list:
        return [(score_group(g), g) for g in groups
                if required.issubset(tokenize(g.get("name") or "")) and in_release(g)]

    # Required tokens are everything that isn't pure noise. We'll require
    # all of these to appear in the group's name token set.
    required = deck_tokens - SEMI_NOISE
    if not required:
        # Set name is nothing but noise words (e.g. "Starter Commander
        # Decks" -> {starter, decks, commander}, all SEMI_NOISE). Don't give
        # up — fall back to the full token set so a same-named group can
        # still match instead of silently dropping the whole set's pricing.
        required = deck_tokens

    # First pass: full token-set containment.
    candidates = containing(required)

    # Second pass: the parenthetical names the precon product on its own
    # ("Strixhaven: School of Mages (Commander 2021)" -> "Commander 2021").
    if not candidates and paren:
        paren_tokens = tokenize(paren)
        candidates = containing((paren_tokens - SEMI_NOISE) or paren_tokens)

    # Fallback: strict containment failed (often because decks.json set
    # name has more tokens than the canonical TCGCSV name). Try the single
    # longest distinctive token (>=5 chars), still inside the release guards.
    if not candidates:
        long_tokens = sorted([t for t in required if len(t) >= 5 and t not in pins],
                             key=len, reverse=True)
        for token in long_tokens:
            for g in groups:
                if token in (g.get("name") or "").lower() and in_release(g):
                    candidates.append((score_group(g), g))
            if candidates:
                break

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


# Words that make a listing a DIFFERENT product from the plain precon deck.
# A marker only disqualifies when the product has it and the deck's own name
# does not, so a deck really called "... Jumpstart ..." still finds itself.
PRODUCT_KIND_MARKERS = (
    "collector", "game edition", "minimal packaging", "deluxe", "deck only",
    "prerelease", "sample", "display commander", "thick stock", "art series",
    "gift", "brawl", "jumpstart", "booster", "surge foil", "extended art",
)


def is_same_product_kind(deck_name: str, product_name: str) -> bool:
    """True when a listing looks like the same kind of product as the deck."""
    p = (product_name or "").lower()
    d = (deck_name or "").lower()
    return not any(m in p and m not in d for m in PRODUCT_KIND_MARKERS)


# Premium editions in decks.json (SPEC_ce.md): an entry with edition
# "collector" is the Collector's Edition of the regular deck its regularId
# names, one with edition "game" its Game Edition (the FINAL FANTASY VII
# Limit Break deck sold with a promo card and a code for the video game).
# Its name is that deck's name plus EDITION_SUFFIX[edition]. Vendors and
# MTGJSON spell the edition in other places of the name ("Star Trek
# Collector's Edition Commander Deck - Klingon Fury", "... - Klingon Fury
# (Collector's Edition)", "... - Limit Break - Game Edition"), so matching
# takes the regular deck's name and requires EDITION_MARK[edition] in the
# listing, while a regular deck keeps rejecting both.
COLLECTOR = "collector"
GAME = "game"
COLLECTOR_SUFFIX = " Collector's Edition"
COLLECTOR_MARK = "collectorsedition"  # norm("Collector's Edition")
EDITION_SUFFIX = {COLLECTOR: COLLECTOR_SUFFIX, GAME: " Game Edition"}
EDITION_MARK = {COLLECTOR: COLLECTOR_MARK, GAME: "gameedition"}  # norm of the suffix


def deck_edition(deck: dict | None) -> str | None:
    """'collector' or 'game' for a premium edition entry of decks.json, else
    None (a regular deck, or an edition this scraper does not know)."""
    ed = (deck or {}).get("edition")
    return ed if ed in EDITION_SUFFIX else None


def regular_deck_name(deck: dict, deck_by_id: dict | None = None) -> str:
    """The name vendors list a deck under: for a premium edition the name of
    its regular deck (regularId), else the deck's own name."""
    edition = deck_edition(deck)
    if edition is None:
        return deck["name"]
    reg = (deck_by_id or {}).get(deck.get("regularId"))
    if reg and reg.get("name"):
        return reg["name"]
    name, suffix = deck["name"], EDITION_SUFFIX[edition]
    return name[:-len(suffix)] if name.endswith(suffix) else name


def is_collector_listing(name: str) -> bool:
    """Does a listing or decklist name say Collector's Edition?"""
    return COLLECTOR_MARK in norm(name)


def is_edition_listing(name: str, edition: str) -> bool:
    """Does a listing or decklist name say this premium edition ('collector'
    or 'game')?"""
    return EDITION_MARK[edition] in norm(name)


def pick_product_for_deck(
    products: list, deck_name: str, prices: dict | None = None,
    edition: str | None = None,
) -> dict | None:
    """Find the product that's most likely a precon deck, not a single card.

    When `prices` is supplied, products with a real listed price beat
    products with no price — and full "Commander Deck" SKUs beat the
    smaller "Commander Kit" SKUs that often have no market price.
    With edition "collector" or "game", `deck_name` is the regular deck's
    name and only a product whose name says that edition (Collector's
    Edition, Game Edition) can match; every other premium marker still
    rules a product out, so the two editions never take each other's SKU.
    """
    deck_norm = norm(deck_name)
    if not deck_norm:
        return None
    mark = EDITION_MARK.get(edition)
    kind_name = deck_name + EDITION_SUFFIX[edition] if mark else deck_name

    candidates = []
    for p in products:
        pname = p.get("name") or ""
        pnorm = norm(pname)
        if deck_norm not in pnorm:
            continue
        if mark and mark not in pnorm:
            continue
        # A Collector's Edition, Game Edition, Minimal Packaging or Deluxe Kit
        # SKU is a different product at a different price. Never let one stand
        # in for the regular deck, even on a day the regular SKU has no price
        # row: an unpriced regular deck must read 'no price', not 3x the price.
        # A premium edition entry likewise never takes the regular SKU.
        if not is_same_product_kind(kind_name, pname):
            continue

        is_exact = (deck_norm == pnorm)
        pname_lower = pname.lower()
        # Hint that this is a precon, not a bare card with the same name.
        is_precon_named = any(
            kw in pname_lower for kw in ("deck", "kit", "precon", "commander", "bundle")
        )

        # Bundles (Case/Bundle/Set-of) are tracked separately; never pick
        # them as the single-deck match.
        is_bundle = any(
            kw in pname_lower for kw in (" case", "bundle", "set of", "5-pack", "5 pack", "all decks", "deck set")
        )
        if is_bundle:
            continue

        # Score the product type: prefer "Deck" over "Kit" because
        # Commander Decks are the canonical precon and Kits often have
        # no market price (and are a different cheaper product).
        is_deck = "deck" in pname_lower
        is_kit_only = "kit" in pname_lower and not is_deck

        # Price signals — needs a row in `prices` to evaluate.
        has_any_price = False
        passes_floor = True
        if prices is not None:
            row = prices.get(p.get("productId"))
            if row:
                market = row.get("marketPrice")
                low = row.get("lowPrice")
                mid = row.get("midPrice")
                # Any one of these counts; we'll fall back at read time too.
                has_any_price = any(v is not None for v in (market, low, mid))
                effective = market if market is not None else (low if low is not None else mid)
                if effective is not None and effective < PRICE_FLOOR:
                    passes_floor = False

        # Sortable score (higher first):
        #   - is precon named (deck/kit/commander/bundle), ranked above price
        #     so a priced single card with the deck's name ("Wibbly-wobbly,
        #     Timey-wimey (Surge Foil)") never beats an unpriced deck SKU
        #   - not a kit-only (prefer real Deck SKU)
        #   - has any price (don't pick a price-less SKU when one is priced)
        #   - passes floor (single-card sanity check)
        #   - is exact name match
        #   - shorter name
        score = (
            is_precon_named,
            not is_kit_only,
            has_any_price,
            passes_floor,
            is_exact,
            -len(pname),
        )
        candidates.append((score, p))

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


# Words a bundle name may add beyond the set's own name without pointing at a
# different release ("Commander Deck Case", "[Set of 5]", "Display").
BUNDLE_NAME_WORDS = {
    "case", "display", "set", "of", "bundle", "deck", "decks", "commander",
    "collection", "complete", "all", "pack", "two", "three", "four", "five",
    "universes", "beyond",
}
# A bundle whose contents we cannot verify must cost about what one of each
# deck costs; a case holding two of each lands near twice the members' total.
BUNDLE_UNVERIFIED_PRICE_BAND = (0.5, 1.3)


def bundle_is_same_release(bundle_name: str, set_name: str, group_name: str = "",
                           deck_names: list | None = None) -> bool:
    """Every distinctive word of a bundle's name must come from our set, its
    TCGCSV group or our deck names. 'Secrets of Strixhaven Commander Deck
    Case' fails for the 2021 set because 'secrets' appears in none of them."""
    allowed = tokenize(set_name) | tokenize(group_name)
    for n in deck_names or []:
        allowed |= tokenize(n)
    extra = tokenize(bundle_name) - BUNDLE_NAME_WORDS - SEMI_NOISE
    extra = {t for t in extra if not re.fullmatch(r"\d", t)}  # 'Set of 5'
    return extra.issubset(allowed)


def find_bundle_in_products(products: list, set_name: str, prices: dict | None = None,
                            deck_count: int | None = None, member_total: float | None = None,
                            contents: dict | None = None, group_name: str = "",
                            deck_names: list | None = None,
                            edition: str | None = None) -> tuple | None:
    """Pick the product that holds exactly one of each deck in the set.

    Candidates are multi deck SKUs (Set of N, Case, Display, Bundle) from the
    same release, never a premium edition. With edition "collector" it is the
    other way round for Collector's Edition: only a product whose name says
    Collector's Edition, and whose MTGJSON contents (when known) are all
    Collector's Edition decks, can match; `deck_names` are then the names of
    the Collector's Edition entries. A candidate is attached only when
    its deck count equals `deck_count`, checked in this order:
      1. MTGJSON sealed contents (`contents`: TCGplayer id -> {deck: count}),
         which must list each deck exactly once and name most of our decks;
      2. a count in the name ('Set of 5', 'All 4');
      3. otherwise its price must sit near `member_total` (one of each).
    Among valid candidates a verified count beats the price check, a Market
    price beats a Low/Mid fallback, a real 'Set of N' beats a case, then the
    cheaper product wins. Returns (product, contents_source) or None.
    """
    BUNDLE_KEYWORDS = ("commander deck case", "commander kit case", "deck case",
                       "decks bundle", "deck bundle", "deck set", "set of",
                       "all decks", "5-pack", "5 pack", "all 5", "all 4",
                       "complete set", "commander collection", "deck display")
    EXCLUDE_KEYWORDS = ("token", "sleeve", "playmat", "binder", "deck box", "card box",
                        "display commander", "thick stock")
    PREMIUM_KEYWORDS = ("collector", "game edition", "minimal packaging", "deluxe", "gift",
                        "starter kit")
    collector = edition == COLLECTOR
    if collector:
        PREMIUM_KEYWORDS = tuple(k for k in PREMIUM_KEYWORDS if k != "collector")
    prices = prices or {}
    contents = contents or {}

    candidates = []
    for p in products:
        name = (p.get("name") or "")
        nl = name.lower()
        pid = p.get("productId")
        if any(x in nl for x in EXCLUDE_KEYWORDS) or any(x in nl for x in PREMIUM_KEYWORDS):
            continue
        if collector and not is_collector_listing(name):
            continue
        # Must look like a multi deck bundle, not a single deck.
        if not (pid in contents or any(k in nl for k in BUNDLE_KEYWORDS)):
            continue
        if not bundle_is_same_release(name, set_name, group_name, deck_names):
            continue
        row = prices.get(pid) or {}
        market, low, mid = row.get("marketPrice"), row.get("lowPrice"), row.get("midPrice")
        eff = market if market is not None else (low if low is not None else mid)
        if eff is None:
            continue
        held = contents.get(pid)
        claimed = _bundle_claimed_count(name)
        if held is not None:
            source = "mtgjson"
            ok = deck_count is not None and sum(held.values()) == deck_count and max(held.values()) == 1
            if ok and collector:
                ok = all(is_collector_listing(h) for h in held)
            # The decks inside must be ours: at least half of our deck names
            # must appear (tolerates a misspelt catalog name, rejects the
            # Assassin's Creed Starter Kit, whose two decks are not ours).
            if ok and deck_names:
                found = sum(1 for dn in deck_names if any(norm(dn) in norm(h) for h in held))
                ok = found * 2 >= len(deck_names)
        elif claimed is not None:
            source = "name"
            ok = claimed == deck_count
        else:
            source = "price"
            lo, hi = BUNDLE_UNVERIFIED_PRICE_BAND
            ok = bool(member_total) and lo <= eff / member_total <= hi
        if not ok:
            continue
        score = (source != "price", market is not None, "set of" in nl, -float(eff), -len(name))
        candidates.append((score, p, source))

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1], candidates[0][2]


def _bundle_claimed_count(name: str) -> int | None:
    """If a bundle name advertises how many decks it holds ('Set of 5',
    'All 4', '5-pack', 'Set of Two'), return that count so the bundle pass can
    check it matches the decks we actually have. None when not stated."""
    low = (name or "").lower()
    words = {"two": 2, "three": 3, "four": 4, "five": 5}
    m = re.search(r"set of (two|three|four|five)\b", low)
    if m:
        return words[m.group(1)]
    m = re.search(r"set of (\d+)|all (\d+)|(\d+)\s*[- ]?pack", low)
    if m:
        for g in m.groups():
            if g:
                return int(g)
    return None


def sealed_deck_contents(setlist: list) -> dict:
    """TCGplayer product id -> {deck product name: count} for every MTGJSON
    sealed product made only of precon decks (a Set of N, a Display, a Case).
    Nested products are expanded ('Display' = 2 x 'Set of 2'). Products that
    also hold boosters or other sealed goods are left out."""
    by_uuid = {}
    for st in setlist or []:
        for sp in st.get("sealedProduct") or []:
            if sp.get("uuid"):
                by_uuid[sp["uuid"]] = sp

    def decks_in(sp: dict, depth: int = 0) -> dict | None:
        if sp.get("category") == "deck":
            return {sp.get("name") or sp.get("uuid"): 1}
        if depth > 3:
            return None
        c = sp.get("contents") or {}
        if any(c.get(k) for k in ("pack", "card", "variable")):
            return None
        out: dict = {}
        for d in c.get("deck") or []:
            out[d.get("name")] = out.get(d.get("name"), 0) + 1
        for ch in c.get("sealed") or []:
            child = by_uuid.get(ch.get("uuid"))
            sub = decks_in(child, depth + 1) if child else None
            if not sub:
                return None
            for k, v in sub.items():
                out[k] = out.get(k, 0) + v * (ch.get("count") or 1)
        return out or None

    result = {}
    for sp in by_uuid.values():
        pid = (sp.get("identifiers") or {}).get("tcgplayerProductId")
        if not pid or sp.get("category") == "deck":
            continue
        held = decks_in(sp)
        if held and sum(held.values()) >= 2:
            try:
                result[int(pid)] = held
            except (TypeError, ValueError):
                continue
    return result


def flatten_prices(price_results: list) -> dict:
    """Reduce TCGCSV price rows to one record per productId. Prefer 'Normal'.
    Prices that are not finite numbers (a string, an overflow) become None."""
    by_pid: dict[int, dict] = {}
    for row in price_results:
        pid = row.get("productId") if isinstance(row, dict) else None
        if pid is None:
            continue
        row = dict(row, **{k: _finite(row.get(k)) for k in ("marketPrice", "lowPrice", "midPrice")})
        existing = by_pid.get(pid)
        if existing is None:
            by_pid[pid] = row
            continue
        if row.get("subTypeName") == "Normal" and existing.get("subTypeName") != "Normal":
            by_pid[pid] = row
    return by_pid


def tcg_product_url(product_id: int, product_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (product_name or "").lower()).strip("-")
    return f"https://www.tcgplayer.com/product/{product_id}/magic-{slug}" if slug else f"https://www.tcgplayer.com/product/{product_id}"


def tcg_search_url(name: str) -> str:
    return f"https://www.tcgplayer.com/search/magic/product?q={urllib.parse.quote(name or '')}"


def ck_search_url(name: str) -> str:
    return (f"https://www.cardkingdom.com/catalog/search?filter%5Bname%5D="
            f"{urllib.parse.quote(name or '')}&filter%5Btab%5D=product")


# The one host each vendor's links may use. A link anywhere else (a Card
# Kingdom API path that resolves off site, a scheme other than https, user
# info before the host) is replaced by that vendor's search link, so
# prices.json never sends a buyer to a third party. The page checks again.
# The rule is the CI gate's on_host (test_data_integrity.py), character set
# included: a link kept here that the gate rejected would block every run.
VENDOR_HOSTS = {"tcgplayer": "www.tcgplayer.com", "cardkingdom": "www.cardkingdom.com"}
_URL_CHARS = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]!$&'()*+,;=%]+")


def vendor_url_ok(url, vendor: str) -> bool:
    """Is `url` an https link whose host part is exactly `vendor`'s host
    (VENDOR_HOSTS), with no port, user info or other spelling? Only plain URL
    characters are allowed ('@' is not), so no space, backslash or control
    character can make a browser read a different host than Python does."""
    if not isinstance(url, str) or not _URL_CHARS.fullmatch(url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc == VENDOR_HOSTS[vendor]


def enforce_vendor_hosts(output: dict, decks: list) -> int:
    """Replace every vendor link in a prices.json `output` that fails
    vendor_url_ok with the vendor's search link for the same item, in place
    (carried values included). Returns how many links it replaced."""
    names = {d["id"]: d.get("name") or "" for d in decks}
    fixed = 0

    def check(rec: dict, key: str, vendor: str, name: str) -> None:
        nonlocal fixed
        if not isinstance(rec, dict) or rec.get(key) is None or vendor_url_ok(rec[key], vendor):
            return
        print(f"  links: {vendor} link for {name!r} is off site, using search: {rec[key]!r}", flush=True)
        rec[key] = tcg_search_url(name) if vendor == "tcgplayer" else ck_search_url(name)
        fixed += 1

    vendors = output.get("vendors") or {}
    for did, rec in (vendors.get("tcgplayer") or {}).items():
        check(rec, "url", "tcgplayer", names.get(did, did))
    for did, rec in (vendors.get("cardkingdom") or {}).items():
        check(rec, "url", "cardkingdom", names.get(did, did))
    for b in (output.get("bundles") or {}).values():
        check(b, "url", "tcgplayer", (b or {}).get("name") or "")
    for set_name, rows in (output.get("boxes") or {}).items():
        for r in rows or []:
            label = (r or {}).get("name") or set_name
            check(r, "url", "tcgplayer", label)
            check(r, "ck_url", "cardkingdom", label)
    return fixed


def fetch_all_tcgcsv(decks: list, shared: dict | None = None) -> tuple[dict, dict]:
    """Returns (per_deck_results, bundles_by_set).

    bundles_by_set maps set name → bundle info (price/url/deck_ids/etc.)
    A bundle is a "Commander Deck Case" / "Set of N" SKU that contains
    every precon from the same set.
    When `shared` is a dict, it receives the groups list ("groups") and the
    fetched groups by groupId ("group_cache"), so the box phase reuses them
    instead of downloading them again.
    """
    session = make_session(TCGCSV_UA)

    print("Loading TCGCSV Magic groups list...", flush=True)
    try:
        groups = load_magic_groups(session)
    except Exception as e:
        print(f"  FATAL: couldn't load groups list: {e}", flush=True)
        groups = []
    # Zero groups => the source is down/blocked; abort before we produce a file
    # full of no-match decks (the coverage gate would refuse it anyway, but
    # failing here is louder and avoids wasted downstream work).
    if not groups:
        raise SystemExit("Aborting: TCGCSV returned 0 Magic groups (source down or blocked).")
    print(f"  {len(groups)} Magic groups loaded\n", flush=True)

    group_cache: dict[int, dict] = {}
    if shared is not None:
        shared["groups"] = groups
        shared["group_cache"] = group_cache
    guard = PhaseGuard("TCGCSV")

    def ensure_group(group: dict) -> dict:
        gid = group["groupId"]
        cached = group_cache.get(gid)
        # Reuse only SUCCESSFUL results. A cached error is NOT reused, so a
        # transient failure on one deck's pass doesn't permanently zero the
        # group for every later deck/bundle that needs it — they retry.
        if cached is not None and not cached.get("error"):
            return cached
        if not guard.ok():
            return {"name": group.get("name"), "products": [], "prices": {},
                    "error": f"skipped: {guard.cut_short}"}
        # Fetch products and prices independently so a price-only failure
        # still yields product data (and vice versa).
        result = {"name": group.get("name"), "products": [], "prices": {}, "error": None}
        errs = []
        try:
            result["products"] = fetch_tcgcsv_json(f"{MAGIC_CATEGORY}/{gid}/products", session).get("results", [])
        except Exception as e:
            errs.append(f"products: {e}")
        try:
            # The budget can run out during the products request.
            if budget_left() <= 0:
                raise TimeoutError("run time budget spent")
            result["prices"] = flatten_prices(fetch_tcgcsv_json(f"{MAGIC_CATEGORY}/{gid}/prices", session).get("results", []))
        except Exception as e:
            errs.append(f"prices: {e}")
        if errs:
            result["error"] = "; ".join(errs)
            guard.failure(gid)
        else:
            guard.success()
        time.sleep(0.3 + random.uniform(0, 0.2))  # jittered politeness
        group_cache[gid] = result
        return result

    # Earliest release date per set: the release guard in pick_group_for_set.
    release_by_set: dict[str, str] = {}
    for d in decks:
        rd = d.get("releaseDate")
        if rd and (d.get("set", "") not in release_by_set or rd < release_by_set[d.get("set", "")]):
            release_by_set[d.get("set", "")] = rd

    results: dict[str, dict] = {}
    deck_by_id = {d["id"]: d for d in decks}
    for i, deck in enumerate(decks, 1):
        deck_id = deck["id"]
        deck_name = deck["name"]
        deck_set = deck.get("set", "")
        edition = deck_edition(deck)

        fallback_url = tcg_search_url(deck_name)
        base = {
            "price": None, "price_low": None,
            "url": fallback_url,
            "status": "unknown",
            "snippet": None,
        }

        group = pick_group_for_set(groups, deck_set, release_by_set.get(deck_set))
        if not group:
            base["status"] = "tcgcsv-no-group-match"
            base["snippet"] = f"set={deck_set}"
            results[deck_id] = base
            print(f"[{i:3}/{len(decks)}] {deck_name:<36} TCG ------  (no group for '{deck_set}')", flush=True)
            continue

        gc = ensure_group(group)
        if gc.get("error"):
            base["status"] = "tcgcsv-group-error"
            base["snippet"] = (gc["error"] or "")[:100]
            results[deck_id] = base
            print(f"[{i:3}/{len(decks)}] {deck_name:<36} TCG ------  (group fetch error)", flush=True)
            continue

        product = pick_product_for_deck(gc["products"], regular_deck_name(deck, deck_by_id),
                                        gc["prices"], edition)
        if not product:
            base["status"] = "tcgcsv-no-product-match"
            base["snippet"] = f"group={gc['name']}"
            results[deck_id] = base
            print(f"[{i:3}/{len(decks)}] {deck_name:<36} TCG ------  (no product in '{gc['name']}')", flush=True)
            continue

        pid = product["productId"]
        price_row = gc["prices"].get(pid) or {}
        market = price_row.get("marketPrice")
        low = price_row.get("lowPrice")
        mid = price_row.get("midPrice")
        url = tcg_product_url(pid, product.get("name", ""))

        # Effective price: prefer marketPrice; fall back to lowPrice (the
        # cheapest currently-listed copy), then midPrice. Some newer or
        # niche products (e.g. Tarkir Dragonstorm Commander Kits) have no
        # marketPrice yet but plenty of low/mid pricing.
        effective_price = market if market is not None else (low if low is not None else mid)
        price_source = "Market" if market is not None else ("Low" if low is not None else ("Mid" if mid is not None else None))

        # Price-floor sanity check: precons are never < $5. If the matched
        # product is, we almost certainly hit a single card with the same
        # name (e.g. "Cloud's Limit Break" instead of the Limit Break deck).
        if effective_price is not None and effective_price < PRICE_FLOOR:
            results[deck_id] = {
                "price": None, "price_low": None,
                "url": fallback_url,
                "status": "tcgcsv-likely-single",
                "snippet": f"rejected: {product.get('name')} ({price_source} ${float(effective_price):.2f})",
            }
            print(f"[{i:3}/{len(decks)}] {deck_name:<36} TCG ------  (rejected ${float(effective_price):.2f}: likely single card)", flush=True)
            continue

        if effective_price is not None:
            results[deck_id] = {
                "price": float(effective_price),
                "price_low": float(low) if low is not None else None,
                "price_source": price_source,  # "Market" | "Low" | "Mid"
                "url": url,
                "status": "ok" if price_source == "Market" else f"ok-{price_source.lower()}-fallback",
                "snippet": product.get("name"),
            }
            low_str = f" / low ${float(low):.2f}" if low and price_source != "Low" else ""
            print(f"[{i:3}/{len(decks)}] {deck_name:<36} TCG ${float(effective_price):>6.2f}  ({price_source}{low_str})", flush=True)
        else:
            results[deck_id] = {
                "price": None, "price_low": None,
                "url": url,
                "status": "tcgcsv-no-price",
                "snippet": product.get("name"),
            }
            print(f"[{i:3}/{len(decks)}] {deck_name:<36} TCG ------  (no price data)", flush=True)

    # ----------------------------------------------------------------
    # Bundle pass: for each set with 2+ of our decks, find the SKU that
    # holds exactly one of each deck (see find_bundle_in_products) and
    # price it. Savings are filled in later by price_bundles(), once the
    # Card Kingdom prices are known.
    # ----------------------------------------------------------------
    print("\n=== Phase 1b: TCGPlayer set bundles ===", flush=True)
    bundles: dict[str, dict] = {}
    # One bundle per set and edition: the regular decks of a set, then (after
    # every regular bundle) its Collector's Editions, so a case of
    # Collector's Editions is never compared with the regular decks. A Game
    # Edition is in no bundle: its case holds copies of that one deck.
    deck_ids_by_set: dict[tuple, list] = {}
    for edition in (None, COLLECTOR):
        for d in decks:
            if deck_edition(d) == edition:
                deck_ids_by_set.setdefault((d.get("set", ""), edition), []).append(d["id"])

    # MTGJSON's sealed product contents say exactly how many of which deck a
    # bundle SKU holds. Optional: without it the name and price checks apply.
    contents: dict = {}
    try:
        if budget_left() <= 0:
            raise TimeoutError("run time budget spent")
        contents = sealed_deck_contents(_get_setlist(make_session(TCGCSV_UA)))
        print(f"  {len(contents)} multi deck products with MTGJSON contents", flush=True)
    except Exception as e:
        print(f"  bundle contents unavailable (not fatal): {e}", flush=True)

    for (set_name, edition), deck_ids in deck_ids_by_set.items():
        if len(deck_ids) < 2:
            continue  # bundles only make sense for sets with multiple precons
        group = pick_group_for_set(groups, set_name, release_by_set.get(set_name))
        if not group:
            continue
        gc = group_cache.get(group["groupId"]) or ensure_group(group)
        if gc.get("error"):
            continue
        member_prices = [results.get(did, {}).get("price") for did in deck_ids]
        member_total = sum(member_prices) if all(p is not None for p in member_prices) else None
        picked = find_bundle_in_products(
            gc["products"], set_name, gc["prices"], len(deck_ids), member_total,
            contents, gc.get("name") or "", [deck_by_id[did]["name"] for did in deck_ids],
            edition)
        label = f"{set_name}, Collector's Edition" if edition else set_name
        if not picked:
            print(f"  [{label}] no bundle holding one of each of our {len(deck_ids)} decks", flush=True)
            continue
        bundle_product, contents_source = picked
        bpid = bundle_product["productId"]
        prow = gc["prices"].get(bpid) or {}
        market = prow.get("marketPrice")
        low = prow.get("lowPrice")
        mid = prow.get("midPrice")
        eff = market if market is not None else (low if low is not None else mid)
        src = "Market" if market is not None else ("Low" if low is not None else "Mid")
        bundle_id = re.sub(r"[^a-z0-9]+", "-", set_name.lower()).strip("-") \
            + ("-collectors-edition" if edition else "") + "-bundle"
        bundles[bundle_id] = {
            "name": bundle_product.get("name"),
            "set": set_name,
            **({"edition": edition} if edition else {}),
            "deck_ids": deck_ids,
            "deck_count": len(deck_ids),
            # As for decks and boxes: price is TCGplayer Market (or the
            # fallback price_source names) and price_low the lowest listing;
            # price_bundles works out the price a buyer can pay from both.
            "price": float(eff),
            "price_low": float(low) if low is not None else None,
            "price_source": src,
            "contents_source": contents_source,  # "mtgjson" | "name" | "price"
            "individual_total": None,
            "savings": None,
            "url": tcg_product_url(bpid, bundle_product.get("name", "")),
            "snippet": bundle_product.get("name"),
        }
        print(f"  [{label}] {bundle_product.get('name')} → ${eff:.2f} ({contents_source})", flush=True)

    print(f"\nFound {len(bundles)} set bundle{'s' if len(bundles) != 1 else ''}", flush=True)
    return results, bundles


# -------------------------------------------------------------------------
# Crack value (sum of singles) via MTGJSON decklists + AllPricesToday
# -------------------------------------------------------------------------
# We price every card in each deck at Near Mint retail, from BOTH TCGPlayer
# and Card Kingdom. One source (MTGJSON AllPricesToday), one condition basis
# (retail = NM), so the two vendor totals are directly comparable.

MTGJSON_BASE = "https://mtgjson.com/api/v5"
ALLPRICES_URL = f"{MTGJSON_BASE}/AllPricesToday.json.gz"
# TCGPlayer has no buylist in MTGJSON, so we estimate the "crack to sell"
# value at this fraction of TCG retail (typical net after marketplace/direct
# fees and the buyer discount). Card Kingdom uses its REAL buylist instead.
TCG_SELL_RATE = 0.70
# A vendor's singles total (crack tcg, cardkingdom) and its sell figure
# (sell_tcg, sell_cardkingdom) are published only when that vendor prices at
# least this share of the deck's card copies; below it they are null. A
# partial total reads as a cheap deck: MTGJSON maps Card Kingdom prices to
# only 2 of the 100 surge foil cards of each Warhammer 40,000 Collector's
# Edition, which made a $552 deck show $27 of singles. A nonfoil basic
# land copy counts as covered with or without a price: it is worth cents, so
# its missing price cannot make a total read cheap, while one basic land row
# holds up to 17 copies (eldrazi-unbound sat at exactly 90 of 100 on
# 2026-11-28 because CK had no price for its 8 Wastes). Counted this way,
# every regular deck was at 0.93 or more for both vendors on each of the 16
# committed days from 2026-11-14 to 2026-11-28 (0.90 counting every copy).
# Leaving basic lands out of both sides instead would have put wretched-ranks
# at 0.896 on 2026-11-18: the missing cards are then a larger share.
VENDOR_MIN_COVERAGE = 0.90


def vendor_covers(priced: int, card_count: int) -> bool:
    """Does a vendor that prices `priced` of `card_count` card copies cover
    the deck (VENDOR_MIN_COVERAGE)? `priced` includes the unpriced nonfoil
    basic land copies (see VENDOR_MIN_COVERAGE). Exact for whole copies, no
    float edge."""
    return card_count > 0 and priced > 0 and priced * 100 >= round(VENDOR_MIN_COVERAGE * 100) * card_count

# Manual deck_id -> MTGJSON fileName overrides for decks whose names don't
# match by normalization. MTGJSON lists the Final Fantasy commander decks
# only under variant names like "Limit Break (FINAL FANTASY VII)" plus a
# separate "Limit Break Collector's Edition (FINAL FANTASY VII)" file; each
# regular deck is pinned to its regular file and each Collector's Edition
# entry to its Collector's Edition file (all foil, other printings). The
# Limit Break Game Edition has no decklist of its own: Wizards says its deck
# is the regular one, and MTGJSON's sealed product holds the regular deck
# product plus the promo card and the game code, so it is pinned to the
# regular file and its singles value leaves the promo and the code out.
# (Verified: each resolves to a real decklist that prices ~100/100 cards.)
# Every other deck in decks.json matches its MTGJSON decklist by name with
# the same release date (checked 2026-10-08). A deck that matches nothing is
# usually misnamed in decks.json; the products once listed as Animus
# Antiquity, Master of Keys, Faerie Schemes and Take Flight never existed
# under those names and were removed or renamed in the catalog.
DECK_FILE_MAX_DAYS = 30  # a decklist must be released this close to the deck
DECK_FILE_OVERRIDES = {
    "revival-trance": "RevivalTranceFinalFantasyVi_FIC",
    "limit-break": "LimitBreakFinalFantasyVii_FIC",
    "counter-blitz": "CounterBlitzFinalFantasyX_FIC",
    "scions-and-spellcraft": "ScionsSpellcraftFinalFantasyXiv_FIC",
    "revival-trance-collectors-edition": "RevivalTranceCollectorSEditionFinalFantasyVi_FIC",
    "limit-break-collectors-edition": "LimitBreakCollectorSEditionFinalFantasyVii_FIC",
    "counter-blitz-collectors-edition": "CounterBlitzCollectorSEditionFinalFantasyX_FIC",
    "scions-and-spellcraft-collectors-edition": "ScionsSpellcraftCollectorSEditionFinalFantasyXiv_FIC",
    "limit-break-game-edition": "LimitBreakFinalFantasyVii_FIC",
}


def build_deck_mtgjson_map(decks: list, session: requests.Session) -> dict:
    """Map each of our deck ids → MTGJSON deck fileName.

    First by normalized name (Commander type decks only, so theme and
    sample decks are never picked) among decklists released within
    DECK_FILE_MAX_DAYS of the deck, nearest first, then apply
    DECK_FILE_OVERRIDES for decks MTGJSON names differently. Deck names repeat
    across releases (Draconic Domination, Peace Offering), so a decklist from
    another year is skipped rather than priced as this deck. A Collector's
    Edition entry takes only a decklist whose name says Collector's Edition
    and a regular deck never takes one, so the two never share a file. A
    Game Edition takes its file from DECK_FILE_OVERRIDES alone (its regular
    deck's decklist).
    """
    # Raises when DeckList.json cannot be read: pricing only the override
    # decks would drop every other deck, while a failed phase keeps the
    # previous run's values (see main).
    data = fetch_json(f"{MTGJSON_BASE}/DeckList.json", session)
    mtg_decks = data.get("data", [])
    by_norm: dict = {}
    valid_files = set()
    for m in mtg_decks:
        valid_files.add(m.get("fileName"))
        if "commander" not in (m.get("type") or "").lower():
            continue
        by_norm.setdefault(norm(m.get("name") or ""), []).append(m)
    mapping = {}
    for d in decks:
        near = []
        collector = deck_edition(d) == COLLECTOR
        if deck_edition(d) == GAME:
            if d["id"] not in DECK_FILE_OVERRIDES:
                print(f"  crack: [{d['id']}] a Game Edition needs its regular deck's file "
                      f"in DECK_FILE_OVERRIDES, crack value left out", flush=True)
            continue
        for m in by_norm.get(norm(d["name"]), []):
            if is_collector_listing(m.get("name") or "") != collector:
                continue
            # A deck without a release date keeps the old name only match.
            gap = _days_after(m.get("releaseDate"), d.get("releaseDate")) \
                if d.get("releaseDate") else 0
            if gap is not None and abs(gap) <= DECK_FILE_MAX_DAYS:
                near.append((abs(gap), m.get("fileName") or ""))
        if near:
            mapping[d["id"]] = min(near)[1]
        elif d["id"] not in DECK_FILE_OVERRIDES and by_norm.get(norm(d["name"])):
            other = ", ".join(f"{m.get('fileName')} ({m.get('releaseDate')})"
                              for m in by_norm[norm(d["name"])])
            print(f"  crack: [{d['id']}] skipped, the MTGJSON decklists named "
                  f"{d['name']!r} are from another release: {other}", flush=True)
        elif d["id"] not in DECK_FILE_OVERRIDES:
            # Usual for a preorder: MTGJSON publishes decklists near release.
            # The deck gets no crack value (nothing is carried for it).
            print(f"  crack: [{d['id']}] no MTGJSON decklist yet, crack value left out", flush=True)
    # Apply overrides, but only if the target file actually exists in the
    # current DeckList (guards against a renamed/removed MTGJSON file).
    for did, fn in DECK_FILE_OVERRIDES.items():
        if fn in valid_files:
            mapping[did] = fn
        else:
            print(f"  crack: override file missing in MTGJSON: {fn}", flush=True)
    return mapping


def fetch_json(url: str, session: requests.Session) -> dict:
    return loads_finite(_get_body(url, session))


def fetch_gz_json(url: str, session: requests.Session) -> dict:
    """GET a gzipped JSON file and return the parsed object."""
    with gzip.open(io.BytesIO(_get_body(url, session)), "rt", encoding="utf-8") as f:
        return json.load(f, **_FINITE_JSON)


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _latest_price(byday) -> float | None:
    """Most-recent dated price from an MTGJSON {date: price} map, or None.

    MTGJSON keys are zero-padded ISO dates, so lexicographic max == latest.
    We still filter to well-formed ISO keys so a stray malformed key can't be
    chosen as the 'latest'.
    """
    if not byday:
        return None
    keys = [k for k in byday.keys() if _ISO_DATE.match(str(k))]
    if not keys:
        return None
    return _finite(byday[max(keys)])


def finish_order(is_foil: bool = False, is_etched: bool = False, only: bool = False) -> tuple:
    """MTGJSON price finishes to try for one printing, best match first.

    A foil entry or booster sheet reads the foil price, an etched one the
    etched price. Some printings exist in one finish only (the foil only face
    commanders of 2021 to 2024 precons, the etched sheets of Commander
    Masters or Assassin's Creed collector boosters), and MTGJSON then has no
    price under the asked finish, so the other finishes follow as fallbacks:
    a printing with a single finish can only be that finish. With `only`,
    the asked finish alone: a Collector's Edition row whose printing lists
    that finish (see fetch_crack_values), where a fallback would read the
    nonfoil price of a card the deck holds in surge foil."""
    if is_etched:
        order = ("etched", "foil", "normal")
    elif is_foil:
        order = ("foil", "etched", "normal")
    else:
        order = ("normal", "foil", "etched")
    return order[:1] if only else order


def price_in_finish(by_finish, order: tuple) -> tuple:
    """(price, finish) for the first finish in `order` with a price in an
    MTGJSON {finish: {date: price}} map, or (None, None)."""
    by_finish = by_finish or {}
    for fin in order:
        p = _latest_price(by_finish.get(fin))
        if p is not None:
            return p, fin
    return None, None


# Price outlier guard. A TCGplayer retail price far above Card Kingdom's for
# the same printing and finish (the finish the TCGplayer price was read in)
# is not a price for that card (Landing Party, released 2026-11-13: the deck
# holds a nonfoil Sunpetal Grove, TRC 565, for which MTGJSON has no nonfoil
# TCGplayer price, so finish_order borrowed the foil one ($92.72, later
# $31.53: 117 and 40 times Card Kingdom's foil $0.79, not its nonfoil $0.49);
# and MTGJSON's TCGplayer product for that printing, 726437, is a Surge Foil
# Mountain on TCGplayer, while the real Sunpetal Grove Surge Foil, 727719,
# had a $5.00 market). So the case seen was a wrong MTGJSON product mapping
# plus a borrowed finish, not a TCGplayer listing. Such a price counts as no
# TCGplayer price everywhere: crack values and top_cards, box EVs, the card
# lists and anything built on them, all through tcg_retail_guarded, so every
# figure agrees. Measured over every deck row and box entry of the MTGJSON
# prices of 2026-11-11, 2026-11-14 and 2026-11-15 against TCGplayer's own
# listings (TCGCSV): Sunpetal Grove at 40 and 117 times Card Kingdom was
# wrong, while real prices of new Star Trek printings that Card Kingdom still
# listed at placeholder prices stood at 10.6 times (the Surge Foil Captain
# Janeway, Endgame, $47.38, TCGplayer's market) and 18 times (Gift of
# Perfection, Extended Art). A ratio of 20 keeps those and still catches the
# errors seen; a $10 floor leaves cheap cards alone.
OUTLIER_RATIO = 20.0
OUTLIER_FLOOR = 10.00
# (uuid, MTGJSON finish) -> (TCGplayer price, Card Kingdom price) of every
# outlier tcg_retail_guarded met this run, for the logs.
_PRICE_OUTLIERS: dict = {}


def is_price_outlier(tcg, ck) -> bool:
    """Is TCGplayer retail `tcg` an outlier against Card Kingdom retail `ck`
    of the same printing and finish? Only when both are known, `tcg` is at
    least OUTLIER_FLOOR and above OUTLIER_RATIO times `ck`."""
    return (tcg is not None and ck is not None and ck > 0
            and tcg >= OUTLIER_FLOOR and tcg > OUTLIER_RATIO * ck)


def tcg_retail_guarded(paper, order: tuple, uuid=None) -> tuple:
    """(price, finish, outlier) of a printing's TCGplayer retail price, read
    from an MTGJSON 'paper' price map like price_in_finish reads it (the
    first finish in `order` with a price). `outlier` is None, or {tcg, ck}
    when that price is an outlier (is_price_outlier) against Card Kingdom
    retail in the same finish: the price is then None while `finish` still
    names the finish of the listing left out. Every TCGplayer retail price
    of a card goes through here, so all figures leave out the same prices."""
    paper = paper if isinstance(paper, dict) else {}
    tcg, fin = price_in_finish(((paper.get("tcgplayer") or {}).get("retail")), order)
    if tcg is None:
        return None, None, None
    ck = _latest_price(((paper.get("cardkingdom") or {}).get("retail") or {}).get(fin))
    if not is_price_outlier(tcg, ck):
        return tcg, fin, None
    if uuid is not None:
        _PRICE_OUTLIERS[(uuid, fin)] = (tcg, ck)
    return None, fin, {"tcg": _cents(tcg), "ck": _cents(ck)}


def _get_allprices(session: requests.Session) -> dict:
    """Download + parse MTGJSON AllPricesToday ONCE per run (about 5.5 MB gz,
    a few hundred MB parsed). Cached on the function so the crack phase and
    the box-EV phase share a single download instead of fetching it twice."""
    cached = getattr(_get_allprices, "_data", None)
    if cached is None:
        cached = fetch_gz_json(ALLPRICES_URL, session).get("data", {})
        _get_allprices._data = cached
    return cached


def deck_face(deck: dict, body: dict) -> dict | None:
    """The art the page shows on a deck's tile: {img, artist} of its face
    commander, from the MTGJSON deck file (`body`, the file's data). The card
    is the one named like decks.json `commander` (a two faced card matches on
    its front face), looked for among the display commanders, the commanders
    and then the main board (MTGJSON puts Turtle Power!'s Leonardo there),
    else the first display commander, else the first commander. img is that
    printing's Scryfall id; the page builds Scryfall's art crop from it and
    must credit the artist beside it (Scryfall's image guidelines), so a card
    with no Scryfall id gives None. artist is left out when MTGJSON names
    none."""
    def board(name):
        return [c for c in body.get(name) or [] if isinstance(c, dict)]
    shown, commanders = board("displayCommander"), board("commander")
    want = norm(str(deck.get("commander") or ""))

    def names(c):
        full = str(c.get("name") or "")
        return {norm(full), norm(full.split(" // ")[0]), norm(str(c.get("faceName") or ""))}

    pick = next((c for c in shown + commanders + board("mainBoard") if want and want in names(c)), None)
    pick = pick or (shown[0] if shown else commanders[0] if commanders else None)
    if pick is None:
        return None
    ids = pick.get("identifiers") if isinstance(pick.get("identifiers"), dict) else {}
    img = str(ids.get("scryfallId") or "").lower()
    if not _UUID_RE.match(img):
        return None
    artist = " ".join(str(pick.get("artist") or "").split())[:120]
    return {"img": img, "artist": artist} if artist else {"img": img}


def fetch_crack_values(decks: list, session: requests.Session,
                       guard: PhaseGuard | None = None) -> dict:
    """Per-deck 'crack value' = sum of every card's Near Mint retail price,
    computed separately for TCGPlayer and Card Kingdom.

    Pipeline: MTGJSON decklist (uuid + count per card) → MTGJSON
    AllPricesToday (NM retail price per uuid, both vendors).
    Resilient: unmatched decks and unpriced cards are skipped, not fatal.
    `guard` stops the decklist loop early and is tripped when the phase
    cannot price anything, so main() knows the result is incomplete.
    Each card is priced in the finish the deck holds (MTGJSON isFoil and
    isEtched), so a foil only face commander counts at its foil price.
    A TCGplayer price the outlier guard rejects (tcg_retail_guarded) counts
    as no TCGplayer price, in the totals, top_cards and the card list alike.
    card_count, priced and missing count cards (copies), not decklist rows:
    a deck with 32 Plains in 2 rows counts 32. A vendor's total and sell
    figure are None when it prices fewer than VENDOR_MIN_COVERAGE of the
    copies (vendor_covers, where an unpriced nonfoil basic land copy counts
    as priced); priced and missing still count every copy.
    Returns { deck_id: {tcg, cardkingdom, card_count, priced, missing} },
    plus `face`, the tile art (deck_face), when the deck file has one.
    Every priced deck also gets its card list (fetch_crack_values.card_docs,
    see deck_cards_doc), built from the same decklist rows and price lookups.
    """
    guard = guard or PhaseGuard("crack")
    # Decks whose decklist could not be fetched this run; main() carries
    # their previous values forward instead of dropping them.
    failed: list = []
    fetch_crack_values.failed_ids = failed
    # Card list per priced deck, for cards/decks (written by update_card_files).
    card_docs: dict = {}
    fetch_crack_values.card_docs = card_docs
    if not guard.ok():
        return {}  # run budget spent: main() carries the previous values
    deck_map = build_deck_mtgjson_map(decks, session)
    print(f"  crack: matched {len(deck_map)}/{len(decks)} decks to MTGJSON", flush=True)
    if not deck_map:
        guard.trip("no decks matched to MTGJSON")
        return {}

    # 1. Pull each deck's card list (uuid + count). Collect unique uuids.
    deck_cards: dict[str, list] = {}
    deck_rows: dict[str, list] = {}   # card list rows, in step with deck_cards
    deck_ck_ids: dict[str, list] = {}  # CK product id of each card's own finish, in step
    deck_faces: dict[str, dict] = {}   # the face commander's art for the page (deck_face)
    need_uuids: set = set()
    for d in decks:
        fn = deck_map.get(d["id"])
        if not fn:
            continue
        if not guard.ok():
            break
        try:
            dj = fetch_json(f"{MTGJSON_BASE}/decks/{fn}.json", session)
        except Exception as e:
            print(f"  crack: [{d['id']}] deck fetch failed: {e}", flush=True)
            failed.append(d["id"])
            guard.failure(d.get("set") or d["id"])
            continue
        guard.success()
        body = dj.get("data", {})
        face = deck_face(d, body)
        if face:
            deck_faces[d["id"]] = face
        cards = []
        rows = []
        ck_ids = []
        # A Collector's Edition holds every card in its premium finish, and
        # most of its cards are printings with a nonfoil finish too: while
        # TCGplayer has no market price for a new surge foil yet (the Star
        # Trek editions the day after release), the fallback read the nonfoil
        # price, cents for a card listed at dollars, and counted it toward the
        # vendor coverage rule. Such a row reads the deck's finish alone, so a
        # copy with no price in it counts as unpriced at that vendor.
        collector = deck_edition(d) == COLLECTOR
        for board in ("commander", "mainBoard"):
            for c in body.get(board) or []:
                u = c.get("uuid")
                cnt = c.get("count") or 1
                nm = c.get("name")
                # Skip basic lands from the reverse index / chase list — they're
                # noise ("which precon has Forest?" is not a useful query).
                is_basic = (c.get("type") or "").startswith("Basic")
                foil, etched = bool(c.get("isFoil")), bool(c.get("isEtched"))
                asked = "etched" if etched else "foil" if foil else "nonfoil"
                fins = finish_order(foil, etched, collector and asked in _strs(c.get("finishes")))
                if u:
                    cards.append((u, cnt, nm, is_basic, fins))
                    need_uuids.add((u, fins))
                    rows.append(deck_card_row(c, cnt, board))
                    # The copy in the box is what can be sold: its own finish.
                    idf = c.get("identifiers") if isinstance(c.get("identifiers"), dict) else {}
                    ck_ids.append(idf.get("cardKingdomEtchedId" if etched else
                                          "cardKingdomFoilId" if foil else "cardKingdomId"))
        deck_cards[d["id"]] = cards
        deck_rows[d["id"]] = rows
        deck_ck_ids[d["id"]] = ck_ids
        time.sleep(0.05)

    # 2. Download today's prices once; keep only the printings we need (both
    #    vendors, retail = Near Mint, in the finish the deck holds).
    if budget_left() <= 0:
        guard.trip("run time budget spent")
        return {}
    n_unique = len({u for u, _ in need_uuids})
    print(f"  crack: downloading MTGJSON prices ({n_unique} unique cards)...", flush=True)
    try:
        pdata = _get_allprices(session)
    except Exception as e:
        print(f"  crack: price file download failed: {e}", flush=True)
        guard.trip("price file download failed")
        return {}
    price_by_uuid: dict = {}
    finish_by_uuid: dict = {}   # the finish those prices are for (card lists)
    outlier_by_uuid: dict = {}  # TCGplayer prices left out (tcg_retail_guarded)
    for u, fins in need_uuids:
        paper = (pdata.get(u) or {}).get("paper", {})
        ckp = paper.get("cardkingdom") or {}
        tcg_retail, tcg_fin, outlier = tcg_retail_guarded(paper, fins, u)
        if outlier:
            outlier_by_uuid[(u, fins)] = outlier
        ck_retail, ck_fin = price_in_finish(ckp.get("retail"), fins)
        # The buylist price of the same finish CK sells, so a card never
        # sells for more than it costs because the two sides read different
        # finishes; with no CK retail price, the first finish CK buys.
        ck_buylist, _ = price_in_finish(ckp.get("buylist"), (ck_fin,) if ck_fin else fins)
        price_by_uuid[(u, fins)] = (tcg_retail, ck_retail, ck_buylist)
        finish_by_uuid[(u, fins)] = FINISH_NAMES[tcg_fin or ck_fin or fins[0]]
    # Keep the AllPrices cache (shared with the box-EV phase); don't free it.
    ck_offers = fetch_ck_singles_offers(session) if budget_left() > 0 else None

    # 3. Sum per deck. Two sides:
    #    BUY  = retail (what the cards cost to acquire) — tcg + cardkingdom.
    #    SELL = what you'd get cracking to sell:
    #             - cardkingdom: Card Kingdom's live cash buylist from its own
    #               pricelist (ck_buylist_total): only cards CK is buying
    #               today, up to the copies it wants; the rest are $0.
    #             - tcgplayer: estimated at TCG_SELL_RATE of TCG retail, since
    #               MTGJSON carries no TCGPlayer buylist. Clearly flagged.
    results: dict = {}
    card_index: dict = {}   # normalized card name -> {"name": display, "decks": [ids]}
    deck_by_id = {d["id"]: d for d in decks}
    for did, cards in deck_cards.items():
        tcg_buy = ck_buy = 0.0
        tcg_sell_est = ck_sell = 0.0
        tcg_n = ck_n = missing = 0
        tcg_free = ck_free = 0  # unpriced nonfoil basic land copies (vendor_covers)
        contributors = []   # (unit_tcg_price, name) for top-cards ranking
        seen_names = set()  # dedupe for the reverse index (per deck)
        for u, cnt, nm, is_basic, fins in cards:
            tcg_r, ck_r, ck_bl = price_by_uuid.get((u, fins), (None, None, None))
            o = outlier_by_uuid.get((u, fins))
            if o:
                print(f"  crack: [{did}] {nm}: TCGplayer ${o['tcg']:.2f} left out as an "
                      f"outlier (Card Kingdom ${o['ck']:.2f})", flush=True)
            if tcg_r is not None:
                tcg_buy += tcg_r * cnt
                tcg_sell_est += tcg_r * TCG_SELL_RATE * cnt
                tcg_n += cnt
            if ck_r is not None:
                ck_buy += ck_r * cnt
                ck_n += cnt
            if tcg_r is None and ck_r is None:
                missing += cnt
            if is_basic and finish_by_uuid.get((u, fins)) == "nonfoil":
                tcg_free += cnt if tcg_r is None else 0
                ck_free += cnt if ck_r is None else 0
            # Chase-card tracking: TCG retail is the yardstick, but fall back to
            # CK retail for cards TCGPlayer doesn't price so CK-only chases show.
            if nm and not is_basic:
                val = tcg_r if tcg_r is not None else ck_r
                if val is not None:
                    contributors.append((val, nm))
            # Reverse index: which decks contain this (non-basic) card.
            if nm and not is_basic:
                key = norm(nm)
                if key and key not in seen_names:
                    seen_names.add(key)
                    entry = card_index.setdefault(key, {"name": nm, "decks": []})
                    entry["decks"].append(did)
        if tcg_n or ck_n:
            # Top 4 chase cards by unit price.
            contributors.sort(key=lambda x: -x[0])
            top_cards = [{"name": nm, "price": round(p, 2)} for p, nm in contributors[:4]]
            card_count = sum(cnt for _, cnt, _, _, _ in cards)
            # Card Kingdom's cash for the cards it is buying today (live
            # pricelist); cards it is not buying add $0.
            if ck_offers is not None:
                ck_sell = ck_buylist_total(zip(deck_ck_ids.get(did) or [], (c[1] for c in cards)), ck_offers)
            # A vendor that prices too few of the copies gets no total and no
            # sell figure, rather than a partial sum that reads as cheap.
            tcg_ok = vendor_covers(tcg_n + tcg_free, card_count)
            ck_ok = vendor_covers(ck_n + ck_free, card_count)
            for vendor, n, ok in (("TCGplayer", tcg_n, tcg_ok), ("Card Kingdom", ck_n, ck_ok)):
                if n and not ok:
                    print(f"  crack: [{did}] {vendor} prices {n} of {card_count} cards, under "
                          f"{VENDOR_MIN_COVERAGE:.0%}: its singles total and sell figure left out", flush=True)
            results[did] = {
                # BUY side (retail) — unchanged keys for back-compat.
                "tcg": round(tcg_buy, 2) if tcg_ok else None,
                "cardkingdom": round(ck_buy, 2) if ck_ok else None,
                # SELL side.
                "sell_tcg": round(tcg_sell_est, 2) if tcg_ok else None,
                "sell_cardkingdom": round(ck_sell, 2) if ck_ok and ck_sell > 0 else None,
                "sell_tcg_estimated": True,  # TCG sell is a 70%-of-retail estimate
                "card_count": card_count,
                "priced": max(tcg_n, ck_n),
                "missing": missing,
                "top_cards": top_cards,
            }
            if deck_faces.get(did):
                results[did]["face"] = deck_faces[did]
            try:
                card_docs[did] = deck_cards_doc(deck_by_id[did], deck_map[did], deck_rows[did],
                                                cards, price_by_uuid, finish_by_uuid, results[did],
                                                outlier_by_uuid)
            except Exception as e:
                # The crack value stands; the deck keeps its previous card list.
                print(f"  crack: [{did}] card list not built: {e}", flush=True)
    print(f"  crack: priced {len(results)} decks", flush=True)
    # Stash the reverse index on the function so main() can write it out.
    fetch_crack_values.card_index = card_index
    return results


# -------------------------------------------------------------------------
# Sealed box prices (Play/Draft, Collector, Jumpstart) per set
# -------------------------------------------------------------------------

# Draftable "Commander" sets that have their own booster boxes (unlike the
# precon-only Commander products attached to a main set).
DRAFTABLE_COMMANDER = {
    "commandermasters",
    "commanderlegends",
    "commanderlegendsbattleforbaldursgate",
    "mysteryboostercommanderedition",
}

# Sets whose booster boxes are priced although no deck of ours belongs to
# them; fetch_box_prices adds them to the decks' sets. A set removed from
# here loses its box rows, and its box history on the next run.
BOX_ONLY_SETS = (
    "The Hobbit",                         # TCGCSV group 24683, 2026-08-14
    "Mystery Booster Commander Edition",  # TCGCSV group 24777
    # Tracked since July through two catalog entries that turned out to be
    # products that never existed; kept so its real boxes stay on the page.
    "Assassin's Creed",
)


def box_sets(decks: list) -> list:
    """Every set the box phase prices: the decks' sets plus BOX_ONLY_SETS."""
    return sorted({d.get("set") for d in decks if d.get("set")} | set(BOX_ONLY_SETS))


def group_release(group: dict | None) -> str | None:
    """ISO date a TCGCSV group was published (its set's release), or None."""
    day = str((group or {}).get("publishedOn") or "")[:10]
    return day if _ISO_DATE.match(day) else None


def set_release_date(set_name: str, group: dict | None, products: list = ()) -> str | None:
    """ISO date a set's sealed product came out, for a box row's set_release.
    MTGJSON's releaseDate for the set, matched by the TCGCSV group's
    abbreviation (its set code) or else by name, from the SetList this run
    already downloaded (no request here). Without it, the later of the
    group's publishedOn and the newest presaleInfo.releasedOn among
    `products` (the box SKUs priced): publishedOn can be a placeholder
    (Mystery Booster Commander Edition's reads 2026-10-01, a month before
    its boxes shipped). None when no source gives a date."""
    setlist = getattr(_get_setlist, "_cache", None) or []
    code = str((group or {}).get("abbreviation") or "").upper()
    names = {norm(_clean_set_name(set_name)), norm(set_name)}
    by_code = by_name = None
    for s in setlist:
        if not isinstance(s, dict):
            continue
        day = str(s.get("releaseDate") or "")[:10]
        if not _ISO_DATE.match(day):
            continue
        if code and str(s.get("code") or "").upper() == code:
            by_code = day
        elif by_name is None and norm(s.get("name") or "") in names:
            by_name = day
    if by_code or by_name:
        return by_code or by_name
    days = [group_release(group)]
    for p in products or ():
        days.append(str(((p or {}).get("presaleInfo") or {}).get("releasedOn") or "")[:10])
    days = [d for d in days if d and _ISO_DATE.match(d)]
    return max(days) if days else None


def _clean_set_name(s: str) -> str:
    """Strip 'Commander' qualifier and parenthetical years so a deck's set
    ('Bloomburrow Commander') matches the main box group ('Bloomburrow')."""
    s = re.sub(r"\(.*?\)", "", s or "")
    s = re.sub(r"\bcommander\b", "", s, flags=re.I)
    return s.strip(" :-")


def find_main_set_group(groups: list, set_name: str) -> dict | None:
    """Find the canonical main-set group for box products (NOT the
    'Commander:' / 'Art Series' / 'Promo' groups).

    Matching is two-stage to avoid a short cleaned set name (e.g.
    'Commander Masters' -> {masters}) subset-matching an unrelated superset
    group ('Masters 25'):
      1. Prefer an exact normalized-name match.
      2. Otherwise require a *bidirectional* token match — set tokens are a
         subset of group tokens AND the group's tokens (minus generic noise)
         are a subset of the set tokens — so the group can't carry extra
         distinguishing words like '25' that the set doesn't have.
    """
    # A few "Commander X" sets ARE draftable and carry their own booster boxes;
    # their group name legitimately contains 'commander', so match them by exact
    # (uncleaned) name before the generic 'commander'-excluding logic below.
    raw_norm = norm(set_name)
    if raw_norm in DRAFTABLE_COMMANDER:
        for g in groups:
            if norm(g.get("name") or "") == raw_norm:
                return g

    cleaned = _clean_set_name(set_name)
    toks = tokenize(cleaned)
    if not toks:
        return None
    set_norm = norm(cleaned)

    def eligible(g):
        gl = (g.get("name") or "").lower()
        return not any(x in gl for x in ("commander", "art series", "promo pack", "minimal packaging"))

    # Stage 1: exact normalized-name match wins outright.
    for g in groups:
        if eligible(g) and norm(_clean_set_name(g.get("name") or "")) == set_norm:
            return g

    # Stage 2: bidirectional token containment.
    best = None
    for g in groups:
        if not eligible(g):
            continue
        gtoks = tokenize(g.get("name") or "")
        # set ⊆ group  AND  group-extra-tokens ⊆ set (no extra distinguishing
        # words on the group side, e.g. a year/number the set lacks).
        if toks.issubset(gtoks) and (gtoks - SEMI_NOISE).issubset(toks):
            gn = g.get("name") or ""
            if best is None or len(gn) < len(best.get("name") or ""):
                best = g
    return best


def _classify_box(name: str) -> str | None:
    """Map a product name to one of our 3 tracked box types, or None.
    Excludes cases/master cases (bulk) and singles packs."""
    l = (name or "").lower()
    # Exclude bulk SKUs. Use the compound "master case" (not a bare "master",
    # which is a substring of set names like Double Masters / Commander Masters
    # and would wrongly drop their real boxes). "case" also drops "Booster Box
    # Case" before the box check below.
    if "case" in l or "master case" in l or "sample" in l or "omega" in l:
        return None
    if "booster pack" in l:
        return None  # single pack, not a box
    # A box/display unit. TCGPlayer labels these "Display" for recent sets but
    # "Booster Box" for some older ones (e.g. Commander Masters) — accept both.
    if "display" not in l and "booster box" not in l:
        return None
    if "collector booster" in l:
        return "collector"
    if "jumpstart" in l:
        return "jumpstart"
    # Play / Draft / Set boosters all map to our generic "play" box type
    # (Draft/Set predate Play Boosters, introduced 2024).
    if "play booster" in l or "draft booster" in l or "set booster" in l:
        return "play"
    # A box named just 'Booster Display' after the set name names no kind
    # ('Mystery Booster Commander Edition - Booster Display'): it is the set's
    # one booster box. 'Theme Booster Display' and the like do not qualify.
    if re.search(r"(^|\s-\s)booster (display|box)$", l):
        return "play"
    return None

# Human labels for the 3 box types.
BOX_TYPE_LABELS = {"play": "Booster Box", "collector": "Collector Booster Box", "jumpstart": "Jumpstart Box"}
# The 'play' type covers three different products: Play Booster boxes (2024
# on) and, before them, Draft and Set Booster boxes, which differ in price,
# pack count and contents. Each box row records the kind it priced, and the
# label names it, so nothing compares or charts one kind against another.
# Kind 'booster' is a box whose name says no kind (a plain 'Booster Display'),
# the same key Card Kingdom's plain 'Booster Box' gets in _index_ck_sealed.
BOX_KIND_LABELS = {"play": "Play Booster Box", "draft": "Draft Booster Box",
                   "set": "Set Booster Box", "collector": "Collector Booster Box",
                   "jumpstart": "Jumpstart Box", "booster": "Booster Box"}
# When a set sells several kinds, the box row shows the first one priced, in
# this order: the Play Booster box, else the Draft box (the standard box of
# its era), else the Set Booster box.
PLAY_KIND_ORDER = ("play", "draft", "set")


# Words that mark a box as a variant of the set's regular box of the same
# kind (another product at another price): 'Special Edition Collector
# Booster Box', 'Jumpstart Vol. 2 Booster Display', a Japanese language box,
# a convention edition. A plain 'Edition' is part of many set names.
BOX_VARIANT_RE = re.compile(
    r"special edition|\bvol(ume)?\b\.?\s*\d|non[- ]english|japanese|convention edition", re.I)


def is_box_variant(name: str) -> bool:
    """Does a box SKU name (TCGplayer or Card Kingdom) mark a variant?"""
    return bool(BOX_VARIANT_RE.search(name or ""))


def box_kind(name: str) -> str | None:
    """The booster kind printed on a box SKU's name (TCGplayer or Card
    Kingdom): play, draft, set, collector or jumpstart. None when the name
    does not say (an old plain 'Booster Box')."""
    n = (name or "").lower()
    for kind in ("collector", "jumpstart", "draft", "set", "play"):
        if f"{kind} booster" in n:
            return kind
    if "jumpstart" in n:
        return "jumpstart"
    return None

# Typical packs per display box, by the booster KIND printed on the SKU. Only
# a fallback: the real count comes from the MTGJSON sealed product of the SKU
# we priced (box_pack_count), because many boxes break the pattern. Commander
# Masters and Baldur's Gate Draft boxes hold 24 packs, the Commander Masters
# Collector box 4, most set Jumpstart boxes 18, and the 2024 Play boxes of
# MKM, OTJ, MH3, BLB and DSK 36.
PACKS_BY_KIND = {"draft": 36, "set": 30, "play": 30, "collector": 12, "jumpstart": 24}


def packs_for_sku(sku_name: str, box_type: str) -> int:
    """Typical pack count for a box, read off the product name (fallback)."""
    n = (sku_name or "").lower()
    for kind in ("collector", "jumpstart", "draft", "set", "play"):
        if f"{kind} booster" in n:
            return PACKS_BY_KIND[kind]
    return PACKS_BY_KIND.get(box_type, 1)


def _packs_in_contents(product: dict, kind: str | None) -> int | None:
    """Booster packs in one MTGJSON sealed box: the count of the pack entry in
    its contents. Box topper packs are left out (EV prices regular packs
    only). None when the contents do not name one pack product."""
    packs = [e for e in ((product.get("contents") or {}).get("sealed") or [])
             if isinstance(e, dict) and "topper" not in (e.get("name") or "").lower()]
    if kind and len(packs) > 1:
        packs = [e for e in packs if kind in (e.get("name") or "").lower()]
    if len(packs) != 1:
        return None
    n = packs[0].get("count")
    return n if isinstance(n, int) and n > 0 else None


def box_pack_count(sealed_products: list, product_id, kind: str | None,
                   sku_name: str, box_type: str) -> tuple[int, str]:
    """(packs, source) for the box SKU we priced.

    1. The MTGJSON sealed product with the same TCGplayer product id
       (source 'mtgjson').
    2. Else every MTGJSON booster box of the same kind in the set, when they
       all agree on one count (source 'mtgjson').
    3. Else the typical count for the kind (source 'typical')."""
    boxes = [sp for sp in sealed_products or []
             if isinstance(sp, dict) and sp.get("category") == "booster_box"]
    if product_id is not None:
        for sp in boxes:
            if str((sp.get("identifiers") or {}).get("tcgplayerProductId")) == str(product_id):
                n = _packs_in_contents(sp, kind)
                if n:
                    return n, "mtgjson"
    if kind:
        counts = {_packs_in_contents(sp, kind) for sp in boxes if sp.get("subtype") == kind}
        if len(counts) == 1 and None not in counts:
            return counts.pop(), "mtgjson"
    return packs_for_sku(sku_name, box_type), "typical"


BOX_BOOSTER_KEY = {"play": "play", "collector": "collector", "jumpstart": "jumpstart"}

# Box EV counts only cards worth at least this much (TCGplayer retail, USD).
# Cheaper cards sell only as bulk, for cents or less, so they add nothing; the
# UI note says the estimate leaves out cards you cannot easily sell.
BOX_EV_BULK_THRESHOLD = 1.00
# Share of a box's estimated value that must come from priced cards before
# its EV is published (see _pack_ev_from_booster for how it is measured).
BOX_EV_MIN_COVERAGE = 0.90
# Sellable value guessed for one unpriced card when no card of its rarity in
# the same booster model has a price (a new set before MTGJSON prices its
# rares). Below the bulk threshold, commons and uncommons count as nothing.
RARITY_VALUE_PRIOR = {"common": 0.0, "uncommon": 0.0, "rare": 2.0,
                      "mythic": 8.0, "special": 8.0, "bonus": 8.0}
UNKNOWN_RARITY_PRIOR = 2.0


def _get_setlist(session: requests.Session) -> list:
    """MTGJSON SetList.json 'data', downloaded once per run (the bundle pass
    and the box phase both use it). Raises on failure; a failure is not cached."""
    cached = getattr(_get_setlist, "_cache", None)
    if cached is not None:
        return cached
    data = fetch_json(f"{MTGJSON_BASE}/SetList.json", session).get("data", [])
    if not isinstance(data, list):
        raise ValueError("SetList: 'data' is not a list")
    _get_setlist._cache = data
    return data


def _build_setcode_map(session: requests.Session) -> dict:
    """normalized set name -> MTGJSON set code, from SetList.json."""
    try:
        data = _get_setlist(session)
    except Exception as e:
        print(f"  ev: couldn't load SetList: {e}", flush=True)
        return {}
    out = {}
    for s in data:
        code = s.get("code")
        nm = s.get("name")
        if code and nm:
            out[norm(nm)] = code
    return out


def _pack_ev_from_booster(booster_cfg: dict, price_of_uuid, bulk_threshold: float = 0.0,
                          rarity_of=None):
    """Expected value of ONE pack using MTGJSON's published booster model.

    booster_cfg has:
      - 'boosters': list of {weight, contents:{sheetName: count}}
      - 'boostersTotalWeight': sum of weights
      - 'sheets': {sheetName: {'totalWeight':N, 'foil':bool, 'cards':{uuid:weight}}}
    EV = sum over booster configs (weighted) of sum over sheet slots of
         (count * expected card value on that sheet).
    price_of_uuid(uuid, sheet_fin) returns a float price or None (no price);
    sheet_fin is the sheet's finish (sheet_finish), since a sheet's `foil`
    flag, and for etched sheets its name, select the finish of the SAME card
    uuids.
    A priced card under `bulk_threshold` is worth 0 (it sells only as bulk).
    Returns (ev, coverage). Coverage is the share of the pack's estimated
    value that comes from priced cards, so an unpriced mythic weighs far more
    than an unpriced common. An unpriced card of known rarity (rarity_of) is
    guessed at the mean value of the priced cards of its rarity on its own
    sheet, else of its rarity and finish elsewhere in the model, else at
    RARITY_VALUE_PRIOR: a sheet whose mythics are all unpriced is not valued
    at its rares' prices. A card of unknown rarity is guessed at its sheet's
    priced mean (on a sheet at least half priced), else at the mean of the
    model's priced cards of unknown rarity, else at UNKNOWN_RARITY_PRIOR.
    The guesses only measure coverage; the EV
    counts priced cards alone, so a low coverage EV runs low.
    """
    sheets = booster_cfg.get("sheets") or {}
    boosters = booster_cfg.get("boosters") or []
    total_w = booster_cfg.get("boostersTotalWeight") or sum(b.get("weight", 0) for b in boosters)
    if not boosters or not total_w:
        return None, 0.0

    def rarity(uuid):
        return rarity_of(uuid) if rarity_of else None

    # Per sheet: expected value of the priced cards, the priced share of the
    # sheet's weight, and the unpriced cards. `pool` collects the value of
    # priced cards by (rarity, foil) and (rarity, any finish).
    sheet_ev = {}
    sheet_info = {}
    pool: dict = {}
    for name, sh in sheets.items():
        cards = sh.get("cards") or {}
        sw = sh.get("totalWeight") or sum(cards.values())
        is_foil = bool(sh.get("foil"))
        acc = 0.0
        priced_w = 0.0
        unpriced = []
        own: dict = {}  # rarity -> [value sum, count] of this sheet's priced cards
        if sw:
            for uuid, w in cards.items():
                p = price_of_uuid(uuid, sheet_finish(name, sh))
                if p is None or p <= 0:
                    unpriced.append((uuid, w))
                    continue
                v = p if p >= bulk_threshold else 0.0
                acc += (w / sw) * v
                priced_w += w
                r = rarity(uuid)
                for s in (pool.setdefault((r, is_foil), [0.0, 0]),
                          pool.setdefault((r, None), [0.0, 0]),
                          own.setdefault(r, [0.0, 0])):
                    s[0] += v
                    s[1] += 1
        sheet_ev[name] = acc
        sheet_info[name] = (acc, (priced_w / sw) if sw else 0.0, unpriced, sw, is_foil, own)

    def mean(s):
        return s[0] / s[1] if s and s[1] else None

    def guess(uuid, is_foil, own, sheet_mean):
        r = rarity(uuid)
        if r is None:
            means = (sheet_mean, mean(pool.get((None, is_foil))), mean(pool.get((None, None))))
        else:
            means = (mean(own.get(r)), mean(pool.get((r, is_foil))), mean(pool.get((r, None))))
        for m in means:
            if m is not None:
                return m
        return RARITY_VALUE_PRIOR.get(r, UNKNOWN_RARITY_PRIOR)

    # Estimated value of each sheet's unpriced cards (per slot).
    sheet_gap = {}
    for name, (acc, share, unpriced, sw, is_foil, own) in sheet_info.items():
        sheet_mean = acc / share if share >= 0.5 else None
        sheet_gap[name] = sum((w / sw) * guess(u, is_foil, own, sheet_mean)
                              for u, w in unpriced)

    ev = 0.0
    gap = 0.0
    for b in boosters:
        bw = b.get("weight", 0)
        if not bw:
            continue
        pack = 0.0
        pack_gap = 0.0
        for sheet_name, count in (b.get("contents") or {}).items():
            pack += sheet_ev.get(sheet_name, 0.0) * count
            # A slot whose sheet the model does not describe is unpriced.
            pack_gap += sheet_gap.get(sheet_name, UNKNOWN_RARITY_PRIOR) * count
        ev += (bw / total_w) * pack
        gap += (bw / total_w) * pack_gap
    coverage = ev / (ev + gap) if ev + gap > 0 else 0.0
    return ev, coverage


def _set_code(set_name: str, setcode_map: dict) -> str | None:
    """MTGJSON code of one of our sets (setcode_map: _build_setcode_map)."""
    return setcode_map.get(norm(_clean_set_name(set_name))) or setcode_map.get(norm(set_name))


def sheet_finish(name: str, sheet: dict) -> str:
    """The finish a booster sheet's cards come in: 'nonfoil', 'foil' or
    'etched'. MTGJSON has no etched flag: etched sheets are marked foil and
    named for it (etchedStaRareMythic in Strixhaven collector boosters). The
    name matters where one printing exists in both foil and etched: the
    Mystical Archive cards of an etched sheet are worth far less than the
    same uuid's foil."""
    if not sheet.get("foil"):
        return "nonfoil"
    return "etched" if "etched" in str(name).lower() else "foil"


def sheet_price(allp: dict, uuid, sheet_fin: str = "nonfoil") -> tuple:
    """(TCGplayer retail price, MTGJSON finish) of a card on a booster sheet
    of finish `sheet_fin` (sheet_finish). Sheets of every finish reference
    the same uuids; price the sheet's finish, falling back to the others only
    when it has no price (a printing that exists in one finish only).
    (None, None) with no price. A price the outlier guard rejects
    (tcg_retail_guarded) reads as no price: (None, its finish). This is the
    one lookup the box EV and the box card lists price sheet entries with."""
    paper = (allp.get(uuid) or {}).get("paper", {})
    price, fin, _outlier = tcg_retail_guarded(
        paper, finish_order(sheet_fin != "nonfoil", sheet_fin == "etched"), uuid)
    return price, fin


def compute_box_ev(set_name: str, setcode_map: dict, session: requests.Session,
                   want_types: set, sku_names: dict | None = None,
                   sku_ids: dict | None = None, cards_out: dict | None = None) -> dict:
    """Return {box_type: {ev, ev_coverage, packs}} for the given set, using
    MTGJSON's set file (booster model, sealed product contents) and
    AllPricesToday (TCGplayer retail per card and finish). An estimate, see
    the UI note: cards under BOX_EV_BULK_THRESHOLD count as 0, box toppers are
    left out. sku_names and sku_ids give the priced SKU's name and TCGplayer
    product id per box type. Returns {} when the set, booster or price data
    isn't available, and leaves out a type with no booster model or no
    MTGJSON pack count; a type with too low a coverage gets only {packs}.
    `cards_out`, when given, receives what the set's card list needs (see
    box_cards_doc): 'code', the set's MTGJSON code; 'types', {box_type: {cfg,
    packs}} with the booster model picked here and the MTGJSON pack count
    (None when unknown) for every type that has a model, also one whose EV is
    withheld; 'failed', True when the set file or the prices could not be
    read, so the previous card list is kept rather than dropped."""
    cards_out = {} if cards_out is None else cards_out
    code = _set_code(set_name, setcode_map)
    if not code:
        cards_out["failed"] = not setcode_map   # SetList unread, not an unknown set
        return {}
    cards_out["code"] = code
    cards_out["failed"] = True   # until the set file and the prices are read
    if budget_left() <= 0:
        print(f"  ev: [{set_name}] run time budget spent, EV left out", flush=True)
        return {}
    try:
        sdata = fetch_json(f"{MTGJSON_BASE}/{code}.json", session).get("data", {})
    except Exception as e:
        print(f"  ev: [{set_name}] set file {code}.json fetch failed: {e}", flush=True)
        _SETS_READ[code] = False
        return {}
    remember_set_cards(code, sdata)
    booster = sdata.get("booster") or {}
    if not booster:
        # Usual for a set before release: MTGJSON adds the model later.
        print(f"  ev: [{set_name}] MTGJSON {code} has no booster model yet, EV left out", flush=True)
        cards_out["failed"] = False
        return {}
    # Shared AllPricesToday (one download per run, reused from the crack phase).
    try:
        if getattr(_get_allprices, "_data", None) is None and budget_left() <= 0:
            raise TimeoutError("run time budget spent")
        allp = _get_allprices(session)
    except Exception as e:
        print(f"  ev: AllPrices download failed: {e}", flush=True)
        return {}

    cards_out["failed"] = False

    def price_of(uuid, sheet_fin="nonfoil"):
        return sheet_price(allp, uuid, sheet_fin)[0]

    rarities = {c.get("uuid"): c.get("rarity") for c in sdata.get("cards") or []
                if isinstance(c, dict)}
    sealed = sdata.get("sealedProduct") or []

    out = {}
    for t in want_types:
        sku = (sku_names or {}).get(t, "")
        kind = box_kind(sku)
        if kind:
            # Use the booster model of the kind we priced: a Set Booster box
            # must not be valued with Draft Booster packs, or the reverse.
            cfg = booster.get(BOX_BOOSTER_KEY.get(kind, kind))
            if not cfg and kind == "draft":
                cfg = booster.get("default")
        else:
            bkey = BOX_BOOSTER_KEY.get(t)
            cfg = booster.get(bkey) if bkey else None
            # SKU name unknown: sets before 2024 predate Play Boosters.
            if not cfg and t == "play":
                cfg = booster.get("draft") or booster.get("set")
        if not cfg:
            print(f"  ev: [{set_name}] {t}: no MTGJSON '{kind or 'booster'}' booster "
                  f"model for {sku!r}, EV left out", flush=True)
            continue
        # The pack count of the SKU we actually priced, from MTGJSON's sealed
        # contents. A typical count is a guess (many boxes break the pattern),
        # so without a real one the EV is left out rather than guessed.
        packs, src = box_pack_count(sealed, (sku_ids or {}).get(t), kind, sku, t)
        cards_out.setdefault("types", {})[t] = {"cfg": cfg,
                                                "packs": packs if src == "mtgjson" else None}
        if src != "mtgjson":
            print(f"  ev: [{set_name}] {t}: no MTGJSON pack count for {sku!r}, "
                  f"EV left out", flush=True)
            continue
        pack_ev, coverage = _pack_ev_from_booster(cfg, price_of, BOX_EV_BULK_THRESHOLD,
                                                  rarities.get)
        # Skip publishing a misleadingly low EV when much of the value is unpriced.
        if pack_ev is None or pack_ev <= 0 or coverage < BOX_EV_MIN_COVERAGE:
            if pack_ev is not None:
                print(f"  ev: [{set_name}] {t} skipped, coverage {coverage:.2f}", flush=True)
            # The pack count is MTGJSON's all the same: the page needs it for
            # the chance of a card per box (box_index.json), EV or not.
            out[t] = {"packs": packs}
            continue
        out[t] = {"ev": round(pack_ev * packs, 2), "ev_coverage": round(coverage, 3),
                  "packs": packs}
    return out


# ---------- Card Kingdom sealed pricelist (free public API) ----------
# CK's HTML storefront is Cloudflare-challenged (403 to bots), but they serve a
# free, no-auth JSON pricelist of sealed product — the intended programmatic
# surface, and a known MTGJSON upstream. We use it as a real second vendor for
# the precon DECKS (re-enabling the cardkingdom column) and for the sealed BOXES
# we already track via TCGPlayer. Singles retail prices come from MTGJSON; the
# large singles pricelist is read only for the live buylist (CK_SINGLES_URL).
CK_SEALED_URL = "https://api.cardkingdom.com/api/sealed_pricelist"
CK_WEB_BASE = "https://www.cardkingdom.com"
# CK's singles pricelist (about 70 MB, the same free API), read once a run for
# one purpose: the singles sell figure (crack sell_cardkingdom) counts only the
# cards Card Kingdom is buying today, at its own price, up to the copies it
# wants. MTGJSON's Card Kingdom buylist is a day old and keeps cards CK has
# stopped buying: on 2026-12-02 it gave a buy price for 121 deck rows CK was
# not buying and none for 380 rows it was.
CK_SINGLES_URL = "https://api.cardkingdom.com/api/v2/pricelist"


def ck_singles_offers(data) -> dict:
    """{CK product id (str): (cash price, copies wanted)} for every single
    Card Kingdom is buying in its pricelist `data`: price_buy above 0 and
    qty_buying above 0. Pure, so the tests can compile it alone."""
    import math
    out = {}
    rows = data.get("data") if isinstance(data, dict) else None
    for e in rows if isinstance(rows, list) else []:
        if not isinstance(e, dict) or e.get("id") is None:
            continue
        try:
            price, qty = float(e.get("price_buy")), float(e.get("qty_buying"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(price) and math.isfinite(qty) and price > 0 and qty >= 1:
            out[str(e["id"])] = (round(price, 2), int(qty))
    return out


def ck_buylist_total(items, offers: dict) -> float:
    """Cash Card Kingdom pays for a deck's cards: for each (CK id, copies)
    the offer times the copies, at most the copies CK wants of that card
    (shared across rows of the same card). A card CK is not buying adds
    nothing. Pure, so the tests can compile it alone."""
    left, total = {}, 0.0
    for ck_id, copies in items:
        offer = offers.get(str(ck_id)) if ck_id else None
        if not offer:
            continue
        price, wanted = offer
        n = min(copies, left.setdefault(str(ck_id), wanted))
        left[str(ck_id)] -= n
        total += price * n
    return total


def fetch_ck_singles_offers(session: requests.Session) -> dict | None:
    """Card Kingdom's live singles offers (ck_singles_offers), or None when
    the pricelist cannot be read: then no deck gets a Card Kingdom sell
    figure, rather than one that counts cards CK is not buying."""
    try:
        data = loads_finite(_get_body(CK_SINGLES_URL, session))
        offers = ck_singles_offers(data)
    except Exception as e:
        print(f"  crack: CK singles pricelist fetch failed (no CK sell figures today): {e}", flush=True)
        return None
    if not offers:
        print("  crack: CK singles pricelist lists no offers (no CK sell figures today)", flush=True)
        return None
    print(f"  crack: CK buying {len(offers)} singles today", flush=True)
    return offers


def _ck_price(v) -> float | None:
    """CK prices arrive as strings like '54.99'; '0.00'/missing means none,
    and so does a value that is not a finite number ('Infinity', 'NaN')."""
    f = _finite(v)
    return f if f is not None and f > 0 else None


def _ck_qty(v) -> int:
    """CK stock count as a non negative int; anything unusable counts as 0."""
    f = _finite(v)
    return int(f) if f is not None and f > 0 else 0


# Card Kingdom offers seen this run that were at or above its own retail
# price and so dropped as stale: [(product name, offer, retail)], for the logs.
_CK_STALE_OFFERS: list = []


def ck_live_offer(rec: dict | None) -> tuple:
    """(cash offer, max quantity) Card Kingdom pays today for one sealed copy
    of an indexed CK SKU (_index_ck_sealed), or (None, None) when it is not
    buying: no offer price, `qty_buying` 0 (CK keeps price_buy filled in
    while it buys none, checked 2026-11-14 against its buylist pages), or an
    offer at or above CK's own retail price for the SKU, which is a stale
    offer and is logged. With no retail price there is nothing to compare."""
    rec = rec or {}
    buy, qty, retail = rec.get("buy"), rec.get("qty_buy") or 0, rec.get("retail")
    if buy is None or qty < 1:
        return None, None
    if retail is not None and buy >= retail:
        name = rec.get("raw") or rec.get("name") or ""
        if all(n != name for n, _b, _r in _CK_STALE_OFFERS):
            _CK_STALE_OFFERS.append((name, buy, retail))
            print(f"  CK: [{name}] offer ${buy:.2f} is at or above CK retail "
                  f"${retail:.2f}: stale, left out", flush=True)
        return None, None
    return buy, qty


def _classify_ck_box(name: str) -> str | None:
    """Map a Card Kingdom sealed product name to one of our 3 box types, or None.
    CK naming differs from TCGPlayer's (uses 'Booster Box', not 'Display')."""
    l = (name or "").lower()
    if ("case" in l or "pack" in l or "prerelease" in l or "fat pack" in l
            or "bundle" in l or "commander deck" in l or "sample" in l):
        return None
    if "collector booster box" in l:
        return "collector"
    if "jumpstart" in l and "box" in l:
        return "jumpstart"
    # Play / Draft / Set boosters, and the oldest sets' plain "Booster Box",
    # all map to our generic "play" booster box.
    if ("play booster box" in l or "draft booster box" in l
            or "set booster box" in l or "booster box" in l):
        return "play"
    return None


def _ck_deck_name(name: str) -> str:
    """Extract the deck's own name from a CK commander-deck product, e.g.
    'Bloomburrow Commander Deck - Animated Army' -> 'Animated Army'."""
    if " - " in name:
        return name.split(" - ", 1)[1]
    return re.sub(r".*commander decks?\s*", "", name, flags=re.I)


CK_ANNUAL_DECK_RE = re.compile(r"^commander (19|20)\d\d - ")
# Words that say nothing about which release a CK edition is ('Universes
# Beyond: Fallout', 'Final Fantasy Commander Decks', 'Marvel Super Heroes
# Eternal-Legal'), dropped before comparing an edition with our set name.
CK_EDITION_NOISE = {"commander", "decks", "deck", "universes", "beyond", "eternal", "legal"}


def ck_edition_matches_set(edition: str, deck_set: str) -> bool:
    """Does a CK edition name the same release as our deck set? Compares the
    distinctive words, so 'Universes Beyond: Fallout' matches 'Fallout
    Commander' and 'Commander 2021' matches 'Strixhaven: School of Mages
    (Commander 2021)', while 'Bloomburrow Commander Decks' does not match
    'Wilds of Eldraine' and 'Commander 2017' does not match 'Starter Commander
    Decks'. One side's words must all appear in the other's."""
    e = tokenize(edition) - CK_EDITION_NOISE
    d = tokenize(deck_set) - CK_EDITION_NOISE
    return bool(e and d) and (e <= d or d <= e)


def _index_ck_sealed(data: list) -> dict:
    """Pure indexer (no network) so it can be unit-tested. Splits CK sealed SKUs
    into a deck list and a box index keyed by normalized edition + box type."""
    decks_idx = []
    boxes_idx: dict = {}
    for item in data:
        name = item.get("name") or ""
        ed_norm = norm(item.get("edition") or "")
        retail = _ck_price(item.get("price_retail"))
        buy = _ck_price(item.get("price_buy"))
        qty = _ck_qty(item.get("qty_retail"))
        qty_buy = _ck_qty(item.get("qty_buying"))
        rel = (item.get("url") or "").lstrip("/")
        url = f"{CK_WEB_BASE}/{rel}" if rel else CK_WEB_BASE
        low = name.lower()
        # Most precons are '<Set> Commander Deck - <Deck>', but CK names the
        # annual products 'Commander 2021 - <Deck>' (2013 to 2021).
        if "commander deck" in low or CK_ANNUAL_DECK_RE.match(low):
            # Skip multi-deck SKUs (displays/cases/"set of N") — not a single deck.
            if any(k in low for k in ("display", "case", "set of", "bundle")):
                continue
            # Flag premium re-printings so matching can deprioritize them.
            premium = any(k in low for k in ("collector", "game edition", "gift", "starter kit"))
            decks_idx.append({
                "name_norm": norm(_ck_deck_name(name)), "edition_norm": ed_norm,
                "edition": item.get("edition") or "",
                "retail": retail, "qty": qty, "buy": buy, "qty_buy": qty_buy,
                "url": url, "raw": name, "premium": premium,
            })
            continue
        t = _classify_ck_box(name)
        if not t:
            continue
        # Key by the booster kind on the SKU, not the coarse type: CK sells a
        # Draft and a Set Booster box for many sets, and the TCG row must be
        # compared with the same kind. A plain 'Booster Box' says no kind.
        t = box_kind(name) or ("booster" if t == "play" else t)
        # Only the set's plain box of each kind: a Special Edition or Vol. 2
        # box shares the edition and kind but is another product.
        if is_box_variant(name):
            continue
        cand = {"retail": retail, "qty": qty, "buy": buy, "qty_buy": qty_buy,
                "url": url, "name": name, "edition": item.get("edition") or ""}
        slot = boxes_idx.setdefault(ed_norm, {})
        prev = slot.get(t)
        if prev is None or _ck_box_rank(cand, t) < _ck_box_rank(prev, t):
            slot[t] = cand
    return {"decks": decks_idx, "boxes": boxes_idx}


# Names of a box kind as Card Kingdom spells it after the edition name.
CK_BOX_KIND_NAMES = {"play": ("Play Booster Box",), "draft": ("Draft Booster Box",),
                     "set": ("Set Booster Box",), "collector": ("Collector Booster Box",),
                     "jumpstart": ("Jumpstart Booster Box", "Jumpstart Box"),
                     "booster": ("Booster Box",)}


def _ck_box_rank(cand: dict, kind: str) -> tuple:
    """Sort key among CK box SKUs of one edition and kind: the SKU named just
    '<edition> <kind> Booster Box' first, then a priced one, then the shortest
    name. Stock only breaks a tie between SKUs of the same name, so a sold
    out box is never swapped for a different product that has stock."""
    name = cand.get("name") or ""
    plain = {norm(cand.get("edition") or "") + norm(k) for k in CK_BOX_KIND_NAMES.get(kind, ())}
    return (norm(name) not in plain, cand.get("retail") is None, len(name), name,
            (cand.get("qty") or 0) == 0)


def fetch_ck_sealed(session: requests.Session) -> dict:
    """Fetch + index CK's sealed pricelist. Returns {"decks": [...], "boxes":
    {edition_norm: {type: {...}}}}. Cached; empty dict on failure (non-fatal)."""
    cached = getattr(fetch_ck_sealed, "_cache", None)
    if cached is not None:
        return cached
    try:
        data = fetch_json(CK_SEALED_URL, session).get("data", [])
    except Exception as e:
        print(f"  CK: sealed pricelist fetch failed (non-fatal): {e}", flush=True)
        fetch_ck_sealed._cache = {}
        return {}
    out = _index_ck_sealed(data)
    fetch_ck_sealed._cache = out
    print(f"  CK: {len(out['decks'])} commander-deck SKUs, "
          f"{len(out['boxes'])} sets with boxes", flush=True)
    return out


def _pick_ck(cands: list) -> dict | None:
    """Choose the best CK SKU among candidates: regular printing over premium
    (gift or starter kit; a Collector's or Game Edition SKU reaches only its
    own edition's entry), in stock over out of stock, then cheapest retail.
    Deterministic regardless of the API's list order. (A premium edition
    entry passes only SKUs of its own edition, see match_ck_decks.)"""
    if not cands:
        return None
    def key(c):
        return (
            1 if c.get("premium") else 0,
            0 if (c.get("qty") or 0) > 0 else 1,
            c["retail"] if c.get("retail") is not None else float("inf"),
            c.get("name_norm") or "",
        )
    return sorted(cands, key=key)[0]


def match_ck_decks(decks: list, ck_decks: list) -> dict:
    """Match each precon to a CK commander-deck SKU → vendor records keyed by
    deck id: {price, url, status, qty, buy}, plus buy_qty when buy is set
    (ck_live_offer: buy is CK's live cash offer, None when it is not
    buying, and buy_qty the most copies it takes). Conservative to avoid false
    positives: requires the precon name to equal/contain the CK deck name AND
    the CK edition to name the same release (ck_edition_matches_set). Exact
    names beat partial ones. Unmatched decks get a CK search link with status
    'no-match'. A premium edition entry is matched by its regular deck's
    name among the SKUs CK names that edition only ('Star Trek Collector's
    Edition Commander Deck - Klingon Fury', 'Final Fantasy Commander Deck -
    Limit Break - Game Edition'); a regular deck never takes such a SKU,
    and among the rest its regular SKU comes first."""
    out = {}
    deck_by_id = {d["id"]: d for d in decks}
    for d in decks:
        did = d["id"]
        edition = deck_edition(d)
        dn = norm(regular_deck_name(d, deck_by_id))
        ds = norm(d.get("set", ""))
        search = ck_search_url(d["name"])
        cands = [c for c in ck_decks if dn and c["name_norm"]
                 and (dn == c["name_norm"] or dn in c["name_norm"] or c["name_norm"] in dn)]
        if edition:
            cands = [c for c in cands if c.get("premium") and is_edition_listing(c.get("raw") or "", edition)]
        else:
            # A Collector's or Game Edition SKU is the product of its own
            # catalog entry, so a regular deck whose regular SKU is gone
            # reads no match (as on TCGplayer), never the premium price.
            cands = [c for c in cands
                     if not any(is_edition_listing(c.get("raw") or "", e) for e in EDITION_MARK)]

        def set_ok(c):
            if c.get("edition"):
                return ck_edition_matches_set(c["edition"], d.get("set", ""))
            # Index built without raw editions: fall back to the old check.
            return bool(ds) and (ds in c["edition_norm"] or c["edition_norm"] in ds)
        # The release must always agree. Deck names repeat across releases
        # (Peace Offering, Draconic Domination), so a name match from another
        # edition is a different product, never a fallback.
        exact_set = [c for c in cands if dn == c["name_norm"] and set_ok(c)]
        set_match = [c for c in cands if set_ok(c)]
        chosen = _pick_ck(exact_set or set_match)
        if chosen:
            buy, buy_qty = ck_live_offer(chosen)
            out[did] = {
                "price": chosen["retail"],
                "url": chosen["url"],
                "status": "ok" if chosen["retail"] is not None else "out-of-stock",
                "qty": chosen["qty"],
                "buy": buy,
            }
            if buy is not None:
                out[did]["buy_qty"] = buy_qty
        else:
            out[did] = {"price": None, "url": search, "status": "no-match"}
    n = sum(1 for v in out.values() if v.get("price") is not None)
    print(f"  CK: matched {n}/{len(decks)} decks to a live CK price", flush=True)
    return out


def tcg_pay_price(rec: dict | None) -> tuple | None:
    """(price, kind) a buyer can pay at TCGplayer for a deck, bundle or box
    record with price, price_low and price_source. Market comes from past
    sales; when it sits below every current listing nobody offers it, so the
    lowest listing is the price ('lowest listing'). Otherwise the recorded
    price, named by its source ('Market', or 'lowest listing' / 'Mid' for a
    fallback). The page's tcgBuyPrice applies the same rule. None when the
    record has no price."""
    p = _finite((rec or {}).get("price"))
    if p is None or p <= 0:
        return None
    low = _finite(rec.get("price_low"))
    if low is not None and low > p:
        return low, "lowest listing"
    src = rec.get("price_source") or "Market"
    return p, {"Market": "Market", "Low": "lowest listing"}.get(src, src)


def cheapest_payable(tcg: dict | None, ck: dict | None) -> tuple | None:
    """(vendor, price, kind) of the cheapest price a buyer can pay for a deck
    today, by the page's bestVendorPrice rule: TCGplayer at tcg_pay_price, or
    Card Kingdom when it has stock (an unknown stock count counts as in
    stock, as on the page), never a sold out CK price. A tie goes to
    TCGplayer. None when neither applies."""
    opts = []
    tp = tcg_pay_price(tcg)
    if tp:
        opts.append(("tcgplayer", float(tp[0]), tp[1]))
    c = _finite((ck or {}).get("price"))
    if c is not None and c > 0 and (ck.get("qty") is None or ck["qty"] > 0):
        opts.append(("cardkingdom", float(c), "in stock"))
    return min(opts, key=lambda o: o[1]) if opts else None


def price_bundles(bundles: dict, tcg_results: dict, ck_results: dict) -> None:
    """Fill each bundle's saving in place: the bundle at the price a buyer can
    pay (tcg_pay_price: its lowest listing when Market sits below every
    listing) against buying every deck on its own at its cheapest payable
    price (cheapest_payable, individual_basis 'cheapest_payable').

    `components` records the deck, vendor, price and kind behind every part
    of `individual_total`, so the page can show how the saving was worked
    out. A deck with no payable price leaves the total and the saving unset,
    since counting it as $0 would understate the total."""
    for b in bundles.values():
        comps = []
        for did in b.get("deck_ids", []):
            pick = cheapest_payable(tcg_results.get(did), ck_results.get(did))
            comps.append({"deck_id": did,
                          "vendor": pick[0] if pick else None,
                          "price": round(pick[1], 2) if pick else None,
                          "kind": pick[2] if pick else None})
        b["components"] = comps
        b["individual_basis"] = "cheapest_payable"
        pay = tcg_pay_price(b)
        if pay and comps and all(c["price"] is not None for c in comps):
            total = round(sum(c["price"] for c in comps), 2)
            raw = round(total - pay[0], 2)
            b["individual_total"] = total
            # Only a positive saving is reported (bundle cheaper than parts).
            b["savings"] = raw if raw > 0 else None
        else:
            b["individual_total"] = None
            b["savings"] = None
        sav = f"saves ${b['savings']:.2f}" if b["savings"] else "no saving"
        tot = f"${b['individual_total']:.2f}" if b["individual_total"] is not None else "n/a"
        paid = f"${pay[0]:.2f} {pay[1]}" if pay else "no price"
        label = f"{b.get('set')}, Collector's Edition" if b.get("edition") else b.get("set")
        print(f"  bundle [{label}] {paid} vs decks {tot}: {sav}", flush=True)


def _ck_box_for(ck_boxes: dict, set_name: str, box_type: str) -> dict | None:
    """Look up the CK box record for a (set, kind); `box_type` is the booster
    kind (play, draft, set, collector, jumpstart). CK box editions track the
    main set name (e.g. 'Bloomburrow'), but our box phase iterates the decks'
    set field which may carry 'Commander'/parentheticals ('Bloomburrow
    Commander'). Match the cleaned name first, then the raw name. CK spells
    some editions differently ('Universes Beyond: Doctor Who' for 'Doctor
    Who Commander'), so then compare distinctive words (CK_EDITION_NOISE
    dropped): they must be the same words, not a subset (a subset would match
    'Commander Masters' to 'Double Masters'), and only one edition may match.
    The kind always has to agree."""
    if not ck_boxes:
        return None
    for key in (norm(_clean_set_name(set_name)), norm(set_name)):
        rec = (ck_boxes.get(key) or {}).get(box_type)
        if rec:
            return rec
    want = [w for w in (tokenize(_clean_set_name(set_name)) - CK_EDITION_NOISE,
                        tokenize(set_name) - CK_EDITION_NOISE) if w]
    hits = []
    for slot in ck_boxes.values():
        rec = (slot or {}).get(box_type)
        if rec and (tokenize(rec.get("edition") or "") - CK_EDITION_NOISE) in want:
            hits.append(rec)
    return hits[0] if len(hits) == 1 else None


def fetch_box_prices(decks: list, session: requests.Session, groups: list,
                     ck_boxes: dict | None = None, guard: PhaseGuard | None = None,
                     group_cache: dict | None = None) -> dict:
    """For each set the decks belong to, plus BOX_ONLY_SETS (see box_sets),
    find its main set group and price the Play/Collector/Jumpstart boxes.
    Returns { set_name: [ {type, kind, label, name, price, price_low,
    price_source, url, set_release, ev} ] }. `kind` is the booster kind of
    the SKU priced (play, draft, set, collector, jumpstart, or booster for a
    box whose name says no kind); the Card Kingdom price and the EV model
    always use that same kind, and each SKU is the set's plain box of its
    kind, never a variant (is_box_variant). `set_release` is the date the
    set's sealed product came out (set_release_date: MTGJSON's releaseDate,
    else TCGCSV's dates; null if no source gives one). A set whose group
    fails to download is listed in fetch_box_prices.failed_sets.
    `ev` is an expected value ESTIMATE of the singles in a box worth at least
    BOX_EV_BULK_THRESHOLD each, from MTGJSON's published booster model and the
    box's real pack count (`packs`); `ev_coverage` is the share of that value
    backed by real prices. All three are omitted when the model, the MTGJSON
    pack count or the prices aren't available.
    Resilient: sets with no boxes (Commander-only products) are simply omitted.
    `guard` ends the set loop early (run budget or repeated failures).
    `group_cache` holds groups phase 1 already fetched ({groupId: {products,
    prices, error}}); a group found there without an error is not fetched
    again.
    What each set's card list needs is left in fetch_box_prices.card_plans
    ({set_name: {code, kinds}}, see box_card_plan), and the sets whose MTGJSON
    data could not be read this run in fetch_box_prices.cards_failed (their
    previous card files are kept, see update_card_files).
    """
    guard = guard or PhaseGuard("boxes")
    sets = box_sets(decks)
    setcode_map = _build_setcode_map(session)
    out: dict = {}
    # Sets whose group could not be downloaded; main() carries their rows
    # from the previous run instead of dropping the set for the day.
    failed: list = []
    fetch_box_prices.failed_sets = failed
    card_plans: dict = {}
    fetch_box_prices.card_plans = card_plans
    cards_failed: list = []
    fetch_box_prices.cards_failed = cards_failed
    # Card files (lowercase set codes) of the sets that failed either way:
    # still tracked, so their files are not stale (see prune_card_files).
    cards_keep: set = set()
    fetch_box_prices.cards_keep = cards_keep
    for set_name in sets:
        g = find_main_set_group(groups, set_name)
        if not g:
            continue
        if not guard.ok():
            break
        cached = (group_cache or {}).get(g["groupId"])
        if cached and not cached.get("error"):
            prods, prices = cached["products"], cached["prices"]
        else:
            try:
                prods = fetch_tcgcsv_json(f"{MAGIC_CATEGORY}/{g['groupId']}/products", session).get("results", [])
                if not guard.ok():
                    break  # the budget ran out during the products request
                prices = flatten_prices(fetch_tcgcsv_json(f"{MAGIC_CATEGORY}/{g['groupId']}/prices", session).get("results", []))
            except Exception as e:
                print(f"  boxes: [{set_name}] fetch failed: {e}", flush=True)
                failed.append(set_name)
                cards_keep.add((_set_code(set_name, setcode_map) or "").lower())
                guard.failure(g["groupId"])
                time.sleep(0.3)  # stay polite even on the error path
                continue
            guard.success()
        # Collect ALL candidates per box type, then pick the first one that
        # actually has a usable price — so a same-type SKU with no price doesn't
        # shadow a priced one.
        candidates: dict = {}
        for p in prods:
            t = _classify_box(p.get("name") or "")
            # Only the set's plain box of each kind: a Special Edition or
            # Vol. 2 display is another product (see is_box_variant).
            if t and not is_box_variant(p.get("name")):
                candidates.setdefault(t, []).append(p)
        rows = []
        for t, plist in candidates.items():
            # Stable choice across days, never API order: for 'play' the Play,
            # then Draft, then Set Booster box; then the shortest name.
            plist = sorted(plist, key=lambda p: (
                PLAY_KIND_ORDER.index(box_kind(p.get("name")))
                if t == "play" and box_kind(p.get("name")) in PLAY_KIND_ORDER else len(PLAY_KIND_ORDER),
                len(p.get("name") or ""), p.get("name") or "", p.get("productId") or 0))
            chosen = None
            for p in plist:
                row = prices.get(p["productId"]) or {}
                market = row.get("marketPrice")
                low = row.get("lowPrice")
                mid = row.get("midPrice")
                eff = market if market is not None else (low if low is not None else mid)
                if eff is not None:
                    src = "Market" if market is not None else ("Low" if low is not None else "Mid")
                    chosen = (p, eff, low, src)
                    break
            if not chosen:
                continue
            p, eff, low, src = chosen
            pid = p["productId"]
            kind = box_kind(p.get("name")) or ("booster" if t == "play" else t)
            rows.append({
                "_pid": pid,
                "_product": p,
                "type": t,
                "kind": kind,
                "label": BOX_KIND_LABELS.get(kind) or BOX_TYPE_LABELS[t],
                "name": p.get("name"),
                "price": float(eff),
                "price_low": float(low) if low is not None else None,
                "price_source": src,
                "url": tcg_product_url(pid, p.get("name", "")),
            })
        if rows:
            # One date for every row of the set (the page orders sets by it).
            release = set_release_date(set_name, g, [r.pop("_product") for r in rows])
            for r in rows:
                r["set_release"] = release
            # Expected-value estimate per box type (best-effort).
            cards_out: dict = {}
            try:
                ev_map = compute_box_ev(set_name, setcode_map, session,
                                        {r["type"] for r in rows},
                                        {r["type"]: r.get("name") or "" for r in rows},
                                        {r["type"]: r["_pid"] for r in rows}, cards_out)
            except Exception as e:
                print(f"  ev: [{set_name}] failed: {e}", flush=True)
                ev_map = {}
                cards_out = {"failed": True}
            for r in rows:
                r.pop("_pid", None)
                if r["type"] in ev_map:
                    r.update(ev_map[r["type"]])
                # Card Kingdom as a second box vendor (retail + stock + buylist).
                ck = _ck_box_for(ck_boxes, set_name, r["kind"])
                if ck and ck.get("retail") is not None:
                    r["ck_price"] = ck["retail"]
                    r["ck_qty"] = ck.get("qty") or 0
                    r["ck_url"] = ck.get("url")
                    # CK's live cash offer, None when it is not buying (ck_live_offer).
                    r["ck_buy"], buy_qty = ck_live_offer(ck)
                    if r["ck_buy"] is not None:
                        r["ck_buy_qty"] = buy_qty
            # Stable order: play, collector, jumpstart.
            order = {"play": 0, "collector": 1, "jumpstart": 2}
            rows.sort(key=lambda r: order.get(r["type"], 9))
            out[set_name] = rows
            if cards_out.get("failed"):
                cards_failed.append(set_name)
                cards_keep.add((cards_out.get("code") or "").lower())
            plan = box_card_plan(rows, cards_out)
            if plan:
                card_plans[set_name] = plan
        time.sleep(0.3 + random.uniform(0, 0.2))  # jittered politeness
    n_ev = sum(1 for rows in out.values() for r in rows if r.get("ev") is not None)
    print(f"  boxes: {len(out)} sets with sealed boxes ({n_ev} box EVs computed)", flush=True)
    return out


# -------------------------------------------------------------------------
# Card lists: every card of a deck (cards/decks/<deck-id>.json) and of a
# set's booster boxes, with pull odds (cards/boxes/<set code>.json)
# -------------------------------------------------------------------------
# Both files are written on every healthy run, from the MTGJSON files and
# price lookups the crack value and the box EV already use, so the lists add
# up to those numbers. prices.json points at them: crack[deck].cards_file,
# and cards_file plus cards_kind on a box row.
#   deck file: {schema, deck_id, name, source, updated_at, totals, fetched,
#               cards: [row], prices: [[tcg, ck]]}       (deck_cards_doc)
#   box file:  {schema, set, code, updated_at, kinds, fetched,
#               cards: [card with odds],
#               prices: [[[tcg, ck] per finish]]}        (box_cards_doc)
# `prices` runs parallel to `cards`: prices[i] belongs to cards[i]. The
# prices are the only part that changes every day, so they sit in their own
# block of short lines after the card details, which change rarely. Measured
# on two consecutive days of real prices, that layout adds about a quarter of
# what prices written inside each card line add to the git history.
# `fetched` is {set code: date}: the day the details of that set's cards in
# this file (in a deck file, the other faces) were read from MTGJSON, which
# is how the next run knows how old the details it reuses are.

CARDS_SCHEMA = 1
CARD_FILE_RE = re.compile(r"^[a-z0-9-]+\.json$")
# MTGJSON's price finish names -> the finish names the card files use.
FINISH_NAMES = {"normal": "nonfoil", "foil": "foil", "etched": "etched"}
FINISHES = ("nonfoil", "foil", "etched")
# Layouts whose faces are separate images (the page offers to flip the card).
BACK_IMAGE_LAYOUTS = {"transform", "modal_dfc", "reversible_card",
                      "double_faced_token", "art_series"}
_UUID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
_SET_CODE_RE = re.compile(r"^[A-Z0-9]{2,8}$")
# Card details kept from the previous card file (cards of other sets on a
# booster sheet, the other face of a deck's split or adventure card) are read
# from MTGJSON again once they are this many days old, so oracle text errata
# arrive within 30 days even when a daily run or two fails. By set code the
# limit comes a few days earlier (CARD_REFRESH_SPREAD different limits), so
# the source sets do not all fall due on the same run.
CARD_REFRESH_DAYS = 28
CARD_REFRESH_SPREAD = 7
# Box card details that the scraper before the "gc" key (Game Changer) read
# lack it, so they are read again once instead of waiting for their refresh
# (box_details_due). Which run wrote the stored files is told by the previous
# prices.json (gc_details_missing), not by a date: main's scraper refreshes
# sets on its own cycle until the merge and dates them after any fixed day,
# without "gc". False turns this off (comparison runs).
CARD_GC_REREAD = True
# Key order of a deck row and of a box card (keys a card lacks are left out).
# "new" (a printing new to Magic) and "gc" (a Game Changer) are written only
# when true.
DECK_ROW_KEYS = ("uuid", "name", "qty", "board", "type", "mana", "mv", "colors",
                 "rarity", "set", "num", "finish", "img", "back", "text", "faces",
                 "keywords", "new", "gc", "tcg_id")
BOX_DETAIL_KEYS = ("uuid", "name", "type", "mana", "mv", "colors", "rarity", "set",
                   "num", "img", "back", "text", "faces", "keywords", "gc", "tcg_id",
                   "finishes")
BOX_CARD_KEYS = BOX_DETAIL_KEYS + ("odds",)

# Card details read from MTGJSON set files this run. Each set file is read at
# most once per run: the box phase reads the tracked sets for their EV, and
# update_card_files downloads the other sets the card lists need.
_CARD_DETAILS: dict = {}   # uuid -> card_details() of that printing
_SETS_READ: dict = {}      # set code -> True (read) or False (could not be read)


def reset_card_run() -> None:
    """Forget what an earlier run in this process left for the card lists."""
    _CARD_DETAILS.clear()
    _SETS_READ.clear()
    fetch_crack_values.card_docs = {}
    fetch_crack_values.failed_ids = []
    fetch_box_prices.card_plans = {}
    fetch_box_prices.cards_failed = []
    fetch_box_prices.cards_keep = set()
    _PRICE_OUTLIERS.clear()
    _CK_STALE_OFFERS.clear()


def _cents(v) -> float | None:
    return None if v is None else round(v, 2)


def _sig6(v: float) -> float:
    """v rounded to 6 significant digits."""
    return float(f"{v:.6g}")


def _strs(v) -> list:
    """The strings of a JSON list (anything else reads as an empty list)."""
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _digits(v) -> str | None:
    s = "" if v is None else str(v)
    return s if re.fullmatch(r"[0-9]+", s) else None


def card_details(card: dict, by_uuid: dict | None = None) -> dict:
    """The fields the deck and box card files share, from one MTGJSON card
    object: uuid, name, type (this face's type line), mana, mv, colors (color
    identity in WUBRG order), rarity, set, num, img (Scryfall id), back (True
    when the card has a second image face), text (this face's oracle text),
    faces, keywords and gc (True for a Game Changer, MTGJSON isGameChanger;
    left out otherwise). Also `finishes`, the printing's finishes, and
    `_tcg_ids`, its (regular, etched, alternative foil) TCGplayer product
    ids (card_tcg_id).
    A multi face card gets `faces` ([{name, type, mana, text}], front first)
    and the keywords of every face when `by_uuid` (the cards of its set by
    uuid) holds its other faces. Otherwise `faces` is left out and `_faces`
    is True: the other faces are still to be found."""
    ids = card.get("identifiers") if isinstance(card.get("identifiers"), dict) else {}
    img = str(ids.get("scryfallId") or "").lower()
    mv = _finite(card.get("manaValue"))
    if mv is None:
        mv = _finite(card.get("convertedManaCost")) or 0.0
    others = _strs(card.get("otherFaceIds"))
    identity = _strs(card.get("colorIdentity"))
    out = {
        "uuid": card.get("uuid"),
        "name": str(card.get("name") or ""),
        "type": str(card.get("type") or ""),
        "mana": str(card.get("manaCost") or ""),
        "mv": int(mv) if mv == int(mv) else mv,
        "colors": [c for c in "WUBRG" if c in identity],
        "rarity": str(card.get("rarity") or ""),
        "set": str(card.get("setCode") or "").upper(),
        "num": str(card.get("number") or ""),
        "img": img if _UUID_RE.match(img) else None,
    }
    if others and card.get("layout") in BACK_IMAGE_LAYOUTS:
        out["back"] = True
    out["text"] = str(card.get("text") or "")
    keywords = set(_strs(card.get("keywords")))
    if others:
        faces = [card] + [(by_uuid or {}).get(o) for o in others]
        if all(isinstance(f, dict) for f in faces):
            # Face order: side a, b, ... (the sort is stable, so among equal
            # sides this card stays first).
            faces.sort(key=lambda f: str(f.get("side") or ""))
            out["faces"] = [{"name": str(f.get("faceName") or f.get("name") or ""),
                             "type": str(f.get("type") or ""),
                             "mana": str(f.get("manaCost") or ""),
                             "text": str(f.get("text") or "")} for f in faces]
            for f in faces:
                keywords.update(_strs(f.get("keywords")))
        else:
            out["_faces"] = True
    out["keywords"] = sorted(keywords)
    if card.get("isGameChanger") is True:
        out["gc"] = True
    out["finishes"] = [f for f in FINISHES if f in _strs(card.get("finishes"))]
    out["_tcg_ids"] = (_digits(ids.get("tcgplayerProductId")),
                       _digits(ids.get("tcgplayerEtchedProductId")),
                       _digits(ids.get("tcgplayerAlternativeFoilProductId")))
    return out


def card_tcg_id(details: dict, etched: bool, foil: bool = False) -> str | None:
    """TCGplayer product id for a card's link: the etched product when the
    entry is etched and MTGJSON has one; for a deck row priced in foil
    (`foil`), the alternative foil product when MTGJSON has one; else the
    regular product; None when unknown. TCGplayer lists a surge or ripple
    foil as a product of its own (MTGJSON tcgplayerAlternativeFoilProductId),
    and MTGJSON's foil price of such a printing is that product's market
    price, while the regular product is the nonfoil card: a Collector's
    Edition row showing the surge foil price linked to the nonfoil listing.
    Box card lists keep the regular product, since one box entry lists every
    finish its sheets hold. Details reused from a card file carry the id
    chosen back then."""
    if "_tcg_ids" not in details:
        return details.get("tcg_id")
    regular, etched_id, alt_foil = details["_tcg_ids"]
    if etched and etched_id:
        return etched_id
    return alt_foil if foil and alt_foil else regular


def remember_set_cards(code: str, sdata: dict, only: set | None = None) -> None:
    """Keep the card details of one MTGJSON set file ('data') for the rest of
    the run, all of its cards or only the uuids in `only`, and mark the set
    as read. Never raises: a file in an unexpected shape reads as a failure."""
    try:
        cards = [c for c in sdata.get("cards") or []
                 if isinstance(c, dict) and isinstance(c.get("uuid"), str)]
        by_uuid = {c["uuid"]: c for c in cards}
        for c in cards:
            if only is None or c["uuid"] in only:
                _CARD_DETAILS[c["uuid"]] = card_details(c, by_uuid)
        _SETS_READ[code] = True
    except Exception as e:
        print(f"  cards: set file {code}.json not understood: {e}", flush=True)
        _SETS_READ[code] = False


def read_set_cards(code: str, session: requests.Session, only: set | None = None) -> bool:
    """Download one MTGJSON set file into the run's card details, unless the
    run already read it (or failed to: a failure is not retried this run).
    True when the set's cards are known."""
    if code not in _SETS_READ:
        try:
            if not _SET_CODE_RE.match(code):
                raise ValueError("not a set code")
            sdata = fetch_json(f"{MTGJSON_BASE}/{code}.json", session).get("data", {})
        except Exception as e:
            print(f"  cards: set file {code}.json fetch failed: {e}", flush=True)
            _SETS_READ[code] = False
        else:
            remember_set_cards(code, sdata, only)
    return _SETS_READ[code]


def details_due(code: str, fetched, today: str) -> bool:
    """Is it time to read a set's card details from MTGJSON again? `fetched`
    is the date they were last read (None or unreadable: yes)."""
    try:
        age = (datetime.fromisoformat(today) - datetime.fromisoformat(str(fetched))).days
    except (ValueError, TypeError):
        return True
    limit = CARD_REFRESH_DAYS - zlib.crc32(code.encode()) % CARD_REFRESH_SPREAD
    return age < 0 or age >= limit


def gc_details_missing(previous: dict) -> bool:
    """Were the stored box card details read by the scraper before the "gc"
    key? That scraper wrote no crack `profile`; this one gives every crack
    entry it writes one, and a run that writes no card files leaves the
    previous prices.json as it was. With no previous prices.json the box
    files are rebuilt from fresh reads anyway."""
    crack = (previous or {}).get("crack") if isinstance(previous, dict) else None
    entries = [c for c in crack.values() if isinstance(c, dict)] if isinstance(crack, dict) else []
    return bool(CARD_GC_REREAD) and not any("profile" in c for c in entries)


def box_details_due(code: str, fetched, today: str, gc_missing: bool = False) -> bool:
    """details_due for the card details a box file keeps, which are also due
    when `gc_missing` (gc_details_missing: they lack "gc")."""
    return gc_missing or details_due(code, fetched, today)


# ---- Deck card lists ----

def deck_card_row(card: dict, qty, board: str) -> dict:
    """One row of a deck's card list: the card's details (card_details) with
    `qty` and `board` ('commander', or 'main' for the main board), and `new`
    True when the printing is new to Magic (MTGJSON isReprint is not true;
    MTGJSON leaves false booleans out). The finish is added by
    deck_cards_doc, which also lists the prices."""
    row = card_details(card)
    if card.get("isReprint") is not True:
        row["new"] = True
    row["qty"] = qty
    row["board"] = "commander" if board == "commander" else "main"
    return row


def deck_cards_doc(deck: dict, source: str, rows: list, cards: list,
                   price_by_uuid: dict, finish_by_uuid: dict, crack: dict,
                   outlier_by_uuid: dict | None = None) -> dict:
    """The card list of one deck, cards/decks/<deck-id>.json, still without
    updated_at and the other faces (update_card_files adds them). `rows`
    (deck_card_row) and `cards` are the decklist rows fetch_crack_values
    priced, in the same order (commander first, then the main board). Each
    row gets the finish its price is for. `prices` runs parallel to `cards`:
    prices[i] = [tcg, ck], the very TCGplayer and Card Kingdom retail prices
    the crack value sums for one copy of cards[i], rounded to cents (None
    when MTGJSON has none). `totals` repeats the deck's crack entry.
    `outliers` lists the rows whose TCGplayer price the outlier guard left
    out (outlier_by_uuid, see tcg_retail_guarded): [{i: row index, tcg, ck}].
    `profile` (deck_profile) summarizes the new cards and Game Changers."""
    out, prices, outliers = [], [], []
    for i, (row, (u, _cnt, _nm, _basic, fins)) in enumerate(zip(rows, cards)):
        tcg, ck, _ck_buy = price_by_uuid.get((u, fins), (None, None, None))
        finish = finish_by_uuid.get((u, fins)) or FINISH_NAMES[fins[0]]
        out.append(dict(row, finish=finish, tcg_id=card_tcg_id(row, finish == "etched", finish == "foil")))
        prices.append([_cents(tcg), _cents(ck)])
        o = (outlier_by_uuid or {}).get((u, fins))
        if o:
            outliers.append({"i": i, "tcg": o["tcg"], "ck": o["ck"]})
    return {
        "schema": CARDS_SCHEMA,
        "deck_id": deck["id"],
        "name": deck.get("name") or "",
        "source": source,
        "totals": {"cards": crack["card_count"], "tcg": crack["tcg"],
                   "cardkingdom": crack["cardkingdom"], "missing": crack["missing"]},
        "outliers": outliers,
        "profile": deck_profile(out, prices, crack["tcg"]),
        "cards": out,
        "prices": prices,
    }


def deck_profile(rows: list, prices: list, tcg_total) -> dict:
    """crack[deck].profile from a deck's card list rows and their prices
    (deck_cards_doc): `new`, the copies of new cards (the qty of the rows
    marked new); `new_share`, the share of the crack TCGplayer total
    (`tcg_total`) that new rows carry, from the rows' prices in cents times
    qty, 2 decimals, None when the total is None or 0; `gc`, the names of
    the deck's Game Changers, sorted, each once."""
    new = sum(r["qty"] for r in rows if r.get("new"))
    new_tcg = sum((p[0] or 0) * r["qty"] for r, p in zip(rows, prices) if r.get("new"))
    share = round(new_tcg / tcg_total, 2) if tcg_total else None
    return {"new": new, "new_share": share,
            "gc": sorted({r["name"] for r in rows if r.get("gc")})}


def _note_fetched(fetched: dict, code: str, when) -> None:
    """Record in `fetched` ({set code: date}) that a card of set `code` has
    details read on `when`: a set keeps the oldest date of its cards, and
    None (age unknown, so read again next run) once any card has none."""
    if code not in fetched:
        fetched[code] = when
    elif fetched[code] is not None:
        fetched[code] = None if when is None else min(fetched[code], when)


def finish_deck_doc(doc: dict, prev: dict, today: str) -> tuple:
    """Give the multi face rows of a deck's card list their other faces and
    put every row in file order (the rows keep their order, so `prices`
    still runs parallel to them). The faces come from the set files read this
    run (_CARD_DETAILS), else from the previous deck file (`prev`, see
    read_cards_file); a row with neither keeps its front face text alone and
    is tried again next run. `fetched` records per set the date its faces
    were read from MTGJSON. Returns (doc, multi face rows, unresolved rows,
    rows reused from the previous file)."""
    fetched: dict = {}
    rows = []
    multi = unresolved = reused = 0
    for row in doc["cards"]:
        if row.get("_faces"):
            multi += 1
            fresh = _CARD_DETAILS.get(row["uuid"]) or {}
            old = prev["cards"].get(row["uuid"]) or {}
            if fresh.get("faces"):
                src, when = fresh, today
            elif _faces_ok(old.get("faces")):
                src, when = old, prev["fetched"].get(row["set"])
                reused += 1
            else:
                src = None
                unresolved += 1
            if src:
                row = dict(row, faces=src["faces"],
                           keywords=sorted(set(row["keywords"]) | set(_strs(src.get("keywords")))))
                _note_fetched(fetched, row["set"], when)
        rows.append({k: row[k] for k in DECK_ROW_KEYS if k in row})
    out = {k: v for k, v in doc.items() if k != "cards"}
    out["fetched"] = {k: fetched[k] for k in sorted(fetched) if fetched[k]}
    out["cards"] = rows
    return out, multi, unresolved, reused


def _faces_ok(faces) -> bool:
    """Is `faces` a card file's faces list ([{name, type, mana, text}])?"""
    return (isinstance(faces, list) and len(faces) > 1
            and all(isinstance(f, dict) and all(isinstance(f.get(k), str)
                                                for k in ("name", "type", "mana", "text"))
                    for f in faces))


# ---- Box card lists and pull odds ----

def box_card_plan(rows: list, cards_out: dict) -> dict | None:
    """What a set's box card list is built from: {code, kinds: {row kind:
    {label, packs, ev, cfg}}} for the box rows whose type compute_box_ev
    found a booster model for (its `cards_out`), each with the row's label
    and published EV (None when withheld), the MTGJSON pack count (None when
    unknown) and that booster model. None when no row has a model."""
    types = cards_out.get("types") or {}
    kinds: dict = {}
    for r in rows:
        t = types.get(r["type"])
        if t and r["kind"] not in kinds:
            kinds[r["kind"]] = {"label": r["label"], "packs": t["packs"],
                                "ev": r.get("ev"), "cfg": t["cfg"]}
    if not kinds or not cards_out.get("code"):
        return None
    return {"code": cards_out["code"], "kinds": kinds}


def nominal_finish(finishes, sheet_fin: str) -> str:
    """The finish of a booster sheet entry that has no price: the sheet's
    own finish (sheet_finish) if the printing has it, else the next one in
    finish_order's preference. `finishes` is the printing's finishes (None
    or empty when unknown: the sheet's own finish)."""
    order = {"etched": ("etched", "foil", "nonfoil"),
             "foil": ("foil", "etched", "nonfoil")}.get(sheet_fin, ("nonfoil", "foil", "etched"))
    for f in order:
        if f in (finishes or ()):
            return f
    return order[0]


def booster_card_odds(cfg: dict, finish_of) -> tuple:
    """Pull odds per (card, finish) for ONE pack of an MTGJSON booster model
    (its shape is described in _pack_ev_from_booster; a sheet may also be
    `fixed` or `allowDuplicates`). finish_of(uuid, sheet_fin) names the
    finish of a sheet entry (sheet_fin: the sheet's finish, sheet_finish). Returns (odds, pack_size): odds[(uuid, finish)]
    = [pack, copies], the probability that a pack holds at least one copy
    and the expected copies per pack; pack_size is the expected number of
    cards in a pack, which the copies add up to.
    A slot that takes k cards from a sheet of total weight S gives a card of
    weight w k*w/S copies. On a fixed sheet, or one that never repeats a card
    in a pack (no allowDuplicates), a pack holds the card at most once, so
    the chance of holding it equals its expected copies, min(1, k*w/S); on a
    sheet that allows duplicates it is 1 - (1 - w/S)**k. Sheets of one pack
    layout are independent, and layouts are weighted like the EV weights them.
    """
    sheets = cfg.get("sheets") or {}
    boosters = cfg.get("boosters") or []
    total_w = cfg.get("boostersTotalWeight") or sum(b.get("weight", 0) for b in boosters)
    odds: dict = {}
    size = 0.0
    if not total_w:
        return odds, size
    # Per sheet: can a slot hold a card twice, and [(entry key, w/S)].
    entries: dict = {}
    for name, sh in sheets.items():
        cards = sh.get("cards") or {}
        sw = sh.get("totalWeight") or sum(cards.values())
        if not sw:
            continue
        fin = sheet_finish(name, sh)
        once = bool(sh.get("fixed")) or not sh.get("allowDuplicates")
        entries[name] = (once, [((u, finish_of(u, fin)), w / sw) for u, w in cards.items()])
    for b in boosters:
        bw = b.get("weight", 0)
        if not bw:
            continue
        lw = bw / total_w
        absent: dict = {}   # probability that this layout holds no copy
        copies: dict = {}
        for name, k in (b.get("contents") or {}).items():
            if name not in entries:
                continue    # a slot whose sheet the model does not describe
            once, sheet = entries[name]
            size += lw * k
            for key, share in sheet:
                c = k * share
                p = min(1.0, c) if once else 1 - (1 - share) ** k
                copies[key] = copies.get(key, 0.0) + c
                absent[key] = absent.get(key, 1.0) * (1 - p)
        for key, c in copies.items():
            o = odds.setdefault(key, [0.0, 0.0])
            o[0] += lw * (1 - absent[key])
            o[1] += lw * c
    return odds, size


def finish_prices(allp: dict, uuid, finish: str) -> dict:
    """{tcg, ck}: TCGplayer and Card Kingdom retail for one copy of a card in
    one finish, rounded to cents, None where MTGJSON has no price. A
    TCGplayer price the outlier guard rejects is None, and `outlier` then
    holds {tcg, ck}, the prices compared (tcg_retail_guarded)."""
    paper = (allp.get(uuid) or {}).get("paper", {})
    key = "normal" if finish == "nonfoil" else finish
    tcg, _fin, outlier = tcg_retail_guarded(paper, (key,), uuid)
    ck = _latest_price(((paper.get("cardkingdom") or {}).get("retail") or {}).get(key))
    out = {"tcg": _cents(tcg), "ck": _cents(ck)}
    if outlier:
        out["outlier"] = outlier
    return out


def _card_order(card: dict) -> tuple:
    """Sort key of a box card: set, then collector number, then uuid."""
    m = re.match(r"[0-9]+", card["num"])
    return (card["set"], int(m.group()) if m else math.inf, card["num"], card["uuid"])


def box_cards_doc(set_name: str, plan: dict, details_of, allp: dict) -> dict:
    """The card list of one set's boxes, cards/boxes/<code>.json, still
    without updated_at and fetched (update_card_files adds them). `plan` is
    the set's box_card_plan and details_of(uuid) returns a card's details
    (card_details) or None when they are not known this run.
    `kinds` has one entry per box row with a booster model: its label, pack
    count, pack_size, EV, the model's source sets, `unresolved`, the
    (card, finish) entries left out for want of details, and `spread`, the
    simulated boxes (spread_summary) when add_box_spreads gave the kind one. Each card lists per
    kind its pull odds for every finish it can be pulled in (`odds`, see
    booster_card_odds), rounded to 6 significant digits. `prices` runs
    parallel to `cards`: prices[i] holds one [tcg, ck] pair (the price of one
    copy, see finish_prices) per finish of cards[i] that has odds in any
    kind, in the order nonfoil, foil, etched. A sheet entry has the finish
    whose TCGplayer price the EV reads (sheet_price), so prices times copies
    times packs adds up to the EV; without a price it has its
    nominal_finish. `outliers` lists the entries whose TCGplayer price the
    outlier guard left out: [{uuid, finish, tcg, ck}], in file order."""
    memo: dict = {}

    def finish_of(uuid, sheet_fin):
        key = (uuid, sheet_fin)
        if key not in memo:
            fin = sheet_price(allp, uuid, sheet_fin)[1]
            memo[key] = FINISH_NAMES[fin] if fin else nominal_finish(
                (details_of(uuid) or {}).get("finishes"), sheet_fin)
        return memo[key]

    kinds: dict = {}
    cards: dict = {}
    for kind, k in plan["kinds"].items():
        odds, pack_size = booster_card_odds(k["cfg"], finish_of)
        unresolved = 0
        for (uuid, fin), (pack, copies) in odds.items():
            card = cards.get(uuid)
            if card is None:
                det = details_of(uuid)
                if det is None:
                    unresolved += 1
                    continue
                card = cards[uuid] = dict(det, prices={}, odds={})
            if fin not in card["prices"]:
                card["prices"][fin] = finish_prices(allp, uuid, fin)
            card["odds"].setdefault(kind, {})[fin] = {"pack": _sig6(pack), "copies": _sig6(copies)}
        kinds[kind] = {"label": k["label"], "packs": k["packs"], "pack_size": _sig6(pack_size),
                       "ev": k["ev"], "sources": _strs(k["cfg"].get("sourceSetCodes")),
                       "unresolved": unresolved} \
            | ({"spread": k["spread"]} if k.get("spread") else {})
    out, prices, outliers = [], [], []
    for card in sorted(cards.values(), key=_card_order):
        fins = [f for f in FINISHES if f in card["prices"]]
        prices.append([[card["prices"][f]["tcg"], card["prices"][f]["ck"]] for f in fins])
        for f in fins:
            o = card["prices"][f].get("outlier")
            if o:
                outliers.append({"uuid": card["uuid"], "finish": f, "tcg": o["tcg"], "ck": o["ck"]})
                print(f"  cards: [{set_name}] {card['name']} ({f}): TCGplayer ${o['tcg']:.2f} "
                      f"left out as an outlier (Card Kingdom ${o['ck']:.2f})", flush=True)
        card["odds"] = {kind: {f: o[f] for f in FINISHES if f in o}
                        for kind, o in card["odds"].items()}
        card["tcg_id"] = card_tcg_id(card, fins == ["etched"])
        out.append({key: card[key] for key in BOX_CARD_KEYS if key in card})
    return {"schema": CARDS_SCHEMA, "set": set_name, "code": plan["code"],
            "kinds": kinds, "outliers": outliers, "cards": out, "prices": prices}


def plan_sources(plan: dict) -> dict:
    """{uuid: set codes that may describe the card} for every card on the
    sheets of a set's booster models: the sourceSetCodes of the models that
    list it (MTGJSON does not say which of them a sheet's card is from)."""
    out: dict = {}
    for k in plan["kinds"].values():
        codes = tuple(c for c in _strs(k["cfg"].get("sourceSetCodes")) if _SET_CODE_RE.match(c))
        for sh in (k["cfg"].get("sheets") or {}).values():
            for u in sh.get("cards") or {}:
                have = out.get(u)
                out[u] = codes if have is None or have == codes \
                    else tuple(dict.fromkeys(have + codes))
    return out


# ---- Box EV spread: simulated boxes ----
# The EV is the average box; the spread says how far one box strays from it.
# SPREAD_BOXES boxes are opened from MTGJSON's booster model with today's
# prices, by the rules the EV uses: the same model and pack count, TCGplayer
# retail by sheet_price (outlier guarded), and the $1 rule: a card under
# BOX_EV_BULK_THRESHOLD is worth 0, as is a card without a price. A pack
# picks a layout by weight; each slot of k cards draws them from its sheet,
# with replacement on a sheet that allows duplicates, else k distinct cards,
# each by weight among those not drawn yet; a fixed sheet gives its fixed
# contents. The generator is seeded by set code and kind, so the same prices
# always give the same figures. Pure Python, no numpy.
# Speed: only the cards worth something are drawn one by one. How many draws
# of a slot hit one of them is drawn first (binomial for draws with
# replacement, hypergeometric for distinct draws from a sheet of equal
# weights), so the many cards worth 0 cost next to nothing. Distinct draws
# from a sheet of unequal weights go card by card, its cards worth 0 grouped
# by weight. Each method draws from exactly the distribution described above.
SPREAD_BOXES = 10_000
# The spread is optional: no further kind is simulated once less than this
# much of the run budget is left, so the card lists still get their time.
SPREAD_RESERVE_SECONDS = 180
SPREAD_BINS = 20
# Share of boxes the histogram's range reaches; the few boxes above it count
# in the last bin, so one rare huge box does not squash every other bar.
SPREAD_BINS_COVER = 0.99


def _binomial(rng: random.Random, n: int, p: float, log_q: float) -> int:
    """Successes in n trials of chance p (0 < p <= 0.5; log_q = log(1 - p)),
    by the waiting times between successes: about n * p + 1 draws."""
    hits, at = 0, 0
    while True:
        at += int(math.log(1.0 - rng.random()) / log_q) + 1
        if at > n:
            return hits
        hits += 1


class _DrawSheet:
    """Draws with replacement from one sheet, also used for a slot of one
    card from a sheet that never repeats a card (one draw is the same
    either way). draw(rng, n) is the worth of n draws."""
    __slots__ = ("vals", "cum", "p", "log_q", "flip")

    def __init__(self, vals: list, weights: list, total):
        self.vals = vals
        self.cum = list(itertools.accumulate(weights))
        p = min(1.0, self.cum[-1] / total)
        # Count the misses when hits are the likelier outcome.
        self.flip = p > 0.5
        self.p = 1.0 - p if self.flip else p
        self.log_q = math.log1p(-self.p) if 0 < self.p < 1 else 0.0

    def draw(self, rng: random.Random, n: int) -> float:
        hits = _binomial(rng, n, self.p, self.log_q) if self.p > 0 else 0
        if self.flip:
            hits = n - hits
        if not hits:
            return 0.0
        return math.fsum(rng.choices(self.vals, cum_weights=self.cum, k=hits))


class _EqualOnceSheet:
    """k distinct cards a slot from a sheet whose cards all weigh the same:
    the number of cards worth something in a slot is hypergeometric, and
    which they are is a plain sample of that many of them. Slots without
    one are skipped over by their waiting time."""
    __slots__ = ("vals", "n", "_by_k")

    def __init__(self, vals: list, n: int):
        self.vals = vals
        self.n = n
        self._by_k: dict = {}

    def _law(self, k: int) -> tuple:
        """(log of the chance of none in a slot, or None when it is 0;
        cumulative chances of 1, 2, ... of them)."""
        law = self._by_k.get(k)
        if law is None:
            v, n = len(self.vals), self.n
            all_ways = math.comb(n, k)
            pmf = [math.comb(v, m) * math.comb(n - v, k - m) / all_ways
                   for m in range(min(v, k) + 1)]
            law = self._by_k[k] = (math.log(pmf[0]) if pmf[0] > 0 else None,
                                   list(itertools.accumulate(pmf[1:])))
        return law

    def draw(self, rng: random.Random, slots: int, k: int) -> float:
        k = min(k, self.n)
        log_none, cum = self._law(k)
        total, at = 0.0, 0
        while True:
            at += 1 if log_none is None \
                else int(math.log(1.0 - rng.random()) / log_none) + 1
            if at > slots:
                return total
            m = 1 + min(bisect.bisect_right(cum, rng.random() * cum[-1]), len(cum) - 1)
            total += math.fsum(rng.sample(self.vals, m))


class _WeightedOnceSheet:
    """k distinct cards a slot from a sheet of unequal weights, card by
    card: each draw takes a card by weight among those not drawn yet. The
    cards worth 0 are grouped by weight (only how many of each weight are
    left matters); a card worth something is drawn by weight among them,
    drawing again on one already taken, which keeps those odds exact."""
    __slots__ = ("vals", "vw", "cum", "vtotal", "zw", "zn", "ztotal", "n")

    def __init__(self, vals: list, weights: list, zero_weights: list):
        self.vals, self.vw = vals, weights
        self.cum = list(itertools.accumulate(weights))
        self.vtotal = self.cum[-1]
        groups: dict = {}
        for w in zero_weights:
            groups[w] = groups.get(w, 0) + 1
        self.zw = list(groups)
        self.zn = [groups[w] for w in self.zw]
        self.ztotal = sum(w * c for w, c in groups.items())
        self.n = len(vals) + len(zero_weights)

    def draw(self, rng: random.Random, slots: int, k: int) -> float:
        k = min(k, self.n)
        rnd, nv, last = rng.random, len(self.vals), len(self.cum) - 1
        total = 0.0
        for _ in range(slots):
            zn = list(self.zn)
            z, vleft, zleft = self.ztotal, self.vtotal, self.n - nv
            got: set = set()
            for _d in range(k):
                r = rnd() * (z + vleft)
                if zleft and (r < z or len(got) == nv):
                    i = len(zn) - 1
                    for j, w in enumerate(self.zw):
                        if r < zn[j] * w:
                            i = j
                            break
                        r -= zn[j] * w
                    while not zn[i]:
                        i -= 1
                    zn[i] -= 1
                    zleft -= 1
                    z -= self.zw[i]
                    continue
                for _t in range(64):
                    i = min(bisect.bisect_right(self.cum, rnd() * self.vtotal), last)
                    if i not in got:
                        break
                else:
                    # Nearly all the weight is taken: draw among the rest.
                    rest = [j for j in range(nv) if j not in got]
                    i = rng.choices(rest, weights=[self.vw[j] for j in rest])[0]
                got.add(i)
                vleft -= self.vw[i]
                total += self.vals[i]
        return total


def _spread_sheets(cfg: dict, value_of) -> dict:
    """{sheet name: (mode, data)} for the sheets of one booster model whose
    cards are worth something (a sheet of cards worth 0 adds 0 and is left
    out). Modes: 'fixed' (data: the mean worth of one card of the slot, as
    the EV counts it), 'draw' (with replacement: _DrawSheet), 'once' (no
    card twice in a slot: (_DrawSheet for slots of one card, the sheet for
    longer slots)). value_of(uuid, sheet_fin) is a sheet entry's worth in
    dollars (sheet_fin: sheet_finish)."""
    out: dict = {}
    for name, sh in (cfg.get("sheets") or {}).items():
        cards = sh.get("cards") or {}
        total = sh.get("totalWeight") or sum(cards.values())
        if not total:
            continue
        fin = sheet_finish(name, sh)
        entries = [(value_of(u, fin), w) for u, w in cards.items() if w and w > 0]
        worth = [(v, w) for v, w in entries if v]
        if not worth:
            continue
        if sh.get("fixed"):
            out[name] = ("fixed", math.fsum(v * w for v, w in entries) / total)
            continue
        vals, weights = [v for v, _w in worth], [w for _v, w in worth]
        single = _DrawSheet(vals, weights, total)
        if sh.get("allowDuplicates"):
            out[name] = ("draw", single)
            continue
        zero = [w for v, w in entries if not v]
        if len({w for _v, w in entries}) == 1:
            out[name] = ("once", (single, _EqualOnceSheet(vals, len(entries))))
        else:
            out[name] = ("once", (single, _WeightedOnceSheet(vals, weights, zero)))
    return out


def simulate_boxes(cfg: dict, packs: int, value_of, rng: random.Random,
                   boxes: int = SPREAD_BOXES) -> list:
    """The worth of each of `boxes` simulated boxes of `packs` packs of one
    MTGJSON booster model (its shape: _pack_ev_from_booster), the sheets
    valued by value_of (see _spread_sheets). A slot whose sheet the model
    does not describe is worth 0, as in the EV. Draws with replacement from
    one sheet are pooled per box (they do not depend on the pack they land
    in), as are a sheet's slots of one layout."""
    sheets = _spread_sheets(cfg, value_of)
    pools: list = []        # the _DrawSheet of every pooled sheet
    pool_at: dict = {}
    layouts, weights = [], []
    for b in cfg.get("boosters") or []:
        bw = b.get("weight", 0)
        if not bw or bw <= 0:
            continue
        fixed, pooled, once = 0.0, [], []
        for name, k in (b.get("contents") or {}).items():
            if name not in sheets or not k:
                continue
            mode, data = sheets[name]
            if mode == "fixed":
                fixed += k * data
                continue
            if mode == "once" and k > 1:
                once.append((data[1], k))
                continue
            single = data[0] if mode == "once" else data
            if id(single) not in pool_at:
                pool_at[id(single)] = len(pools)
                pools.append(single)
            pooled.append((pool_at[id(single)], k))
        layouts.append((fixed, pooled, once))
        weights.append(bw)
    if not layouts:
        return [0.0] * boxes
    cum = list(itertools.accumulate(weights))
    ids = range(len(layouts))
    out = []
    for _ in range(boxes):
        if len(layouts) == 1:
            counts = ((0, packs),)
        else:
            seen: dict = {}
            for i in rng.choices(ids, cum_weights=cum, k=packs):
                seen[i] = seen.get(i, 0) + 1
            counts = sorted(seen.items())
        need = [0] * len(pools)
        total = 0.0
        for i, c in counts:
            fixed, pooled, once = layouts[i]
            total += fixed * c
            for s, k in pooled:
                need[s] += k * c
            for sheet, k in once:
                total += sheet.draw(rng, c, k)
        for s, n in enumerate(need):
            if n:
                total += pools[s].draw(rng, n)
        out.append(total)
    return out


def _quantile(sorted_vals: list, q: float) -> float:
    """The q quantile of sorted values, interpolating between neighbours."""
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _nice_width(raw: float) -> float:
    """The smallest of 1, 2, 2.5 and 5 times a power of ten that is at least
    `raw` (0.01 for nothing to cover)."""
    if raw <= 0.01:
        return 0.01
    mag = 10.0 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if m * mag >= raw * (1 - 1e-9):
            return m * mag
    return 10 * mag


def spread_summary(totals: list, bins: int = SPREAD_BINS) -> dict:
    """The box file's spread of simulated box values, in dollars to cents:
    {boxes, mean, p10, p25, p50, p75, p90, bins: {start, width, counts}}.
    The quantiles interpolate between neighbouring boxes. The histogram has
    `bins` bins of a round width (_nice_width) from a multiple of it at or
    below the lowest box, wide enough to reach the SPREAD_BINS_COVER
    quantile; the boxes above its range count in the last bin, so the counts
    add up to `boxes`."""
    vals = sorted(totals)
    out = {"boxes": len(vals), "mean": round(math.fsum(vals) / len(vals), 2)}
    for p in (10, 25, 50, 75, 90):
        out[f"p{p}"] = round(_quantile(vals, p / 100), 2)
    lo, hi = vals[0], _quantile(vals, SPREAD_BINS_COVER)
    width = _nice_width((hi - lo) / bins)
    start = math.floor(lo / width) * width
    while start + bins * width < hi:
        width = _nice_width(width * 1.001)
        start = math.floor(lo / width) * width
    counts = [0] * bins
    for v in vals:
        counts[min(bins - 1, max(0, int((v - start) // width)))] += 1
    out["bins"] = {"start": round(start, 2), "width": round(width, 2), "counts": counts}
    return out


def row_spread(full: dict) -> dict:
    """A prices.json box row's spread from its box file's (spread_summary):
    {p10, p50, p90, boxes}, rounded to a step of $1 when p90 is under $150,
    $5 when it is under $1,500, else $10."""
    step = 1 if full["p90"] < 150 else 5 if full["p90"] < 1500 else 10
    out = {p: int(math.floor(full[p] / step + 0.5) * step) for p in ("p10", "p50", "p90")}
    out["boxes"] = full["boxes"]
    return out


def box_spread(code: str, kind: str, cfg: dict, packs: int, allp: dict,
               boxes: int = SPREAD_BOXES) -> dict:
    """spread_summary of `boxes` simulated boxes of one set's box of one
    kind: `packs` packs of booster model `cfg`, each sheet entry worth its
    TCGplayer retail by the EV's own lookup (sheet_price, outlier guarded)
    when that is at least BOX_EV_BULK_THRESHOLD, else 0 (no price: 0). The
    generator is random.Random(zlib.crc32(f"{code}:{kind}")), so the same
    prices give the same figures."""
    memo: dict = {}

    def value_of(uuid, sheet_fin):
        key = (uuid, sheet_fin)
        if key not in memo:
            p = sheet_price(allp, uuid, sheet_fin)[0]
            memo[key] = p if p is not None and p >= BOX_EV_BULK_THRESHOLD else 0.0
        return memo[key]

    rng = random.Random(zlib.crc32(f"{code}:{kind}".encode()))
    return spread_summary(simulate_boxes(cfg, packs, value_of, rng, boxes))


def _put_after(row: dict, after: str, key: str, value) -> None:
    """Set row[key] = value, placed right after the key `after` (at the end
    when `after` is missing), in place."""
    items = [(k, v) for k, v in row.items() if k != key]
    row.clear()
    for k, v in items:
        row[k] = v
        if k == after:
            row[key] = value
    row.setdefault(key, value)


def add_box_spreads(box_results: dict, plans: dict, allp: dict) -> dict:
    """Simulate the boxes of every box row priced this run that has a
    published EV, a pack count and a booster model (its set's box_card_plan
    in `plans`, fetch_box_prices.card_plans): the row gets `spread`
    (row_spread, right after `packs`) and the plan's kind gets the box
    file's (spread_summary), which box_cards_doc writes. Once less than
    SPREAD_RESERVE_SECONDS of the run budget is left, the remaining kinds
    go without; the page copes. Rows carried from an earlier run keep the
    spread they had. Returns {"<code>:<kind>": (seconds, simulated mean,
    published EV)} for the log and the measurements."""
    timings: dict = {}
    skipped = 0
    failed: list = []
    for set_name, plan in plans.items():
        for r in box_results.get(set_name) or []:
            if r.get("carried_from"):
                continue
            r.pop("spread", None)
            k = plan["kinds"].get(r.get("kind"))
            # The plan's kind is this row's (same EV and pack count).
            if not k or not k.get("cfg") or r.get("ev") is None or not r.get("packs") \
                    or k.get("ev") != r["ev"] or k.get("packs") != r["packs"]:
                continue
            if budget_left() < SPREAD_RESERVE_SECONDS:
                skipped += 1
                continue
            t0 = time.monotonic()
            # One try for the box file's spread and the row's, so a failure
            # leaves neither and the two always agree.
            try:
                if "spread" not in k:
                    k["spread"] = box_spread(plan["code"], r["kind"], k["cfg"], r["packs"], allp)
                _put_after(r, "packs", "spread", row_spread(k["spread"]))
                timings[f"{plan['code']}:{r['kind']}"] = (time.monotonic() - t0,
                                                         k["spread"]["mean"], r["ev"])
            except Exception as e:
                print(f"  spread: [{set_name}] {r['kind']} failed: {e}", flush=True)
                failed.append(f"{plan['code']}:{r['kind']}")
                k.pop("spread", None)
                r.pop("spread", None)
                timings.pop(f"{plan['code']}:{r['kind']}", None)
                continue
    total = sum(t for t, _m, _e in timings.values())
    far = [key for key, (_t, m, ev) in timings.items() if ev and abs(m / ev - 1) > 0.02]
    print(f"Box spread: {len(timings)} kinds, {SPREAD_BOXES} simulated boxes each, "
          f"in {total:.1f}s" + (f"; {skipped} left out, run budget nearly spent" if skipped else "")
          + (f"; mean more than 2% off the EV: {', '.join(far)}" if far else ""), flush=True)
    if failed:
        # Unlike the budget skip, a failure is a bug: the tiles lose their
        # typical box line with nothing else in the run summary to say so.
        print(f"::warning::Box spread failed for {len(failed)} of {len(failed) + len(timings)} "
              f"box types ({', '.join(failed[:5])}{', ...' if len(failed) > 5 else ''}); "
              f"they go without a spread today", flush=True)
    return timings


# ---- Card to box index (box_index.json) ----
# Which box kinds can hold a card, for the page's "Boxes that can hold it"
# and want list planner, without loading the large box files. Keys are
# norm(full card name), as in cards_index.json (index_name: a reversible
# card counts as its one face); `aliases` maps the norm of a multi face
# card's front face to its full name key. `in` lists [box file stem,
# kind, finish, pack chance] or [..., pack chance, copies per pack] for
# every kind a prices.json box row points at (cards_file, cards_kind); the
# chance that one pack holds the
# card in that finish, to 4 significant digits (two printings of one name in
# one kind and finish count as either: 1 - (1 - a)(1 - b)). The finish is
# the one the box file lists the entry under, which is its priced finish
# (box_cards_doc): a foil sheet card with no foil TCGplayer price but a
# nonfoil one is listed as nonfoil, so a price that appears or goes away can
# move an entry between finishes. An entry gets a fifth value, the expected
# copies per pack (the odds' copies summed over those printings, 4
# significant digits), when it differs from the chance: a pack can hold
# several copies (an LTR Jumpstart pack holds 1.6 Plains on average over
# its two printings, while the chance of any is 0.36), so chance times
# packs undercounts a box's copies up to 5 times (ONE Jumpstart basics).
# Without a fifth value the copies equal the chance.
# No updated_at: the file is byte identical, and so not rewritten, while
# the odds and those finishes stay.
BOX_INDEX_SCHEMA = 1


def _sig4(v: float) -> float:
    """v rounded to 4 significant digits."""
    return float(f"{v:.4g}")


def index_name(name: str) -> str:
    """The name a card is indexed under: its own, except that a reversible
    card, whose MTGJSON name repeats its faces ("Blood Crypt // Blood
    Crypt"), is indexed under one copy of them, like the other printings."""
    faces = name.split(" // ")
    half = len(faces) // 2
    if len(faces) % 2 == 0 and faces[:half] == faces[half:]:
        return " // ".join(faces[:half])
    return name


def build_box_index(root: Path, box_results: dict) -> dict:
    """{schema, aliases, cards} from the box files the rows of box_results
    point at (see the section comment above)."""
    kinds_of: dict = {}
    for rows in box_results.values():
        for r in rows or []:
            if isinstance(r.get("cards_kind"), str) and _pointer_ok(root, r.get("cards_file"), "boxes"):
                kinds_of.setdefault(r["cards_file"], set()).add(r["cards_kind"])
    chance: dict = {}   # key -> {(stem, kind, finish): chance of none}
    copies: dict = {}   # key -> {(stem, kind, finish): expected copies per pack}
    names: dict = {}
    for pointer in sorted(kinds_of):
        stem = Path(pointer).stem
        doc = json.loads((root / pointer).read_text(encoding="utf-8"))
        for c in doc.get("cards") or []:
            name, odds = c.get("name"), c.get("odds")
            name = index_name(name) if isinstance(name, str) else ""
            key = norm(name)
            if not key or not isinstance(odds, dict):
                continue
            for kind in sorted(kinds_of[pointer]):
                for fin, o in (odds.get(kind) or {}).items():
                    pack = _finite(o.get("pack")) if isinstance(o, dict) else None
                    if fin not in FINISHES or pack is None or pack <= 0:
                        continue
                    none = chance.setdefault(key, {})
                    none[(stem, kind, fin)] = none.get((stem, kind, fin), 1.0) * (1 - min(pack, 1.0))
                    cp = copies.setdefault(key, {})
                    cp[(stem, kind, fin)] = cp.get((stem, kind, fin), 0.0) + (_finite(o.get("copies")) or pack)
                    names.setdefault(key, set()).add(name)

    def entry(key, at):
        out = [*at, _sig4(1 - chance[key][at])]
        n = _sig4(copies[key][at])
        return out + [n] if n != out[3] else out

    cards = {key: {"name": min(names[key]), "in": sorted(entry(key, at) for at in chance[key])}
             for key in sorted(chance)}
    aliases: dict = {}
    for key, e in cards.items():
        if " // " in e["name"]:
            front = norm(e["name"].split(" // ")[0])
            if front and front not in cards and (front not in aliases or key < aliases[front]):
                aliases[front] = key
    return {"schema": BOX_INDEX_SCHEMA, "aliases": dict(sorted(aliases.items())), "cards": cards}


def dump_box_index(doc: dict) -> str:
    """box_index.json text: the header keys on their own lines, then one
    card per line, keys sorted (deterministic)."""
    def one(v):
        return json.dumps(v, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

    lines = ",\n".join(f"{one(k)}:{one(v)}" for k, v in sorted(doc["cards"].items()))
    return (f'{{"schema":{one(doc["schema"])},\n"aliases":{one(doc["aliases"])},\n'
            f'"cards":{{\n{lines}\n}}}}\n')


def write_box_index(root: Path, box_results: dict) -> bool:
    """Write box_index.json from the box files prices.json points at, only
    when its text changed. An index without cards is not written (the old
    one stays). Returns whether the file was written."""
    doc = build_box_index(root, box_results)
    path = root / "box_index.json"
    if not doc["cards"]:
        print("Box index: no box card files to index, box_index.json left as it was", flush=True)
        return False
    text = dump_box_index(doc)
    try:
        same = path.read_text(encoding="utf-8") == text
    except OSError:
        same = False
    n_in = sum(len(e["in"]) for e in doc["cards"].values())
    print(f"Box index: {len(doc['cards'])} cards, {n_in} box kind entries, "
          f"{len(doc['aliases'])} aliases" + (", unchanged" if same else ""), flush=True)
    if not same:
        _write_atomic(path, text)
    return not same


# ---- Card files: previous run, details of other sets, writing, cleanup ----

def dump_cards_file(doc: dict) -> str:
    """Serialize a card file: the header keys, then `cards` with one card
    per line, then `prices` with one short line per card (prices[i] belongs
    to cards[i]). A daily diff then touches little more than the price lines
    that changed. Non ASCII text is written as is (the file is UTF-8);
    allow_nan=False refuses NaN and Infinity. Raises ValueError when the two
    lists differ in length, so a file whose prices would sit against the
    wrong cards is never written."""
    def one(v):
        return json.dumps(v, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

    if len(doc["cards"]) != len(doc["prices"]):
        raise ValueError(f"{len(doc['cards'])} cards but {len(doc['prices'])} price lines")
    head = [f"{one(k)}:{one(v)}" for k, v in doc.items() if k not in ("cards", "prices")]
    cards = ",\n".join(one(c) for c in doc["cards"])
    prices = ",\n".join(one(p) for p in doc["prices"])
    return ("{" + ",\n".join(head) + ',\n"cards":[\n' + cards
            + '\n],\n"prices":[\n' + prices + "\n]}\n")


def write_cards_file(path: Path, doc: dict) -> None:
    """Write one card file atomically; a failed write leaves no .tmp behind."""
    try:
        _write_atomic(path, dump_cards_file(doc))
    except Exception:
        (path.parent / (path.name + ".tmp")).unlink(missing_ok=True)
        raise


def read_cards_file(path: Path) -> dict:
    """A card file an earlier run wrote, as {fetched: {set code: date},
    cards: {uuid: card}}; both empty when the file is missing, unreadable or
    of another schema. Only read to reuse card details."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("schema") != CARDS_SCHEMA:
            raise ValueError("another schema")
        fetched = {k: v for k, v in (doc.get("fetched") or {}).items()
                   if isinstance(k, str) and isinstance(v, str)}
        cards = {c["uuid"]: c for c in doc["cards"]
                 if isinstance(c, dict) and isinstance(c.get("uuid"), str)}
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return {"fetched": {}, "cards": {}}
    return {"fetched": fetched, "cards": cards}


def reusable_details(card) -> dict | None:
    """The card details of a previous box file's card (its odds left out),
    or None when it is not in the shape box_cards_doc writes."""
    need = ("uuid", "name", "type", "mana", "mv", "colors", "rarity", "set", "num",
            "img", "text", "keywords", "tcg_id", "finishes")
    if not isinstance(card, dict) or any(k not in card for k in need) \
            or not _SET_CODE_RE.match(str(card["set"])) \
            or ("faces" in card and not _faces_ok(card["faces"])):
        return None
    return {k: card[k] for k in BOX_DETAIL_KEYS if k in card}


def want_details(wanted: dict, uuid: str, likely: tuple, unlikely: tuple = ()) -> None:
    """Note in `wanted` that a card's details are needed from one of the set
    files `likely`, or failing those from one of `unlikely` (sets whose cards
    the previous card file already holds, so a card it lacks is probably not
    theirs). wanted[uuid] = (likely codes, unlikely codes), merged over the
    card files that want the card."""
    a, b = wanted.get(uuid, ((), ()))
    a = tuple(dict.fromkeys(a + tuple(likely)))
    wanted[uuid] = (a, tuple(c for c in dict.fromkeys(b + tuple(unlikely)) if c not in a))


def pick_source_set(wanted: dict) -> str | None:
    """The set file to download next for the card lists: the one that may
    describe the most cards still unknown (largest need first, ties by code).
    `wanted` is filled by want_details. A card counts toward each of its
    likely sets not tried yet this run (_SETS_READ), and toward its unlikely
    ones only once the likely ones are used up; a card already in
    _CARD_DETAILS counts toward none. None when no download can help."""
    need: dict = {}
    for u, (likely, unlikely) in wanted.items():
        if u in _CARD_DETAILS:
            continue
        codes = [c for c in likely if c not in _SETS_READ] \
            or [c for c in unlikely if c not in _SETS_READ]
        for c in codes:
            need[c] = need.get(c, 0) + 1
    return min(need, key=lambda c: (-need[c], c)) if need else None


def fetch_wanted_details(wanted: dict, interest: set, guard: PhaseGuard) -> tuple:
    """Download the MTGJSON set files that describe the cards in `wanted`
    (see want_details and pick_source_set), each at most once per run, until
    none is left to try or `guard` stops (run budget spent, repeated
    failures). Each file read adds the details of every card in `interest`
    it holds to _CARD_DETAILS. Returns (files downloaded, files that failed)."""
    done = failed = 0
    session = None
    while True:
        code = pick_source_set(wanted)
        if code is None or not guard.ok():
            break
        session = session or make_session(TCGCSV_UA)
        if read_set_cards(code, session, interest):
            done += 1
            guard.success()
        else:
            failed += 1
            guard.failure(code)
        time.sleep(0.2)  # stay polite between set files
    return done, failed


def _pointer_ok(root: Path, pointer, sub: str) -> bool:
    """Is `pointer` the path of an existing card file in cards/<sub>?"""
    m = re.fullmatch(rf"cards/{sub}/([a-z0-9-]+\.json)", pointer) \
        if isinstance(pointer, str) else None
    return bool(m) and (root / "cards" / sub / m.group(1)).is_file()


def point_at_card_files(root: Path, crack_results: dict, box_results: dict,
                        previous: dict, written_boxes: dict, kept_sets: set) -> None:
    """Set or clear the card file pointers of prices.json, in place, so that
    every pointer names a file that exists.
    crack[deck].cards_file: the deck's file, when there is one (written this
    run, or kept from the previous run for a carried deck).
    Box rows: cards_file and cards_kind for a row whose kind is in the file
    written this run (`written_boxes`: {set_name: (code, kinds)}); a row of a
    set in `kept_sets` (carried, or its MTGJSON data failed this run) keeps
    the pointers the previous prices.json had for the same set and kind; any
    other row has none."""
    for did, entry in crack_results.items():
        pointer = f"cards/decks/{did}.json"
        if _pointer_ok(root, pointer, "decks"):
            entry["cards_file"] = pointer
        else:
            entry.pop("cards_file", None)
    prev_boxes = previous.get("boxes") if isinstance(previous.get("boxes"), dict) else {}
    for set_name, rows in box_results.items():
        code, kinds = written_boxes.get(set_name, (None, ()))
        old = {r.get("kind"): r for r in prev_boxes.get(set_name) or [] if isinstance(r, dict)} \
            if set_name in kept_sets else {}
        for r in rows:
            r.pop("cards_file", None)
            r.pop("cards_kind", None)
            if r.get("kind") in kinds:
                r["cards_file"] = f"cards/boxes/{code.lower()}.json"
                r["cards_kind"] = r["kind"]
                continue
            o = old.get(r.get("kind")) or {}
            if _pointer_ok(root, o.get("cards_file"), "boxes") \
                    and isinstance(o.get("cards_kind"), str):
                r["cards_file"] = o["cards_file"]
                r["cards_kind"] = o["cards_kind"]


def update_card_files(root: Path, decks: list, crack_results: dict, box_results: dict,
                      previous: dict, updated_at: str, healthy: bool,
                      crack_cut: bool, box_cut: bool) -> dict | None:
    """Write this run's card files (cards/decks/<deck-id>.json for every deck
    priced this run, cards/boxes/<code>.json for every set with a booster
    model) and point crack_results and box_results at them, in place.

    Cards the run's own MTGJSON files do not describe (the cards of other
    sets on a booster sheet, the other face of a deck's split or adventure
    card) take their details from the previous card file while those are
    fresh (details_due), else from their set's file, downloaded once per run
    while the run budget lasts (fetch_wanted_details). What stays unknown is
    left out this run (a box's `unresolved` count, a deck row without
    `faces`) and tried again on the next.

    A deck or set this run did not reach (decklist or set file failed, phase
    cut short: `crack_cut`, `box_cut`) keeps its previous file and pointer.
    A run that is not `healthy` writes nothing.
    Returns the files to keep, {'decks': ids, 'boxes': lowercase set codes},
    with None for a directory in which nothing may be deleted (see
    prune_card_files); None when nothing was written."""
    deck_docs = {did: doc for did, doc in getattr(fetch_crack_values, "card_docs", {}).items()
                 if did in crack_results and not crack_results[did].get("carried_from")
                 and CARD_FILE_RE.match(f"{did}.json")}
    plans: dict = {}
    codes_seen: set = set()
    for set_name, plan in getattr(fetch_box_prices, "card_plans", {}).items():
        rows = box_results.get(set_name) or []
        if rows and not any(r.get("carried_from") for r in rows) \
                and _SET_CODE_RE.match(plan["code"]) and plan["code"] not in codes_seen:
            codes_seen.add(plan["code"])
            plans[set_name] = plan
    kept_sets = {s for s, rows in box_results.items() if s not in plans
                 and (any(r.get("carried_from") for r in rows)
                      or s in getattr(fetch_box_prices, "cards_failed", []))}
    if not healthy:
        point_at_card_files(root, crack_results, box_results, previous, {}, set(box_results))
        return None
    today = updated_at[:10]
    decks_dir, boxes_dir = root / "cards" / "decks", root / "cards" / "boxes"

    # 1. What the previous files know, and which cards need a set file.
    wanted: dict = {}       # uuid -> set codes that may describe it (want_details)
    interest: set = set()   # every uuid a set file read now should describe
    prev_decks: dict = {}
    for did, doc in deck_docs.items():
        multi = [r for r in doc["cards"] if r.get("_faces")]
        prev = prev_decks[did] = read_cards_file(decks_dir / f"{did}.json") if multi \
            else {"fetched": {}, "cards": {}}
        for r in multi:
            interest.add(r["uuid"])
            old = prev["cards"].get(r["uuid"]) or {}
            if r["uuid"] not in _CARD_DETAILS and _SET_CODE_RE.match(r["set"]) and (
                    not _faces_ok(old.get("faces"))
                    or details_due(r["set"], prev["fetched"].get(r["set"]), today)):
                want_details(wanted, r["uuid"], (r["set"],))
    prev_boxes: dict = {}
    gc_missing = gc_details_missing(previous)
    if gc_missing and plans:
        print("Card lists: stored box card details predate Game Changer flags, read again once", flush=True)
    for set_name, plan in plans.items():
        prev = read_cards_file(boxes_dir / f"{plan['code'].lower()}.json")
        prev["cards"] = {u: d for u, d in ((u, reusable_details(c))
                                           for u, c in prev["cards"].items()) if d}
        prev_boxes[set_name] = prev
        # Sets whose cards the previous file holds and that are not due yet.
        held = {c for c, when in prev["fetched"].items() if not box_details_due(c, when, today, gc_missing)}
        for u, codes in plan_sources(plan).items():
            interest.add(u)
            if u in _CARD_DETAILS:
                continue
            old = prev["cards"].get(u)
            if old is None:
                want_details(wanted, u, tuple(c for c in codes if c not in held),
                             tuple(c for c in codes if c in held))
            elif box_details_due(old["set"], prev["fetched"].get(old["set"]), today, gc_missing):
                want_details(wanted, u, (old["set"],))

    # 2. Download the set files those cards need, largest need first.
    guard = PhaseGuard("cards")
    downloads, failed = fetch_wanted_details(wanted, interest, guard)
    reused = 0

    # 3. Deck files.
    decks_dir.mkdir(parents=True, exist_ok=True)
    boxes_dir.mkdir(parents=True, exist_ok=True)
    n_rows = n_multi = n_unresolved = 0
    written_decks: set = set()
    for did, doc in deck_docs.items():
        try:
            out, multi, unresolved, from_prev = finish_deck_doc(doc, prev_decks[did], today)
            out = {k: out[k] for k in ("schema", "deck_id", "name", "source")} \
                | {"updated_at": updated_at} \
                | {k: out[k] for k in ("totals", "fetched")} \
                | ({"outliers": out["outliers"]} if out.get("outliers") else {}) \
                | {k: out[k] for k in ("cards", "prices")}
            write_cards_file(decks_dir / f"{did}.json", out)
        except Exception as e:
            # The deck keeps its previous file, if it has one.
            print(f"  cards: [{did}] card file not written: {e}", flush=True)
            continue
        written_decks.add(did)
        # The profile of the card list just written (deck_profile).
        crack_results[did]["profile"] = doc["profile"]
        n_rows += len(out["cards"])
        n_multi += multi
        n_unresolved += unresolved
        reused += from_prev

    # 4. Box files.
    allp = getattr(_get_allprices, "_data", None) or {}
    written_boxes: dict = {}   # set_name -> (code, kinds written)
    n_kinds = n_cards = n_entries = n_left_out = 0
    # Game Changer is a property of the card, not the printing: details kept
    # from a previous file take it from any printing of the same name read
    # this run, so the flag does not wait for their next refresh.
    read_now = list(_CARD_DETAILS.values()) + [r for doc in deck_docs.values() for r in doc["cards"]]
    names_read = {d.get("name") for d in read_now}
    gc_names = {d.get("name") for d in read_now if d.get("gc")}
    for set_name, plan in plans.items():
        prev = prev_boxes[set_name]
        from_prev: set = set()

        def details_of(uuid, prev=prev, from_prev=from_prev):
            det = _CARD_DETAILS.get(uuid)
            if det is None:
                det = prev["cards"].get(uuid)
                if det is not None:
                    from_prev.add(uuid)
                    if det.get("name") in names_read:
                        det = {k: v for k, v in det.items() if k != "gc"} \
                            | ({"gc": True} if det["name"] in gc_names else {})
            return det

        try:
            out = box_cards_doc(set_name, plan, details_of, allp)
            fetched: dict = {}
            for c in out["cards"]:
                _note_fetched(fetched, c["set"],
                              prev["fetched"].get(c["set"]) if c["uuid"] in from_prev else today)
            out = {k: out[k] for k in ("schema", "set", "code")} | {"updated_at": updated_at} \
                | {"kinds": out["kinds"],
                   "fetched": {k: fetched[k] for k in sorted(fetched) if fetched[k]}} \
                | ({"outliers": out["outliers"]} if out["outliers"] else {}) \
                | {"cards": out["cards"], "prices": out["prices"]}
            write_cards_file(boxes_dir / f"{plan['code'].lower()}.json", out)
        except Exception as e:
            # The set keeps its previous file and pointers, if it has them.
            print(f"  cards: [{set_name}] card file not written: {e}", flush=True)
            kept_sets.add(set_name)
            continue
        written_boxes[set_name] = (plan["code"], set(out["kinds"]))
        n_kinds += len(out["kinds"])
        n_cards += len(out["cards"])
        n_entries += sum(len(o) for c in out["cards"] for o in c["odds"].values())
        n_left_out += sum(k["unresolved"] for k in out["kinds"].values())
        reused += sum(1 for c in out["cards"] if c["uuid"] in from_prev)

    # 5. Pointers, and the files that stay.
    point_at_card_files(root, crack_results, box_results, previous, written_boxes, kept_sets)
    failed_ids = set(getattr(fetch_crack_values, "failed_ids", []))
    # A deck with a crack entry (priced or carried) or a failed decklist keeps
    # its file; a phase cut short only drops the decks gone from decks.json.
    keep_decks = {d["id"] for d in decks} if crack_cut else set(crack_results) | failed_ids
    kept_boxes = {Path(r["cards_file"]).stem for s in kept_sets for r in box_results[s]
                  if r.get("cards_file")} | set(getattr(fetch_box_prices, "cards_keep", ()))
    keep_boxes = None if box_cut else {c.lower() for c, _ in written_boxes.values()} | kept_boxes
    n_kept_decks = sum(1 for did, e in crack_results.items()
                       if did not in written_decks and e.get("cards_file"))
    n_kept_boxes = len({r["cards_file"] for s in kept_sets for r in box_results[s]
                        if r.get("cards_file")})
    print(f"Card lists: details: {downloads} set files downloaded ({failed} failed), "
          f"{reused} cards reused from the previous files"
          + (f"; stopped early ({guard.cut_short})" if guard.cut_short else ""), flush=True)
    print(f"Card lists: decks: {len(written_decks)} files written ({n_rows} rows, "
          f"{n_multi} with other faces, {n_unresolved} unresolved), "
          f"{n_kept_decks} kept from the previous run", flush=True)
    print(f"Card lists: boxes: {len(written_boxes)} files written ({n_kinds} kinds, "
          f"{n_cards} cards, {n_entries} entries, {n_left_out} unresolved), "
          f"{n_kept_boxes} kept from the previous run", flush=True)
    return {"decks": keep_decks, "boxes": keep_boxes}


def prune_card_files(root: Path, keep: dict) -> list:
    """Delete the stale card files: in cards/decks and cards/boxes, every
    file named like a card file whose stem is not in keep[<directory>] (a
    deck no longer in decks.json or without a decklist, a set no longer
    tracked). A directory whose keep is None is left alone. Nothing else is
    ever deleted. Returns the paths removed."""
    removed = []
    for sub, stems in keep.items():
        folder = root / "cards" / sub
        if stems is None or sub not in ("decks", "boxes") or not folder.is_dir():
            continue
        for f in sorted(folder.iterdir()):
            if CARD_FILE_RE.match(f.name) and f.stem not in stems \
                    and f.is_file() and not f.is_symlink():
                try:
                    f.unlink()
                except OSError as e:
                    print(f"  cards: could not delete {f}: {e}", flush=True)
                    continue
                removed.append(f"cards/{sub}/{f.name}")
    if removed:
        print(f"Card lists: deleted {len(removed)} stale files: {', '.join(removed)}", flush=True)
    return removed


# -------------------------------------------------------------------------
# Main
# -------------------------------------------------------------------------

def _write_atomic(path: Path, text: str) -> None:
    """Write via a .tmp file and rename, so a crash never leaves half a file."""
    tmp = path.parent / (path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _parse_utc(s) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(s))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def carry_forward(results: dict, previous: dict, keys: list, prev_updated_at,
                  now: datetime | None = None) -> list:
    """Fill keys missing from `results` (crack entries by deck id, box rows by
    set) from the previous prices.json, when this run's phase was cut short
    or failed. Each carried value gets carried_from, the time of the run that
    fetched it, and is dropped once that is over CARRY_MAX_DAYS old, so a
    phase that keeps failing still shows up in the CI coverage gate."""
    now = now or datetime.now(timezone.utc)
    carried = []
    for key in keys:
        if key in results or not isinstance(previous, dict) or key not in previous:
            continue
        val = previous[key]
        first = val[0] if isinstance(val, list) and val else val
        if not isinstance(first, dict):
            continue
        src = first.get("carried_from") or prev_updated_at
        fetched = _parse_utc(src) if src else None
        if fetched is None or now - fetched > timedelta(days=CARRY_MAX_DAYS):
            continue
        if isinstance(val, list):
            results[key] = [dict(r, carried_from=src) for r in val if isinstance(r, dict)]
        else:
            results[key] = dict(val, carried_from=src)
        carried.append(key)
    return carried


TCGCSV_LAST_UPDATED_URL = "https://tcgcsv.com/last-updated.txt"
MTGJSON_META_URL = f"{MTGJSON_BASE}/Meta.json"


def parse_tcgcsv_updated(text) -> str | None:
    """TCGCSV's last-updated.txt ('2026-10-07T20:06:09+0000') as an ISO UTC
    timestamp with offset ('2026-10-07T20:06:09+00:00'), or None."""
    raw = str(text or "").strip()
    for parse in (lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z"),
                  datetime.fromisoformat):
        try:
            dt = parse(raw)
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    return None


def fetch_upstream_dates(session: requests.Session) -> dict:
    """{"tcgcsv": ISO publish time of the TCGCSV snapshot, "mtgjson": MTGJSON
    build date (Meta.json meta.date)}, read once at the start of a run. A feed
    that cannot be read, or answers in an unexpected shape, gives None."""
    out: dict = {"tcgcsv": None, "mtgjson": None}
    try:
        out["tcgcsv"] = parse_tcgcsv_updated(
            _get_body(TCGCSV_LAST_UPDATED_URL, session).decode("utf-8", "replace"))
    except Exception as e:
        print(f"  upstream: could not read {TCGCSV_LAST_UPDATED_URL}: {e}", flush=True)
    try:
        meta = fetch_json(MTGJSON_META_URL, session)
        d = ((meta or {}).get("meta") or {}).get("date") if isinstance(meta, dict) else None
        out["mtgjson"] = d if isinstance(d, str) and _ISO_DATE.match(d) else None
    except Exception as e:
        print(f"  upstream: could not read {MTGJSON_META_URL}: {e}", flush=True)
    print(f"  upstream: TCGCSV {out['tcgcsv']}, MTGJSON {out['mtgjson']}", flush=True)
    return out


def merge_index_decks(card_index: dict, prev_cards: dict, deck_ids: list) -> None:
    """Add to `card_index`, in place, the cards the previous cards_index.json
    listed for `deck_ids` (decks whose crack values were carried forward),
    so the index still lists every deck whose chase cards the page shows."""
    for did in deck_ids:
        for key, e in prev_cards.items():
            if not isinstance(e, dict) or did not in (e.get("decks") or []):
                continue
            entry = card_index.setdefault(key, {"name": e.get("name") or key, "decks": []})
            if did not in entry["decks"]:
                entry["decks"].append(did)


def fetch_ck_phase(decks: list) -> tuple[dict, dict]:
    """Phase 2: (the indexed CK sealed pricelist, a CK record per deck). When
    the pricelist cannot be read, every deck gets status 'unavailable'."""
    ck_sealed = {}
    ck_results = {}
    try:
        if budget_left() <= 0:
            raise TimeoutError("run time budget spent")
        ck_session = make_session(TCGCSV_UA)
        ck_sealed = fetch_ck_sealed(ck_session)
        # No deck SKUs means the pricelist failed to load (fetch_ck_sealed
        # returns {} then), not that every deck sold out: leave ck_results
        # empty so each deck is 'unavailable' below, which history treats as
        # unknown instead of removing every Card Kingdom price.
        if ck_sealed.get("decks"):
            ck_results = match_ck_decks(decks, ck_sealed["decks"])
        else:
            print("  CK: no deck SKUs loaded; Card Kingdom marked unavailable", flush=True)
    except Exception as e:
        print(f"Card Kingdom phase failed (non-fatal): {e}", flush=True)
    if not ck_results:
        # Keep a per-deck record (search link) so the frontend stays happy.
        ck_results = {
            deck["id"]: {
                "price": None,
                "url": ck_search_url(deck["name"]),
                "status": "unavailable",
            }
            for deck in decks
        }
    return ck_sealed, ck_results


GUNDAM_CATALOG = "gundam.json"
GUNDAM_CARD_FILE_RE = re.compile(r"^gundam-[a-z0-9]+\.json$")


def run_gundam_phase(root: Path, previous: dict, updated_at: str) -> dict:
    """Phase 5, the Gundam Card Game (gundam.py): {"block": prices.json
    "gundam" or None (Gundam off), "keep": card file names to keep in
    cards/gundam or None (delete none), "ids": catalog ids or None
    (unknown)}. Never raises. When the module fails, or its block holds a
    value prices.json cannot carry (allow_nan=False), gundam_fallback leaves
    what a full TCGCSV outage would. It runs after every Magic phase and
    touches no Magic result."""
    try:
        import gundam
        run = gundam.run_phase(sys.modules[__name__], root, previous, updated_at)
        if run["block"] is not None:
            json.dumps(run["block"], allow_nan=False)
        return run
    except Exception as e:
        print(f"::warning::Gundam phase failed (not fatal), the previous Gundam data is kept "
              f"as in a TCGCSV outage: {type(e).__name__}: {e}", flush=True)
        traceback.print_exc()
    try:
        return gundam_fallback(root, previous, updated_at)
    except Exception as e:
        # The last resort, so the Magic run always goes on: no Gundam block
        # this run, no card file deleted, every series kept.
        print(f"::warning::Gundam fallback failed too (not fatal), no Gundam data this run: "
              f"{type(e).__name__}: {e}", flush=True)
        traceback.print_exc()
        return {"block": None, "keep": None, "ids": None}


def gundam_fallback(root: Path, previous: dict, updated_at: str) -> dict:
    """run_gundam_phase's result when gundam.py cannot run (or cannot read
    gundam.json): what a full TCGCSV outage leaves, built here so it works
    without the module. The catalog is read with plain json: a missing
    gundam.json turns Gundam off (no block, every card file goes, ids []);
    an unreadable one falls back to the previous block's ids. Each catalog
    product keeps its previous entry, carried while CARRY_MAX_DAYS allows
    (carry_forward, same TCGplayer product only), else gets an
    "unavailable" entry; each deck with a decklist keeps its previous
    singles value the same way, else has none. A carried value points at
    its card file only while that file is the one an earlier run wrote (not
    one this run started), and every other Gundam card file goes."""
    prev = previous.get("gundam") if isinstance(previous, dict) and isinstance(previous.get("gundam"), dict) else {}
    prev_products = prev.get("products") if isinstance(prev.get("products"), dict) else {}
    prev_crack = prev.get("crack") if isinstance(prev.get("crack"), dict) else {}
    prev_at = previous.get("updated_at") if isinstance(previous, dict) else None
    path = Path(root) / GUNDAM_CATALOG
    if not path.exists():
        print(f"Gundam: no {GUNDAM_CATALOG}, Gundam is off: its data and card files go", flush=True)
        return {"block": None, "keep": set(), "ids": []}
    try:
        cat = [p for p in json.loads(path.read_text(encoding="utf-8"))["products"] if isinstance(p, dict)]
        url = {p["id"]: f"https://www.tcgplayer.com/product/{int(p['tcgplayer']['productId'])}"
               for p in cat if isinstance(p.get("id"), str) and isinstance(p.get("tcgplayer"), dict)
               and isinstance(p["tcgplayer"].get("productId"), int)}
        ids = [p["id"] for p in cat if p.get("id") in url]
        decks = [p["id"] for p in cat if p.get("id") in url and isinstance(p.get("decklist"), dict)
                 and p["decklist"].get("cards")]
        if not ids:
            raise ValueError("no product in the catalog shape")
    except Exception as e:
        print(f"::warning::Gundam: {GUNDAM_CATALOG} cannot be read ({type(e).__name__}: {e}); the previous "
              f"block's products are kept", flush=True)
        url = {k: v.get("url") for k, v in prev_products.items() if isinstance(v, dict)}
        ids = list(prev_products) or None
        decks = list(prev_crack)
    products: dict = {}
    same = {k: v for k, v in prev_products.items() if isinstance(v, dict) and v.get("url") == url.get(k)}
    carry_forward(products, same, ids or [], prev_at)
    block = {"products": {}, "crack": {}}
    for k in ids or []:
        if k in products:
            block["products"][k] = products[k]
        elif isinstance(url.get(k), str):
            block["products"][k] = {"price": None, "price_low": None, "price_market": None,
                                    "price_source": None, "url": url[k], "status": "unavailable"}
    crack: dict = {}
    carry_forward(crack, prev_crack, decks, prev_at)
    keep = set()
    for did in decks:
        entry = crack.get(did)
        if entry is None:
            continue
        rel = f"cards/gundam/{did}.json"
        try:
            written = json.loads((Path(root) / rel).read_text(encoding="utf-8")).get("updated_at")
        except (OSError, ValueError, AttributeError):
            written = None
        if entry.get("cards_file") == rel and written and written != updated_at:
            keep.add(f"{did}.json")
        else:
            entry.pop("cards_file", None)
        block["crack"][did] = entry
    print(f"Gundam: {sum(1 for e in block['products'].values() if e.get('carried_from'))} of "
          f"{len(block['products'])} products and {len(block['crack'])} singles values carried", flush=True)
    return {"block": block, "keep": keep, "ids": ids}


def prune_gundam_files(root: Path, keep) -> list:
    """Delete the Gundam card files prices.json no longer points at: in
    cards/gundam, every file named like one (gundam-<code>.json) that is not
    in `keep`, once prices.json is written. `keep` None deletes nothing.
    Built here so it works without gundam.py. Never raises; returns the
    paths removed."""
    removed: list = []
    if keep is None:
        return removed
    try:
        folder = Path(root) / "cards" / "gundam"
        for f in sorted(folder.iterdir()) if folder.is_dir() else ():
            if GUNDAM_CARD_FILE_RE.match(f.name) and f.name not in keep and f.is_file() and not f.is_symlink():
                try:
                    f.unlink()
                except OSError as e:
                    print(f"  gundam: could not delete {f}: {e}", flush=True)
                    continue
                removed.append(f"cards/gundam/{f.name}")
    except Exception as e:
        print(f"::warning::Gundam card file cleanup stopped (not fatal): {type(e).__name__}: {e}", flush=True)
    if removed:
        print(f"Gundam: deleted {len(removed)} card files nothing points at: {', '.join(removed)}", flush=True)
    return removed


def update_long_history(path: Path, prices: dict, decks: list, run_date: str,
                        previous: dict | None = None, gundam_ids=None) -> int:
    """Add this run's weekly points to history_long.json (history_long.py:
    update_weekly, then save when the doc changed). Never raises: a missing
    module or any error is logged and the run goes on. Returns the points
    added. `gundam_ids` (the Gundam catalog ids, None when unknown) lets
    update_weekly drop the series of Gundam products no longer tracked.

    The doc can change without a new point: update_weekly also moves the
    series of renamed decks and drops untracked ones, and on a day without
    a weekly point that change must still be written, or test_history_long
    refuses every commit until the next point day (up to 6 days).

    A file that exists but cannot be read is left as it is, with a warning:
    starting a fresh doc would replace years of weekly points with one, the
    case load_history guards prices_history.json against. A series whose
    TCGplayer product changed since `previous` (the last prices.json) is
    warned about: the file has no product ids, so its points would mix two
    products until the backfill is run again."""
    try:
        import history_long
        doc = history_long.load(path)
        why = doc.get(history_long.UNREADABLE)
        # Compared after the update; a missing file stays missing until
        # the first point is added, as before.
        old_text = path.read_text(encoding="utf-8") if path.exists() and not why else None
        if why:
            print(f"::warning::Long history: {path.name} cannot be read ({why}); left as it "
                  f"is, no points added. Restore it from git.", flush=True)
            return 0
        try:
            before = history_long.product_ids(previous or {}, decks)
            now = history_long.product_ids(prices, decks)
            for key in sorted(k for k in now if k in before and before[k] != now[k]
                              and k in doc["series"]):
                print(f"::warning::Long history: {key} now follows TCGplayer product "
                      f"{now[key]} instead of {before[key]}; rerun history_long.py "
                      f"backfill so its weekly points do not mix the two", flush=True)
        except Exception as e:
            print(f"  Long history: product check skipped: {e}", flush=True)
        added = history_long.update_weekly(doc, prices, decks, run_date,
                                           box_sets=set(box_sets(decks)), gundam_ids=gundam_ids)
        changed = old_text is not None and history_long.dump(doc) != old_text
        if added or changed:
            history_long.save(path, doc)
        note = " (no new point; series moved, dropped or cleaned, so saved)" if changed and not added else ""
        print(f"Long history: {added} weekly points added{note}", flush=True)
        return added
    except Exception as e:
        print(f"Long history skipped (not fatal): {type(e).__name__}: {e}", flush=True)
        return 0


def main() -> None:
    start_run_clock()
    reset_card_run()
    decks_path = Path(__file__).parent / "decks.json"
    out_path = Path(__file__).parent / "prices.json"
    history_path = Path(__file__).parent / "prices_history.json"
    decks = json.loads(decks_path.read_text())
    print(f"Loaded {len(decks)} decks\n", flush=True)
    # Fail before any fetching if the history cannot be read (load_history
    # exits non zero); a fresh history would silently erase 90 days of data.
    load_history(history_path)
    previous: dict = {}
    if out_path.exists():
        try:
            previous = loads_finite(out_path.read_text())
        except (json.JSONDecodeError, OSError):
            previous = {}
    if not isinstance(previous, dict):
        previous = {}

    upstream = fetch_upstream_dates(make_session(TCGCSV_UA))

    print("\n=== Phase 1: TCGCSV → TCGPlayer ===", flush=True)
    tcgcsv_shared: dict = {}
    tcg_results, bundles = fetch_all_tcgcsv(decks, tcgcsv_shared)

    print("\n=== Phase 2: Card Kingdom (free sealed pricelist API) ===", flush=True)
    ck_sealed, ck_results = fetch_ck_phase(decks)

    price_bundles(bundles, tcg_results, ck_results)

    print("\n=== Phase 3: Crack value (MTGJSON dual-vendor, NM) ===", flush=True)
    crack_results = {}
    crack_guard = PhaseGuard("crack")
    try:
        crack_results = fetch_crack_values(decks, make_session(TCGCSV_UA), crack_guard)
    except Exception as e:
        print(f"Crack value phase failed (non-fatal): {e}", flush=True)
        traceback.print_exc()
        crack_guard.trip(f"failed: {e}")

    print("\n=== Phase 4: Sealed box prices (per set) ===", flush=True)
    box_results = {}
    box_guard = PhaseGuard("boxes")
    try:
        if not box_guard.ok():
            raise TimeoutError("run time budget spent")
        box_session = make_session(TCGCSV_UA)
        # Phase 1's groups list and fetched groups, so no group is downloaded twice.
        box_groups = tcgcsv_shared.get("groups") or load_magic_groups(box_session)
        box_results = fetch_box_prices(decks, box_session, box_groups,
                                       ck_boxes=ck_sealed.get("boxes"), guard=box_guard,
                                       group_cache=tcgcsv_shared.get("group_cache"))
    except Exception as e:
        print(f"Box price phase failed (non-fatal): {e}", flush=True)
        traceback.print_exc()
        box_guard.trip(f"failed: {e}")

    # A phase cut short keeps yesterday's values for what it did not reach,
    # so a slow optional source does not block today's TCG and CK prices.
    crack_carried: list = []
    if crack_guard.cut_short:
        got = carry_forward(crack_results, previous.get("crack"),
                            [d["id"] for d in decks], previous.get("updated_at"))
        print(f"Crack: carried {len(got)} decks from the previous run ({crack_guard.cut_short})", flush=True)
    else:
        # A phase that ran to the end can still miss a deck whose decklist
        # failed to download: keep its previous values (marked carried_from)
        # rather than drop its singles line from the page.
        crack_carried = carry_forward(crack_results, previous.get("crack"),
                                      getattr(fetch_crack_values, "failed_ids", []),
                                      previous.get("updated_at"))
        if crack_carried:
            print(f"Crack: carried {', '.join(crack_carried)} from the previous run "
                  f"(decklist fetch failed)", flush=True)
    # Box rows: a phase cut short keeps every set it did not reach; one that
    # ran to the end keeps the sets whose group failed to download.
    box_carry = box_sets(decks) if box_guard.cut_short \
        else getattr(fetch_box_prices, "failed_sets", [])
    got = carry_forward(box_results, previous.get("boxes"), box_carry,
                        previous.get("updated_at")) if box_carry else []
    groups_seen = tcgcsv_shared.get("groups") or []
    for set_name in got:
        for r in box_results[set_name]:
            # A carried EV without ev_coverage predates the bulk threshold
            # and the real pack counts, and can overstate a box several
            # times: drop it.
            if "ev_coverage" not in r:
                r.pop("ev", None)
            # Rows written before set_release existed get it now, so the
            # page can still order the set.
            if not r.get("set_release"):
                r["set_release"] = set_release_date(
                    set_name, find_main_set_group(groups_seen, set_name))
    if got:
        why = box_guard.cut_short or "group fetch failed"
        print(f"Boxes: carried {', '.join(got)} from the previous run ({why})", flush=True)

    # --- Coverage gate: never let a degraded run clobber good data ----------
    tcg_hits = sum(1 for v in tcg_results.values() if v.get("price") is not None)
    min_hits = min_tcg_hits(len(decks))
    healthy = tcg_hits >= min_hits
    if not healthy and out_path.exists():
        raise SystemExit(
            f"Refusing to overwrite prices.json: only {tcg_hits} TCG hits "
            f"(min {min_hits} of {len(decks)} decks), likely a degraded scrape.")

    # The spread of box values around each EV (simulated boxes), before the
    # card lists so the box files carry it too. Optional: an error only logs.
    if healthy:
        try:
            add_box_spreads(box_results, getattr(fetch_box_prices, "card_plans", {}),
                            getattr(_get_allprices, "_data", None) or {})
        except Exception as e:
            # A warning, so a whole failed step shows in the run summary
            # (the budget skip inside add_box_spreads is expected and is not).
            print(f"::warning::Box spread failed (not fatal), box types simulated before the "
                  f"error keep theirs: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()

    # Card lists (cards/decks, cards/boxes), written before prices.json so
    # its pointers never name a file that is not there yet. Their updated_at
    # is the one of prices.json.
    updated_at = datetime.now(timezone.utc).isoformat()
    keep_cards = None
    try:
        keep_cards = update_card_files(out_path.parent, decks, crack_results, box_results,
                                       previous, updated_at, healthy,
                                       bool(crack_guard.cut_short), bool(box_guard.cut_short))
    except Exception as e:
        print(f"Card lists failed (not fatal): {e}", flush=True)
        traceback.print_exc()
        # Keep only the pointers to files an earlier run wrote.
        point_at_card_files(out_path.parent, crack_results, box_results, previous,
                            {}, set(box_results))

    # Phase 5, the Gundam Card Game (gundam.py): after every Magic fetch and
    # card list, so its requests never take run time from them. It writes
    # its own card files (cards/gundam) and never touches a Magic result; on
    # any failure the previous Gundam data stays.
    print("\n=== Phase 5: Gundam Card Game (TCGCSV category 86) ===", flush=True)
    gundam_run = run_gundam_phase(out_path.parent, previous, updated_at)

    output = {
        "updated_at": updated_at,
        "deck_count": len(decks),
        "vendors": {
            "cardkingdom": ck_results,
            "tcgplayer": tcg_results,
        },
        "bundles": bundles,
        "crack": crack_results,
        "boxes": box_results,
        # How boxes[][].ev is computed, so a reader knows what it counts.
        "box_ev_basis": {
            "prices": "tcgplayer_retail",
            "bulk_threshold": BOX_EV_BULK_THRESHOLD,
            "bulk_value": 0,
            "min_coverage": BOX_EV_MIN_COVERAGE,
            "box_toppers": False,
        },
        # When each upstream feed this run read was published, so the CI
        # freshness gate checks the snapshot actually used.
        "upstream": upstream,
    }
    # Last, so every Magic key keeps its place in the file.
    if gundam_run["block"] is not None:
        output["gundam"] = gundam_run["block"]
    n_links = enforce_vendor_hosts(output, decks)
    if n_links:
        print(f"Links: replaced {n_links} off site vendor links with search links", flush=True)
    # Atomic write: never leave a half-written prices.json on crash/disk-full.
    # allow_nan=False: a browser cannot parse NaN or Infinity, so a value
    # that slipped past the upstream checks fails the run instead.
    _write_atomic(out_path, json.dumps(output, indent=2, allow_nan=False))
    # Stale card files go only now that prices.json no longer points at them.
    if keep_cards:
        prune_card_files(out_path.parent, keep_cards)
    prune_gundam_files(out_path.parent, gundam_run["keep"])
    # Card to box index, from the box files prices.json now points at.
    if healthy:
        try:
            write_box_index(out_path.parent, box_results)
        except Exception as e:
            print(f"Box index failed (not fatal): {e}", flush=True)
            traceback.print_exc()

    # Reverse card->decks index (F2: "cheapest precon containing card X").
    # Kept in its own file so prices.json stays lean. Only emitted on a healthy
    # run, and never shrink a good index to a much smaller one (partial crack).
    # A crack phase that was cut short saw only some decks: keep the old index.
    # The size check counts only old index cards that list a deck still in
    # decks.json, so removing decks from the catalog never blocks the index.
    card_index = getattr(fetch_crack_values, "card_index", None)
    if card_index and healthy and not crack_guard.cut_short:
        idx_path = Path(__file__).parent / "cards_index.json"
        prev_cards: dict = {}
        if idx_path.exists():
            try:
                prev_cards = json.loads(idx_path.read_text()).get("cards", {})
            except (json.JSONDecodeError, OSError, AttributeError):
                prev_cards = {}
        if not isinstance(prev_cards, dict):
            prev_cards = {}
        merge_index_decks(card_index, prev_cards, crack_carried)
        live_ids = {d["id"] for d in decks}
        prev_n = sum(1 for e in prev_cards.values()
                     if isinstance(e, dict) and live_ids & set(e.get("decks") or []))
        if len(card_index) >= prev_n * 0.5:
            _write_atomic(idx_path, json.dumps({
                "updated_at": output["updated_at"],
                "cards": card_index,
            }, separators=(",", ":"), allow_nan=False))
            print(f"Cards idx: {len(card_index)} unique cards across decks", flush=True)
        else:
            print(f"Skipping cards_index: {len(card_index)} < half of existing {prev_n}", flush=True)

    # History is part of the same process: only record on a healthy run so a
    # partial scrape can't permanently pollute the rolling series.
    if healthy:
        update_history(decks, tcg_results, box_results, ck_results, history_path,
                       previous=previous, gundam_run=gundam_run)
    else:
        print("Skipping history update (degraded run).", flush=True)

    # Long history, one TCGplayer Market point a week (history_long.py).
    # Optional: a missing module or any error only logs.
    if healthy:
        update_long_history(Path(__file__).parent / "history_long.json", output, decks,
                            output["updated_at"][:10], previous, gundam_run["ids"])

    ck_hits = sum(1 for v in ck_results.values() if v.get("price") is not None)
    rejected = sum(1 for v in tcg_results.values() if v.get("status") == "tcgcsv-likely-single")

    print(f"\nWrote {out_path}")
    print(f"TCGPlayer: {tcg_hits}/{len(decks)} hits  (rejected {rejected} as likely singles)")
    print(f"CK:        {ck_hits}/{len(decks)} hits")
    print(f"Bundles:   {len(bundles)} sets")
    print(f"Crack val: {len(crack_results)} decks priced")
    print(f"Boxes:     {len(box_results)} sets with sealed boxes")
    print(f"Outliers:  {len(_PRICE_OUTLIERS)} TCGplayer prices left out "
          f"(over {OUTLIER_RATIO:g} times Card Kingdom's, at least ${OUTLIER_FLOOR:.2f})")
    print(f"CK offers: {len(_CK_STALE_OFFERS)} stale sealed offers left out")
    if gundam_run["block"] is not None:
        try:
            g = gundam_run["block"]
            print(f"Gundam:    {sum(1 for e in g['products'].values() if e.get('price') is not None)}"
                  f"/{len(g['products'])} products priced, {len(g['crack'])} decklists valued")
        except Exception as e:
            print(f"Gundam:    summary skipped ({type(e).__name__}: {e})")


# Box history entries written before rows recorded their booster kind carry
# no "kind". This table, read off the git history of prices.json, says which
# kind each 'play' series priced on which dates: (first date of the next
# period or None, kind). Sets not listed priced Play Booster boxes throughout.
# On 2026-06-24 eight sets switched from a Set Booster to a Draft Booster
# box under the same key, which drew fake 20% to 44% drops on their charts.
_SET_THEN_DRAFT = (("2026-06-24", "set"), (None, "draft"))
LEGACY_PLAY_BOX_KINDS = {
    "Adventures in the Forgotten Realms": _SET_THEN_DRAFT,
    "Innistrad: Crimson Vow": _SET_THEN_DRAFT,
    "Innistrad: Midnight Hunt": _SET_THEN_DRAFT,
    "Kamigawa: Neon Dynasty": _SET_THEN_DRAFT,
    "March of the Machine": _SET_THEN_DRAFT,
    "Phyrexia: All Will Be One": _SET_THEN_DRAFT,
    "Streets of New Capenna": _SET_THEN_DRAFT,
    "The Brothers' War": _SET_THEN_DRAFT,
    "Strixhaven: School of Mages (Commander 2021)": ((None, "set"),),
    "The Lost Caverns of Ixalan": ((None, "draft"),),
    "Wilds of Eldraine": ((None, "draft"),),
    "Commander Legends: Battle for Baldur's Gate": ((None, "draft"),),
    "Commander Masters": ((None, "draft"),),
    "Dominaria United": ((None, "draft"),),
    "The Lord of the Rings: Tales of Middle-earth": ((None, "draft"),),
}


def box_key_parts(key: str) -> tuple:
    """(set, type, archived kind or None) of a box history key: the live key
    '<set>::<type>' or the archive key '<set>::<type>@<kind>'. Both belong to
    <set>, for pruning and the window's carry in alike."""
    set_name, _, rest = key.partition("::")
    box_type, at, kind = rest.partition("@")
    return set_name, box_type, (kind if at else None)


def _legacy_box_kind(key: str, date: str) -> str:
    """Kind of a box history entry recorded before kinds were stored."""
    set_name, box_type, _ = box_key_parts(key)
    if box_type != "play":
        return box_type
    for until, kind in LEGACY_PLAY_BOX_KINDS.get(set_name, ((None, "play"),)):
        if until is None or date < until:
            return kind
    return "play"


def _merge_box_series(a: list, b: list) -> list:
    """Union of two box series by date (b wins on a shared date), sorted."""
    by_date = {e["date"]: e for e in a}
    by_date.update({e["date"]: e for e in b})
    return [by_date[d] for d in sorted(by_date)]


def normalize_box_history(boxes_history: dict) -> dict:
    """Make every box series describe one product. Idempotent.

    Entries without a "kind" get one from LEGACY_PLAY_BOX_KINDS. The live key
    '<set>::<type>' (the one the page charts) keeps only entries of its latest
    kind; entries of any other kind move to '<set>::<type>@<kind>', where they
    wait in case that kind is priced again. Nothing is deleted."""
    for key in [k for k in boxes_history if box_key_parts(k)[2] is None]:
        series = boxes_history.get(key)
        if not isinstance(series, list) or not series:
            continue
        for e in series:
            if isinstance(e, dict) and "kind" not in e and "date" in e:
                e["kind"] = _legacy_box_kind(key, e["date"])
        current = series[-1].get("kind")
        boxes_history[key] = [e for e in series if e.get("kind") == current]
        for kind in {e.get("kind") for e in series} - {current}:
            moved = [e for e in series if e.get("kind") == kind]
            arch = f"{key}@{kind}"
            boxes_history[arch] = _merge_box_series(boxes_history.get(arch, []), moved)
    return boxes_history


def _box_series_for_kind(boxes_history: dict, key: str, kind: str) -> list:
    """The live series for `key`, switched to `kind` if the row changed kind:
    the old kind's entries are archived and any archived entries of the new
    kind are restored, so the chart never joins two products."""
    series = boxes_history.get(key, [])
    current = series[-1].get("kind") if series else None
    if series and current != kind:
        arch = f"{key}@{current}"
        boxes_history[arch] = _merge_box_series(boxes_history.get(arch, []), series)
        series = boxes_history.pop(f"{key}@{kind}", [])
    return series


# ---- Deck history: loading, one off migrations, recording, trimming ----

HISTORY_VENDORS = ("tcg", "ck")
# A recorded price under this fraction of the same series' median is taken
# to be a wrong product match (see purge_bad_points).
HISTORY_OUTLIER_RATIO = 0.4

# Card Kingdom keeps a retail price on sold out SKUs, and until 2026-10 the
# history recorded it as if it could be bought, which drew flat 'best' lines
# at prices nobody could pay. Read off the git history of main's prices.json:
# per deck, inclusive MMDD ranges in 2026 of the UTC days whose last run had
# a CK price with qty 0 (a day with no run keeps the day before's state).
# Runs recorded CK stock from CK_SOLD_OUT_FROM on, so every day from then to
# CK_SOLD_OUT_THROUGH not in a deck's ranges had it in stock. A one off
# migration (backfill_ck_sold_out) rebuilds each listed deck's series on
# those days from the prices in force, without 'ck' on sold out days.
#
# The table was first read up to the run of 2026-10-08 05:06 UTC and applied
# as migration ck_sold_out_2026_10. The scraper before this change kept
# writing sold out prices on main until it was replaced, so the table was
# read again up to the run of 2026-10-30 18:31 UTC (5f5bb2c), which also
# corrects 2026-10-08 (that day's last run had tramplesaurus-rex and
# wretched-ranks in stock). A history that already has ck_sold_out_2026_10
# gets ck_sold_out_2026_10b: the same rebuild from 2026-10-08 on, after
# CK_10B_IN_STOCK puts back the in stock prices the first one removed. The
# migration also reads the stock in the previous run's
# prices.json for that run's date, and warns about any later date it cannot
# check (if the old scraper runs on main again before this change replaces
# it, regenerate the table up to that run and give the migration a new
# name). The table can go once its dates have aged out of the window (after
# 2027-01-28).
CK_SOLD_OUT_FROM = "2026-06-20"
CK_SOLD_OUT_THROUGH = "2026-10-30"
CK_SOLD_OUT_2026 = {
    "abzan-armor": "0713-0721 0724-0803 0806 0809-0821 0824-0825 0828-0908 0929-1009 1016",
    "ahoy-mateys": "0622-0625 0708-0710 0712-0726 0729-0731 0810-0827 0831-0916 0920-1011",
    "animated-army": "0620-0722 0801-0820 0822-0830 0902-0908 0910-0915 0919-1009 1012-1018",
    "aura-of-courage": "1022-1023",
    "avengers-assemble": "0621 0623",
    "bedecked-brokers": "1016-1028",
    "blame-game": "0620-0629 0712-0821 0823-0904 0906-0911 0913-1018 1030",
    "blast-from-the-past": "0620-0629 0712-0713 0727-0824 0925-1008 1016-1018",
    "blood-rites": "0620-0625 0723-0812 0824-0916 0925-1011 1016-1018 1020-1025",
    "cabaretti-cacophony": "0804-0810",
    "call-for-backup": "0620-0622 0708-0723 0730-0813 0823-0908 0910-1004 1009-1030",
    "calling-all-angels": "1018-1023 1026-1030",
    "chaos-incarnate": "0909-0913 0924-1004",
    "corrupting-influence": "0629-0630 0730-0813",
    "coven-counters": "0912-0920 1001-1005 1010-1011 1022-1030",
    "creative-energy": "0709-0710 0718-0721 0729-0731 0819-0824",
    "dance-of-the-elements": "1001-1018",
    "deadly-disguise": "0627-0629 0730-0810 0812-0826 0831-0908 0914-1030",
    "death-toll": "0723-0731 0908 0925-1001 1004-1011 1014 1016-1018",
    "deep-clue-sea": "0620-0702 0704-0731 0804-0810 0906-0908 0916-0923 0925-1030",
    "desert-bloom": "0804-0820 0831-0908 1023-1030",
    "doom-prevails": "0621 0623 0625-0626 0628",
    "dungeons-of-death": "0806-0810 0818-0901 1026-1028",
    "eldrazi-incursion": "0620-0623 0625-0706 0708-0723 0727-0731",
    "elven-council": "0620-0623 0730-0806 0809-0908 0919-0920 0925 1016-1022 1027-1028",
    "endless-punishment": "0620-0720 0722-0723 0824-0826 0831-0903 0910 0912-0916 0924-1004",
    "enduring-enchantments": "0722-0804 0808-0817 0822-0920 0922-1015",
    "exit-from-exile": "1024-1025 1030",
    "explorers-of-the-deep": "0625 0703-0710 0712-0812 0814-0916 0918-1009 1011 1016-1018 1020-1022 1024-1025 1029-1030",
    "family-matters": "0620-0707 1001-1009 1011-1018 1029",
    "food-and-fellowship": "0620-0622 0709-0710 0718-0723 0725-0810 0812-0825 0913 1013-1018 1024-1025",
    "grand-larceny": "0620-0623 0625-0626 0702 0704-0713 0817-0909",
    "grave-danger": "0912-1004",
    "graveyard-overdrive": "0620-0629 0702-0723 0727 0729-0731 0804-0830 0917-0923 0925-1009 1011",
    "growing-threat": "0620-0622 0706-0723 0725-0812",
    "hail-caesar": "0620-0623 0625-0630 0702-0723 0725-0804 0806-0904 0906-0914",
    "jeskai-striker": "0910 0925-1011",
    "jump-scare": "0621-0622 0706-0723 0829-0908 0912-0916 0929-1001 1005-1011",
    "legends-legacy": "0623-0702 0709-0713 0904-0911 0916-0925 0930-1001 1003-1008 1021-1030",
    "mardu-surge": "0724-0727 0729-0821 0823-0831 0904-0908 0914-0916 0925-1011 1014-1016 1021 1029-1030",
    "masters-of-evil": "0620-0629 0701-0713 0719-0723 0726-0824",
    "miracle-worker": "0629 0705-0713 0716-0731 0804-0817 0906-0920 1006-1011 1021",
    "mishras-burnished-banner": "0620-0804 0816-0817 0916-0925",
    "most-wanted": "0704-0715 0814-0908 0917-0921 0930-1029",
    "mutant-menace": "0625-0629 0707-0714 0716-0723 0726-0803 0807-0817 0822-0902",
    "necron-dynasties": "1006-1009 1013-1015 1029-1030",
    "painbow": "0730-0810",
    "paradox-power": "0620-0622 0704-0713 0724-0731 0813-0824",
    "peace-offering-blb": "0620-0629 0701-0714 0716-0720 0810-0813 0816-0817 0820-0907 0909-0928 1001-1009 1011-1018",
    "planeswalker-party": "0620-0629 0714-0817 0826-0827 0901-0907 0909-0920 0929-1025",
    "quick-draw": "1028-1029",
    "reign-of-dragons": "1023 1026-1030",
    "revenant-recon": "0625-0629 0730-0826 0831-0910 0916-1018",
    "riders-of-rohan": "0620-0623 0704-0714 0727-0803 0808-0824 1024-1025",
    "science": "0729-0804 0808-0810 0813-0904",
    "scrappy-survivors": "0620-0623 0625-0629 0701-0708 0710 0712-0723 0725-0904",
    "silverquill-influence": "0916-0920",
    "squirreled-away": "0620-0629 0701-0722 0730-0812 0815-0824 0827-0830 0901-0915 0925-0928 0930-1009 1011 1015-1018 1020-1021",
    "sultai-arisen": "0620-0705 0707-0908 0930-1009 1011 1014-1016",
    "temur-roar": "0620-0713 0715-0723 0725-0804 0806-0908 0911-0916 0918-0928 0930-1009 1011-1016 1019 1029",
    "the-hosts-of-mordor": "0620-0623 0629-0723 0725-0825 0904-0907 0909-0913 0920-0921 0926-0927 0930-1005 1007-1009 1012-1022",
    "timey-wimey": "0620-0622 0628-0629 0706-0714 0718-0731 0802-0824 0902 0904-0907 0917-0923 1001-1008 1010-1011 1013-1018",
    "tinker-time": "0620-0622 0624-0710 0717-0720 0822-0824 0827-0910 0921-1004 1011-1030",
    "token-triumph": "0906-0908 0917-0920 0924-1004",
    "tramplesaurus-rex": "1007 1019-1023 1025-1030",
    "tricky-terrain": "0620-0629 0713-0723 0730-0731 0825-0830 0910-0911 0913 0917-0923 1001-1004 1006-1009 1011 1013-1025 1028-1029",
    "turtle-power": "0720-0727",
    "undead-unleashed": "1019-1022 1027-1028",
    "urzas-iron-alliance": "0620-0626 0712 0714-0716 0720-0804 0912-0925",
    "veloci-ramp-tor": "0620-0625 0702-0716 0718-0719 0721-0803 0805-0812 0815-0827 0831-0916 0923-1009 1011 1014-1018",
    "virtue-and-valor": "0620-0629 0702-0710 0712-0713 0718-0722 0727-0819 0824 0826-0913 0915-1012 1015-1019",
    "witherbloom-pestilence": "0904-0914 0919-0920 0926-1001 1004-1005 1009-1015 1021",
    "wretched-ranks": "1007 1021-1023 1027-1030",
}
# First day ck_sold_out_2026_10b rebuilds: the last day of the first table.
CK_SOLD_OUT_10B_FROM = "2026-10-08"
# In stock Card Kingdom prices that ck_sold_out_2026_10 left out: deck ->
# {day: CK price in force on main that day}. The first table wrongly had
# tramplesaurus-rex and wretched-ranks sold out on 2026-10-08, and for the
# other decks a sold out range ended on 2026-10-08, so the entry without
# 'ck' stayed in force on the in stock days after it until the next change.
# Read off main's prices_history.json at the merge (5950000).
CK_10B_IN_STOCK = {
    "blast-from-the-past": {"2026-10-09": 64.99},
    "enduring-enchantments": {"2026-10-16": 219.99, "2026-10-17": 219.99, "2026-10-18": 219.99},
    "graveyard-overdrive": {"2026-10-10": 74.99},
    "legends-legacy": {"2026-10-09": 179.99, "2026-10-10": 179.99},
    "timey-wimey": {"2026-10-09": 139.99},
    "tramplesaurus-rex": {"2026-10-08": 59.99},
    "wretched-ranks": {"2026-10-08": 39.99},
}

# Prices recorded from a product that a later matching fix rejected: deck id
# -> {vendor: first date its values are trusted}. peace-offering-woe's Card
# Kingdom price came from the Bloomburrow deck of the same name.
KNOWN_BAD_HISTORY = {
    "peace-offering-woe": {"ck": "2026-10-09"},
}


def load_history(path: Path) -> dict:
    """Read prices_history.json, or start empty when it does not exist yet.

    A file that exists but cannot be parsed, or lacks the 'decks' map, ends
    the run with a non zero exit: carrying on would replace 90 days of
    history with one day. NaN and Infinity are read as None (dropped later)."""
    if not path.exists():
        return {"decks": {}, "boxes": {}}
    try:
        data = loads_finite(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        raise SystemExit(
            f"ERROR: {path.name} cannot be read ({e}). Refusing to start a fresh "
            f"history; restore the file from git and run again.")
    if (not isinstance(data, dict) or not isinstance(data.get("decks"), dict)
            or not isinstance(data.get("boxes", {}), dict)):
        raise SystemExit(
            f"ERROR: {path.name} does not have the expected shape (an object with "
            f"a 'decks' map). Refusing to start a fresh history; restore it from git.")
    data.setdefault("boxes", {})
    return data


def _deck_entry(e) -> dict | None:
    """A clean deck history entry: date, the finite positive vendor prices,
    and best = the lowest of them. An entry with no price keys at all is the
    'nothing buyable' marker (see record_deck_entry) and stays {date}. None
    when an entry had prices and none of them is usable."""
    if not isinstance(e, dict) or not _ISO_DATE.match(str(e.get("date", ""))):
        return None
    out = {"date": e["date"]}
    if not any(k in e for k in (*HISTORY_VENDORS, "best")):
        return out
    for k in HISTORY_VENDORS:
        v = _finite(e.get(k))
        if v is not None and v > 0:
            out[k] = round(v, 2)
    vals = [out[k] for k in HISTORY_VENDORS if k in out]
    if not vals:
        return None
    out["best"] = round(min(vals), 2)
    return out


def clean_deck_series(series) -> list:
    """Sort by date, one entry per date (the later one wins), best recomputed,
    and an entry dropped when its prices equal the one before it (history
    only records changes) or when it is a marker opening the series.
    Idempotent."""
    by_date: dict = {}
    for e in series if isinstance(series, list) else []:
        n = _deck_entry(e)
        if n:
            by_date[n["date"]] = n
    out: list = []
    for d in sorted(by_date):
        n = by_date[d]
        if not out and "best" not in n:
            continue  # a marker with nothing before it says nothing
        if out and all(out[-1].get(k) == n.get(k) for k in HISTORY_VENDORS):
            continue
        out.append(n)
    return out


def clean_box_series(series, dedupe: bool = True) -> list:
    """Box counterpart of clean_deck_series: entries {date, price, kind}.
    dedupe=False keeps repeated prices, for entries whose kind is not known
    yet (two kinds can share a price)."""
    by_date: dict = {}
    for e in series if isinstance(series, list) else []:
        if not isinstance(e, dict) or not _ISO_DATE.match(str(e.get("date", ""))):
            continue
        p = _finite(e.get("price"))
        if p is None or p <= 0:
            continue
        n = {"date": e["date"], "price": round(p, 2)}
        if isinstance(e.get("kind"), str):
            n["kind"] = e["kind"]
        by_date[n["date"]] = n
    out: list = []
    for d in sorted(by_date):
        n = by_date[d]
        if dedupe and out and out[-1]["price"] == n["price"] and out[-1].get("kind") == n.get("kind"):
            continue
        out.append(n)
    return out


def former_id_map(decks: list) -> dict:
    """former deck id -> current id, from each deck's optional formerIds. An
    id that is still a live deck is never treated as a former one."""
    current = {d["id"] for d in decks}
    out: dict = {}
    for d in decks:
        for fid in d.get("formerIds") or []:
            if isinstance(fid, str) and fid != d["id"] and fid not in current:
                out.setdefault(fid, d["id"])
    return out


def migrate_history_ids(decks_history: dict, decks: list) -> dict:
    """Move series of renamed decks to their current id (merged by date, the
    current id's entry winning a shared date) and drop series of deck ids
    that are neither current nor former, so renaming or deleting a deck in
    decks.json never leaves history the tests reject. Idempotent. Returns
    the former id map."""
    id_map = former_id_map(decks)
    for fid, did in id_map.items():
        if fid in decks_history:
            old = decks_history.pop(fid)
            decks_history[did] = clean_deck_series(old + decks_history.get(did, []))
            print(f"  history: moved {len(old)} entries from former id {fid} to {did}", flush=True)
    current = {d["id"] for d in decks}
    for did in sorted(k for k in decks_history if k not in current):
        n = len(decks_history.pop(did))
        print(f"  history: dropped {n} entries of {did}, no longer in decks.json", flush=True)
    return id_map


def _in_mmdd_ranges(date: str, spec: str, year: str = "2026") -> bool:
    if not date.startswith(year + "-"):
        return False
    md = date[5:7] + date[8:10]
    for part in spec.split():
        a, _, b = part.partition("-")
        if a <= md <= (b or a):
            return True
    return False


def _iso_days(first: str, last: str) -> list:
    """Every ISO date from `first` to `last`, inclusive."""
    d, end = datetime.fromisoformat(first).date(), datetime.fromisoformat(last).date()
    out = []
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def previous_ck_stock(previous: dict | None, id_map: dict) -> tuple:
    """(date, {deck id: True when sold out, False when in stock}) from the
    prices.json the last run wrote, for decks Card Kingdom priced with a
    stock count. ("", {}) when it has no usable date or CK records."""
    prev = previous if isinstance(previous, dict) else {}
    date = str(prev.get("updated_at") or "")[:10]
    ck = (prev.get("vendors") or {}).get("cardkingdom")
    if not _ISO_DATE.match(date) or not isinstance(ck, dict):
        return "", {}
    stock = {}
    for key, rec in ck.items():
        if not isinstance(rec, dict) or _finite(rec.get("price")) is None:
            continue
        qty = _finite(rec.get("qty"))
        if qty is not None:
            stock[id_map.get(key, key)] = qty <= 0
    return date, stock


def restore_ck_in_stock(decks_history: dict, id_map: dict) -> int:
    """Put back the in stock Card Kingdom prices that ck_sold_out_2026_10
    left out (CK_10B_IN_STOCK), in place: on each listed day whose entry in
    force has no 'ck', a day entry with the prices in force plus that CK
    price. Only for a history that migration already rebuilt. Returns how
    many deck days it restored."""
    n = 0
    for key, by_day in CK_10B_IN_STOCK.items():
        did = id_map.get(key, key)
        for day, price in sorted(by_day.items()):
            series = decks_history.get(did)
            if not series:
                break
            in_force = None
            for e in sorted(series, key=lambda e: e["date"]):
                if e["date"] <= day:
                    in_force = e
            if in_force is None or "ck" in in_force:
                continue
            vals = {k: in_force[k] for k in HISTORY_VENDORS if k in in_force}
            vals["ck"] = price
            decks_history[did] = clean_deck_series(
                [e for e in series if e["date"] != day] + [{"date": day, **vals}])
            n += 1
    return n


def backfill_ck_sold_out(decks_history: dict, id_map: dict,
                         previous: dict | None = None,
                         first: str = CK_SOLD_OUT_FROM) -> tuple:
    """Rebuild the series of decks Card Kingdom had sold out on some known
    day, so that on every day whose stock is known, the prices in force hold
    'ck' only when it could be bought.

    Known days are `first` (CK_SOLD_OUT_FROM unless given) to
    CK_SOLD_OUT_THROUGH (sold out per CK_SOLD_OUT_2026, in stock otherwise),
    plus the previous run's date when
    that run's prices.json gives the deck's stock (it covers the last run of
    the old scraper, which can come after the table). Entries record changes,
    so fixing only entries dated inside a sold out range left the entry in
    force at the start of the range (often dated before it) counting a price
    nobody could pay, and stripped the price from the in stock days after it.
    Instead each known day gets the prices in force on it before the
    migration, minus 'ck' when sold out, and clean_deck_series folds the days
    back into changes. A day with nothing left is a 'nothing buyable' marker.
    Returns (sold out deck days that had a CK price in force, decks rebuilt)."""
    known = _iso_days(max(first, CK_SOLD_OUT_FROM), CK_SOLD_OUT_THROUGH)
    sold_by_deck = {id_map.get(k, k): {d for d in known if _in_mmdd_ranges(d, spec)}
                    for k, spec in CK_SOLD_OUT_2026.items()}
    prev_date, prev_stock = previous_ck_stock(previous, id_map)
    use_prev = bool(prev_date) and prev_date > CK_SOLD_OUT_THROUGH
    removed = rebuilt_decks = 0
    for did, series in list(decks_history.items()):
        sold = set(sold_by_deck.get(did, ()))
        days = list(known)
        if use_prev and did in prev_stock:
            days.append(prev_date)
            if prev_stock[did]:
                sold.add(prev_date)
        if not sold or not series:
            continue
        orig = sorted(series, key=lambda e: e["date"])
        rebuilt = [e for e in orig if e["date"] not in days]
        i, in_force = 0, None
        for day in sorted(days):
            while i < len(orig) and orig[i]["date"] <= day:
                in_force = orig[i]
                i += 1
            if in_force is None:
                continue  # before the series starts
            vals = {k: in_force[k] for k in HISTORY_VENDORS if k in in_force}
            if day in sold and "ck" in vals:
                del vals["ck"]
                removed += 1
            rebuilt.append({"date": day, **vals})
        decks_history[did] = clean_deck_series(rebuilt)
        rebuilt_decks += 1
    return removed, rebuilt_decks


def purge_bad_points(decks_history: dict, boxes_history: dict, id_map: dict) -> list:
    """Remove prices recorded from the wrong product before the matching
    fixes: everything KNOWN_BAD_HISTORY lists, then any deck vendor price or
    box price under HISTORY_OUTLIER_RATIO times its series' median, repeated
    until nothing more falls under (so a second call removes nothing).
    Returns (series key, date, field, value, median or None) per removal."""
    removed = []
    for key, rules in KNOWN_BAD_HISTORY.items():
        for e in decks_history.get(id_map.get(key, key)) or []:
            for vendor, trusted_from in rules.items():
                if vendor in e and e["date"] < trusted_from:
                    removed.append((id_map.get(key, key), e["date"], vendor, e.pop(vendor), None))
    for did, series in decks_history.items():
        while True:
            vals = [e[k] for e in series for k in HISTORY_VENDORS if k in e]
            if len(vals) < 2:
                break
            med = statistics.median(vals)
            hit = False
            for e in series:
                for k in HISTORY_VENDORS:
                    if k in e and e[k] < HISTORY_OUTLIER_RATIO * med:
                        removed.append((did, e["date"], k, e.pop(k), round(med, 2)))
                        hit = True
            if not hit:
                break
    for key, series in boxes_history.items():
        while len(series) >= 2:
            med = statistics.median(e["price"] for e in series)
            low = [e for e in series if e["price"] < HISTORY_OUTLIER_RATIO * med]
            if not low:
                break
            for e in low:
                removed.append((key, e["date"], "price", e["price"], round(med, 2)))
            series[:] = [e for e in series if e not in low]
    return removed


def run_history_migrations(history: dict, decks: list, previous: dict | None = None) -> None:
    """Bring a loaded history up to date in place. Safe to run on every load:
    the cleanup and id steps are idempotent, and each one off correction is
    recorded by name in history['migrations'] and never applied twice.
    `previous` is the prices.json the last run wrote, if any."""
    decks_history = {k: clean_deck_series(v) for k, v in history.get("decks", {}).items()}
    boxes_history = {k: clean_box_series(v, dedupe=False) for k, v in history.get("boxes", {}).items()}
    normalize_box_history(boxes_history)
    boxes_history = {k: clean_box_series(v) for k, v in boxes_history.items()}
    id_map = migrate_history_ids(decks_history, decks)
    # Box series of a set the box phase no longer prices (not in decks.json
    # nor BOX_ONLY_SETS) go the way of deleted decks' series; an archive key
    # '<set>::<type>@<kind>' belongs to <set>.
    tracked_sets = set(box_sets(decks))
    for key in sorted(k for k in boxes_history if box_key_parts(k)[0] not in tracked_sets):
        n = len(boxes_history.pop(key))
        print(f"  history: dropped {n} entries of box {key}, set no longer tracked", flush=True)
    applied = [m for m in history.get("migrations") or [] if isinstance(m, str)]

    # Sold out Card Kingdom prices: a history without the first migration
    # gets the whole table at once and counts as having both; one that has
    # it gets the rebuild of the days the table was extended by.
    soldout_ran = False
    if "ck_sold_out_2026_10" not in applied:
        n, n_decks = backfill_ck_sold_out(decks_history, id_map, previous)
        applied += ["ck_sold_out_2026_10", "ck_sold_out_2026_10b"]
        soldout_ran = True
    elif "ck_sold_out_2026_10b" not in applied:
        back = restore_ck_in_stock(decks_history, id_map)
        print(f"  history: restored {back} in stock Card Kingdom deck days "
              f"the first sold out migration left out", flush=True)
        n, n_decks = backfill_ck_sold_out(decks_history, id_map, previous,
                                          first=CK_SOLD_OUT_10B_FROM)
        applied.append("ck_sold_out_2026_10b")
        soldout_ran = True
    if soldout_ran:
        print(f"  history: rebuilt {n_decks} deck series on days of known Card Kingdom "
              f"stock; {n} sold out deck days no longer count a CK price", flush=True)
        prev_date = str((previous or {}).get("updated_at") or "")[:10]
        unchecked = sorted({e["date"] for series in decks_history.values() for e in series
                            if "ck" in e and e["date"] > CK_SOLD_OUT_THROUGH
                            and e["date"] != prev_date})
        if unchecked:
            # A GitHub Actions annotation, so it shows on the run summary.
            print(f"::warning::history: Card Kingdom stock unknown for {', '.join(unchecked)} "
                  f"(after CK_SOLD_OUT_THROUGH {CK_SOLD_OUT_THROUGH}); sold out prices "
                  f"recorded on those dates were kept", flush=True)
    if "bad_points_2026_10" not in applied:
        removed = purge_bad_points(decks_history, boxes_history, id_map)
        for key, date, field, value, med in removed:
            why = f"under {HISTORY_OUTLIER_RATIO} x median {med}" if med is not None else "known wrong product"
            print(f"  history: removed {key} {date} {field} {value} ({why})", flush=True)
        print(f"  history: removed {len(removed)} known bad points", flush=True)
        applied.append("bad_points_2026_10")

    history["decks"] = {k: s for k, s in ((k, clean_deck_series(v)) for k, v in decks_history.items()) if s}
    history["boxes"] = {k: v for k, v in boxes_history.items() if v}
    history["migrations"] = applied


# TCGplayer statuses that say a deck has no TCGplayer price today, as
# opposed to a group that failed to download, which says nothing.
TCG_NO_PRICE_STATUSES = ("tcgcsv-no-price", "tcgcsv-no-product-match",
                         "tcgcsv-no-group-match", "tcgcsv-likely-single")


def deck_vendor_state(did: str, tcg_results: dict, ck_results: dict) -> tuple[dict, set]:
    """Today's history values for a deck: ({vendor: price} observed today,
    {vendors known to have no price}). A vendor in neither (a fetch failed)
    is unknown, and the value in force carries on.
    - tcg is the TCGplayer Market price only. A Low or Mid fallback is a
      listing price, and splicing it in would make the Market series jump
      between two kinds of price, so such a day records no tcg (unknown).
    - ck counts only when in stock (the page's bestVendorPrice rule), so
      history best is the lower of TCGplayer Market and Card Kingdom in
      stock, never a sold out CK price. Market itself can sit below every
      listing; the history keeps it as the Market series all the same."""
    vendors: dict = {}
    gone: set = set()
    tcg = tcg_results.get(did) or {}
    t = _finite(tcg.get("price"))
    if t is not None and t > 0:
        if (tcg.get("price_source") or "Market") == "Market":
            vendors["tcg"] = round(t, 2)
    elif tcg.get("status") in TCG_NO_PRICE_STATUSES:
        gone.add("tcg")
    ck = ck_results.get(did) or {}
    c = _finite(ck.get("price"))
    if c is not None and c > 0 and (ck.get("qty") is None or ck["qty"] > 0):
        vendors["ck"] = round(c, 2)
    elif (c is not None and c > 0) or ck.get("status") in ("no-match", "out-of-stock"):
        gone.add("ck")
    return vendors, gone


def record_deck_entry(series: list, today: str, vendors: dict, gone: set) -> list:
    """Return `series` with today's prices recorded.

    Today's values start from the entry in force (today's own entry on a
    same day rerun, else the latest one): vendors seen now replace their
    values, vendors known to have no price are removed, and vendors this run
    could not fetch keep the value in force. best is the minimum of what is
    left. An entry is added only when that differs from the entry before.
    When nothing is left (Card Kingdom sold out on a day TCGplayer has no
    price either), the entry is a bare {date} marker: no price could be paid
    from that date, so the last price is no longer in force. A marker is
    never the first entry of a series."""
    series = list(series)
    if series and series[-1]["date"] > today:
        return series  # clock went backwards; never write dates out of order
    if series and series[-1]["date"] == today:
        base = series.pop()
    else:
        base = series[-1] if series else {}
    merged = {k: base[k] for k in HISTORY_VENDORS if k in base}
    merged.update(vendors)
    for k in gone:
        merged.pop(k, None)
    prev = series[-1] if series else None
    if prev is None:
        if merged:
            series.append({"date": today, **merged, "best": round(min(merged.values()), 2)})
        return series
    if {k: prev[k] for k in HISTORY_VENDORS if k in prev} == merged:
        return series  # nothing changed against the entry in force
    if merged:
        series.append({"date": today, **merged, "best": round(min(merged.values()), 2)})
    else:
        series.append({"date": today})
    return series


def trim_to_window(series: list, cutoff: str, carry_in: bool = True) -> list:
    """Keep entries dated on or after `cutoff`. With carry_in, also keep the
    last entry before it when no entry falls on the cutoff itself: entries
    record changes, so that one holds the price in force when the window
    opens, and the window's low and high must include it."""
    keep = [e for e in series if e["date"] >= cutoff]
    if carry_in:
        before = [e for e in series if e["date"] < cutoff]
        if before and (not keep or keep[0]["date"] > cutoff):
            keep.insert(0, before[-1])
    return keep


def dump_history(history: dict) -> str:
    """Serialize with one deck or box series per line (sorted by key), so a
    merge conflict touches only the lines of the series that changed instead
    of the whole file. allow_nan=False refuses NaN and Infinity."""
    def one(v):
        return json.dumps(v, separators=(",", ":"), allow_nan=False)

    def block(m):
        if not m:
            return "{}"
        return "{\n" + ",\n".join(f"{one(k)}:{one(m[k])}" for k in sorted(m)) + "\n}"

    head = [f"{one(k)}:{one(v)}" for k, v in history.items() if k not in ("decks", "boxes", "gundam")]
    tail = [f'"decks":{block(history.get("decks") or {})}',
            f'"boxes":{block(history.get("boxes") or {})}']
    # The Gundam series (gundam.update_history_block), one per line too.
    if "gundam" in history:
        tail.append(f'"gundam":{block(history.get("gundam") or {})}')
    return "{" + ",\n".join(head + tail) + "}\n"


def update_history(decks: list, tcg_results: dict,
                   box_results: dict | None = None, ck_results: dict | None = None,
                   history_path: Path | None = None, today: str | None = None,
                   previous: dict | None = None, gundam_run: dict | None = None) -> None:
    """Record today's prices in prices_history.json and trim it to the last
    HISTORY_DAYS calendar days.

    File shape:
      { "updated_at", "window_days", "migrations": [one off corrections applied],
        "decks": { deck_id: [{date, tcg, ck, best} or {date}, ...] },
        "boxes": { "<set>::<type>": [{date, price, kind}, ...],
                   "<set>::<type>@<kind>": archived entries of another kind },
        "gundam": { product id: [{date, tcg, best} or {date}, ...] } }
    `tcg` is the TCGplayer Market price, `ck` is recorded only while Card
    Kingdom has stock, and `best` is the lowest price in the entry: the lower
    of TCGplayer Market and Card Kingdom in stock, never a sold out CK price.
    A
    bare {date} entry means neither vendor had a price from that date (see
    record_deck_entry). An entry is added only when a price changes; the
    first entry may predate the window (see trim_to_window).
    "gundam" holds the Gundam Card Game products under the deck rules, with
    TCGplayer Market only (gundam.update_history_block, from `gundam_run`,
    run_gundam_phase's result); a failure there only logs, and the Magic
    series are written all the same.
    """
    history_path = history_path or Path(__file__).parent / "prices_history.json"
    today = today or datetime.now(timezone.utc).date().isoformat()
    ck_results = ck_results or {}

    history = load_history(history_path)
    run_history_migrations(history, decks, previous)
    decks_history = history["decks"]
    boxes_history = history["boxes"]

    for deck in decks:
        did = deck["id"]
        vendors, gone = deck_vendor_state(did, tcg_results, ck_results)
        series = record_deck_entry(decks_history.get(did, []), today, vendors, gone)
        if series:
            decks_history[did] = series

    # ---- Box history: keyed "<set>::<type>", one {date, price, kind} series each ----
    for set_name, rows in (box_results or {}).items():
        for r in rows:
            price = _finite(r.get("price"))
            # Rows carried from an earlier run were not observed today, and a
            # Low or Mid fallback is a listing price: the box series is the
            # TCGplayer Market series, like the decks' tcg.
            if (price is None or price <= 0 or r.get("carried_from")
                    or (r.get("price_source") or "Market") != "Market"):
                continue
            key = f"{set_name}::{r.get('type')}"
            kind = r.get("kind") or r.get("type")
            series = _box_series_for_kind(boxes_history, key, kind)
            new_entry = {"date": today, "price": round(price, 2), "kind": kind}
            if series and series[-1].get("date") == today:
                series[-1].update(new_entry)  # merge (symmetry with deck branch)
            elif not (series and series[-1].get("date") > today):
                prev = series[-1] if series else None
                if not (prev and prev.get("price") == new_entry["price"]):
                    series.append(new_entry)
            boxes_history[key] = series

    # ---- Trim to the last HISTORY_DAYS calendar days ----
    cutoff = (datetime.fromisoformat(today) - timedelta(days=HISTORY_DAYS)).date().isoformat()
    for did in list(decks_history):
        decks_history[did] = trim_to_window(decks_history[did], cutoff)
    for key in list(boxes_history):
        # Archived kinds get no carry in, so they disappear once their last
        # entry leaves the window. (Sets no longer tracked, see box_sets, were
        # already pruned by run_history_migrations.)
        live = box_key_parts(key)[2] is None
        series = trim_to_window(boxes_history[key], cutoff, carry_in=live)
        if series:
            boxes_history[key] = series
        else:
            del boxes_history[key]

    # ---- Gundam Card Game series (gundam.py), same window and rules ----
    gundam_history = history.get("gundam")
    if gundam_history is not None and not isinstance(gundam_history, dict):
        print("::warning::history: the gundam block is not an object; it starts again", flush=True)
        gundam_history = {}
    gundam_ids = (gundam_run or {}).get("ids")
    if gundam_run is not None and gundam_ids == []:
        gundam_history = None  # Gundam is off: its series go with it
    elif gundam_run and gundam_run.get("block") is not None:
        try:
            import gundam
            gundam_history = gundam.update_history_block(
                gundam_history, gundam_run["block"].get("products"), gundam_ids,
                today, cutoff, clean_deck_series, record_deck_entry, trim_to_window)
        except Exception as e:
            print(f"::warning::Gundam history update failed (not fatal), only trimmed: "
                  f"{type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
            # Without gundam.py nothing of Gundam was observed this run (its
            # products are carried or unavailable), so the update is the
            # trim alone, then the clean that keeps a marker from opening a
            # series, and products left out of the catalog go.
            old = gundam_history if isinstance(gundam_history, dict) else {}
            try:
                gundam_history = {k: s for k, s in ((k, clean_deck_series(trim_to_window(clean_deck_series(v), cutoff)))
                                                    for k, v in old.items() if gundam_ids is None or k in gundam_ids) if s}
            except Exception as e2:
                print(f"::warning::Gundam history trim failed too (not fatal), the series stay as they were: "
                      f"{type(e2).__name__}: {e2}", flush=True)
                gundam_history = old

    out = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": HISTORY_DAYS,
        "migrations": history.get("migrations", []),
        "decks": decks_history,
        "boxes": boxes_history,
    }
    if gundam_history is not None:
        out["gundam"] = gundam_history
    _write_atomic(history_path, dump_history(out))
    sample_lens = [len(v) for v in decks_history.values()]
    if sample_lens:
        print(f"History: {len(decks_history)} decks, max {max(sample_lens)} / median {sorted(sample_lens)[len(sample_lens)//2]} entries", flush=True)
    if boxes_history:
        print(f"History: {len(boxes_history)} box series tracked", flush=True)
    if gundam_history:
        print(f"History: {len(gundam_history)} Gundam series tracked", flush=True)


if __name__ == "__main__":
    main()
