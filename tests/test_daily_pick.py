import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import daily_pick  # noqa: E402


# A YouTube channel feed, in the shape YouTube actually serves: Atom, with
# the description inside a media:group and the id in its own namespace.
# The titles are written the way that niche writes them -- naming no car
# at all -- because that is exactly what the picker has to cope with.
FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <title>Some Channel</title>
  <entry>
    <id>yt:video:AAA</id>
    <yt:videoId>AAA</yt:videoId>
    <title>THE BABY M THAT HITS LIKE A BEAST! 💀🔥</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=AAA"/>
    <published>2026-12-03T18:00:00+00:00</published>
    <media:group>
      <media:description>The 1M Coupe is the one everybody forgot about.</media:description>
    </media:group>
  </entry>
  <entry>
    <id>yt:video:BBB</id>
    <yt:videoId>BBB</yt:videoId>
    <title>400 HP FOR LESS THAN $17K?! 💀🔥</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=BBB"/>
    <published>2026-12-02T18:00:00+00:00</published>
    <media:group>
      <media:description>Mercedes E55 AMG W211, supercharged V8.</media:description>
    </media:group>
  </entry>
  <entry>
    <id>yt:video:CCC</id>
    <yt:videoId>CCC</yt:videoId>
    <title>THE HOT HATCH THAT DOES IT ALL! 💀🔥</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=CCC"/>
    <published>2026-12-01T18:00:00+00:00</published>
    <media:group>
      <media:description>Golf R Mk7.</media:description>
    </media:group>
  </entry>
</feed>
"""

# RSS 2.0, which is what discover_topics' reader understands and what
# YouTube does not serve.
RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
  <item><title>A car</title><link>https://example.com/1</link></item>
</channel></rss>"""


def test_a_youtube_feed_parses_title_description_and_id():
    entries = daily_pick.parse_feed(FEED)
    assert len(entries) == 3
    first = entries[0]
    assert first["video_id"] == "AAA"
    assert "BABY M" in first["title"]
    # The description is the part that carries the car. The title names none.
    assert "1M Coupe" in first["description"]
    assert first["link"] == "https://www.youtube.com/watch?v=AAA"
    assert first["published"].startswith("2026-12-03")


def test_an_rss_feed_yields_nothing_which_is_why_this_parser_exists():
    """discover_topics walks `item` elements. A YouTube feed has none, so
    reusing that reader would have returned an empty list every day and
    looked exactly like a channel that had not posted."""
    assert daily_pick.parse_feed(RSS) == []


def test_a_channel_id_becomes_a_feed_url():
    url = daily_pick.feed_url("UC1234567890abcdefghijkl")
    assert url == "https://www.youtube.com/feeds/videos.xml?channel_id=UC1234567890abcdefghijkl"


def test_a_handle_is_resolved_through_the_channel_page():
    page = '...,"externalId":"UCabcdefghijklmnopqrstuv","foo":1,...'
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return page

    url = daily_pick.feed_url("@Some_Channel", fetch=fake_fetch)
    assert calls == ["https://www.youtube.com/@Some_Channel"]
    assert url.endswith("channel_id=UCabcdefghijklmnopqrstuv")


def test_a_handle_that_cannot_be_resolved_says_what_to_do_instead():
    with pytest.raises(ValueError) as error:
        daily_pick.feed_url("@Some_Channel", fetch=lambda url: "<html>nothing useful</html>")
    assert "About page" in str(error.value)


@pytest.mark.parametrize("html,expected", [
    ('"externalId":"UCaaaaaaaaaaaaaaaaaaaaaa"', "UCaaaaaaaaaaaaaaaaaaaaaa"),
    ('"channelId":"UCbbbbbbbbbbbbbbbbbbbbbb"', "UCbbbbbbbbbbbbbbbbbbbbbb"),
    ('href="/feeds/videos.xml?channel_id=UCcccccccccccccccccccccc"', "UCcccccccccccccccccccccc"),
    ("<html>no id here</html>", None),
])
def test_the_channel_id_is_found_however_the_page_spells_it(html, expected):
    assert daily_pick.channel_id_in(html) == expected


def test_the_same_car_spelled_two_ways_is_one_car():
    """The one mistake an unattended pipeline can make that a person never
    would: posting the same car twice in a fortnight because the names did
    not match character for character."""
    assert daily_pick.car_slug("Mercedes-Benz", "E55 AMG") == daily_pick.car_slug("Mercedes", "E55 AMG")
    assert daily_pick.car_slug("Volkswagen", "Golf R") == daily_pick.car_slug("VW", "Golf R")


def test_build_ids_become_the_cars_already_made():
    covered = daily_pick.covered_cars([
        "single-audi-rs6-avant-20261123214857",
        "single-porsche-911-carrera-t-coupe-20261122234806",
        "compare-mercedes-e55-amg-20261201120000",
    ])
    assert "audi-rs6-avant" in covered
    assert "porsche-911-carrera-t-coupe" in covered
    assert "mercedes-e55-amg" in covered


def test_a_car_already_built_is_recognised_even_when_the_names_differ():
    covered = daily_pick.covered_cars(["single-porsche-911-carrera-t-coupe-20261122234806"])
    # The pipeline's own slug is longer than what an identification returns.
    assert daily_pick.already_covered("Porsche", "911 Carrera T", covered) is True
    assert daily_pick.already_covered("Porsche", "911 GT3", covered) is False


