"""Build a Short comparing two or three cars under one theme.

A different shape of video from single_car_short's, and deliberately a
separate entry point rather than a flag on it: build_short is single-car to
its bones -- one make, one model, five photo slots, one market value, one
set of notes -- and threading a list through all of it would have meant
touching every one of those four hundred lines to serve a format none of
them were written for.

Almost nothing here is new work. The renderer takes a flat list of photo
paths and a manifest whose scenes are each "some narration, a headline, and
one picture"; the narration, the word
alignment, the mouth timeline, the photo handling, the plate blurring and
the start-up clip are all imported and behave as they always have. What is
new is two things: a script that counts down instead of touring one car,
and knowing which car each beat is about so the right photo is on screen
while it is being talked about.

The format is read off a real video rather than invented: a theme with a
teaser ("the three cheapest ways into a V8 AMG, and the cheapest one makes
500 horsepower"), then number three, number two, number one, each with its
engine, its real power figure and what it costs today, and then a turn at
the end -- "now the catch" -- that takes something back. The catch is the
part that makes it an argument rather than a list, so it is required here
the same way the closing question is required in the single-car script.
"""
import argparse
import json
import re
import subprocess
from pathlib import Path

from openai import OpenAI

from narrator_video import (COMPARE_TOP_STACK_RATIO, render_narrator_video,
                            _media_zone_geometry)
import openai_usage

from compare_frame import write_comparison, write_spotlight
from narrator_script import (_extract_wav, build_mouth_timeline, narration_settings,
                             synthesize_narration)
from openai_models import with_text_model
from openai_retry import credits_available, with_openai_retry
from photo_story import collect_photo_sections
from thumbnail import build_thumbnail
from youtube_metadata import (DESCRIPTION_LIMIT, FIXED_TAGS, TAGS_TOTAL_LIMIT, TITLE_LIMIT,
                              fix_name, photo_credit, plain_dashes)
from single_car_short import (CANVAS, FAST_TTS_SPEED, OUTPUT_ROOT, SCRAPER_DIR,
                              _plain_dashes_everywhere, _strip_citations,
                              add_narration_lead_in, fetch_engine_clip, gather_manual_media,
                              normalize_audio_duration, pad_tail_silence, prepend_engine_clip,
                              transcribe_word_timeline)


# How long a comparison runs, and how many words that is, by how many cars
# are in it.
#
# The reference video is three cars in about sixty seconds. That is not the
# same arithmetic as the single-car styles: a comparison spends words on
# structure ("and the cheapest of the three") that a tour does not, and
# every car needs its own engine, its own number and its own price or the
# beat is not worth including. Two cars get proportionally less rather than
# half, because the hook and the catch are paid for once however many cars
# follow them.
COMPARE_STYLES = {
    2: {"seconds": 45.0, "window": (40.0, 50.0), "words": (112, 126), "scenes": (5, 7)},
    3: {"seconds": 58.0, "window": (53.0, 64.0), "words": (148, 166), "scenes": (7, 9)},
}

# The five slots a car can have a photo in, same names and same meaning as
# the single-car form, so the dashboard's photo row is reusable as it is.
PHOTO_SLOTS = ("front", "side", "rear", "engine", "interior")


def parse_cars(raw):
    """The --cars payload, validated into a list of 2 or 3 car dicts.

    Raises SystemExit rather than returning something half-formed: a
    comparison built from two cars when three were asked for is a different
    video, not a degraded one, and it would not be noticed until it was
    watched.
    """
    try:
        cars = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError) as error:
        raise SystemExit(f"[compare] --cars is not valid JSON: {error}")
    # {"theme": ..., "cars": [...]} as well as a bare list, because the
    # theme has to travel inside this payload rather than beside it:
    # workflow_dispatch takes 25 inputs in total and the research workflow
    # has had all 25 since before this mode existed. An input of its own
    # for the theme would not have failed this mode -- it would have
    # stopped every mode from being dispatched at all.
    if isinstance(cars, dict):
        cars = cars.get("cars")
    if not isinstance(cars, list):
        raise SystemExit("[compare] --cars must be a list of cars, or {theme, cars: [...]}.")
    if len(cars) not in COMPARE_STYLES:
        raise SystemExit(
            f"[compare] A comparison takes two or three cars; {len(cars)} were given. "
            f"Supported: {sorted(COMPARE_STYLES)}.")
    cleaned = []
    for index, car in enumerate(cars):
        if not isinstance(car, dict):
            raise SystemExit(f"[compare] Car {index + 1} is not an object.")
        photos = car.get("photos") if isinstance(car.get("photos"), dict) else {}
        entry = {
            "url": (car.get("url") or "").strip(),
            "label": (car.get("label") or "").strip(),
            "worth": (car.get("worth") or "").strip(),
            "notes": (car.get("notes") or "").strip(),
            "photos": {slot: (photos.get(slot) or "").strip() or None for slot in PHOTO_SLOTS},
            "blur": photos.get("blur") if isinstance(photos.get("blur"), dict) else None,
            "engine_clip": car.get("engine_clip") or None,
        }
        if not entry["url"] and not entry["label"]:
            raise SystemExit(
                f"[compare] Car {index + 1} has neither a listing URL nor a name. "
                "Every car in a comparison needs one or the other.")
        cleaned.append(entry)
    return cleaned


def theme_in(raw):
    """The theme carried inside the --cars payload, or "".

    Travels with the cars for the reason parse_cars gives: there is no
    input left on the workflow to give it one of its own.
    """
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return ""
    return (payload.get("theme") or "").strip() if isinstance(payload, dict) else ""


