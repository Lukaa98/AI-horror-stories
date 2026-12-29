"""Choose the car for today's build, with nobody in the room.

What is being copied here, and what is not. The car is: which model a
video is about is a fact about the world, not an invention, and every car
channel covers the same cars -- there is no version of this niche where
one channel owns the E55 AMG. What is not copied is anything that makes a
video that video: the research is our own, the photos are our own, the
script is written from scratch by the same pipeline as always, and no
output of this ever names the channel a car was noticed on.

That last part is also why the signal lives in a config file instead of
in this code. It is a list of feeds, it will grow, and none of it belongs
in a published description.

The network part is deliberately two functions thin. YouTube feeds are
Atom, not RSS -- discover_topics' reader walks `item` elements and would
find nothing in one -- and everything that decides anything here is a
pure function over text, so it can be tested without reaching YouTube at
all, which matters because the thing that breaks at three in the morning
is never the parser.
"""
import argparse
import json
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FEEDS_PATH = ROOT / "automation" / "channels" / "cars" / "signal_feeds.json"

ATOM = {"atom": "http://www.w3.org/2005/Atom",
        "media": "http://search.yahoo.com/mrss/"}

# How many of a feed's newest videos to consider before giving up. Each
# candidate that is not already covered costs one model call to identify,
# so this is a spend limit as much as a relevance one: a car further down
# than this is not news any more anyway.
MAX_CANDIDATES = 6


def channel_id_in(html):
    """The UC... id inside a channel page's HTML, or None.

    YouTube serves no feed for an @handle, only for an id, so a handle has
    to be turned into one somewhere. Doing it by reading the page is the
    fragile half of this file -- it breaks the week they change their
    markup -- so it is one small function with a fixture behind it, and a
    config that lists ids directly never calls it at all.
    """
    for pattern in (r'"externalId"\s*:\s*"(UC[A-Za-z0-9_-]{20,})"',
                    r'"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{20,})"',
                    r'channel_id=(UC[A-Za-z0-9_-]{20,})'):
        found = re.search(pattern, html or "")
        if found:
            return found.group(1)
    return None


def feed_url(channel, fetch=None):
    """The Atom feed for a channel id, an @handle, or a full URL."""
    channel = (channel or "").strip()
    if channel.startswith("http") and "feeds/videos.xml" in channel:
        return channel
    if channel.startswith("UC") and len(channel) >= 20:
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={channel}"
    if channel.startswith("@") or channel.startswith("http"):
        page_url = channel if channel.startswith("http") else f"https://www.youtube.com/{channel}"
        fetch = fetch or (lambda url: fetch_feed(url).decode("utf-8", "replace"))
        found = channel_id_in(fetch(page_url))
        if not found:
            raise ValueError(
                f"Could not find a channel id on {page_url}. Put the UC... id in the config "
                "instead -- it is on the channel's About page and it never changes.")
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={found}"
    raise ValueError(f"{channel!r} is not a channel id, an @handle or a URL.")


def parse_feed(xml_bytes):
    """[{video_id, title, description, published, link}] newest first.

    Atom, because that is what YouTube serves. The description lives in a
    media:group, and it matters more than the title here: a title like
    "THE BABY M THAT HITS LIKE A BEAST" names no car at all, which is the
    whole point of how those titles are written.
    """
    root = ET.fromstring(xml_bytes)
    entries = []
    for entry in root.findall("atom:entry", ATOM):
        video_id = (entry.findtext("{http://www.youtube.com/xml/schemas/2015}videoId") or "").strip()
        title = (entry.findtext("atom:title", default="", namespaces=ATOM) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=ATOM) or "").strip()
        link = ""
        link_el = entry.find("atom:link", ATOM)
        if link_el is not None:
            link = (link_el.get("href") or "").strip()
        description = ""
        group = entry.find("media:group", ATOM)
        if group is not None:
            description = (group.findtext("media:description", default="", namespaces=ATOM) or "").strip()
        if not title:
            continue
        entries.append({"video_id": video_id, "title": title, "description": description,
                        "published": published, "link": link})
    return entries


