# Precon Tracker: Design System

A reference for the visual language of Precon Tracker, written so a designer (or a
tool like Claude Design) can extend the site while staying consistent. Every
value here is taken from the live styles in `index.html`; there is no separate
stylesheet or build step (see [Tech context](#tech-context)).

---

## 1. Aesthetic

**Option B: art banners in one sans.** Isaac picked it on 2026-12-16 from
three minimal options on a design canvas
(https://claude.ai/artifact/TEFmS1oNWncbNWkrf8GNFt, option B). He asked to
keep the Hangar Terminal colors, go back to a grid of decks, make the page
more minimal and give every deck a picture. It replaced Hangar Terminal
(picked the same day, https://claude.ai/artifact/MWNM2AncRbECPZVSEpKn7F,
option D), whose color tokens and their meanings it keeps.

Principles:
- **Picture, name, price.** A deck tile carries only its commander's art
  (credited to its artist), its name, set and year, the cheapest price with
  its store, and how far that is from MSRP. Everything else opens with the
  tile.
- **One sans, figures that line up.** Inter everywhere, in sentence case;
  figures use tabular numbers. Small capitals only for section labels.
- **Two accents with fixed meanings.** Amber marks the selection and what to
  watch: a rise, a price over MSRP, the open tile. Cyan marks what favors a
  buyer: a discount, a fall, a good value. They differ in lightness as well
  as hue.
- **Soft and flat.** 10px tiles and panels, 8px controls, 1px frames, no
  gradients, no shadows on tiles; depth comes from the frame and the ground.
- **One look, three catalogs.** Magic, the Gundam Card Game and LEGO share
  every token and component; a switch decides which catalog the page shows.
  LEGO tiles lead with the set's product picture on white, so a set is
  spotted by sight. Gundam
  tiles show no Bandai art (Bandai allows no copying): the product code and
  Bandai's colors stand in its place.
- **Say only what is true.** Every price is labelled with its vendor and kind,
  estimates carry a note, and the movers ticker names the day its changes
  start from.

---

## 2. Theming

Both themes override the **same CSS custom properties**. Dark is the default
(`:root`); light ("Hangar daylight") is `[data-theme="light"]`.

- The theme is toggled by the `◐` button (`.theme-toggle`), saved in
  `localStorage` (`precon-theme`), and follows `prefers-color-scheme` on a
  first visit. `applyTheme()` rewrites both `<meta name="theme-color">` tags
  to the active theme's `--paper`.
- **Because every component uses `var(--token)`, it themes automatically.** A
  few light overrides remain for hover washes and link underlines on tinted
  fills (`.card:hover`, `.view-cards` borders, the Gundam color chips).
- **Contrast:** all text passes WCAG AA (4.5:1) on every surface in both
  themes, the open tile included. Check any new pairing in both.

> **Rule for new work:** never hardcode a hex color. Use a token. If a token
> does not fit, add it to *both* theme blocks.

---

## 3. Color tokens

| Token | Dark (default) | Light | Use |
|---|---|---|---|
| `--paper` | `#0a0e13` | `#eef2f6` | Page ground, browser theme color |
| `--paper-deep` | `#0d131a` | `#e4eaf1` | Deeper panels |
| `--paper-line` | `#1c2733` | `#c9d4df` | Borders and dividers |
| `--surface` | `#101720` | `#ffffff` | Card and panel base |
| `--surface-2` | `#0b1118` | `#f3f6f9` | Nested blocks: price block, chart well, bars |
| `--hairline` | `#1c2733` | `#d3dce6` | Frames |
| `--ink` | `#dbe7f3` | `#0d1722` | Primary text |
| `--ink-strong` | `#ffffff` | `#0a121b` | Names and headline prices |
| `--ink-soft` | `#b4c4d4` | `#24384c` | Secondary text |
| `--ink-muted` | `#93a7ba` | `#46596c` | Labels (real content, AA everywhere) |
| `--ink-faded` | `#8a9fb3` | `#4f6275` | Hints and keys (still AA) |
| `--burgundy` | `#ffffff` | `#0d1722` | Price ink (the token keeps its old name) |
| `--gold` | `#f5b041` | `#9a5200` | **Amber**: selection, rises, over MSRP, links |
| `--gold-bright` | `#ffc35c` | `#8a4a00` | Hover and focus rings |
| `--gold-fill` | `#f5b041` | `#f5b041` | Amber **fills** behind `--gold-ink` text (primary buttons, active chips) |
| `--gold-ink` | `#0a0e13` | `#0a0e13` | Text on an amber fill |
| `--success` | `#4cc9f0` | `#0b6e99` | **Cyan**: discounts, falls, good value, near low |
| `--sage` / `--sage-text` | `#2a9d78` / `#5fd0a8` | `#1d7a5c` | Owned state |
| `--live` | `#3ec66a` | `#1f7a42` | Live data dot |
| `--deal-bg` / `--owned-bg` | `#131c27` / `#0f201b` | `#fff6e5` / `#e8f5ef` | Deal and owned card grounds |

**Mana pip colors** (`--w --u --b --r --g --c`) stay as before for Magic color
identity. **Gundam colors** are outlined chips (`.g-color`), never fills:
Blue `#7fb2ee`, Green `#7fc78a`, Red `#f08a6e`, White `#dbe7f3`, Purple
`#b99af0` on dark, with darker light theme values.

---

## 4. Typography

| Token | Family | Role |
|---|---|---|
| `--font-display`, `--font-ui`, `--font-mono`, `--font-prose` | **Inter** (400 to 700) | Everything: names, labels, controls, figures and prose. The four tokens stay so a later change can split them again. |

- Base: `14px / 1.55` Inter, with `font-variant-numeric: tabular-nums` on the
  page so prices and counts line up.
- `h1.title` "Precon Tracker" is Inter 700 at 22px in sentence case, tracked
  `-0.01em`.
- Section heads are small capitals (13px, `0.1em` tracking); deck, product and
  card names (`.tile-name`, `.card-name`) are sentence case.
- Headings: one `h1`; section heads are `h2`; every deck and product name is
  an `h3`.

---

## 5. Shape, spacing & layout

| Token | Value | Use |
|---|---|---|
| `--radius` | `10px` | Tiles, cards, panels |
| `--radius-sm` | `8px` | Inner blocks, buttons, inputs |
| `--radius-pill` | `6px` | Chips |

- **Page container:** `.wrap`, `max-width: 1320px`.
- **Top bar** (`header.topbar`): site name, game switch, feed times, theme
  button in one wrapping row, the tagline, then the movers ticker.
- **Catalog, tiles plus detail:** at every width `.tiles` (`#deckList`,
  `#gList`) is a grid, `repeat(auto-fill, minmax(min(232px, 100%), 1fr))`
  with 20px gaps: five columns at 1,366 px, one on a phone. Tiles in a row
  share a height, and their prices line up at the bottom. Opening a tile
  shows its full card in `.detail` (`#deckDetail`, `#gDetail`), a full width
  row that `placeDetailIn()` moves right after the last tile of the open
  tile's row. Only the open card (`.is-selected`) shows in it, with a full
  width chart. The same structure serves both games.
- **Mobile:** no horizontal scroll down to 320 px; the game switch takes its
  own full width row under 720 px.
- **Motion:** `prefers-reduced-motion` turns off transitions and the live dot
  pulse; nothing lifts on hover.

---

## 6. Iconography & glyph conventions

No emoji. Unicode glyphs only where a mark carries meaning:

| Glyph | Meaning |
|---|---|
| `★` / `☆` | Watched deck, "Watching only", the low badge |
| `◐` | Theme toggle |
| `●` | Live price dot |
| `✓` | Owned |
| `▸` | Commander line |
| `▲` / `▼` | Profit to crack; below target |
| `⚠` | Stale data and blocked storage banners |
| `→` | Outbound links, arrows in sort labels |
| `−` / `+` | A move or a gap to MSRP (true minus sign) |
| `×` | A multiple of MSRP ("3.2× MSRP"), Close buttons |
| `n/a*` | A card price left out as an outlier |
| `≈` | A modeled figure |

Verdict chips read "Good buy" (cyan), "Fair" (amber), "Hold" (muted) as
outlined text, without colored dots.

---

## 7. Component inventory

Grouped by area. Each is a class (or class family) in `index.html`; the render
logic is in the inline `<script>`.

### Header and chrome
- `header.topbar` with `.topbar-row`: `h1.title`, the game switch, `.meta-line`
  (prices updated, coverage, tracked; `.mtg-only` and `.gundam-only` lines)
  and `.theme-toggle` (`◐`, 44px, 8px corners).
- `.game-switch` with two `.game-btn` (`aria-pressed`, `.game-count`): Magic or
  Gundam, drawn as tabs; the pressed one has an amber underline. `setGame()` sets `body[data-game]`; CSS hides `.mtg-only` under
  Gundam and `.gundam-only` under Magic. Kept in the address (`game=gundam`)
  and in `localStorage` (`precon-game`).
- `.tagline`, one per game.
- `.ticker` (`.ticker-label`, `.tick`, `.tick-up` amber, `.tick-down` cyan):
  up to three rises and three falls of at least 1% for the shown game, from
  the last price recorded at least a week before the latest (`weekMove`). The
  label says "7 day movers" when every change spans a week of daily data, else
  "Moves since <day>" (a Gundam product's first weeks rest on weekly points).
  Only a change that ends on the history file's day counts, so a product with
  no price today (or Gundam's weekly archive before its first daily price)
  never shows an old move as this week's; with no move left the ticker hides.
  A tick opens the product's panel, or its chart when the filters hide it.
- `.live-status` (`.live-dot`, `.ok`, `.offline`) inside the stats row, and
  `.stale-banner`: data freshness. `#storageBanner` reuses `.stale-banner` to
  warn when the browser blocks saving.
- All page dates (Prices updated, live status, stale banner, chart axes) are
  the scrape's UTC calendar day.

### Headline modules (top of page)
- `.deal-of-day` with `.dod-main` / `.dod-name` / `.dod-open` (the inner button
  that opens the chart) / `.dod-price(-now/-sub)` / `.dod-msrp` / `.dod-why`
  (`.dod-sep`) / `.dod-flag`: the single best deal, a labelled section.
- `.staple-finder` with `.staple-head` / `.staple-input` / `.staple-results` /
  `.staple-row` (`.staple-row-name` / `.staple-row-set` / `.staple-row-price`) /
  `.staple-empty` / `.staple-alts` and `.staple-alt` ("Did you mean"
  buttons): "Where to get a card". The search waits 250 ms after typing,
  matches names in both card indexes (`cards_index.json` and
  `box_index.json`, loaded together on first use) and shows the best match
  in a `.finder` (shared with the finder dialog):
  - `.fd-name` (`--font-display` capitals), then three `.fd-block`s, each headed by
    an `h4.fd-label` with a `.fd-count`:
  - **Buy the single** (`.fd-single`): `.fd-best` with the `.fd-price`
    (burgundy, links to the printing on TCGPlayer or a Card Kingdom search)
    and `.fd-what` ("TCGPlayer retail · TRC 429, nonfoil · as printed in
    Federation Fleet"): the lower of the two retail prices of the cheapest
    printing and finish in the lists loaded, with outlier guarded TCGPlayer
    prices already left out (the `.fd-note` counts them). Deck files load by
    themselves for a card in at most 25 decks; past that, and for box files
    (up to about 1.3 MB each), only on request (`.fd-acts` buttons). Files
    load at most 6 at a time, with a `.fd-progress` status line ("Loading
    35 precon lists: 12 of 35").
  - **Precons with it** (`.fd-decks`): today's rows as `.staple-row`s,
    cheapest to buy first, 8 at first (`.fd-more` "Show all 120 precons"),
    each with "its copy $1.55 TCG, nonfoil" once its file is in. A row opens
    the deck's chart, as before.
  - **Boxes that can hold it** (`.fd-boxes`, `.fd-box-list` of `.fd-box`
    with `.fd-box-open`, `.fd-odds`, `.fd-box-meta`): per box type from
    `box_index.json` (the card key, then its alias), finishes together:
    "in about 41% of boxes · about 0.51 copies per box" (or "about 1 in 25
    boxes", two significant figures, as in "about 1 in 3,100 boxes"; under
    0.01 copies reads "under 0.01 copies per box"), the finishes, the box
    price you can pay and its EV. Copies per box use an entry's fifth value
    (expected copies per pack) when `box_index.json` gives one, else its
    chance. A basic land gets a short note instead of a price and no "check
    the box lists" button (the card index leaves basics out). Packs come
    from the prices.json row whose `cards_file` and `cards_kind` match; a
    row with no `packs` (Mystery Booster Commander Edition) shows the chance
    per pack only. **Never a cost per copy figure.** A box opens its card
    list.
- `.planner` (`.planner-head`, `.planner-toggle` with `aria-expanded` and
  `.planner-hint`, `.planner-body`): "Plan a buy", closed until opened, so
  it moves nothing on first paint. `.planner-input` (a labelled textarea),
  `.planner-help`, `.planner-opts` (two `.cv-check` boxes: leave out decks
  I own; leave out cards my decks already give me), `.planner-actions`
  (`.planner-go`, `.planner-status` role status). Results in
  `.planner-results`:
  - `.plan-head` (focus target after a change), `.plan-block`s: "Not found"
    (`.plan-list`, `.plan-miss`, "Did you mean" `.staple-alt`s that rewrite
    that line and plan again), "In no precon we track" (each opens the
    finder dialog), "Staples in more than 25 precon lists" (left out unless
    ticked; ticking loads every list that holds it; a premium edition
    counts with its regular deck as one list, `listCount`), "Your decks
    already give".
  - `.plan-table` (a real table with a caption; under 720 px each row
    becomes a block of labelled figures from `data-label`): Precon
    (`.plan-deck` opens its card list, `.plan-set`, `.plan-names`), Covers
    ("1 of your 3 cards", copies), Your cards in it, Deck price (with
    `.plan-vendor`), Difference ("$28.84 less than the deck", or "more",
    `.plan-more` in `--sage-text`), Rest of the deck (TCGPlayer singles not
    covered, an extra that does not rank). Ranked by the value covered minus
    the deck price; 15 rows, then "Show all".
  - Parsing: plain names, "1 Sol Ring", "1x Sol Ring", Moxfield, Archidekt
    and Arena exports ((SET) numbers, `*F*`, `[Category]`, `^tag^`, `#tag`
    and "SB:" stripped); headers, `#` and `//` comments skipped; the first
    250 nonblank lines. A CSV export (Moxfield, Deckbox, Archidekt) is read
    from its Count and Name columns when its first line is a header; a
    comma line without one is tried field by field once it fails as plain
    text. Names match the index keys (the scraper's `norm`) and aliases;
    basic lands get their own "Basic lands" block (left out of the plan).
    The first 20 unmatched names get up to three suggestions (shared letter
    pairs of 0.6 or more, or an edit distance of 1, 2 for names of 8 letters
    or more, with a swap of neighbours counted as one); the letter pairs of
    both indexes are built once and suggestions are cached by name. With
    nothing matched the status says "None of the lines matched a card we
    track." Loading lines in `.planner-status` and the finder's
    `.fd-progress` announce the label once; the running count sits in an
    `aria-hidden` `.live-count` span.
  - Each wanted card is valued at its cheapest printing in every precon list
    that holds it (the lower retail price, outlier guarded), owned or not,
    whatever the options say: those lists are always loaded, so the same
    list gives the same values. "Leave out decks I own" only drops owned
    decks from the rows. Counted up to the copies wanted, so one odd
    printing cannot make a deck look cheap.
- **Best buys feed:** `section.best-deals` (`.best-deals-head`,
  `.best-deals-grid`) of `.best-deal` / `.uf-item` tiles (`.bd-name`,
  `.bd-price`, `.bd-disc`) with a `.uf-kind` badge (`.uf-deck`, `.uf-box`,
  `.uf-bundle`). Bundles are links to their product page.
- Deal of the Day and the feed render once, after `prices_history.json` has
  loaded or failed; until then they show a `.pending` placeholder.
- `.since-strip` (`.since-top` / `.since-head` / `.since-dismiss` /
  `.since-list` / `.since-open` (its `.since-name` carries the underline; a
  colon after the name sits inside the button, with the edition badge in a
  nowrap `.since-tail`, so it never starts a line) /
  `.since-num` (`.now`, `.good`) /
  `.since-more` / `.since-note`): "Since your last visit on Nov 1", up to 6
  changes for watched or owned decks and owned boxes since the previous
  visit (a price target reached, a new low over the recorded range, a move
  of 10% or more, "from $A to $B"; a deck whose recorded prices begin after
  that visit gets "prices recorded only since <day>"). "Show N more
  changes" lists the rest. It shows only when that visit is a day old or
  more: the previous visit is `precon-lastvisit`, or `precon-prevvisit`
  (the visit day before it) on a later load the same day, so a reload does
  not hide it. It appears once the price history is in, above the stats
  (mostly below the first screen: placed higher it would push the page
  down after the first paint), and Dismiss hides it for this visit. Each
  name is a button that opens its chart. Computed in the browser; nothing
  is sent.
- `.portfolio` (`.portfolio-grid` / `.portfolio-head` / `.pf-stat` /
  `.pf-label` / `.pf-val` / `.pf-sub`): the collection panel ("Your
  collection"), shown when the collection holds anything. Stats: copies
  (sealed and opened), "Value now" (sealed copies at the price to buy today,
  never called a sale price), "Paid" (what the visitor entered), "vs paid"
  (only items with both), "CK cash" (Card Kingdom's live cash offer times
  the sealed copies it takes, `buy_qty`; shown only when the data has an
  offer and a maximum; checked with real data on 2026-11-15) and "Singles"
  (opened decks, TCGPlayer retail).
  - `.col-trend` (`.col-trend-note`): "Value over time" sparkline. Before
    the weekly history loads it is the daily history only, and the note
    says bundles are not in it (a collection of only bundles shows a
    "Chart" button instead); once it is in (any chart loads it), the last
    90 days of the long series, bundles included, so the line ends at
    Value now. It opens the chart dialog on the collection line
    (today's sealed copies at each day's recorded price, from the first day
    all of them have one, with a note saying what is left out). Once the
    weekly history has loaded the chart line also reaches back before the
    daily window and includes bundles; a missing week for any item breaks
    it. Its note names the day the daily prices begin, or the range of
    those days when they differ by item. Its change is drawn neutral, not
    as a buyer's verdict.
  - `.col-list` of `.col-item` (`.col-name` with a `.uf-kind` badge,
    `.col-title`; `.col-fields` of labelled `.col-field` / `.col-flabel` /
    `.col-input` for Copies, Paid each and Opened, and `.col-remove`;
    `.col-figs` with `.col-money`, `.col-quiet`, `.col-up`, `.col-down`).
    Fields save on change; a value that fails its check is put back with a
    note in `.col-status`. A deck's Paid starts at its MSRP (empty, with
    "MSRP not published by Wizards" among its figures, for a premium
    edition without one). Removing the
    last item hides the panel, moves focus to the stats heading and says so
    in `#collectionGone` (an sr only status after the panel). An Own button
    keeps its place on screen when the panel above appears or goes, also
    in browsers without scroll anchoring.
  - `.col-hint`: how to add items, and a link to the saved data controls.
- `.own-chip` (`.checked`, `aria-pressed`): the Own button on each box tile
  and in each deck's set bundle note. Outlined; owned is `--owned-bg` with
  `--sage-text`. The visible "Own" or "✓ Owned" is hidden from screen
  readers, which hear "Own <product>" and the pressed state.
- `.link-notice`: first in `<main>` but fixed over the top of the page
  (z-index 60: above the compare bar, below the dialogs), so it moves
  nothing when it appears. Shown when a share link names a deck, box or
  card the page does not list, a deck whose card list is not out yet (its
  chart opens instead), or a box type the set does not list (the set's
  first listed type opens instead). Dismissable.
- `.stats` / `.stat` / `.stat-label` / `.stat-val` / `.stat-sub`: summary
  tiles. "Decks owned" counts owned decks, with MSRP and today's price for
  one copy each; copies, boxes and bundles are in the collection panel.

### Tiles (`.tiles`, `.tile`, `.detail`)
- One `.tile` per product the filters show, in the sort order. A Magic tile:
  the face commander's art crop (`img.tile-art`, Scryfall's `art` size, 626
  by 457, from prices.json `crack[deck].face`), the name with its edition
  badge in `h3.tile-name > button.tile-open`, set and year (`.tile-sub`), the
  headline price (`.tile-price`), its store (`.tile-vendor`), its gap to MSRP
  in words (`.tile-delta`: "39% below MSRP" cyan; "12% above MSRP" or "2.0×
  MSRP" amber; "at MSRP"; "Preorder") and "Art: <artist>" (`.tile-credit`),
  which Scryfall requires beside an art crop.
- No art, or art that fails to load (`onTileImageError`, remembered for the
  visit in `TILE_BAD`): `.tile-panel` with the commander's name over the
  deck's colors (`.tile-bars`, `.m-W` to `.m-C`).
- A Gundam tile has no art (Bandai allows no copying): `.tile-panel` with the
  kind (`.tile-kind`), the product code (`.tile-code`) and Bandai's colors
  (`.tile-bars` with the `.g-blue` family). The code is also in the subline
  for screen readers.
- The whole tile is its button's target (`.tile-open::after`); focus draws an
  amber ring round the tile. The open tile has an amber frame (`.is-open`) and
  `aria-expanded="true"`; its button names the panel (`aria-controls`).
- A click opens the tile's panel. A second click, the panel's Close button or
  Escape (from the tile or inside the panel) shuts it and puts focus back on
  the tile. A keyboard click (detail 0) moves focus to the card's name; a
  pointer click leaves it on the tile. Each tile is its own Tab stop.
- `.detail` holds the full cards (`#deckGrid`, `#gGrid`). `fillTiles()`
  rebuilds the tiles around it without moving it, so focus in an open panel
  survives a rebuild; a new column count (a ResizeObserver) moves it to the
  end of the open tile's row. When the open product leaves the list the
  panel shuts; when a card control had focus, the product that took its
  place opens instead, or its tile takes the focus when the panel is shut.
- `applyFilter()` rebuilds the Magic tiles after every change; `renderGundam()`
  the Gundam ones. `goToEdition()` and the ticker open a product's panel.

### Deck card (`.card`, states `.owned`, `.deal`, `.watching`, `.target-hit`)
- Identity: `.card-top` / `h3.card-name` / `.card-set` / `.card-setrow` /
  `.card-colors` / `.mana-pip` / `.card-commander` (commander, and `&` partner
  when the command zone holds two) / `.card-alt-commanders` (`.alt-key`, the
  box's alternate commanders) / `.card-desc` / `.card-meta`.
- **Headline price** (`.price-row` / `.price-main` / `.price-label` /
  `.price-live-dot` / `.price-msrp` / `.discount-badge`): the cheapest place to
  buy right now. `.price-label` names the vendor and the kind of price:
  "TCGPlayer Market", "TCGPlayer lowest listing" (when Market sits below every
  listing) or "Card Kingdom" (in stock only). `.price-low-note` (`.note-key`)
  shows the other TCGplayer figure or the CK stock count. With no live price
  the block shows MSRP for reference (`.price-unverified`,
  `.price-checkprompt`).
- Value lines under the price: `.price-range` (the tracked range in calendar
  days, `.near-low` with "near low" or "★ N day low", judged on that tracked
  range) and `.price-vendor`
  (the other vendor as a reference line with `(+$X)`, or `(out of stock)`, in
  `.vendor-oos`).
- Singles: `.crack-value` (`.worth`, `.crack-flag` "▲ profit to crack … before
  fees", `.crack-est` for the labelled TCG 70% estimate) · `.chase-cards`
  (`.chase-price` / `.chase-share`) · `.data-carried` when a value comes from an
  earlier run. `.card-meta` keeps the singles line and the top cards side by
  side and wraps the two lines below to the full width:
  - `.deck-exits` (`.exits-key` "Exits", `.exit-num`): "Card Kingdom buys
    sealed: $81.00 cash (up to 6) · singles to CK: $45.10", or "Card Kingdom
    is not buying this deck sealed" when CK lists the deck with no live offer
    (`buy` null). The sealed figure is CK's live cash offer with its maximum
    quantity (`buy`, `buy_qty`); the singles figure is `crack.sell_cardkingdom`.
    A deck CK does not list gets no sealed part. Facts side by side: no profit
    or arbitrage wording, no badge, no verdict. The title adds the store
    credit note.
  - `.deck-profile` (`.profile-names`): "38 new cards · 40% of singles value"
    or "All reprints", then "1 Game Changer (Farewell)" when any, from
    `crack[deck].profile`. A Game Changer is a fact about a card, never shown
    as the reason for the deck's bracket; ScryCheck's page, linked from the
    power row, explains its own rating.
- Signals: `.signals-row` with one `.buy-signal` (`.buy` / `.ok` / `.hold`) ·
  `.power-row` (`.power-score` / `.power-label` / `.power-bracket` /
  `.power-divider` / `.power-scan`).
- Actions: `.vendor-row` / `.vendor-btn`, `.watch-toggle`, `.own-toggle`,
  `.target-row` / `.target-input` / `.target-hit` / `.target-err`,
  `.compare-toggle`. Toggling one keeps focus on the same control after the
  grid rerenders.
- `.bundle-note` (`.bundle-label` / `.bundle-savings` / `.bundle-basis`): the
  set bundle price, its chart control (a `.sparkline` of the last 90 days
  with `data-bundle-chart` once the weekly history has loaded; before that
  a `.bundle-chart` button of the same 60 by 18 px box, so nothing moves;
  bundles have no daily history, and the weekly file loads only when a
  chart opens), and "saves $X" only when the saving rounds to at least
  $0.01, with the basis of the saving (each deck at the lower of TCGplayer
  Market and Card Kingdom in stock, with the parts in its tooltip).
- **Premium editions** (catalog `edition` "collector" or "game" with
  `regularId`, the regular deck it is a version of; see Tech context). Each
  is its own deck card with its own prices, history, singles, profile,
  exits, card list, collection item, compare column and share link, like any
  deck.
  - `.ed-badge`: the label ("Collector's Edition", "Game Edition") as a gold
    outlined pill in mono caps, after the base name, wherever a deck name
    shows: the card's `h3.card-name`, the chart and card list dialog titles,
    compare headers, finder and planner rows, Deal of the Day, the best buys
    feed, the since strip and the collection list. `deckNameHtml(d)` builds
    it (the name's text still reads in full, "Limit Break Collector's
    Edition", for screen readers, search, sorting and plain text titles such
    as aria labels and the link notice); `setDeckTitle` does the same with
    DOM nodes for the dialog titles. The name in `decks.json` already ends
    with the label, so text that shows only the name carries it too.
  - `.edition-links` under the price block: on a regular deck one `.ed-link`
    button per premium edition ("Collector's Edition: $214.20", "Game
    Edition: no price today"; Limit Break has two), on a premium deck
    "Regular edition: $48.13". The figure is that deck's headline price
    (`effectivePrice`, `.ed-price` in `--burgundy`). A link scrolls to the
    other deck's card (smooth unless reduced motion; a card already in full
    view stays put) and focuses its heading, which gets `tabindex="-1"` only
    until it loses focus, so a click on a name still opens the card list.
    When the filters hide that card the link opens its card list instead
    (its chart when it has none). On coarse pointers the links get taller,
    non overlapping tap areas.
  - A Game Edition adds `.ed-note`: its promo card and game code are not in
    its card list or its singles value. The card list header repeats it.
  - **No MSRP:** Wizards published none for the Warhammer 40,000 and Modern
    Horizons 3 Collector's Editions. Wherever an MSRP would show, the page
    says "MSRP not published by Wizards" (`.price-msrp.none`, not struck
    through; the buy signal reason; Deal of the Day; compare; a chart note
    and the chart's aria label; the collection item, whose Paid then starts
    empty). Those decks are left out of every MSRP based figure (discount,
    discount badge and sort, buy signal discount points, the best discount
    and owned MSRP stats, which count them as "with no MSRP published").
- **Preorder label**: a deck whose `releaseDate` is after the visitor's local
  today is a preorder. Its `.price-label` leads with "Preorder" instead of
  "Live", and `.signals-row` shows a `.preorder-chip` ("Preorder · releases
  Nov 13", a gold outlined pill with no fill) in place of the buy signal. A
  preorder still shows its live prices, but never a discount badge, buy
  signal or low badge, and it never
  appears in Deal of the Day, the best buys feed or the best discount stats.
  The compare table adds the same text under its release date.
- **Missing upstream data** (a new or preorder deck): with no MTGJSON decklist
  a preorder shows "Singles value appears once the decklist is published." in
  `.crack-value.data-carried` (no chase cards), and with no ScryCheck score its
  `.power-row` reads "Not rated on ScryCheck yet →" and links ScryCheck's
  precon list. Never render "$0" or an empty placeholder for data that is not
  published yet.

### Gundam view (`#gundamView`, `.g-card`, `#gCardsModal`)
- Stats (`#gStats`): median starter deck, best against MSRP, tracked, priced
  today. Filters: search, product (decks or boxes), color, sort.
- `.g-card`: `.g-code` ("ST01 · STARTER DECK") over the name, `.g-color`
  chips, release month and size, the verdict chip (same rules as a Magic
  deck), the price block (TCGPlayer Market or lowest listing, the MSRP in
  words, a `.discount-badge` below MSRP or `.g-over` "3.2× MSRP" above it),
  the range line, singles with top cards and the level curve (`.g-curve`,
  copies by level as cyan bars), and the actions: View on TCGPlayer, View all
  50 cards, Price history. `.g-note` says TCGPlayer is the only vendor.
- `#gCardsModal`: one `.g-table` row per card: copies, Bandai's number, name
  (a link to Bandai's card page), type, color, level, cost, AP / HP, each
  (a link to the TCGPlayer listing) and total, with the singles total in the
  footer. No card images or rules text: Bandai allows no copying of either.
- Charts reuse the chart dialog with the weekly archive points before the
  daily record and the MSRP line.

### LEGO view (`#legoView`, `.l-tile`, `.l-card`)
- Stats (`#lStats`): sets tracked, priced at BrickLink today, the biggest
  gain over retail among retired sets and the set furthest below retail
  (both need 3 or more sales). Filters: search, universe, product line,
  size, status, year, sort; the universe, line and year menus are built
  from the sets with their counts. Kept in the address (`game=lego`, `lq`,
  `luni`, `lline`, `lsize`, `lstatus`, `lyear`, `lsort`).
- `.l-tile`: the set's picture first (`.l-pic`, Brickset's product shot on
  a fixed white ground, `object-fit: contain`, 4:3), the set number
  (`.l-num`) at its foot and, unless the set is on sale, a status chip
  (`.l-status` Retired in amber, Retiring outlined amber, Coming outlined
  cyan) at its head; then the universe in amber (`.l-uni`, left out for
  LEGO original sets), the name, product line and year, pieces and size
  (`.l-meta`), the BrickLink average and the gap to LEGO's retail price in
  words (`at retail`, `30% below retail`, `2.4× retail`, cyan below and
  amber above, like MSRP). A set with no BrickLink price shows its retail
  price in the muted style. Chips on the white picture use fixed colors,
  the same in both themes.
- Tiles come 60 at a time; `#lMore` adds 60 and moves focus to the first
  new tile.
- `.l-card` (the open set only, built when opened): the large picture, the
  code line, the name, the price block, three `.l-sold` boxes (lowest sale,
  highest sale, sales and sets), a fact list (`.l-facts`: status with its
  date, universe, product line and subtheme, pieces, minifigures, price per
  piece), the links (View on BrickLink, Find on LEGO.com while on sale,
  Brickset page) and `.l-note`. No chart: BrickLink figures are shown for
  24 hours and no history is kept, so the ticker hides on this tab.

### Sealed boxes
- `h2.box-heading` holding `.box-toggle` (`.box-toggle-hint`), then
  `.box-body` / `.box-set` (`.box-set-name`) / `.box-grid`.
- Box sets are ordered newest first by the newest deck release in the set,
  else by the row's `set_release`, so box only sets (The Hobbit, Mystery
  Booster Commander Edition) slot in by their own release date. Under each set
  name, `.box-set-sub` gives the release date, or the preorder text (with
  `.preorder`) for a set not yet released, and "boxes only, no precons" for a
  box only set. Boxes of an unreleased set make no claim in the best buys
  feed.
- `.box-item` tiles: `.box-item-type` (the SKU's own kind text, the part of
  its name after " - ", such as "Booster Display" for Mystery Booster
  Commander Edition; the data `label` is used only when the name has no
  " - ") /
  `.box-item-price` (the price you can pay, with `.box-item-low` for the Market
  or lowest listing note) / `.box-ev` (`.good` when EV is at least the price) /
  `.box-ck` (Card Kingdom, `.cheaper`) / `.box-item-link` / `.box-spark` (the
  sparkline button that opens the chart). A box with no EV (no MTGJSON pack
  count or booster model yet, or coverage under 90%) shows no EV line.
  `.box-ev-note` builds its rules from `box_ev_basis` (only cards worth $1.00
  or more count, box toppers left out, the coverage minimum).
  - `.box-ckbuy`: "CK buys this box: $150.00 cash (up to 8)", only while CK is
    buying (`ck_buy` with `ck_buy_qty`); nothing when it is not.
  - `.box-spread`: "Typical box ≈ $165 · 8 in 10 between $100 and $265
    (simulated)", from the row's `spread` (p50, p10, p90, already rounded by
    the scraper), shown only beside an EV line. Never a chance of profit or a
    break even rate, and never a change from the day before.
  - `.box-credit-note` (inside `.box-ev-note`, when any box has an offer): the
    store credit note (see Tech context, `CK_CREDIT`) with a link to Card
    Kingdom's sealed buylist page.

### Filters and controls
- `.filters` / `.filter-group` / `.filter-label` / `.search-input` /
  `.filter-select` / `.sort-wrap` / `.sort-select` / `.count-line` /
  `.reset-btn` / `.scope-chip`. Every control has a label. Six columns
  above 1200 px, wrapping columns of at least 220 px from 721 to 1200 px
  (the six auto columns need about 1,170 px of window), one column below.
- Edition filter `#editionFilter` (a labelled select): All editions (the
  default), Regular decks, Premium editions (Collector's and Game
  Editions). It is kept in the address as `edition=regular` or
  `edition=premium` beside the other filters, combines with them, the
  search and the sort, and Reset filters clears it.
- Color filter: `.color-filter` / `.color-btn` / `.cb-w|u|b|r|g|c`.
- Power filter: `.bracket-filter` / `.bracket-chip` / `.power-bracket`.
- Toggle buttons (color, bracket, scope, chart range) use `aria-pressed`.

### Overlays
- Dialogs (`#compareModal`, `#chartModal`, both `.compare-modal` with
  `role="dialog"`) and the `.compare-bar` live **outside** `.wrap`. Opening one
  makes the page inert, traps Tab, closes on Escape and returns focus to the
  control that opened it.
- Compare: `.compare-bar` (`.compare-bar-actions`) / `.compare-modal-inner` /
  `.compare-modal-close` / `.compare-table` (`th.deck-h`). The "CK buys
  sealed" row gives Card Kingdom's live cash offer and its maximum ("$84.00
  cash up to 18"), "not buying", or n/a when CK does not list the deck; a
  `.compare-note` under the table explains it and carries the store credit
  note when any compared deck has an offer.
- Price chart: `.chart-modal-inner` / `.chart-header` / `.chart-title` /
  `.chart-subtitle` / `.chart-svg` / `.chart-canvas-wrap` / `.chart-summary` /
  `.chart-price-now` / `.chart-delta` / `.chart-range` / `.range-btn` (1W, 1M,
  3M, 6M, 1Y, All) / `.chart-note` / `.chart-empty`. Inline `.sparkline`
  previews open it.
  - **Long history.** `history_long.json` (one TCGPlayer Market point a
    week from TCGCSV's archive, from Feb 2024; about 570 KB) loads only when
    a chart opens. Inside the daily window the daily points win; the weekly
    points fill the time before the first daily day and are drawn as their
    own `.price-line.weekly` (`--gold`, thinner) that holds to the first
    daily day and stops there, so the two sources are never joined. A week
    with no point (more than 10 days between points) ends the line a week
    after the last point: a gap, never an interpolation. A `.daily-line`
    marker reads "daily from here". `.chart-long` (`#chartLongText`) says
    "One point a week before Aug 17, 2026, from TCGCSV's archive of
    TCGPlayer Market prices", and for decks that Card Kingdom has no
    history that far back; while loading it says so, and on failure it
    offers `.chart-retry` "Try again" (focus moves to the line). An sr only
    `#chartLongLive` (role status) announces loading, failure and "Weekly
    price history loaded."
  - A deck's line is the best recorded price across vendors, but the weekly
    archive is TCGPlayer Market only. A range whose points reach into the
    weekly part draws its daily part from the recorded `tcg` field instead,
    so the line and its change are one source; the subtitle then reads
    "<set> · TCGPlayer Market price" and the note says the shorter ranges
    show the best price across vendors.
  - A range that would show the same as All is `disabled` (faded), never
    hidden, so the row never moves; while the weekly file loads, 6M and 1Y
    wait for it. A range chosen then that turns out the same as All
    switches the chart to All (pressed), and focus moves to All if it was
    on the disabled button. Axes past about 8 months label months with
    years.
  - `.msrp-line` (dashed `--ink-muted`, labelled "MSRP $59.99", decks only,
    none for a deck without an MSRP, whose chart note says why,
    inside the y range) and `.release-line` (dotted `--sage`, "Release Mar
    8, 2024"; presale points can sit before it). Labels are
    `.chart-mark-label`. No trend line, no forecast.
  - The svg's `aria-label` is a sentence: the dates, first and last price,
    low, high and MSRP.
  - Set bundles get a chart (title the bundle, subtitle "Set bundle ·
    TCGPlayer Market price"): the weekly points plus today's Market price,
    no share link.
  - Points are placed by calendar date as a **step line** (a price holds until
    the next change). The range buttons cut by date back from the history
    file's date and carry in the price at the cutoff.
  - The line is the recorded history (`best`: TCGplayer Market, or Card
    Kingdom in stock). Today's headline price, when it differs, is drawn apart
    from the line as a burgundy `.buy-dot` joined by a dashed `.buy-link`; a
    listing price is never spliced into the recorded line.
  - A gap in history (no tracked buyable price) ends the line instead of
    bridging it.

- Card lists: `#cardsModal` (`.compare-modal.cards-modal`), opened by the
  deck card's `.view-cards` button (or a click on the deck card outside its
  controls) and a box row's `.box-cards` button. Tiles `.cv-tile` and list
  rows `.cv-row` each hold one `.cv-open` button (image and name); box tiles
  add an odds chip. Card images keep Scryfall's whole 488:680 frame: badges
  and prices sit in the caption, never on the artwork.
  - Card preview `#cvPreview` (role dialog, inside `#cardsModal`): opens on
    mouse hover after 250 ms or on keyboard focus, pins on click, tap or
    Enter, and becomes a bottom sheet under 640 px (no hover there).
  - Keyword tooltip `#cvKwTip` (role tooltip) on each `.cv-kw` term in the
    preview's rules text; terms come from `keywords.json`, loaded on the
    first preview.
  - Badges in the caption (`.cv-badge`): finish, copies, `.cv-new` "New" (a
    printing MTGJSON does not list as a reprint; deck lists only; gold
    outline, no fill) and `.cv-gc` "Game Changer" (Wizards' list; plain
    outline). The preview repeats them under its meta line (`.cv-pv-flags`).
  - **Outlier prices** (`.cv-price.cv-outlier`): a TCGPlayer price the
    scraper left out (card file header `outliers`; at least $10 and more
    than 20 times Card Kingdom's for the same printing and finish) reads
    "n/a*", links nowhere, and carries the reason in its title and for screen
    readers: "No TCGPlayer price: the $31.53 matched to this card (foil) is
    more than 20 times Card Kingdom's foil price of $0.79, so it is left out
    as unreliable." The preview shows the same sentence (`.cv-pv-outlier`)
    and the list header counts such cards. The wording says what was
    matched to the card, never that this printing is listed at that price.
  - A vendor total the deck file gives as null while some of its cards
    have that vendor's price (the scraper leaves a total out when the
    vendor prices under 90% of the copies) reads n/a with a note: "No Card
    Kingdom total: it prices only 2 of the 100 cards." The "totals leave
    out" note then names only vendors that have a total.
  - **Deck header strip** `.cv-profile` (three `.cv-pf-block` sections, each
    with an `h3.cv-pf-label`): the mana curve of the nonland cards
    (`.cv-curve`, one `.cv-curve-col` per mana value 0 to 7+, bars in a
    fixed 48px track, the count above and an sr-only sentence per column),
    the type mix (`.cv-mix`, copies per type) and the TCGPlayer value split
    between new cards and reprints (`.cv-split` bar, `.cv-split-new` in
    `--gold-fill`, the rest `--ink-faded`, with `.cv-key` swatches and the
    figures in text). Copies count, as in the totals.
  - **New cards only** (`.cv-f-new`, `.cv-check`): a labelled checkbox among
    the deck controls; hidden for a deck with no new cards, cleared by Clear
    filters.
  - **Box spread** `.cv-spread` (box lists, per type, when the box file has
    `kinds[kind].spread`): "10,000 simulated boxes · TCGPlayer retail before
    fees", a `.cv-spread-lead` line (typical box, 8 in 10, half), and a
    `.cv-hist` histogram (`role="img"` with a full sentence as its label;
    20 `.cv-hist-col` bars, the bars that reach into the middle 8 in 10 (p10 to p90) in `.mid` with `--ink-soft`,
    the tails `--ink-faded` at reduced opacity; `.cv-hist-axis` gives start,
    middle and end). The note says the last bar also holds every box above
    its range (at most 1 in 100). Figures are rounded like the row spread
    ($1, $5 or $10 by size), so they match the box tile.
  - `details.cv-how` "How this is worked out" (`.cv-how-body`,
    `.cv-how-top`): the pack count and that MTGJSON publishes the pack
    contents, the $1 rule and toppers (from `box_ev_basis`), coverage
    (`ev_coverage` of the box row), the 10,000 simulated boxes, that the
    average uses expected copies while the simulation draws whole packs (both
    figures), the five cards that carry the most value (price times expected
    copies per box, with their share of the average), and that it is not a
    forecast. Never a chance of profit or a break even rate.
  - `.cv-pv-also` / `.cv-pv-find` in the preview: "Also in 3 precons and
    2 boxes" (other than the list it is shown in; "Where else to get this
    card" until both indexes, loaded on the first preview, are in). It
    opens the finder dialog in place of the card list.
  - Escape closes the innermost layer: tooltip, then preview, then dialog.
    After Escape closes a preview, hover opens nothing until the mouse moves.
  - `.dlg-actions` / `.cv-actions` under the title bar: "Copy link"; for a
    deck also "Copy decklist" ("1 Card Name" per line, commanders first;
    enabled once the file is in), `.cv-link` "Commander page on EDHREC" and
    "Find combos on Commander Spellbook" (where the copied list is pasted).
    `.dlg-status` says what happened ("Link copied", or the link itself when
    the clipboard refuses).
- Finder dialog `#findModal` (`.find-modal-inner`, `#findModalTitle`
  "Where to get Sol Ring", `#findBody` as a `.finder`): `.dlg-actions`
  with "← Back to the card list" (only when opened from a preview; it
  reopens that list with focus on the card, drawing more of a box list if
  needed) and "Copy link". `?card=<key>` (the card's index key,
  `[a-z0-9]`) opens it; a key that is no card says so inside the dialog.
  Rows in it open a deck's chart or a box's card list, replacing it; that
  dialog then has `.dlg-return` "← Back to Where to get <card>" (`#chartBack`,
  `#cvBack`), which reopens the finder with focus on the row. Each back
  target is kept in the history entry (`mtgBack`), so Forward brings the
  button back. The first pinned card preview (not a hover) loads both card
  indexes for its "Also in N precons and M boxes" line.
- **Share links and Back.** `?deck=<id>` opens a deck's card list and
  `?deck=<id>&view=chart` its chart; `?box=<stem>:<kind>` opens a box type's
  card list (`<stem>` is the box card file's name, `<kind>` its type) and
  `&view=chart` its chart. Renamed ids resolve through `formerIds` and the
  address is rewritten to the current id. The price chart dialog has a
  "Copy link" too (hidden for the collection line). Opening any dialog by
  hand pushes a history entry, so Back closes it and Forward reopens it;
  Close, Escape and the backdrop step back over that entry. A share link
  opened from outside becomes an entry over the plain page, so Back closes
  the dialog instead of leaving the site. Filter parameters stay beside the
  dialog's (filters still use `replaceState`). A box tab change rewrites the
  address to that type.

### Misc
- `.sr-only` (visually hidden text for screen readers), `.footer-note`
  (sources, privacy, Fan Content notice), `.empty`.
- `.saved-data` (`.saved-data-head` / `.saved-data-actions` /
  `.saved-data-status` / `.saved-data-note`) in the footer: "Back up"
  downloads every saved key as `mtg-tracker-backup-YYYY-MM-DD.json`;
  "Restore" reads one back after a confirmation that names what it replaces.
  Every key is checked whole (types, ranges, id shapes); a key that fails is
  left out and named, anything the file lacks stays as it is, and a file
  that is not a backup changes nothing. The collection count in the
  confirmation and the result is what the restore keeps: deck items whose
  deck is not in the owned list in effect afterwards are dropped, and both
  say how many. The note warns that Safari can clear
  a site's storage after seven days of use without a visit.

---

## 8. Conventions for new components

1. **Tokens only:** color via `var(--…)`; radius via `--radius*`; fonts via
   `--font-*`. No raw hex, no new font.
2. **One sans in sentence case** (Inter through the `--font-*` tokens);
   figures in tabular numbers; small capitals only for section labels.
3. **Theme both ways:** verify AA contrast in light *and* dark. Amber behind
   dark text is `--gold-fill` with `--gold-ink`; owned state as text is
   `--sage-text`.
4. **Accent = meaning:** amber for the selection and what to watch (rises,
   over MSRP), cyan for what favors a buyer (discounts, falls). Don't decorate
   with them.
5. **Mobile safe:** single column at narrow widths; wrap control rows; cap any
   intrinsic width control (selects) at `max-width: 100%`; check 320px.
6. **Accessible by default:** real buttons and links, a label on every control,
   `aria-pressed` on toggles, visible `:focus-visible` rings
   (`--gold-bright`), and screen reader context via `.sr-only` when several
   cards share a control name.
7. **Honest labels:** every price says whose price and which kind (Market,
   lowest listing, in stock). Anything modeled (box EV, the TCG sell estimate)
   carries a visible note, history lines show only recorded values, and a
   preorder says it is one.

---

## Tech context

- **Single file:** all HTML, CSS (in one `<style>`) and JS (one inline
  `<script>`, vanilla, no framework, no build step) live in `index.html`.
- **Content Security Policy:** GitHub Pages cannot send headers, so a meta CSP
  in `index.html` allows only same origin data, Google Fonts and the page's own
  inline script, by **sha256 hash**. Any edit to the inline script must
  recompute that hash, or the browser refuses to run the app:
  `python3 -c "import re,hashlib,base64;s=open('index.html').read();b=re.search(r'<script>(.*?)</script>',s,re.S).group(1);print(base64.b64encode(hashlib.sha256(b.encode()).digest()).decode())"`.
  Setting `LIVE_PRICES_REMOTE_URL` would also need that host in `connect-src`.
  Links built from data go through `safeUrl` (HTML) or `safeHref` (a DOM
  property), which allow only www.tcgplayer.com, www.cardkingdom.com,
  scrycheck.com, edhrec.com, commanderspellbook.com, www.gundam-gcg.com,
  and for LEGO www.bricklink.com, brickset.com and www.lego.com; images load
  only from cards.scryfall.io and images.brickset.com; the fixed footer
  links are written into the page. The EDHREC slug is the face commander's
  name with accents stripped, lowercase, apostrophes, commas and periods
  removed and other runs of non alphanumeric characters turned into one "-".
  The page never fetches EDHREC (its terms forbid automated queries).
- **Dated constants:** `CK_CREDIT` (Card Kingdom pays 130% of a sealed cash
  offer as store credit, checked 2026-11-14 on
  https://www.cardkingdom.com/purchasing/mtg_sealed) is typed in by hand,
  never scraped; update its date when checking again. `OUTLIER_RATIO` (20)
  mirrors the scraper's outlier rule and only words the note.
- **Data:** `prices.json` (live prices from TCGplayer and Card Kingdom, crack
  values, bundles, boxes), `prices_history.json` (90 calendar days of changes),
  `history_long.json` (one TCGPlayer Market point a week per deck, box and
  bundle since Feb 2024, loaded when a chart opens), `cards_index.json`
  (card to decks) and `box_index.json` (card to box types with the chance
  per pack, about 2.2 MB, loaded with it by the finder, the planner and the
  first card preview), `decks.json` (catalog; a premium edition has
  `edition` and `regularId`, and may have no `msrp`; `normalizeDeck` keeps
  both fields only together, and `loadDecks` drops a `regularId` that names
  no regular deck, keeping the label without cross links). Regenerated daily
  at 01:23 UTC by `scrape_prices.py` in GitHub Actions; served by GitHub Pages
  (`.nojekyll`, so these `.md` files are served raw, never as `.html`). How each
  number is computed is in `DATA-SOURCES.md`.
- **Saved data:** watchlist, owned decks and targets live in `localStorage`
  (`precon-*`), with `precon-collection` (`{"schema":1,"items":{"deck:<id>"
  | "box:<set name>::<type>" | "bundle:<id>": {qty, paid, opened}}}`),
  `precon-lastvisit` (a local date, written once the price history has
  loaded) with `precon-prevvisit` (the visit day before it, not in backups), `precon-theme` and `precon-cardview`. `precon-owned` stays the
  owned flag: a deck is in the collection exactly when it is owned, and
  every load and save matches the two (existing owners get one copy per
  owned deck, priced at MSRP, on their first visit with this version). Each save rereads storage and applies one change, a `storage`
  event keeps tabs in sync, and renamed ids move through `decks.json`
  `formerIds` (written back). An id that is in neither `decks.json` nor any
  `formerIds` is removed from storage on the next visit; only the id of an
  entry still in `decks.json` but skipped as malformed is hidden but kept.
  **Removing a deck from the catalog, even briefly, erases every visitor's
  watch, owned and target data for it.** Record a rename in `formerIds`, and
  delete an entry only when the deck should leave the page for good.
- **Service worker** (`sw.js`, cache `mtg-tracker-v7`):
  - Navigations are network first and stored under one key, `./index.html`,
    whatever the query. JSON data is network first too, revalidated with ETag
    or If-Modified-Since and kept in the unversioned `mtg-tracker-data` cache.
    Both wait at most 4 s (`NETWORK_TIMEOUT_MS`) before serving the cached
    copy, while the network answer still refreshes the cache. Data falls back
    to the cached copy on a network or HTTP error.
  - `install` precaches the shell (required), the icons and manifest (best
    effort), and `decks.json`, `prices.json` and `prices_history.json` (best
    effort), so a first visit works offline. A cached JSON file is rewritten
    only when its ETag, or its Last-Modified plus Content-Length, changes.
  - `activate` deletes only `mtg-tracker-*` and `precon-ledger-*` caches and
    always claims clients.
  - Bump `CACHE` whenever `sw.js` or its `ASSETS` list changes; `index.html`
    changes need no bump.
- **Icons:** `icon-maskable-192.png` and `icon-maskable-512.png` are
  `icon-512.png` scaled to 80% on a full bleed `#15120e` background, inside the
  maskable safe zone. Regenerate them if `icon-512.png` changes.
- **Canonical repo:** `~/precon-tracker` (has the GitHub remote and Pages
  deploy). Point design tooling and round trips here, not at any local preview
  copy.
- **Vendors:** TCGplayer (via TCGCSV) and Card Kingdom (official pricelist
  API) only. Singles and crack data via MTGJSON; power scores from ScryCheck.
  Amazon, Zulus Games and Mana Pool are intentionally out of scope (see
  `DATA-SOURCES.md`).
