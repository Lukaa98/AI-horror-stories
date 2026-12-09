import json
import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import compare_short as compare  # noqa: E402


def _cars(count=3, photos=True):
    names = ["Mercedes C63 AMG", "BMW M3", "Audi S4"]
    out = []
    for index in range(count):
        out.append({
            "label": names[index],
            "url": f"https://carsandbids.com/auctions/x{index}/car-{index}",
            "worth": f"{20 + index}k",
            "photos": ({"front": f"https://example.com/{index}-f.jpg",
                        "interior": f"https://example.com/{index}-i.jpg"} if photos else {}),
        })
    return out


def _scene(media_type="exterior", narration="Words about all of them here.",
           headline="A REAL CLAIM", focus=None):
    return {"media_type": media_type, "focus": focus, "headline": headline,
            "narration": narration,
            "photo_label": None, "stat_label": None, "stat_value": None,
            "stat_label_2": None, "stat_value_2": None, "rival_make": None,
            "rival_model": None, "main_horsepower": None, "rival_horsepower": None,
            "main_quarter_mile_seconds": None, "rival_quarter_mile_seconds": None}


def _package(cars, words=None):
    """A comparison that breaks none of the rules."""
    low, high = compare.COMPARE_STYLES[len(cars)]["words"]
    target = words if words is not None else (low + high) // 2
    names = " and ".join(car["label"] for car in cars)
    scenes = [_scene("exterior", f"Here are {names}, and what is at stake between them.")]
    for index, car in enumerate(cars):
        scenes.append(_scene("exterior", f"The {car['label']} is the cheapest one here.",
                             focus=index + 1))
    scenes.append(_scene("engine", "The engines are the first real difference between these."))
    scenes.append(_scene("interior", "Inside, they make very different arguments."))
    scenes.append(_scene("exterior", "So which one would you actually put on your driveway?"))
    spoken = sum(len(s["narration"].split()) for s in scenes)
    if spoken < target:
        scenes[-2]["narration"] += " filler" * (target - spoken)
    package = {"theme": "three German saloons", "youtube_title": "THREE GERMAN SALOONS",
               "cars": [{"label": car["label"], "horsepower": 300 + 10 * index,
                         "zero_to_sixty_seconds": 5.0, "price_today": f"around ${index + 9},000",
                         "the_catch": "the timing chain"}
                        for index, car in enumerate(cars)],
               "scenes": scenes}
    package["script"] = " ".join(s["narration"] for s in scenes)
    return package


# ---------------------------------------------------------------- inputs

def test_parse_cars_takes_two_or_three():
    assert len(compare.parse_cars(json.dumps(_cars(2)))) == 2
    assert len(compare.parse_cars(json.dumps(_cars(3)))) == 3


@pytest.mark.parametrize("count", [1, 4])
def test_parse_cars_refuses_any_other_count(count):
    names = _cars(3) + [{"label": "Extra", "url": "https://carsandbids.com/auctions/z/extra"}]
    with pytest.raises(SystemExit) as error:
        compare.parse_cars(json.dumps(names[:count]))
    assert str(count) in str(error.value)


def test_the_theme_can_travel_inside_the_cars_payload():
    payload = json.dumps({"theme": "German saloons", "cars": _cars(2)})
    assert len(compare.parse_cars(payload)) == 2
    assert compare.theme_in(payload) == "German saloons"
    assert compare.theme_in(json.dumps(_cars(2))) == ""


def test_plate_boxes_stay_beside_the_urls_not_inside_them():
    cars = _cars(2)
    cars[0]["photos"]["blur"] = {"front": {"x": 0.1, "y": 0.2, "w": 0.1, "h": 0.1}}
    parsed = compare.parse_cars(json.dumps(cars))
    assert parsed[0]["blur"]["front"]["x"] == 0.1
    assert "blur" not in parsed[0]["photos"]


# ------------------------------------------------------------ the script

def test_a_clean_comparison_has_no_violations():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    assert compare.compare_violations(_package(cars), cars) == []


def test_a_car_never_named_in_the_script_is_caught():
    """Every car is on screen for every beat of a comparison. One that is
    never mentioned is a picture the viewer has to explain to themselves."""
    cars = compare.parse_cars(json.dumps(_cars(3)))
    package = _package(cars)
    package["script"] = package["script"].replace("Audi S4", "something else")
    problems = compare.compare_violations(package, cars)
    assert any("Audi S4" in p and "never named" in p for p in problems), problems


def test_a_video_that_never_changes_view_is_caught():
    """Every scene on "exterior" is one picture held for a minute."""
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    for scene in package["scenes"]:
        scene["media_type"] = "exterior"
    problems = compare.compare_violations(package, cars)
    assert any("same view" in p for p in problems), problems


def test_an_ending_that_does_not_ask_the_viewer_is_caught():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["scenes"][-1]["narration"] = "So those are the three of them."
    problems = compare.compare_violations(package, cars)
    assert any("question" in p for p in problems), problems


def test_a_one_word_headline_is_caught():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["scenes"][1]["headline"] = "AMG"
    problems = compare.compare_violations(package, cars)
    assert any("AMG" in p and "one word" in p for p in problems), problems


def test_the_word_floor_and_cap_are_enforced_per_car_count():
    for count in (2, 3):
        cars = compare.parse_cars(json.dumps(_cars(count)))
        low, high = compare.COMPARE_STYLES[count]["words"]
        assert compare.compare_violations(_package(cars, words=low - 25), cars)
        assert compare.compare_violations(_package(cars, words=high + 25), cars)
        assert compare.compare_violations(_package(cars), cars) == []


def test_the_prompt_tells_the_model_every_car_is_on_screen_at_once():
    """The single thing that makes this script different from a countdown.
    Written as a tour of car one then car two, the narration would be
    describing a picture that is not what is on screen, because all of
    them are up the whole time."""
    cars = compare.parse_cars(json.dumps(_cars(3)))
    cars[1]["notes"] = "the S65 engine swap"
    prompt = compare.compare_prompt(cars, compare.COMPARE_STYLES[3], "German saloons")
    for index in range(3):
        assert f"CAR {index + 1}:" in prompt
    assert "the S65 engine swap" in prompt
    assert "German saloons" in prompt
    assert "stacked one above the other" in prompt
    assert "SAME" in prompt and "media_type" in prompt
    # And it must not ask for a countdown any more.
    assert "number one" not in prompt.lower()


# -------------------------------------------------------------- the view

def test_a_beat_shows_the_matching_view_of_a_car():
    photos = {"front": {"path": "a/front.jpg"}, "interior": {"path": "a/int.jpg"},
              "engine": {"path": "a/eng.jpg"}}
    assert compare._pick_view(photos, "interior", set())["path"] == "a/int.jpg"
    assert compare._pick_view(photos, "engine", set())["path"] == "a/eng.jpg"
    assert compare._pick_view(photos, "exterior", set())["path"] == "a/front.jpg"


