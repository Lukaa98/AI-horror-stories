import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import video_gate  # noqa: E402


def _render(path, seconds, audio_seconds=None, size="360x640"):
    """A small file with a real video and audio stream.

    audio_seconds different from seconds is the whole point of several of
    these: the two failures that shipped were files whose picture and
    sound were different lengths.
    """
    audio_seconds = seconds if audio_seconds is None else audio_seconds
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=220:duration={audio_seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
         str(path)], check=True, capture_output=True)


def _build(tmp_path, seconds=55.0, audio_seconds=None, manifest=None, upload=None):
    directory = tmp_path / "build"
    directory.mkdir(parents=True, exist_ok=True)
    _render(directory / "single_car_short.mp4", seconds, audio_seconds)
    base_manifest = {"build_inputs": {}, "rule_violations": [], "duration_seconds": seconds}
    base_manifest.update(manifest or {})
    base_upload = {"video": "single_car_short.mp4", "title": "A Real Title 🔥",
                   "description": "Words about a car.", "thumbnail": "thumbnail.jpg"}
    base_upload.update(upload or {})
    (directory / "result.json").write_text(json.dumps(base_manifest), encoding="utf-8")
    (directory / "upload.json").write_text(json.dumps(base_upload), encoding="utf-8")
    return directory


def test_a_sound_build_is_published(tmp_path):
    problems, _ = video_gate.inspect(_build(tmp_path))
    assert problems == [], problems


def test_a_picture_shorter_than_its_sound_is_held(tmp_path):
    """The Super Snake: 55.3s of picture under 62.9s of sound. The image
    froze seven and a half seconds before the end and the narration played
    on over a still frame, and nobody noticed until it was public."""
    problems, _ = video_gate.inspect(_build(tmp_path, seconds=48.0, audio_seconds=55.5))
    assert any("apart" in p for p in problems), problems


def test_a_two_second_drift_is_held(tmp_path):
    """The Audi: 2.3s apart, which is small enough to look fine in a
    thumbnail and large enough that every word lands away from the mouth
    saying it."""
    problems, _ = video_gate.inspect(_build(tmp_path, seconds=52.4, audio_seconds=54.7))
    assert any("apart" in p for p in problems), problems


def test_a_frame_or_two_of_difference_is_not_held(tmp_path):
    """A correct render never lands exactly equal -- the two streams end on
    their own frame and sample boundaries. A gate that fired on that would
    hold every build there is."""
    problems, _ = video_gate.inspect(_build(tmp_path, seconds=55.0, audio_seconds=55.08))
    assert problems == [], problems


def test_a_silent_video_is_held(tmp_path):
    directory = tmp_path / "build"
    directory.mkdir()
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=360x640:rate=24:duration=40",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(directory / "single_car_short.mp4")],
        check=True, capture_output=True)
    (directory / "result.json").write_text(json.dumps({"build_inputs": {}}), encoding="utf-8")
    (directory / "upload.json").write_text(json.dumps(
        {"video": "single_car_short.mp4", "title": "T", "description": "D"}), encoding="utf-8")
    problems, _ = video_gate.inspect(directory)
    assert any("no audio stream" in p for p in problems), problems


def test_a_start_up_clip_that_was_asked_for_and_never_arrived_is_held(tmp_path):
    """The M2 CS went out with no engine sound at all. The whole appeal of
    that build was the noise and it had none, and the log said the clip was
    chosen."""
    directory = _build(tmp_path, manifest={
        "build_inputs": {"engine_clip": {"url": "https://example.com/v.m3u8", "start": 0, "end": 5}},
        "engine_clip": None,
    })
    problems, _ = video_gate.inspect(directory)
    assert any("start-up clip" in p for p in problems), problems


def test_a_clip_that_did_arrive_is_fine(tmp_path):
    directory = _build(tmp_path, manifest={
        "build_inputs": {"engine_clip": {"url": "https://example.com/v.m3u8"}},
        "engine_clip": {"url": "https://example.com/v.m3u8", "played_seconds": 5.65},
    })
    problems, _ = video_gate.inspect(directory)
    assert problems == [], problems