def _compare_schema(car_count, max_scenes):
    """The scene schema for a side-by-side comparison.

    No car_index and no ranking, which is what changed when this stopped
    being a countdown. Every scene shows every car, so a beat is about a
    subject -- the engines, the interiors, the numbers -- rather than
    about one of the cars. media_type is therefore load-bearing rather
    than decorative: it decides which photo of EACH car is composited into
    that scene's frame, so "interior" puts all three interiors up at once
    and the narration can compare them while they are on screen.
    """
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["theme", "youtube_title", "cars", "scenes"],
        "properties": {
            # What makes these one video -- "three German saloons under
            # thirty grand". Used for the title and the opening headline.
            "theme": {"type": "string"},
            "youtube_title": {"type": "string"},
            # The same four facts for every car, in the order they were
            # given. This is what makes the script a comparison rather
            # than two tours back to back: asked for free text, the model
            # praised one car's engine and another car's cabin, which
            # tells a viewer nothing because the two are never measured
            # against each other. Filling one grid forces the axes to
            # match, and the figures here are also what the badges on
            # screen show.
            "cars": {
                "type": "array", "minItems": car_count, "maxItems": car_count,
                "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["label", "horsepower", "zero_to_sixty_seconds",
                                 "price_today", "the_catch"],
                    "properties": {
                        "label": {"type": "string"},
                        "horsepower": {"type": ["integer", "null"]},
                        "zero_to_sixty_seconds": {"type": ["number", "null"]},
                        # What one costs now, as it would be said out
                        # loud: "around $9,000", "from $3,500".
                        "price_today": {"type": "string"},
                        # The thing that stops it being the obvious
                        # answer. A comparison with no catches is an
                        # advert for all three.
                        "the_catch": {"type": "string"},
                    },
                },
            },
            "scenes": {
                "type": "array", "minItems": 5, "maxItems": max_scenes,
                "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["media_type", "focus", "headline", "narration",
                                 "photo_label", "stat_label", "stat_value",
                                 "stat_label_2", "stat_value_2",
                                 "rival_make", "rival_model", "main_horsepower",
                                 "rival_horsepower", "main_quarter_mile_seconds",
                                 "rival_quarter_mile_seconds"],
                    "properties": {
                        # Which view of every car this beat is spoken over.
                        "media_type": {"type": "string",
                                       "enum": ["exterior", "engine", "interior", "detail", "wheel"]},
                        # Which car is on screen alone for this beat, 1-based,
                        # or null for all of them stacked together. The open
                        # and the verdict are null; the beat about one car's
                        # engine names that car, and it fills the frame.
                        "focus": {"type": ["integer", "null"]},
                        "headline": {"type": "string"},
                        "narration": {"type": "string"},
                        "photo_label": {"type": ["string", "null"]},
                        "stat_label": {"type": ["string", "null"]},
                        "stat_value": {"type": ["string", "null"]},
                        "stat_label_2": {"type": ["string", "null"]},
                        "stat_value_2": {"type": ["string", "null"]},
                        # Carried and always null, so every .get() in the
                        # renderer keeps working without this module having
                        # to know which of them are load-bearing.
                        "rival_make": {"type": ["string", "null"]},
                        "rival_model": {"type": ["string", "null"]},
                        "main_horsepower": {"type": ["integer", "null"]},
                        "rival_horsepower": {"type": ["integer", "null"]},
                        "main_quarter_mile_seconds": {"type": ["number", "null"]},
                        "rival_quarter_mile_seconds": {"type": ["number", "null"]},
                    },
                },
            },
        },
    }


# Which beats each kind of photo can carry. A beat whose pictures do not
# exist is worse than one fewer beat: "pop the hoods" over a photo of a
# door is the script describing a video that was not made.
VIEW_BEATS = {"front": "exterior", "side": "exterior", "rear": "exterior",
              "engine": "engine", "interior": "interior"}


def available_views(by_car):
    """The media_types every car can actually be shown in."""
    views = set()
    for photos in by_car or []:
        for slot in photos:
            beat = VIEW_BEATS.get(slot)
            if beat:
                views.add(beat)
    # Only count a view the WHOLE row can show: one car's engine bay
    # against two blank bands is not a comparison of engines.
    shared = set(views)
    for photos in by_car or []:
        mine = {VIEW_BEATS[slot] for slot in photos if slot in VIEW_BEATS}
        shared &= mine
    return shared or views


def compare_prompt(cars, style, theme_hint="", views=None):
    """The instruction for one side-by-side comparison script."""
    low, high = style["words"]
    scene_low, scene_high = style["scenes"]
    count = len(cars)
    position_words = {2: "two", 3: "three"}[count]
    third = " then 3" if count == 3 else ""
    focus_values = "1, 2 or 3" if count == 3 else "1 or 2"
    lines = []
    for index, car in enumerate(cars):
        bits = [f"CAR {index + 1}: {car['label'] or car['url']}"]
        if car["url"]:
            bits.append(f"listing: {car['url']}")
        if car["worth"]:
            # Rounded, and described as the market rather than as this
            # car. Given the exact hammer price the script said "fifty
            # five hundred dollars", which is what one example made on
            # one Tuesday, not what the model costs.
            bits.append(f"what this model goes for: {_about(car['worth'])}. Say roughly this, "
                        "never an exact figure, and never qualify it.")
        if car["notes"]:
            bits.append(f"things to cover, best first: {car['notes']}")
        lines.append("\n  ".join(bits))
    roster = "\n".join(lines)
    allowed = sorted(views) if views else ["exterior", "engine", "interior"]
    # Said plainly, because the model cannot see the gallery and will
    # happily write "pop both hoods" for cars whose bonnets were never
    # photographed. The pictures decide what the beats can be about.
    views_line = (
        "PHOTOGRAPHS AVAILABLE: " + ", ".join(allowed) + ". These are the only values\n"
        "media_type may take, and the only subjects a beat may be about. "
        + ("Do not write a beat about the engines: there are no engine photographs, and a "
           '"pop the hoods" spoken over a photo of a door is the script describing a video '
           "that was not made.\n" if "engine" not in allowed else "")
        + ("Do not write a beat about the cabins: there are no interior photographs.\n"
           if "interior" not in allowed else ""))

    theme_line = (f"The theme is: {theme_hint}\n" if theme_hint else
                  "Work out what makes these one comparison -- the class they share, the money "
                  "they cost, the job they do -- and open on that.\n")
    return f"""Write one vertical car-video script comparing {position_words} cars.

{theme_line}
The cars:
{roster}

Use web search and verify every number you state. Never invent a figure.

THIS IS A COMPARISON OF MODELS, NOT OF THREE PARTICULAR CARS. The
listings are where the photographs and a sense of the money came from,
and nothing else. Never mention anything that is true only of one
example: its accident history, its modifications, its service records,
its mileage, its paperwork, whether it sold or what it sold for, or
what a listing did or did not state. A viewer shopping for one of these
cannot buy the car in the photograph, so a video about that car's
exhaust tells them nothing. Faults belong in only as what the MODEL is
known for -- "the timing chain is the one to check on these" -- never as
what this one has.

Prices are approximate and about the model: "these go for around five
grand", not "it sold for fifty-five hundred dollars".

HOW THIS VIDEO LOOKS, which decides how it has to be written. Every scene
is one picture, and `focus` chooses which of two kinds it is:

  - focus null: all {position_words} cars stacked one above the other, in the same
    order throughout, showing the SAME view of each -- all the exteriors,
    or all the engine bays, or all the interiors. `media_type` picks which,
    and it applies to every car at once.

  - focus {focus_values}: that one car alone, filling the screen, with its name
    and its price on it. The others are not visible during that beat.

A focus-null beat is about a SUBJECT and must compare the cars on the thing
the viewer is looking at while you say it, because all of them are up at
once. A focused beat is about THAT car, and the words must still place it
against the others: what it has that they do not, where it loses, whether
it is the cheap one or the quick one. "It makes 306 horsepower" is a fact;
"306 horsepower, the least here, and the only one that is rear-wheel drive"
is a comparison. Write the second kind. Never say "number two" or "number
three": this is not a countdown and nothing is ranked.

STRUCTURE:
1. OPEN with focus null, all {position_words} cars on screen, on what makes these one
   comparison and what is at stake, naming every one of them. media_type
   "exterior".
2. One focused beat per car, in order, 1 then 2{third}. Give each its real
   power figure, what it costs today, and its catch, and say in the same
   breath how that compares with the others.
3. At least one focus-null beat in the middle where the same view of all
   {position_words} is up and you compare them directly on it -- the engine bays or
   the interiors. Use media_type "engine" or "interior" there.
4. END with focus null and a direct question to the viewer asking which one
   they would take. Not a summary. A closing scene that restates what you
   just said is a failed ending.

Fill in the "cars" grid first, with the same four facts for every car, and
write the scenes from it. Every figure you put in that grid must be a real
researched number for that exact car, and the narration must agree with it.

{views_line}
Write {low}-{high} words in total across {scene_low}-{scene_high} scenes -- count as you
go, this is a hard requirement. Each scene's "narration" is the exact words
spoken over that beat, and all of them joined in order are the whole script,
so each must read naturally alone and flowing into the next.

Short spoken sentences, natural contractions, no em dashes. Do not imitate
or quote any creator. Give every scene a headline of two to five words that
is a complete claim a stranger can read on its own -- "THREE WAYS TO 500 HP"
works, "AMG" does not.

In the "cars" grid, "price_today" is a short spoken price and nothing
else: "$8,700", or "from $5,500". No brackets, no hedging, no sources --
it is printed under the car's name on screen, where there is room for a
price and not for a sentence.

Set stat_label/stat_value (and the _2 pair when there is a second worth
showing) to the hard numbers for that beat. Leave rival_make, rival_model,
main_horsepower, rival_horsepower and both quarter-mile fields null on every
scene.
"""


