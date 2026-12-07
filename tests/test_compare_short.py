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
           headline="A REAL CLAIM"):
    return {"media_type": media_type, "headline": headline, "narration": narration,
            "photo_label": None, "stat_label": None, "stat_value": None,
            "stat_label_2": None, "stat_value_2": None, "rival_make": None,
            "rival_model": None, "main_horsepower": None, "rival_horsepower": None,
            "main_quarter_mile_seconds": None, "rival_quarter_mile_seconds": None}


def _package(cars, words=None):
    """A comparison that breaks none of the rules."""
    low, high = compare.COMPARE_STYLES[len(cars)]["words"]
    target = words if words is not None else (low + high) // 2
    names = " and ".join(car["label"] for car in cars)
    scenes = [
        _scene("exterior", f"Here are {names}, and what is at stake between them."),
        _scene("engine", "The engines are the first real difference between these."),
        _scene("interior", "Inside, the three of them make very different arguments."),
        _scene("exterior", "On the road the gap narrows more than the numbers say."),
        _scene("exterior", "So which one would you actually put on your driveway?"),
    ]
    spoken = sum(len(s["narration"].split()) for s in scenes)
    if spoken < target:
        scenes[1]["narration"] += " filler" * (target - spoken)
    package = {"theme": "three German saloons", "youtube_title": "THREE GERMAN SALOONS",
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
    assert "on screen together" in prompt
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

    def fake_gather(photo_urls, images_dir, entry, plate_boxes=None):
        seen.append(Path(images_dir))
        return [{"path": "manual/front.jpg", "type": "exterior", "category": "front",
                 "facing_direction": "left"}]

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