def test_a_car_missing_that_view_still_appears_rather_than_vanishing():
    """A car that drops out of the engine beat leaves the viewer counting
    two cars where there were three, and reading the wrong interior as
    the wrong car's for the rest of the video."""
    photos = {"front": {"path": "a/front.jpg"}}
    chosen = compare._pick_view(photos, "engine", set())
    assert chosen is not None and chosen["path"] == "a/front.jpg"


def test_a_view_already_shown_is_avoided_when_there_is_another():
    photos = {"front": {"path": "a/front.jpg"}, "side": {"path": "a/side.jpg"}}
    first = compare._pick_view(photos, "exterior", set())
    second = compare._pick_view(photos, "exterior", {first["path"]})
    assert first["path"] != second["path"]


def _photo_file(tmp_path, name, colour):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (600, 400), colour).save(path)
    return path


def test_every_scene_gets_one_frame_holding_every_car(tmp_path):
    """The renderer is handed one picture per scene exactly as always --
    that picture simply has all the cars in it."""
    output = tmp_path / "build"
    for index, colour in enumerate([(220, 30, 30, 255), (30, 200, 30, 255)]):
        _photo_file(output / "images" / f"car{index}", "front.png", colour)
        _photo_file(output / "images" / f"car{index}", "int.png", colour)
    by_car = [
        {"front": {"path": f"images/car{i}/front.png"},
         "interior": {"path": f"images/car{i}/int.png"}}
        for i in range(2)
    ]
    cars = compare.parse_cars(json.dumps(_cars(2)))
    scenes = [_scene("exterior"), _scene("interior"), _scene("exterior")]
    media = compare.comparison_frames(scenes, by_car, cars, output, (0, 0, 1063, 879))

    assert len(media) == len(scenes)
    assert [item["type"] for item in media] == ["exterior", "interior", "exterior"]
    for item in media:
        frame = output / item["path"]
        assert frame.exists(), item
        with Image.open(frame) as opened:
            assert opened.size == (1063, 879)


def test_the_cars_keep_their_order_from_the_first_beat_to_the_last(tmp_path):
    """Car one is the top band in every scene. If the order moved, a
    viewer could not tell whose interior they were looking at."""
    import compare_frame

    output = tmp_path / "build"
    reds, greens = (220, 30, 30, 255), (30, 200, 30, 255)
    for index, colour in enumerate([reds, greens]):
        _photo_file(output / "images" / f"car{index}", "front.png", colour)
        _photo_file(output / "images" / f"car{index}", "int.png", colour)
    by_car = [
        {"front": {"path": f"images/car{i}/front.png"},
         "interior": {"path": f"images/car{i}/int.png"}}
        for i in range(2)
    ]
    cars = compare.parse_cars(json.dumps(_cars(2)))
    scenes = [_scene("exterior"), _scene("interior")]
    media = compare.comparison_frames(scenes, by_car, cars, output, (0, 0, 1063, 879))

    for item in media:
        with Image.open(output / item["path"]) as frame:
            frame = frame.convert("RGBA")
            boxes = compare_frame.band_boxes(frame.size, 2)
            tops, bottoms = [], []
            for target, (bx, by, bw, bh) in zip((tops, bottoms), boxes):
                region = frame.crop((bx, by, bx + bw, by + bh))
                target.extend(c for n, c in (region.getcolors(maxcolors=1_000_000) or [])
                              if c[3] > 200)
            # Red on top, green underneath, in every scene.
            assert any(c[0] > 150 and c[1] < 100 for c in tops), item
            assert any(c[1] > 150 and c[0] < 100 for c in bottoms), item


def test_every_car_gets_its_own_image_directory(tmp_path, monkeypatch):
    """Three cars sharing one directory would leave a single front.jpg
    between them and build the whole comparison from the last car."""
    seen = []

    def fake_gather(photo_urls, images_dir, entry, plate_boxes=None, need_facing=True):
        seen.append(Path(images_dir))
        # What the real one returns, in the words it really uses: a path
        # relative to the PARENT of the directory it was handed, and a
        # category from the single-car build's vocabulary. Written with
        # this module's own slot names instead, this test proved a doubled
        # path prefix correct, and then proved a lookup correct that
        # matched nothing in a real build.
        car = Path(images_dir).name
        return [{"path": f"{car}/manual/front.jpg", "type": "exterior",
                 "category": "exterior_front", "facing_direction": "left"}]

    monkeypatch.setattr(compare, "gather_manual_media", fake_gather)
    cars = compare.parse_cars(json.dumps(_cars(3)))
    by_car = compare._photos_by_car(cars, tmp_path / "images")
    assert len({str(path) for path in seen}) == 3, seen
    assert [photos["front"]["path"] for photos in by_car] == [
        "images/car0/manual/front.jpg",
        "images/car1/manual/front.jpg",
        "images/car2/manual/front.jpg",
    ]


def test_a_car_with_no_photos_stops_the_build(tmp_path):
    cars = compare.parse_cars(json.dumps(_cars(3, photos=False)))
    with pytest.raises(SystemExit) as error:
        compare._photos_by_car(cars, tmp_path / "images")
    assert "no photos" in str(error.value)


# ------------------------------------------------------------ the listing

def test_the_description_lists_every_car():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    meta = compare.compare_metadata(
        {"theme": "three German saloons", "youtube_title": "THREE GERMAN SALOONS"}, cars)
    for label in ("C63 AMG", "M3", "S4"):
        assert label in meta["description"], meta["description"]
    assert "Photos via Cars & Bids" in meta["description"]
    # All three named in the first comment, since none of them "won".
    for label in ("C63 AMG", "M3", "S4"):
        assert label in meta["comment"], meta["comment"]


def test_public_text_never_carries_an_em_dash():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    cars[0]["worth"] = "20k — maybe less"
    meta = compare.compare_metadata(
        {"theme": "saloons — all of them", "youtube_title": "A — B"}, cars)
    for field in ("title", "description", "comment"):
        assert "—" not in meta[field], (field, meta[field])
    assert not any("—" in tag for tag in meta["tags"])


# ------------------------------------------------- the spotlight format