# A price, and nothing after it. The model hedges in brackets when it
# cannot verify a figure, which is honest and unusable: the string is
# printed under a car's name on a frame that has room for a price.
_PRICE = re.compile(r"(?:from\s+|about\s+|around\s+|under\s+)?[$£€]\s?[\d,]+(?:k\b)?",
                    re.IGNORECASE)


def _price_only(value):
    found = _PRICE.search(value or "")
    if found:
        return found.group(0).strip()
    # No recognisable price: drop anything bracketed and keep it short,
    # rather than printing a sentence under the car.
    cleaned = re.sub(r"\s*[\(\[].*?[\)\]]", "", value or "").strip(" .,-")
    if len(cleaned) <= 24:
        return cleaned
    # On a word, not through one: half a word under a car reads as a
    # rendering fault rather than a short label.
    return cleaned[:24].rsplit(" ", 1)[0].strip(" .,-")


def _about(worth):
    """A price as a range the model trades in, not one hammer price.

    "$5,500" is what one example made on one Tuesday. Rounded, it is
    what the car costs, which is the only version of the number a
    viewer can act on.
    """
    from cars_and_bids import format_current_value

    digits = re.sub(r"[^\d]", "", worth or "")
    if not digits:
        return worth or ""
    rounded = format_current_value(int(digits))
    return f"around {rounded}" if rounded else (worth or "")


def _request_compare_package(prompt, car_count, max_scenes):
    """One comparison script from the model, with web search."""
    response = with_text_model(lambda chosen: with_openai_retry(lambda: OpenAI().responses.create(
        model=chosen,
        input=prompt,
        tools=[{"type": "web_search_preview"}],
        text={
            "format": {
                "type": "json_schema", "name": "compare_short", "strict": True,
                "schema": _compare_schema(car_count, max_scenes),
            },
        },
    )))
    package = json.loads(response.output_text.strip())
    for scene in package["scenes"]:
        scene["narration"] = _strip_citations(scene["narration"])
    # The grid too. Web search puts its sources inline, and the catch
    # came back carrying a bracketed markdown link with a tracking
    # parameter in it -- fine in a transcript, not in a video.
    for fact in package.get("cars") or []:
        for key in ("price_today", "the_catch", "label"):
            if isinstance(fact.get(key), str):
                fact[key] = _strip_citations(fact[key])
        fact["price_today"] = _price_only(fact.get("price_today", ""))
    package["script"] = " ".join(scene["narration"] for scene in package["scenes"])
    return package


def research_comparison(cars, theme_hint="", max_attempts=3, views=None):
    """A verified side-by-side comparison script for these cars."""
    style = COMPARE_STYLES[len(cars)]
    prompt = compare_prompt(cars, style, theme_hint, views)
    package = None
    for attempt in range(1, max_attempts + 1):
        package = _request_compare_package(prompt, len(cars), style["scenes"][1])
        problems = compare_violations(package, cars, views)
        if not problems:
            break
        print(f"[compare] Attempt {attempt}: {len(problems)} problem(s) -- " + "; ".join(problems))
        if attempt < max_attempts:
            prompt = (compare_prompt(cars, style, theme_hint, views)
                      + "\n\nYour previous attempt had these problems. Fix every one:\n"
                      + "\n".join(f"- {problem}" for problem in problems))
    problems = compare_violations(package, cars, views)
    if problems:
        # Shipped anyway, loudly, exactly as the single-car build does.
        package["rule_violations"] = problems
        print(f"[compare] Shipping with {len(problems)} rule(s) still broken: "
              + "; ".join(problems))
    return _plain_dashes_everywhere(package)


def compare_violations(package, cars, views=None):
    """Everything wrong with a comparison script, in plain words."""
    problems = []
    scenes = (package or {}).get("scenes") or []
    if not scenes:
        return ["there are no scenes at all"]
    style = COMPARE_STYLES[len(cars)]
    script = (package.get("script") or "")
    words = len(script.split())
    low, high = style["words"]
    if words < low:
        problems.append(f"the script is {words} words, under the {low}-word floor")
    if words > high:
        problems.append(f"the script is {words} words, over the {high}-word cap")
    # Every car has to be named somewhere, because every car is on screen
    # the whole time -- one that is never mentioned is a picture the
    # viewer is left to explain to themselves.
    lowered = script.lower()
    for index, car in enumerate(cars):
        label = (car.get("label") or "").lower()
        words_in = [w for w in re.split(r"[^a-z0-9]+", label) if len(w) > 2]
        if words_in and not any(w in lowered for w in words_in):
            problems.append(f"car {index + 1} ({car.get('label')}) is never named in the script")
    for index, scene in enumerate(scenes):
        headline = (scene.get("headline") or "").strip()
        if not headline:
            problems.append(f"scene {index + 1} has no headline")
        elif len(headline.split()) < 2:
            problems.append(f"scene {index + 1}'s headline \"{headline}\" is one word, not a claim")
    # The views have to move. Every scene on "exterior" is the same
    # picture held for a minute.
    types = [scene.get("media_type") for scene in scenes]
    if len(set(types)) < 2:
        problems.append("every scene shows the same view, so the picture never changes")
    if views:
        for index, kind in enumerate(types):
            beat = "exterior" if kind in ("wheel", "detail") else kind
            if beat and beat not in views:
                problems.append(
                    f"scene {index + 1} is about the {kind}, and there are no {kind} "
                    "photographs of these cars to show while it is said")
    if not re.search(r"\?\s*$", (scenes[-1].get("narration") or "").strip()):
        problems.append("the last scene does not end on a question to the viewer")
    problems.extend(_structure_violations(scenes, cars))
    problems.extend(_fact_violations(package, cars))
    return problems


