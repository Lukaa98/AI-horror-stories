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


def test_a_comparison_uses_the_whole_cycle_too():
    """He was held to the right while the table was nearly half the
    frame wide, because the centre framings put him behind it. The table
    is measured from its contents now and stops short of the furthest
    left he reaches, so he has those shots back."""
    plan = motion.build_motion_plan(_manifest(SCENES, compare=True), 48.0, BOUNDARIES)
    layouts = [shot["layout"] for shot in plan["shots"]]
    assert layouts, plan
    assert any("center" in layout for layout in layouts), layouts


def test_a_single_car_video_still_uses_the_whole_frame():
    """Its table is a third of the width and he never reached it, so
    nothing about that video changes."""
    plan = motion.build_motion_plan(_manifest(SCENES), 48.0, BOUNDARIES)
    layouts = [shot["layout"] for shot in plan["shots"]]
    assert any("center" in layout for layout in layouts), layouts


def test_the_table_stops_short_of_where_the_character_reaches():
    """The number that lets him move again. 0.389 is the furthest left
    he was measured reaching, on a gesture during a centre shot."""
    import narrator_video

    assert narrator_video.COMPARE_TABLE_MAX_WIDTH_RATIO < 0.389