def fetch_feed(url, timeout=20):
    request = urllib.request.Request(
        url, headers={"User-Agent": "AI-horror-stories topic scout/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def normalize_car(text):
    """One spelling of a car name, whatever it arrived as.

    Both ends of the dedupe go through here, which is the point. They did
    not at first: car_slug folded volkswagen to vw and covered_cars only
    stripped the prefix and the timestamp, so a build id carrying
    "volkswagen-golf-r" never matched a slug reading "vw-golf-r" and the
    Golf R came back as new. Every Mercedes-Benz would have done the same.
    Caught by running the picker against a car that was already built and
    watching it get chosen anyway.
    """
    text = (text or "").lower()
    text = text.replace("mercedes-benz", "mercedes").replace("volkswagen", "vw")
    return "-".join(word for word in re.split(r"[^a-z0-9]+", text) if word)


def car_slug(make, model=""):
    """A comparable name for one car.

    Deliberately coarse. "Mercedes-Benz E55 AMG" and "Mercedes E55 AMG"
    are the same video to a viewer, and a dedupe that misses that would
    have this channel post the same car twice in a fortnight -- which is
    the one mistake an unattended pipeline can make that a person would
    never make.
    """
    return normalize_car(f"{make} {model}")


def covered_cars(build_ids):
    """The cars already built, from the build directory names.

    A build id looks like "single-audi-rs6-avant-20261123214857". The
    trailing timestamp goes, the "single-" goes, and what is left is the
    car as the pipeline itself slugged it.
    """
    covered = set()
    for build_id in build_ids or []:
        name = re.sub(r"-\d{8,}$", "", str(build_id).strip())
        name = re.sub(r"^(single|compare)-", "", name)
        # Through the same normaliser the other side uses, or the two
        # spellings never meet. See normalize_car.
        name = normalize_car(name)
        if name:
            covered.add(name)
    return covered


def already_covered(make, model, covered):
    """Whether this car has been built before.

    Matched both ways round because the pipeline's own slug and the one
    built from an identified make and model rarely agree character for
    character -- "porsche-911-carrera-t-coupe" against "porsche-911-carrera-t".
    One containing the other is the same car.
    """
    slug = car_slug(make, model)
    if not slug:
        return False
    return any(slug == seen or slug in seen or seen in slug for seen in covered)


IDENTIFY_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["make", "model", "start_year", "end_year", "confident"],
    "properties": {
        "make": {"type": "string"},
        "model": {"type": "string"},
        "start_year": {"type": ["integer", "null"]},
        "end_year": {"type": ["integer", "null"]},
        # The one that stops a guess becoming a video. These titles name
        # no car on purpose, and a model that cannot tell which one is
        # meant must say so rather than pick something plausible -- a
        # confident wrong answer here spends a whole build on the wrong
        # car and nobody is watching to catch it.
        "confident": {"type": "boolean"},
    },
}


def identify_car(entry):
    """Which car one video is about, or None when it cannot be told.

    OpenAI is imported here rather than at the top of the file, because
    this is the only thing in this module that needs it. Picking from
    Cars & Bids is a page scrape and a regex -- no model, no key, no cost
    -- and the pick job installs no Python dependencies for exactly that
    reason. An eager import made the free path fail on a missing module
    it was never going to call.
    """
    from openai import OpenAI

    from openai_models import with_text_model
    from openai_retry import with_openai_retry

    prompt = (
        "Which specific car is this short video about? Use web search if the title alone "
        "does not say -- these titles withhold the car's name on purpose.\n\n"
        f"TITLE: {entry.get('title', '')}\n"
        f"DESCRIPTION: {entry.get('description', '')[:1200]}\n\n"
        "Answer with the make and the model as people refer to them, plus the generation's "
        "year range if you are sure of it. Include the chassis code in the model when that is "
        "how the car is known (E55 AMG W211, Golf R Mk7). If you cannot tell which car it is, "
        "set confident to false and leave the rest empty -- do not guess."
    )
    response = with_text_model(lambda chosen: with_openai_retry(lambda: OpenAI().responses.create(
        model=chosen,
        input=prompt,
        tools=[{"type": "web_search_preview"}],
        text={"format": {"type": "json_schema", "name": "identified_car",
                         "strict": True, "schema": IDENTIFY_SCHEMA}},
    )))
    found = json.loads(response.output_text.strip())
    if not found.get("confident") or not found.get("make") or not found.get("model"):
        return None
    return found


def choose(entries, covered, identify=identify_car, max_candidates=MAX_CANDIDATES):
    """The first video whose car has not been built yet, identified.

    Stops at the first usable answer rather than scoring everything: each
    identification is a model call, and the newest uncovered car is the
    one worth having anyway.
    """
    for entry in entries[:max_candidates]:
        found = identify(entry)
        if not found:
            print(f"[pick] Could not tell which car {entry['title']!r} is about; next.")
            continue
        if already_covered(found["make"], found["model"], covered):
            print(f"[pick] {found['make']} {found['model']} is already built; next.")
            continue
        return {**found, "seen_in": entry.get("video_id", ""), "title_seen": entry.get("title", "")}
    return None


# --------------------------------------------------------------------------
# Picking from Cars & Bids instead of from another channel's uploads.
#
# Better on every axis that matters. The listing brings its own gallery, so
# the photos exist by construction rather than being searched for; it brings
# a dated sold price, which is the one hook on this channel that cannot be
# argued with; and it does not depend on somebody else posting that morning.
# --------------------------------------------------------------------------

# "https://carsandbids.com/auctions/3qlExmmn/1991-lamborghini-diablo"
#                                              ^^^^ ^^^^^^^^^^^^^^^^
# Read off the URL rather than the card, because the slug is the one part
# of that page that is not markup somebody can redesign on a Tuesday.
AUCTION_URL = re.compile(
    r"^https://carsandbids\.com/auctions/[^/]+/((?:19|20)\d{2})-([a-z0-9-]+)/?$", re.I)

# "Sold for $18,500", "Bid to $12,000", "Sold for USD $44,000"
PRICE_IN_TEXT = re.compile(r"(sold for|bid to)[^$]{0,12}\$\s?([\d,]+)", re.I)

# Multi-word makes, which a naive "first token is the make" split gets
# wrong -- and getting it wrong means searching for photos of "Benz".
TWO_WORD_MAKES = {
    "mercedes-benz": "Mercedes-Benz", "aston-martin": "Aston Martin",
    "land-rover": "Land Rover", "alfa-romeo": "Alfa Romeo",
    "rolls-royce": "Rolls-Royce",
}


# Makes that are initials, not words. .title() turns these into "Bmw",
# which is in the description and the hashtags of every video about one.
ACRONYM_MAKES = {"bmw": "BMW", "gmc": "GMC", "mg": "MG", "vw": "VW", "bmw-alpina": "BMW Alpina"}

# BMW hangs a lowercase letter off a three-digit number -- 325i, 330d,
# M235i -- and it stays lowercase. Everything else with digits in it is a
# model code that goes upper: E55, Z06, GT3, 570S.
BMW_STYLE = re.compile(r"^(m?)(\d{3})([id])$", re.I)


def pretty_make(slug_head):
    """A make a viewer can read, from a URL's lowercase slug."""
    word = slug_head.replace("-", " ")
    return ACRONYM_MAKES.get(word.lower(), word.title())


def pretty_model(slug_words):
    """A model name a viewer can read, from a URL's lowercase slug.

    The first automated video went out describing a "911 targa 4 GTS",
    because a slug is lowercase and only the make was being capitalised.
    That string is not internal -- it is read out in the description and
    welded into the hashtags.

    Short tokens and anything carrying a digit are model codes and stay
    upper (GTS, AMG, E55, Z06, DB9, 911, GT); real words are capitalised
    (Targa, Coupe, Sportback). Plain .title() would have given "Gts" and
    "Amg", which is worse than leaving it alone.
    """
    out = []
    for word in str(slug_words).split():
        bmw = BMW_STYLE.match(word)
        if bmw:
            out.append(bmw.group(1).upper() + bmw.group(2) + bmw.group(3).lower())
        elif any(ch.isdigit() for ch in word) or len(word) <= 3:
            out.append(word.upper())
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out)


