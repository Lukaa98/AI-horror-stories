"""Decide whether a finished build is fit to publish, without a person.

Every check here is a failure this channel has actually shipped. Nothing is
hypothetical and nothing is a matter of taste:

  - The Super Snake went out with 55.3s of picture under 62.9s of sound:
    the image froze seven and a half seconds before the end and the
    narration played on over a still frame.
  - The Audi went out 2.3s out of step, its engine clip on the soundtrack
    and nowhere in the picture, so every word landed away from the mouth
    saying it.
  - The M2 CS went out with no engine sound at all, because the clip was
    asked for and silently dropped.
  - The Boxster went out with its captions on estimated timing, because
    the alignment call died on an empty balance.

All four were obvious from the finished file in under a second, and all
four were only noticed after they were public. With a person pressing
upload that was a bad day; unattended it is the normal case, because
nobody is going to watch sixty seconds of every build before it goes out.

So this reads the file and the manifest and answers one question: ship, or
do not ship. It is deliberately strict about the picture and the sound --
those are the defects viewers see immediately -- and deliberately quiet
about taste, which is not something a gate can judge.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path


# How far the picture and the sound may disagree about their own length.
# A correct render lands inside two frames; every real failure was seconds.
SYNC_TOLERANCE = 0.5

# What a Short is allowed to be. Not a style preference -- outside this
# something has gone wrong upstream, because every style the pipeline can
# be asked for targets 35 to 63 seconds and normalises to its own window.
MIN_SECONDS = 25.0
MAX_SECONDS = 90.0

# Below this a file is not a video anybody rendered.
MIN_BYTES = 200_000


def _streams(path):
    """Per-stream duration for a media file, as {"video": s, "audio": s}."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True)
    found = {}
    for stream in json.loads(probe.stdout).get("streams", []):
        kind = stream.get("codec_type")
        try:
            found[kind] = float(stream.get("duration"))
        except (TypeError, ValueError):
            continue
    return found


def inspect(build_dir):
    """Every reason this build should not be published, in plain words.

    Returns (problems, notes). A problem blocks the upload; a note is worth
    recording but is not worth withholding a finished video over.
    """
    build_dir = Path(build_dir)
    problems, notes = [], []

    manifest_path = build_dir / "result.json"
    if not manifest_path.exists():
        return ["there is no result.json, so the build did not finish"], notes
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return [f"result.json cannot be read ({error})"], notes

    upload_path = build_dir / "upload.json"
    if not upload_path.exists():
        return ["there is no upload.json, so there is nothing to publish with"], notes
    try:
        upload = json.loads(upload_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return [f"upload.json cannot be read ({error})"], notes

    video_name = upload.get("video") or "single_car_short.mp4"
    video_path = build_dir / video_name
    if not video_path.exists():
        return [f"{video_name} is missing"], notes
    size = video_path.stat().st_size
    if size < MIN_BYTES:
        problems.append(f"{video_name} is only {size} bytes, which is not a rendered video")

    # The picture and the sound. This is the check that would have caught
    # two of the four, and it is the one that matters most: a viewer sees a
    # frozen frame or a voice out of step within a second.
    try:
        streams = _streams(video_path)
    except Exception as error:  # noqa: BLE001 - an unreadable file is a failure
        return [f"{video_name} could not be probed ({error})"], notes
    picture, sound = streams.get("video"), streams.get("audio")
    if picture is None:
        problems.append("the file has no video stream")
    if sound is None:
        problems.append("the file has no audio stream, so it would publish silent")
    if picture is not None and sound is not None:
        gap = abs(picture - sound)
        if gap > SYNC_TOLERANCE:
            problems.append(
                f"the picture is {picture:.1f}s against {sound:.1f}s of sound, {gap:.1f}s apart "
                "-- the narration will not line up with what is on screen")
    longest = max([v for v in (picture, sound) if v is not None], default=0.0)
    if longest and not MIN_SECONDS <= longest <= MAX_SECONDS:
        problems.append(f"the video is {longest:.1f}s, outside the {MIN_SECONDS:.0f}-"
                        f"{MAX_SECONDS:.0f}s a Short should be")

    # An engine clip that was asked for and did not arrive. The M2 CS went
    # out like this: the whole appeal of that build was the sound, and it
    # had none.
    asked = (manifest.get("build_inputs") or {}).get("engine_clip")
    played = (manifest.get("engine_clip") or {}).get("played_seconds") or 0
    if asked and not played:
        problems.append("a start-up clip was chosen but none of it is in the video")

    # The script's own house rules, recorded and never blocking.
    #
    # Measured before deciding, against the four most recent builds: all
    # four ship with one to three rules still broken, including the Diablo
    # and the M2 CS, which are videos worth having. The rhythm rule ("every
    # sentence is about the same length") fired on four out of four. A gate
    # that held those would publish nothing at all, which is not a strict
    # gate, it is a broken one.
    #
    # So these are notes. They are a signal about where the writing is
    # weak -- worth reading across a month of builds, which is what
    # fleet_check.py is for -- and not a reason to withhold a finished
    # video. What blocks is above: the defects a viewer sees in the first
    # second, which no build should ever have.
    violations = manifest.get("rule_violations") or []
    if violations:
        notes.append(f"the script still breaks {len(violations)} house rule(s): "
                     + "; ".join(str(v) for v in violations[:3]))

    # Captions and photo changes on guessed timing rather than the voice.
    # The Boxster shipped this way when the balance ran out mid-build.
    if manifest.get("word_alignment_failed"):
        problems.append("the voice was never aligned, so the captions and the photo changes "
                        "are estimates rather than timed to the words")

    # Narration the voice never reached.
    unspoken = manifest.get("narration_unspoken_chars")
    if unspoken:
        problems.append(f"{unspoken} characters of the script were never spoken")

    title = (upload.get("title") or "").strip()
    if not title:
        problems.append("there is no title")
    elif len(title) > 100:
        problems.append(f"the title is {len(title)} characters, over YouTube's 100")
    if not (upload.get("description") or "").strip():
        problems.append("there is no description")

    # Worth saying, not worth blocking a finished video for.
    if not upload.get("thumbnail"):
        notes.append("no thumbnail was drawn; YouTube will pick a frame")
    if manifest.get("repair_log"):
        notes.append(f"{len(manifest['repair_log'])} script repair(s) were applied")
    return problems, notes


def main():
    parser = argparse.ArgumentParser(
        description="Decide whether a finished build is fit to publish.")
    parser.add_argument("build_dir")
    parser.add_argument("--json", action="store_true",
                        help="Print the verdict as JSON instead of prose.")
    args = parser.parse_args()

    problems, notes = inspect(args.build_dir)
    if args.json:
        print(json.dumps({"ok": not problems, "problems": problems, "notes": notes}, indent=2))
    else:
        for note in notes:
            print(f"[gate] note: {note}")
        if problems:
            print(f"[gate] HOLDING this build. {len(problems)} problem(s):")
            for problem in problems:
                print(f"[gate]   - {problem}")
        else:
            print("[gate] This build is fit to publish.")
    # Non-zero stops the upload step without failing the whole run, so the
    # build is still committed and can be looked at.
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