def test_a_focused_beat_shows_that_car_alone(tmp_path):
    """The open and the verdict are the whole row; a beat about one car is
    that car, filling the box. Held in the stacked view for the entire
    minute each car gets a third of the screen, and at that size an
    interior is a smudge."""
    import compare_frame

    output = tmp_path / "build"
    reds, greens = (220, 30, 30, 255), (30, 200, 30, 255)
    for index, colour in enumerate([reds, greens]):
        _photo_file(output / "images" / f"car{index}", "front.png", colour)
        _photo_file(output / "images" / f"car{index}", "int.png", colour)
    by_car = [{"front": {"path": f"images/car{i}/front.png"},
               "interior": {"path": f"images/car{i}/int.png"}} for i in range(2)]
    cars = compare.parse_cars(json.dumps(_cars(2)))
    scenes = [_scene("exterior"), _scene("exterior", focus=2), _scene("exterior")]
    media = compare.comparison_frames(scenes, by_car, cars, output, (0, 0, 1063, 879))

    def colours(path):
        with Image.open(output / path) as frame:
            frame = frame.convert("RGBA")
            return [c for n, c in (frame.getcolors(maxcolors=1_000_000) or []) if c[3] > 200]

    # Car one's red specifically, not the badge's: the badge is drawn in
    # an accent red too, and a looser test passes whatever is on screen.
    is_car_one = lambda c: c[0] > 200 and c[1] < 40 and c[2] < 40
    is_car_two = lambda c: c[1] > 150 and c[0] < 100

    focused = colours(media[1]["path"])
    assert any(is_car_two(c) for c in focused), "car two is not on the focused beat"
    assert not any(is_car_one(c) for c in focused), "car one is still on screen"
    # And the beats either side still hold both.
    for index in (0, 2):
        both = colours(media[index]["path"])
        assert any(is_car_one(c) for c in both)
        assert any(is_car_two(c) for c in both)


def test_a_focused_beat_carries_the_price_the_script_researched(tmp_path):
    """What the narration says out loud and what the badge says have to be
    the same number, so the frame takes the script's figure over the
    listing's sold price when the model found one."""
    output = tmp_path / "build"
    _photo_file(output / "images" / "car0", "front.png", (200, 200, 200, 255))
    _photo_file(output / "images" / "car1", "front.png", (200, 200, 200, 255))
    by_car = [{"front": {"path": f"images/car{i}/front.png"}} for i in range(2)]
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    captured = {}

    import compare_frame
    original = compare.write_spotlight

    def spy(photo, out, **kwargs):
        captured.update(kwargs)
        return original(photo, out, **kwargs)

    compare.write_spotlight = spy
    try:
        compare.comparison_frames([_scene("exterior", focus=1)], by_car, cars, output,
                                  (0, 0, 1063, 879), facts=package["cars"])
    finally:
        compare.write_spotlight = original
    assert captured["label"] == cars[0]["label"]
    assert captured["sublabel"] == package["cars"][0]["price_today"]


def test_every_car_has_to_get_a_beat_of_its_own():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    package = _package(cars)
    for scene in package["scenes"]:
        if scene["focus"] == 2:
            scene["focus"] = 1
    problems = compare.compare_violations(package, cars)
    assert any("car 2" in p and "never gets a beat" in p for p in problems), problems


def test_the_open_and_the_verdict_have_to_show_everybody():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["scenes"][0]["focus"] = 1
    assert any("the open has to show all of them" in p
               for p in compare.compare_violations(package, cars))

    package = _package(cars)
    package["scenes"][-1]["focus"] = 2
    assert any("the verdict has to show all of them" in p
               for p in compare.compare_violations(package, cars))


def test_close_ups_out_of_order_are_caught():
    """The stacked row is the only thing tying a close-up back to a
    position. Visiting the cars 1, 3, 2 makes that row a lie."""
    cars = compare.parse_cars(json.dumps(_cars(3)))
    package = _package(cars)
    focused = [s for s in package["scenes"] if s["focus"]]
    focused[1]["focus"], focused[2]["focus"] = 3, 2
    assert any("out of order" in p for p in compare.compare_violations(package, cars))


def test_a_focused_beat_that_never_mentions_the_others_is_caught():
    """One car is on screen alone and the narration reads fine by itself
    while telling the viewer nothing about the choice they came for."""
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    focused = [s for s in package["scenes"] if s["focus"]][0]
    focused["narration"] = "It makes three hundred and six horsepower and sounds good."
    package["script"] = " ".join(s["narration"] for s in package["scenes"])
    problems = compare.compare_violations(package, cars)
    assert any("never measures it against the others" in p for p in problems), problems


def test_a_comparison_that_slips_back_into_a_countdown_is_caught():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    package = _package(cars)
    package["scenes"][1]["narration"] = "Number three, the Audi S4, cheapest of the lot."
    package["script"] = " ".join(s["narration"] for s in package["scenes"])
    assert any("nothing in this video is ranked" in p
               for p in compare.compare_violations(package, cars))


def test_all_the_cars_need_the_same_facts_filled_in():
    """Asked for free text the model praised one car's engine and another
    car's cabin, which tells a viewer nothing, because the two are never
    measured against each other. The grid forces the axes to match."""
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["cars"][1]["price_today"] = ""
    package["cars"][1]["horsepower"] = None
    package["cars"][0]["the_catch"] = ""
    problems = compare.compare_violations(package, cars)
    assert any("no price in the grid" in p for p in problems), problems
    assert any("no power figure" in p for p in problems), problems
    assert any("makes it an advert" in p for p in problems), problems


def test_a_missing_grid_is_caught():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    package = _package(cars)
    package["cars"] = package["cars"][:1]
    assert any("the car grid has 1 car(s) in it, not 3" in p
               for p in compare.compare_violations(package, cars))


def test_the_schema_lets_a_scene_name_one_car_and_demands_the_grid():
    schema = compare._compare_schema(3, 9)
    scene = schema["properties"]["scenes"]["items"]
    assert "focus" in scene["required"]
    assert scene["properties"]["focus"]["type"] == ["integer", "null"]
    grid = schema["properties"]["cars"]
    assert grid["minItems"] == grid["maxItems"] == 3
    assert set(grid["items"]["required"]) == {
        "label", "horsepower", "zero_to_sixty_seconds", "price_today", "the_catch"}
    assert "cars" in schema["required"]


def test_the_prompt_asks_for_both_kinds_of_beat():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    prompt = compare.compare_prompt(cars, compare.COMPARE_STYLES[3], "German saloons")
    assert "focus null" in prompt
    assert "focus 1, 2 or 3" in prompt
    assert "One focused beat per car" in prompt
    # And it has to say what a focused beat must still do, because that is
    # the beat where a comparison quietly stops comparing.
    assert "against the others" in prompt
    assert "Never say \"number two\"" in prompt


def test_a_close_up_says_where_that_car_sits_in_the_row(tmp_path):
    """"2 of 3", not "#2": the badge places the close-up in the row the
    viewer has been looking at. A "#2" would say it came second, and
    nothing in this video is ranked."""
    output = tmp_path / "build"
    for index in range(3):
        _photo_file(output / "images" / f"car{index}", "front.png", (200, 200, 200, 255))
    by_car = [{"front": {"path": f"images/car{i}/front.png"}} for i in range(3)]
    cars = compare.parse_cars(json.dumps(_cars(3)))
    seen = []
    original = compare.write_spotlight
    compare.write_spotlight = lambda photo, out, **kw: (seen.append(kw["badge"]),
                                                        original(photo, out, **kw))[1]
    try:
        compare.comparison_frames([_scene("exterior", focus=2)], by_car, cars, output,
                                  (0, 0, 1063, 879))
    finally:
        compare.write_spotlight = original
    assert seen == ["2 of 3"], seen