def parse_listing(entry):
    """One index-page card as {url, year, make, model, price}, or None.

    None for anything whose URL is not a dated listing: these pages carry
    navigation and promo links to /auctions/ too, and a build started on
    one of those would research a car that does not exist.
    """
    url = (entry.get("url") or "").strip()
    found = AUCTION_URL.match(url)
    if not found:
        return None
    year, slug = int(found.group(1)), found.group(2).lower()
    make, model = "", ""
    for prefix, proper in TWO_WORD_MAKES.items():
        if slug.startswith(prefix + "-"):
            make, model = proper, slug[len(prefix) + 1:].replace("-", " ")
            break
    if not make:
        head, _, rest = slug.partition("-")
        make, model = pretty_make(head), rest.replace("-", " ")
    if not model:
        return None
    model = pretty_model(model)
    price = None
    in_text = PRICE_IN_TEXT.search(entry.get("text") or "")
    if in_text:
        try:
            price = int(in_text.group(2).replace(",", ""))
        except ValueError:
            price = None
    return {"url": url, "year": year, "make": make, "model": model.strip(), "price": price}


def car_family(make, model=""):
    """The make and the first word of the model: "fisker-ocean", "porsche-911".

    Coarser than car_slug on purpose, and used only as a preference, never
    as a filter. A Fisker Ocean ONE and a Fisker Ocean Extreme are the same
    car wearing different trim, and this channel posted both a month apart.
    A Porsche 911 GT3 and a Porsche 911 Targa share just as much of their
    name and are completely different videos.

    No rule made of words can tell those two cases apart, so this does not
    try. It sorts rather than excludes: a family nobody has covered goes
    first, and a repeat is still allowed when there is nothing else worth
    building.
    """
    first = (model or "").split()
    return normalize_car(f"{make} {first[0]}" if first else make)