# Words that place one car against the others. A focused beat is the
# only place a comparison can quietly stop comparing -- one car is on
# screen alone, and a paragraph about it reads fine in isolation while
# telling the viewer nothing about the choice they came for.
COMPARATIVE_CUES = (
    "than", "cheapest", "cheaper", "dearest", "priciest", "quickest", "quicker",
    "fastest", "faster", "slowest", "slower", "most", "least", "best", "worst",
    "only one", "bargain", "undercuts", "beats", "either", "any of them",
    "the others", "the other", "both", "all three", "here", "same money",
)


# Things that are true of the example in the photographs and of nothing
# else. The first finished comparison talked about one car's accident
# history and another's aftermarket exhaust, and a third video said a
# Land Cruiser "did not sell" -- facts about an auction, in a video about
# what to buy.
LISTING_ONLY = {
    "accident history": "one car's paperwork",
    "did not sell": "how one auction ended",
    "didn't sell": "how one auction ended",
    "no reserve": "how one auction was run",
    "the listing": "the advert",
    "this example": "one car",
    "service records": "one car's paperwork",
    "window sticker": "one car's paperwork",
    "clean title": "one car's paperwork",
    "salvage title": "one car's paperwork",
    "sold for": "one sale",
    "it sold at": "one sale",
    "the seller": "one advert",
    "current owner": "one car",
    "supplied estimate": "a hedge",
}


def _structure_violations(scenes, cars):
    """What is wrong with the shape of the video, as opposed to its words."""
    problems = []
    count = len(cars)
    focuses = [scene.get("focus") for scene in scenes]
    for index, focus in enumerate(focuses):
        if focus is not None and not (isinstance(focus, int) and 1 <= focus <= count):
            problems.append(
                f"scene {index + 1} focuses on car {focus!r}, which is not one of the {count}")
    if focuses and focuses[0] is not None:
        problems.append("the first scene is one car alone; the open has to show all of them")
    if focuses and focuses[-1] is not None:
        problems.append("the last scene is one car alone; the verdict has to show all of them")
    named = [f for f in focuses if isinstance(f, int) and 1 <= f <= count]
    missing = [n for n in range(1, count + 1) if n not in named]
    if missing:
        problems.append(
            "car " + " and ".join(str(n) for n in missing)
            + " never gets a beat of its own, so it is only ever a third of the screen")
    # In order, because the badge and the name are the only thing tying a
    # close-up back to the row. Jumping 1, 3, 2 makes the row meaningless.
    first_seen = []
    for focus in named:
        if focus not in first_seen:
            first_seen.append(focus)
    if first_seen != sorted(first_seen):
        problems.append(
            f"the cars get their close-ups out of order ({first_seen}), "
            "so the stacked row stops telling the viewer which is which")
    if all(f is not None for f in focuses[1:-1]):
        problems.append(
            "there is no beat in the middle with all of them on screen, "
            "which is the only place they can actually be compared side by side")
    for index, scene in enumerate(scenes):
        if scene.get("focus") is None:
            continue
        text = (scene.get("narration") or "").lower()
        others = [car.get("label", "").lower() for i, car in enumerate(cars)
                  if i != scene["focus"] - 1]
        other_named = any(word in text for label in others
                          for word in re.split(r"[^a-z0-9]+", label) if len(word) > 2)
        if not other_named and not any(cue in text for cue in COMPARATIVE_CUES):
            problems.append(
                f"scene {index + 1} is about car {scene['focus']} and never measures it "
                "against the others, so it is a review rather than a comparison")
    # Nothing is ranked here, and a script that says "number two" has
    # quietly turned back into the countdown this replaced.
    joined = " ".join((scene.get("narration") or "") for scene in scenes).lower()
    # Anything true of one example and not of the model. A viewer
    # shopping for one of these cannot buy the car in the photograph.
    for phrase, what in LISTING_ONLY.items():
        if phrase in joined:
            problems.append(
                f'the script says "{phrase}", which is about {what} rather than about the car')

    for phrase in ("number one", "number two", "number three", "in third", "in second"):
        if phrase in joined:
            problems.append(f'the script says "{phrase}" -- nothing in this video is ranked')
            break
    return problems


def _fact_violations(package, cars):
    """What is missing from the grid the scenes are written from."""
    problems = []
    facts = (package or {}).get("cars") or []
    if len(facts) != len(cars):
        return [f"the car grid has {len(facts)} car(s) in it, not {len(cars)}"]
    for index, fact in enumerate(facts):
        where = f"car {index + 1} ({cars[index].get('label') or '?'})"
        price = (fact.get("price_today") or "").strip()
        if not price:
            problems.append(f"{where} has no price in the grid, so there is nothing to compare")
        elif len(price) > 24 or "(" in price:
            problems.append(
                f"{where}'s price is \"{price}\", which is a sentence rather than a price, "
                "and it is printed under the car's name on screen")
        if not (fact.get("the_catch") or "").strip():
            problems.append(f"{where} has no catch in the grid, which makes it an advert")
        if not fact.get("horsepower"):
            problems.append(f"{where} has no power figure in the grid")
    powers = [fact.get("horsepower") for fact in facts]
    if all(powers) and len(set(powers)) == 1:
        problems.append("every car in the grid makes exactly the same power, which is suspect")
    return problems


# What the gallery scraper calls a shot, and which of our five slots it
# goes in. The labels come off the listing's own captions, so they cost
# nothing: the single-car build pays a model call per photo to sort them,
# and on a three-car comparison that bill would be tripled for pictures
# that are on screen for fifteen seconds each.
GALLERY_LABEL_SLOTS = {
    "front": "front", "front_3q": "front",
    "rear": "rear", "rear_3q": "rear",
    "side": "side", "exterior": "side", "highlight": "side",
    "engine": "engine",
    "interior": "interior",
}


SLOT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": list(PHOTO_SLOTS),
    "properties": {slot: {"type": ["integer", "null"]} for slot in PHOTO_SLOTS},
}