# ------------------------------------------- photos, without a model bill

def test_a_car_with_only_a_listing_gets_its_photos_scraped(tmp_path):
    """The planner picks cars off an index page, which carries no gallery,
    so a comparison arrives with a URL and nothing else. Without this
    every scheduled comparison stopped at "car 1 has no photos"."""
    calls = []

    def fake_run(command, cwd=None, check=False):
        calls.append(command)
        out_json = [a.split("=", 1)[1] for a in command if a.startswith("--out-json=")][0]
        Path(out_json).write_text(json.dumps({"downloaded_images": [
            {"path": "front-01.jpg", "url": "https://img/f.jpg", "labels": ["front"]},
            {"path": "interior-02.jpg", "url": "https://img/i.jpg", "labels": ["interior"]},
            {"path": "engine-03.jpg", "url": "https://img/e.jpg", "labels": ["engine"]},
            {"path": "detail-04.jpg", "url": "https://img/d.jpg", "labels": ["detail"]},
        ]}))

    car = {"url": "https://carsandbids.com/auctions/x/2008-bmw-335i", "label": "2008 BMW 335i"}
    slots = compare.listing_photos(car, 0, tmp_path, run=fake_run)
    assert slots == {"front": "https://img/f.jpg", "interior": "https://img/i.jpg",
                     "engine": "https://img/e.jpg"}
    assert any(a.startswith("--auction-url=https://carsandbids.com/") for a in calls[0])


def test_scraping_a_gallery_costs_no_model_calls(tmp_path, monkeypatch):
    """The single-car build pays a model call per photo to sort them into
    slots. On three cars that bill is tripled, for pictures that are on
    screen for fifteen seconds each -- and the listing's own captions
    already say which is which."""
    import cars_and_bids

    def explode(*args, **kwargs):
        raise AssertionError("a comparison must not pay to review photos")

    monkeypatch.setattr(cars_and_bids, "review_draft_images", explode)
    monkeypatch.setattr(cars_and_bids, "_openai_review", explode)
    compare.listing_photos({"url": "https://carsandbids.com/auctions/x/y", "label": "A B C"},
                           0, tmp_path, run=lambda *a, **k: None)


def test_a_listing_that_yields_nothing_stops_the_build(tmp_path, monkeypatch):
    """Loudly, before the research spend, rather than rendering a
    comparison with an empty band where a car should be."""
    monkeypatch.setattr(compare, "listing_photos", lambda *a, **k: {})
    cars = compare.parse_cars(json.dumps(_cars(2, photos=False)))
    with pytest.raises(SystemExit) as error:
        compare._photos_by_car(cars, tmp_path)
    assert "no photos" in str(error.value)


def test_photos_are_gathered_before_the_script_is_paid_for():
    """A run that found no gallery for the second car died after the
    script had been written and billed. Scraping is free and researching
    is not, so the free thing goes first."""
    import inspect

    source = inspect.getsource(compare.build_compare)
    assert source.index("_photos_by_car") < source.index("research_comparison("), (
        "research is paid for before the photos are known to exist")


def test_a_two_word_make_is_not_treated_as_a_foreign_one():
    """The scraper rejects a photo whose caption names a make other than
    the car's. Asked for "mercedes-benz" it rejected every photo on a
    Mercedes listing, because "mercedes" in its own list of makes is not
    equal to "mercedes-benz", so the car's own make was tested as a
    foreign one and matched every caption. Fifty usable photos became
    none, and the build died.

    This reads the source because the scraper is a script with no exports
    and no runner; it is here to stop the equality test coming back.
    """
    source = (ROOT / "scraper" / "car-source-scraper" / "src"
              / "scrape-carsandbids-gallery.js").read_text()
    assert "makeRoot" in source, "the first-word fallback is gone"
    assert "foreignMake === makeToken || foreignMake === makeRoot" in source, source[:0]


def test_a_photo_the_build_cannot_find_stops_it(tmp_path):
    """The frame tolerates one unreadable file on purpose, which is what
    let a doubled path through: every band rendered empty and the build
    finished, uploading a video of names and prices on a white card with
    no cars in it."""
    output = tmp_path / "build"
    (output / "images").mkdir(parents=True)
    by_car = [{"front": {"path": "images/car0/nope.png"}},
              {"front": {"path": "images/car1/nope.png"}}]
    cars = compare.parse_cars(json.dumps(_cars(2)))
    with pytest.raises(SystemExit) as error:
        compare.comparison_frames([_scene("exterior")], by_car, cars, output, (0, 0, 1063, 879))
    assert "not where the build says it is" in str(error.value)


def test_a_cars_photos_are_found_where_they_were_put(tmp_path, monkeypatch):
    """gather_manual_media reports a path relative to the PARENT of the
    directory it is handed, and it is handed car<n>, so it already names
    the car. Naming it again produced images/car0/car0/..."""
    images = tmp_path / "images"

    def fake_gather(slots, car_dir, entry, plate_boxes=None, need_facing=True):
        dest = Path(car_dir) / "manual"
        dest.mkdir(parents=True, exist_ok=True)
        out = []
        for slot in slots:
            (dest / f"{slot}.png").write_bytes(b"x")
            out.append({"path": str((dest / f"{slot}.png").relative_to(Path(car_dir).parent)),
                        "type": "exterior", "category": slot, "facing_direction": "unclear"})
        return out

    monkeypatch.setattr(compare, "gather_manual_media", fake_gather)
    cars = compare.parse_cars(json.dumps(_cars(2)))
    by_car = compare._photos_by_car(cars, images)
    for found in by_car:
        for item in found.values():
            assert (images.parent / item["path"]).exists(), item["path"]


# -------------------------------------------------- what reaches the screen

@pytest.mark.parametrize("given,expected", [
    ("$8,700 (supplied estimate)", "$8,700"),
    ("around $12,300", "around $12,300"),
    ("from $5,500", "from $5,500"),
    ("$8,700", "$8,700"),
    ("about £1,500", "about £1,500"),
    ("roughly 9k, depending on condition ([a](b))", "roughly 9k, depending"),
])
def test_a_price_badge_is_a_price_not_a_sentence(given, expected):
    """Offered the sold price as "what it is worth today", the model
    hedged every one into "$8,700 (supplied estimate)" -- and that string
    went onto the screen under the car's name, three times a frame."""
    assert compare._price_only(given) == expected


def test_the_grid_is_stripped_of_the_sources_web_search_leaves_behind():
    """The catch came back carrying a bracketed markdown link with a
    tracking parameter in it. Fine in a transcript, not in a video."""
    cleaned = compare._strip_citations(
        "The only one without a back seat ([ragtop.org](https://x/y?utm_source=openai))")
    assert "ragtop" not in cleaned and "http" not in cleaned


