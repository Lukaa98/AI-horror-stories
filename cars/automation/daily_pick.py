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

from openai import OpenAI

from openai_models import with_text_model
from openai_retry import with_openai_retry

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


def car_slug(make, model=""):
    """A comparable name for one car.

    Deliberately coarse. "Mercedes-Benz E55 AMG" and "Mercedes E55 AMG"
    are the same video to a viewer, and a dedupe that misses that would
    have this channel post the same car twice in a fortnight -- which is
    the one mistake an unattended pipeline can make that a person would
    never make.
    """
    text = f"{make} {model}".lower()
    text = text.replace("mercedes-benz", "mercedes").replace("volkswagen", "vw")
    return "-".join(word for word in re.split(r"[^a-z0-9]+", text) if word)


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
    """Which car one video is about, or None when it cannot be told."""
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


def main():
    parser = argparse.ArgumentParser(description="Choose today's car, without a person.")
    parser.add_argument("--feeds", default=str(DEFAULT_FEEDS_PATH))
    parser.add_argument("--covered", default="",
                        help="Newline- or comma-separated build ids already made.")
    parser.add_argument("--out", default="", help="Write the pick here as JSON.")
    args = parser.parse_args()

    covered = covered_cars(re.split(r"[\s,]+", args.covered) if args.covered else [])
    print(f"[pick] {len(covered)} car(s) already built.")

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
