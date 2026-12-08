"""Where the character stands, given what else is on the frame."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import narrator_motion as motion  # noqa: E402


def _manifest(scenes, compare=False):
    out = {"scenes": scenes}
    if compare:
        out["compare_specs"] = {"cars": ["HONDA", "FORD", "BMW"],
                                "rows": [{"field": "horsepower", "title": "Power",
                                          "values": ["306 hp", "450 hp", "425 hp"]}]}
    return out


SCENES = [{"media_type": "exterior", "headline": "A"},
          {"media_type": "interior", "headline": "B"},
          {"media_type": "exterior", "headline": "C"},
          {"media_type": "exterior", "headline": "D"},
          {"media_type": "exterior", "headline": "E"},
          {"media_type": "exterior", "headline": ""}]
BOUNDARIES = [(i * 8.0, i * 8.0 + 8.0) for i in range(6)]


def test_a_comparison_keeps_the_character_clear_of_its_table():
    """The table is nearly half the frame wide, where a single car's is a
    third, so the framings that stand him in the middle put him behind
    it. It covered his head."""
    plan = motion.build_motion_plan(_manifest(SCENES, compare=True), 48.0, BOUNDARIES)
    layouts = [shot["layout"] for shot in plan["shots"]]
    assert layouts, plan
    assert not any("center" in layout for layout in layouts), layouts


def test_a_single_car_video_still_uses_the_whole_frame():
    """Its table is a third of the width and he never reached it, so
    nothing about that video changes."""
    plan = motion.build_motion_plan(_manifest(SCENES), 48.0, BOUNDARIES)
    layouts = [shot["layout"] for shot in plan["shots"]]
    assert any("center" in layout for layout in layouts), layouts


def test_the_closing_shot_obeys_it_too():
    """The last scene has an override of its own that asks for centre."""
    scenes = SCENES[:1] + [{"media_type": "exterior", "headline": ""}]
    plan = motion.build_motion_plan(_manifest(scenes, compare=True), 16.0,
                                    [(0.0, 8.0), (8.0, 16.0)])
    assert not any("center" in shot["layout"] for shot in plan["shots"]), plan["shots"]
