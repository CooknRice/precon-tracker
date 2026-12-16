"""Gundam Card Game prices: one phase of the daily scrape.

scrape_prices.main() calls run_phase() after every Magic phase, so its time
never comes out of theirs, and guards it: when this module fails, or its
block could not be written, scrape_prices.gundam_fallback leaves what a full
TCGCSV outage leaves (previous values marked carried_from for at most
CARRY_MAX_DAYS, then "unavailable"), and every Magic output stays as it
would have been without Gundam. With no gundam.json at all, Gundam is off:
its prices block, history, weekly series and card files go.

Inputs: gundam.json (the hand maintained catalog, see gundam.schema.json)
and TCGCSV category 86 (https://tcgcsv.com/tcgplayer/86/<groupId>/prices and
/products), read through the scraper's own session, user agent, _get_body
and loads_finite, about one request a second. Outputs, all described in
DATA-SOURCES.md (Gundam Card Game):

  prices.json "gundam": {"products": {id: sealed entry},
                         "crack": {id: singles value of a verified decklist}}
  cards/gundam/<id>.json: the card list of each deck with a decklist
  prices_history.json "gundam": {id: [{date, tcg, best} or {date}]}
      (update_history_block, called from scrape_prices.update_history)
  history_long.json "gundam:<id>": weekly Market points (history_long.py)

The helpers above run_phase are pure (no network, no files) and testable
alone; the scraper functions they reuse (tcg_pay_price, vendor_covers and
the history entry rules) are passed in. Importing this module opens no
connection and needs only the standard library.
"""
from __future__ import annotations

import json
import re
import time
import traceback
from pathlib import Path

CATEGORY = 86                  # TCGCSV category of the Gundam Card Game
CATALOG = "gundam.json"
CARDS_SUB = "gundam"           # card files live in cards/gundam/<id>.json
CARD_FILE_RE = re.compile(r"^gundam-[a-z0-9]+\.json$")
NUMBER_RE = re.compile(r"^[A-Z]{2}[0-9]{2}-[0-9]{3}$")
REQUEST_GAP = 1.0              # seconds between two TCGCSV requests
# A TCGCSV price at or above this is a placeholder listing, not a price:
# money() reads it as none. The tests use the same cap.
PRICE_CAP = 100000.0
TOP_CARDS = 4                  # chase cards listed per deck, as for Magic
COLOR_ORDER = ("Blue", "Green", "Red", "White", "Purple")   # Bandai's colour names
TYPE_ORDER = ("Unit", "Pilot", "Command", "Base")
PRODUCT_URL = "https://www.tcgplayer.com/product/{}"
BANDAI_CARD_URL = "https://www.gundam-gcg.com/en/cards/detail.php?detailSearch={}"
# tcg_pay_price names its price "Market" or "lowest listing"; the Gundam
# block spells the second one with a capital, as the SPEC does.
SOURCE_NAMES = {"Market": "Market", "lowest listing": "Lowest listing"}
CARD_FILE_KEYS = ("product_id", "name", "code", "updated_at", "sources", "totals", "cards", "prices")
CARD_ROW_KEYS = ("number", "name", "type", "color", "level", "cost", "ap", "hp",
                 "rarity", "qty", "tcg_id", "bandai")
# TCGCSV extendedData names of the card details a row keeps.
DETAIL_FIELDS = (("type", "CardType"), ("color", "Color"), ("level", "Level"), ("cost", "Cost"),
                 ("ap", "Attack Points"), ("hp", "Hit Points"))


# ---- catalog ----

def load_catalog(path) -> list:
    """The products of gundam.json, in file order (newest release first).
    Raises when the file cannot be read or holds no product in the catalog
    shape; an entry without an id, a code and TCGplayer ids is skipped with a
    warning (the catalog tests reject such a file)."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    products = doc.get("products") if isinstance(doc, dict) else None
    if not isinstance(products, list) or not products:
        raise ValueError("no products list")
    out = []
    for p in products:
        tcg = p.get("tcgplayer") if isinstance(p, dict) else None
        if not (isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("code"), str)
                and isinstance(tcg, dict) and isinstance(tcg.get("groupId"), int)
                and isinstance(tcg.get("productId"), int)):
            print(f"::warning::Gundam: catalog entry skipped, not in the catalog shape: {str(p)[:80]}", flush=True)
            continue
        out.append(p)
    if not out:
        raise ValueError("no product in the catalog shape")
    return out


def decklist_cards(product: dict) -> list:
    """[(number, copies)] of a catalog product's verified decklist, or []."""
    dl = product.get("decklist") if isinstance(product.get("decklist"), dict) else {}
    return [(c[0], c[1]) for c in dl.get("cards") or []
            if isinstance(c, list) and len(c) == 2 and isinstance(c[0], str) and NUMBER_RE.match(c[0])
            and isinstance(c[1], int) and not isinstance(c[1], bool) and c[1] > 0]