def covered_families(covered):
    """The families behind a set of already-built car slugs."""
    families = set()
    for slug in covered:
        parts = str(slug).split("-")
        if parts:
            families.add("-".join(parts[:2]))
    return families


def choose_auctions(listings, covered, count=1, min_price=0, max_price=0):
    """Up to `count` listings worth building, newest page order first.

    Deduped against what has been built AND against each other, because a
    single page routinely carries three of the same car and a day that
    posted all three would be worse than a day that posted nothing.

    Within what is left, a car from a family this channel has not covered
    is preferred -- see car_family. Preferred, not required: on a page
    where everything shares a family with something already built, this
    still returns a car rather than nothing.
    """
    families = covered_families(covered)

    def usable(entry, taken):
        parsed = parse_listing(entry)
        if not parsed:
            return None
        price = parsed["price"]
        if min_price and (price is None or price < min_price):
            return None
        if max_price and price is not None and price > max_price:
            return None
        if already_covered(parsed["make"], parsed["model"], taken):
            return None
        return parsed

    picked, taken = [], set(covered)
    seen_families = set(families)
    # Two passes over the same page: fresh families first, then anything
    # else that is not already built.
    for fresh_only in (True, False):
        for entry in listings:
            if len(picked) >= count:
                break
            parsed = usable(entry, taken)
            if not parsed:
                continue
            family = car_family(parsed["make"], parsed["model"])
            if fresh_only and family in seen_families:
                continue
            taken.add(car_slug(parsed["make"], parsed["model"]))
            seen_families.add(family)
            picked.append(parsed)
        if len(picked) >= count:
            break
    return picked


# --------------------------------------------------------------------------
# One car, or two or three that belong together.
# --------------------------------------------------------------------------

# How many candidates the planner is shown. The whole page is 50, and a
# longer list costs tokens without helping: the comparison that is worth
# making is between cars that are close in money and class, and those sit
# near each other once the list is sorted by price.
PLAN_CANDIDATES = 24

# The bands the candidate list is spread across, cheapest first.
#
# A used-car auction page is mostly cheap cars, and the planner was shown
# the first two dozen it could use in page order. After a hundred-odd
# builds the cars still uncovered are the long tail, which is cheaper
# still: across a fortnight the channel chose nothing between $4,500 and
# $17,500 but one pair at $50,000, while the same pages carried an RS7,
# an M5 Competition and a Range Rover nobody ever saw.
#
# Each band gets its turn before any band gets a second car, so an
# expensive car reaches the planner whenever the page has one.
PRICE_BANDS = ((0, 15_000), (15_000, 30_000), (30_000, 60_000),
               (60_000, 120_000), (120_000, None))


def price_band(price, bands=PRICE_BANDS):
    """Which band a price falls in, or None when there is no price."""
    if not price:
        return None
    for index, (low, high) in enumerate(bands):
        if price >= low and (high is None or price < high):
            return index
    return None