SLOT_PROMPT = """These are photographs from one {label} listing, numbered from 0.

Pick the best photograph for each of these five views, by number:

  front    - the car seen from the front or front three-quarter
  side     - the whole car in profile, side on
  rear     - the car from behind or rear three-quarter
  engine   - under the bonnet: the engine bay
  interior - inside the cabin: dashboard, seats, console

Rules. A number may be used once at most. Choose the photo where the car
fills the frame and the view is unmistakable. If no photograph shows a
view, answer null for it rather than offering a near miss: an empty
engine slot is handled, a dashboard labelled as an engine bay is not.
Documents, wheels alone, badges and close-up details belong to no slot.
"""


def classify_slots(images, label, ask=None):
    """{slot: url} for one car, from one look at its whole gallery.

    One call for the car, not one per photograph. The single-car build
    reviews every image separately, which on three cars would be forty
    calls; this asks once, with every photo attached at low detail, and
    costs about as much as a sentence.

    It exists because captions cannot answer the question. Cars & Bids
    files engine bays under "mechanical", and on a real listing forty-one
    of fifty images carried no section in their URL at all, so every one
    of them fell through to "exterior". A beat written as "pop both
    hoods" was then spoken over a photo of a door.
    """
    if not images:
        return {}
    try:
        answer = (ask or _ask_slots)(images, label)
    except Exception as error:  # noqa: BLE001 - captions are a usable second best
        print(f"[compare] Could not sort {label}'s photos ({error}); using the captions.")
        return {}
    slots, taken = {}, set()
    for slot in PHOTO_SLOTS:
        index = (answer or {}).get(slot)
        if not isinstance(index, int) or not (0 <= index < len(images)) or index in taken:
            continue
        taken.add(index)
        slots[slot] = images[index]["url"]
    return slots


def _ask_slots(images, label):
    from openai import OpenAI

    from cars_and_bids import _data_url
    from openai_models import with_cheap_model
    from openai_retry import with_openai_retry

    content = [{"type": "input_text", "text": SLOT_PROMPT.format(label=label or "car")}]
    for image in images:
        # Low detail: the question is "which view is this", which a
        # thumbnail answers. High detail would cost twenty times as much
        # to tell a bonnet from a dashboard.
        content.append({"type": "input_image", "image_url": _data_url(Path(image["path"])),
                        "detail": "low"})
    # The cheap ladder, not the writing one. "Which of these is the
    # engine bay" is a classification job, and it was being asked of the
    # model that writes the scripts.
    response = with_cheap_model(lambda chosen: with_openai_retry(lambda: OpenAI().responses.create(
        model=chosen,
        input=[{"role": "user", "content": content}],
        text={"format": {"type": "json_schema", "name": "photo_slots",
                         "strict": True, "schema": SLOT_SCHEMA}},
    )))
    return json.loads(response.output_text.strip())


def caption_slots(downloaded):
    """{slot: url} from the labels the listing's own captions carried.

    Free, and the fallback when the model cannot be reached. Coarse: a
    gallery whose images carry no section at all comes back as five
    exteriors and nothing else.
    """
    slots = {}
    for item in downloaded or []:
        url = (item or {}).get("url")
        if not url:
            continue
        labels = [str(item.get("primary_label") or "")] + list(item.get("labels") or [])
        stem = str(item.get("path") or "").split("-")[0]
        for name in [stem] + labels:
            slot = GALLERY_LABEL_SLOTS.get(name)
            if slot and slot not in slots:
                slots[slot] = url
                break
    return slots


# What gather_manual_media calls each view, and what this module calls
# it. The single-car build names a category after where the photo came
# from; a comparison asks for a view by slot.
CATEGORY_SLOTS = {
    "exterior_front": "front",
    "exterior_side": "side",
    "exterior_rear": "rear",
    "exterior_full": "side",
    "engine_bay": "engine",
    "interior": "interior",
}


