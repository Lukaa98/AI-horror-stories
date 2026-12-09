"""A take that changes key mid-sentence is heard as a fault.

The model's register is its own and a take that is merely low is fine;
shifting it afterwards was tried before and sounded processed. This is
about a step: one sentence starting in a different part of the voice
from the last.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import narrator_script as ns  # noqa: E402


def test_a_steady_take_has_a_small_step():
    assert ns.pitch_step([145, 150, 147, 152, 146]) == 6


def test_the_step_is_the_biggest_jump_not_the_whole_range():
    """Every take wanders. Across four shipped builds the range was 42
    to 64 Hz and nobody minded most of them; what is heard is the jump
    between one sentence and the next."""
    gentle_drift = [120, 130, 140, 150, 160, 170]
    assert gentle_drift[-1] - gentle_drift[0] == 50
    assert ns.pitch_step(gentle_drift) == 10
    assert ns.pitch_step([145, 186, 147]) == 41


def test_a_silence_is_not_a_change_of_register():
    """An unvoiced window measures as nothing, and treating that as a
    jump would retake every take with a pause in it."""
    assert ns.pitch_step([145, None, 150]) == 5


def test_a_take_too_quiet_to_measure_gives_no_answer():
    assert ns.pitch_step([]) is None
    assert ns.pitch_step([145]) is None
    assert ns.pitch_step([None, None]) is None


def test_a_lurching_take_is_recorded_again_and_the_steadier_one_ships(tmp_path, monkeypatch):
    profiles = {"one": [140, 190, 140], "two": [145, 150, 148]}
    recorded = []

    def fake_record(text, path):
        name = "one" if not recorded else "two"
        recorded.append(name)
        Path(path).write_bytes(name.encode())

    monkeypatch.setattr(ns, "pitch_profile",
                        lambda path, **kw: profiles[Path(path).read_bytes().decode()])
    monkeypatch.setattr(ns, "measure_pitch", lambda path: path)
    out = tmp_path / "narration.mp3"
    ns._synthesize_with_audio_model("script", out, record=fake_record)
    assert recorded == ["one", "two"], recorded
    assert out.read_bytes() == b"two", "the lurching take shipped"
    # And the spare takes are not left behind in the build.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["narration.mp3"]


def test_a_steady_take_is_not_recorded_twice(tmp_path, monkeypatch):
    """A steady take costs nothing extra."""
    recorded = []

    def fake_record(text, path):
        recorded.append(path)
        Path(path).write_bytes(b"take")

    monkeypatch.setattr(ns, "pitch_profile", lambda path, **kw: [145, 150, 148])
    monkeypatch.setattr(ns, "measure_pitch", lambda path: path)
    ns._synthesize_with_audio_model("script", tmp_path / "narration.mp3", record=fake_record)
    assert len(recorded) == 1, recorded


def test_a_take_that_cannot_be_measured_still_ships(tmp_path, monkeypatch):
    """A build is worth more than a measurement."""
    monkeypatch.setattr(ns, "pitch_profile", lambda path, **kw: [None, None])
    monkeypatch.setattr(ns, "measure_pitch", lambda path: path)
    out = tmp_path / "narration.mp3"
    ns._synthesize_with_audio_model(
        "script", out, record=lambda text, path: Path(path).write_bytes(b"only"))
    assert out.read_bytes() == b"only"


def test_the_delivery_asks_for_one_register():
    assert "Hold one register" in ns.AUDIO_DELIVERY