def test_the_newest_car_not_yet_built_is_the_one_chosen():
    entries = daily_pick.parse_feed(FEED)
    covered = daily_pick.covered_cars(["single-bmw-1m-coupe-20261101120000"])
    identified = {
        "AAA": {"make": "BMW", "model": "1M Coupe", "start_year": 2011, "end_year": 2012,
                "confident": True},
        "BBB": {"make": "Mercedes", "model": "E55 AMG W211", "start_year": 2003,
                "end_year": 2006, "confident": True},
    }
    picked = daily_pick.choose(entries, covered, identify=lambda e: identified.get(e["video_id"]))
    # The 1M is already built, so it moves on rather than repeating it.
    assert picked["model"] == "E55 AMG W211"
    assert picked["seen_in"] == "BBB"


def test_a_video_whose_car_cannot_be_told_is_skipped_not_guessed():
    """A confident wrong answer spends a whole build on the wrong car, and
    nobody is watching to catch it."""
    entries = daily_pick.parse_feed(FEED)
    seen = []

    def identify(entry):
        seen.append(entry["video_id"])
        return None if entry["video_id"] in ("AAA", "BBB") else {
            "make": "VW", "model": "Golf R Mk7", "start_year": 2015, "end_year": 2019,
            "confident": True}

    picked = daily_pick.choose(entries, set(), identify=identify)
    assert seen == ["AAA", "BBB", "CCC"]
    assert picked["model"] == "Golf R Mk7"


def test_nothing_new_returns_nothing_rather_than_repeating_a_car():
    entries = daily_pick.parse_feed(FEED)
    covered = daily_pick.covered_cars([
        "single-bmw-1m-coupe-1", "single-mercedes-e55-amg-w211-2", "single-vw-golf-r-mk7-3"])
    identified = {
        "AAA": {"make": "BMW", "model": "1M Coupe", "confident": True,
                "start_year": None, "end_year": None},
        "BBB": {"make": "Mercedes", "model": "E55 AMG W211", "confident": True,
                "start_year": None, "end_year": None},
        "CCC": {"make": "VW", "model": "Golf R Mk7", "confident": True,
                "start_year": None, "end_year": None},
    }
    assert daily_pick.choose(entries, covered, identify=lambda e: identified[e["video_id"]]) is None


def test_only_a_few_candidates_are_ever_identified():
    """Each identification is a model call. Without a cap, a day where
    every recent car is already built would walk a whole feed paying for
    each one."""
    entries = daily_pick.parse_feed(FEED)
    tried = []

    def identify(entry):
        tried.append(entry["video_id"])
        return None

    daily_pick.choose(entries, set(), identify=identify, max_candidates=2)
    assert tried == ["AAA", "BBB"]


def test_an_unconfident_identification_is_treated_as_no_answer():
    assert daily_pick.IDENTIFY_SCHEMA["required"] == [
        "make", "model", "start_year", "end_year", "confident"]
    # The schema forces the model to commit, so "confident" is never absent
    # and a missing answer cannot read as a quiet yes.
    assert daily_pick.IDENTIFY_SCHEMA["properties"]["confident"]["type"] == "boolean"


def test_a_missing_feed_config_says_how_to_make_one(tmp_path):
    with pytest.raises(SystemExit) as error:
        daily_pick.load_feeds(tmp_path / "nope.json")
    assert "channel ids" in str(error.value)


def test_a_feed_config_with_no_channels_is_refused(tmp_path):
    path = tmp_path / "feeds.json"
    path.write_text(json.dumps({"channels": []}), encoding="utf-8")
    with pytest.raises(SystemExit):
        daily_pick.load_feeds(path)


def test_a_feed_config_is_read(tmp_path):
    path = tmp_path / "feeds.json"
    path.write_text(json.dumps({"channels": ["UCaaaaaaaaaaaaaaaaaaaaaa", "@other"]}),
                    encoding="utf-8")
    assert daily_pick.load_feeds(path) == ["UCaaaaaaaaaaaaaaaaaaaaaa", "@other"]


def test_the_daily_workflow_checks_the_video_before_it_publishes():
    """The order is the whole safety property. Four defects have shipped
    from this pipeline and every one was invisible in the logs and obvious
    in the finished file, so the check has to run on the file and the
    upload has to be conditional on it -- not the other way round, and not
    both unconditionally."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    steps = workflow["jobs"]["build"]["steps"]
    names = [step.get("name") or step.get("uses") for step in steps]

    gate_at = names.index("Check the finished video")
    publish_at = names.index("Publish it")
    build_at = max(names.index("Build one car"), names.index("Build a comparison"))
    assert build_at < gate_at < publish_at, names

    gate = steps[gate_at]
    # It must not fail the run: a held build is still worth committing and
    # looking at, it simply does not go to the channel.
    assert gate.get("continue-on-error") is True
    assert gate.get("id") == "gate"

    publish = steps[publish_at]
    assert "steps.gate.outcome == 'success'" in publish["if"], publish["if"]

    # And a held build still reaches the output branch.
    commit_at = names.index("Commit the build")
    assert commit_at < publish_at
    assert steps[commit_at].get("if") is None, "a held build must still be committed"


def test_a_run_builds_exactly_one_video_whichever_shape_it_is():
    """One run, one video. The matrix that used to fan out over several
    cars is gone: a comparison IS several cars, in one build, and leaving
    the matrix behind would multiply a three-car day by itself.

    The two build steps are mutually exclusive on the planner's mode, so
    whichever shape today is, exactly one of them runs.
    """
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    build = workflow["jobs"]["build"]
    assert "strategy" not in build, "a matrix here would build the day several times over"

    steps = {step.get("name"): step for step in build["steps"]}
    single, compare = steps["Build one car"], steps["Build a comparison"]
    assert "mode == 'single'" in single["if"], single["if"]
    assert "mode == 'compare'" in compare["if"], compare["if"]
    assert "single_car_short.py" in single["run"]
    assert "compare_short.py" in compare["run"]
    # And the names they write must match, or the gate and the publish
    # step would look for the build in two different places.
    assert "steps.name.outputs.build_id" in single["run"]
    assert "steps.name.outputs.build_id" in compare["run"]


def test_the_daily_workflow_cannot_run_twice_at_once():
    """Two builds racing would both scrape, both research and both push,
    and the loser has spent a build's worth of credits on a file nobody
    keeps."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    concurrency = workflow["concurrency"]
    assert concurrency["group"] == "cars-daily"
    assert concurrency["cancel-in-progress"] is False