def test_a_price_that_is_really_a_sentence_is_caught():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["cars"][0]["price_today"] = "$8,700 (supplied estimate, unverified)"
    problems = compare.compare_violations(package, cars)
    assert any("rather than a price" in p for p in problems), problems


# ------------------------------------------------------- which view, when

def _views(by_car, media_type, used=None):
    used = set() if used is None else used
    return [(compare._pick_view(photos, media_type, used) or {}).get("category")
            for photos in by_car]


def _full_car(index):
    return {slot: {"path": f"car{index}/{slot}.png", "category": slot}
            for slot in compare.PHOTO_SLOTS}


def test_the_opening_shot_is_three_exteriors():
    """It opened on one Mercedes and two dashboards: the exterior order
    fell through to "interior" for any car whose side shot was already
    spent. A viewer cannot tell three convertibles apart from their cup
    holders."""
    by_car = [_full_car(i) for i in range(3)]
    used = set()
    picked = [compare._pick_view(photos, "exterior", used) for photos in by_car]
    for item in picked:
        used.add(item["path"])
    assert [item["category"] for item in picked] == ["side", "side", "side"]


def test_an_engine_beat_shows_engines():
    """"Pop both hoods" was spoken over a photo of a door."""
    by_car = [_full_car(i) for i in range(3)]
    assert _views(by_car, "engine") == ["engine"] * 3


def test_an_interior_beat_shows_interiors():
    by_car = [_full_car(i) for i in range(3)]
    assert _views(by_car, "interior") == ["interior"] * 3


def test_a_cars_close_up_is_not_the_photo_it_was_just_shown_in():
    """If the opening row was all fronts, the close-up should not be the
    same front again: cutting from a photo to itself reads as the video
    freezing."""
    photos = _full_car(0)
    used = set()
    first = compare._pick_view(photos, "exterior", used)
    used.add(first["path"])
    second = compare._pick_view(photos, "exterior", used)
    assert second["path"] != first["path"]
    assert second["category"] in ("front", "rear")


def test_a_car_with_no_engine_photo_still_appears_on_the_engine_beat():
    """A hole where the third car was leaves the viewer counting two."""
    photos = {"side": {"path": "a/side.png", "category": "side"}}
    assert compare._pick_view(photos, "engine", set())["category"] == "side"


def test_the_scraper_opens_the_photo_gallery():
    """The listing page shows a handful of photographs and only the
    gallery behind them carries the section each belongs to. On one
    listing the page gave 50 images, 41 with no section at all; the
    gallery gave 102 properly sectioned, 31 of them under mechanical --
    which is where the engine bay lives, and why no build had ever shown
    one.

    Source-level: the scraper is a script with no exports and no runner.
    """
    source = (ROOT / "scraper" / "car-source-scraper" / "src"
              / "scrape-carsandbids-gallery.js").read_text()
    assert "async function openPhotoGallery" in source
    assert "mechanical" in source, "the engine bay's own section is not recognised"
    assert "gallery_opened" in source, "a listing that fell back to the page would be invisible"


# ------------------------------------------- a comparison of models, not cars

def test_prices_are_about_the_model_not_one_hammer_price():
    """"Fifty five hundred dollars" is what one example made on one
    Tuesday. Rounded, it is what the car costs, which is the only
    version of the number a viewer can act on."""
    assert compare._about("$5,500") == "around $6K"
    assert compare._about("$12,300") == "around $12K"
    assert compare._about("") == ""


def test_the_prompt_forbids_everything_true_of_only_one_car():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    prompt = compare.compare_prompt(cars, compare.COMPARE_STYLES[3])
    assert "COMPARISON OF MODELS" in prompt
    assert "accident history" in prompt
    assert "cannot buy the car in the photograph" in prompt
    # And the roster must not hand it an exact hammer price to repeat.
    assert "$20,000" not in prompt and "around" in prompt


@pytest.mark.parametrize("line", [
    "The Audi is the priciest here, even with accident history.",
    "It was bid to ten grand and did not sell.",
    "The listing says the exhaust is aftermarket.",
    "This example has full service records.",
])
def test_talking_about_one_car_instead_of_the_model_is_caught(line):
    """A viewer shopping for one of these cannot buy the car in the
    photograph, so its exhaust tells them nothing."""
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["scenes"][1]["narration"] = line
    package["script"] = " ".join(s["narration"] for s in package["scenes"])
    problems = compare.compare_violations(package, cars)
    assert any("rather than about the car" in p for p in problems), (line, problems)


def test_a_model_wide_fault_is_still_allowed():
    """"The timing chain is the one to check on these" is what the model
    is known for, and belongs in."""
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["scenes"][1]["narration"] = (
        "The BMW is the cheapest here, but the timing chain is the one to check on these.")
    package["script"] = " ".join(s["narration"] for s in package["scenes"])
    assert not any("rather than about the car" in p
                   for p in compare.compare_violations(package, cars))


# ------------------------------------------------------------- thumbnail

def test_the_thumbnail_shows_every_car(tmp_path):
    """A thumbnail for a three-car video that shows one car is
    advertising a video that does not exist."""
    from PIL import Image

    output = tmp_path / "build"
    for index, colour in enumerate([(220, 30, 30, 255), (30, 200, 30, 255), (30, 30, 220, 255)]):
        _photo_file(output / "images" / f"car{index}", "side.png", colour)
    by_car = [{"side": {"path": f"images/car{i}/side.png", "category": "side"}}
              for i in range(3)]
    cars = compare.parse_cars(json.dumps(_cars(3)))
    hero = compare.thumbnail_hero(by_car, cars, output)
    assert hero is not None and hero.is_file()
    with Image.open(hero) as frame:
        frame = frame.convert("RGBA")
        found = [c for n, c in (frame.getcolors(maxcolors=1_000_000) or []) if c[3] > 200]
    for channel in range(3):
        assert any(c[channel] > 150 and sum(c[:3]) - c[channel] < 150 for c in found), (
            f"car {channel + 1} is not in the thumbnail")


def test_a_comparison_thumbnail_is_titled_with_the_cars():
    import thumbnail as thumb

    manifest = {"compare": {"cars": [{"label": "2012 BMW 335i Convertible"},
                                     {"label": "2003 Mercedes-Benz SLK320"},
                                     {"label": "2016 Audi S5 Cabriolet"}]}}
    assert thumb._title_text(manifest) == "BMW vs MERCEDES vs AUDI"
    # And no marque underneath: the title already names all three.
    assert thumb._make_text(manifest) == ""


def test_a_single_car_thumbnail_is_unchanged():
    import thumbnail as thumb

    manifest = {"car": {"make": "Porsche", "model": "911 Targa 4 GTS"}}
    assert thumb._title_text(manifest) == "911 TARGA 4 GTS"
    assert "PORSCHE" in thumb._make_text(manifest).upper()


# ----------------------------------------------------------- the table