# ---- sealed prices ----

def money(v) -> float | None:
    """A positive finite price under PRICE_CAP, rounded to cents, else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")) or f >= PRICE_CAP:
        return None
    return round(f, 2) if round(f, 2) > 0 else None


def product_url(product_id: int) -> str:
    return PRODUCT_URL.format(int(product_id))


def sealed_entry(row: dict | None, product_id: int, pay) -> dict:
    """prices.json gundam.products[id] for one sealed product, from its TCGCSV
    price row (None when TCGCSV lists no price for it). `price` is what a
    buyer pays at TCGplayer by the rule the Magic side uses
    (scrape_prices.tcg_pay_price, passed as `pay`): Market, or the lowest
    listing when Market sits below every listing or there is no Market.
    price_market and price_low are TCGplayer's own two figures. Status
    "no-price" when neither exists."""
    market = money((row or {}).get("marketPrice"))
    low = money((row or {}).get("lowPrice"))
    rec = {"price": market if market is not None else low, "price_low": low,
           "price_source": "Market" if market is not None else "Low"}
    got = pay(rec)
    if got is None:
        return {"price": None, "price_low": low, "price_market": market, "price_source": None,
                "url": product_url(product_id), "status": "no-price"}
    price, kind = got
    return {"price": round(float(price), 2), "price_low": low, "price_market": market,
            "price_source": SOURCE_NAMES.get(kind, "Market"), "url": product_url(product_id),
            "status": "ok"}


def unavailable_entry(product_id: int) -> dict:
    """The entry of a product whose prices could not be read this run, with
    nothing recent enough to carry."""
    return {"price": None, "price_low": None, "price_market": None, "price_source": None,
            "url": product_url(product_id), "status": "unavailable"}


# ---- card lists ----

def _detail(v) -> str | None:
    """An extendedData value as the string TCGplayer gives, None when absent."""
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def index_singles(products: list) -> dict:
    """number -> [(productId, name, extendedData)] of the base printings in
    one group's TCGCSV products: singles with a card number whose rarity
    has no "+" (LR+, C+ and LR++ are parallel printings, never in a deck)."""
    out: dict = {}
    for p in products or []:
        if not isinstance(p, dict) or not isinstance(p.get("productId"), int):
            continue
        ed = {e.get("name"): e.get("value") for e in p.get("extendedData") or []
              if isinstance(e, dict)}
        number, rarity = _detail(ed.get("Number")), _detail(ed.get("Rarity")) or ""
        if number and "+" not in rarity:
            out.setdefault(number, []).append((p["productId"], str(p.get("name") or ""), ed))
    return out


def base_printing(index: dict, number: str):
    """The base printing of `number` in an index_singles map, or None. Two
    base printings of one number in one group would be a TCGplayer listing
    error; the lower product id is taken so the choice stays the same."""
    hits = index.get(number) or []
    return min(hits, key=lambda h: h[0]) if hits else None


# TCGplayer tells same named printings apart by adding the card's number or
# a rarity code in brackets to the product name ("Gundam Exia (ST07-001)",
# "GQuuuuuuX (Omega Psycommu) (LR)"); Bandai's name has neither.
RARITY_CODES = {"Legend Rare": "LR", "Rare": "R", "Uncommon": "U", "Common": "C"}


def card_name(name: str, number: str, rarity: str | None) -> str:
    """Bandai's card name from a TCGplayer product name: a trailing "(<the
    card's own number>)" or "(<its rarity code>)" comes off, in either order.
    Brackets that belong to the name ("Gundam (MA Form)", "Gundam Heavyarms
    Custom (EW)") stay. Falls back to the number for an empty name."""
    s = (name or "").strip()
    tags = [t for t in (number, RARITY_CODES.get(rarity or "")) if t]
    trimmed = True
    while trimmed:
        trimmed = False
        for tag in tags:
            if s.endswith(f" ({tag})"):
                s = s[: -len(tag) - 3].rstrip()
                trimmed = True
    return s or number


def card_row(number: str, qty: int, hit) -> dict:
    """One card file row (CARD_ROW_KEYS) from a base_printing hit, or a row
    with the number alone when the card could not be found (`hit` None). The
    name is Bandai's (card_name), without TCGplayer's added brackets."""
    pid, name, ed = hit if hit else (None, number, {})
    row = {"number": number, "name": card_name(name, number, _detail(ed.get("Rarity")))}
    for key, field in DETAIL_FIELDS:
        row[key] = _detail(ed.get(field))
    row["rarity"] = _detail(ed.get("Rarity"))
    row["qty"] = qty
    row["tcg_id"] = str(pid) if pid is not None else None
    row["bandai"] = BANDAI_CARD_URL.format(number)
    return row


def single_price(rows_by_pid: dict, pid) -> float | None:
    """TCGplayer Market price of one single (the row TCGCSV gives for its
    printing, Normal or Holofoil), None when it has none."""
    return money((rows_by_pid.get(pid) or {}).get("marketPrice")) if pid is not None else None


def _level_key(level: str) -> tuple:
    return (0, int(level), "") if level.isdigit() else (1, 0, level)


def tally(rows: list, key: str, order=None) -> dict:
    """{value: copies} over the rows that have a value for `key`. Levels in
    number order; types and colours in `order` first, then by name."""
    counts: dict = {}
    for r in rows:
        v = r.get(key)
        if v is not None:
            counts[v] = counts.get(v, 0) + r["qty"]
    if key == "level":
        keys = sorted(counts, key=_level_key)
    else:
        order = order or ()
        keys = [k for k in order if k in counts] + sorted(k for k in counts if k not in order)
    return {k: counts[k] for k in keys}


def crack_entry(rows: list, prices: list, covers) -> dict:
    """prices.json gundam.crack[id] from a deck's card rows and their
    parallel [tcg] price lines. tcg is the sum of the priced copies, only
    when they are at least VENDOR_MIN_COVERAGE of the deck (scrape_prices.
    vendor_covers, passed as `covers`), else None; top_cards the TOP_CARDS
    dearest priced rows; levels, types and colors count copies (the level
    curve and the deck's make up)."""
    card_count = sum(r["qty"] for r in rows)
    priced = sum(r["qty"] for r, p in zip(rows, prices) if p[0] is not None)
    total = round(sum(r["qty"] * p[0] for r, p in zip(rows, prices) if p[0] is not None), 2)
    ranked = sorted(((p[0], i) for i, p in enumerate(prices) if p[0] is not None),
                    key=lambda x: (-x[0], x[1]))
    return {
        "tcg": total if covers(priced, card_count) else None,
        "card_count": card_count,
        "priced": priced,
        "missing": card_count - priced,
        "top_cards": [{"name": rows[i]["name"], "price": p} for p, i in ranked[:TOP_CARDS]],
        "levels": tally(rows, "level"),
        "types": tally(rows, "type", TYPE_ORDER),
        "colors": tally(rows, "color", COLOR_ORDER),
    }


def card_file_doc(product: dict, rows: list, prices: list, tcg_total, updated_at: str) -> dict:
    """cards/gundam/<id>.json: the header keys (CARD_FILE_KEYS), then one
    card per line, then the parallel price lines (prices[i] = [tcg] of
    cards[i]), written by scrape_prices.write_cards_file."""
    dl = product.get("decklist") or {}
    doc = {"product_id": product["id"], "name": product.get("name") or "", "code": product["code"],
           "updated_at": updated_at, "sources": list(dl.get("sources") or []),
           "totals": {"tcg": tcg_total}, "cards": rows, "prices": prices}
    return {k: doc[k] for k in CARD_FILE_KEYS}


def previous_rows(path: Path) -> dict:
    """number -> row of the card file an earlier run wrote (for a card that
    cannot be found this run), {} when there is none or it cannot be read."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {r["number"]: r for r in doc.get("cards") or []
                if isinstance(r, dict) and isinstance(r.get("number"), str)
                and all(k in r for k in CARD_ROW_KEYS)}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


# ---- history ----

def history_state(rec: dict | None) -> tuple:
    """Today's prices_history.json values of one product: ({"tcg": Market}
    when observed this run, else {}), ({"tcg"} when TCGplayer has no price at
    all, else empty). A carried or unavailable entry, or a day with only a
    lowest listing, says nothing and the value in force carries on, as for a
    Magic deck (scrape_prices.deck_vendor_state)."""
    if not isinstance(rec, dict) or rec.get("carried_from") or rec.get("status") == "unavailable":
        return {}, set()
    market = money(rec.get("price_market"))
    if market is not None:
        return {"tcg": market}, set()
    if rec.get("status") == "no-price":
        return {}, {"tcg"}
    return {}, set()


def update_history_block(series_by_id, products: dict, ids, today: str, cutoff: str,
                         clean, record, trim) -> dict:
    """prices_history.json "gundam" after this run: for every catalog id
    (`ids`; None when the catalog could not be read, then every id known),
    today's entry recorded and the series trimmed to the window, by the rules
    and functions of the Magic decks (scrape_prices clean_deck_series,
    record_deck_entry, trim_to_window, passed in). Series of products no
    longer in the catalog are dropped (an empty `ids` drops them all). After
    the trim the series is cleaned again, so a bare {date} marker never opens
    it and a series left with markers only goes: what the Magic history's
    next load does to a deck series (run_history_migrations). Never shares an
    object with its input."""
    old = series_by_id if isinstance(series_by_id, dict) else {}
    products = products if isinstance(products, dict) else {}
    keys = list(ids) if ids is not None else sorted(set(old) | set(products))
    out: dict = {}
    for pid in keys:
        series = clean(old.get(pid) or [])
        vendors, gone = history_state(products.get(pid))
        series = clean(trim(record(series, today, vendors, gone), cutoff))
        if series:
            out[pid] = series
    return out


# ---- the phase ----

class _Tcgcsv:
    """The TCGCSV reads of one run: each group's prices and products at most
    once, REQUEST_GAP seconds apart, stopped by the phase guard (run budget,
    repeated failures). A failed read is not retried this run."""

    def __init__(self, sp, guard):
        self.sp, self.guard = sp, guard
        self.session = None
        self.got: dict = {}
        self.failed: dict = {}
        self.requests = 0

    def _get(self, path: str, key):
        """The `results` list at TCGCSV path 86/<path>, or None."""
        if key in self.got:
            return self.got[key]
        if key in self.failed:
            return None
        if not self.guard.ok():
            self.failed[key] = f"skipped: {self.guard.cut_short}"
            return None
        self.session = self.session or self.sp.make_session(self.sp.TCGCSV_UA)
        if self.requests:
            time.sleep(REQUEST_GAP)
        self.requests += 1
        try:
            results = self.sp.fetch_tcgcsv_json(f"{CATEGORY}/{path}", self.session).get("results")
            if not isinstance(results, list):
                raise ValueError("'results' missing or not a list")
        except Exception as e:
            self.failed[key] = f"{type(e).__name__}: {e}"[:200]
            print(f"  gundam: {CATEGORY}/{path} failed: {self.failed[key]}", flush=True)
            self.guard.failure(key[0])
            return None
        self.guard.success()
        self.got[key] = results
        return results

    def prices(self, gid: int):
        """{productId: price row} of a group (scrape_prices.flatten_prices), or
        None. Rows TCGCSV gives in a shape flatten_prices cannot read count as
        a failed read of the group."""
        key = (gid, "flat")
        if key not in self.got:
            if key in self.failed:
                return None
            rows = self._get(f"{gid}/prices", (gid, "prices"))
            if rows is None:
                return None
            try:
                self.got[key] = self.sp.flatten_prices(rows)
            except Exception as e:
                self.failed[key] = f"{type(e).__name__}: {e}"[:200]
                print(f"  gundam: {CATEGORY}/{gid}/prices not understood: {self.failed[key]}", flush=True)
                self.guard.failure(gid)
                return None
        return self.got[key]

    def products(self, gid: int):
        """The group's TCGCSV products list, or None."""
        return self._get(f"{gid}/products", (gid, "products"))

    def groups(self):
        """{abbreviation: groupId} over category 86, or None when the list
        cannot be read. Read once, and only for a decklist card from a set
        the catalog does not name."""
        rows = self._get("groups", ("groups", "list"))
        return None if rows is None else {g.get("abbreviation"): g.get("groupId") for g in rows
                                          if isinstance(g, dict) and isinstance(g.get("groupId"), int)}