# Index-page cards in the shape the scraper returns them. The URLs are the
# real format; the text is what a card's innerText looks like.
LISTINGS = [
    {"url": "https://carsandbids.com/auctions/3qlExmmn/1991-lamborghini-diablo",
     "title": "1991 Lamborghini Diablo", "text": "1991 Lamborghini Diablo Sold for $214,000"},
    {"url": "https://carsandbids.com/auctions/abc123/2008-mercedes-benz-e55-amg",
     "title": "2008 Mercedes-Benz E55 AMG", "text": "Sold for $18,500 · 92,000 miles"},
    {"url": "https://carsandbids.com/auctions/def456/2016-volkswagen-golf-r",
     "title": "2016 Volkswagen Golf R", "text": "Bid to $21,750 Reserve not met"},
    {"url": "https://carsandbids.com/auctions/ghi789/2008-mercedes-benz-e55-amg-wagon",
     "title": "2008 Mercedes-Benz E55 AMG Wagon", "text": "Sold for $26,000"},
    {"url": "https://carsandbids.com/auctions/how-it-works", "title": "How it works", "text": ""},
    {"url": "https://carsandbids.com/auctions/jkl012/2004-aston-martin-db9",
     "title": "2004 Aston Martin DB9", "text": "Sold for $31,000"},
]


def test_a_listing_is_read_off_its_url_not_its_markup():
    """The slug is the one part of that page nobody redesigns on a Tuesday."""
    parsed = daily_pick.parse_listing(LISTINGS[0])
    assert parsed == {"url": LISTINGS[0]["url"], "year": 1991, "make": "Lamborghini",
                      "model": "Diablo", "price": 214000}


def test_a_two_word_make_is_not_split_down_the_middle():
    """"Mercedes" and "Benz" as make and model would send the photo search
    looking for a car called a Benz."""
    parsed = daily_pick.parse_listing(LISTINGS[1])
    assert parsed["make"] == "Mercedes-Benz"
    assert parsed["model"] == "E55 AMG"
    parsed = daily_pick.parse_listing(LISTINGS[5])
    assert parsed["make"] == "Aston Martin"
    assert parsed["model"] == "DB9"


def test_a_link_that_is_not_a_listing_is_not_a_car():
    """These pages carry navigation and promo links to /auctions/ too, and
    a build started on one would research a car that does not exist."""
    assert daily_pick.parse_listing(LISTINGS[4]) is None
    assert daily_pick.parse_listing({"url": "https://carsandbids.com/past-auctions/"}) is None
    assert daily_pick.parse_listing({"url": ""}) is None


def test_both_ways_of_saying_a_price_are_read():
    assert daily_pick.parse_listing(LISTINGS[1])["price"] == 18500
    assert daily_pick.parse_listing(LISTINGS[2])["price"] == 21750
    # A card with no price at all is still a usable car.
    assert daily_pick.parse_listing(
        {"url": LISTINGS[0]["url"], "text": "no price here"})["price"] is None


def test_the_same_car_twice_on_one_page_is_taken_once():
    """A single index page routinely carries three of the same car, and a
    day that posted all three would be worse than a day that posted
    nothing."""
    picked = daily_pick.choose_auctions(LISTINGS, set(), count=3)
    models = [f"{p['make']} {p['model']}" for p in picked]
    assert len(picked) == 3
    assert len({daily_pick.car_slug(p["make"], p["model"]) for p in picked}) == 3, models
    # The E55 appears twice on the page; only one of them is taken.
    assert sum(1 for m in models if "e55" in m.lower()) == 1


def test_cars_already_built_are_skipped():
    covered = daily_pick.covered_cars(["single-lamborghini-diablo-20261121222617"])
    picked = daily_pick.choose_auctions(LISTINGS, covered, count=5)
    assert all("diablo" not in p["model"].lower() for p in picked), picked


def test_a_price_band_filters_what_gets_built():
    cheap = daily_pick.choose_auctions(LISTINGS, set(), count=5, max_price=40000)
    assert all(p["price"] <= 40000 for p in cheap), cheap
    assert not any("diablo" in p["model"].lower() for p in cheap)

    dear = daily_pick.choose_auctions(LISTINGS, set(), count=5, min_price=100000)
    assert [p["model"] for p in dear] == ["Diablo"]


def test_a_car_with_no_price_is_dropped_only_when_a_floor_is_set():
    no_price = [{"url": LISTINGS[0]["url"], "text": "no price"}]
    assert daily_pick.choose_auctions(no_price, set(), count=1)
    assert daily_pick.choose_auctions(no_price, set(), count=1, min_price=5000) == []


def test_asking_for_more_than_the_page_holds_returns_what_there_is():
    picked = daily_pick.choose_auctions(LISTINGS, set(), count=99)
    assert 0 < len(picked) <= len(LISTINGS)


def test_a_built_car_is_recognised_whichever_spelling_the_build_id_used():
    """The bug this exists for, found by running the picker against a car
    that was already built and watching it get chosen anyway.

    car_slug folds volkswagen to vw; covered_cars only stripped the prefix
    and the timestamp. So "volkswagen-golf-r" from a build id never met
    "vw-golf-r" from a listing, and the Golf R came back as new. Every
    Mercedes-Benz would have done the same, which is most of this niche.
    """
    covered = daily_pick.covered_cars([
        "single-volkswagen-golf-r-20261101120000",
        "single-mercedes-benz-e55-amg-20261102120000",
    ])
    assert daily_pick.already_covered("Volkswagen", "Golf R", covered) is True
    assert daily_pick.already_covered("VW", "Golf R", covered) is True
    assert daily_pick.already_covered("Mercedes-Benz", "E55 AMG", covered) is True
    assert daily_pick.already_covered("Mercedes", "E55 AMG", covered) is True

    # And through the real picking path, which is where it was missed.
    listings = [{"url": "https://carsandbids.com/auctions/x/2016-volkswagen-golf-r",
                 "text": "Sold for $21,750"}]
    assert daily_pick.choose_auctions(listings, covered, count=1) == []