def test_the_table_has_a_column_per_car_and_a_row_per_figure():
    """The single-car table prints a label and one value. Three cars
    cannot be read that way: the viewer has to compare across."""
    cars = compare.parse_cars(json.dumps(_cars(3)))
    package = _package(cars)
    table = compare.compare_specs(package, cars)
    assert table["cars"] == ["MERCEDES", "BMW", "AUDI"]
    titles = [row["title"] for row in table["rows"]]
    assert titles == ["Power", "0-60", "Price"]
    for row in table["rows"]:
        assert len(row["values"]) == 3, row
    assert table["rows"][0]["values"] == ["300 hp", "310 hp", "320 hp"]


def test_the_table_drops_a_row_no_car_has_a_figure_for():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    for fact in package["cars"]:
        fact["zero_to_sixty_seconds"] = None
    titles = [row["title"] for row in compare.compare_specs(package, cars)["rows"]]
    assert "0-60" not in titles and "Power" in titles


def test_the_table_and_the_narration_come_from_one_grid():
    """So the number on screen and the number being spoken cannot
    drift apart."""
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    table = compare.compare_specs(package, cars)
    prices = [row for row in table["rows"] if row["field"] == "price"][0]["values"]
    # The same figures, minus the approximation word the column has no
    # room for: what is drawn cannot be a different number from what is
    # said.
    for drawn, spoken in zip(prices, (fact["price_today"] for fact in package["cars"])):
        assert drawn in spoken, (drawn, spoken)
        assert any(ch.isdigit() for ch in drawn), drawn


def test_a_comparison_renders_the_comparison_table_not_the_single_car_one():
    import inspect

    import narrator_video

    source = inspect.getsource(narrator_video.render_narrator_video)
    assert "compare_specs" in source
    assert "_compare_table_clips" in source


def test_the_table_draws_with_three_columns(tmp_path):
    from PIL import Image

    import narrator_video

    out = narrator_video._draw_compare_table(
        ["MERCEDES", "BMW", "AUDI"],
        [("horsepower", "POWER", ["215 hp", "300 hp", "333 hp"]),
         ("price", "PRICE", ["around $9K", "around $6K", "around $12K"])],
        (1080, 1920), tmp_path / "table.png")
    assert out is not None and out.is_file()
    with Image.open(out) as frame:
        assert frame.size == (1080, 1920)
        frame = frame.convert("RGBA")
        xs = [x for x in range(0, 1080, 4) for y in range(1300, 1560, 4)
              if frame.getpixel((x, y))[3] > 100]
    # Wide enough that three columns are really drawn, and stopping
    # short of the furthest left the character reaches (0.389 of the
    # frame, on a gesture): at 0.62 the table ran across his head.
    import narrator_video

    assert max(xs) > 1080 * 0.30, max(xs)
    assert max(xs) <= 1080 * narrator_video.COMPARE_TABLE_MAX_WIDTH_RATIO, max(xs)
    assert max(xs) < 1080 * 0.389, max(xs)


def test_an_empty_table_draws_nothing(tmp_path):
    import narrator_video

    assert narrator_video._draw_compare_table([], [], (1080, 1920), tmp_path / "x.png") is None
    assert narrator_video._draw_compare_table(["A"], [], (1080, 1920), tmp_path / "x.png") is None


@pytest.mark.parametrize("label,expected", [
    ("2003 Mercedes-Benz SLK320", "MERCEDES"),
    ("2012 BMW 335i Convertible", "BMW"),
    ("2016 Audi S5 Cabriolet", "AUDI"),
    ("1998 Toyota Land Cruiser", "TOYOTA"),
    ("", ""),
])
def test_a_column_is_headed_by_the_marque_alone(label, expected):
    """Given a whole column to itself "MERCEDES-BENZ" was shrunk to fit
    and came out half the size of "BMW" beside it, which reads as a
    mistake rather than as a longer name."""
    assert compare.short_name(label) == expected


def test_the_slots_survive_the_trip_through_gather_manual_media(tmp_path, monkeypatch):
    """gather_manual_media answers in the single-car build's vocabulary --
    "exterior_side", "engine_bay" -- and this module asks in slots. Keying
    on what it returns meant every exterior beat matched nothing and fell
    through to the one key that did match, so the video opened on three
    dashboards. The real category names are used here on purpose."""
    from single_car_short import MANUAL_PHOTO_FIELDS

    def fake_gather(slots, car_dir, entry, plate_boxes=None, need_facing=True):
        out = []
        for field in slots:
            path = Path(car_dir) / "manual" / f"{field}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
            out.append({"path": str(path.relative_to(Path(car_dir).parent)),
                        "type": "exterior", "category": MANUAL_PHOTO_FIELDS[field],
                        "facing_direction": "unclear"})
        return out

    monkeypatch.setattr(compare, "gather_manual_media", fake_gather)
    monkeypatch.setattr(compare, "listing_photos",
                        lambda car, index, images_dir, **kw: {s: "u" for s in compare.PHOTO_SLOTS})
    cars = compare.parse_cars(json.dumps(_cars(2, photos=False)))
    by_car = compare._photos_by_car(cars, tmp_path / "images")
    for photos in by_car:
        assert set(photos) == set(compare.PHOTO_SLOTS), sorted(photos)
    # And the beats then find what they ask for.
    assert compare._pick_view(by_car[0], "exterior", set())["category"] == "side"
    assert compare._pick_view(by_car[0], "engine", set())["category"] == "engine"
    assert compare._pick_view(by_car[0], "interior", set())["category"] == "interior"


# ------------------------------------- the script matches the pictures

def test_a_view_no_car_has_is_not_offered_to_the_script():
    """"Pop the hoods" over a photo of a door is the script describing a
    video that was not made. The model cannot see the gallery, so it has
    to be told."""
    by_car = [{"front": {}, "side": {}, "interior": {}},
              {"rear": {}, "interior": {}}]
    assert compare.available_views(by_car) == {"exterior", "interior"}


def test_a_view_only_one_car_has_is_not_a_comparison():
    """One car's engine bay against two blank bands compares nothing."""
    by_car = [{"side": {}, "engine": {}}, {"side": {}}, {"side": {}}]
    assert compare.available_views(by_car) == {"exterior"}


def test_a_view_every_car_has_is_offered():
    by_car = [{"side": {}, "engine": {}, "interior": {}} for _ in range(3)]
    assert compare.available_views(by_car) == {"exterior", "engine", "interior"}


def test_the_prompt_names_the_views_and_forbids_the_rest():
    cars = compare.parse_cars(json.dumps(_cars(3)))
    prompt = compare.compare_prompt(cars, compare.COMPARE_STYLES[3],
                                    views={"exterior", "interior"})
    assert "PHOTOGRAPHS AVAILABLE: exterior, interior" in prompt
    assert "no engine photographs" in prompt
    assert "no interior photographs" not in prompt


def test_a_beat_about_pictures_that_do_not_exist_is_caught():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["scenes"][-2]["media_type"] = "engine"
    problems = compare.compare_violations(package, cars, views={"exterior", "interior"})
    assert any("no engine photographs" in p for p in problems), problems