def spread_by_price(entries, count, bands=PRICE_BANDS):
    """`count` of `entries`, taken a band at a time, order kept within each.

    Round robin rather than a quota, because no page has five cars over
    $120,000 and a quota would leave those places empty. A band that
    runs out simply stops being asked, so a thin top end costs nothing
    and a page with one Ferrari on it puts that Ferrari in front of the
    planner.
    """
    if count <= 0:
        return []
    queues = {}
    for entry in entries:
        queues.setdefault(price_band(entry.get("price"), bands), []).append(entry)
    # Priced bands in order, then the cars whose price the page did not
    # state: those are worth showing, but not ahead of a known figure.
    order = [band for band in range(len(bands)) if band in queues]
    if None in queues:
        order.append(None)
    picked = []
    while len(picked) < count and any(queues[band] for band in order):
        for band in order:
            if not queues[band]:
                continue
            picked.append(queues[band].pop(0))
            if len(picked) >= count:
                break
    return picked

PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["mode", "cars", "theme", "why"],
    "properties": {
        "mode": {"type": "string", "enum": ["single", "compare"]},
        # Indexes into the candidate list. One for single, two or three
        # for compare.
        "cars": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 3},
        # Empty for a single car. For a comparison, what makes them one
        # video, in the words the script should open on.
        "theme": {"type": "string"},
        "why": {"type": "string"},
    },
}


AUTO_BRIEF = """Choose ONE of:

  - mode "single": one car that carries a whole video on its own. The odd,
    the cheap-and-surprising, the genuinely famous and the seriously
    expensive all work; a dull car in the middle of the market does not.

  - mode "compare": two or three cars that genuinely belong in the same
    video. Rivals people actually cross-shop -- a C63 against an M3 against
    an S4, three hot hatches, three ways into a V8 -- or the same money
    buying very different things. They must be close enough that choosing
    between them is a real question.

Pick a comparison ONLY when the cars truly belong together. Three unrelated
cars in one video is worse than one good car on its own, because the viewer
is given nothing to decide. If nothing on this list pairs up, choose single.

Do not default to the cheapest cars on the list. The list is deliberately
spread across the whole range, from a few thousand to a few hundred
thousand, and the expensive end is as worth building as the bargain end:
the money itself is a reason to watch. Choose on whether the car or the
comparison is interesting, not on what it cost."""

COMPARE_BRIEF = """Today is a comparison: answer with mode "compare" and three cars, or two
if the list genuinely only supports two.

Pick the three that most belong in one video. Rivals people actually
cross-shop -- a C63 against an M3 against an S4, three hot hatches, three
ways into a V8 -- or the same money buying very different things. They
must be close enough that choosing between them is a real question.

If nothing on this list pairs up well, still choose the closest three and
say so in "why". The shape of today's video is already decided.

Do not default to the cheapest cars on the list. It is deliberately spread
across the whole range, and two supercars against each other is as good a
video as two hot hatches."""


def plan_prompt(candidates, want="auto"):
    lines = []
    for index, car in enumerate(candidates):
        price = f"${car['price']:,}" if car.get("price") else "price not stated"
        lines.append(f"{index}: {car['year']} {car['make']} {car['model']} -- sold {price}")
    listing = "\n".join(lines)
    choice = COMPARE_BRIEF if want == "compare" else AUTO_BRIEF
    return f"""Today's car video comes from this list of recently sold cars.

{listing}

{choice}

Answer with the indexes, and for a comparison a short theme in the words
the script should open on, e.g. "three German saloons under thirty grand".

Answer with the indexes, and for a comparison a short theme in the words
the script should open on, e.g. "three German saloons under thirty grand".
"""