class _GroupMissing(Exception):
    """A group a deck needs could not be read this run."""


def _find(net: _Tcgcsv, indexes: dict, gid: int, number: str):
    if gid not in indexes:
        prods = net.products(gid)
        if prods is None:
            raise _GroupMissing(gid)
        indexes[gid] = index_singles(prods)
    return base_printing(indexes[gid], number)


def build_deck(product: dict, net: _Tcgcsv, group_of_code: dict, prev_rows: dict, covers):
    """(rows, prices, crack entry) of one deck with a decklist, or None when
    a group it needs could not be read (the deck then keeps its previous
    values). Each number is its base printing in the deck's own group, else
    in the group of the set the number belongs to (a reprint TCGplayer does
    not list in the deck's group): the catalog's group for that set code,
    else the one TCGCSV's groups list gives."""
    gid = product["tcgplayer"]["groupId"]
    indexes: dict = {}
    rows, prices = [], []
    try:
        for number, qty in decklist_cards(product):
            src = gid
            hit = _find(net, indexes, gid, number)
            if hit is None:
                code = number.split("-")[0]
                other = group_of_code.get(code)
                if other is None:
                    listed = net.groups()
                    if listed is None:
                        raise _GroupMissing("groups")
                    other = listed.get(code)
                if other is not None and other != gid:
                    hit, src = _find(net, indexes, other, number), other
            if hit is None:
                old = prev_rows.get(number)
                print(f"::warning::Gundam: {product['id']}: card {number} not found on TCGplayer "
                      f"({'details kept from the previous card list' if old else 'listed by number only'}), "
                      f"counted as unpriced", flush=True)
                row = dict(old, qty=qty) if old else card_row(number, qty, None)
                rows.append({k: row.get(k) for k in CARD_ROW_KEYS})
                prices.append([None])
                continue
            flat = net.prices(src)
            if flat is None:
                raise _GroupMissing(src)
            rows.append(card_row(number, qty, hit))
            prices.append([single_price(flat, hit[0])])
    except _GroupMissing as e:
        print(f"  gundam: {product['id']}: group {e} not read, the previous card list is kept", flush=True)
        return None
    return rows, prices, crack_entry(rows, prices, covers)