def test_a_beat_the_photographs_support_is_not_caught():
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    problems = compare.compare_violations(
        package, cars, views={"exterior", "engine", "interior"})
    assert not any("photographs of these cars" in p for p in problems), problems


@pytest.mark.parametrize("labels,expected", [
    (["2012 BMW 335i Convertible", "2016 Audi S5 Cabriolet", "2017 BMW M4 Convertible"],
     ["335I", "AUDI", "M4"]),
    (["2019 Honda Civic Type R", "2020 Ford F-150 Raptor", "2017 BMW M4 Convertible"],
     ["HONDA", "FORD", "BMW"]),
    (["2003 Mercedes-Benz SLK320", "2005 Mercedes-Benz SLK350"], ["SLK320", "SLK350"]),
])
def test_two_cars_of_one_make_do_not_share_a_column_heading(labels, expected):
    """Two BMWs headed two columns "BMW" and "BMW", which tells the
    viewer nothing and quietly makes the whole table unreadable."""
    assert compare.column_names(labels) == expected


def test_a_body_style_never_stands_in_for_a_model():
    """In a video about three convertibles, "Convertible" is what they
    have in common, not what tells them apart."""
    assert compare.model_name("2012 BMW 335i Convertible") == "335I"
    assert compare.model_name("2017 BMW Convertible M4") == "M4"


def test_the_table_headings_come_out_unambiguous():
    cars = compare.parse_cars(json.dumps([
        {"label": "2012 BMW 335i Convertible", "url": "u1"},
        {"label": "2016 Audi S5 Cabriolet", "url": "u2"},
        {"label": "2017 BMW M4 Convertible", "url": "u3"}]))
    package = _package(cars)
    assert compare.compare_specs(package, cars)["cars"] == ["335I", "AUDI", "M4"]


def test_the_table_prints_the_price_without_the_approximation():
    """"around" belongs in the narration, where there is room for it. In
    a column a third of the table wide it is a word that shrinks the
    number."""
    cars = compare.parse_cars(json.dumps(_cars(2)))
    package = _package(cars)
    package["cars"][0]["price_today"] = "around $9,000"
    package["cars"][1]["price_today"] = "from $12K"
    prices = [row for row in compare.compare_specs(package, cars)["rows"]
              if row["field"] == "price"][0]["values"]
    assert prices == ["$9,000", "$12K"]


def test_the_table_is_sized_from_its_contents_not_from_the_frame(tmp_path):
    """Laid out to fixed ratios it had a band of white between "PRICE"
    and the first figure, and bands of empty blue above and below every
    number. A table measured from the widest label and the widest figure
    in each column is as small as it can be and no smaller."""
    from PIL import Image

    import narrator_video as nv

    def extent(rows, names=("BMW", "AUDI", "M4")):
        out = nv._draw_compare_table(list(names), rows, (1080, 1920),
                                     tmp_path / f"t{len(rows)}{len(names)}.png")
        with Image.open(out) as frame:
            frame = frame.convert("RGBA")
            xs = [x for x in range(0, 1080, 2) for y in range(1300, 1700, 3)
                  if frame.getpixel((x, y))[3] > 100]
            ys = [y for y in range(1200, 1800, 2) for x in range(0, 1080, 5)
                  if frame.getpixel((x, y))[3] > 100]
        return max(xs), max(ys) - min(ys)

    short = [("price", "PRICE", ["$6K", "$12K", "$39K"])]
    tall = short + [("horsepower", "POWER", ["300 hp", "333 hp", "425 hp"]),
                    ("zero_to_sixty", "0-60", ["5.7s", "5.3s", "4.2s"])]
    narrow_w, short_h = extent(short)
    wide_w, tall_h = extent(tall)
    # Three rows are two rows taller than one: the height follows the
    # content, and the header is not counted again per row.
    added = tall_h - short_h
    assert added > 40, (short_h, tall_h)
    assert short_h > added / 2, (short_h, added)
    # Two cars take less room than three, rather than the table always
    # growing to whatever it is allowed.
    two_w, _ = extent(tall[:1], names=("BMW", "AUDI"))
    assert two_w < wide_w, (two_w, wide_w)
    # And none of them reaches the character's side of the frame.
    for measured in (narrow_w, wide_w, two_w):
        assert measured <= 1080 * nv.COMPARE_TABLE_MAX_WIDTH_RATIO, measured


def test_a_table_of_long_figures_shrinks_rather_than_spreading(tmp_path):
    """It may not cross the line where it starts drawing on the
    character, whatever it is asked to print."""
    from PIL import Image

    import narrator_video as nv

    out = nv._draw_compare_table(
        ["MERCEDES", "LAMBORGHINI", "ASTON"],
        [("engine", "ENGINE", ["6.2L supercharged V8", "6.5L V12", "5.2L twin-turbo V12"])],
        (1080, 1920), tmp_path / "long.png")
    with Image.open(out) as frame:
        frame = frame.convert("RGBA")
        xs = [x for x in range(0, 1080, 2) for y in range(1300, 1700, 3)
              if frame.getpixel((x, y))[3] > 100]
    assert max(xs) <= 1080 * nv.COMPARE_TABLE_MAX_WIDTH_RATIO, max(xs)


def test_the_narration_speed_is_only_a_raw_tts_setting():
    """NARRATION_ENGINE is gpt-audio, which has no speed control at all,
    so this number is ignored on the path every build actually takes.
    Written down because a reading of the voice wandering in pitch was
    blamed on it, and neither it nor the time-stretch touches the
    register: gpt-audio picks its own per call, 132 to 160 Hz."""
    import narrator_script

    assert narrator_script.NARRATION_ENGINE == "gpt-audio"
    source = __import__("inspect").getsource(narrator_script.synthesize_narration)
    assert "if NARRATION_ENGINE == \"gpt-audio\"" in source
    assert "speed=speed" in source or "speed=speed if speed" in source


# ------------------------------------------- pictures that follow the words

def test_a_partial_transcript_is_not_trusted():
    """The dangerous shape. The scene walk runs out of words part way
    through, every later scene inherits the previous one's span, and the
    pictures stop changing while the narration carries on: one build
    came back with 85 timings for a 158-word script and showed the
    pickup while it talked about the Lexus, the Porsche, and the
    pickup's own engine bay in turn."""
    script = " ".join(f"word{i}" for i in range(158))
    few = [{"word": f"word{i}", "start": i * 0.2, "end": i * 0.2 + 0.1} for i in range(40)]
    timeline, error = _aligned_timeline_for(script, [few, few])
    assert timeline == []
    assert "40 of 158" in error, error