def _plain(text):
    """House style: no em or en dashes in anything a person will read."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from youtube_metadata import plain_dashes

    return plain_dashes(text)


def _fallback(candidates, want, why):
    """Today's video when the planner's answer cannot be used.

    A single car, normally: a comparison assembled from a bad answer is
    the one outcome worse than a solo video, three unrelated cars on
    screen together with narration insisting they belong. When a
    comparison was asked for outright, the shape is not the planner's to
    change, so take the closest cars by family instead.
    """
    if want != "compare" or len(candidates) < 2:
        return {"mode": "single", "cars": candidates[:1], "theme": "", "why": why}
    # Money, not variety. The first version of this took the three
    # highest-ranked cars from three different families and produced an
    # Audi RS7, a Ford F-150 Raptor and a 1997 BMW 540i: three unrelated
    # cars, which is the one thing the format cannot survive. Cars that
    # cost about the same at least share a premise a viewer can argue
    # with -- this much money, three ways to spend it.
    priced = [car for car in candidates if car.get("price")]
    if len(priced) < 2:
        return {"mode": "compare", "cars": candidates[:2], "theme": "", "why": why}
    priced.sort(key=lambda car: car["price"])
    best, spread = None, None
    for start in range(len(priced)):
        window, families = [], set()
        for car in priced[start:]:
            family = car_family(car.get("make", ""), car.get("model", ""))
            if family in families:
                continue
            families.add(family)
            window.append(car)
            if len(window) == 3:
                break
        if len(window) < 2:
            continue
        # How far apart the cheapest and dearest of the window are, as a
        # fraction of the cheaper one.
        gap = (window[-1]["price"] - window[0]["price"]) / max(1, window[0]["price"])
        if spread is None or gap < spread:
            best, spread = window, gap
    if not best:
        return {"mode": "compare", "cars": priced[:2], "theme": "", "why": why}
    low, high = best[0]["price"], best[-1]["price"]
    theme = (f"{len(best)} cars for about ${low:,}" if low == high
             else f"{len(best)} cars between ${low:,} and ${high:,}")
    return {"mode": "compare", "cars": best, "theme": theme, "why": why}


def plan_day(candidates, ask=None, want="auto"):
    """{"mode", "cars": [listing, ...], "theme"} for today's video.

    `want` is "auto" when the shape is the planner's to choose and
    "compare" when it has already been decided elsewhere.
    """
    if not candidates:
        return None
    if len(candidates) == 1:
        return {"mode": "single", "cars": candidates[:1], "theme": "", "why": "only one car"}
    try:
        answer = (ask or _ask_plan)(candidates, want)
    except Exception as error:  # noqa: BLE001 - a plan is not worth the day
        print(f"[pick] Could not plan the day ({error}).")
        return _fallback(candidates, want, "planner failed")

    indexes = [i for i in (answer or {}).get("cars", []) if isinstance(i, int)
               and 0 <= i < len(candidates)]
    # Deduped, because the same index twice would put one car on screen
    # against itself.
    indexes = list(dict.fromkeys(indexes))
    mode = (answer or {}).get("mode")
    if mode == "compare" and len(indexes) >= 2:
        chosen = [candidates[i] for i in indexes[:3]]
        return {"mode": "compare", "cars": chosen,
                # The planner writes in prose and reaches for an en dash
                # ("$35-39K") the way prose does. The theme travels into
                # the script's brief and, through it, towards the title,
                # and nothing on this channel uses a wide dash.
                "theme": _plain(answer.get("theme")),
                "why": _plain(answer.get("why"))}
    if indexes and want != "compare":
        return {"mode": "single", "cars": [candidates[indexes[0]]], "theme": "",
                "why": (answer or {}).get("why", "")}
    return _fallback(candidates, want, "unusable plan")


def _ask_plan(candidates, want="auto"):
    from openai import OpenAI

    from openai_models import with_text_model
    from openai_retry import with_openai_retry

    response = with_text_model(lambda chosen: with_openai_retry(lambda: OpenAI().responses.create(
        model=chosen,
        input=plan_prompt(candidates, want),
        text={"format": {"type": "json_schema", "name": "day_plan",
                         "strict": True, "schema": PLAN_SCHEMA}},
    )))
    return json.loads(response.output_text.strip())


def load_feeds(path):
    path = Path(path)
    if not path.exists():
        raise SystemExit(
            f"[pick] No signal feeds configured at {path}. Create it with "
            '{"channels": ["UC..."]} -- channel ids, not @handles.')
    data = json.loads(path.read_text(encoding="utf-8"))
    channels = data.get("channels") or []
    if not channels:
        raise SystemExit(f"[pick] {path} lists no channels.")
    return channels


def pick_from_auctions(listings_path, covered, count, min_price, max_price):
    """Today's cars, from a scraped index page."""
    payload = json.loads(Path(listings_path).read_text(encoding="utf-8"))
    listings = payload.get("listings") or []
    if not listings:
        raise SystemExit(
            f"[pick] {payload.get('page', 'that page')} returned no listings"
            + (f" ({payload['error']})" if payload.get("error") else "")
            + ". Nothing to build today.")
    print(f"[pick] {len(listings)} listing(s) on {payload.get('page')}.")
    # The whole page's worth of usable cars, then a spread across the
    # price bands rather than the first `count` in page order.
    usable = choose_auctions(listings, covered, count=len(listings),
                             min_price=min_price, max_price=max_price)
    picked = spread_by_price(usable, count)
    if picked:
        shown = sorted(
            {price_band(entry.get("price")) for entry in picked} - {None})
        print(f"[pick] {len(usable)} usable, showing {len(picked)} across "
              f"{len(shown)} price band(s).")
    if not picked:
        raise SystemExit(
            "[pick] Every car on that page is already built, or none is inside the price "
            "band. Nothing to build today.")
    return picked


