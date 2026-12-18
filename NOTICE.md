# Notices and data attribution

Precon Tracker republishes data derived from the sources below. Where each number
comes from, and how it is computed, is in [`DATA-SOURCES.md`](DATA-SOURCES.md).

## MTGJSON

`cards_index.json`, `box_index.json`, the card lists in `cards/` (with their
new card and Game Changer flags), the crack values and deck profiles in
`prices.json` (`crack`), the box expected values and their simulated spread
(`boxes[][].ev`, `boxes[][].spread`) and the bundle contents checks are
derived from [MTGJSON](https://mtgjson.com/) data, used under the MIT
License:

```
MIT License

Copyright © 2018-Present Zachary Halpern

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Source: [mtgjson/mtgjson LICENSE.txt](https://github.com/mtgjson/mtgjson/blob/master/LICENSE.txt)
(also at [mtgjson.com/license](https://mtgjson.com/license/)).

## Price and score sources

- **TCGplayer** prices, read through [TCGCSV](https://tcgcsv.com/), a free
  public mirror of TCGplayer's catalog and prices. The weekly history in
  `history_long.json` (2024-02-09 on) comes from TCGCSV's daily
  [price archive](https://tcgcsv.com/faq), each archive file downloaded once.
  The Gundam Card Game prices (`prices.json` `gundam`), the card details and
  prices in `cards/gundam`, and the weekly Gundam history (2025-02-28 on,
  read from those same stored archive files) come from TCGCSV too, category
  86.
  TCGCSV's FAQ sets no attribution rules and says permission is implicit; it
  adds that a link thanking TCGCSV is always appreciated, so: thank you,
  [TCGCSV](https://tcgcsv.com/). Its FAQ in turn thanks Hoodwill for sharing
  some of the price data they have recorded.
- **Card Kingdom** prices, stock and buylist offers, from Card Kingdom's
  public [sealed pricelist](https://api.cardkingdom.com/api/sealed_pricelist)
  and, for the singles buylist, its
  [singles pricelist](https://api.cardkingdom.com/api/v2/pricelist). The
  store credit rate the page states (130% of the cash offer) is from Card
  Kingdom's [sealed buylist page](https://www.cardkingdom.com/purchasing/mtg_sealed),
  checked 2026-11-14.
- **ScryCheck** power scores and brackets, from
  [scrycheck.com](https://scrycheck.com/precons). They are automated
  estimates; see ScryCheck's [accuracy notes](https://scrycheck.com/about).

## Card images

Card images in the card lists are loaded by the visitor's browser straight
from [Scryfall](https://scryfall.com/)'s image server (`cards.scryfall.io`)
and shown whole, as Scryfall's image guidelines ask. Each deck tile shows
Scryfall's art crop of its commander with the artist's name beside it, as
those guidelines ask of an art crop; card art is © Wizards of the Coast.
Nothing is copied into this repository.

## Bandai (Gundam Card Game)

The Gundam Card Game product names, release dates and MSRPs in
`gundam.json` are taken by hand from Bandai's English product pages
([gundam-gcg.com](https://www.gundam-gcg.com/en/products/)), and each card
list row links to that card's page on Bandai's card list. No Bandai card
image, card text or other content is copied: Bandai's site forbids it. The
per card counts of the starter decks, which Bandai does not publish, were
checked against community decklists (Gamepedia, Cardsrealm, exburst.dev and
the wikiwiki.jp fan wiki); each card list names its sources.

Precon Tracker is unofficial and not approved or endorsed by Bandai. GUNDAM
CARD GAME is a product of Bandai; the Gundam names belong to their owners
(Bandai's site credits ©SUNRISE and ©SUNRISE･MBS).

## LEGO (Brickset, BrickLink)

The LEGO tab's set details and pictures come from [Brickset](https://brickset.com/)
through its API, and its sold prices from the [BrickLink](https://www.bricklink.com/)
price guide through BrickLink's API (see `DATA-SOURCES.md`, LEGO sets). Set
pictures are loaded from Brickset's image server, not copied here. LEGO®, the
LEGO logo and the Brick and Knob configurations are trademarks of the LEGO
Group, which does not sponsor, authorize or endorse this site.

## Wizards of the Coast

Product names, release dates and face commanders in `decks.json`,
including those of the Collector's Editions and the Limit Break Game
Edition, are taken by hand from Wizards of the Coast's product pages,
buyers guides, decklist articles and WPN product records. So are the MSRPs
of the decks from Foundations (2024-11-15) on and of every premium
edition; an edition for which Wizards published no MSRP has none. The
MSRPs of earlier regular decks are the catalog's long standing figures,
not yet traced to Wizards sources (see the MSRPs note under
[The deck catalog](DATA-SOURCES.md#the-deck-catalog-decksjson)).
The keyword definitions in `keywords.json` are short summaries written for
this site from the Magic: The Gathering Comprehensive Rules (effective
2026-11-06). The Game Changer
flags on cards and decks follow Wizards of the Coast's Commander Game
Changers list, as MTGJSON publishes it.

Precon Tracker is unofficial Fan Content permitted under the
[Fan Content Policy](https://company.wizards.com/en/legal/fancontentpolicy).
Not approved/endorsed by Wizards. Portions of the materials used are property
of Wizards of the Coast. ©Wizards of the Coast LLC.