def test_a_transcript_that_reaches_most_of_the_script_is_still_used():
    """A few missing words should not cost the video. The scene walk
    shares out whatever the transcript could not reach, so most of the
    pictures stay timed to the voice and only the tail is estimated."""
    script = " ".join(f"word{i}" for i in range(116))
    most = [{"word": f"word{i}", "start": i * 0.2, "end": i * 0.2 + 0.1} for i in range(87)]
    timeline, error = _aligned_timeline_for(script, [most, most])
    assert len(timeline) == 87 and error is None


def test_a_transcript_that_covers_the_script_is_used():
    script = " ".join(f"word{i}" for i in range(100))
    full = [{"word": f"word{i}", "start": i * 0.2, "end": i * 0.2 + 0.1} for i in range(100)]
    timeline, error = _aligned_timeline_for(script, [full])
    assert len(timeline) == 100 and error is None


def test_a_short_transcript_is_asked_for_again_before_being_given_up_on():
    """Transcription is not deterministic, and a second attempt is
    cheaper than a video whose pictures are wrong."""
    script = " ".join(f"word{i}" for i in range(100))
    short = [{"word": f"word{i}", "start": i * 0.2, "end": i * 0.2} for i in range(18)]
    full = [{"word": f"word{i}", "start": i * 0.2, "end": i * 0.2} for i in range(98)]
    timeline, error = _aligned_timeline_for(script, [short, full])
    assert len(timeline) == 98 and error is None


def _aligned_timeline_for(script, answers):
    calls = iter(answers)
    return compare._aligned_timeline("x.mp3", script, transcribe=lambda path: next(calls))


def test_without_timings_each_scene_gets_time_in_proportion_to_its_words():
    """A seven-word closing question does not take as long as a
    twenty-eight-word opening, and giving them the same slice puts every
    picture after the first one late."""
    import narrator_video

    scenes = [{"narration": "one two three four five six seven eight"},
              {"narration": "nine ten"},
              {"narration": "eleven twelve thirteen fourteen"}]
    spans = narrator_video._scene_time_boundaries(scenes, [], 14.0)
    assert len(spans) == 3
    assert spans[0][0] == 0.0
    assert abs(spans[-1][1] - 14.0) < 1e-6
    lengths = [end - start for start, end in spans]
    # Eight words, two words, four words: 8/14, 2/14, 4/14 of the time.
    assert abs(lengths[0] - 8.0) < 1e-6, lengths
    assert abs(lengths[1] - 2.0) < 1e-6, lengths
    assert abs(lengths[2] - 4.0) < 1e-6, lengths
    # And they run on from one another without gaps or overlaps.
    for earlier, later in zip(spans, spans[1:]):
        assert abs(earlier[1] - later[0]) < 1e-9


def test_a_transcript_that_stops_short_does_not_freeze_the_pictures():
    """Repeating the previous scene's span is what showed a pickup while
    the narration moved on to a Lexus and then a Porsche. The scenes the
    transcript could not reach share out what is left of the runtime."""
    import narrator_video

    scenes = [{"narration": "one two three"}, {"narration": "four five six"},
              {"narration": "seven eight"}, {"narration": "nine ten"}]
    # The transcript heard the first two scenes and then stopped.
    timeline = [{"word": w, "start": i * 1.0, "end": i * 1.0 + 0.8}
                for i, w in enumerate("one two three four five six".split())]
    spans = narrator_video._scene_time_boundaries(scenes, timeline, 20.0)
    assert len(spans) == 4
    starts = [start for start, _ in spans]
    assert starts == sorted(starts), spans
    # No two scenes share a window, and the last one reaches the end.
    for earlier, later in zip(spans, spans[1:]):
        assert later[0] > earlier[0], spans
    assert abs(spans[-1][1] - 20.0) < 0.01, spans


def test_a_comparison_says_what_it_spent():
    """The single-car build has printed its usage since the meter was
    written. A comparison recorded the same numbers and threw them away,
    so the only way to see where its tokens went was to read the month's
    invoice and subtract."""
    import inspect

    assert "openai_usage.print_summary()" in inspect.getsource(compare.build_compare)


def test_sorting_photos_into_slots_uses_the_cheap_model():
    """"Which of these is the engine bay" is a classification job, and
    it was being asked of the model that writes the scripts."""
    import inspect

    source = inspect.getsource(compare._ask_slots)
    assert "with_cheap_model" in source
    assert "with_text_model" not in source


def test_a_comparison_does_not_pay_to_ask_which_way_a_car_points(tmp_path, monkeypatch):
    """One vision call per exterior photo, and the only thing it answers
    is which way the car points, for the drag race and the doodles to
    orient a cutout. A comparison does neither: nine calls a build, all
    discarded."""
    import single_car_short

    asked = []
    monkeypatch.setattr(single_car_short, "_facing_direction_for_photo",
                        lambda path, entry: asked.append(path) or "left")
    monkeypatch.setattr(single_car_short, "_download_car_photo",
                        lambda url, dest, stem: _written(dest, stem))
    monkeypatch.setattr(single_car_short, "blur_box", lambda *a, **k: False)
    monkeypatch.setattr(single_car_short, "blur_license_plates", lambda *a, **k: None)
    monkeypatch.setattr(single_car_short, "remove_background", lambda path: path)

    entry = {"make": "BMW", "model": "", "start_year": None, "end_year": None}
    slots = {"front": "u1", "side": "u2", "interior": "u3"}
    single_car_short.gather_manual_media(slots, tmp_path / "car0", entry, need_facing=False)
    assert asked == [], asked

    single_car_short.gather_manual_media(slots, tmp_path / "car1", entry)
    assert len(asked) == 2, "the single-car build still asks for its exteriors"


def _written(dest, stem):
    from pathlib import Path as _Path

    path = _Path(dest) / f"{stem}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def test_every_column_heading_is_the_same_size(tmp_path):
    """Sized per column, "MAZDASPEED6" came out at half the size of
    "PORSCHE" and "BMW" beside it, which reads as a mistake rather than
    as a longer name."""
    from PIL import Image

    import narrator_video as nv

    out = nv._draw_compare_table(
        ["MAZDASPEED6", "PORSCHE", "BMW"],
        [("horsepower", "POWER", ["274 hp", "143 hp", "282 hp"])],
        (1080, 1920), tmp_path / "head.png")
    with Image.open(out) as frame:
        frame = frame.convert("RGBA")
        # The header band is the top of the table; measure the ink each
        # heading spans down the frame, which follows its type size.
        top = int(1920 * nv.SPEC_TABLE_TOP_RATIO)
        heights = []
        for left, right in ((0.14, 0.22), (0.23, 0.30), (0.31, 0.37)):
            rows = [y for y in range(top, top + 60)
                    for x in range(int(1080 * left), int(1080 * right), 2)
                    if frame.getpixel((x, y))[:3] == (255, 255, 255)
                    and frame.getpixel((x, y))[3] > 120]
            heights.append((max(rows) - min(rows)) if rows else 0)
    assert all(h > 0 for h in heights), heights
    assert max(heights) - min(heights) <= 3, heights