def test_every_script_a_workflow_runs_actually_exists():
    """The first automated run died on its sixth step, on a path copied
    out of another workflow without the working-directory line that made
    it resolve. It cost a dispatch and told us nothing about the build.

    Checked across every workflow, not just this one, because the mistake
    is copying a step between them -- which is how it happened.
    """
    import re

    import yaml

    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows, "no workflows found"
    missing = []
    for path in workflows:
        data = yaml.safe_load(path.read_text())
        for job_name, job in (data.get("jobs") or {}).items():
            job_dir = job.get("defaults", {}).get("run", {}).get("working-directory", "")
            for step in job.get("steps") or []:
                run = step.get("run")
                if not run:
                    continue
                where = step.get("working-directory", job_dir) or ""
                for script in re.findall(r"(?:^|\s)bash\s+([\w./-]+\.sh)", run):
                    if script.startswith("/") or "$" in script:
                        continue
                    resolved = ROOT / where / script
                    if not resolved.exists():
                        missing.append(f"{path.name}:{job_name}:{step.get('name')} -> {script}"
                                       f" (working-directory: {where or '<repo root>'})")
    assert not missing, "workflow steps run scripts that are not there:\n" + "\n".join(missing)


def test_picking_from_cars_and_bids_needs_no_openai_at_all(tmp_path):
    """The second automated run died here. Picking from Cars & Bids is a
    page scrape and a regex -- no model, no key, no cost -- so the pick
    job installs no Python dependencies. An eager `from openai import
    OpenAI` at the top of the module made that free path fail on a module
    it was never going to call.

    Proved by running it for real with openai shadowed by something that
    raises on import, rather than by reading the source, because an
    import can come back through any transitive one.
    """
    import os
    import subprocess
    import sys

    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "openai.py").write_text('raise ImportError("openai is not installed")\n')

    listings = tmp_path / "listings.json"
    listings.write_text(json.dumps({"page": "past-auctions", "ok": True, "listings": [
        {"url": "https://carsandbids.com/auctions/abc/2008-mercedes-benz-e55-amg",
         "text": "Sold for $18,500"}]}), encoding="utf-8")
    out = tmp_path / "pick.json"

    env = dict(os.environ)
    env["PYTHONPATH"] = str(blocked)
    env.pop("OPENAI_API_KEY", None)
    done = subprocess.run(
        [sys.executable, str(ROOT / "cars" / "automation" / "daily_pick.py"),
         "--source", "auctions", "--listings", str(listings), "--count", "1",
         "--out", str(out)],
        capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stderr
    plan = json.loads(out.read_text())
    assert plan["cars"][0]["make"] == "Mercedes-Benz"
    # The planner needs a model and this run has none, so the day degrades
    # to a single car rather than failing. Graceful -- but it means the
    # pick job MUST install openai, or every day silently becomes a solo
    # video and no comparison is ever made. See the workflow test below.
    assert plan["mode"] == "single"


def test_committing_the_build_leaves_the_checkout_where_it_found_it():
    """The first build that actually rendered failed to upload because of
    this. Committing switches the working tree to cars-output, which holds
    rendered video and nothing else -- no youtube_tools, no cars/automation
    -- so the publish step that runs next had no code to run and died on
    ModuleNotFoundError.

    Non-obvious from reading the file, because the step that breaks the
    next one looks completely correct on its own.
    """
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    steps = workflow["jobs"]["build"]["steps"]
    names = [step.get("name") or step.get("uses") for step in steps]
    commit = steps[names.index("Commit the build")]["run"]

    assert "git switch" in commit, "the commit step no longer switches branches"
    # If it switches, it has to come back, and unconditionally -- the
    # publish step runs after it whether the push succeeded or not.
    assert "trap" in commit and "start_ref" in commit, commit
    assert names.index("Commit the build") < names.index("Publish it")

    # The publish step runs module code that only exists on this branch.
    publish = steps[names.index("Publish it")]["run"]
    assert "youtube_tools" in publish
    assert (ROOT / "youtube_tools").is_dir(), "youtube_tools is not on this branch"


def test_a_model_name_comes_out_readable_not_as_a_url_slug():
    """The first automated video went out describing a "911 targa 4 GTS".
    A slug is lowercase and only the make was being capitalised, and that
    string is not internal -- it is read out in the description and welded
    into the hashtags.

    Plain .title() is not the fix: it gives "Gts" and "Amg", which is
    worse than leaving it alone.
    """
    assert daily_pick.pretty_model("targa 4 gts") == "Targa 4 GTS"
    assert daily_pick.pretty_model("e55 amg") == "E55 AMG"
    assert daily_pick.pretty_model("911 carrera t coupe") == "911 Carrera T Coupe"
    assert daily_pick.pretty_model("corvette z06 carbon") == "Corvette Z06 Carbon"
    assert daily_pick.pretty_model("golf r") == "Golf R"
    assert daily_pick.pretty_model("sls amg roadster") == "SLS AMG Roadster"
    # And through the real path.
    parsed = daily_pick.parse_listing(
        {"url": "https://carsandbids.com/auctions/x/2022-porsche-911-targa-4-gts", "text": ""})
    assert parsed["model"] == "911 Targa 4 GTS"
    assert parsed["make"] == "Porsche"


def test_prettier_names_still_dedupe_against_older_build_ids():
    """Capitalising must not break the dedupe -- every build id already on
    the output branch was written from a lowercase slug."""
    covered = daily_pick.covered_cars(["single-porsche-911-targa-4-gts-20261204230453"])
    assert daily_pick.already_covered("Porsche", "911 Targa 4 GTS", covered) is True


def test_the_schedule_is_twice_a_day_and_off_the_hour():
    """Two runs a day, each far enough ahead of its publish slot to
    survive a late start. The slot is a fixed Eastern clock time now (see
    publish_slot.py), so cron only has to be early enough -- but not so
    early that two builds could overlap.

    Off the hour on purpose: minute zero is when every other scheduled
    job on the platform starts, and the queue shows it.
    """
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    crons = [entry["cron"] for entry in workflow[True]["schedule"]]
    assert len(crons) == 2, crons
    for cron in crons:
        minute, hour = cron.split()[0], cron.split()[1]
        assert minute not in ("0", "00", "30"), f"{cron} lands on the hour or half hour"
        assert hour.isdigit(), f"{cron} should fire once a day, not on a range"
    # Far enough apart that two builds can never overlap.
    hours = sorted(int(cron.split()[1]) for cron in crons)
    assert hours[1] - hours[0] >= 4, crons


def test_a_scheduled_run_gets_what_the_input_default_promises():
    """A schedule event carries no inputs, so `default:` on a
    workflow_dispatch input never applies to it -- the `|| x` fallback in
    the expression is what decides.

    The two disagreed once: the input said 1 car and the fallback said 2,
    so each scheduled run built two videos and the day shipped four
    instead of two. Nothing warned, because on a manual run the input
    default hides the fallback completely. So every fallback in every
    workflow is checked against the input it is falling back for, not
    just the one that bit.
    """
    import re

    import yaml

    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        text = path.read_text()
        triggers = yaml.safe_load(text)[True]
        # Only a workflow that fires on its own can be bitten by this. On a
        # manual-only workflow a blank input is a person leaving a box
        # empty, and a fallback is the right way to handle that.
        if "schedule" not in (triggers or {}):
            continue
        inputs = (triggers.get("workflow_dispatch") or {}).get("inputs") or {}
        for name, fallback in re.findall(
                r"inputs\.([a-z_]+) \|\| '?([A-Za-z0-9_.-]+)'?", text):
            assert name in inputs, f"{path.name}: falls back for unknown input {name!r}"
            declared = inputs[name].get("default")
            assert declared is not None, (
                f"{path.name}: {name} has a fallback of {fallback!r} but declares no default, "
                "so a manual run and a scheduled run disagree")
            assert str(declared) == fallback, (
                f"{path.name}: {name} defaults to {declared!r} but a scheduled run uses "
                f"{fallback!r} -- a scheduled run never sees the input default")


def test_forcing_one_car_reaches_the_picker():
    """The format input exists to override the planner on a manual run.
    Declared but never passed through, it would read as a working control
    that silently does nothing.
    """
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    options = workflow[True]["workflow_dispatch"]["inputs"]["format"]["options"]
    assert "single" in options and "auto" in options, options
    choose = [s for s in workflow["jobs"]["pick"]["steps"]
              if s.get("id") == "choose"][0]
    assert "--solo" in choose["run"], choose["run"]
    assert "FORMAT" in choose["env"], choose["env"]


def test_a_make_that_is_initials_is_not_title_cased():
    """The first scheduled run called it a "Bmw 325I Coupe". Both halves
    wrong, and both in the description and the hashtags of every video
    about that car."""
    assert daily_pick.pretty_make("bmw") == "BMW"
    assert daily_pick.pretty_make("gmc") == "GMC"
    assert daily_pick.pretty_make("mg") == "MG"
    # And ordinary makes are still ordinary.
    assert daily_pick.pretty_make("porsche") == "Porsche"
    assert daily_pick.pretty_make("honda") == "Honda"


def test_bmw_keeps_its_lowercase_letter():
    """325i, 330d, M235i -- BMW hangs a lowercase letter off a three-digit
    number and it stays lowercase. Everything else carrying digits is a
    model code that goes upper, and that rule had been turning 325i into
    325I."""
    assert daily_pick.pretty_model("325i coupe") == "325i Coupe"
    assert daily_pick.pretty_model("m235i") == "M235i"
    assert daily_pick.pretty_model("330d touring") == "330d Touring"
    # Not everything with a digit and a trailing letter is a BMW.
    assert daily_pick.pretty_model("570s") == "570S"
    assert daily_pick.pretty_model("z06") == "Z06"
    assert daily_pick.pretty_model("e55 amg") == "E55 AMG"

    parsed = daily_pick.parse_listing(
        {"url": "https://carsandbids.com/auctions/x/1989-bmw-325i-coupe", "text": ""})
    assert parsed["make"] == "BMW"
    assert parsed["model"] == "325i Coupe"


def test_no_workflow_hides_a_comment_inside_a_continued_command():
    """A `#` line in the middle of a backslash-continued command ends that
    command at the comment. The shell then tries to run the next line as a
    command of its own, which is an exit 127 naming a flag.

    It cost a dispatch and did something worse than fail: the truncated
    command had already dropped --covered, so the pick ran with no dedupe
    at all and chose a car that was published the day before. The file
    reads perfectly well by eye, which is the point of checking it here.
    """
    import yaml

    offenders = []
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        data = yaml.safe_load(path.read_text())
        for job_name, job in (data.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                run = step.get("run")
                if not run:
                    continue
                lines = run.split("\n")
                for index, line in enumerate(lines[:-1]):
                    if not line.rstrip().endswith("\\"):
                        continue
                    following = lines[index + 1].strip()
                    if following.startswith("#"):
                        offenders.append(
                            f"{path.name}:{job_name}:{step.get('name')} line {index + 2}: "
                            f"{following[:60]}")
    assert not offenders, (
        "a comment inside a continued command truncates it:\n" + "\n".join(offenders))


FAMILY_LISTINGS = [
    {"url": "https://carsandbids.com/auctions/a/2023-fisker-ocean-one",
     "text": "Sold for $16,000"},
    {"url": "https://carsandbids.com/auctions/b/2023-porsche-911-gt3",
     "text": "Sold for $200,000"},
    {"url": "https://carsandbids.com/auctions/c/1998-honda-acty-town-4wd",
     "text": "Sold for $8,420"},
]


def test_a_family_already_covered_is_passed_over_when_there_is_an_alternative():
    """The channel posted a Fisker Ocean Extreme and, a month later, a
    Fisker Ocean ONE. Same car, different trim, and the dedupe never saw
    it because the full model names differ.
    """
    covered = daily_pick.covered_cars([
        "single-fisker-ocean-extreme-1", "single-porsche-911-targa-4-gts-2"])
    picked = daily_pick.choose_auctions(FAMILY_LISTINGS, covered, count=1)
    assert [(p["make"], p["model"]) for p in picked] == [("Honda", "Acty Town 4WD")]


def test_a_covered_family_is_still_allowed_when_nothing_else_is_left():
    """Preferred, not required. A rule that forbade a covered family would
    forbid a 911 GT3 because a 911 Targa exists -- completely different
    videos that happen to share a number -- and on a quiet page it would
    return nothing at all rather than a car worth building.
    """
    covered = daily_pick.covered_cars([
        "single-fisker-ocean-extreme-1", "single-porsche-911-targa-4-gts-2"])
    picked = daily_pick.choose_auctions(FAMILY_LISTINGS, covered, count=3)
    models = [p["model"] for p in picked]
    assert len(picked) == 3, models
    # The fresh family still comes first.
    assert models[0] == "Acty Town 4WD"
    assert "911 GT3" in models


def test_the_exact_same_car_is_still_refused_outright():
    """The family preference must not loosen the real dedupe."""
    covered = daily_pick.covered_cars(["single-honda-acty-town-4wd-1"])
    listings = [FAMILY_LISTINGS[2]]
    assert daily_pick.choose_auctions(listings, covered, count=1) == []


def test_a_family_is_the_make_and_the_models_first_word():
    assert daily_pick.car_family("Fisker", "Ocean ONE") == "fisker-ocean"
    assert daily_pick.car_family("Fisker", "Ocean Extreme") == "fisker-ocean"
    assert daily_pick.car_family("Porsche", "911 GT3") == "porsche-911"
    assert daily_pick.car_family("Porsche", "911 Targa 4 GTS") == "porsche-911"
    # Normalised the same way as everything else.
    assert daily_pick.car_family("Mercedes-Benz", "E55 AMG") == "mercedes-e55"
    assert daily_pick.car_family("Honda", "") == "honda"


def test_families_are_read_off_the_build_ids_already_on_the_branch():
    families = daily_pick.covered_families(daily_pick.covered_cars([
        "single-fisker-ocean-extreme-20261109120000",
        "single-porsche-911-targa-4-gts-20261204230453",
    ]))
    assert families == {"fisker-ocean", "porsche-911"}


def _candidates():
    return [
        {"url": "u0", "year": 2015, "make": "Mercedes-Benz", "model": "C63 AMG", "price": 32000},
        {"url": "u1", "year": 2016, "make": "BMW", "model": "M3", "price": 38000},
        {"url": "u2", "year": 2014, "make": "Audi", "model": "S4", "price": 21000},
        {"url": "u3", "year": 1998, "make": "Honda", "model": "Acty Town 4WD", "price": 8420},
    ]


def test_the_planner_can_choose_a_comparison():
    plan = daily_pick.plan_day(_candidates(), ask=lambda c, want="auto": {
        "mode": "compare", "cars": [0, 1, 2], "theme": "three German saloons", "why": "rivals"})
    assert plan["mode"] == "compare"
    assert [car["model"] for car in plan["cars"]] == ["C63 AMG", "M3", "S4"]
    assert plan["theme"] == "three German saloons"


def test_the_planner_can_choose_one_car():
    plan = daily_pick.plan_day(_candidates(), ask=lambda c, want="auto": {
        "mode": "single", "cars": [3], "theme": "", "why": "odd and cheap"})
    assert plan["mode"] == "single"
    assert [car["model"] for car in plan["cars"]] == ["Acty Town 4WD"]


def test_a_comparison_of_one_car_falls_back_to_a_single():
    """Three unrelated cars on screen with narration insisting they belong
    is the one outcome worse than a solo video, so anything unusable comes
    back as one car rather than as a comparison assembled from a bad
    answer."""
    plan = daily_pick.plan_day(_candidates(), ask=lambda c, want="auto": {
        "mode": "compare", "cars": [1], "theme": "x", "why": "y"})
    assert plan["mode"] == "single"
    assert plan["cars"][0]["model"] == "M3"


def test_an_index_that_is_not_on_the_list_is_dropped():
    plan = daily_pick.plan_day(_candidates(), ask=lambda c, want="auto": {
        "mode": "compare", "cars": [0, 99, 2], "theme": "t", "why": "w"})
    assert [car["model"] for car in plan["cars"]] == ["C63 AMG", "S4"]


def test_the_same_car_twice_is_not_a_comparison():
    """One car on screen against itself."""
    plan = daily_pick.plan_day(_candidates(), ask=lambda c, want="auto": {
        "mode": "compare", "cars": [1, 1], "theme": "t", "why": "w"})
    assert plan["mode"] == "single"


def test_never_more_than_three_cars():
    plan = daily_pick.plan_day(_candidates(), ask=lambda c, want="auto": {
        "mode": "compare", "cars": [0, 1, 2, 3], "theme": "t", "why": "w"})
    assert len(plan["cars"]) == 3


def test_a_planner_that_throws_still_gives_a_video():
    def boom(candidates):
        raise RuntimeError("no credits")

    plan = daily_pick.plan_day(_candidates(), ask=boom)
    assert plan["mode"] == "single"
    assert plan["cars"][0]["model"] == "C63 AMG"


def test_one_candidate_needs_no_planner():
    calls = []
    plan = daily_pick.plan_day(_candidates()[:1], ask=lambda c, want="auto": calls.append(c))
    assert plan["mode"] == "single"
    assert calls == [], "the planner was asked to choose between one car"


def test_no_candidates_is_no_plan():
    assert daily_pick.plan_day([]) is None


def test_the_planner_is_told_to_prefer_one_car_over_a_bad_pairing():
    prompt = daily_pick.plan_prompt(_candidates())
    for model in ("C63 AMG", "M3", "S4", "Acty Town 4WD"):
        assert model in prompt
    assert "ONLY when the cars truly belong together" in prompt
    assert "worse than one good car" in prompt
    # Prices are what makes two cars cross-shoppable, so they have to be there.
    assert "$32,000" in prompt


def test_the_pick_job_installs_what_the_planner_needs():
    """plan_day falls back to a single car when openai cannot be imported,
    which is the right behaviour and a silent one: without the dependency
    installed, every day would quietly be a solo video and the comparison
    format would never once run.
    """
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    pick = workflow["jobs"]["pick"]["steps"]
    installs = " ".join(step.get("run", "") for step in pick)
    assert "openai" in installs, (
        "the pick job installs no openai, so the planner can never run and "
        "every day falls back to a single car")


def test_a_build_that_is_not_published_still_goes_up_private():
    """Before this, publish: false meant the file never left the output
    branch and the only way to look at a build was to download it. A new
    format has to be watchable on a phone before anyone else can see it,
    so the upload is unconditional and only the scheduled publish time
    depends on the input."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    publish = [s for s in workflow["jobs"]["build"]["steps"]
               if s.get("name") == "Publish it"][0]
    # Gated on the video being good, and on nothing else.
    assert publish["if"] == "${{ steps.gate.outcome == 'success' }}", publish["if"]
    assert "--publish-at" in publish["run"]
    assert 'if [ "$PUBLISH" = "true" ]' in publish["run"], publish["run"]


def test_forcing_a_comparison_reaches_the_picker():
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    assert "compare" in workflow[True]["workflow_dispatch"]["inputs"]["format"]["options"]
    choose = [s for s in workflow["jobs"]["pick"]["steps"] if s.get("id") == "choose"][0]
    assert "--compare" in choose["run"]


def test_a_forced_comparison_does_not_quietly_become_one_car():
    """The shape is not the planner's to change once it has been decided
    elsewhere: a run asked for three cars and given one is a run that
    silently did something else."""
    def unusable(candidates, want="auto"):
        return {"mode": "single", "cars": [0], "theme": "", "why": "I prefer one"}

    plan = daily_pick.plan_day(_candidates(), ask=unusable, want="compare")
    assert plan["mode"] == "compare"
    assert 2 <= len(plan["cars"]) <= 3, plan["cars"]
    # And from different families, since nothing better was offered.
    families = {daily_pick.car_family(c["make"], c["model"]) for c in plan["cars"]}
    assert len(families) == len(plan["cars"]), plan["cars"]


def test_a_forced_comparison_survives_a_planner_that_throws():
    def boom(candidates, want="auto"):
        raise RuntimeError("no credits")

    plan = daily_pick.plan_day(_candidates(), ask=boom, want="compare")
    assert plan["mode"] == "compare" and len(plan["cars"]) >= 2


def test_the_brief_changes_when_the_shape_is_already_decided():
    candidates = _candidates()
    auto = daily_pick.plan_prompt(candidates)
    forced = daily_pick.plan_prompt(candidates, want="compare")
    assert "Choose ONE of" in auto
    assert "Choose ONE of" not in forced
    assert "Today is a comparison" in forced


def test_the_planner_is_given_the_key_it_needs():
    """It failed silently: "could not plan the day" is one line in a log
    nobody reads, the fallback always produces a video, and the run went
    green. Every day would have been one car forever, with the comparison
    format never firing once."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    choose = [s for s in workflow["jobs"]["pick"]["steps"] if s.get("id") == "choose"][0]
    assert "OPENAI_API_KEY" in (choose.get("env") or {}), choose.get("env")
    # And the client it calls through has to be installed in this job too.
    runs = " ".join(str(step.get("run") or "") for step in workflow["jobs"]["pick"]["steps"])
    assert "openai" in runs, "the pick job never installs the model client"


def test_a_fallback_comparison_picks_cars_that_cost_about_the_same():
    """Taking the three highest-ranked cars from three different families
    produced an Audi RS7, a Ford F-150 Raptor and a 1997 BMW 540i. Three
    unrelated cars is the one thing this format cannot survive. Cars that
    cost the same at least share a premise a viewer can argue with."""
    listings = [
        {"year": 2021, "make": "Audi", "model": "RS7", "price": 60000, "url": "u1"},
        {"year": 2020, "make": "Ford", "model": "F-150 Raptor", "price": 36500, "url": "u2"},
        {"year": 1997, "make": "BMW", "model": "540i Sedan", "price": 4500, "url": "u3"},
        {"year": 2015, "make": "Chevrolet", "model": "Corvette Stingray", "price": 35000,
         "url": "u4"},
        {"year": 2019, "make": "Honda", "model": "Civic Type R", "price": 34000, "url": "u5"},
    ]

    def boom(candidates, want="auto"):
        raise RuntimeError("no credits")

    plan = daily_pick.plan_day(listings, ask=boom, want="compare")
    assert plan["mode"] == "compare"
    prices = sorted(car["price"] for car in plan["cars"])
    assert prices == [34000, 35000, 36500], plan["cars"]
    # And it says what it chose on, because that is the opening line.
    assert "$34,000" in plan["theme"] and "$36,500" in plan["theme"], plan["theme"]


def test_a_fallback_comparison_never_shows_the_same_car_twice():
    listings = [
        {"year": 2016, "make": "Audi", "model": "S5 Cabriolet", "price": 20000, "url": "u1"},
        {"year": 2015, "make": "Audi", "model": "S5 Coupe", "price": 20500, "url": "u2"},
        {"year": 2014, "make": "BMW", "model": "435i", "price": 21000, "url": "u3"},
    ]

    def boom(candidates, want="auto"):
        raise RuntimeError("no credits")

    plan = daily_pick.plan_day(listings, ask=boom, want="compare")
    families = [daily_pick.car_family(c["make"], c["model"]) for c in plan["cars"]]
    assert len(families) == len(set(families)), plan["cars"]


def test_a_fallback_comparison_with_no_prices_still_produces_a_video():
    listings = [{"year": 2016, "make": "Audi", "model": "S5", "price": None, "url": "u1"},
                {"year": 2014, "make": "BMW", "model": "435i", "price": None, "url": "u2"}]

    def boom(candidates, want="auto"):
        raise RuntimeError("no credits")

    plan = daily_pick.plan_day(listings, ask=boom, want="compare")
    assert plan["mode"] == "compare" and len(plan["cars"]) == 2


def test_the_planners_theme_never_carries_a_wide_dash():
    """It writes in prose and reaches for an en dash the way prose does:
    one run came back with "what would you buy for $35-39K" spelled with
    an en dash. The theme travels into the script's brief and towards the
    title, and nothing on this channel uses one."""
    def dashes(candidates, want="auto"):
        return {"mode": "compare", "cars": [0, 1],
                "theme": "three cars – all under — thirty grand",
                "why": "same – money"}

    plan = daily_pick.plan_day(_candidates(), ask=dashes, want="compare")
    assert "–" not in plan["theme"] and "—" not in plan["theme"], plan["theme"]
    assert "–" not in plan["why"], plan["why"]
    assert "-" in plan["theme"]


# ------------------------------------------- the whole range, not just cheap

def test_the_candidate_list_spreads_across_the_price_range():
    """A used-car auction page is mostly cheap cars, and the planner was
    shown the first two dozen it could use in page order. Across a
    fortnight the channel chose nothing between $4,500 and $17,500 but
    one pair at $50,000, while the same pages carried an RS7, an M5
    Competition and a Range Rover nobody ever saw."""
    cheap = [{"price": 3000 + n * 100} for n in range(40)]
    dear = [{"price": 45000}, {"price": 95000}, {"price": 250000}]
    picked = daily_pick.spread_by_price(cheap + dear, 8)
    bands = {daily_pick.price_band(entry["price"]) for entry in picked}
    assert {2, 3, 4} <= bands, [entry["price"] for entry in picked]
    # The expensive cars are reached early, not after thirty cheap ones.
    assert picked[0]["price"] < 15000
    assert any(entry["price"] >= 45000 for entry in picked[:4]), picked[:4]


def test_a_thin_top_end_costs_nothing():
    """No page has five cars over $120,000, and a quota per band would
    leave those places empty instead of filling them with cars."""
    entries = [{"price": 4000 + n * 10} for n in range(30)] + [{"price": 300000}]
    picked = daily_pick.spread_by_price(entries, 10)
    assert len(picked) == 10
    assert any(entry["price"] == 300000 for entry in picked)


def test_order_within_a_band_is_the_page_order():
    """The page is ranked already; spreading reorders across bands, not
    within one."""
    entries = [{"price": 5000}, {"price": 6000}, {"price": 7000}]
    picked = daily_pick.spread_by_price(entries, 3)
    assert [entry["price"] for entry in picked] == [5000, 6000, 7000]


def test_cars_with_no_stated_price_come_after_the_priced_ones():
    """Worth showing, but not ahead of a known figure."""
    entries = [{"price": None}, {"price": None}, {"price": 9000}, {"price": 40000}]
    picked = daily_pick.spread_by_price(entries, 4)
    assert [entry["price"] for entry in picked][:2] == [9000, 40000]


def test_spreading_never_invents_or_drops_a_car():
    entries = [{"price": p} for p in (1000, 20000, 70000, None)]
    picked = daily_pick.spread_by_price(entries, 99)
    assert sorted((e["price"] or 0) for e in picked) == [0, 1000, 20000, 70000]
    assert daily_pick.spread_by_price(entries, 0) == []
    assert daily_pick.spread_by_price([], 5) == []


@pytest.mark.parametrize("price,band", [
    (5_000, 0), (14_999, 0), (15_000, 1), (29_999, 1), (30_000, 2),
    (59_999, 2), (60_000, 3), (119_999, 3), (120_000, 4), (2_000_000, 4),
    (None, None), (0, None),
])
def test_the_bands_cover_the_money_without_a_gap(price, band):
    assert daily_pick.price_band(price) == band


def test_the_planner_is_told_not_to_default_to_the_cheapest():
    """The list is spread on purpose; the model has to know that, or it
    reads a cheap car at the top as the recommendation."""
    candidates = _candidates()
    for brief in (daily_pick.plan_prompt(candidates),
                  daily_pick.plan_prompt(candidates, want="compare")):
        assert "Do not default to the cheapest" in brief