def test_captions_on_guessed_timing_are_held(tmp_path):
    """The Boxster shipped this way when the balance ran out mid-build. The
    dashboard itself said "worth rebuilding before you upload this one" --
    which is exactly the judgement nobody is around to make now."""
    directory = _build(tmp_path, manifest={"word_alignment_failed": "429 no credits"})
    problems, _ = video_gate.inspect(directory)
    assert any("never aligned" in p for p in problems), problems


def test_broken_house_rules_are_recorded_and_never_block(tmp_path):
    """Measured against the four most recent real builds before this was
    decided: every one of them ships with one to three rules still broken,
    the rhythm rule firing on four out of four -- including the Diablo and
    the M2 CS, which are videos worth having. A gate that held those would
    publish nothing at all, which is not strict, it is broken."""
    directory = _build(tmp_path, manifest={"rule_violations": [
        "every sentence is about the same length and it reads flat",
        "1 scene(s) are too short to see",
        "your narration never states the car's horsepower as a number",
    ]})
    problems, notes = video_gate.inspect(directory)
    assert problems == [], problems
    assert any("house rule" in note for note in notes), notes


@pytest.mark.parametrize("seconds", [12.0, 120.0])
def test_a_video_of_the_wrong_length_is_held(tmp_path, seconds):
    problems, _ = video_gate.inspect(_build(tmp_path, seconds=seconds))
    assert any("outside the" in p for p in problems), problems


def test_a_missing_title_or_description_is_held(tmp_path):
    problems, _ = video_gate.inspect(_build(tmp_path, upload={"title": "   "}))
    assert any("no title" in p for p in problems), problems
    problems, _ = video_gate.inspect(_build(tmp_path, upload={"description": ""}))
    assert any("no description" in p for p in problems), problems


def test_a_title_over_youtubes_limit_is_held(tmp_path):
    problems, _ = video_gate.inspect(_build(tmp_path, upload={"title": "x" * 101}))
    assert any("over YouTube's 100" in p for p in problems), problems


def test_narration_the_voice_never_reached_is_held(tmp_path):
    problems, _ = video_gate.inspect(_build(tmp_path, manifest={"narration_unspoken_chars": 140}))
    assert any("never spoken" in p for p in problems), problems


def test_a_build_that_did_not_finish_is_held(tmp_path):
    empty = tmp_path / "nothing"
    empty.mkdir()
    problems, _ = video_gate.inspect(empty)
    assert any("result.json" in p for p in problems), problems


def test_a_missing_video_file_is_held(tmp_path):
    directory = _build(tmp_path)
    (directory / "single_car_short.mp4").unlink()
    problems, _ = video_gate.inspect(directory)
    assert any("missing" in p for p in problems), problems


def test_a_missing_thumbnail_is_a_note_not_a_block(tmp_path):
    """YouTube picks a frame. That is worth knowing and not worth throwing
    away a finished video for."""
    problems, notes = video_gate.inspect(_build(tmp_path, upload={"thumbnail": None}))
    assert problems == [], problems
    assert any("thumbnail" in note for note in notes), notes


def test_the_command_line_exits_non_zero_only_when_it_holds(tmp_path):
    good = _build(tmp_path)
    done = subprocess.run([sys.executable, str(ROOT / "cars" / "automation" / "video_gate.py"),
                           str(good), "--json"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout
    assert json.loads(done.stdout)["ok"] is True

    bad = _build(tmp_path / "other", seconds=48.0, audio_seconds=55.5)
    done = subprocess.run([sys.executable, str(ROOT / "cars" / "automation" / "video_gate.py"),
                           str(bad), "--json"], capture_output=True, text=True)
    assert done.returncode == 1, done.stdout
    assert json.loads(done.stdout)["ok"] is False