def main():
    parser = argparse.ArgumentParser(description="Choose today's car, without a person.")
    parser.add_argument("--source", choices=("auctions", "feed"), default="auctions",
                        help="Where the car comes from. Cars & Bids by default: the listing "
                             "brings its own gallery and its own sold price.")
    parser.add_argument("--listings", default="",
                        help="auctions mode: the JSON written by scrape-carsandbids-list.js.")
    parser.add_argument("--count", type=int, default=1, help="How many cars to pick.")
    parser.add_argument("--solo", action="store_true",
                        help="Skip the planner and take one car, whatever today's list holds.")
    parser.add_argument("--compare", action="store_true",
                        help="Today is a comparison; the planner chooses which cars, not whether.")
    parser.add_argument("--min-price", type=int, default=0)
    parser.add_argument("--max-price", type=int, default=0)
    parser.add_argument("--feeds", default=str(DEFAULT_FEEDS_PATH))
    parser.add_argument("--covered", default="",
                        help="Newline- or comma-separated build ids already made.")
    parser.add_argument("--out", default="", help="Write the pick here as JSON.")
    args = parser.parse_args()

    covered = covered_cars(re.split(r"[\s,]+", args.covered) if args.covered else [])
    print(f"[pick] {len(covered)} car(s) already built.")

    if args.source == "auctions":
        if not args.listings:
            raise SystemExit("[pick] auctions mode needs --listings.")
        # A pool rather than one car, because the planner can only find a
        # comparison among cars it has been shown.
        candidates = pick_from_auctions(args.listings, covered, PLAN_CANDIDATES,
                                        args.min_price, args.max_price)
        plan = ({"mode": "single", "cars": candidates[:1], "theme": "", "why": "asked for one"}
                if args.solo
                else plan_day(candidates, want="compare" if args.compare else "auto"))
        if not plan:
            raise SystemExit("[pick] Nothing to build today.")
        for entry in plan["cars"]:
            price = f"${entry['price']:,}" if entry["price"] else "price not stated"
            print(f"[pick] {entry['year']} {entry['make']} {entry['model']} -- {price}")
        print(f"[pick] Today is a {plan['mode']} video"
              + (f": {plan['theme']}" if plan.get("theme") else "")
              + (f" ({plan['why']})" if plan.get("why") else ""))
        payload = json.dumps(plan, indent=2)
        Path(args.out).write_text(payload, encoding="utf-8") if args.out else print(payload)
        return 0

    entries = []
    for channel in load_feeds(args.feeds):
        try:
            entries.extend(parse_feed(fetch_feed(feed_url(channel))))
        except Exception as error:  # noqa: BLE001 - one dead feed is not the day
            print(f"[pick] Could not read {channel}: {error}")
    if not entries:
        raise SystemExit("[pick] No videos found in any feed, so there is nothing to pick from.")
    entries.sort(key=lambda item: item.get("published", ""), reverse=True)
    print(f"[pick] {len(entries)} recent video(s) to consider.")

    picked = choose(entries, covered)
    if not picked:
        raise SystemExit("[pick] Nothing new to build today -- every recent car is already made.")
    print(f"[pick] Today: {picked['make']} {picked['model']} "
          f"({picked.get('start_year') or '?'}-{picked.get('end_year') or '?'})")
    if args.out:
        Path(args.out).write_text(json.dumps(picked, indent=2), encoding="utf-8")
    else:
        print(json.dumps(picked, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