def listing_photos(car, index, images_dir, scraper_dir=SCRAPER_DIR, run=None):
    """One car's five slots, scraped straight from its own listing.

    A comparison is handed a listing URL and nothing else -- the planner
    picks cars off an index page, which carries no gallery. Without this
    every scheduled comparison would stop at "car 1 has no photos".
    """
    dest = Path(images_dir) / f"car{index}" / "listing"
    dest.mkdir(parents=True, exist_ok=True)
    manifest_path = dest / "carsandbids-manifest.json"
    label = car.get("label") or ""
    bits = label.split()
    command = [
        "node", "src/scrape-carsandbids-gallery.js",
        f"--auction-url={car['url']}",
        f"--make={bits[1] if len(bits) > 1 else ''}",
        f"--model={' '.join(bits[2:]) if len(bits) > 2 else ''}",
        f"--query={label}",
        f"--out-dir={dest}",
        f"--out-json={manifest_path}",
        "--visual-highlight=",
    ]
    (run or subprocess.run)(command, cwd=scraper_dir, check=False)
    if not manifest_path.exists():
        return {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    downloaded = manifest.get("downloaded_images") or []
    images = [{"path": dest / item["path"], "url": item["url"]}
              for item in downloaded
              if item.get("path") and item.get("url") and (dest / item["path"]).is_file()]
    slots = classify_slots(images, car.get("label") or "")
    if not slots:
        slots = caption_slots(downloaded)
    print(f"[compare] Car {index + 1}: {len(slots)} slot(s) from the listing "
          + "(" + ", ".join(sorted(slots)) + ")")
    return slots


def _photos_by_car(cars, images_dir):
    """Each car's downloaded photos, keyed by slot.

    Per-car directories, because gather_manual_media names a file after
    the slot it came from and three cars sharing one would have left a
    single front.jpg between them.
    """
    by_car = []
    for index, car in enumerate(cars):
        car_dir = images_dir / f"car{index}"
        slots = {slot: url for slot, url in (car["photos"] or {}).items() if url}
        if not slots and car["url"]:
            slots = listing_photos(car, index, images_dir)
        if not slots:
            raise SystemExit(
                f"[compare] Car {index + 1} has no photos, and none could be scraped from its "
                "listing. Every car is on screen for most of a comparison, so every car "
                "needs at least one.")
        entry = {"make": car["label"], "model": "", "start_year": None, "end_year": None}
        # No facing direction: a comparison composites the photographs
        # as they are and never flips one, so the vision call that works
        # out which way a car points would be paid for and thrown away.
        gathered = gather_manual_media(slots, car_dir, entry, plate_boxes=car.get("blur"),
                                       need_facing=False)
        found = {}
        for item in gathered:
            # gather_manual_media reports a path relative to the PARENT of
            # the directory it was handed, and it was handed car<n>, so it
            # already says "car0/manual/side.jpg". Prefixing the car again
            # produced images/car0/car0/... -- a path that never resolved,
            # a band that silently stayed empty, and a finished video of
            # names and prices on a white card with no cars in it.
            item["path"] = f"images/{item['path']}"
            # Back to the five slot names this module asks its questions
            # in. gather_manual_media answers in the single-car build's
            # vocabulary -- "exterior_side", "engine_bay" -- so keying on
            # what it returns meant the exterior beats matched nothing at
            # all and fell through to the one key that did match. The
            # video opened on three dashboards.
            slot = CATEGORY_SLOTS.get(item.get("category"), item.get("category"))
            item["category"] = slot
            found.setdefault(slot or item.get("type"), item)
        by_car.append(found)
    return by_car


# Which of a car's photos stands in for each kind of beat, best first.
#
# Exterior beats list only exteriors. The opening shot used to fall
# through to "interior" for any car whose side shot had already been
# spent, so a video that opens on three cars opened on one Mercedes and
# two dashboards -- and a viewer cannot tell three convertibles apart
# from their cup holders.
VIEW_ORDER = {
    "exterior": ("side", "front", "rear"),
    "engine": ("engine",),
    "interior": ("interior",),
    "wheel": ("side", "front", "rear"),
    "detail": ("front", "rear", "side"),
}

# When a car genuinely has nothing of the kind a beat asked for. Better a
# recognisable car in the wrong view than a hole where the third car was,
# which leaves the viewer counting two.
LAST_RESORT = ("side", "front", "rear", "interior", "engine")


def _pick_view(photos, media_type, used):
    """One car's photo for this beat, preferring one not shown yet.

    Not shown yet matters as much as the kind: with the same side shot
    in the opening row and again in the car's own close-up, the cut
    between them reads as the video freezing.
    """
    order = VIEW_ORDER.get(media_type, VIEW_ORDER["exterior"])
    for want in order:
        item = photos.get(want)
        if item and item["path"] not in used:
            return item
    for want in order:
        item = photos.get(want)
        if item:
            return item
    for want in LAST_RESORT:
        item = photos.get(want)
        if item and item["path"] not in used:
            return item
    return next(iter(photos.values()), None)


def comparison_frames(scenes, by_car, cars, output_dir, media_box, facts=None):
    """One composited frame per scene: all the cars, or one of them.

    The renderer is handed a single picture per scene, as it always is,
    and that picture is either the whole row stacked or one car filling
    the box. Which, is the scene's `focus`. Holding the stacked row for
    the entire minute gives each car a third of the screen throughout,
    and at that size an interior is a smudge -- so the hook and the
    verdict are the row, and the beat about one car is that car.
    """
    frames_dir = output_dir / "images" / "_compare"
    media = []
    used = set()
    width, height = int(media_box[2]), int(media_box[3])
    labels = [car["label"] or f"Car {i + 1}" for i, car in enumerate(cars)]
    # The price under each name comes from the script when the model
    # researched one, because that is the figure the narration says out
    # loud, and falls back to what the listing sold for.
    facts = list(facts or [])
    sublabels = []
    for index, car in enumerate(cars):
        fact = facts[index] if index < len(facts) else {}
        sublabels.append((fact or {}).get("price_today") or car.get("worth") or "")
    for index, scene in enumerate(scenes):
        media_type = scene.get("media_type") or "exterior"
        focus = scene.get("focus")
        focused = (focus - 1) if isinstance(focus, int) and 1 <= focus <= len(cars) else None
        wanted = [focused] if focused is not None else range(len(by_car))
        chosen = {}
        for car_index in wanted:
            item = _pick_view(by_car[car_index], media_type, used)
            if item:
                used.add(item["path"])
                # A photo that was downloaded a moment ago and cannot be
                # found now is a wiring mistake, not a missing view. The
                # frame itself tolerates an unreadable file on purpose,
                # which is what hid the doubled path above all the way to
                # a finished upload.
                if not (output_dir / item["path"]).exists():
                    raise SystemExit(
                        f"[compare] Car {car_index + 1}'s photo is not where the build "
                        f"says it is: {item['path']}. Every scene would render empty.")
            chosen[car_index] = item
        out = frames_dir / f"scene-{index:02d}-{media_type}.png"
        if focused is not None:
            item = chosen[focused]
            # "2 of 3", not "#2". The badge says where this car sits in
            # the row the viewer has been looking at, which is what makes
            # a close-up legible. A "#2" would say it came second, and
            # nothing in this video is ranked.
            write_spotlight(output_dir / item["path"] if item else None, out,
                            label=labels[focused], sublabel=sublabels[focused],
                            badge=f"{focused + 1} of {len(cars)}", size=(width, height))
        else:
            paths = [output_dir / chosen[i]["path"] if chosen[i] else None
                     for i in range(len(by_car))]
            write_comparison(paths, out, labels=labels, size=(width, height),
                             sublabels=sublabels)
        media.append({
            "path": str(out.relative_to(output_dir)).replace("\\", "/"),
            "type": media_type, "category": media_type, "facing_direction": "unclear",
        })
    return media


# Taller than the video's media box: a thumbnail stacks the cars with no
# names beside them, so each one gets the full width and the row is read
# at a glance rather than studied.
THUMBNAIL_HERO = (1080, 1080)


def thumbnail_hero(by_car, cars, output_dir):
    """One image of every car, stacked, for the thumbnail. Or None.

    The exteriors, cut out, in the order they appear in the video, so the
    thumbnail and the first frame show the same three cars the same way
    round.
    """
    paths = []
    for photos in by_car:
        item = _pick_view(photos, "exterior", set())
        full = output_dir / item["path"] if item else None
        paths.append(full if full and full.is_file() else None)
    if not any(paths):
        return None
    out = output_dir / "images" / "_compare" / "thumbnail-hero.png"
    # No labels: the names are the thumbnail's own headline, and a second
    # set beside the cars would be read twice and believed once.
    write_comparison(paths, out, size=THUMBNAIL_HERO)
    return out


def short_name(label):
    """"2003 Mercedes-Benz SLK320" -> "MERCEDES".

    The marque alone, and only its first part: given a whole column to
    itself "MERCEDES-BENZ" was shrunk to fit and came out half the size
    of "BMW" beside it, which reads as a mistake rather than as a longer
    name. The year goes too -- four digits tell a viewer scanning a
    thumbnail nothing.
    """
    for word in str(label or "").split():
        if re.fullmatch(r"(19|20)\d\d", word):
            continue
        return re.split(r"[-/]", word)[0].upper()
    return ""


def model_name(label):
    """"2012 BMW 335i Convertible" -> "335I": the word after the marque.

    What tells two cars of the same make apart. Body styles are dropped
    with the year, because "Convertible" is not what distinguishes a
    335i from an M4 in a video where all three are convertibles.
    """
    words = [word for word in str(label or "").split()
             if not re.fullmatch(r"(19|20)\d\d", word)]
    for word in words[1:]:
        if word.lower() in BODY_WORDS:
            continue
        return word.upper()
    return ""


# Body styles, which never tell two cars apart in a comparison: they are
# usually what the cars have in common.
BODY_WORDS = {"convertible", "cabriolet", "coupe", "sedan", "saloon", "wagon", "avant",
              "roadster", "hatchback", "estate", "spyder", "spider", "targa", "cabrio"}


def column_names(labels):
    """One short, UNAMBIGUOUS name per car, for the table and thumbnail.

    The marque, normally. Two BMWs in one comparison headed two columns
    "BMW" and "BMW", which tells the viewer nothing and quietly makes
    the table unreadable, so a repeated marque gives way to the model.
    """
    marques = [short_name(label) for label in labels]
    names = []
    for index, marque in enumerate(marques):
        if marques.count(marque) > 1:
            names.append(model_name(labels[index]) or f"{marque} {index + 1}".strip())
        else:
            names.append(marque or f"CAR {index + 1}")
    return names


# How much of the script the transcript has to account for before its
# timings can be trusted. A partial transcript is the dangerous shape:
# the scene walk runs out of words part way through, every later scene
# inherits the previous one's span, and the pictures stop changing while
# the narration carries on. One build came back with 85 timings for a
# 158-word script and showed the pickup while it talked about the Lexus,
# the Porsche and the pickup's own engine bay in turn.
# Below this the transcript is not describing the same audio and its
# timings cannot be trusted at all. Above it, a partial transcript is
# used for as far as it reaches and the rest of the runtime is shared
# out by word count, so a video is not lost to a few missing words --
# the scene walk no longer freezes when it runs out, which is what made
# a partial transcript dangerous in the first place.
MIN_TIMELINE_COVERAGE = 0.4


def _aligned_timeline(audio_path, script, transcribe=None):
    """(word_timeline, error). An empty timeline means estimated timing."""
    transcribe = transcribe or transcribe_word_timeline
    spoken = max(1, len(str(script or "").split()))
    best, error = [], None
    for attempt in (1, 2):
        try:
            found = transcribe(audio_path) or []
        except Exception as exc:  # noqa: BLE001 - estimated timing beats no build
            error, found = str(exc), []
        if len(found) > len(best):
            best = found
        if len(best) >= spoken * MIN_TIMELINE_COVERAGE:
            return best, None
        if attempt == 1:
            print(f"[compare] The transcript covered {len(best)} of {spoken} words; "
                  "asking once more.")
    if not best:
        error = error or "the transcript came back empty"
    else:
        error = (f"the transcript covered only {len(best)} of {spoken} words, too little of "
                 "the script to time anything by")
    return [], error


def compare_specs(package, cars):
    """The table: a row per figure, a column per car.

    Built from the same grid the script was written from, so the numbers
    on screen and the numbers being spoken cannot drift apart. Short
    names, because three full labels would not fit three columns.
    """
    facts = (package or {}).get("cars") or []
    if not facts:
        return {}
    names = column_names([car.get("label") for car in cars])
    rows = [
        {"field": "horsepower", "title": "Power",
         "values": [f"{fact.get('horsepower')} hp" if fact.get("horsepower") else ""
                    for fact in facts]},
        {"field": "zero_to_sixty", "title": "0-60",
         "values": [f"{fact['zero_to_sixty_seconds']:.1f}s"
                    if fact.get("zero_to_sixty_seconds") else ""
                    for fact in facts]},
        # The table shows the figure alone. "around" belongs in the
        # narration, where there is room for it; in a column a third of
        # the table wide it is a word that shrinks the number.
        {"field": "price", "title": "Price",
         "values": [re.sub(r"^(?:around|about|roughly|from|under)\s+", "",
                           fact.get("price_today") or "", flags=re.IGNORECASE)
                    for fact in facts]},
    ]
    return {"cars": names, "rows": [row for row in rows if any(row["values"])]}


def compare_metadata(manifest, cars):
    """Title, description, tags and first comment for a comparison.

    Its own rather than youtube_metadata's, which reads one make and one
    model off the manifest and would have described a three-car video
    with two blanks and no list. The house shape is kept -- the written
    title, subscribe, hashtags, the photo credit -- because that is what
    the channel's other descriptions look like and a comparison is not a
    reason to look like a different channel.
    """
    theme = (manifest.get("theme") or "").strip()
    title = (manifest.get("youtube_title") or theme or "Which one would you take?").strip()
    # Listed in the order they are stacked on screen, top to bottom, so a
    # reader's list matches the picture they just watched.
    ordered = list(cars)
    lines = [title[:TITLE_LIMIT], ""]
    if theme:
        lines.append(f"{theme[:1].upper()}{theme[1:]}. 💨")
        lines.append("")
    for car in ordered:
        label = fix_name(car["label"]) or car["url"]
        worth = f" - {car['worth']}" if car["worth"] else ""
        lines.append(f"{label}{worth}")
    lines += ["", "Subscribe for more fire car content. 🔥", ""]
    hashtags = []
    for car in ordered:
        for word in re.split(r"[\s\-]+", car["label"] or ""):
            tag = re.sub(r"[^A-Za-z0-9]", "", word)
            if len(tag) > 1 and f"#{tag}" not in hashtags:
                hashtags.append(f"#{tag}")
    hashtags += ["#CarTok", "#Cars", "#performancecars"]
    lines.append(" ".join(hashtags))
    credit = photo_credit(next((car["url"] for car in cars if car["url"]), ""))
    if credit:
        lines += ["", f"Photos via {credit}"]

    candidates = []
    for car in ordered:
        label = fix_name(car["label"])
        if label:
            candidates.append(label)
            candidates += [w for w in re.split(r"[\s\-]+", label) if len(w) > 1]
    candidates += list(FIXED_TAGS)
    tags, used = [], 0
    for tag in dict.fromkeys(t.strip() for t in candidates if t and t.strip()):
        if used + len(tag) + 1 > TAGS_TOTAL_LIMIT:
            continue
        tags.append(tag)
        used += len(tag) + 1

    named = [fix_name(car["label"]) for car in ordered if car.get("label")]
    comment = (f"{named[0]}, {named[1]} or {named[2]}? 👇" if len(named) >= 3 else
               f"{named[0]} or {named[1]}? 👇" if len(named) == 2 else
               "Which one would you actually buy? 👇")
    return {
        "title": plain_dashes(title[:TITLE_LIMIT]),
        "description": plain_dashes("\n".join(lines)[:DESCRIPTION_LIMIT]),
        "tags": [plain_dashes(tag) for tag in tags],
        "comment": plain_dashes(comment),
    }


def build_compare(args):
    """Research, narrate and render one comparison."""
    funded, reason = credits_available()
    print(f"[compare] OpenAI balance: {'answers a paid call' if funded else 'empty'}.")
    if not funded:
        raise SystemExit(
            "[compare] Stopping before any work: the OpenAI balance will not cover this build.\n"
            f"  {reason}\n  Nothing was fetched and nothing was written, so a re-run starts clean.")
    cars = parse_cars(args.cars)
    style = COMPARE_STYLES[len(cars)]
    output_dir = OUTPUT_ROOT / args.short_id
    images_dir = output_dir / "images"
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"[compare] A {len(cars)}-car comparison: "
          + " vs ".join(car["label"] or car["url"] for car in cars))
    # --theme wins when it is given, which is how a local run says it; the
    # workflow has no input left to spend on one, so it rides in the
    # payload instead.
    theme = (args.theme or "").strip() or theme_in(args.cars)

    # Photos first, and that order is the whole point: scraping is free
    # and researching is not. A run that found no gallery for the second
    # car used to die after the script had been written and paid for.
    by_car = _photos_by_car(cars, images_dir)

    # The script is written against the photographs that exist, not
    # against the ones a comparison usually has.
    views = available_views(by_car)
    print(f"[compare] Beats available: {', '.join(sorted(views))}.")
    package = research_comparison(cars, theme_hint=theme, views=views)
    scenes = package["scenes"]

    # One composited frame per scene: the whole row stacked in the same
    # order throughout, or, on a beat the script marked with a focus,
    # that one car filling the box. The renderer is handed one picture
    # per scene exactly as it always is.
    _, media_box, _ = _media_zone_geometry(CANVAS, COMPARE_TOP_STACK_RATIO)
    media = comparison_frames(scenes, by_car, cars, output_dir, media_box,
                              facts=package.get("cars"))
    photo_sections = collect_photo_sections(media)

    audio_path = output_dir / "narration.mp3"
    # speed is carried for the raw-TTS path and ignored on the default
    # one: NARRATION_ENGINE is gpt-audio, which has no speed control at
    # all. Worth writing down, because a reading of the voice wandering
    # in pitch was once blamed on this number being stacked with the
    # time-stretch below, and neither has ever touched the register.
    # gpt-audio picks its own, per call, anywhere from 132 to 160 Hz.
    synthesize_narration(package["script"], audio_path, preset=args.voice,
                         speed=FAST_TTS_SPEED)
    add_narration_lead_in(audio_path)
    normalized_duration = normalize_audio_duration(
        audio_path, target=style["seconds"],
        minimum=style["window"][0], maximum=style["window"][1])

    word_timeline, alignment_error = _aligned_timeline(audio_path, package["script"])
    if alignment_error:
        print(f"[compare] The voice could not be aligned, so captions and photo changes are on "
              f"estimated timing rather than the voice: {alignment_error}")
    if word_timeline:
        normalized_duration = pad_tail_silence(
            audio_path, float(word_timeline[-1].get("end") or 0))

    # The first car that has one. As a countdown this reached for the
    # winner's clip first and the rest in order, which is why it still
    # mentioned a winner after the ranking was taken out -- and why it
    # crashed on every comparison, after the script had been paid for.
    # Nothing is ranked here, so the clip belongs to the car the video
    # opens on: the top of the row.
    engine_clip = next((car["engine_clip"] for car in cars if car["engine_clip"]), None)
    engine_clip_path, engine_clip_length = None, 0.0
    if engine_clip:
        fetched = fetch_engine_clip(engine_clip, output_dir / "engine_clip.mp4")
        if fetched:
            engine_clip_path, engine_clip_length = fetched

    wav_path = output_dir / "narration.wav"
    _extract_wav(audio_path, wav_path)
    timeline = build_mouth_timeline(wav_path)
    wav_path.unlink(missing_ok=True)

    manifest = {
        "compare": {
            "cars": [{"label": car["label"], "url": car["url"], "worth": car["worth"]}
                     for car in cars],
            "theme": package.get("theme", ""),
        },
        "compare_specs": compare_specs(package, cars),
        "build_inputs": {"cars": args.cars, "theme": theme, "voice": args.voice},
        "title": package.get("theme", "Which one would you take?"),
        "youtube_title": package.get("youtube_title", package.get("theme", "")),
        **package,
        "voice_preset": args.voice,
        "tts_speed": FAST_TTS_SPEED if narration_settings()["engine"] == "tts" else None,
        "narration": narration_settings(),
        "target_duration_seconds": style["seconds"],
        "normalized_audio_duration_seconds": round(normalized_duration, 3),
        "audio_path": str(audio_path),
        "duration_seconds": timeline[-1]["end"] if timeline else 0,
        "mouth_timeline": timeline,
        "word_timeline": word_timeline,
        "word_alignment_failed": alignment_error,
        "media": media,
        "photo_sections": photo_sections,
    }
    manifest_path = output_dir / "result.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    media_paths = [output_dir / item["path"] for item in media]
    video_path = output_dir / "compare_short.mp4"
    render_narrator_video(media_paths, manifest, video_path)
    if engine_clip_path:
        played = prepend_engine_clip(video_path, engine_clip_path, engine_clip_length,
                                     crop=engine_clip.get("crop"), blur=engine_clip.get("blur"))
        if played:
            manifest["engine_clip"] = {**engine_clip, "played_seconds": round(played, 2)}
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # The channel still, from the same photos. A thumbnail that will not
    # draw must never lose a video that is already rendered.
    thumbnail_name = None
    try:
        # All the cars in the thumbnail, not one of them. A thumbnail for
        # a three-car video that shows a single car is advertising a
        # video that does not exist.
        hero = thumbnail_hero(by_car, cars, output_dir)
        thumbnail_name = build_thumbnail(manifest, output_dir, output_dir / "thumbnail.jpg",
                                         hero=hero).name
    except Exception as error:  # noqa: BLE001 - a thumbnail is not worth the build
        print(f"[compare] Thumbnail failed ({error}); the video is unaffected.")

    upload_path = output_dir / "upload.json"
    upload_path.write_text(json.dumps({
        **compare_metadata(manifest, cars),
        "video": video_path.name,
        "thumbnail": thumbnail_name,
        "privacy": "private",
        "status": "ready",
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[compare] Wrote {video_path.name}, {upload_path.name}"
          + (f" and {thumbnail_name}" if thumbnail_name else ""))
    # What this build spent, by model. The single-car build has printed
    # this since the meter was written; a comparison recorded the same
    # numbers and threw them away, so the only way to see where a
    # comparison's tokens went was to read the month's invoice and
    # subtract.
    openai_usage.print_summary()
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Build a two- or three-car comparison Short.")
    parser.add_argument("--cars", required=True,
                        help="JSON list of 2 or 3 cars: url, label, worth, notes, photos, engine_clip.")
    parser.add_argument("--short-id", required=True)
    parser.add_argument("--theme", default="",
                        help="What makes these one list. Left empty, the script works it out.")
    parser.add_argument("--voice", default="onyx")
    build_compare(parser.parse_args())


if __name__ == "__main__":
    main()
