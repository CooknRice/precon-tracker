# Price Data Sources: what we use, what we rejected, and why

A record of where Precon Tracker's numbers come from, how each one is computed,
and which sources were evaluated and deliberately **not** adopted. Written so
these decisions don't get relitigated.

Last reviewed: **2026-12-16** (the Gundam Card Game: 14 starter decks and
8 booster boxes from TCGCSV and Bandai, see
[Gundam Card Game](#gundam-card-game-gundamjson)). Earlier reviews:
2026-11-28 (premium editions: the 20 Collector's Edition
decks, their five cases and displays, the Limit Break Game Edition, and the
vendor coverage rule for singles totals; see
[Premium editions](#premium-editions-collectors-and-game-editions)),
2026-11-15 (the next updates: price outlier guard, Card
Kingdom sealed offers, new cards and Game Changers, box EV spread, the card to
box index and the weekly history since 2024), and before that 2026-10-30
(after the audit fix round and the Star Trek preorders, see
`IMPROVEMENTS-LOG.md` row 6).

---

## Sources in use

| Source | What it gives us | Access |
|---|---|---|
| **TCGplayer** (via [TCGCSV](https://tcgcsv.com/)) | Deck, sealed box and set bundle prices: Market, lowest listing, product links; one Market price a week since 2024 from TCGCSV's price archive | Free public mirror of TCGplayer's catalog and prices, republished daily around 20:05 UTC; the archive was downloaded once (see [Long price history](#long-price-history-history_longjson)) |
| **Card Kingdom** | Deck and box retail price, stock count, and its live cash offer for sealed copies with the most it buys | Free official [sealed pricelist API](https://api.cardkingdom.com/api/sealed_pricelist), no auth |
| **[MTGJSON](https://mtgjson.com/)** | Decklists, per card prices (crack value), sealed product contents (bundles, pack counts), booster models (box EV, its spread, pull odds), new card and Game Changer flags | Free, MIT License (see [Attribution and licences](#attribution-and-licences)) |
| **[ScryCheck](https://scrycheck.com/precons)** | Power score and bracket per deck | Hand entered in `decks.json`; the scraper never calls it |
| **Wizards of the Coast** | Product names, release dates, recent MSRPs, face commanders; the Comprehensive Rules behind the keyword glossary; the Commander Game Changers list | Hand entered in `decks.json` from Wizards product pages, buyers guides and decklists; `keywords.json` written by hand from the rules; Game Changers read from MTGJSON, which carries Wizards' list |
| **[Scryfall](https://scryfall.com/)** image server | Card images in the card lists; the commander art crop on each deck's tile | The page links `cards.scryfall.io` directly (the tiles' art crops, and card lists when opened); the scraper never calls Scryfall |
| **[Brickset](https://brickset.com/)** API v3 and **[BrickLink](https://www.bricklink.com/)** API | LEGO sets: the catalog, pictures and LEGO's US retail price (Brickset); six months of new sales by US stores (BrickLink price guide) | Each needs a key, kept as GitHub secrets; read by `lego.py` in its own job (see [LEGO sets](#lego-sets-legojson)) |
| **TCGplayer** Gundam Card Game (via TCGCSV) and **Bandai** | Gundam starter deck and booster box prices, card details and prices of the verified decklists, weekly history since 2025; product names, release dates and MSRPs | TCGCSV category 86 as above; Bandai's English product pages entered by hand in `gundam.json` (see [Gundam Card Game](#gundam-card-game-gundamjson)) |

Only TCGplayer and Card Kingdom are price **vendors** (places the page sends
you to buy). Zulus Games and Mana Pool were removed on 2026-10-07 for terms
reasons, and Amazon was never added (see [Evaluated and rejected](#evaluated-and-rejected)).

The scraper (`scrape_prices.py`) runs once a day in GitHub Actions at 01:23 UTC
and writes `prices.json`, `prices_history.json`, `cards_index.json`, the
card lists in `cards/` (see [Card lists and pull odds](#card-lists-and-pull-odds);
the Gundam ones in `cards/gundam`, see [Gundam Card Game](#gundam-card-game-gundamjson)),
`box_index.json` (see [Card to box index](#card-to-box-index-box_indexjson)) and,
once a week per product, `history_long.json` (see
[Long price history](#long-price-history-history_longjson)). It
records the publish date of each upstream feed it read in `prices.json`
`upstream`, for example `{"tcgcsv": "2026-10-29T20:06:01+00:00", "mtgjson": "2026-10-30"}`.
Counts below are from the run of 2026-10-30 unless a date says otherwise.

---

## TCGplayer (via TCGCSV)

### What "Market" means

TCGplayer's [Market Price](https://help.tcgplayer.com/hc/en-us/articles/222376867-What-do-the-different-price-points-on-TCGplayer-com-mean)
is computed from **recent completed sales** on TCGplayer.com. It is a sales
based figure, not a seller's asking price, so it is the same kind of signal as
eBay sold listings (see [How accurate is this?](#how-accurate-is-this)).
TCGCSV also gives **Low** (the lowest current listing) and **Mid**.

Because Market looks backwards, it can sit **below every current listing**:
nobody is offering the product at that price today. On 2026-10-30 that was
true for 16 of 121 decks.

### What we record and show

- `prices.json` `vendors.tcgplayer[id]`: `price` is Market. Only when a product
  has no Market price does it fall back to Low, then Mid, and `price_source`
  says which (all 121 decks were Market on 2026-10-30). `price_low` is the
  lowest current listing. `url` is the product page.
- **History records Market only.** `prices_history.json` `tcg` is the
  TCGplayer Market series. A day on the Low or Mid fallback is not recorded
  (the Market value in force carries on), and a listing price is never spliced
  into the series or a chart.
- **The page headlines the price you can pay.** That is Market, or the lowest
  listing when Market sits below every listing, and the label says which:
  "TCGPlayer Market" or "TCGPlayer lowest listing", with the other figure shown
  beside it as a note. Card Kingdom wins the headline instead when it is in
  stock and cheaper. Every signal on the page (discount, targets, Deal of the
  Day, feed, sort, compare, portfolio) reads this one price.
- **Charts show only what was recorded.** The sparkline, the chart line and
  the printed range use only the recorded series (`best`: TCGplayer Market, or
  Card Kingdom in stock when lower). When today's headline differs from where
  the line ends (for example a lowest listing headline), the chart draws it
  apart from the line as a hollow dot joined by a dashed link, with a note
  under the chart, and leaves it out of the change, the range and the trend.

### How decks and boxes are matched

- **Groups** (TCGplayer's sets): token based matching against the deck's set,
  with `GROUP_OVERRIDES` first (Commander 2021 maps to group 2801) and two
  release guards: pinned tokens (a year, or a token in parentheses) must
  appear in the group, and a group published more than 90 days after the
  decks' release is rejected.
- **Products**: a listing of another kind is rejected (Collector's Edition,
  Game Edition, Minimal Packaging, Deluxe, Deck Only, prerelease, bundles and
  similar, unless the deck's own name carries the word). A precon named
  product ranks above one that merely has a price, and anything under $5 is
  rejected as a single (`PRICE_FLOOR`). CI also checks that every vendor
  listing names its deck.
- **Premium editions** turn the edition rule around for their own entry: a
  Collector's Edition entry matches only a product whose name has its
  regular deck's name and says "Collector's Edition" ("Star Trek Commander
  Deck - Klingon Fury (Collector's Edition)"), and the Game Edition only one
  that says "Game Edition" ("FINAL FANTASY Commander Deck - FINAL FANTASY VII
  Limit Break (Game Edition)", product 656732). Every other marker still
  rules a product out, so the two editions never take each other's SKU, and
  a regular deck keeps rejecting both exactly as before. A case is never a
  deck match.
- **Boxes**: the `play` row covers Play, Draft and Set Booster boxes. It
  prefers Play, then Draft, then Set, records the choice as `kind`, and names
  it in `label` ("Draft Booster Box"). Card Kingdom is joined by the same kind
  and EV uses that kind's booster model. A plain "Booster Display" or "Booster
  Box" that names no kind (Mystery Booster Commander Edition) is a `play` row
  of kind `booster` with the `label` "Booster Box". The page tile shows the
  SKU's own kind text after " - " ("Booster Display" for that set) and uses
  `label` only when the name has none. Other rows are `collector` and
  `jumpstart`.
- Every box row carries `set_release`, the ISO date the set's main TCGplayer
  group was published (`publishedOn`), or null when TCGCSV gives none.

Coverage on 2026-10-30: 121 of 121 decks, 33 set bundles, 71 box rows across
34 sets (32 deck sets plus the two [box only sets](#box-only-sets)).

---

## Card Kingdom

- One request to the official sealed pricelist gives every SKU's retail price,
  stock count (`qty`) and buylist offer (see [Sealed offers](#sealed-offers)).
- The indexer accepts deck SKUs named like "Commander 2021 - Deck". The CK
  edition must name the same release as the deck's set (a word comparison);
  there is no name only fallback across releases.
- **Only stock counts.** A sold out deck (`qty` 0) never wins the headline and
  is never recorded in history; the page shows it as a reference line marked
  "(out of stock)". An unknown stock count counts as in stock. In the
  committed data of 2026-10-30 (written 18:54 UTC), 121 of 121 decks matched
  and 18 were sold out (two of them Star Trek preorders).
- If the pricelist fails to load, every deck is marked `unavailable` (not
  `no-match`) and history keeps the previous CK values for that day.
- **Singles buylist**: a second request each run reads CK's singles
  pricelist (`CK_SINGLES_URL`, about 70 MB) for one purpose: the singles sell
  figure (`crack` `sell_cardkingdom`) is the cash CK offers today for the
  cards it is buying (`price_buy` and `qty_buying` above 0), each card in the
  finish the deck holds (MTGJSON's `cardKingdomId`, `cardKingdomFoilId` or
  `cardKingdomEtchedId`), at most the copies CK wants; a card it is not
  buying counts $0. MTGJSON's own Card Kingdom buylist is a day old and kept
  cards CK had stopped buying: on 2026-12-02 it gave a price for 121 deck
  rows CK was not buying and none for 380 it was, moving deck totals by up
  to $16. If the pricelist fails to load, no deck gets a CK sell figure that
  day. "Profit to crack" uses this figure only.
- **Premium editions**: CK names them "<Set> Collector's Edition Commander
  Deck - <Deck>" and "Final Fantasy Commander Deck - Limit Break - Game
  Edition" (321472). An edition entry is matched by its regular deck's name
  among the SKUs of its own edition only; a regular deck still takes its
  regular SKU first. All 21 SKUs matched on the 2026-11-14 pricelist, and
  each of the 20 Collector's Edition SKUs is the one MTGJSON names as its
  `cardKingdomId`.

### Sealed offers

- **What is recorded**: `vendors.cardkingdom[<deck>].buy` is Card Kingdom's
  live cash offer for one sealed copy of the deck, and `buy_qty` the most
  copies it buys at that price (the pricelist's `qty_buying`). Box rows carry
  the same pair as `ck_buy` and `ck_buy_qty`. `buy` (or `ck_buy`) is null when
  Card Kingdom is not buying, and the quantity is then left out.
- **Only live offers count.** The pricelist keeps `price_buy` filled in while
  `qty_buying` is 0, and Card Kingdom's buylist pages then show no offer
  (checked 2026-11-14). So an offer counts only while `qty_buying` is 1 or
  more. An offer at or above Card Kingdom's own retail price for that SKU is
  treated as stale, logged and left out; only two SKUs had one on 2026-11-14
  (Turtle Team-Up and the Marvel Super Heroes Jumpstart Booster Box), and
  both had `qty_buying` 0 anyway.
- On the pricelist of 2026-11-14 (23:08 UTC), 80 of 121 decks and 48 of 72
  box rows had a live offer. The old rule (any `price_buy`) had shown 113
  decks and 64 box rows, 33 and 16 of them offers Card Kingdom was not
  making.
- **Store credit**: Card Kingdom pays 130% of the cash offer in store credit
  (confirmed 2026-11-14 on its [sealed buylist page](https://www.cardkingdom.com/purchasing/mtg_sealed):
  $548.60 in credit on a $422.00 cash offer). The page keeps this as a dated
  constant and states it as such; it is never scraped.
- **On the page**: "Card Kingdom buys sealed: $81.00 cash (up to 6)" on the
  deck card, "CK buys this box" on the box tile, a "CK buys sealed" row in
  Compare and a CK cash column in the collection, which counts at most
  `buy_qty` sealed copies. It is shown as an exit price, with no profit or
  arbitrage wording and no badge.

### Vendor links

The scraper keeps a vendor link only if it is `https` on exactly
`www.tcgplayer.com` or `www.cardkingdom.com`; anything else is replaced by that
vendor's search link before `prices.json` is written. On the page, every link
built from data goes through `safeUrl`, which allows only tcgplayer.com,
cardkingdom.com, scrycheck.com, edhrec.com and commanderspellbook.com (the
last two for the card list dialog's EDHREC and Commander Spellbook links,
see [Share links](#share-links-and-what-stays-in-your-browser)); the fixed
footer links (TCGCSV, MTGJSON, Wizards, GitHub) are written into the page
itself.

---

## MTGJSON

Files read each run: `DeckList.json` and each deck's own file (contents, the
commander zone, `isFoil` and `isEtched`), `AllPricesToday.json.gz` (about
5.5 MB gzipped: TCGplayer retail and Card Kingdom retail and buylist per card
and finish), `SetList.json` (sealed product contents), each set's booster
model, and `Meta.json` (publish date). Everything is downloaded fresh each
run, about 150 requests; caching it is deferred (see the log).

- **Decklist matching**: by name, and the decklist must be released within 30
  days of the deck (`DECK_FILE_MAX_DAYS`), so a reprint with the same name
  years apart is skipped. The four Final Fantasy decks, their four
  Collector's Editions and the Limit Break Game Edition are pinned in
  `DECK_FILE_OVERRIDES`. A Collector's Edition takes only a decklist whose
  name says Collector's Edition (its own file, every card foil, often other
  printings) and a regular deck never takes one. The Game Edition has no
  decklist of its own and is pinned to the regular Limit Break file. All 142
  decks match on the 2026-11-14 files.
- **Crack value** (`prices.json` `crack`): the sum of every card's Near Mint
  price, per vendor. Each card is priced in the finish the precon holds (foil
  or etched), falling back to another finish only when that one has no price
  (a printing that exists in one finish only). The CK sell figure comes
  from CK's own live buylist instead (see [Card Kingdom](#card-kingdom)). A Collector's Edition card whose
  printing also exists in that finish never falls back: a new surge foil
  with no price yet would otherwise count at its nonfoil price, cents for a
  card that sells for dollars, so it counts as unpriced at that vendor.
  `card_count`, `priced` and `missing` count card copies (a 100 card deck
  reports 100).
  - **Vendor coverage rule**: a vendor's total (`tcg`, `cardkingdom`) and
    its sell figure (`sell_tcg`, `sell_cardkingdom`) are null when that
    vendor prices fewer than 90% of the deck's card copies
    (`VENDOR_MIN_COVERAGE`), where a nonfoil basic land copy with no price
    counts as priced: it is worth cents, while one basic land row holds up
    to 17 copies (eldrazi-unbound sat at exactly 90 of 100 at Card Kingdom
    on 2026-11-28 because its 8 Wastes had no price). A partial sum reads
    as a cheap deck: MTGJSON maps Card Kingdom prices to only 2 of the 100
    surge foil cards of each
    Warhammer 40,000 Collector's Edition, which made Tyranid Swarm
    Collector's Edition ($551.71 of singles at TCGplayer) show $27.48 at
    Card Kingdom. The card list's `totals` repeat the crack entry, so they
    are null too, while its rows keep every price MTGJSON has. Counted this
    way, every regular deck was at 93% or more for both vendors on each of
    the 16 committed days from 2026-11-14 to 2026-11-28 (90% counting every
    copy), so no regular deck loses a total. On the 2026-11-14 files ten
    Collector's Editions lose one total: the four Warhammer 40,000 ones (2%),
    Creative Energy (76%) and Eldrazi Incursion (88%) at Card Kingdom, and
    the four Star Trek ones (51% to 68%, released the day before, while
    most of their surge foils had no TCGplayer market price yet) at
    TCGplayer.
  - On the page, **buy** is the cheaper of the two retail totals and **sell**
    is Card Kingdom's live cash buylist, labelled cash (CK pays more in store
    credit, spendable only there). `sell_tcg` (70% of TCGplayer retail) is
    only ever shown as a labelled estimate.
  - "Profit to crack" needs a margin of at least the larger of $10 or 15% of
    the sealed price, and is stated before tax, shipping and grading.
  - TCGplayer card prices go through the outlier guard first (below).
- **`cards_index.json`**: card name to the decks that contain it, built from
  the decklists; it powers the staple finder.
- **When MTGJSON fails**: a deck whose decklist fails to download keeps the
  previous run's crack values (`carried_from`, at most 3 days old) and its
  `cards_index` entries. A `DeckList.json` outage fails the crack phase and
  carries every deck the same way.
- **Tile art** (`prices.json` `crack[deck].face`, `deck_face`): the face
  commander's printing in the deck's MTGJSON file, `{img, artist}`: its
  Scryfall id (`identifiers.scryfallId`) and its artist. The card is the one
  named like `decks.json` `commander` (a two faced card matches on its front
  face), looked for among the display commanders, the commanders and then the
  main board (MTGJSON lists Turtle Power!'s Leonardo there), else the first
  display commander, else the first commander; no Scryfall id, no face. On
  the 2026-12-16 files all 142 decks have one, each the named commander, 77
  of them the display commander printing on the front of the box. It rides
  in the crack entry, so a failed decklist carries it with the values.
- **When MTGJSON has no decklist yet** (a new or preorder deck), the run logs
  "no MTGJSON decklist yet, crack value left out". The deck gets no `crack`
  entry and no `cards_index` entries, it is not counted as a failure, and no
  stale value is carried. The crack and card index floors count only released
  decks (release date on or before the run), so a preorder never lowers them;
  a released deck still waiting for its decklist does count against them.

### Price outlier guard

- **Rule**: a TCGplayer retail card price is left out as unreliable when Card
  Kingdom prices the same printing in the same finish, the TCGplayer price is
  at least **$10.00**, and it is more than **20 times** Card Kingdom's
  (`OUTLIER_RATIO` and `OUTLIER_FLOOR` in `scrape_prices.py`). It then counts
  as no TCGplayer price everywhere: crack values and chase cards, box EVs,
  the EV spread and both kinds of card list, all through one helper
  (`tcg_retail_guarded`), so the lists still add up to the totals.
- **The case seen**: Landing Party (released 2026-11-13) holds a nonfoil
  Sunpetal Grove (TRC 565). MTGJSON had no nonfoil TCGplayer price for it, so
  the finish fallback borrowed the foil one: $92.72 on 2026-11-14, then
  $31.53, which is 117 and 40 times Card Kingdom's foil $0.79. And MTGJSON
  maps that printing to TCGplayer product 726437, which is a Surge Foil
  Mountain; the real Sunpetal Grove Surge Foil had a $5.00 market. So the
  bad price came from a wrong MTGJSON product mapping plus a borrowed finish,
  not from a TCGplayer listing. It had made a deck with a $48 market show
  $240.89 of singles, with Sunpetal Grove as its top card; with the guard,
  Landing Party's singles are $98.07 (2026-11-15).
- **Why 20 times and not 10**: the first draft of the rule said 10. Measured
  over every deck row and box entry on three MTGJSON price days, a ratio of
  10 also hides a real price: the Surge Foil Captain Janeway, Endgame
  (Federation Fleet) at $47.38, which is TCGplayer's own market for that
  product (listings from $41.45), against a Card Kingdom placeholder of $4.49
  (10.6 times). Gift of Perfection Extended Art (box TRK) stood at $14.44, 18
  times a $0.79 Card Kingdom price, and was probably real (the next day's
  $8.72 is TCGplayer's market for it). Card Kingdom often
  lists brand new Universes Beyond printings at placeholder prices for a
  while, so the ratio has to be wide.
- **Limits**: no ratio separates every case. A real price above 20 times
  such a placeholder would be hidden, and a smaller error passes (a foil
  Temple of Enlightenment at $10.00, 12.7 times Card Kingdom's $0.79, against
  a TCGplayer mid of $1.49). The $10 floor keeps the guard off cheap cards.
- **Recorded**: a deck card list lists the rows left out in a header key
  `outliers` (`[{"i": 60, "tcg": 31.53, "ck": 0.79}]`: row, TCGplayer price,
  Card Kingdom price compared); a box card list as `[{"uuid", "finish",
  "tcg", "ck"}]`. The key is there only when something was left out. The page
  shows "n/a" for that TCGplayer price with a note giving the price matched
  to the card, Card Kingdom's price in the same finish, and why it is left
  out; it never says the printing is listed at that price, since the match
  can be the wrong product (above). A deck row's own Card Kingdom price can be in
  another finish than the one compared (Card Kingdom does not sell every
  finish), so the note quotes the prices from the `outliers` entry.

---

## Card lists and pull odds

Clicking a deck (or "View all N cards") opens every card of the precon with
its image and prices; "Cards and pull odds" on a box row opens every card a
pack of that box can hold, with the chance of pulling it. The scraper writes
the lists every run from the same MTGJSON files and price lookups the crack
value and the box EV use, so they add up to those numbers.

- **Files**: `cards/decks/<deck id>.json` (one per priced deck, 142 on the
  2026-11-14 files) and
  `cards/boxes/<set code>.json` (34 today, 70 box types). `prices.json` points
  at them: `crack[<deck>].cards_file`, and `cards_file` plus `cards_kind` on a
  box row. Each file lists the card details one per line, then a parallel
  block of short price lines (`prices[i]` belongs to `cards[i]`), because the
  prices change daily and the details rarely: measured on two real days, this
  adds about 140 KB a day to the repository instead of about 620 KB. The
  folder holds about 20 MB (about 4.4 MB compressed in git).
- **Deck lists**: one row per decklist entry, commander first, with the
  finish the crack value priced, TCGplayer and Card Kingdom retail for one
  copy. The rows add up to the deck's crack totals to the cent. In about 15
  rows the Card Kingdom price is for another finish than TCGplayer's (Card
  Kingdom does not sell that finish), exactly as the crack value counts it.
  A row's TCGplayer link (`tcg_id`) is the product of the finish it is
  priced in: the etched product for an etched row; for a foil row the
  separate surge or ripple foil product when MTGJSON names one
  (`tcgplayerAlternativeFoilProductId`, whose market price MTGJSON's foil
  price is), else the regular product. Box lists link the regular product
  (the etched one for a card only on etched sheets).
  Oversized planes and schemes (13 decks have 10 each) are in neither the
  crack value nor the list.
- **Box lists and odds**: from MTGJSON's booster model for the same box type
  the EV uses. Per card and finish the file gives the expected copies per
  pack and the chance that one pack holds at least one copy; the page shows
  the chance for the whole box as `1 - (1 - pack) ** packs`, which treats
  packs as independent (cases are not modelled), or "about N.N per box" when
  a box holds one or more on average. A sheet that never repeats a card in a
  pack gives a chance equal to its expected copies; a sheet that allows
  repeats gives `1 - (1 - w/S) ** k`. The cards worth $1 or more, times their
  copies, times the pack count, rebuild the published EV within 0.5% (a test
  checks it every run).
- **Finishes**: a foil sheet reads the foil price, and a foil sheet whose name
  says etched (MTGJSON has no etched flag) reads the etched price. That
  matters for Strixhaven collector boosters, whose etched Mystical Archive
  cards also exist as far pricier foils under the same MTGJSON id: reading the
  foil price had put that box's EV at $438.64 instead of $387.27 (fixed
  2026-11-14). When a printing has no price in the sheet's finish, the entry
  takes the finish that does have one (about 30 entries).
- **Checked against simulation** (2026-11-11): 300,000 simulated packs for
  seven box types, and every box type at 3,000,000 packs, found no entry
  outside chance apart from the two rules fixed above. Not modelled:
  `balanceColors` on some draft sheets (it nudges commons toward one of each
  color), and box toppers.
- **Other sets and faces**: booster sheets hold cards from other sets (The
  List, Special Guests, commander sets), and deck files list only the front
  face of split and adventure cards. Their details come from the previous
  run's file while they are under 22 to 28 days old (by set code, so they do
  not all fall due at once), else from that set's MTGJSON file, downloaded at
  most once a run. A first run downloads 47 extra set files (about 93 MB); a
  normal day none. What cannot be found is left out that day and counted as
  `unresolved`.
- **Safety**: a run that fails its gate writes no card file; a deck or set
  whose MTGJSON data failed keeps yesterday's file and pointer; a list whose
  deck or set left the catalog is deleted, and nothing outside `cards/decks`
  and `cards/boxes` ever is. The commit job accepts only card files named
  `cards/decks/<id>.json` or `cards/boxes/<code>.json`, each strict JSON under
  8 MB.
- **Images**: Scryfall's `grid` (488 by 680) for tiles and `display` (672 by
  936) for the preview, built only from MTGJSON's Scryfall id. Scryfall's
  image servers have no rate limits; the images are shown whole, never
  cropped, recolored or watermarked, as Scryfall asks.
- **Deck tile art**: each deck tile on the main page shows Scryfall's `art`
  crop (626 by 457) of its face commander (`crack[deck].face`), fitted to
  that shape and never recolored. Scryfall's guidelines ask that an art crop
  name its artist and copyright in the same view: the tile says "Art:
  <artist>" and the footer carries Wizards of the Coast's copyright. Art that
  fails to load (Scryfall's image server down) gives way to a text panel for
  the rest of the visit.
- **Keyword tooltips**: `keywords.json` holds 410 terms (230 keyword
  abilities, 81 keyword actions, 76 ability words, 23 predefined tokens),
  written by hand from the Comprehensive Rules effective 2026-11-06 and
  checked against 13,438 real card texts. 19 everyday verbs (tap, exile,
  sacrifice, ...) have entries but are not underlined. The page finds terms
  with the same rules as a Python reference matcher, verified identical on
  every card text.

### New cards and Game Changers

- **Flags**: a deck row gets `"new": true` when the printing is new to Magic
  (MTGJSON's `isReprint` is not true; MTGJSON leaves false flags out) and
  `"gc": true` when MTGJSON's `isGameChanger` is true. Box cards get the same
  `gc` flag. Both are written only when true. The Game Changer list itself is
  Wizards' (the Commander brackets' Game Changers); MTGJSON carries it.
- **Deck profile**: `crack[<deck>].profile` is `{"new", "new_share", "gc"}`:
  the copies of new cards, the share of the deck's TCGplayer singles value
  they carry (2 decimals, null without a total), and the sorted names of its
  Game Changers. It is written for every deck whose card list the run wrote.
- **Facts on 2026-11-15**: 2,230 of 10,527 deck rows are new cards, a median
  27% of a deck's singles value; 10 decks have none (five 2022 Starter decks
  and five 2026 Foundations Commander decks); 10 Game Changer rows sit in 9
  decks, and 85 box cards are Game Changers.
- **Game Changers do not explain a deck's bracket**: only 9 of 65 B3 decks
  hold one. The page shows them as a fact and links ScryCheck's own
  reasoning, never as the cause of the bracket.
- Box card details are reused from the previous file for up to 28 days, so
  details read before the flag existed were reread once (`CARD_GC_SINCE`,
  the first run on or after 2026-11-15, about 49 MTGJSON set files). Without
  that, 41 Game Changers on bonus sheets (Rhystic Study, Necropotence,
  Vampiric Tutor and others) would have gone unflagged for weeks.

### Card to box index (`box_index.json`)

- **What it is**: which box types can hold a card, so the page can answer
  "Boxes that can hold it" and plan a want list without loading the large box
  files. It is written from the box card lists every healthy run, but is byte
  identical (and so not rewritten) while the odds stay the same; it has no
  `updated_at`.
- **Format**: `{"schema":1, "aliases":{...}, "cards":{...}}`, one card per
  line. A card key is the card name in lowercase letters and digits only (the
  same `norm` key `cards_index.json` uses). Each card lists `in`: `[box file
  stem, kind, finish, chance one pack holds it]`, to 4 significant digits,
  for every kind a `prices.json` box row points at, with a fifth value, the
  expected copies per pack, when that differs from the chance (a pack can
  hold several copies: a Lord of the Rings Jumpstart pack holds 1.6 Plains
  on average over its two printings, while the chance of any is 0.36).
  Without a fifth value the expected copies equal the chance. `aliases` maps the front
  face of a multi face card ("A // B") to its full name key, when that front
  face is not a card key itself.
- **Merging**: several printings of one name in the same file, kind and
  finish (a regular and a showcase printing, say) become one entry with the
  chance `1 - (1 - a)(1 - b)`; the exact chance lies between that and `a + b`,
  under about 1.5% apart at these odds. Their expected copies add up
  exactly. Reversible cards whose MTGJSON name
  repeats the faces ("Blood Crypt // Blood Crypt") are indexed under one copy
  of the faces, so they join the card's other printings.
- **Finish** is the priced finish the box file lists the entry under, so a
  price that appears or goes away can move an entry between finishes.
- **The page** takes the pack count from the box row (`cards_file` plus
  `cards_kind`) and shows `1 - (1 - pack) ** packs` per box. Mystery Booster
  Commander Edition has no MTGJSON pack count, so its entries show the chance
  per pack only.
- **Size**: about 2.25 MB raw (13,513 cards, 39,588 box kind entries, 11,694
  of them with expected copies, and 566 aliases on 2026-11-15). The page loads it only when the staple finder or
  the want list planner asks for it.

---

## Box EV rules

`prices.json` records the rules in `box_ev_basis`:

```
{"prices": "tcgplayer_retail", "bulk_threshold": 1.0, "bulk_value": 0,
 "min_coverage": 0.9, "box_toppers": false}
```

- **What it is**: the expected TCGplayer retail value of the cards in one box,
  counting only cards worth **$1.00 or more** each. Cheaper cards count as $0,
  because they sell only as bulk. Seller fees and box toppers are not included.
- **Per pack**: MTGJSON's booster model (sheet weights times each card's
  TCGplayer retail). Etched and foil only sheets are priced in their own
  finish.
- **Pack count**: read from MTGJSON sealed product contents for the exact SKU
  priced (box topper packs excluded), stored as `packs`. If no SKU matches, the
  set's other MTGJSON boxes of the same kind are used when they all agree. A
  typical count for the kind (`PACKS_BY_KIND`) is never used for an EV: with
  no MTGJSON count the EV is left out and the run logs "no MTGJSON pack count
  ..., EV left out". A set with no MTGJSON booster model yet gets no EV either
  ("MTGJSON TRK has no booster model yet").
- **Coverage**: `ev_coverage` is the share of the estimated value backed by
  real card prices, weighted by value. An unpriced card is guessed from priced
  cards of its rarity on its own sheet, then of its rarity and finish in the
  model, then a fixed prior. The EV is published only at **0.90 or more**.
  March of the Machine's collector box is withheld today (0.65), because 4 of
  its 5 serialized Praetors are unpriced and carry about a third of its value.
- **The honest result**: on 2026-10-30, 67 of 71 box rows have an EV and only
  5 are at or above the box price (Commander Legends: Battle for Baldur's Gate
  collector, Commander Masters play, Marvel Super Heroes Jumpstart, Modern
  Horizons 3 play, Murders at Karlov Manor play). When bulk counted at retail
  and pack counts came from a fixed table, 31 boxes looked like profitable
  cracks. Fewer wins is the correct answer, not a regression. The four rows
  with no EV are March of the Machine collector (coverage), Mystery Booster
  Commander Edition (no MTGJSON pack count) and both Star Trek boxes (no
  booster model yet).
- The page's EV note builds its rules from `box_ev_basis` ("Only cards worth
  $1.00 or more count; cheaper cards count as $0, since they rarely sell."),
  so the text follows the data.
- It is an average over many boxes; any single box varies widely.

### EV spread (what a typical box holds)

- **Method**: for every box row with a published EV, a pack count and a
  booster model, the scraper simulates **10,000 boxes**. Each pack picks a
  layout by its weight; each sheet slot draws its cards with replacement
  when the sheet allows duplicates, else by weight without replacement
  inside that slot; a fixed sheet gives its fixed contents. A card drawn is
  worth its TCGplayer retail in the entry's finish by the very lookup the EV
  uses (outlier guard included) when that is **$1.00 or more**, else $0; an
  unpriced card is $0. Pure Python; about 29 s for all 70 box types locally
  (not yet timed in CI).
- **Seeds**: each box type has its own generator,
  `random.Random(zlib.crc32("<set code>:<kind>"))`, so the same prices always
  give the same figures.
- **Recorded**: the box row's `spread` is `{"p10", "p50", "p90", "boxes"}`,
  rounded to $1 while p90 is under $150, $5 under $1,500, else $10. The box
  file's `kinds[<kind>].spread` holds the mean, p10, p25, p50, p75 and p90 to
  the cent and a 20 bin histogram up to the 99th percentile; the boxes above
  it count in the last bin, so the bins add up to 10,000.
- **The average is not quite the EV**: the EV, the odds and the card to box
  index use the expected copies per slot, while the simulation draws distinct
  cards one by one. The two models give nearly the same mean (a reviewer
  measured a difference of at most 0.28%), and with sampling noise the
  simulated mean was within 1.4% of the EV for all 70 box types on
  2026-11-15. A test fails a box type whose mean is further from the EV
  than 0.5% plus 5 standard errors of its own simulated mean, worked out
  from the box file (1.4% to 12.4% on 2026-11-15). A fixed 3% was inside
  the noise of Hobbit collector boxes, where one $24,500 foil Smaug in 1 of
  500 boxes moves the mean of 10,000 boxes by about 2%, so a one cent price
  change elsewhere failed the test.
- **What the page says**: "Typical box ≈ $89 · 8 in 10 between $56 and $147
  (simulated)", labelled TCGplayer retail before fees, with a small histogram
  and a "How this is worked out" panel. It never shows a chance of profit or
  a break even rate: that false precision was removed from the site before.
- **Day to day**: the same prices always give the same figures, but card
  prices move daily, so the figures move a little from day to day; the page
  does not show spread changes. The spread is skipped when the run's time budget is nearly
  spent (the page copes), and rows carried from an earlier run keep the
  spread they had. Mystery Booster Commander Edition has no EV, so no spread.

---

## Set bundle savings basis

- **Which products are bundles**: a TCGplayer product is attached to a set's
  decks only when MTGJSON's sealed contents list exactly one of each of our
  decks (and at least half our deck names appear), its name passes a same
  release word check, and it is not a premium edition or starter kit. Without
  MTGJSON contents, a count in the name must equal our deck count, or the
  price must fall within 0.5 to 1.3 times the members' total.
  `contents_source` says which test passed (`mtgjson`, `name` or `price`); all
  38 bundles (the 5 Collector's Edition ones included) are `mtgjson` on the
  2026-11-14 files.
- **Collector's Edition bundles**: each set with Collector's Editions also
  has a case or display of them (Warhammer 40,000 272322, Modern Horizons 3
  541202, FINAL FANTASY 618912, Marvel Super Heroes 675636, Star Trek
  706181). It is its own bundle, id `<set>-collectors-edition-bundle` with
  `edition: "collector"`, matched only to a product that says Collector's
  Edition and whose MTGJSON contents are all Collector's Edition decks, and
  compared against the Collector's Edition entries. A regular bundle still
  never takes a premium product, so there are 38 bundles. The Limit Break
  Game Edition case (656733) holds four copies of one deck, not one of each
  deck of the set, so it is not tracked.
- **Savings**: `individual_total` is the sum, over the set's decks, of each
  deck's cheapest price a buyer can pay today: TCGplayer (Market, or the
  lowest listing when Market sits below every listing) or Card Kingdom when
  in stock (`individual_basis: "cheapest_payable"`). `savings` is that total
  minus the bundle's own payable price (its lowest listing when its Market
  sits below every listing), recorded only when positive. `components` lists
  the deck, vendor, price and `kind` (Market, lowest listing, Mid, or in
  stock) behind each part.
- The page shows the bundle at that same payable price, with Market as a note
  when the two differ, so the headline, the saving and its basis follow one
  rule.
- The page shows "saves $X" only when the saving rounds to at least $0.01,
  with the basis beside it. On 2026-10-30, 24 of 33 bundles show a saving.
- Example: the Star Trek Commander Deck Case (MTGJSON's Set of 4) is $223.61
  at TCGplayer Market, which is the price you can pay (its lowest listing,
  $215.00, is below Market). Its four decks at their cheapest payable prices
  (TCGplayer Market $64.96, $64.87 and $69.94, Card Kingdom in stock $64.99)
  total $264.76, so it saves $41.15.

---

## Box only sets

Boxes are priced for every set that has a deck in the catalog, plus the sets
in `BOX_ONLY_SETS` in `scrape_prices.py`: draftable sets worth tracking that
have no Commander precon of ours.

| Set | TCGplayer group | `set_release` | Rows on 2026-10-30 |
|---|---|---|---|
| The Hobbit | 24683 | 2026-08-14 | Play $129.07 (EV $63.33, 30 packs; CK $179.99), Collector $621.92 (EV $489.64, 12 packs; CK $999.99) |
| Mystery Booster Commander Edition | 24777 | 2026-10-19 | Booster Display $364.83 (no EV: MTGJSON has no pack count yet; no Card Kingdom listing) |
| Assassin's Creed | 23446 | 2024-07-05 | Collector $554.94 (EV $321.25, 12 packs; CK $749.99) |

- A box only set is matched like any other (its own main TCGplayer group, Card
  Kingdom by edition and kind), and its history is kept and pruned the same
  way. Removing a set from the list drops its box rows and, on the next run,
  its box history.
- Assassin's Creed had been on the page since July through two catalog
  entries that turned out to be products that never existed. Removing those
  entries would have dropped its real collector box and 32 days of history, so
  it is listed here instead and its history was carried over.
- Mystery Booster Commander Edition carries "Commander" in its name, so it is
  also in `DRAFTABLE_COMMANDER`; otherwise the main group matcher would skip it
  as a precon group.
- `set_release` is MTGJSON's release date for the set (matched by set code,
  else by name), else the later of the TCGplayer group's `publishedOn` and the
  box SKUs' presale release date. `publishedOn` can be a placeholder: for
  Mystery Booster Commander Edition it says 2026-10-01, but the product came
  out on 2026-10-19. The page prints the month under a box only set's name
  ("Oct 2026"), or the preorder text when the date is in the future.
- **Order on the page**: box sets are ordered by the newest deck release in the
  set, else by `set_release`, newest first. Today that is Star Trek (its decks'
  2026-11-13), Mystery Booster Commander Edition, Reality Fracture, and so on
  down to The Hobbit and, further down, Assassin's Creed.

---

## Preorders

A deck whose `releaseDate` is after the visitor's local today is a
**preorder**. The four Star Trek Commander decks (Federation Fleet, Landing
Party, Klingon Fury, We Are the Borg; TCGplayer group 24770 "Commander: Star
Trek"; release 2026-11-13; MSRP $74.99) were the most recent ones. Their
Collector's Editions are catalog entries of their own (see
[Premium editions](#premium-editions-collectors-and-game-editions)).

- **Prices**: vendors list preorders, so they are priced and recorded in
  history like any deck (TCGplayer Market $66.67 to $72.62 on 2026-10-30; Card
  Kingdom $64.99 to $74.99, two in stock). The Star Trek Deck Case is attached
  as their set bundle, and the Star Trek play and collector boxes are priced.
- **What is absent until upstream catches up**: MTGJSON has no decklists for
  them yet, so no crack value, chase cards or staple finder entries; MTGJSON
  has no Star Trek booster model, so no box EV; ScryCheck has no pages, so no
  power score. Each appears on the first run after its source publishes, with
  no catalog edit except adding the ScryCheck fields.
- **On the page**: the card is labelled clearly (for example "Preorder ·
  releases Nov 13"), and the deck is kept out of Deal of the Day, the best
  discount stats, buy signals and low badges, because a preorder price is
  not a discount on a released product.

---

## ScryCheck

`powerScore` (0 to 10) and `powerBracket` (B1 to B5) in `decks.json` were
regenerated from one ScryCheck snapshot on 2026-10-07, and `scryCheckSlug`
links each card to its ScryCheck page. They are **automated estimates**; the
page says so and links ScryCheck's own [accuracy notes](https://scrycheck.com/about).
The older `power` key (on 111 decks) is no longer read by anything.

ScryCheck has no page yet for the four Star Trek decks (their
`scryCheckSlug` URLs return 404 on 2026-10-30), so they carry no
`powerScore` or `powerBracket`. The page treats a missing score as "not
published" and still renders the card. Add both fields once ScryCheck
publishes them.

---

## The deck catalog (`decks.json`)

Hand maintained, newest release first, except that each premium edition
follows its regular deck (so limit-break-game-edition, 2025-12-05, sits
after limit-break-collectors-edition, 2025-06-13); 142 decks in 35 sets on
2026-11-28.
Fields:

| Field | Meaning |
|---|---|
| `id` | URL safe slug; never reused |
| `name`, `set`, `setType`, `releaseDate` | Exact product name as Wizards and the vendors list it, its set, and the US release date |
| `colors` | Color identity of the command zone, in WUBRG order |
| `commander` | The deck's **face commander as Wizards presents it** (box front, product page or decklist text). Use the MTGJSON commander zone only when Wizards does not single one out |
| `partner` | Only a true second commander in the command zone (today: the three Doctor Who decks and Frodo with Sam) |
| `altCommanders` | Optional list of the box's other foil cards that can lead the deck, in deck order (MTGJSON `isFoil` plus `leadershipSkills.commander`, excluding Backgrounds and plain planeswalkers) |
| `desc` | One line description, checked against the cards' oracle text |
| `msrp` | US MSRP in dollars; drives the discount math, never 0 |
| `powerScore`, `powerBracket`, `scryCheckSlug` | ScryCheck data (above) |
| `formerIds` | Optional ids the deck had before a rename; the scraper moves their history and the page moves saved user data |
| `edition`, `regularId` | Only on a premium edition, always as a pair: `edition` is `collector` or `game`, `regularId` the regular deck of the same set it is an edition of (below) |

Known cases where the face commander differs from MTGJSON's commander zone:
turtle-power (Leonardo, the Balance; the zone holds Heroes in a Half Shell) and
the-fantastic-four (Mister Fantastic; the zone holds Invisible Woman).

The old hand typed price keys (`currentPrice`, `priceSource`, `priceDate`,
`singlesValue`) are gone from every entry: live prices come only from the
scraper.

**MSRPs**: Wizards figures back Star Trek ($74.99, from the Wizards Star Trek
buyers guide), Foundations Commander Decks, Reality Fracture, Marvel Super
Heroes, Secrets of Strixhaven, TMNT, Lorwyn Eclipsed, Edge of Eternities,
Final Fantasy, Tarkir: Dragonstorm and Aetherdrift. Decks released before
Foundations (2024-11-15) keep the catalog's long standing figures as they
are, with no estimate label; tracing them to Wizards sources is deferred.

### Premium editions (Collector's and Game Editions)

Some decks also come as a premium version at a higher price. Each is its own
catalog entry, placed after its regular deck, priced, charted and listed like
any deck. Checked on 2026-11-28 in MTGJSON's DeckList, the Card Kingdom
pricelist and TCGplayer (TCGCSV): no other set in the catalog has one.

| Set | Decks with a Collector's Edition | Release | MSRP (Wizards) |
|---|---|---|---|
| Warhammer 40,000 Commander | Forces of the Imperium, Necron Dynasties, The Ruinous Powers, Tyranid Swarm | 2022-10-07 | not published |
| Modern Horizons 3 | Creative Energy, Eldrazi Incursion, Graveyard Overdrive, Tricky Terrain | 2024-06-14 | not published |
| Commander: Final Fantasy | Revival Trance, Limit Break, Counter Blitz, Scions & Spellcraft | 2025-06-13 | $149.99 ([Collecting FINAL FANTASY](https://magic.wizards.com/en/news/feature/collecting-final-fantasy)) |
| Marvel Super Heroes | Avengers Assemble, Wakanda Forever, The Fantastic Four, Doom Prevails | 2026-06-26 | $159.99 ([buyers guide](https://magic.wizards.com/en/news/feature/marvel-super-heroes-buyers-guide)) |
| Star Trek | Federation Fleet, Klingon Fury, Landing Party, We Are the Borg | 2026-11-13 | $159.99 ([buyers guide](https://magic.wizards.com/en/news/feature/star-trek-buyers-guide)) |

- **Collector's Edition**: id `<regular id>-collectors-edition`, name the
  regular name plus " Collector's Edition", `edition: "collector"`. Wizards
  says each holds the same 100 cards as the regular deck, every one foil
  (surge foil, ripple foil for Modern Horizons 3); MTGJSON's files agree card
  for card, so the power fields are copied from the regular deck, and its
  own file gives the foil printings the singles value prices. Its `desc` says
  what is different, never a copy of the regular text.
- **Game Edition**: `limit-break-game-edition`, "Limit Break Game Edition",
  `edition: "game"`, released 2025-12-05, MSRP $99.99 (Wizards'
  [Collecting FINAL FANTASY](https://magic.wizards.com/en/news/feature/collecting-final-fantasy)
  and the WPN product record). Wizards says its Limit Break deck is
  mechanically identical to the original, sold with a traditional foil
  Cloud, Midgar Mercenary promo card and a code for the FINAL FANTASY VII
  video game. MTGJSON has no decklist of its own (its sealed product holds
  the regular deck plus the promo and the code), so it uses the regular file
  and the regular power fields. **Its card list and singles value are the
  regular deck's: the promo card and the game code are not in them**, and
  its `desc` says so.
- **MSRP**: only Wizards figures (buyers guides, the Collecting FINAL FANTASY
  article, each confirmed by the WPN product record). Wizards published
  none for the 8 Warhammer 40,000 and Modern Horizons 3 Collector's
  Editions, so those entries have no `msrp` (the schema allows that for
  editions only); the page says "MSRP not published by Wizards" and leaves
  them out of every MSRP based figure. The Amazon preorder figures some
  press reported are not used. Wizards priced none of the five cases or
  displays.
- **Matching**: see [TCGplayer](#how-decks-and-boxes-are-matched), [Card
  Kingdom](#card-kingdom), [MTGJSON](#mtgjson) and
  [Set bundles](#set-bundle-savings-basis); each edition matches only its own
  products, and every regular deck's output stayed the same when they were
  added (checked on the same cached inputs).
- **Singles totals** follow the vendor coverage rule (see [MTGJSON](#mtgjson)):
  a vendor that prices under 90% of the cards gets no total, which on the
  2026-11-14 files leaves ten Collector's Editions with one vendor's
  singles value. Their cards are counted only in the deck's foil finish,
  never at a nonfoil price.
- **Tests**: `edition` and `regularId` come as a pair; `regularId` names a
  regular deck of the same set; at most one edition of each kind per deck;
  the id and name carry the edition's suffix; colors and commanders are the
  regular deck's; each listing carries its own edition's mark and no other.
  Price checks measured on regular decks (the medians) count regular decks
  only, and the editions get bands of their own, set from measured data:
  a Collector's Edition costs 1 to 9 times its regular deck sealed (1.20 to
  5.08 in the weekly TCGplayer history since release) and 1.3 to 12 times as
  TCGplayer singles; the Game Edition stays within 0.8 to 4 times the
  regular deck sealed (1.11 to 1.97 at TCGplayer since release), and its
  crack entry must equal the regular deck's. Sealed, a price under the
  bottom of its band fails only when every vendor that prices both shows
  it; one vendor alone is a note, since a wrong match is caught by the
  listing marks. A deck's card list must hold its commander and alternate
  commanders from `decks.json`; a Collector's Edition list must come from
  a Collector's Edition decklist with every row foil, and a regular deck's
  never from one. A foil row links to TCGplayer's separate surge or ripple
  foil product when MTGJSON names one (`tcgplayerAlternativeFoilProductId`),
  since that is the product whose price it shows.
- **Weekly history**: their `history_long.json` series were backfilled from
  the stored archives (see [Long price history](#long-price-history-history_longjson)).

**When adding a deck**: take the name, date and MSRP from Wizards; the face
commander from the box front or product page; `partner`, `altCommanders` and
`colors` from the MTGJSON deck file. Run `python3 test_data_integrity.py
--pending-scrape` before the next scrape. Some set names keep a suffix
("Aetherdrift Commander", "Bloomburrow Commander", "Strixhaven: School of Mages
(Commander 2021)") because the scraper matches TCGplayer groups and boxes by
set name; leave them.

---

## Price history (`prices_history.json`)

- **Window**: 90 calendar days, plus one carry in entry per series (the price
  in force when the window opens). An entry is written only when a price
  changes; a same day rerun merges into that day's entry.
- **Deck entries** `{date, tcg, ck, best}`: `tcg` is TCGplayer Market, `ck` is
  recorded only while Card Kingdom has stock, and `best` is the lower of the
  two, so it is never a sold out Card Kingdom price. It is not always a price
  you can pay that day: TCGplayer Market can sit below every listing (on
  2026-10-30 necron-dynasties ends at $281.02 while its cheapest listing is
  $300.00). A bare `{date}` entry means
  neither vendor had a tracked buyable price from that date. A vendor whose
  fetch failed carries its value in force into a new entry instead of
  dropping out.
- **Box entries** `{date, price, kind}` under `"<set>::<type>"`. Entries of a
  kind the row no longer shows are archived under `"<set>::<type>@<kind>"`, so
  a switch from Set to Draft Booster never splices two products into one line
  (8 sets switched on 2026-06-24; the Commander 2021 play box restarted as a
  Draft Booster series).
- **Renames and removals**: series under a `formerIds` id merge into the
  current id. Series of decks no longer in `decks.json`, and box series of
  sets in neither `decks.json` nor `BOX_ONLY_SETS`, are dropped.
- **Format**: standard JSON, one series per line, so merge conflicts stay
  local. NaN and Infinity are refused on write and read as missing.
- **A corrupt history stops the run** (exit 1) instead of being replaced with
  one day. To recover, restore the last good copy from git
  (`git checkout <commit> -- prices_history.json`) and rerun.

### One off corrections (`migrations`)

Each runs once and is recorded by name in `migrations`:

- `ck_sold_out_2026_10` and `ck_sold_out_2026_10b`: until October the history
  recorded Card Kingdom prices on days it was sold out, drawing flat `best`
  lines nobody could pay. `CK_SOLD_OUT_2026` in `scrape_prices.py` holds each
  deck's sold out days, read from the git history of `prices.json` (the last
  run of each UTC day) from `CK_SOLD_OUT_FROM` (2026-06-20, the first run with
  stock counts) to `CK_SOLD_OUT_THROUGH` (2026-10-30, the last run of the old
  scraper on main). The rebuild replays each deck series from the prices in
  force each day, without `ck` on sold out days. The table was first read up
  to 2026-10-08 (`ck_sold_out_2026_10`); the old scraper kept writing sold out
  prices on main until this change replaced it, so the table was read again up
  to 2026-10-30, and a history that already had the first migration gets
  `ck_sold_out_2026_10b`: `CK_10B_IN_STOCK` puts back in stock prices the first
  pass left out, then the rebuild runs again from 2026-10-08. Run on main's
  history as of 2026-10-30, the two together rebuild 73 deck series, so 3088
  sold out deck days no longer count a CK price. The scraper also reads the
  stock in the previous run's `prices.json` for that run's date and warns
  about any later date it cannot check. The table can go once its dates leave
  the 90 day window (after 2027-01-28).
- `bad_points_2026_10`: drops values under 0.4 times their series median, plus
  `KNOWN_BAD_HISTORY` (the peace-offering-woe CK series, which was really the
  Bloomburrow deck). On the canonical history it removed nothing: the outliers
  it targeted were Zulus and Mana Pool values already stripped on 2026-10-07,
  and peace-offering-woe left the catalog.

---

## Long price history (`history_long.json`)

One TCGplayer Market price a week for every deck, box type and set bundle,
from 2024-02-09 on, beside the 90 day daily history. Card Kingdom has no long
history: its pricelist only ever gives today's prices.

- **Source**: TCGCSV keeps a daily archive of its TCGplayer prices from
  2024-02-08 on (its [FAQ](https://tcgcsv.com/faq) and
  [docs](https://tcgcsv.com/docs)). For the backfill, one archive a week was
  downloaded once: 145 archives, 2024-02-08 to 2026-11-12 (486.6 MB in all),
  kept outside the repository in `~/precon-tracker-backups/tcgcsv-archive/`
  and never downloaded again. Downloads ran one at a time with the scraper's
  own TCGCSV User Agent, at least 2 s apart; after one HTTP 429 at that pace
  (about 72 downloads in), later downloads ran 10 s apart. Products are
  matched by their current TCGplayer product id from `prices.json`.
- **Format**: `{"schema":1, "source": ..., "series": {"deck:<id>": [[date,
  price], ...], "box:<set>::<type>": [...], "bundle:<id>": [...],
  "gundam:<id>": [...]}}`, one series per line, keys sorted, dates
  ascending, prices in dollars to cents. The Gundam series are described
  under [Gundam Card Game](#gundam-card-game-gundamjson).
  226 series and 26,447 points on 2026-11-15: about 573 KB raw, 134 KB
  gzipped. It grows by about 4.9 KB a week. The page loads it only when a
  chart opens.
- **Dates are archive day + 1**: the archive of day D is dated D + 1, so the
  backfilled points fall on Fridays. The daily run (scheduled 01:23 UTC)
  reads the snapshot TCGCSV built the evening before, so this matches the
  dates of `prices_history.json`: of 2,319 points that overlap the daily
  history, every point on 15 of the 17 weekly dates is equal.
- **Late runs**: the other two dates, 2026-08-28 and 2026-10-30, differ
  because the daily run on those days started after TCGCSV's 20:05 UTC
  build and read that day's snapshot. A point the daily run adds on such a
  day is likewise one snapshot later than its date says, so a weekly point
  can differ from the daily history's value for its date.
- **Gaps**: weeks when TCGplayer had no Market price for a thinly traded
  product have no point (17 gaps of 14 days, 7 of 21, one of 28 and one of
  49 among 26,221). They are real gaps in TCGplayer's data, to be drawn as
  gaps, never interpolated. Many series start with presale prices weeks
  before release.
- **Daily extension**: on healthy runs the scraper adds a point for every
  product with a Market price once its last point is at least 7 days old.
  Carried box rows and Low or Mid fallbacks are not recorded. Series of decks
  renamed with `formerIds` move to the new id; series of decks and box sets
  that left the catalog are dropped. A file that exists but cannot be read
  is left as it is with a warning, never replaced (restore it from git).
- **Product switches are only warned about**: a series has no product id, so
  if the TCGplayer product behind a box type or bundle changes, the run logs
  a warning and the series would join two products until the backfill is
  rerun from the stored archives. It has happened once, to the Strixhaven
  play box on 2026-10-30.
- **Rebuilding it**: `python3 -I history_long.py backfill --archives
  ~/precon-tracker-backups/tcgcsv-archive --out history_long.json` reads
  only the stored archives (it never opens a network connection) and gives a
  byte identical file.
- **Adding products later**: `--prices` takes a prices file that holds only
  the new products' records, so only their series are built and every other
  series is kept as it is. The 20 Collector's Editions and their five
  bundles were added that way on 2026-11-28, and then the Limit Break Game
  Edition from a file holding only its TCGplayer record (product 656732):
  `python3 -I history_long.py backfill --archives
  ~/precon-tracker-backups/tcgcsv-archive --prices <that file> --decks
  decks.json --out history_long.json`. It read the 147 stored archives
  (2024-02-08 to 2026-11-26, no download) and wrote 60 weekly points from
  2025-10-10 (presale) to 2026-11-27; the other 251 series stayed byte
  identical.

---

## Gundam Card Game (`gundam.json`)

Added 2026-12-16. Beside the Magic precons, the tracker prices the English
Gundam Card Game: the 14 starter decks (ST01 to ST14, of which ST09 is an
Ultimate Deck) and 8 booster boxes (GD01 to GD07, and the extra booster
EB01). The page switches between Magic and Gundam; this section covers the
data. Phase 5 of the scraper (`gundam.py`) does the work.

- **Sources**: TCGplayer only, through [TCGCSV](https://tcgcsv.com/)
  category 86 (the same free mirror and access as for Magic, see
  [TCGplayer (via TCGCSV)](#tcgplayer-via-tcgcsv)), and Bandai's English
  product pages ([gundam-gcg.com/en/products](https://www.gundam-gcg.com/en/products/))
  for names, release dates and MSRPs. Card Kingdom sells no Gundam product
  (its sealed and singles pricelists hold none: the copies of 2026-11-14
  and 2026-12-02 checked on 2026-12-16), so Gundam has no Card Kingdom
  price, no buylist and no sell figure. US prices only.
- **Catalog**: `gundam.json`, kept by hand and checked by
  `gundam.schema.json` and the catalog tests before every scrape. Each
  product has `id` (`gundam-` plus the code in lower case), `code`, `kind`
  (`starter`, `ultimate` or `box`), Bandai's `name` and `releaseDate`,
  `msrpSource` (the product's Bandai page, required), its MSRP once Bandai
  publishes one (a deck's `msrp`; a box's `packs` and `packMsrp`, the box
  MSRP being packs times packMsrp; left out until then, and the page then
  shows no MSRP figures), a deck's `colors` in Bandai's names and order (Blue, Green, Red,
  White, Purple), `tcgplayer` (`groupId`, `productId`) and, where
  verified, a `decklist`. Newest release first, decks before boxes of the
  same day. Left out for now: Edition Beta (group 24193), the SC01 Deck
  Build Box (24767), promos and tokens. Bandai's list also shows ST15
  Unicorn Awakening (2027-04-16, $39.99) and EB02 Cosmic Crisis
  (2027-02-26); neither has a TCGCSV group yet.
- **MSRPs** (Bandai's English pages, read 2026-12-16): ST01 to ST04
  $11.99; ST05 to ST08 and ST10 to ST14 $15.99; ST09 Destiny Ignition
  $39.99 (a 50 card deck, 22 extra cards and 6 dice); a booster pack $4.99
  in every set, EB01 included. Bandai's English pages give no pack count
  per box: 24 is the count US retailer listings give (Target for the GD01
  box; Miniature Market, Toywiz and Total Cards for EB01). The Asia
  English pages describe other packs (6 cards plus 1) and are not used.
- **Decklists and counts**: Bandai publishes no per card counts. A deck
  gets a `decklist` only when two independent community decklists agree on
  every count, add up to 50 and match Bandai's kinds by rarity (2 Legend
  Rare and 14 Common where Bandai prints the block, TCGplayer's rarities
  otherwise). 13 of the 14 starters are verified, checked 2026-12-16: ST01
  to ST04 from Gamepedia and Cardsrealm, the others from exburst.dev, the
  wikiwiki.jp fan wiki (with its Bandai style count graphics), Gamepedia
  and Cardsrealm; each deck's `sources` lists the pages. ST05 to ST08 each
  hold one reprint from an earlier starter (ST01-014, ST03-013, ST05-014,
  ST02-014), which TCGplayer lists as a product of the newer deck's group.
  ST10's own Resource, EX Base and EX Resource cards (R-041, EXB-003,
  EXR-003) sit outside the 50 and are left out. ST09 has no decklist: its
  72 cards make two legal 50 card decks (Purple plus Red, or Purple plus
  White) and which one ships ready to play is not confirmed, so it gets
  its price and history only; its `colors` are those of every card it
  ships.
- **Sealed prices** (`prices.json` `gundam.products[id]`): `price`,
  `price_low`, `price_market`, `price_source`, `url`, `status`. `price`
  is what a buyer pays, by the Magic rule (`tcg_pay_price`): TCGplayer
  Market, or the lowest listing when Market sits below every listing or
  there is no Market; `price_source` says which (`Market` or
  `Lowest listing`). `price_market` and `price_low` are TCGplayer's own
  two figures; Mid is not used. `status` is `ok`, `no-price` (TCGplayer
  has neither figure) or `unavailable` (the group could not be read and
  nothing recent enough could be kept). `url` is
  `https://www.tcgplayer.com/product/<productId>`. On 2026-12-16 all 22
  were priced, ST03 at its lowest listing ($53.00, Market $52.27).
- **Singles value and card lists**: each deck with a decklist gets
  `gundam.crack[id]` (`tcg`, `card_count`, `priced`, `missing`,
  `top_cards`, `levels`, `types`, `colors`, `cards_file`) and
  `cards/gundam/<id>.json`. A card number is its base printing (a rarity
  without "+"; LR+, C+ and the like are parallel prints, never in a
  starter deck), looked up in the deck's own TCGplayer group first, else
  in the group of the card's set. Its price is that product's TCGplayer
  Market price (Normal or Holofoil, whichever the printing has); a card
  without one is unpriced. `tcg` is the sum only when the priced copies
  are at least 90% of the deck (the Magic vendor coverage rule).
  `top_cards` are the four dearest cards; `levels`, `types` and `colors`
  count copies (the level curve and the deck's make up). The card file
  has the header keys `product_id`, `name`, `code`, `updated_at`,
  `sources` (the decklist's) and `totals` (`tcg`), then one card per line
  (`number`, `name`, `type`, `color`, `level`, `cost`, `ap`, `hp` as
  TCGplayer gives them or null, `rarity`, `qty`, `tcg_id`, `bandai`: the
  card's Bandai page), then the parallel price lines (`[tcg]` per card),
  like the Magic card lists.
- **Images and card text**: Bandai's card images carry a SAMPLE watermark
  and Bandai's site forbids copying its images and text, so the site shows
  no Gundam card image and no rules text. Each card row links to Bandai's
  card page (`https://www.gundam-gcg.com/en/cards/detail.php?detailSearch=<number>`)
  and to its TCGplayer product. The details a row keeps (name, type,
  colour, level, cost, AP, HP, rarity) are TCGplayer catalog fields read
  through TCGCSV.
- **Daily history**: `prices_history.json` `gundam` holds one series per
  product under the deck rules: `{date, tcg, best}` with TCGplayer Market
  only, 90 days plus a carry in entry, an entry only when the price
  changes, and a bare `{date}` once TCGplayer has no price at all. A
  carried or unavailable product, or a day with only a lowest listing,
  adds nothing. After the trim a series is cleaned again, so a bare
  `{date}` never opens it and a series of markers only goes (what the next
  load does to a Magic deck series).
- **Weekly history**: `history_long.json` `"gundam:<id>"`, one Market
  point a week dated archive day plus one, like the Magic series. It was
  backfilled once on 2026-12-16 from the Gundam price files of the 95
  stored weekly TCGCSV archives (2025-02-06 to 2026-11-26, extracted once
  into `~/precon-tracker-backups/next-updates/gundam/archive86`; nothing
  downloaded): 21 series and 1,035 points (GD07 had no Market price yet),
  every point checked against its archive file, the Magic series byte
  identical. Later the same day the archives of 2026-12-03 and 2026-12-10
  were downloaded (once each, stored with the others, Gundam files
  extracted into the same folder) to fill the three weeks before the first
  daily run: 22 series and 1,079 points, each checked the same way. The
  live weekly point of 2026-12-16, five days after the last archive point,
  gave way to it, so the Gundam series stay on the Magic series' weekly
  grid; that price remains in the daily record. Command: `python3 -I
  history_long.py backfill --extracted <that folder> --category 86 --gundam
  gundam.json --first 2025-02-06 --out history_long.json`. The daily run
  extends the series like the Magic ones.
- **The run**: Phase 5 comes after every Magic phase and card list, so it
  never takes run time from them. It reads the prices of every catalog
  group and the products of the groups that hold decklist cards, one
  request a second (35 requests on 2026-12-16). A group that cannot be
  read keeps its products' previous values (`carried_from`, at most 3
  days), then they are `unavailable`; a deck keeps its previous singles
  value and card file the same way. If `gundam.py` itself fails, or its
  block holds a value `prices.json` cannot carry, `gundam_fallback` in the
  scraper (which needs no `gundam.py`) leaves exactly that outage result,
  reading `gundam.json` with plain JSON, and deletes the card files the
  written block no longer points at. No `gundam.json` turns Gundam off:
  its prices block, daily and weekly series and card files go. An
  unreadable one keeps the previous Gundam data, with warnings. A TCGCSV
  price of $100,000 or more is a placeholder listing and reads as no
  price. No Magic output changes: two offline runs of the scraper on the
  same inputs, before and after this change, wrote identical Magic files,
  and so did every Gundam failure tried (TCGCSV's Gundam data down, a
  broken `gundam.py` for 1, 4 and 30 days, a missing or broken catalog,
  placeholder and overflowing prices, a colour edit).
- **Checks**: the catalog tests (schema, ids, kinds, `msrpSource` and any
  MSRP, decklists of 50 unique numbers with two sources, colours); the
  `gundam` block's schema, price rule and urls; card files lined up with
  their price lines and adding up to their entries, holding the catalog
  decklist, with the catalog colours; history keys and values against the
  live prices; the weekly series; plain text. They are strict in plain
  mode, in `validate.yml` (`--catalog`, `--pending-scrape`) and under
  pytest. A Gundam check never fails the Magic commit or stops the scrape:
  with `--gundam-advisory` a failing Gundam check is a `::warning::`;
  `--gate` implies it, and the scrape job passes it to its `--catalog`
  step. Checks of files Magic shares (the `prices.json` schema, the weekly
  history, the plain text check, the drift check against the last run)
  are split, so the Magic part stays strict and never reads Gundam data
  or `gundam.json`. Under 75% of the products priced this run only warns
  (`gate_gundam_coverage`), and a sealed price outside 0.1 to 25 times its
  MSRP is a note.

## LEGO sets (`lego.json`)

Added 2026-12-18. A third tab beside Magic and Gundam: every regular LEGO
set since 2020, with its picture, LEGO's US retail price and what it sold
for new on BrickLink over the last six months. `lego.py` writes
`lego.json` in its own job of the scrape workflow (`lego`), so it shares no
run time, package or failure with the Magic and Gundam scrape: the commit
job waits for it but commits without it, and a `lego.json` that fails its
checks is left out while the Magic data still commits.

- **Why these sources.** TCGplayer sells no LEGO: none of TCGCSV's 95
  categories is LEGO (checked 2026-12-18). LEGO.com has no public API, and
  scraping it is the kind of access this project refuses (see Amazon
  below). BrickLink is the LEGO Group's own marketplace and has an
  official API with a price guide; Brickset has an official API with the
  set catalog, pictures and LEGO's retail prices.
- **Catalog** (Brickset API v3, `getSets`, 500 sets a call, one year at a
  time from `startYear` to next year: about 20 of the key's 100 calls a
  day). `lego.config.json`, kept by hand, decides what counts: category
  `Normal`, year from `startYear` (2020), at least `minPieces` (25)
  pieces, not an `excludeThemes` theme (minifigure packs, gear, books,
  promotional, Duplo and the like) and not an `excludePackaging` kind
  (polybags, foil packs). Each set keeps its number and variant (`id`,
  like `10305-1`), name, year, theme (the page calls it the product line),
  subtheme, pieces, minifigures, LEGO's US retail price
  (`LEGOCom.US.retailPrice`, `rrp`), launch and exit dates, whether it is
  released, and Brickset's two picture URLs (`thumb` 240 px for tiles,
  `img` for the open set; only `https://images.brickset.com/sets/...`
  is kept). A Brickset failure keeps the previous catalog (`catalog.carried`).
- **Universe.** The story world, for the Universe filter, from
  `lego.config.json` `universes`: the first universe whose `match` equals
  the theme or subtheme, else whose `names` appears in the set name as
  whole words, else "LEGO original". So a Star Wars BrickHeadz figure is
  Star Wars in the Universe filter and BrickHeadz in the Product line
  filter. Edit the table to add a universe or fix a miss.
- **Size** (page only): Small under 300 pieces, Medium 300 to 999, Large
  1,000 to 2,999, Huge 3,000 and up.
- **Status** (page only, from the dates on the reader's day): Coming
  (not released, or launch ahead), Retired (exit date passed), Retiring
  (exit date within six months; Brickset's date, so it can move), else On
  sale.
- **Prices** (BrickLink API, `GET /items/SET/<id>/price?guide_type=sold&
  new_or_used=N&country_code=US&currency_code=USD`, OAuth 1.0 HMAC-SHA1):
  `bl.avg`, `bl.min` and `bl.max` are BrickLink's average, lowest and
  highest price of the last six months of new sales by US stores, before
  shipping; `bl.sales` how many times it sold and `bl.units` how many sets.
  A set nobody sold has `sales` 0 and no prices. One call a set, three at a
  time, sets on sale first, then retired ones, each newest first; unreleased
  sets are not priced; `bricklinkDailyBudget` (4,500) caps the calls, and
  the sets past it are listed in `prices.note` and show their retail price
  only. BrickLink is commonly said to allow 5,000 calls a day (not
  confirmed from BrickLink's own pages, see below). A refused key, BrickLink
  answers HTTP 200 with `meta.code` 401 (seen 2026-12-18), stops the run
  with no BrickLink figure at all.
- **No carrying, no history.** Every BrickLink figure in `lego.json` was
  fetched by the run that wrote it; the page shows them only while
  `prices.fetched_at` is under 24 hours old, and no BrickLink price history
  is kept, so a LEGO set has no chart and the movers ticker hides on the
  LEGO tab. Reason: excerpts of BrickLink's API Terms of Use say shown data
  may not lag BrickLink's site by more than 24 hours and caching is limited
  to what is reasonable. The full terms could not be read from here
  (BrickLink's site sits behind a CAPTCHA and its help center refused the
  request, 2026-12-18), so the owner should read them when registering and
  this section should be updated with what they say.
- **Keys** (GitHub repository secrets, only on the `lego` job's fetch step):
  `BRICKSET_API_KEY` (request at brickset.com, Tools, Web services; 100
  calls a day to start, and Brickset asks to be contacted when a site goes
  into production); `BRICKLINK_CONSUMER_KEY`, `BRICKLINK_CONSUMER_SECRET`,
  `BRICKLINK_TOKEN`, `BRICKLINK_TOKEN_SECRET` (BrickLink, API registration
  under your account; BrickLink issues tokens per IP address, and GitHub's
  runners change IP, so the token's IP and mask are both 0.0.0.0, which
  community guides report works). Without the Brickset key nothing is
  written; without the BrickLink keys the catalog is written with no prices.
- **Brickset's terms**: the API "cannot be used to create 'copycat'
  websites". The tab shows a set's name, picture, theme, pieces and retail
  price beside its prices, and links each set to its Brickset page.
- **Pictures**: Brickset's image server, linked directly (the CSP allows
  `https://images.brickset.com`); a picture that fails gives way to the set
  number. The pictures are the LEGO Group's; the footer carries the LEGO
  trademark notice.
- **Checks**: `test_lego.py` (offline; in `validate.yml` and twice in the
  `lego` job): OAuth signing against the published OAuth 1.0a worked
  example, the config filters, universes, BrickLink parsing with the
  example from BrickLink's manual, the budget, a Brickset outage, refused
  keys (both shapes), no keys, no secret in the file, and the shape of
  `lego.json`. The commit job checks the file again with the standard
  library before placing it.

---

## Share links and what stays in your browser

- **Share links**: `?deck=<id>` opens that deck's card list, and
  `?deck=<id>&view=chart` its price chart; `?box=<stem>:<kind>` opens a box
  type's card list, where `<stem>` is the name of its box card file
  (`cards/boxes/<stem>.json`, so `?box=fin:play`), and `&view=chart` its
  chart; `?card=<key>` opens "Where to get" for a card, by its index key
  (lowercase letters and digits). Renamed decks resolve
  through `formerIds`; an unknown id shows a short notice instead of a blank
  page. Every card list and chart has a "Copy link" button, and Back closes
  a dialog opened this way. The filter parameters keep working as before.
- **Deck tools**: "Copy decklist" copies plain text ("1 Card Name" per line,
  commander first). "Commander page on EDHREC" links
  `https://edhrec.com/commanders/<slug>`, built from the face commander's
  name, and "Find combos on Commander Spellbook" opens its find my combos
  page, where the visitor pastes the copied list. The site never fetches
  either site (EDHREC's terms forbid automated queries).
- **Collection**: owned decks stay in `precon-owned`; quantities, the price
  paid per copy and how many are opened, for decks, boxes and bundles, are
  in `precon-collection`. Both live only in the visitor's browser storage,
  like the watchlist and price targets. "Back up" saves every key the site
  stores as a JSON file on the visitor's own device
  (`mtg-tracker-backup-<date>.json`); "Restore" reads one back after a
  confirmation and checks every field. Nothing is uploaded anywhere, and the
  backup holds only what the visitor entered. Safari can clear a site's
  storage after seven days of Safari use without a visit; the home screen
  app keeps its own storage, and the page says so.
- **Since your last visit**: computed in the browser from
  `prices_history.json` against the date in `precon-lastvisit`; nothing is
  sent anywhere.

---

## How a run protects the data

- **Budget**: the fetch phases share 15 minutes (`RUN_BUDGET_SECONDS`). A
  server's Retry-After is honoured up to 10 s, and reading one response body
  is capped at 120 s.
- **Circuit breaker**: 5 distinct failing TCGCSV groups (or crack sets) in a
  row end a phase early; one broken group no longer stops it.
- **Carry forward**: if the crack or box phase is cut short or fails, the
  previous run's values are kept for what it missed, marked `carried_from`,
  for at most 3 days. Carried box rows never enter history, and
  `cards_index.json` is not shrunk on such a day.
- **Degraded run**: below 40% of the catalog with a TCGplayer price (57 of 142
  decks), the scraper refuses to overwrite a good `prices.json` or touch
  history. The floor is a share, so shrinking the catalog never blocks later
  runs.
- **No non finite numbers**: upstream values that are not finite count as
  missing, and every writer uses `allow_nan=False`.
- **Gundam apart**: the Gundam phase runs last, under its own circuit
  breaker and the same budget, and a failure there keeps the previous
  Gundam values without changing any Magic output (see
  [Gundam Card Game](#gundam-card-game-gundamjson)).

### CI checks

- `scrape-prices.yml` runs at 01:23 UTC (6:23 PM PDT, 5:23 PM PST), after
  TCGCSV's daily publish, so each history day gets exactly one snapshot even
  when GitHub starts the job hours late. It is two jobs: `scrape` (read only
  token: install, `--catalog`, scraper, gate) hands the data files to
  `commit` (write token, runs no third party code). The commit job accepts
  only the three required files, the two optional ones (`box_index.json`
  under 4 MB and `history_long.json` under 8 MB, each a schema 1 object, kept
  as committed when the artifact lacks them) and the card lists, all as
  strict JSON.
- The gate is `python test_data_integrity.py --gate --previous <last committed
  data>`: every data test, coverage floors, a check that the files come from
  this run, upstream freshness (a TCGCSV older than 3 days blocks the commit; a
  MTGJSON older than 7 days only warns, because crack and EV values carry
  forward), and no sharp drop against the last run. History is compared over
  its last 60 days, so trimming and one off migrations pass. In
  `history_long.json` every series still tracked (a renamed deck under its
  new id) must still be there and start with all of its old points, since
  the daily run only appends; a run that drops or moves series without
  adding a point still saves the file.
- **Coverage floors scale with the catalog**, so adding or removing decks never
  blocks the scheduled runs: TCGplayer and Card Kingdom prices on at least 84%
  of decks, fully priced regular crack entries on at least 90% of released
  regular decks (release date on or before the run; premium editions often
  lack one vendor's total by nature and have their own check), box rows for
  at least 75% of the
  tracked sets that have had boxes (a box series in history or a row this run,
  so Commander only sets never count), and at least 25 `cards_index` cards per
  released regular deck. The tests read
  `BOX_ONLY_SETS` from the scraper, so box only rows and the `booster` kind
  pass.
- **Big moves**: the gate fails if more than 3 decks or boxes (or 3%) move
  over 1.5 times since their previous history entry, or any one over 2.5 times.
  A deck whose previous entry predates its release (a preorder price) is only
  noted, since a whole Commander set can reprice on release day.
  After an intentional matcher fix, run the workflow by hand with
  `allow_price_jumps` (`ALLOW_PRICE_JUMPS=1` locally).
- Other data checks: CK prices mostly end in .99 or .49 and TCG prices mostly
  do not; median bands for box CK/TCG, box EV/price and crack CK/TCG; each
  bundle component must equal the price a buyer can pay at that vendor
  today (TCGplayer Market, or its lowest listing when Market sits below every
  listing; Card Kingdom in stock) and be the lower of the two, and the saving
  must equal the components' total minus the bundle's own payable price;
  bundle and box links must be on the vendor's https host; no generated name
  or label may contain markup or control characters.
- Premium edition and coverage checks: the catalog rules for `edition` and
  `regularId` (see [Premium editions](#premium-editions-collectors-and-game-editions));
  a crack total exactly when its vendor prices at least 90% of the card
  list's copies, never a sell figure without its total, and card list
  `totals` equal to the crack entry; at most 3 regular crack entries (or
  3%) not fully priced, while at most 3 premium editions (or 3%) have no
  vendor total at all (a new release in its first days) and at most 75%
  of them lack one vendor's (10 of 21 on the 2026-11-14 files).
- Checks on the newer data: no card list holds a TCGplayer price the outlier
  guard should have left out (box lists always, since both prices of a pair
  are in one finish; deck rows where an `outliers` entry or a box list of the
  same run proves the finish), and every `outliers` entry is one; a Card
  Kingdom offer has its quantity and sits below Card Kingdom's retail; spread
  quantiles are ordered, rounded by the step rule, equal between the row and
  its box file, and the simulated mean is within its allowance of the EV
  (above); each deck
  profile matches its card list; `box_index.json` matches the box files' odds
  and copies exactly as the scraper merges them; `history_long.json` keys are tracked
  decks, tracked box sets, bundle ids or Gundam products of `gundam.json`,
  with dates ascending at least 6 days apart from 2024-02-09 on and prices
  in cents.
- Gundam checks (catalog tests in `--catalog`, data tests in every data
  mode): see [Gundam Card Game](#gundam-card-game-gundamjson). In the
  scrape job they are advisory (`--catalog --gundam-advisory`, and
  `--gate`, which implies it): a failing Gundam check is a `::warning::`
  on the run summary and the Magic data is committed anyway. Everywhere
  else they are strict. The commit job accepts `cards/gundam/<id>.json`
  card lists under the same rules as `cards/decks`.
- `validate.yml` runs on every push to main and every pull request without
  scraping: catalog checks, data tests in `--pending-scrape` mode (where
  data written before a newer field existed, such as Card Kingdom offer
  quantities or deck profiles, waits for the next scrape), the page
  shell check (`--page`: the CSP hash of the inline script, and that every
  file the manifest and service worker name exists), py_compile, and a syntax
  check of the page script, `sw.js` and the manifest. It is the fast signal
  after a hand edit; a stale CSP hash fails it.
- Local modes of `test_data_integrity.py`: plain (committed data, offline),
  `--catalog`, `--pending-scrape` (after editing `decks.json` or
  `gundam.json`, before a scrape), `--page`, `--gate [--previous DIR]`,
  `--gundam-advisory` (Gundam checks only warn) and `--root DIR`. Floors
  and bands are documented at the top of the file.
- `requirements.txt` is an exact, hashed lock (its header says how to update
  it), installed with `--require-hashes` on Python 3.12. `certifi` is pinned
  at 2026.10.19 or later because older bundles still trust the compromised
  emSign roots (GHSA-6q48-6c7w-9gw2).
- `.github/dependabot.yml` proposes weekly updates for those pins and for the
  action SHA pins, each once it is 14 days old. Security updates skip that
  wait, but only after Dependabot alerts are switched on in the repository's
  settings (Settings > Advanced Security), which only the owner can do.

---

## How accurate is this?

Cross checked against [PriceCharting](https://www.pricecharting.com/) (computed
purely from **completed eBay sales**) in July 2026:

| Box | Our TCG price | eBay realized | Gap | Card Kingdom | CK premium |
|---|---|---|---|---|---|
| Tarkir Dragonstorm Collector | $414 | $414.75 | **−0.2%** | $500 | +17% |
| Tarkir Dragonstorm Play | $137 | $130.96 | **+4.4%** | $170 | +23% |
| Duskmourn Collector | $621 | $588.07 | **+5.3%** | $750 | +22% |

**Takeaway:** TCGplayer Market is a realized sales consensus, the same kind of
signal as eBay sold listings, and it landed within about 5% of true realized
prices. Card Kingdom sat about 17% to 23% above it, an upper retail bound. It
is also the industry standard anchor (Scryfall and MTGGoldfish both use
TCGplayer Market).

---

## Evaluated and rejected

### Zulus Games: dropped 2026-10-07 (terms, accuracy and cost)

Used as a third deck vendor until 2026-10-07, then removed completely.

- **Scraped against its Terms of Service.** The scraper hit its storefront
  search endpoint with rotating, spoofed browser User Agents and a forged
  Referer. That is not a sanctioned access route, and no honest version of it
  exists.
- **Thin coverage.** It matched only about 27 of 121 decks.
- **It sent buyers to sold out listings.** 15 of its 16 "best price" wins were
  sold out: the API reports an `available` flag for every product and the
  scraper never read it. Sold out asks sit near MSRP while the real offers are
  gone, so they won the best price headline, Deal of the Day and the price
  history `best` series.
- **It cost the most.** About 80% of each daily run's time went to Zulus
  requests.

### Mana Pool: dropped 2026-10-07 (terms)

Used from 2026-07-24 to 2026-10-07 as the fourth vendor and the **only** source
of realized sales, then removed completely.

- **Its terms bar automated downloading and redistribution of its data without
  written consent.** A public daily tracker does both, and we never had that
  consent. Mana Pool comes back only with written permission.
- **What went with it:** every sold side signal (the "last sold", "avg sold"
  and "vs asking" lines on decks and boxes), Mana Pool box prices, and the self
  contradiction guard that voided any Mana Pool ask under half its own recent
  sales.

On 2026-10-07 `prices_history.json` was migrated to match: the `zulus` and `mp`
fields were stripped from every deck entry, `best` was recomputed from `tcg`
and `ck`, and entries left identical to the previous one were dropped.

The seven decks that only Zulus or Mana Pool priced are all resolved. The five
Strixhaven Commander 2021 decks now price at TCGplayer (group override) and
Card Kingdom. Draconic Domination and Vampiric Bloodlust were misnamed: they
are Draconic Destruction and Vampiric Bloodline (renamed with `formerIds`) and
price normally. Faerie Schemes, Animus Antiquity, Master of Keys and the
Wilds of Eldraine Peace Offering never existed as Commander products and were
removed, taking the catalog from 121 to 117 (the four Star Trek preorders
brought it back to 121).

### Amazon: rejected (feasibility **and** value)

- **Official API is gated and mid retirement.** PA-API 5 was deprecated
  2026-04-30 and the endpoint retired **2026-05-15**, replaced by the Creators
  API. Either way access requires being an approved Amazon Associate with
  ongoing qualifying sales (about 10 per trailing 30 days). A hobby project with
  no affiliate sales cannot get or keep access, by design.
- **Scraping is out.** Amazon's Conditions of Use explicitly prohibit
  collecting listings and prices, and Amazon blocks datacenter and CI IP ranges,
  exactly what GitHub Actions runs on.
- **Even if we had it, the data is weak for MTG sealed.** Product identity is
  fine (clean WotC ASINs), but there's frequently *no price to show*: Amazon
  first party MTG sealed inventory is largely absent. What does appear is third
  party marketplace pricing that swings wildly on the same ASIN, and when
  present it lands right where we already are (for example Scions & Spellcraft:
  our TCG **$62.67** vs Amazon 3P $65.88 vs CK $69.99, near zero marginal
  information). Plus a real counterfeit and resealed return problem specific to
  MTG.
- **Nobody else does it either.** MTGGoldfish uses "TCGplayer Mid,
  CardKingdom, and Ebay"; SpellBook lists 16+ sources with no Amazon; MTGStocks
  uses TCG + CK. Even *bettercardsource.com*, a precon tracker that IS an Amazon
  Associate, sources its prices from TCGplayer and Mana Pool and uses Amazon
  only for outbound affiliate links.

### Keepa: technically viable, rejected on value

The one route that genuinely **bypasses the Amazon Associates gate**: a
documented REST API at `api.keepa.com` (current price, multi year history, buy
box, offers, sales rank), no affiliate account or qualifying sales needed,
callable from a datacenter IP without proxies.

Rejected because:
- **Paid, with no free tier and no sandbox.** €49/mo (Starter) is the floor of
  the API ladder, and we'd use about 0.5% of it. (A €29/mo "Keepa Pro" tier has
  been reported to include 1 token/min of API access, enough for about 115
  products/day if sharded across about 3 runs, but this is *unconfirmed* and
  Keepa calls it "primarily intended for testing.")
- **Licence is a gray zone for a public hobby site.** Their API terms say it's
  "available solely for business purposes… exclusively to entrepreneurs,"
  limited to "the user's own business purposes," and ban resale without written
  consent. They don't explicitly forbid *displaying* data, and staff have told a
  user to chart raw API history on his own site, but it's genuinely ambiguous.
  An email to info@keepa.com would settle it (their terms name email as a valid
  consent channel). Unambiguously off limits regardless: embedding the Keepa
  Box, hotlinking graph.keepa.com.
- **Provenance risk.** Keepa's data is substantially crowd scraped via its
  browser extension, which Amazon's own terms forbid. That risk sits with Keepa
  (they warrant non infringement), but their liability is capped at about 2×
  fees paid while the customer indemnifies them.

**Decision:** not worth €49/mo to add a frequently blank, noisy column that
duplicates information we already have to within about 5%.

### CamelCamelCamel: rejected (dead end)

- **No public API, and there never has been** (`/api` and `/developers` 404).
- Only two **site wide RSS firehoses** survive (`/top_drops/feed`,
  `/popular.xml`), with no per product or per search feed. They emit
  unstructured title strings with no way to request a specific ASIN, so they're
  useless for a fixed watchlist.
- **Their ToS bans both halves of what we'd do**, verbatim: *"Scraping and/or
  other automated data collection from our website and/or emails is
  prohibited. Republishing our data is prohibited."* Enforced with Cloudflare
  challenges; their robots.txt disallows AI and agent crawlers.
- **It sits on the same gate anyway.** CCC's data comes from Amazon's PA-API *as
  an Associate* (their founder is on record they've deliberately never
  scraped). Routing through CCC doesn't launder around the affiliate
  requirement; it just swaps an Amazon eligibility problem for a CCC contract
  breach.

CamelCamelCamel and Keepa are independent companies (no ownership link).

### LEGO.com and TCGplayer for LEGO: not possible (2026-12-18)

- **LEGO.com** has no public price API; reading its store pages
  automatically is the scraping this project refuses. Its retail price comes
  from Brickset instead, and each set on sale links to a LEGO.com search.
- **TCGplayer** has no LEGO category (none of TCGCSV's 95 categories).
- **Rebrickable** offers free set lists and pictures, but its terms page
  sits behind a Cloudflare check that could not be read from here; its set
  list was used only on the developer's machine to size the catalog (about
  500 to 640 regular sets a year since 2020), not published.

### Cardmarket (EU): wanted, but blocked

The largest genuine gap (see below). Its API is **restricted to approved
professional sellers** via a manual approval process, and it explicitly
prohibits apps that "constantly only request the public Marketplace resources…
on consecutive days", which is precisely a daily price tracker.

### eBay sold listings: wanted, but gated

Sold and completed listing data is not openly available via API. Note also
that eBay has owned TCGplayer since 2022, so eBay and TCGplayer Market are no
longer *fully* independent venues.

---

## Known gaps (accepted)

1. **No European market.** Cardmarket (EUR) prices are independently
   determined, not a currency conversion of US prices. We are a **US only**
   view, a deliberate scope choice, not an oversight.
2. **No independent realized price cross check.** Reopened on 2026-10-07. From
   2026-07-24 Mana Pool's `recent_sales` filled this gap, but its terms bar the
   way we used it, so it was dropped. TCGplayer Market is itself a realized
   sales consensus, but nothing independent of it checks it now.
3. **No other large US retailers** (SCG, ChannelFireball, CoolStuffInc). These
   are *ask* prices that sit at or above the realized market, so they add less
   than they appear to.
4. **Catalog edges.** The page says "since 2021", but the two Kaldheim
   Commander decks (Elven Empire and Phantom Premonition, 2021-02-05) are not
   in the catalog. Every other Commander deck since 2021 in MTGJSON's
   DeckList is, apart from Secret Lair decks, which are left out on purpose;
   the Collector's Editions and the Limit Break Game Edition are in since
   2026-11-28. Marvel Darkhold Destiny (2027-04-09) waits for a TCGplayer
   product and MSRP. Pre Foundations MSRPs are not yet traced to Wizards
   sources. For the regular Warhammer 40,000 decks (49.99 in the catalog)
   some press says they launched at $59.99, but no Wizards page or WPN
   record, live or in the Internet Archive, states a price (checked
   2026-11-28), so the figure stays until a Wizards source turns up.
5. **Singles values of new premium printings.** MTGJSON maps vendor prices
   to some premium printings late or never (Card Kingdom: 2% of the
   Warhammer 40,000 surge foil cards). The coverage rule shows no total
   rather than a wrong one, so those decks show one vendor's singles value
   until the other prices 90% of the cards.

**Overall:** a faithful **US realized consensus** view, not a full global
picture.

## If we ever want to close the gaps

Ranked by value per effort, and both far better value than Amazon:

1. **PriceCharting** (or an equivalent eBay sold aggregator): the only
   verified, fetchable realized eBay signal found; would add an independent
   cross check.
2. **Cardmarket EUR via Scryfall or MTGJSON**: the practical way to get EU
   coverage without Cardmarket's restricted API.
3. Optionally one or two more US retailer asks to widen the buy side view, but
   only from retailers whose terms allow automated collection and display.

---

## Attribution and licences

- **MTGJSON** data is used under the MIT License, Copyright © 2018 to present
  Zachary Halpern. `cards_index.json`, the crack totals and the box EVs are
  derived from it; the full notice is in [`NOTICE.md`](NOTICE.md), and the page
  footer links the licence.
- **TCGplayer** prices come via **TCGCSV**, and **Card Kingdom** prices, stock
  and buylist come from its public pricelist; both are credited in the page
  footer and every price links to its product page. The weekly history comes
  from TCGCSV's price archive. TCGCSV's FAQ sets no attribution rules and says
  permission is implicit, adding that a link thanking TCGCSV is always
  appreciated; `NOTICE.md` and the footer give that link.
- The **Game Changer** flags follow Wizards of the Coast's Commander Game
  Changers list, as MTGJSON publishes it.
- **ScryCheck** power scores are credited and linked in the footer and on each
  card.
- The footer carries Wizards of the Coast's **Fan Content Policy** notice: MTG
  Tracker is unofficial Fan Content, not approved or endorsed by Wizards.
- **Scryfall** serves the card images; the footer says so and that Scryfall
  sees the visitor's IP address when a card list is opened. Card images and
  rules text are property of Wizards of the Coast.
