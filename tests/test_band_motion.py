"""The named car lifts out of the row while it is being named.

Three cars stacked in one frame and a sentence naming all three is a
picture the viewer has to match to the words by guessing.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import narrator_video as nv  # noqa: E402


def _timeline(pairs):
    return [{"word": word, "start": start, "end": start + 0.3} for word, start in pairs]


MANIFEST = {"compare_specs": {"cars": ["MERCEDES", "BMW", "AUDI"]}}
SCENES = [{"focus": None}, {"focus": 1}, {"focus": None}]
BOUNDARIES = [(0.0, 6.0), (6.0, 12.0), (12.0, 18.0)]


def test_each_car_is_cued_when_its_name_is_spoken():
    timeline = _timeline([("Mercedes", 0.5), ("SLK320", 1.0), ("BMW", 2.0), ("Audi", 3.5)])
    motion = nv._band_motion(MANIFEST, SCENES, BOUNDARIES, timeline)
    assert set(motion) == {0}
    assert motion[0]["bands"] == 3
    # Relative to the start of the scene, because the clip's clock does.
    assert motion[0]["cues"] == {0: 0.5, 1: 2.0, 2: 3.5}


def test_a_car_alone_on_screen_is_not_pointed_at():
    """Scene 2 is the BMW filling the frame. Nothing to disambiguate."""
    timeline = _timeline([("BMW", 7.0)])
    assert nv._band_motion(MANIFEST, SCENES, BOUNDARIES, timeline) == {}


def test_only_the_first_mention_in_a_beat_counts():
    """A lift per mention reads as a twitch rather than as an answer."""
    timeline = _timeline([("Audi", 1.0), ("Audi", 4.0)])
    assert nv._band_motion(MANIFEST, SCENES, BOUNDARIES, timeline)[0]["cues"] == {2: 1.0}


def test_a_name_never_spoken_in_a_beat_does_not_move():
    timeline = _timeline([("Mercedes", 1.0)])
    assert nv._band_motion(MANIFEST, SCENES, BOUNDARIES, timeline)[0]["cues"] == {0: 1.0}


def test_a_single_car_build_has_no_band_motion():
    timeline = _timeline([("Porsche", 1.0)])
    assert nv._band_motion({"compare_specs": {"cars": ["PORSCHE"]}},
                           SCENES, BOUNDARIES, timeline) == {}
    assert nv._band_motion({}, SCENES, BOUNDARIES, timeline) == {}


def test_without_a_transcript_nothing_moves():
    """Alignment fails sometimes, and guessed timing would lift the wrong
    car, which is worse than lifting none."""
    assert nv._band_motion(MANIFEST, SCENES, BOUNDARIES, []) == {}


def test_the_lift_rises_and_settles():
    height = 300
    assert nv._lift_at(0.9, 1.0, height) == 0.0, "it moves before it is named"
    peak = nv._lift_at(1.0 + nv.BAND_LIFT_SECONDS / 2, 1.0, height)
    assert peak > 0
    assert nv._lift_at(1.0, 1.0, height) < 1e-9
    settled = nv._lift_at(1.0 + nv.BAND_LIFT_SECONDS, 1.0, height)
    assert settled < 1e-9, "it does not come back down"
    assert nv._lift_at(5.0, 1.0, height) == 0.0
    assert nv._lift_at(2.0, None, height) == 0.0


def test_the_lift_is_visible_but_not_a_fault():
    """Enough to catch the eye on a phone, not enough to look broken."""
    height = 290
    peak = nv._lift_at(nv.BAND_LIFT_SECONDS / 2, 0.0, height)
    assert 12 <= peak <= height * 0.15, peak