def run_phase(sp, root, previous, updated_at: str) -> dict:
    """Fetch and build this run's Gundam data. `sp` is the scrape_prices
    module (session, fetch, price rules, card file writer, carry rules);
    `previous` the last prices.json; `updated_at` this run's time. Writes the
    card files of cards/gundam (before prices.json points at them) and
    returns {"block": prices.json "gundam" (None: Gundam is off), "keep":
    card file names to keep in cards/gundam (None: delete none), "ids":
    catalog ids (None when unknown)}. Every catalog product gets an entry:
    fresh, carried from the previous run when its group could not be read,
    or "unavailable". No gundam.json means Gundam is off; an unreadable one
    gets scrape_prices.gundam_fallback, as when this module fails."""
    root = Path(root)
    prev = previous if isinstance(previous, dict) else {}
    prev_block = prev.get("gundam") if isinstance(prev.get("gundam"), dict) else {}
    prev_at = prev.get("updated_at")
    if not (root / CATALOG).exists():
        print(f"Gundam: no {CATALOG}, Gundam is off: its data and card files go", flush=True)
        return {"block": None, "keep": set(), "ids": []}
    try:
        catalog = load_catalog(root / CATALOG)
    except Exception as e:
        print(f"::warning::Gundam: {CATALOG} could not be read ({type(e).__name__}: {e}); "
              f"the previous Gundam data is kept", flush=True)
        return sp.gundam_fallback(root, previous, updated_at)

    guard = sp.PhaseGuard("Gundam")
    net = _Tcgcsv(sp, guard)
    decks = [p for p in catalog if decklist_cards(p)]
    group_of_code = {p["code"]: p["tcgplayer"]["groupId"] for p in catalog}
    started = time.monotonic()

    # 1. Sealed prices: every catalog group's prices, plus the products of
    #    the groups that hold decklist cards (read in catalog order).
    deck_groups = {p["tcgplayer"]["groupId"] for p in decks}
    products: dict = {}
    failed: list = []
    for i, p in enumerate(catalog, 1):
        gid, pid = p["tcgplayer"]["groupId"], p["tcgplayer"]["productId"]
        flat = net.prices(gid)
        if gid in deck_groups:
            net.products(gid)
        label = f"[{i:2}/{len(catalog)}] {p['id']:<12} {str(p.get('name') or '')[:24]:<24}"
        if flat is None:
            failed.append(p["id"])
            print(f"{label} TCG ------  (group {gid} not read)", flush=True)
            continue
        try:
            e = products[p["id"]] = sealed_entry(flat.get(pid), pid, sp.tcg_pay_price)
        except Exception as ex:
            failed.append(p["id"])
            print(f"{label} TCG ------  (price row not understood: {type(ex).__name__}: {ex})", flush=True)
            continue
        if e["status"] == "ok":
            note = f" / Market ${e['price_market']:.2f}" if e["price_source"] != "Market" and e["price_market"] else ""
            print(f"{label} TCG ${e['price']:>7.2f}  ({e['price_source']}{note})", flush=True)
        else:
            print(f"{label} TCG ------  (no price)", flush=True)
    # A group that could not be read keeps the previous entry of its
    # products (same TCGplayer product only), else they are unavailable.
    want_url = {p["id"]: product_url(p["tcgplayer"]["productId"]) for p in catalog}
    prev_products = {k: v for k, v in (prev_block.get("products") or {}).items()
                     if isinstance(v, dict) and v.get("url") == want_url.get(k)} \
        if isinstance(prev_block.get("products"), dict) else {}
    carried = sp.carry_forward(products, prev_products, failed, prev_at)
    for p in catalog:
        if p["id"] not in products:
            products[p["id"]] = unavailable_entry(p["tcgplayer"]["productId"])
    products = {p["id"]: products[p["id"]] for p in catalog}

    # 2. Decklists: card rows and singles value per deck, built in memory;
    #    a deck whose groups could not be read keeps its previous values.
    cards_dir = root / "cards" / CARDS_SUB
    crack: dict = {}
    docs: dict = {}
    deck_failed: list = []
    for p in decks:
        try:
            built = build_deck(p, net, group_of_code, previous_rows(cards_dir / f"{p['id']}.json"),
                               sp.vendor_covers)
        except Exception as e:
            print(f"::warning::Gundam: {p['id']}: card list not built: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
            built = None
        if built is None:
            deck_failed.append(p["id"])
            continue
        rows, prices, entry = built
        crack[p["id"]] = entry
        docs[p["id"]] = card_file_doc(p, rows, prices, entry["tcg"], updated_at)
        total = f"${entry['tcg']:.2f}" if entry["tcg"] is not None else "no total"
        print(f"  gundam: {p['id']} singles {total} ({entry['priced']} of {entry['card_count']} cards priced)",
              flush=True)
    prev_crack = prev_block.get("crack") if isinstance(prev_block.get("crack"), dict) else {}
    crack_carried = sp.carry_forward(crack, prev_crack, deck_failed, prev_at)
    crack = {p["id"]: crack[p["id"]] for p in decks if p["id"] in crack}
    # Nothing is written while the block holds a value JSON cannot carry
    # (scrape_prices.main writes prices.json with allow_nan=False): raising
    # here leaves the card files as they are for the fallback.
    json.dumps({"products": products, "crack": crack}, allow_nan=False)

    # 3. Card files last, then the pointers: an entry points at the file
    #    written now, or a carried one at its earlier file. A file that
    #    cannot be written leaves its entry without a list, and the old
    #    file goes (its totals are not this run's).
    written: set = set()
    cards_dir.mkdir(parents=True, exist_ok=True)
    for did, doc in docs.items():
        try:
            sp.write_cards_file(cards_dir / f"{did}.json", doc)
            written.add(did)
        except Exception as e:
            print(f"::warning::Gundam: {did}: card file not written: {type(e).__name__}: {e}", flush=True)
    keep = set()
    for did, entry in crack.items():
        rel = f"cards/{CARDS_SUB}/{did}.json"
        if did in written or (did not in docs and entry.get("carried_from") and (root / rel).is_file()):
            entry["cards_file"] = rel
            keep.add(f"{did}.json")
        else:
            entry.pop("cards_file", None)

    try:
        priced = sum(1 for e in products.values() if e["status"] == "ok")
        print(f"Gundam: {priced}/{len(catalog)} products priced"
              + (f", carried {', '.join(carried)}" if carried else "")
              + f"; {len(written)} of {len(decks)} decklists written"
              + (f", carried {', '.join(crack_carried)}" if crack_carried else "")
              + f"; {net.requests} requests in {time.monotonic() - started:.0f}s"
              + (f"; stopped early ({guard.cut_short})" if guard.cut_short else ""), flush=True)
    except Exception:
        pass  # a log line never costs the data
    return {"block": {"products": products, "crack": crack}, "keep": keep,
            "ids": [p["id"] for p in catalog]}
