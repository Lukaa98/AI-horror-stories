"""Render stage for the talking-narrator format: car media up top, the
narrator character talking underneath, captions in between -- driven by
the manifest.json that narrator_script.py produces (script text, narration
audio, and an audio-loudness mouth timeline).

V21 is captured frame by frame from the live SVG rig, preserving continuous
arm/wrist motion and smooth placements while mouth and eyes follow independent
tracks. Legacy sprite sets remain available with NARRATOR_RENDERER=sprites.
"""
import argparse
import json
import math
import os
import subprocess
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps
from moviepy.editor import (
    AudioFileClip, ColorClip, CompositeAudioClip, CompositeVideoClip, ImageClip,
    VideoClip, VideoFileClip, concatenate_videoclips,
)
import moviepy.audio.fx.all as afx
import moviepy.video.fx.all as vfx

from generate_sample import ROOT, CANVAS, _font, _wrap
from narrator_motion import build_motion_plan, render_live_narrator
from photo_story import collage_metrics, photo_story_timeline
from photo_story_video import build_photo_tracks

# Lets a build opt into a different sprite set (e.g. the AI-illustrated
# character in narrator/sprites-v3) without touching the default pipeline --
# unset, this is exactly the previous hard-coded path.
SPRITES_DIR = Path(os.environ["NARRATOR_SPRITES_DIR"]) if os.environ.get("NARRATOR_SPRITES_DIR") else ROOT / "narrator" / "sprites"
SFX_DIR = ROOT / "narrator" / "sfx"
# A soft whoosh that plays the instant a new car photo slides in -- swapped
# in from a supplied sample (replacing an earlier synthesized "chime" that
# read as an alerting/notification pitch rather than a photo transition).
# Volume is kept below the narration track so it reads as a texture, not a
# competing sound.
# .wav, not .mp3 -- an MP3-encoded sfx has a well-known ~50-100ms silent
# lead-in baked in by the LAME encoder (its "encoder delay"), which reads
# as the sound starting perceptibly late relative to the visual it's
# supposed to be synced to. WAV has no such padding.
PHOTO_POP_SFX = "photo_pop.wav"
PHOTO_POP_VOLUME = 0.34  # 15% quieter, on request
# A short slice of a keyboard-typing bed, played once per headline (not
# once per character -- looping/retriggering a full hit per character was
# the earlier "typing is too loud" complaint) under the typing animation,
# trimmed to however long that headline actually takes to type out.
TYPING_SFX = "typing.wav"
TYPING_VOLUME = 0.36  # 20% louder, on request

# A rock/metal instrumental bed under the whole video, kept low enough to sit
# behind the narration rather than compete with it. The asset itself is the
# raw trimmed source (no volume or fades baked in) so the render can loop and
# fade it to match whatever the actual narration duration turns out to be.
MUSIC_PATH = ROOT / "narrator" / "music" / "bg_rock.mp3"
MUSIC_VOLUME = 0.03  # was 0.09 -- too loud, dropped to 1/3
# Applied to the finished mix, on request -- narration, music and effects
# all come down together so the balance between them is unchanged.
MASTER_VOLUME = 0.85
MUSIC_FADE_SECONDS = 1.5


def _background_music_clip(duration):
    """The music bed, looped/trimmed to `duration` with fade in/out -- or
    None if the asset isn't present (missing music should never break a
    render, same reasoning as _sfx_clip)."""
    if not MUSIC_PATH.exists():
        return None
    clip = AudioFileClip(str(MUSIC_PATH))
    if clip.duration < duration:
        clip = afx.audio_loop(clip, duration=duration)
    else:
        clip = clip.subclip(0, duration)
    fade = min(MUSIC_FADE_SECONDS, duration / 2)
    clip = clip.volumex(MUSIC_VOLUME).fx(afx.audio_fadein, fade).fx(afx.audio_fadeout, fade)
    return clip


# Two small side-profile cutouts drag-racing left-to-right in their own
# lane, positioned above the media/headline stack -- never overlapping the
# narrator -- side-profile photos read as "racing" moving horizontally,
# not vertically, since that's the angle they're actually photographed at.
# Winner is whichever car has the shorter (verified) quarter-mile time when
# available, falling back to more horsepower otherwise -- a deliberately
# simplified stand-in for a real drag race, not a physics simulation.
RACE_CAR_WIDTH_RATIO = 0.14
RACE_LANE_INSET_RATIO = 0.02
RACE_LANE_GAP_RATIO = 0.065
# A pause at the finish line once the winner arrives, so there's actually
# time to show the checkered flag / winner badge instead of the race
# finishing in the same instant the scene ends.
RACE_CELEBRATION_SECONDS = 0.9
# A drag-strip "Christmas tree" -- red/yellow/green lights at the start
# line, one second apart, before the cars actually move -- instead of a
# generic countdown at the start of the whole video (which had nothing to
# do with the race it was supposedly leading into).
RACE_COUNTDOWN_STEP_SECONDS = 1.0
RACE_COUNTDOWN_STEPS = 3
RACE_MIN_SECONDS_FOR_COUNTDOWN = 4.5
COUNTDOWN_SFX = "countdown_beep.wav"
COUNTDOWN_GO_SFX = "countdown_go.wav"
COUNTDOWN_SFX_VOLUME = 0.5
# The race gets a fixed runway that can run *past* the comparison scene's
# own natural end, straight over whatever comes next -- narration keeps
# moving on to the next topic instead of the video going silent so the
# race can have its own dedicated block of time (that silence was the
# actual complaint: it made the video noticeably longer than the ~1
# minute target for no narration benefit). The race is a purely visual
# overlay -- it doesn't need narration to pause for it.
RACE_WINDOW_SECONDS = 10.0
# Below this a race is too short to read, so it is allowed to run past its own
# chapter (and make the next one reserve the lane); above it, the race is
# trimmed to its chapter instead so no neighbour shrinks its photos.
RACE_MIN_LANE_SECONDS = 4.5
# The slower car's real arrival time, capped to fit inside RACE_WINDOW_SECONDS
# alongside the countdown and celebration -- an honest two-second real gap
# is dramatic, but two real 16-17s quarter-miles can't run verbatim inside
# a fixed window. Both times are scaled down together (their ratio
# preserved) only when the slower one would otherwise run past this.
RACE_MAX_SLOWER_SECONDS = RACE_WINDOW_SECONDS - RACE_COUNTDOWN_STEPS * RACE_COUNTDOWN_STEP_SECONDS - RACE_CELEBRATION_SECONDS
# No verified quarter-mile time for either car -- horsepower alone can't
# honestly produce a *time*, so this is a modest fixed race (the faster-hp
# car arrives first by a fixed head start) rather than pretending a
# 1/hp ratio means something in seconds.
RACE_FALLBACK_SECONDS = 6.0
RACE_FALLBACK_GAP_SECONDS = 1.0


def _race_arrival_times(main_hp, rival_hp, main_quarter_mile, rival_quarter_mile):
    """Real seconds for each car to reach the finish line, scaled/capped so
    the animation always reads as a fair, honest reflection of the actual
    gap between the two cars -- never an arbitrary always-the-same-length
    race."""
    if main_quarter_mile and rival_quarter_mile and main_quarter_mile > 0 and rival_quarter_mile > 0:
        main_time, rival_time = main_quarter_mile, rival_quarter_mile
        slower = max(main_time, rival_time)
        scale = min(1.0, RACE_MAX_SLOWER_SECONDS / slower) if slower > 0 else 1.0
        return main_time * scale, rival_time * scale
    if main_hp and rival_hp and main_hp != rival_hp:
        if main_hp > rival_hp:
            return RACE_FALLBACK_SECONDS - RACE_FALLBACK_GAP_SECONDS, RACE_FALLBACK_SECONDS
        return RACE_FALLBACK_SECONDS, RACE_FALLBACK_SECONDS - RACE_FALLBACK_GAP_SECONDS
    return RACE_FALLBACK_SECONDS, RACE_FALLBACK_SECONDS


# A thin growing bar along the very top edge -- a subtle, near-zero-cost
# retention cue so viewers can subconsciously track how much is left.
PROGRESS_BAR_HEIGHT_PX = 6
# White fill against the unfilled black track -- flat black on black would
# make the whole bar invisible against its own background.
PROGRESS_BAR_COLOR = (255, 255, 255)
# The top of the frame is a stack of three bands, top to bottom: a headline
# band, the car media itself, then a caption band -- in that order so
# neither piece of text sits on top of the picture the way it used to when
# both were just absolutely positioned over the whole top region. Together
# they're kept smaller than a near-half split so the narrator reads as the
# focal point instead of the media dominating the frame.
# Raised from 0.50 after runs #170/#171: the headline/photo/caption stack
# ended at 0.50 and the narrator's head starts at 0.65, which left a quarter
# of the frame as bare white with a single stat line floating in it. Pushing
# the stack down to 0.585 gives the photo band ~26% more height -- which is
# what lets a close-up be shown whole instead of cropped -- and still leaves
# room for the stat line above the character.
TOP_STACK_RATIO = 0.61
HEADLINE_ZONE_RATIO = 0.095
CAPTION_ZONE_RATIO = 0.05
NARRATOR_X_OFFSET_RATIO = 0.14
# Capped under the full available bottom-half height so the character
# always leaves a real gap above its own head -- see _narrator_track.
NARRATOR_MAX_HEIGHT_RATIO = 0.84
# Per-scene shot placement. One fixed size in one fixed spot reads as a
# cutout pasted over the corner for the whole video; cutting between a wide
# establishing shot and closer ones gives the character somewhere to be.
#   height -- multiplier on the fitted narrator height (>1 is closer than
#             the bottom band, so the figure runs past the frame)
#   x      -- horizontal offset from centered, as a fraction of frame width
#             (positive right, negative left). The close shots are pushed
#             far enough that the outside shoulder actually runs off that
#             side of the frame -- a figure merely left *of centre* still
#             reads as "standing in the middle", not as standing in the
#             corner, which is what the reference shorts actually do.
#   bleed  -- fraction of the scaled height falling below the bottom edge,
#             so a close shot is cropped by the frame the way a camera
#             would crop it, rather than by cutting the sprite down to a
#             bust and losing the arms that the gestures live in
_SHOT_FRAMINGS = {
    # height 1.0 is the fitted size _narrator_track already produced (which
    # has NARRATOR_MAX_HEIGHT_RATIO baked in), so "wide" reproduces the
    # previous fixed framing exactly.
    "wide": {"name": "wide", "height": 1.00, "x": NARRATOR_X_OFFSET_RATIO, "bleed": 0.00},
    "close_right": {"name": "close_right", "height": 2.30, "x": 0.38, "bleed": 0.60},
    # bleed chosen so this shot's head sits no higher than the wide shot's
    # -- the stat table is pinned above the highest head across all shots,
    # so a taller mid shot with less bleed would quietly shrink the table
    # for the whole video.
    "mid_left": {"name": "mid_left", "height": 1.35, "x": -0.30, "bleed": 0.28},
    "close_left": {"name": "close_left", "height": 2.10, "x": -0.38, "bleed": 0.55},
}
# Two framings that keep the hands, then one that does not. Measured on the
# sprites, the arms occupy 40-70% of the character's height, so a shot
# showing the top (1 - bleed) of the body keeps them only above ~0.70:
# wide (1.00) and mid_left (0.72) do, close_right (0.40) and close_left
# (0.45) cut them off. The old four-shot cycle alternated one of each, so
# half the video ran with the gestures cropped away -- the character was
# pointing at a photo with its arms below the frame. Same shots, same
# movement, just a 2:1 rhythm instead of 1:1, which puts the zoom at a
# third of the runtime and alternates left/right in between.
NARRATOR_SHOT_CYCLE = ("wide", "mid_left", "close_right", "wide", "mid_left", "close_left")
NARRATOR_SHOTS = [_SHOT_FRAMINGS[name] for name in NARRATOR_SHOT_CYCLE]
# Deduplicated, for callers that need every distinct framing once (sprite
# pre-scaling) rather than the cycle's running order.
NARRATOR_SHOT_FRAMINGS = list(_SHOT_FRAMINGS.values())
# Margin on every edge of the media's own band -- the picture is inset
# instead of stretched edge-to-edge, so it reads as a framed photo rather
# than a banner. Trimmed further each time the picture needed to read
# bigger (0.125 -> 0.05 -> 0.02 -> 0.015). Growing TOP_STACK_RATIO (0.45
# -> 0.50) matters more for the reported "white space above/below the
# car" than shrinking this further does -- a wider-than-tall media box
# (>1.9:1) was letterboxing typical car photo aspect ratios (~1.5-1.78:1)
# top/bottom; a taller box brings the box's own aspect ratio closer to
# the photos' so _fit_content's scale is less likely to be height-limited
# with width left over.
MEDIA_INSET_RATIO = 0.008
CAPTION_CHUNK_WORDS = 1
# How long each revealed character of a headline stays on screen before the
# next one appears -- a typewriter reveal instead of the whole headline
# popping in at once. "Fairly quick": the full headline is typically fully
# typed out in well under a second.
# Slowed down further on request ("make typing sounds like 1 second
# longer") -- a typical headline now takes close to a full second to type
# out, closer to the typing.wav bed's own natural length (~1.3s) instead of
# getting trimmed down to a fraction of it.
TYPING_CHAR_SECONDS = 0.1

# Four poses, cycled once per sentence: steady/jolt are the small "redraw
# flicker" (line weight + a tiny arm/brow twitch, no lean); lean_left/
# lean_right are a bigger, deliberate weight-shift -- one arm swaps to a
# bent-elbow variant, that side's leg rotates outward, and the body tilts
# a few degrees toward that side (see export-sprites.js POSES). Sentence
# boundaries come from the real per-word timeline's own pause gaps rather
# than word-counting a sentence split against the script text, since
# Whisper's tokenization doesn't line up with a naive `sentence.split()`
# (e.g. "3.7-liter" comes back as three separate word entries) -- a pause
# of at least SENTENCE_PAUSE_THRESHOLD_SECONDS between two words' audio is
# a much more reliable signal of "the narrator just finished a sentence."
POSE_CYCLE = ["steady", "jolt", "lean_left", "lean_right"]
SENTENCE_PAUSE_THRESHOLD_SECONDS = 0.4
POSE_TRANSITION_SECONDS = 0.18
# A plain opacity crossfade between two differently-posed sprites (e.g. arm
# hanging straight vs. bent at the elbow) reads as a double exposure of two
# still pictures rather than the arm actually moving, since the crossfade
# only blends pixels -- it never moves anything. Layering a small scale +
# horizontal shift on top of that blend (see _apply_pose_transition_motion)
# gives the eye an actual motion cue -- a quick "wind-up" leaning toward the
# next stance as a pose hands off, and a "settle" into place as the next one
# takes over -- so the transition reads as the character shifting weight
# instead of one picture dissolving into another.
POSE_TRANSITION_LEAN_PX = 10
POSE_TRANSITION_POP_SCALE = 0.04
POSE_TRANSITION_WINDUP_SCALE = 0.03
POSE_LEAN_DIRECTION = {"steady": 0, "jolt": 0, "lean_left": -1, "lean_right": 1}
# The real fix for "it doesn't move, it just appears in the new pose": the
# v4 sprite set also ships a short flipbook of in-between frames per
# ordered pose pair (see export-sprites-v4.js), captured off the rig's own
# spring solver mid-flight. Where one is available the arm is genuinely
# drawn travelling, and the crossfade above degrades to a seam-hider for
# the few percent of travel the last in-between frame hasn't resolved yet.
# The in-between frames are captured closed-mouth, so they're only used
# while the mouth timeline is actually closed -- which is where pose
# changes land anyway, since _pose_intervals cuts them on speech pauses.
# Below this much usable silence the flipbook would be too rushed to read
# as motion and the plain crossfade is kept instead.
POSE_TWEEN_MIN_SECONDS = 0.12
POSE_TRANSITION_SEAM_SECONDS = 0.06
# Fallback cadence only used when there's no real word_timeline to find
# pauses in (estimated caption timing) -- some pose variety beats none.
POSE_FALLBACK_SEGMENT_SECONDS = 3.0
# A blink timeline of its own -- the flipbook otherwise defaults to
# permanently-open eyes for the whole video.
BLINK_START_SECONDS = 1.2
BLINK_INTERVAL_SECONDS = 3.0
# Fast alternation between the two fixed wobble-filter seeds (see
# WOBBLE_SEEDS in export-sprites.js) for the hand-drawn outline jitter --
# independent of, and much faster than, the pose cycle above.
WOBBLE_CYCLE = ["a", "b"]
WOBBLE_SEGMENT_SECONDS = 0.32
# Smooth, continuous body lean -- matches the rig's bodySway keyframes
# (rotate -0.8deg..0.8deg over ~4.6s), applied as a per-frame rotation
# instead of discrete sprite poses so it doesn't read as a jerky snap.
BODY_SWAY_DEGREES = 0.8
BODY_SWAY_PERIOD_SECONDS = 4.6
BLINK_DURATION_SECONDS = 0.12
# A brief raised-brow beat at the start of every scene that has a headline
# -- ties facial expression to the same "important fact" signal the
# on-screen headline already marks, instead of the face only ever
# reacting to loudness (mouth) or a fixed clock (blink). Kept short so it
# reads as a discrete reaction to the beat landing, not a held expression
# for the whole scene. Brows only -- an earlier version also forced the
# eyes wide for this, which read as a startled/bug-eyed look rather than
# genuine expression, so eyes are left to their own independent look
# cycle below instead.
EMPHASIS_PULSE_SECONDS = 1.0
# An occasional glance left or right instead of staring dead-center the
# whole video -- alternates direction each time on a fixed clock (not
# truly random, so renders stay reproducible). Independent of blink and
# of the headline emphasis pulse above; a blink briefly overrides
# whichever of these is showing rather than the two fighting over the
# sprite.
LOOK_CYCLE = ["look_left", "look_right"]
LOOK_START_SECONDS = 1.8
LOOK_INTERVAL_SECONDS = 3.4
LOOK_DURATION_SECONDS = 1.0


def _load_sprites_manifest():
    manifest_path = SPRITES_DIR / "sprites.json"
    if not manifest_path.exists():
        raise SystemExit(
            f"No sprite manifest at {manifest_path} -- run "
            "`cd narrator/render && node export-sprites.js` first."
        )
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _fit_content(clip, max_size):
    """Scale to fit within max_size, preserving aspect -- the clip's own
    w/h shrink to match its content rather than being padded, so it can be
    stacked/boxed by the caller."""
    max_w, max_h = max_size
    scale = min(max_w / clip.w, max_h / clip.h)
    return clip.resize(scale)


def _caption_chunks(script, duration, words_per_chunk=CAPTION_CHUNK_WORDS):
    """Split the script into short on-screen caption chunks, spaced evenly
    across the clip's duration.

    This is a rough approximation, not real per-word timing: the mouth
    timeline is audio-loudness-driven (see narrator_script.py) and doesn't
    carry word boundaries, so there's no ground truth to align captions to
    more precisely without a forced aligner. Even spacing across the known
    total duration is close enough for a caption banner, just not
    frame-accurate to the words as spoken.
    """
    words = script.split()
    if not words:
        return []
    chunks = [
        " ".join(words[i:i + words_per_chunk])
        for i in range(0, len(words), words_per_chunk)
    ]
    per_chunk = duration / len(chunks)
    return [
        (chunk, index * per_chunk, (index + 1) * per_chunk)
        for index, chunk in enumerate(chunks)
    ]


# The closing question is the one caption that has to read as a question.
# Captions are timed off the word timeline, which is whisper's transcript:
# it carries no punctuation and one word per entry. A script ending "...in
# a car this powerful?" therefore ended on the single word POWERFUL, frozen
# in the caption band with no question mark anywhere on screen. Watched
# back, the ending reads as the sentence being cut off rather than a
# question being asked -- and a closing question nobody can see asked is a
# closing question nobody answers in the comments.
#
# So the tail of the closing sentence is held instead, punctuation and all.
# How much of it fits is measured against the real font rather than guessed
# at: _wrap drops whole words past max_lines without saying so, which would
# put a literally unfinished question on screen.
CLOSING_CAPTION_MAX_WORDS = 8
CLOSING_CAPTION_LINES = 2


def _closing_caption(script, size=CANVAS, font_size=64):
    """The longest tail of the script's closing question that still fits.

    "" when the script does not end on a question -- a closing that is a
    statement reads fine word by word, and the question mark is the whole
    point of holding a phrase here.
    """
    text = str(script or "").strip()
    if not text.endswith("?"):
        return ""
    words = re.split(r"(?<=[.!?])\s+", text)[-1].split()
    if not words:
        return ""
    width = size[0]
    draw = ImageDraw.Draw(Image.new("RGBA", size, (0, 0, 0, 0)))
    font = _font(int(font_size * width / 1080))
    limit = int(width * 0.85)
    best = ""
    for count in range(1, min(CLOSING_CAPTION_MAX_WORDS, len(words)) + 1):
        phrase = " ".join(words[-count:])
        wrapped = _wrap(draw, phrase.upper(), font, limit, max_lines=CLOSING_CAPTION_LINES)
        if len(wrapped.split()) != len(phrase.split()):
            break               # one more word and _wrap would silently drop it
        best = phrase
    return best


def _caption_timeline(manifest, duration):
    aligned = list(manifest.get("word_timeline") or [])
    if aligned:
        captions = [
            (str(item["word"]).strip(), float(item["start"]), min(duration, float(item["end"])))
            for item in aligned
            if str(item.get("word") or "").strip() and float(item.get("end", 0)) > float(item.get("start", 0))
        ]
        if captions:
            # Whatever ends up last holds until the video ends. Captions are
            # timed off the speech and the clip runs a beat past the final
            # word so the closing question has room to land, which left the
            # caption band empty over those last frames while the headline,
            # the photo and the narrator all stayed put. Watched back it
            # reads as the last word flickering out.
            closing = _closing_caption(manifest.get("script"))
            held = len(closing.split())
            if closing and 0 < held <= len(captions):
                # One entry per word in the transcript, so the phrase starts
                # where its first word was spoken. Whisper occasionally
                # splits a word into two entries, which shifts that start by
                # a fraction of a second and nothing else.
                captions[-held:] = [(closing, captions[-held][1],
                                     max(duration, captions[-1][2]))]
            else:
                text, start, _ = captions[-1]
                captions[-1] = (text, start, max(duration, _))
        return captions
    return _caption_chunks(manifest["script"], duration)


def _caption_frame(size, text, center_y, out_path, fill=(0, 0, 0), font_size=64, stroke_fill=(255, 255, 255)):
    """Render a full-canvas-sized transparent image with the caption
    baked in at an absolute position, matching how _label_frame/
    _intro_frame in battle_engine.py already work -- the caller places the
    *whole* image at (0, 0) rather than separately positioning it, since a
    canvas-sized image plus a non-zero set_position() double-offsets.
    Black text on a white stroke by default -- a black-and-white scheme on
    request, replacing the earlier red/amber caption and headline colors."""
    width, height = size
    scale = width / 1080
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    font = _font(int(font_size * scale))
    wrapped = _wrap(draw, text.upper(), font, int(width * 0.85), max_lines=2)
    bbox = draw.multiline_textbbox((0, 0), wrapped, font=font, spacing=int(10 * scale))
    draw.multiline_text(
        (width / 2 - (bbox[2] - bbox[0]) / 2, center_y - (bbox[3] - bbox[1]) / 2),
        wrapped, font=font, fill=fill, spacing=int(10 * scale),
        align="center", stroke_width=max(2, int(3 * scale)), stroke_fill=stroke_fill,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)


# Less room than this at the end of the clip and a sound effect is not
# worth starting: it would be cut to a click rather than heard.
MIN_SFX_ROOM_SECONDS = 0.25


def _sfx_clip(name, start, volume, duration=None):
    """A single sound-effect hit positioned at `start`, or None if the
    asset isn't present -- missing sfx should never break a render.
    `duration`, when given, trims the asset down to at most that long (used
    to keep the typing bed from ever outrunning how long a headline
    actually takes to type)."""
    path = SFX_DIR / name
    if not path.exists():
        return None
    clip = AudioFileClip(str(path)).volumex(volume)
    if duration is not None and duration < clip.duration:
        trimmed = max(0.05, duration)
        clip = clip.subclip(0, trimmed)
        # A trim this short lands well before the source file's own
        # built-in fade-out (see narrator/sfx generation), so without one
        # of its own the clip just stops dead mid-sound -- audible as an
        # abrupt cutoff rather than the typing bed finishing naturally.
        clip = clip.audio_fadeout(min(0.15, trimmed * 0.4))
    return clip.set_start(start)


def _typing_headline_positions(text, start, end, char_seconds=TYPING_CHAR_SECONDS):
    """(prefix, seg_start, seg_duration) for each character revealed of
    `text`, one prefix per character -- the last prefix (the full string)
    holds for whatever's left of the scene instead of just one more
    char_seconds tick, so the headline doesn't vanish right after finishing
    typing."""
    total_chars = len(text)
    if total_chars == 0 or end <= start:
        return []
    per_char = min(char_seconds, (end - start) / total_chars)
    positions = []
    t = start
    for i in range(1, total_chars + 1):
        if i < total_chars:
            seg_duration = per_char
        else:
            seg_duration = max(0.01, end - t)
        positions.append((text[:i], t, seg_duration))
        t += seg_duration
    return positions


def _sentence_boundaries_from_pauses(word_timeline, duration):
    """Split the clip wherever there's a real pause of at least
    SENTENCE_PAUSE_THRESHOLD_SECONDS between two words -- a much more
    reliable "end of sentence" signal than counting words per sentence
    against the script text, since the word_timeline's own tokenization
    doesn't match a naive text split (numbers/decimals routinely come back
    as several separate word entries)."""
    if not word_timeline:
        return None
    cuts = [0.0]
    for prev, nxt in zip(word_timeline, word_timeline[1:]):
        gap = float(nxt["start"]) - float(prev["end"])
        if gap >= SENTENCE_PAUSE_THRESHOLD_SECONDS:
            cuts.append(float(prev["end"]) + gap / 2)
    cuts.append(duration)
    return list(zip(cuts, cuts[1:]))


def _pose_intervals(manifest, duration):
    word_timeline = list(manifest.get("word_timeline") or [])
    sentence_bounds = _sentence_boundaries_from_pauses(word_timeline, duration)
    if not sentence_bounds:
        # No real word timing to find pauses in -- fall back to a fixed
        # clock so there's still some pose variety instead of one static
        # pose for the whole clip.
        sentence_bounds = []
        t = 0.0
        while t < duration:
            end = min(duration, t + POSE_FALLBACK_SEGMENT_SECONDS)
            sentence_bounds.append((t, end))
            t = end
    return [
        (start, end, POSE_CYCLE[i % len(POSE_CYCLE)])
        for i, (start, end) in enumerate(sentence_bounds)
    ]


def _silence_start_before(mouth_intervals, boundary):
    """Start of the run of closed-mouth intervals that ends at `boundary`.

    The mouth timeline is contiguous, so walking backwards from the
    interval containing the boundary until a non-closed one turns up gives
    the pause the pose change is sitting in.
    """
    start = boundary
    for interval_start, _interval_end, mouth in reversed(mouth_intervals):
        if interval_start >= boundary:
            continue
        if mouth != "closed":
            break
        start = interval_start
    return start


def _pose_tween_intervals(pose_intervals, mouth_intervals, sprites):
    """(start, end, sprite_file) per in-between frame, one flipbook per
    pose change, laid into the silence immediately *before* the change so
    the arm has finished travelling by the time the new pose's sprites take
    over. Empty for sprite sets that ship no in-between frames (the v3 and
    original rigs), which fall straight back to the old crossfade."""
    tweens = sprites.get("tweens") or {}
    steps = sprites.get("tween_steps") or []
    if not tweens or not steps:
        return []

    intervals = []
    for previous, current in zip(pose_intervals, pose_intervals[1:]):
        frames = tweens.get(f"{previous[2]}>{current[2]}")
        if not frames or len(frames) != len(steps):
            continue
        boundary = current[0]
        window_start = max(
            _silence_start_before(mouth_intervals, boundary),
            boundary - sum(steps),
        )
        window = boundary - window_start
        if window < POSE_TWEEN_MIN_SECONDS:
            continue
        # Squeeze (or stretch) the captured easing into whatever silence is
        # actually there, keeping each frame's share of it -- a shorter
        # pause plays the same motion faster rather than truncating it and
        # leaving the arm stranded halfway.
        scale = window / sum(steps)
        t = window_start
        for step, frame in zip(steps, frames):
            end = t + step * scale
            intervals.append((t, end, frame))
            t = end
    return intervals


def _shot_intervals(scene_boundaries, duration):
    """(start, end, shot) per scene, cycling NARRATOR_SHOTS.

    Tied to the scene boundaries the car photos already use rather than a
    clock of its own, so the character re-frames on the same beat the
    subject changes on. Falls back to one wide shot for the whole clip when
    there are no scenes to cut against, since cutting on an invented clock
    would just be motion unrelated to anything being said.
    """
    if not scene_boundaries:
        return [(0.0, duration, NARRATOR_SHOTS[0])]
    return [
        (start, end, NARRATOR_SHOTS[i % len(NARRATOR_SHOTS)])
        for i, (start, end) in enumerate(scene_boundaries)
    ]


def _wobble_intervals(duration):
    """Fast, small alternation between the two fixed wobble-filter seeds
    export-sprites.js captured (see WOBBLE_SEEDS there) -- approximates
    the rig's own randomly-retriggering hand-drawn outline jitter well
    enough to read as "alive" rather than a perfectly static line, without
    needing a genuinely random clock (which wouldn't be reproducible)."""
    intervals = []
    t, i = 0.0, 0
    while t < duration:
        end = min(duration, t + WOBBLE_SEGMENT_SECONDS)
        intervals.append((t, end, WOBBLE_CYCLE[i % len(WOBBLE_CYCLE)]))
        t = end
        i += 1
    return intervals


def _blink_intervals(duration):
    intervals = []
    t = BLINK_START_SECONDS
    while t < duration:
        end = min(duration, t + BLINK_DURATION_SECONDS)
        intervals.append((t, end, "blink"))
        t += BLINK_INTERVAL_SECONDS
    return intervals


def _look_intervals(duration):
    """Eyes glance left or right for a beat, then return to center --
    without this the eyes are dead-center the entire video except for
    blinking. Alternates direction each time rather than picking randomly
    so renders stay reproducible."""
    intervals = []
    t, i = LOOK_START_SECONDS, 0
    while t < duration:
        end = min(duration, t + LOOK_DURATION_SECONDS)
        intervals.append((t, end, LOOK_CYCLE[i % len(LOOK_CYCLE)]))
        t += LOOK_INTERVAL_SECONDS
        i += 1
    return intervals


def _emphasis_intervals(manifest, duration):
    """A short raised-brows window at the start of every scene that
    carries a headline -- the headline is already the pipeline's signal
    for "this is an important fact", so reusing it to drive facial
    expression means the face reacts to what's actually being said instead
    of only ever following loudness (mouth) or a fixed clock (blink).
    Brows only, on purpose -- an earlier version also forced the eyes wide
    for this, which read as bug-eyed rather than a genuine expression."""
    scenes = list(manifest.get("scenes") or [])
    if not scenes:
        return []
    word_timeline = list(manifest.get("word_timeline") or [])
    boundaries = _scene_time_boundaries(scenes, word_timeline, duration)
    intervals = []
    for scene, (start, end) in zip(scenes, boundaries):
        if not str(scene.get("headline") or "").strip():
            continue
        pulse_end = min(end, start + EMPHASIS_PULSE_SECONDS)
        if pulse_end > start:
            intervals.append((start, pulse_end, "emphasis"))
    return intervals


# A running "kept stats" scoreboard beside the narrator, left side --
# a narrow 2-column label/value table that gains a row exactly when the
# script states a hard number (see PACKAGE_SCHEMA's stat_label/stat_value
# in single_car_short.py), then keeps every row on screen for the rest of
# the video instead of vanishing with its own scene like the headline band
# above the picture does. Capped at a handful of rows -- past that it'd
# either overflow the space or trail off screen.
STAT_TABLE_MAX_ROWS = 5
STAT_TABLE_X_RATIO = 0.035
STAT_TABLE_WIDTH_RATIO = 0.42
STAT_TABLE_LABEL_COLUMN_RATIO = 0.52  # of the table's own width
STAT_TABLE_ROW_HEIGHT_RATIO = 0.038
# The table's *bottom* edge anchors this far above the narrator's own top
# edge (see _stat_tracker_track's narrator_top_y) and grows upward as rows
# are added, rather than a fixed top position -- a fixed position overlapped
# the character's face once enough rows stacked up under it.
STAT_TABLE_BOTTOM_MARGIN_RATIO = 0.02
# A hard ceiling just below the media/caption stack's own bottom edge --
# row height is capped (see _stat_table_frame) so a full table never grows
# up past this line into the picture/headline above it.
STAT_TABLE_TOP_MARGIN_RATIO = 0.015
STAT_TABLE_FONT_SIZE = 25
STAT_TABLE_LABEL_COLOR = (0, 0, 0, 255)
STAT_TABLE_VALUE_COLOR = (0, 0, 0, 255)
STAT_TABLE_BG_COLOR = (255, 255, 255, 235)
STAT_TABLE_BORDER_COLOR = (0, 0, 0, 255)
STAT_TABLE_DIVIDER_COLOR = (0, 0, 0, 70)


def _stat_tracker_entries(manifest, duration):
    """(start_time, label, value) for up to STAT_TABLE_MAX_ROWS scenes that
    carry a stat_label/stat_value pair (and, if present, a second
    stat_label_2/stat_value_2 -- the same scene stating two distinct hard
    numbers, e.g. horsepower and torque in the same beat) -- timed to the
    same scene_boundaries driving headlines/captions, so a row appears
    exactly when its own number is actually spoken, not before."""
    scenes = list(manifest.get("scenes") or [])
    if not scenes:
        return []
    word_timeline = list(manifest.get("word_timeline") or [])
    boundaries = _scene_time_boundaries(scenes, word_timeline, duration)
    entries = []
    for scene, (start, _end) in zip(scenes, boundaries):
        for label_key, value_key in (("stat_label", "stat_value"), ("stat_label_2", "stat_value_2")):
            label = str(scene.get(label_key) or "").strip()
            value = str(scene.get(value_key) or "").strip()
            if not label or not value:
                continue
            entries.append((start, label, value))
            if len(entries) >= STAT_TABLE_MAX_ROWS:
                return entries
    return entries


def _fit_text_to_width(draw, text, base_size, max_width, min_size=14):
    """A font sized down (never below min_size) until `text` fits
    max_width, then truncated with an ellipsis as a last resort -- a stat
    table cell is narrow and fixed-width, so long values ("$190K -> $150K")
    need to shrink or clip rather than spilling into the next column."""
    size = base_size
    while size > min_size:
        font = _font(size)
        if draw.textlength(text, font=font) <= max_width:
            return font, text
        size -= 1
    font = _font(min_size)
    while text and draw.textlength(text + "...", font=font) > max_width:
        text = text[:-1]
    return font, (text + "..." if text else "...")


def _stat_table_frame(size, rows, out_path, bottom_y, top_y):
    """A full-canvas transparent image with the scoreboard baked in at its
    left-side position -- `rows` is however many are visible at this point
    (cumulative -- this is a running tracker, not scene-local like the
    headline band). Label and value each get their own dedicated column
    width (not just left/right-aligned within the same shared width), so a
    long label and a long value can never overlap in the middle.

    The table's bottom edge is pinned at `bottom_y` and it grows upward as
    rows are added, rather than a fixed top position growing downward --
    that fixed-top version could grow tall enough with 4-5 rows to reach
    down into the narrator's own face. `top_y` is a hard ceiling (the media/
    caption zone's own bottom edge) -- row height is capped so even a full
    STAT_TABLE_MAX_ROWS table fits between top_y and bottom_y, instead of
    the fixed row height pushing the table up into the picture above."""
    width, height = size
    scale = width / 1080
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    if rows:
        draw = ImageDraw.Draw(canvas)
        available_h = max(10.0, bottom_y - top_y)
        # Capped against *this frame's own* row count, not the overall max
        # -- capping against STAT_TABLE_MAX_ROWS unconditionally squeezed a
        # 1-2 row table into a sliver sized for a hypothetical full table,
        # instead of letting it use the normal row height until it actually
        # has enough rows to need shrinking.
        row_h = min(height * STAT_TABLE_ROW_HEIGHT_RATIO, available_h / len(rows))
        base_size = int(min(STAT_TABLE_FONT_SIZE * scale, row_h * 0.55))
        table_x = width * STAT_TABLE_X_RATIO
        table_w = width * STAT_TABLE_WIDTH_RATIO
        pad = 12 * scale
        label_col_w = table_w * STAT_TABLE_LABEL_COLUMN_RATIO
        value_col_x = table_x + label_col_w
        value_col_w = table_w - label_col_w
        table_h = row_h * len(rows)
        table_y = bottom_y - table_h
        draw.rounded_rectangle(
            [table_x, table_y, table_x + table_w, table_y + table_h],
            radius=10 * scale, fill=STAT_TABLE_BG_COLOR,
            outline=STAT_TABLE_BORDER_COLOR, width=max(1, int(2 * scale)),
        )
        for i, (label, value) in enumerate(rows):
            row_y = table_y + i * row_h
            if i > 0:
                draw.line(
                    [(table_x, row_y), (table_x + table_w, row_y)],
                    fill=STAT_TABLE_DIVIDER_COLOR, width=max(1, int(scale)),
                )
            label_font, label_text = _fit_text_to_width(draw, label.upper(), base_size, label_col_w - pad)
            value_font, value_text = _fit_text_to_width(draw, value, base_size, value_col_w - pad)
            draw.text(
                (table_x + pad, row_y + row_h / 2), label_text,
                font=label_font, fill=STAT_TABLE_LABEL_COLOR, anchor="lm",
            )
            draw.text(
                (value_col_x + value_col_w - pad, row_y + row_h / 2), value_text,
                font=value_font, fill=STAT_TABLE_VALUE_COLOR, anchor="rm",
            )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)


def _stat_tracker_track(manifest, duration, output_path, size, narrator_top_y, media_zone_bottom_y):
    """ImageClips for the running stat scoreboard -- a new frame image each
    time a row is added, holding from then until the next addition (or the
    end of the video after the last one). `narrator_top_y` is the
    character's own top edge -- the table's bottom is pinned just above it
    so it never grows down into the face. `media_zone_bottom_y` is the
    picture/caption stack's own bottom edge -- a hard ceiling so the table
    can't grow up into the picture either, whichever of the two boundaries
    is tighter."""
    entries = _stat_tracker_entries(manifest, duration)
    if not entries:
        return []
    bottom_y = narrator_top_y - size[1] * STAT_TABLE_BOTTOM_MARGIN_RATIO
    top_y = media_zone_bottom_y + size[1] * STAT_TABLE_TOP_MARGIN_RATIO
    clips = []
    for i, (start, _, _) in enumerate(entries):
        end = entries[i + 1][0] if i + 1 < len(entries) else duration
        if end <= start:
            continue
        rows = [(label, value) for _, label, value in entries[: i + 1]]
        frame_path = output_path.parent / "_frames" / f"stat-table-{i}.png"
        _stat_table_frame(size, rows, frame_path, bottom_y, top_y)
        clips.append(
            ImageClip(str(frame_path)).set_start(start).set_duration(end - start).set_position((0, 0))
        )
    return clips


def _value_at(intervals, t, default):
    for start, end, value in intervals:
        if start <= t < end:
            return value
    return default


def _merged_boundaries(interval_lists, duration):
    bounds = {0.0, duration}
    for intervals in interval_lists:
        for start, end, _ in intervals:
            bounds.add(min(duration, max(0.0, start)))
            bounds.add(min(duration, max(0.0, end)))
    return sorted(bounds)


# The five headline numbers, pinned in the empty lower-left for the whole
# video. Run #184's script never spoke the car's own horsepower and never
# mentioned torque or 0-60 at all -- the table means the viewer gets them
# regardless of what the narration decides to talk about.
# Two colours, split by job. The headline and the stat line under it are the
# loud half, so they get a bright red that reads as energy at 92px. The spec
# table is the calm half -- it sits in the lower-left for the whole video, and
# a second red there would fight the headline for the eye, so its trim is
# blue. Word-by-word captions stay black; colouring the spoken ticker too
# turns the frame into noise.
ACCENT_COLOR = (226, 32, 32)


def chest_car_source(media_paths):
    """The cut-out to print on the hoodie: our car, in profile, alone.

    The same two exclusions the headline colour makes, for the same reason.
    The rival's cut-out is in this list, and so is the race composite that
    has both cars pasted into one frame -- either would put somebody else's
    car on the narrator's chest.
    """
    candidates = [str(path) for path in media_paths or []
                  if "nobg" in str(path)
                  and "rival" not in str(path) and "race" not in str(path)]
    for path in candidates:
        if "side" in path:
            return path
    return candidates[0] if candidates else None


def chest_print_for(media_paths, work_dir, side_profile_path=None):
    """Write the hoodie print for this build, or None if there is no car.

    The build already resolves which cut-out is the true side profile --
    it is what the drag race runs -- and that is the shot the print wants.
    Scanning the media list was the fallback and became the default
    whenever the side profile was not among the scenes' own photos: the SLR
    build printed its head-on front cut-out, which is nearly square, so it
    scaled down to fit the chest and read as a badge rather than a car.
    """
    from chest_print import build_chest_print

    source = side_profile_path if side_profile_path and Path(side_profile_path).exists() else None
    source = source or chest_car_source(media_paths)
    if not source:
        return None
    try:
        print_image = build_chest_print(source)
    except OSError:
        return None
    if print_image is None:
        return None
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path = work_dir / "chest-car.png"
    print_image.save(out_path, "PNG", optimize=True)
    return out_path


def accent_for(media_paths):
    """The headline colour for this build: the car's own paint.

    A red headline over a red Ferrari and a green one over a green AMG make
    each video look made for its car rather than stamped from a template.
    Only cut-outs are sampled -- a photo with its background still attached
    gives the sky's blue, not the car's red -- and a black, white or silver
    car has no hue to borrow, so it keeps the channel red.
    """
    from paint_color import dominant_paint_color

    for path in media_paths or []:
        text = str(path)
        if "nobg" not in text:
            continue
        # The rival's cut-out is in this list too, and the order follows the
        # scenes -- a build whose comparison beat lands early would paint the
        # whole video in the other car's colour.
        if "rival" in text:
            continue
        try:
            found = dominant_paint_color(text, default=None)
        except OSError:
            continue
        if found:
            return found
    return ACCENT_COLOR
TABLE_COLOR = (30, 84, 166)
TABLE_TINT = (238, 244, 252, 255)

SPEC_TABLE_FIELDS = (
    ("horsepower", "Horsepower"),
    ("torque", "Torque"),
    ("zero_to_sixty", "0-60 mph"),
    # The channel is called Chasing Redline, so the number it is named after
    # is on screen in every video. Cars that never rev to one -- electrics --
    # leave it "n/a", and _spec_rows drops the row rather than printing a
    # blank.
    ("redline", "Redline"),
    ("engine", "Engine"),
    ("price", "Price"),
)
SPEC_TABLE_X_RATIO = 0.035
# Narrower than it was (0.46). Most rows are short -- "807 hp", "3.6 sec" --
# and now sit on one line with the label, so the table no longer needs half
# the frame's width. The space it gives back is the character's.
SPEC_TABLE_WIDTH_RATIO = 0.33
SPEC_TABLE_TOP_RATIO = 0.70
SPEC_TABLE_ROW_HEIGHT_RATIO = 0.043
# A row that fits on one line doesn't need a two-line row's height.
SPEC_TABLE_SINGLE_ROW_RATIO = 0.62
SPEC_TABLE_FONT_SIZE = 26
SPEC_TABLE_MIN_FONT_SIZE = 12
# Whitespace between a label and its value before they read as one word.
SPEC_TABLE_COLUMN_GAP = 14


def _spec_rows(key_specs):
    """(field, title, value) for every headline number research filled in."""
    rows = [(field, title, str(key_specs.get(field) or "").strip())
            for field, title in SPEC_TABLE_FIELDS]
    return [row for row in rows if row[2] and row[2].lower() not in ("n/a", "na", "-")]


def _draw_spec_table(rows, size, output_path):
    """One table of the car's headline numbers.

    Each row goes on a single line -- label left, value right -- whenever the
    two genuinely fit side by side, which is most of them. A long value like
    "6.2L supercharged HEMI V8" falls back to sitting under its label rather
    than shrinking the whole table's type to accommodate one row.

    Returns None when there is nothing to draw, so an older manifest just
    renders as it always did.
    """
    if not rows:
        return None
    width, height = size
    table_w = int(width * SPEC_TABLE_WIDTH_RATIO)
    row_h = int(height * SPEC_TABLE_ROW_HEIGHT_RATIO)
    single_row_h = int(row_h * SPEC_TABLE_SINGLE_ROW_RATIO)
    table_x, table_y = int(width * SPEC_TABLE_X_RATIO), int(height * SPEC_TABLE_TOP_RATIO)

    header_h = int(row_h * 0.62)
    frame = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)
    label_font = _font(int(SPEC_TABLE_FONT_SIZE * 0.82))
    value_font = _font(SPEC_TABLE_FONT_SIZE)
    pad = max(10, int(table_w * 0.05))
    usable = table_w - 2 * pad

    def _shrunk(text, limit):
        """Largest font at or below the body size whose text fits `limit`."""
        fitted = value_font
        while (draw.textlength(text, font=fitted) > limit
               and getattr(fitted, "size", 10) > SPEC_TABLE_MIN_FONT_SIZE):
            fitted = _font(getattr(fitted, "size", SPEC_TABLE_FONT_SIZE) - 1)
        return fitted

    # Lay the rows out before drawing anything: the table's height depends on
    # how many of them ended up on one line.
    layout = []
    for _field, title, value in rows:
        label = title.upper()
        label_w = draw.textlength(label, font=label_font)
        room = usable - label_w - SPEC_TABLE_COLUMN_GAP
        if room > 0 and draw.textlength(value, font=value_font) <= room:
            layout.append((label, value, value_font, True, single_row_h))
        else:
            layout.append((label, value, _shrunk(value, usable), False, row_h))
    table_h = sum(entry[4] for entry in layout)

    draw.rectangle((table_x, table_y, table_x + table_w, table_y + header_h + table_h),
                   fill=STAT_TABLE_BG_COLOR, outline=TABLE_COLOR, width=3)
    # Blue header, and a bar down the left edge tying the rows together.
    draw.rectangle((table_x, table_y, table_x + table_w, table_y + header_h), fill=(*TABLE_COLOR, 255))
    header_font = _font(int(SPEC_TABLE_FONT_SIZE * 0.78))
    draw.text((table_x + int(table_w * 0.05), table_y + header_h * 0.24), "KEY SPECS",
              font=header_font, fill=(255, 255, 255, 255))

    top = table_y + header_h
    for index, (label, value, fitted, single_line, entry_h) in enumerate(layout):
        if index % 2:
            draw.rectangle((table_x + 3, top, table_x + table_w - 3, top + entry_h), fill=TABLE_TINT)
        draw.rectangle((table_x + 3, top, table_x + int(table_w * 0.016), top + entry_h),
                       fill=(*TABLE_COLOR, 255))
        if index:
            draw.line((table_x + pad, top, table_x + table_w - pad, top),
                      fill=STAT_TABLE_DIVIDER_COLOR, width=1)
        if single_line:
            # Anchored to the row's midline by font metrics rather than by
            # each string's own bbox, so "807 hp" (with a descender) and
            # "HORSEPOWER" (without one) still sit on the same line.
            middle = top + entry_h / 2
            draw.text((table_x + pad, middle), label, font=label_font,
                      fill=(*TABLE_COLOR, 255), anchor="lm")
            # Right-aligned, so the numbers line up down the column the way a
            # spec sheet prints them.
            draw.text((table_x + table_w - pad, middle), value, font=fitted,
                      fill=STAT_TABLE_VALUE_COLOR, anchor="rm")
        else:
            draw.text((table_x + pad, top + entry_h * 0.16), label,
                      font=label_font, fill=(*TABLE_COLOR, 255))
            draw.text((table_x + pad, top + entry_h * 0.48), value,
                      font=fitted, fill=STAT_TABLE_VALUE_COLOR)
        top += entry_h
    frame.save(output_path)
    return output_path


# A comparison's table needs room for three values where a single car's
# needs room for one, so it takes more of the width. It still starts at
# the same left edge and the same height, because it is the same table in
# the viewer's eye -- the one that has been bottom-left of every video on
# this channel.
# The table is as wide as its contents need and no wider. This is the
# line it may not cross: at 0.62 of the frame it ran straight across the
# character's head, and the single-car table that never did is 0.33.
# Measured against the character rather than guessed at: across the
# framings the shot cycle uses, the furthest left he ever reaches is
# 0.389 of the frame, and that is a gesturing hand during one of the
# centre shots. The table stops short of it so he can have those shots
# back -- at 0.62 it covered his head, which is what started this.
COMPARE_TABLE_MAX_WIDTH_RATIO = 0.37
# Row height as a multiple of the type in it. Tied to the frame's height
# instead, every figure sat in a band of empty blue.
COMPARE_TABLE_ROW_RATIO = 1.85


def _compare_rows(table):
    """(field, title, values) for every row that has something in it."""
    rows = []
    for row in (table or {}).get("rows") or []:
        values = [str(value or "").strip() for value in row.get("values") or []]
        if any(values):
            rows.append((row.get("field") or "", str(row.get("title") or "").upper(), values))
    return rows


def _draw_compare_table(names, rows, size, output_path):
    """One table, specs down the side and a car per column.

    Sized from its own contents rather than to a fixed share of the
    frame. Laid out to a ratio it had a band of white between "PRICE"
    and the first figure, and still reached across the character; a
    table measured from the widest label and the widest number in each
    column is as small as it can be and no smaller.
    """
    if not rows or not names:
        return None
    width, height = size
    frame = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)

    def _lay_out(font_size):
        """(label_w, column_w, table_w) at this type size, or None if wide."""
        value_font = _font(font_size)
        label_font = _font(max(SPEC_TABLE_MIN_FONT_SIZE, int(font_size * 0.82)))
        head_font = _font(max(SPEC_TABLE_MIN_FONT_SIZE, int(font_size * 0.78)))
        pad = max(6, int(font_size * 0.55))
        label_w = max(draw.textlength(title, font=label_font)
                      for _f, title, _v in rows) + 2 * pad
        widest = 0.0
        for index in range(len(names)):
            widest = max(widest, draw.textlength(names[index], font=head_font))
            for _f, _t, values in rows:
                if index < len(values) and values[index]:
                    widest = max(widest, draw.textlength(values[index], font=value_font))
        column_w = widest + 2 * pad
        return label_w, column_w, label_w + column_w * len(names), pad, \
            value_font, label_font, head_font

    table_x = int(width * SPEC_TABLE_X_RATIO)
    # The RIGHT EDGE is what can land on the character, so that is what
    # the limit is about: the table starts inset from the left, and a
    # limit on its width alone let it finish further across than meant.
    room = width * COMPARE_TABLE_MAX_WIDTH_RATIO - table_x
    font_size = SPEC_TABLE_FONT_SIZE
    layout = _lay_out(font_size)
    while layout[2] > room and font_size > SPEC_TABLE_MIN_FONT_SIZE:
        font_size -= 1
        layout = _lay_out(font_size)
    label_w, column_w, table_w, pad, value_font, label_font, head_font = layout
    if table_w > room:
        # Even the smallest type did not fit, which takes a figure like
        # "6.2L supercharged V8". Squeeze the columns and let each entry
        # find its own size inside one, rather than draw past the line.
        label_w = min(label_w, room * 0.34)
        column_w = max(1.0, (room - label_w) / max(1, len(names)))
        table_w = label_w + column_w * len(names)

    def _in_column(text, font):
        """`font`, or the largest smaller one whose text fits a column."""
        limit = column_w - pad
        while draw.textlength(text, font=font) > limit and font.size > 8:
            font = _font(font.size - 1)
        return font

    # Rows sized from the type, not from the frame: tied to the frame
    # they carried a band of empty blue above and below every figure.
    row_h = int(value_font.size * COMPARE_TABLE_ROW_RATIO)
    header_h = int(head_font.size * COMPARE_TABLE_ROW_RATIO)
    table_y = int(height * SPEC_TABLE_TOP_RATIO)
    table_w = int(table_w)

    table_h = header_h + row_h * len(rows)
    draw.rectangle((table_x, table_y, table_x + table_w, table_y + table_h),
                   fill=STAT_TABLE_BG_COLOR, outline=TABLE_COLOR, width=3)
    draw.rectangle((table_x, table_y, table_x + table_w, table_y + header_h),
                   fill=(*TABLE_COLOR, 255))
    # The cars name the columns, so the header says nothing else: a
    # "KEY SPECS" label here would cost one of three column widths.
    # One size for every heading, taken from the longest. Sized per
    # column, "MAZDASPEED6" came out at half the size of "PORSCHE" and
    # "BMW" beside it, which reads as a mistake rather than as a longer
    # name -- the same lesson the band labels learned.
    heading_font = head_font
    for name in names:
        fitted = _in_column(name, heading_font)
        if fitted.size < heading_font.size:
            heading_font = fitted
    for index, name in enumerate(names):
        centre = table_x + label_w + column_w * (index + 0.5)
        draw.text((centre, table_y + header_h / 2), name, font=heading_font,
                  fill=(255, 255, 255, 255), anchor="mm")

    top = table_y + header_h
    for index, (_field, title, values) in enumerate(rows):
        if index % 2:
            draw.rectangle((table_x + 3, top, table_x + table_w - 3, top + row_h), fill=TABLE_TINT)
        draw.rectangle((table_x + 3, top, table_x + int(table_w * 0.012), top + row_h),
                       fill=(*TABLE_COLOR, 255))
        if index:
            draw.line((table_x + pad, top, table_x + table_w - pad, top),
                      fill=STAT_TABLE_DIVIDER_COLOR, width=1)
        middle = top + row_h / 2
        fitted_label = label_font
        while (draw.textlength(title, font=fitted_label) > label_w - pad
               and fitted_label.size > 8):
            fitted_label = _font(fitted_label.size - 1)
        draw.text((table_x + pad, middle), title, font=fitted_label,
                  fill=(*TABLE_COLOR, 255), anchor="lm")
        for column, value in enumerate(values[:len(names)]):
            if not value:
                continue
            centre = table_x + label_w + column_w * (column + 0.5)
            # Centred under its car, not right-aligned: a column read
            # against the car's name above it, rather than down a rule.
            draw.text((centre, middle), value, font=_in_column(value, value_font),
                      fill=STAT_TABLE_VALUE_COLOR, anchor="mm")
        top += row_h
    frame.save(output_path)
    return output_path


def _compare_table_clips(table, size, output_dir, duration, scenes, boundaries):
    """The comparison table, a row at a time as the narration reaches it."""
    rows = _compare_rows(table)
    if not rows:
        return []
    names = [str(name).upper() for name in (table or {}).get("cars") or []]
    # Matched on the row's figures joined, so a row lands when any of the
    # cars' numbers for it is spoken, not only the first car's.
    flattened = [(field, title, " ".join(values)) for field, title, values in rows]
    ordered = _spec_reveal_times(flattened, scenes, boundaries, duration)
    by_field = {field: row for row, field in zip(rows, (r[0] for r in flattened))}
    clips = []
    for index, (row, start) in enumerate(ordered):
        end = ordered[index + 1][1] if index + 1 < len(ordered) else duration
        if end <= start:
            continue
        shown = [by_field[earlier[0]] for earlier, _t in ordered[:index + 1]
                 if earlier[0] in by_field]
        path = _draw_compare_table(names, shown, size,
                                   output_dir / f"compare-table-{index}.png")
        if path is None:
            continue
        clips.append(
            ImageClip(str(path), transparent=True)
            .set_start(start).set_duration(end - start).set_position((0, 0))
        )
    return clips


# What counts as the narration "getting to" each spec. The value's own
# leading number is the strongest signal ("690 hp" in the table, "690
# horsepower" in the script), with the unit words as a fallback for a beat
# that gives the figure in words or a different format.
SPEC_TABLE_CUES = {
    "horsepower": r"\bhorsepower\b|\bhp\b|\bbhp\b",
    "torque": r"\btorque\b|lb\s?-?\s?ft|pound-feet|\bnm\b",
    "zero_to_sixty": r"0\s?-\s?60|zero to sixty|to sixty|\bsixty\b",
    "redline": r"\bredline[sd]?\b|\brpm\b|\brevs?\s+to\b|\brev limit",
    "engine": r"\bengine\b|\bv\s?-?\s?(6|8|10|12)\b|flat-six|straight-six|inline|turbo|supercharg|litre|liter|\b\d\.\d\s?l\b",
    "price": r"\$|\bmsrp\b|\bprice[ds]?\b|\bcost\b|\btrades?\b|\bsold\b|\bwindow sticker\b",
}


def _spec_reveal_times(rows, scenes, boundaries, duration):
    """When each spec row should appear, in reveal order.

    A row belongs to the moment the narration actually reaches its number:
    the first scene whose narration states that figure, or failing that
    mentions the thing by name. The table used to arrive whole in the first
    frame, which gave away every number before a word was said about any of
    them. Rows nothing in the script ever touches are spread across what is
    left of the video rather than dropped -- the table exists precisely so
    the viewer gets the numbers the narration skipped.
    """
    if not rows:
        return []
    timed, unmatched = [], []
    for field, title, value in rows:
        number = re.search(r"\d[\d,.]*", value)
        patterns = [re.escape(number.group(0))] if number else []
        patterns.append(SPEC_TABLE_CUES.get(field, ""))
        pattern = "|".join(part for part in patterns if part)
        hit = None
        for scene, (start, _end) in zip(scenes, boundaries):
            if pattern and re.search(pattern, str(scene.get("narration") or ""), re.I):
                hit = start
                break
        (timed if hit is not None else unmatched).append(((field, title, value), hit))
    timed.sort(key=lambda item: item[1])
    ordered = [(row, time) for row, time in timed]
    # Whatever the script never mentions trails the rest, evenly spaced over
    # the remaining runtime so the last one is still on screen long enough
    # to read rather than flashing up at the final frame.
    if unmatched:
        first_free = max((time for _row, time in ordered), default=0.0)
        tail = max(duration - first_free, 0.0)
        step = tail / (len(unmatched) + 1)
        for index, (row, _none) in enumerate(unmatched, start=1):
            ordered.append((row, first_free + step * index))
    return ordered


def _spec_table_clips(key_specs, size, output_dir, duration, scenes, boundaries):
    """The spec table, built up one row at a time as the narration reaches
    each number, as a stack of cumulative overlays.

    Each step is its own clip covering the span until the next reveal, so a
    new row appearing never redraws the rows already on screen -- the same
    reason the photo band is layered rather than recomposited.
    """
    ordered = _spec_reveal_times(_spec_rows(key_specs), scenes, boundaries, duration)
    clips = []
    for index, (_row, start) in enumerate(ordered):
        end = ordered[index + 1][1] if index + 1 < len(ordered) else duration
        if end <= start:
            continue
        path = _draw_spec_table([row for row, _t in ordered[:index + 1]], size,
                                output_dir / f"spec-table-{index}.png")
        if path is None:
            continue
        clips.append(
            ImageClip(str(path), transparent=True)
            .set_start(start).set_duration(end - start).set_position((0, 0))
        )
    return clips


# How far down the frame a comparison's picture band may reach.
#
# A single car's photo is one picture in a 0.61 stack and the band below
# it is empty white down to the spec table. Three cars share that same
# band, a third of it each, and a car in a third of it is small: the
# cars measured about 145 pixels tall on a 1920-pixel frame. A
# comparison takes the empty space instead, and its caption moves down
# with it.
COMPARE_TOP_STACK_RATIO = 0.69


def _media_zone_geometry(size, top_stack=None):
    """Pixel geometry for the headline/media/caption stack.

    Returns (headline_center_y, media_box, caption_center_y) where
    media_box is (x, y, w, h) -- the inset box the car media is fit and
    centered into, leaving a visible margin on every edge instead of
    spanning the full band.
    """
    headline_h = size[1] * HEADLINE_ZONE_RATIO
    caption_h = size[1] * CAPTION_ZONE_RATIO
    band_h = size[1] * (top_stack or TOP_STACK_RATIO) - headline_h - caption_h
    media_w = size[0] * (1 - 2 * MEDIA_INSET_RATIO)
    media_h = band_h * (1 - 2 * MEDIA_INSET_RATIO)
    media_x = (size[0] - media_w) / 2
    media_y = headline_h + band_h * MEDIA_INSET_RATIO
    headline_center_y = headline_h / 2
    caption_center_y = headline_h + band_h + caption_h / 2
    return headline_center_y, (media_x, media_y, media_w, media_h), caption_center_y


def _narrator_segments(manifest, sprites, duration):
    """Build the (start, end, pose, sprite_file) list for one merged mouth/
    pose/blink timeline -- split out from _narrator_track so the pose-change
    detection driving crossfades (see _narrator_track) has a plain list to
    walk instead of re-deriving it from clips."""
    mouth_timeline = list(manifest.get("mouth_timeline") or [])
    if not mouth_timeline:
        mouth_timeline = [{"start": 0, "end": duration, "mouth": "closed"}]
    elif mouth_timeline[-1]["mouth"] == "closed":
        # A nicer closing beat than trailing off on a flat mouth -- the
        # last silence in the clip is almost always the sign-off pause.
        mouth_timeline[-1] = {**mouth_timeline[-1], "mouth": "smile"}
    mouth_intervals = [(entry["start"], entry["end"], entry["mouth"]) for entry in mouth_timeline]

    pose_intervals = _pose_intervals(manifest, duration)
    tween_intervals = _pose_tween_intervals(pose_intervals, mouth_intervals, sprites)
    blink_intervals = _blink_intervals(duration)
    look_intervals = _look_intervals(duration)
    wobble_intervals = _wobble_intervals(duration)
    emphasis_intervals = _emphasis_intervals(manifest, duration)
    boundaries = _merged_boundaries(
        [mouth_intervals, pose_intervals, tween_intervals, blink_intervals,
         look_intervals, wobble_intervals, emphasis_intervals],
        duration,
    )

    segments = []
    for start, end in zip(boundaries, boundaries[1:]):
        if end - start < 0.005:
            continue
        mid = (start + end) / 2
        mouth = _value_at(mouth_intervals, mid, "closed")
        pose = _value_at(pose_intervals, mid, POSE_CYCLE[0])
        wobble = _value_at(wobble_intervals, mid, WOBBLE_CYCLE[0])
        brows = "raised" if _value_at(emphasis_intervals, mid, None) else "neutral"
        # A blink briefly overrides whichever look-direction is showing,
        # same as the interactive rig -- the two are independent clocks
        # that both drive eye shape, so one has to take priority when they
        # overlap rather than fighting over the sprite.
        eyes = "blink" if _value_at(blink_intervals, mid, None) else _value_at(look_intervals, mid, "open")
        # An in-between frame wins over the pose's own still: it is the
        # same face (closed mouth, open eyes, neutral brows, which is what
        # the merged timeline resolves to in a speech pause anyway) with
        # the arms caught mid-travel.
        tween_file = _value_at(tween_intervals, mid, None)
        sprite_file = tween_file or (
            sprites["sprites"].get(f"{mouth}_{eyes}_{brows}_{pose}_{wobble}")
            or sprites["sprites"].get(f"{mouth}_{eyes}_{brows}_{pose}")
            or sprites["sprites"].get(f"{mouth}_{eyes}_{brows}")
            or sprites["sprites"].get(f"{mouth}_{eyes}")
        )
        if not sprite_file:
            continue
        segments.append({
            "start": start, "end": end, "pose": pose,
            "sprite": sprite_file, "tween": bool(tween_file),
        })
    return segments


def _apply_pose_transition_motion(clip, seg_duration, transition_in, transition_out, in_direction, out_direction):
    """Layer a small scale + horizontal shift on top of the pose crossfade
    (see POSE_TRANSITION_LEAN_PX above for why the crossfade alone isn't
    enough). The incoming edge pops in slightly oversized and settles to
    its own pose's lean direction; the outgoing edge winds up a little
    toward whichever pose is taking over. Centered around the sprite's own
    midpoint (not its top-left corner) so it reads as the character
    shifting weight, not the image growing from a corner."""
    base_w, base_h = clip.size

    def scale_at(t):
        if transition_in > 0.01 and t < transition_in:
            return 1.0 + POSE_TRANSITION_POP_SCALE * (1 - t / transition_in)
        if transition_out > 0.01 and t > seg_duration:
            return 1.0 + POSE_TRANSITION_WINDUP_SCALE * (t - seg_duration) / transition_out
        return 1.0

    def offset_at(t):
        if transition_in > 0.01 and t < transition_in:
            return -in_direction * POSE_TRANSITION_LEAN_PX * (1 - t / transition_in)
        if transition_out > 0.01 and t > seg_duration:
            return out_direction * POSE_TRANSITION_LEAN_PX * 0.5 * (t - seg_duration) / transition_out
        return 0.0

    def position_at(t):
        scale = scale_at(t)
        return (base_w * (1 - scale) / 2 + offset_at(t), base_h * (1 - scale) / 2)

    return clip.resize(scale_at).set_position(position_at)


def _narrator_track(manifest, sprites, size, duration):
    """One ImageClip per merged mouth/pose/blink segment, sprite-swapped,
    with a short crossfade wherever the *pose* changes (sentence to
    sentence) so that switch reads as a transition into the new stance --
    mouth/blink changes within the same pose stay instant cuts, since
    crossfading those would blur the lipsync."""
    # Capped a bit under the full bottom-half height (not the full
    # 1-TOP_STACK_RATIO) -- filling that whole band left the stat table with
    # no natural gap above the character's head to sit in at all.
    max_h = int(size[1] * (1 - TOP_STACK_RATIO) * NARRATOR_MAX_HEIGHT_RATIO)
    segments = _narrator_segments(manifest, sprites, duration)

    if not segments:
        fallback = next(iter(sprites["sprites"].values()))
        track = ImageClip(str(SPRITES_DIR / fallback)).set_duration(duration)
        return _fit_content(track, (size[0], max_h))

    clips = []
    frame_size = None
    for index, seg in enumerate(segments):
        seg_duration = seg["end"] - seg["start"]
        next_seg = segments[index + 1] if index + 1 < len(segments) else None
        prev_seg = segments[index - 1] if index > 0 else None
        # The *outgoing* clip needs to keep playing through the overlap
        # window so there's something for the next clip to fade in over --
        # extending its own duration into that window (not just starting
        # the next clip early) is what actually avoids a blank gap where
        # the character flashes out of existence mid-transition.
        transition_out = (
            min(POSE_TRANSITION_SECONDS, seg_duration * 0.4)
            if next_seg and next_seg["pose"] != seg["pose"] else 0.0
        )
        tweened_in = bool(prev_seg and prev_seg.get("tween"))
        transition_in = (
            min(POSE_TRANSITION_SECONDS, seg_duration * 0.4)
            if prev_seg and seg["pose"] != prev_seg["pose"] else 0.0
        )
        if tweened_in:
            # The in-between frames already did the moving, and the last of
            # them sits within a few percent of this pose -- a long blend
            # plus the staged pop/lean below would only smear a motion that
            # already landed, so this shrinks to a seam-hider.
            transition_in = min(transition_in, POSE_TRANSITION_SEAM_SECONDS)
        clip = ImageClip(str(SPRITES_DIR / seg["sprite"])).set_duration(seg_duration + transition_out)
        # Captured from the raw, unwrapped clip -- resize() below makes a
        # clip's own reported size time-varying, so grabbing it after
        # wrapping (and specifically off segments[0], which is exactly the
        # clip CompositeVideoClip's frame size was read from before) would
        # silently break the composite's canvas size.
        if frame_size is None:
            frame_size = clip.size
        if not tweened_in and (transition_in > 0.01 or transition_out > 0.01):
            clip = _apply_pose_transition_motion(
                clip, seg_duration, transition_in, transition_out,
                POSE_LEAN_DIRECTION.get(seg["pose"], 0),
                POSE_LEAN_DIRECTION.get(next_seg["pose"], 0) if next_seg else 0,
            )
        if transition_in > 0.01:
            clip = clip.crossfadein(transition_in)
        # Anchored to the segment's own start rather than a running total:
        # sub-5ms segments are skipped above, and advancing a cursor by
        # each kept segment's length silently slid every later segment
        # earlier by however much had been dropped -- which the extra
        # boundaries the in-between frames introduce make much easier to
        # hit.
        clips.append(clip.set_start(seg["start"]))

    track = CompositeVideoClip(clips, size=frame_size).set_duration(duration)
    return _fit_content(track, (size[0], max_h))


_WORD_NORM_RE = re.compile(r"[^a-z0-9]")


def _find_word_index(word_timeline, expected_index, target_word, window=6):
    """Re-anchor to the nearest real match of target_word around
    expected_index, instead of trusting pure cumulative word-count
    advancement -- a single decimal/number earlier in the script tokenizing
    differently in Whisper's output than a plain text split (e.g.
    "5.0-liter" coming back as several separate word entries) shifts every
    later scene's boundary by however many words it was off by, and that
    drift compounds scene over scene. Searching a small window around
    where the word "should" be and snapping to an actual text match resets
    that drift at every scene instead of carrying it forward indefinitely
    -- this is the fix for a rival car's photo still landing a couple
    seconds late several scenes into the video."""
    target_norm = _WORD_NORM_RE.sub("", target_word.lower())
    if not target_norm:
        return expected_index
    for offset in range(window + 1):
        for idx in (expected_index + offset, expected_index - offset):
            if 0 <= idx < len(word_timeline):
                candidate = _WORD_NORM_RE.sub("", str(word_timeline[idx].get("word") or "").lower())
                if candidate == target_norm:
                    return idx
    return expected_index


def _scene_time_boundaries(scenes, word_timeline, duration):
    """Real per-scene (start, end) times, one per scene, derived from each
    scene's own "narration" word span walked cumulatively against the
    actual word_timeline -- not an even split of total duration, which has
    no relation to how long each scene's beat actually took to say (that
    mismatch is why a named rival car's photo could show up at the end of
    the video instead of during the sentence that names it, and why
    headlines drifted out of sync with their own beat).

    The cut between two scenes lands at the midpoint of the pause between
    the first scene's last word and the second's first word (mirroring
    _sentence_boundaries_from_pauses), not simply at the previous scene's
    end -- assigning a whole silent gap entirely to whichever scene comes
    next would still leave a rival scene's display window starting long
    before it's actually spoken, just less extremely than an even split.

    Falls back to an even split only when there's no real word_timeline to
    walk (estimated caption timing).
    """
    if not scenes:
        return []
    if not word_timeline:
        # Proportional to what each scene has to say, not an equal share.
        # A seven-word closing question does not take as long as a
        # twenty-eight-word opening, and giving them the same slice puts
        # every picture after the first one late.
        counts = [max(1, len(str(scene.get("narration") or "").split())) for scene in scenes]
        total = sum(counts)
        spans, elapsed = [], 0.0
        for count in counts:
            share = duration * count / total
            spans.append((elapsed, elapsed + share))
            elapsed += share
        return spans

    spans = []
    word_index = 0
    for scene in scenes:
        scene_words = str(scene.get("narration") or "").split()
        word_count = len(scene_words)
        if scene_words:
            word_index = _find_word_index(word_timeline, word_index, scene_words[0])
        chunk = word_timeline[word_index:word_index + word_count]
        if chunk:
            spans.append((float(chunk[0]["start"]), float(chunk[-1]["end"])))
        else:
            # Ran out of real words: the transcript did not account for
            # the whole script. Repeating the previous scene's span here
            # is what froze the pictures -- one build showed a pickup
            # while the narration moved on to a Lexus and then a
            # Porsche. Left unknown and filled in below instead.
            spans.append(None)
        word_index += word_count

    # Whatever the transcript could not reach, spread across what is left
    # of the runtime in proportion to how much each of those scenes has
    # to say. Most of the video stays timed to the voice; only the tail
    # it could not hear is estimated.
    if any(span is None for span in spans):
        timed = [span for span in spans if span is not None]
        elapsed = timed[-1][1] if timed else 0.0
        missing = [index for index, span in enumerate(spans) if span is None]
        counts = [max(1, len(str(scenes[index].get("narration") or "").split()))
                  for index in missing]
        remaining = max(0.5, duration - elapsed)
        total = sum(counts)
        for index, count in zip(missing, counts):
            share = remaining * count / total
            spans[index] = (elapsed, elapsed + share)
            elapsed += share

    cut_points = [0.0]
    for (_, prev_end), (next_start, _) in zip(spans, spans[1:]):
        cut_points.append(prev_end + (next_start - prev_end) / 2 if next_start > prev_end else prev_end)
    cut_points.append(duration)
    return list(zip(cut_points, cut_points[1:]))


# How far the named car's band lifts, as a share of its own height, and
# how long the lift takes. Enough to catch the eye on a phone, not enough
# to look like a fault.
BAND_LIFT_RATIO = 0.085
BAND_LIFT_SECONDS = 0.55


def _band_motion(manifest, scenes, boundaries, word_timeline):
    """{scene index: {bands, cues}} - when each car is named out loud.

    Three cars stacked in one frame, and a sentence naming all three, is
    a picture the viewer has to match to the words by guessing. Lifting
    the band of the car being spoken about answers it while the sentence
    is still going.

    Only on the beats that show the whole row: a car alone on screen
    needs no pointing at.
    """
    names = [str(name) for name in ((manifest.get("compare_specs") or {}).get("cars") or [])]
    if len(names) < 2 or not word_timeline:
        return {}
    motion = {}
    for index, (scene, (start, end)) in enumerate(zip(scenes, boundaries)):
        if scene.get("focus") is not None:
            continue
        cues = {}
        for band, name in enumerate(names):
            target = _WORD_NORM_RE.sub("", name.lower())
            if not target:
                continue
            for word in word_timeline:
                spoken = _WORD_NORM_RE.sub("", str(word.get("word") or "").lower())
                if not spoken or spoken != target:
                    continue
                at = float(word.get("start") or 0.0)
                if start <= at < end:
                    # The first time it is named in this beat. Later
                    # mentions in the same sentence would read as a
                    # twitch rather than as an answer.
                    cues[band] = at - start
                    break
        if cues:
            motion[index] = {"bands": len(names), "cues": cues}
    return motion


def _lift_at(elapsed, cue, height):
    """How far this band sits above its resting place, in pixels."""
    if cue is None:
        return 0.0
    progress = (elapsed - cue) / BAND_LIFT_SECONDS
    if not 0.0 <= progress <= 1.0:
        return 0.0
    # Up and back down once, with the peak in the middle.
    return height * BAND_LIFT_RATIO * math.sin(math.pi * progress)


def _car_track(media_paths, box_size, duration, boundaries=None, band_motion=None):
    """Renders the car media into a box of exactly box_size -- the caller
    positions that box within the inset media band (see
    _media_zone_geometry), so this only needs to fit/center content and
    animate it within its own bounds. `boundaries`, one (start, end) pair
    per media item, times each item to when its own scene is actually
    spoken; an even split across `duration` is only a fallback for when
    real timing isn't available."""
    box_w, box_h = box_size
    if not media_paths:
        return ColorClip(size=(box_w, box_h), color=(255, 255, 255)).set_duration(duration)

    if not boundaries or len(boundaries) != len(media_paths):
        per_media = max(1.0, duration / len(media_paths))
        boundaries = [(i * per_media, (i + 1) * per_media) for i in range(len(media_paths))]

    clips = []
    for index, path in enumerate(media_paths):
        seg_start, seg_end = boundaries[index]
        per_media = max(0.5, seg_end - seg_start)
        path = Path(path)
        if path.suffix.lower() in {".mp4", ".mov", ".webm"}:
            raw = VideoFileClip(str(path))
            clip = raw.subclip(0, min(per_media, raw.duration))
        else:
            clip = ImageClip(str(path)).set_duration(per_media)
        fitted = _fit_content(clip, (box_w, box_h))
        # Small vertical float prevents stills from looking pinned in place;
        # the first car also enters from the left like the format reference.
        base_x = (box_w - fitted.w) / 2
        base_y = (box_h - fitted.h) / 2
        moving = fitted.set_position(lambda t, i=index, x=base_x, y=base_y: (
            x - max(0, 1 - t / 0.55) * box_w if i == 0 else x,
            y + 4 * math.sin(t * 1.7),
        ))
        layers = [ColorClip(size=(box_w, box_h), color=(255, 255, 255)).set_duration(per_media)]
        motion = (band_motion or {}).get(index)
        if motion and motion.get("bands", 0) > 1 and fitted.h > motion["bands"]:
            # The stacked frame cut into one strip per car, so the car
            # being named can move without the others. Equal strips: the
            # bands are equal by construction, and each strip carries its
            # own band plus a sliver of the gap under it.
            count = motion["bands"]
            for band in range(count):
                top = round(fitted.h * band / count)
                bottom = round(fitted.h * (band + 1) / count)
                strip = fitted.crop(y1=top, y2=bottom).set_duration(per_media)
                layers.append(strip.set_position(
                    lambda t, i=index, x=base_x, y=base_y, o=top, h=bottom - top,
                    cue=motion["cues"].get(band): (
                        x - max(0, 1 - t / 0.55) * box_w if i == 0 else x,
                        y + o + 4 * math.sin(t * 1.7) - _lift_at(t, cue, h),
                    )))
        else:
            layers.append(moving)
        clips.append(CompositeVideoClip(layers, size=(box_w, box_h)).set_duration(per_media))

    track = concatenate_videoclips(clips, method="compose")
    # concatenate_videoclips' total can drift slightly from `duration`
    # (per-media rounding, a short final source clip) -- clamp explicitly
    # so the car track and narrator track never fall out of sync.
    return track.set_duration(duration)


def _apply_body_sway(clip):
    """Smooth, continuous idle lean -- a per-frame rotation instead of
    baking several lean angles into discrete sprites, which read as a
    jerky snap between pictures rather than a smooth sway."""
    def angle(t):
        return BODY_SWAY_DEGREES * math.sin(2 * math.pi * t / BODY_SWAY_PERIOD_SECONDS)
    return clip.rotate(angle, expand=False)


def _traffic_light_image(width, height, lit_count):
    """A small red/yellow/green light stack -- lit_count lights glow (from
    the top down) with the rest dim, like a drag-strip "Christmas tree"."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, width - 1, height - 1], radius=width * 0.2, fill=(25, 25, 25, 235))
    dim = [(90, 20, 20, 255), (95, 80, 10, 255), (15, 70, 25, 255)]
    lit = [(255, 40, 40, 255), (255, 205, 40, 255), (50, 230, 70, 255)]
    bulb_d = width * 0.66
    gap = (height - 3 * bulb_d) / 4
    for i in range(3):
        color = lit[i] if i < lit_count else dim[i]
        x0 = (width - bulb_d) / 2
        y0 = gap + i * (bulb_d + gap)
        draw.ellipse([x0, y0, x0 + bulb_d, y0 + bulb_d], fill=color)
    return np.array(img)


def _generate_checkered_flag_image(width, height):
    """A small black/white checkerboard marker for the drag-strip finish
    line -- procedural so it doesn't need a real flag asset."""
    cols, rows = 4, 10
    cell_w = max(1, width // cols)
    cell_h = max(1, height // rows)
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for row in range(rows):
        for col in range(cols):
            if (row + col) % 2 == 0:
                x0, y0 = col * cell_w, row * cell_h
                draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], fill=(20, 20, 20, 235))
            else:
                x0, y0 = col * cell_w, row * cell_h
                draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], fill=(245, 245, 245, 235))
    return np.array(img)


def _generate_winner_badge_image(diameter):
    """A soft green glow halo to drop behind the winning car once it
    crosses the finish line -- same radial-falloff approach as the smoke
    puff, just green instead of gray, so it reads as a "winner" highlight
    rather than more exhaust."""
    yy, xx = np.mgrid[0:diameter, 0:diameter]
    center = diameter / 2
    dist = np.sqrt((xx - center) ** 2 + (yy - center) ** 2) / center
    alpha = (np.clip(1.0 - dist, 0, 1) ** 1.4 * 200).astype(np.uint8)
    rgb = np.zeros((diameter, diameter, 3), dtype=np.uint8)
    rgb[..., 1] = 230
    rgb[..., 0] = 60
    return np.dstack([rgb, alpha])


# How much lower one end of the silhouette has to be than the other before
# the measurement is trusted over the reviewer's answer.
FACING_MARGIN = 1.12


def _measured_facing(path):
    """Which way a background-removed car cutout points, measured.

    The reviewer is asked this question very explicitly and still gets it
    wrong: in run #184 it called both race cars "left" when both plainly
    pointed right, so both were flipped and both raced away from the finish
    line. A car's nose end is lower than its tail end, and these are cutouts
    with an alpha channel, so the silhouette answers it directly.

    Returns "left"/"right", or None when the ends are too close to call --
    in which case the reviewer's answer stands.
    """
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source)
            if image.mode not in ("RGBA", "LA", "P"):
                return None
            alpha = np.asarray(image.convert("RGBA"))[..., 3] > 40
    except (OSError, ValueError):
        return None
    columns = np.where(alpha.any(axis=0))[0]
    if columns.size < 8:
        return None
    x0, width = columns[0], columns[-1] - columns[0]
    if width < 8:
        return None

    def end_height(low, high):
        span = alpha[:, int(x0 + width * low):int(x0 + width * high)]
        return float(span.sum(axis=0).mean()) if span.size else 0.0

    left, right = end_height(0.0, 0.18), end_height(0.82, 1.0)
    if not left or not right:
        return None
    if max(left, right) / min(left, right) < FACING_MARGIN:
        return None
    return "left" if left < right else "right"


def _drag_race_lane_clip(
    path, facing_direction, car_width, y_center, start_x, finish_x,
    seg_start, total_duration, countdown_duration, arrival_time,
):
    """One car's clip for _drag_race_track -- sits at the start line during
    the countdown, then moves left-to-right, covering the *full* lane over
    its own real arrival_time (each car gets its own, not a shared race
    clock), then holds parked at finish_x for whatever's left of
    total_duration (the celebration buffer) so the winner is clearly
    parked at the line rather than still appearing to move. A real gap
    between the two cars' arrival_time is what actually reads as one car
    being faster -- capping how *far* the slower one travels in the same
    time read as barely trailing even for a real, meaningful gap.
    `set_start(seg_start)` makes moviepy pass this clip *local* time
    (0 at seg_start) into position().

    The cutout is flipped horizontally whenever the AI-reviewed
    facing_direction says the car's nose points left in its own photo --
    left-to-right travel means the nose has to point right, or the car
    reads as racing backwards."""
    car = ImageClip(str(path)).resize(width=car_width)
    facing_direction = _measured_facing(path) or facing_direction
    if facing_direction == "left":
        # mirror_x flips the colour frames but leaves the clip's alpha mask
        # in its original orientation, so a background-removed cutout was
        # drawn mirrored *through an unmirrored silhouette* -- the car came
        # out looking like it had never been flipped, which is why the rival
        # raced backwards away from the finish line. The mask has to be
        # mirrored explicitly alongside it.
        mask = car.mask
        car = car.fx(vfx.mirror_x)
        if mask is not None:
            car.mask = mask.fx(vfx.mirror_x)
    car_w, car_h = car.size
    travel = finish_x - start_x - car_w

    def position(local_t):
        race_t = local_t - countdown_duration
        if race_t <= 0:
            return (start_x, y_center - car_h / 2)
        progress = min(1.0, race_t / arrival_time) if arrival_time else 1.0
        return (start_x + travel * progress, y_center - car_h / 2)

    return car.set_duration(total_duration).set_start(seg_start).set_position(position)


def _drag_race_track(
    main_cutout_path, rival_cutout_path, main_facing, rival_facing, main_hp, rival_hp,
    main_quarter_mile, rival_quarter_mile, size, seg_start, seg_end, lane_band=None,
):
    """Two small side-profile cutouts drag-racing left-to-right in their
    own lane -- above the narrator, never crossing it -- during a
    horsepower/quarter-mile comparison beat, led in by a one-second-per-
    light countdown. Both cars cover the whole lane, but each arrives at
    its own real (or hp-derived fallback) time -- see _race_arrival_times
    -- so a genuine quarter-mile gap actually reads as one, not just a
    photo-finish shuffle. The beat is expected to already carry its own
    dedicated silent window (see race_reserved_seconds/single_car_short's
    audio splice), but if seg_duration comes in shorter than the race
    actually needs -- e.g. no splice happened -- everything is scaled down
    proportionally to fit rather than overflowing the beat. A checkered
    flag marks the finish line, and the winner gets a green glow the
    instant it parks there, so which car actually won is never ambiguous."""
    if not main_cutout_path or not rival_cutout_path:
        return [], []
    if not Path(main_cutout_path).exists() or not Path(rival_cutout_path).exists():
        return [], []
    seg_duration = seg_end - seg_start
    if seg_duration <= 0.5:
        return [], []
    width, height = size

    use_countdown = seg_duration >= RACE_MIN_SECONDS_FOR_COUNTDOWN
    countdown_duration = RACE_COUNTDOWN_STEPS * RACE_COUNTDOWN_STEP_SECONDS if use_countdown else 0.0
    main_arrival, rival_arrival = _race_arrival_times(main_hp, rival_hp, main_quarter_mile, rival_quarter_mile)
    race_duration = max(main_arrival, rival_arrival)
    # The beat is expected to already carry its own dedicated pause (see
    # race_reserved_seconds), sized for exactly this countdown + race +
    # celebration -- but if seg_duration comes in shorter than that (no
    # splice happened), squeeze just the race itself down to fit whatever's
    # left after the countdown, keeping countdown_duration untouched since
    # the countdown-light clips below are timed off the same fixed
    # RACE_COUNTDOWN_STEP_SECONDS constant, not this variable.
    available_for_race = max(0.1, seg_duration - countdown_duration)
    if race_duration > available_for_race:
        scale = available_for_race / race_duration
        main_arrival *= scale
        rival_arrival *= scale
        race_duration = max(main_arrival, rival_arrival)
    # A slice of the scene is held back as a celebration buffer -- the
    # race itself finishes early enough that the winner can sit parked at
    # the line, badge lit, before the beat ends -- instead of the two cars
    # visibly still moving (or arriving) right as the scene cuts away.
    celebration = min(RACE_CELEBRATION_SECONDS, max(0.0, seg_duration - countdown_duration - race_duration))
    total_duration = countdown_duration + race_duration + celebration
    main_wins = main_arrival <= rival_arrival

    car_width = width * RACE_CAR_WIDTH_RATIO
    lane_inset = width * RACE_LANE_INSET_RATIO
    start_x = lane_inset
    finish_x = width - lane_inset
    # Both lanes sit *above* the top-stack boundary (never below it, where
    # the narrator's own bounding box starts) -- subtracting the gap from
    # narrator_top instead of adding it is what actually keeps the cars
    # clear of the character, since the two zones share that same y=960
    # line with no natural gap of their own.
    if lane_band:
        # A strip reserved inside the photo band, between the main photo and
        # the close-ups (see RACE_STRIP_RATIO). The lanes used to be pinned
        # to TOP_STACK_RATIO, which stopped being the bottom of the photo
        # area when that band grew -- run #170 put a car and a checkered flag
        # straight across the tile row.
        band_top, band_height = lane_band
        rival_y = band_top + band_height * 0.12
        main_y = band_top + band_height * 0.55
    else:
        narrator_top = height * TOP_STACK_RATIO
        lane_gap = height * RACE_LANE_GAP_RATIO
        main_y = narrator_top - lane_gap
        rival_y = narrator_top - lane_gap * 2.4

    car_clips = [
        _drag_race_lane_clip(
            main_cutout_path, main_facing, car_width, main_y, start_x, finish_x,
            seg_start, total_duration, countdown_duration, main_arrival,
        ),
        _drag_race_lane_clip(
            rival_cutout_path, rival_facing, car_width, rival_y, start_x, finish_x,
            seg_start, total_duration, countdown_duration, rival_arrival,
        ),
    ]

    light_clips = []
    sfx_clips = []
    if use_countdown:
        light_w = max(18, int(width * 0.035))
        light_h = int(light_w * 2.6)
        light_x = start_x
        light_y = (main_y + rival_y) / 2 - light_h / 2
        # Three one-second steps -- red, then +yellow, then +green (the
        # green step doubles as "go", with its own sfx) -- not a fast
        # flash: each light gets a full second, same as a real tree.
        for step in range(RACE_COUNTDOWN_STEPS):
            step_start = seg_start + step * RACE_COUNTDOWN_STEP_SECONDS
            light_image = _traffic_light_image(light_w, light_h, step + 1)
            light_clips.append(
                ImageClip(light_image)
                .set_start(step_start).set_duration(RACE_COUNTDOWN_STEP_SECONDS).set_position((light_x, light_y))
            )
            is_go_step = step == RACE_COUNTDOWN_STEPS - 1
            sfx_clip = _sfx_clip(COUNTDOWN_GO_SFX if is_go_step else COUNTDOWN_SFX, step_start, COUNTDOWN_SFX_VOLUME)
            if sfx_clip is not None:
                sfx_clips.append(sfx_clip)

    # The finish line itself -- a checkered marker spanning both lanes, up
    # for the whole race so there's always a visible destination, not just
    # two cars racing toward an unmarked edge of the screen.
    flag_w = max(14, int(width * 0.03))
    flag_h = int(abs(rival_y - main_y) + car_width * 0.4)
    flag_x = finish_x - flag_w
    flag_y = min(main_y, rival_y) - car_width * 0.2
    flag_clip = (
        ImageClip(_generate_checkered_flag_image(flag_w, flag_h))
        .set_start(seg_start).set_duration(total_duration).set_position((flag_x, flag_y))
    )

    # What the race is actually measuring, printed on the finish line. The
    # cars run their published quarter-mile times, which do not have to
    # agree with the horsepower the narration is quoting: run #202 said "700
    # horsepower surpasses the Huracan's 630" while the Huracan won, because
    # it runs 10.3 to the Porsche's 10.5. The race was right and the video
    # looked like it contradicted itself, so the times are now on screen.
    race_label_clip = None
    if main_quarter_mile and rival_quarter_mile:
        label = f"1/4 MILE  {main_quarter_mile:g}s  vs  {rival_quarter_mile:g}s"
        label_path = Path(str(main_cutout_path)).parent / "_race-label.png"
        label_font = _font(max(18, int(width * 0.026)))
        label_img = Image.new("RGBA", (width, int(width * 0.05)), (0, 0, 0, 0))
        label_draw = ImageDraw.Draw(label_img)
        label_draw.text((width / 2, label_img.height / 2), label, font=label_font,
                        fill=(*ACCENT_COLOR, 255), anchor="mm")
        label_img.save(label_path)
        race_label_clip = (
            ImageClip(str(label_path), transparent=True)
            .set_start(seg_start).set_duration(total_duration)
            .set_position((0, int(max(main_y, rival_y) + car_width * 0.45)))
        )

    # A green glow behind the winning car, timed to switch on exactly when
    # it parks at the finish line, so which car actually won never comes
    # down to "they looked like they finished together."
    winner_y = main_y if main_wins else rival_y
    winner_arrival = min(main_arrival, rival_arrival)
    badge_diameter = car_width * 0.9
    badge_start = seg_start + countdown_duration + winner_arrival
    badge_clip = (
        ImageClip(_generate_winner_badge_image(int(badge_diameter)))
        .set_start(badge_start).set_duration(max(0.1, total_duration - countdown_duration - winner_arrival))
        .set_position((finish_x - car_width - (badge_diameter - car_width) / 2, winner_y - badge_diameter / 2))
    )

    # Cars stay last in the list: they are the layer everything else sits
    # behind, and callers index them from the end.
    label_clips = [race_label_clip] if race_label_clip is not None else []
    return [flag_clip, *light_clips, *label_clips, badge_clip, *car_clips], sfx_clips


def _progress_bar_track(size, duration):
    """A thin bar along the very top edge that fills left-to-right over the
    video's real duration -- a subtle "how much is left" cue."""
    width, _ = size

    def make_frame(t):
        frame = np.zeros((PROGRESS_BAR_HEIGHT_PX, width, 3), dtype=np.uint8)
        filled = int(width * min(1.0, max(0.0, t / duration))) if duration else width
        if filled > 0:
            frame[:, :filled] = PROGRESS_BAR_COLOR
        return frame

    return VideoClip(make_frame, duration=duration).set_position((0, 0))


# Silence added here, after the narration stops and before the video does.
#
# Deliberately tiny, because it is no longer what gives the ending its beat.
# single_car_short pads the narration itself, to a measured gap after the
# last spoken word -- it has the word timeline and so knows where the voice
# actually stops. This pad used to add 0.6s on top of that, and the two
# stacked: the Corvette build ended on 1.05s of silence over a frozen
# picture, which reads as the video having run out rather than finished.
#
# What is still needed here is only the technical part. The clip's duration
# comes from this file, so its last samples have to be real zeros: asked for
# audio at the exact end of an mp3, moviepy's reader hands back whatever its
# decoder still holds rather than silence -- voiced, around 130 Hz with
# harmonics at 260 and 380, at nearly full speech level. On the Ford GT
# build that was an audible blip right as the picture ended, a sound shaped
# like the voice that never says a word. Rewriting to WAV with any pad at
# all fixes that; the length of the pad was never the cure.
END_PAD_SECONDS = 0.08

# The closing word used to stop at full level and the file end a beat
# later, which is what "it cuts too quickly" sounds like: there is already
# silence after the voice, but the voice itself falls off a cliff. So the
# whole mix is taken down gradually over the last END_FADE_SECONDS.
#
# Sized against the silence that is already there, not by taste. The beat
# after the last word is MIN_TAIL_SILENCE + END_PAD_SECONDS, 0.53s, padded
# upstream where the word timeline knows when the voice actually stops. A
# fade of 0.65 therefore reaches 0.12s back into the closing word and
# leaves its last sample at about 82% of level -- a word trailing off
# rather than one being ducked -- and spends the rest of itself decaying
# through silence that was being held anyway.
#
# Do not add more silence to fade into. There already is some, and a
# second beat on top of it is a bug this pipeline has shipped before: the
# Corvette build ended on 1.05s of held frame and read as the file running
# out, which is the same complaint from the other direction.
END_FADE_SECONDS = 0.65


# The channel mark, bottom left. It used to ride on the narrator's chest,
# where it competed with the car print and vanished whenever a shot cropped
# to his head. In the corner it is on screen for the whole video and never
# moves out of frame.
CHANNEL_MARK = "narrator/channel-mark.png"
CHANNEL_MARK_WIDTH = 0.11       # of the frame's width
CHANNEL_MARK_LEFT = 0.035       # of the frame's width
# Tighter than the left margin, and measured rather than chosen: at 11% the
# mark's bounce peak clipped the bottom border of a full spec table. Sitting
# this low, nothing in the frame touches it at any point in a build.
CHANNEL_MARK_BOTTOM = 0.018     # of the frame's height
# A bounce rather than a bob: the mark falls to the floor and comes back up,
# so it reads as a physical thing settling in the corner instead of drifting.
CHANNEL_MARK_BOUNCE_PX = 14
CHANNEL_MARK_BOUNCE_SECONDS = 2.4


def _channel_mark_clip(size, duration):
    """The mark in the corner, bouncing gently, or None if it is missing."""
    path = Path(__file__).resolve().parents[2] / CHANNEL_MARK
    if not path.is_file():
        return None
    width, height = size
    mark_w = max(1, int(width * CHANNEL_MARK_WIDTH))
    image = Image.open(path).convert("RGBA")
    image = image.resize((mark_w, max(1, round(image.height * mark_w / image.width))),
                         Image.Resampling.LANCZOS)
    left = int(width * CHANNEL_MARK_LEFT)
    rest = height - int(height * CHANNEL_MARK_BOTTOM) - image.height

    def position(t):
        # abs(sin) leaves a cusp at the bottom of every cycle, which is what
        # makes a bounce look like a bounce rather than a float.
        phase = abs(math.sin(math.pi * t / CHANNEL_MARK_BOUNCE_SECONDS))
        return left, rest - CHANNEL_MARK_BOUNCE_PX * phase

    return (ImageClip(np.array(image))
            .set_duration(duration)
            .set_position(position))


def _narration_with_tail(audio_path, work_dir, tail_seconds):
    """A copy of the narration with `tail_seconds` of real silence on the end.

    Decoded to WAV rather than re-encoded: the whole point is that the tail
    contains zeros and not whatever an mp3 decoder has left in its
    filterbank. The original file is left alone -- it is an artifact the
    dashboard offers for download.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    padded = work_dir / "narration-padded.wav"
    try:
        subprocess.run(
            [os.environ.get("FFMPEG_BINARY", "ffmpeg"), "-y", "-i", str(audio_path),
             "-af", f"apad=pad_dur={max(0.0, float(tail_seconds)):.3f}",
             "-c:a", "pcm_s16le", str(padded)],
            check=True, capture_output=True, text=True,
        )
    except Exception as error:  # noqa: BLE001 - a build is worth more than a tail
        print(f"[narrator-video] Could not pad the narration tail ({error}); "
              "using the narration as recorded.", flush=True)
        return audio_path
    return padded


def render_narrator_video(car_media_paths, manifest, output_path):
    size = CANVAS
    output_path = Path(output_path)

    # The video used to end on the exact sample the narration did, so the
    # last word's decay was cut and the music stopped dead mid-fade. It read
    # as the file running out rather than the video finishing. The beat of
    # silence that makes the closing question land is padded onto the
    # narration upstream, where the last word's timestamp is known; see
    # END_PAD_SECONDS for why only a sliver is added here.
    audio_path = _narration_with_tail(Path(manifest["audio_path"]),
                                      output_path.parent, END_PAD_SECONDS)
    audio = AudioFileClip(str(audio_path))
    duration = audio.duration

    accent = accent_for(car_media_paths)
    # A comparison's pictures take the empty band above the spec table,
    # because three cars share one picture and each gets a third of it.
    headline_center_y, media_box, caption_center_y = _media_zone_geometry(
        size, COMPARE_TOP_STACK_RATIO if manifest.get("compare_specs") else None)
    media_x, media_y, media_w, media_h = media_box
    scenes = list(manifest.get("scenes") or [])
    word_timeline = list(manifest.get("word_timeline") or [])
    scene_boundaries = _scene_time_boundaries(scenes, word_timeline, duration)
    photo_cues = photo_story_timeline(manifest, scene_boundaries)

    # Explicit legacy selections retain their exporter. Otherwise use the
    # approved live rig, including in local builds without Actions inputs.
    renderer = os.environ.get("NARRATOR_RENDERER") or ("sprites" if os.environ.get("NARRATOR_SPRITES_DIR") else "v21")
    live_source = None
    if renderer == "v21":
        motion_plan = build_motion_plan(manifest, duration, scene_boundaries, size, fps=24,
                                        media_box=media_box)
        chest = chest_print_for(car_media_paths, output_path.parent / "_frames" / "narrator",
                                manifest.get("side_profile_media_path"))
        if chest:
            motion_plan["chest_car"] = str(chest)
        live_path, plan_path = render_live_narrator(motion_plan, output_path.parent / "_frames" / "narrator")
        live_source = VideoFileClip(str(live_path), has_mask=True, audio=False)
        narrator_positioned = live_source.set_duration(duration).set_position((0, 0))
        narrator_top_y = size[1] * motion_plan["safe_top"]
        manifest["narrator_render"] = {"version": "v21", "fps": 24,
            "shots": motion_plan["shots"], "gestures": motion_plan["gestures"],
            "safe_top": motion_plan["safe_top"], "continuous_motion": True}
    elif renderer == "sprites":
        sprites = _load_sprites_manifest()
        narrator_clip = _apply_body_sway(_narrator_track(manifest, sprites, size, duration))
        # Size and placement change per scene instead of staying pinned, which
        # read as a cutout pasted in one spot for the whole video. Scale and
        # position are driven per-frame off the shot table rather than baked in,
        # so the switch lands on the same scene boundary the car photo uses --
        # the character re-frames when the subject changes, not on its own clock.
        shot_intervals = _shot_intervals(scene_boundaries, duration)
        # Captured before the time-varying resize below, which makes a clip's
        # own reported w/h vary with t and so useless for positioning math.
        base_w, base_h = narrator_clip.w, narrator_clip.h

        def shot_at(t):
            return _value_at(shot_intervals, t, NARRATOR_SHOTS[0])

        def narrator_position(t):
            shot = shot_at(t)
            scaled_w = base_w * shot["height"]
            scaled_h = base_h * shot["height"]
            x = (size[0] - scaled_w) / 2 + size[0] * shot["x"]
            # Anchored so `bleed` of the character's height falls past the
            # bottom edge: a closer shot is framed by the frame itself rather
            # than by cropping the sprite, which is how the reference channel's
            # close-ups read (head and shoulders, body running off-screen).
            y = size[1] - scaled_h * (1 - shot["bleed"])
            return (x + 3 * math.sin(t * 1.15), y + 3 * math.sin(t * 1.65))

        narrator_positioned = (
            narrator_clip
            .resize(lambda t: shot_at(t)["height"])
            .set_position(narrator_position)
        )
        # The stat table is pinned above the character's head, which is no
        # longer a single value -- take the highest any shot puts it so the
        # table clears the character in every one of them rather than only the
        # shot that happened to be active when it was laid out.
        narrator_top_y = min(
            size[1] - base_h * shot["height"] * (1 - shot["bleed"])
            for shot in NARRATOR_SHOT_FRAMINGS
        )
    else:
        raise ValueError("NARRATOR_RENDERER must be v21 or sprites")
    # Worked out before the media track so the photo band can reserve a clear
    # lane for each one; the race runs RACE_WINDOW_SECONDS, which is long
    # enough to outlast the comparison scene and reach into the next
    # chapter's close-ups.
    race_windows = []
    for index, scene in enumerate(scenes):
        if scene.get("main_horsepower") is None or scene.get("rival_horsepower") is None:
            continue
        if index >= len(car_media_paths) or index >= len(scene_boundaries):
            continue
        seg_start = scene_boundaries[index][0]
        seg_end = min(duration, seg_start + RACE_WINDOW_SECONDS)
        # Stop the race at the end of its own chapter wherever that still
        # leaves a real race. A chapter reserves the lane for its *whole*
        # length, so a race spilling three seconds into the next chapter made
        # that chapter shrink its photos for its entire run -- in run #178 the
        # interior chapter overlapped by 3.1s of its 18s and paid for it with
        # tiles at 240x160 instead of 410x273.
        chapter_end = next((cue.get("chapter_end") for cue in photo_cues
                            if cue["start"] <= seg_start < cue["end"]), None)
        if chapter_end is not None and chapter_end - seg_start >= RACE_MIN_LANE_SECONDS:
            seg_end = min(seg_end, chapter_end)
        race_windows.append((seg_start, seg_end))

    detail_clips = []
    car_clip = None
    if photo_cues:
        car_clip, detail_clips, detail_diagnostics = build_photo_tracks(
            photo_cues, car_media_paths, output_path.parent, media_box, size, duration,
            output_path.parent / "_frames" / "photo-story", race_windows=race_windows)
        if car_clip is not None:
            manifest["photo_presentation"] = {"version": 2, "cues": photo_cues,
                "chapters": detail_diagnostics, "layout": "main-photo-over-closeup-tiles"}
    if car_clip is None:
        # Every chapter picture failed to build (all the photos were dead
        # links), so fall back to the ordinary one-photo-per-scene track
        # rather than shipping an empty media box.
        car_clip = _car_track(
            car_media_paths, (int(media_w), int(media_h)), duration, scene_boundaries,
            band_motion=_band_motion(manifest, scenes, scene_boundaries, word_timeline))
    car_positioned = car_clip.set_position((media_x, media_y))
    # A pop the instant each new car photo slides in, timed to the same
    # per-scene boundaries the photo itself uses -- not an even split,
    # which is exactly the "the rival's photo popped in a couple seconds
    # late" timing bug this whole boundary system exists to fix.
    pop_times = ([c["start"] for i, c in enumerate(photo_cues) if i == 0 or c.get("hero") != photo_cues[i-1].get("hero")]
                 if photo_cues else [start for start, _ in scene_boundaries])
    photo_pop_clips = [
        _sfx_clip(PHOTO_POP_SFX, start, PHOTO_POP_VOLUME, duration=duration - start)
        for start in pop_times if duration - start >= MIN_SFX_ROOM_SECONDS
    ]
    stat_tracker_clips = []
    if photo_cues:
        # Compact current-scene stats above the card; the cumulative scoreboard
        # would otherwise cover the focused image or the narrator's face.
        for index, (scene, (start, end)) in enumerate(zip(scenes, scene_boundaries)):
            stats = [f"{scene[label]}: {scene[value]}" for label, value in
                     (("stat_label", "stat_value"), ("stat_label_2", "stat_value_2"))
                     if scene.get(label) and scene.get(value) is not None]
            if stats:
                path = output_path.parent / "_frames" / f"photo-stat-{index}.png"
                # Centred in whatever gap is actually left between the
                # caption and the character, rather than a fixed 0.522 that
                # silently stops being right when the stack moves.
                stat_y = int((size[1] * TOP_STACK_RATIO + narrator_top_y) / 2)
                _caption_frame(size, " · ".join(stats), stat_y, path, font_size=32,
                               fill=accent)
                stat_tracker_clips.append(ImageClip(str(path)).set_start(start).set_duration(end-start))
    # No cumulative scoreboard any more. It anchored its bottom edge and grew
    # upward as rows were added, so every row shifted each time a new one
    # appeared -- which smeared into an unreadable stack of doubled labels
    # over a frame, and sat right above the spec table that already shows
    # horsepower, torque and engine. The per-scene stats above keep working;
    # this was only ever the fallback when a build had no photo cues.

    # The caption band sits below the picture, not on top of it -- distinct
    # from the headline band above the picture.
    caption_clips = [
        ImageClip(str(_caption_frame_path(output_path, text, start, int(caption_center_y), size)))
        .set_start(start).set_duration(end - start).set_position((0, 0))
        for text, start, end in _caption_timeline(manifest, duration)
    ]
    headline_clips = []
    typing_sfx_clips = []
    for index, scene in enumerate(scenes):
        headline = str(scene.get("headline") or "").strip()
        if not headline:
            continue
        start, end = scene_boundaries[index] if index < len(scene_boundaries) else (0.0, duration)
        positions = _typing_headline_positions(headline, start, end)
        for char_index, (prefix, seg_start, seg_duration) in enumerate(positions):
            frame_path = output_path.parent / "_frames" / f"headline-{index}-{char_index}.png"
            _caption_frame(size, prefix, int(headline_center_y), frame_path, font_size=92,
                           fill=accent)
            headline_clips.append(
                ImageClip(str(frame_path)).set_start(seg_start).set_duration(seg_duration).set_position((0, 0))
            )
        if positions:
            # One typing-bed hit for the whole headline, trimmed to however
            # long it actually took to type -- not one hit per character,
            # which stacked into an overly loud wall of sound.
            typing_duration = positions[-1][1] - positions[0][1]
            typing_sfx_clips.append(_sfx_clip(
                TYPING_SFX, start, TYPING_VOLUME,
                duration=min(typing_duration, duration - start)))

    # Decorative extras: an ambient corner doodle reusing the car's own
    # side-profile cutout (single_car_short._select_side_profile_media),
    # plus a drag race (with its own lead-in countdown lights) wherever a
    # scene states both cars' quarter-mile time or horsepower.
    side_profile_path = manifest.get("side_profile_media_path")
    side_profile_facing = manifest.get("side_profile_facing_direction", "unclear")
    media_entries = list(manifest.get("media") or [])
    decorative_clips = []
    decorative_sfx = []
    for index, scene in enumerate(scenes):
        main_hp = scene.get("main_horsepower")
        rival_hp = scene.get("rival_horsepower")
        if main_hp is None or rival_hp is None:
            continue
        if index >= len(car_media_paths) or index >= len(scene_boundaries):
            continue
        # A fixed runway, not the scene's own (often much shorter) natural
        # boundary -- the race is a purely visual overlay, so it's fine for
        # it to keep animating on top while narration moves on to the next
        # topic underneath, rather than forcing the video to fall silent
        # just to give the race its own dedicated block of screen time.
        seg_start, _natural_end = scene_boundaries[index]
        # Same window the photo band reserved its lane for, so the cars never
        # outlast the strip they are running in.
        seg_end = next((end for start, end in race_windows if start == seg_start),
                       min(duration, seg_start + RACE_WINDOW_SECONDS))
        rival_facing = media_entries[index].get("facing_direction", "unclear") if index < len(media_entries) else "unclear"
        # In collage mode the cars run in the strip the photo band reserved
        # for them, between the main photo and the close-ups. Without the
        # collage the original lane above the narrator is still right.
        lane_band = None
        if photo_cues:
            strip = collage_metrics(int(media_w), int(media_h), 0, race_strip=True)
            lane_band = (media_y + strip["strip_y"], strip["strip_h"])
        race_clips, race_sfx = _drag_race_track(
            side_profile_path, car_media_paths[index], side_profile_facing, rival_facing, main_hp, rival_hp,
            scene.get("main_quarter_mile_seconds"), scene.get("rival_quarter_mile_seconds"),
            size, seg_start, seg_end, lane_band=lane_band,
        )
        decorative_clips.extend(race_clips)
        decorative_sfx.extend(race_sfx)

    # One table or the other. A comparison has no single car whose
    # numbers a "KEY SPECS" table could be about.
    compare_table = manifest.get("compare_specs") or {}
    spec_clips = _compare_table_clips(
        compare_table, size, output_path.parent / "_frames",
        duration, scenes, scene_boundaries) if compare_table else _spec_table_clips(
        manifest.get("key_specs") or {}, size, output_path.parent / "_frames",
        duration, scenes, scene_boundaries,
    )

    progress_clip = _progress_bar_track(size, duration)
    mark_clip = _channel_mark_clip(size, duration)

    background = ColorClip(size=size, color=(255, 255, 255)).set_duration(duration)
    sfx_clips = [
        clip for clip in (*photo_pop_clips, *typing_sfx_clips, *decorative_sfx) if clip is not None
    ]
    music_clip = _background_music_clip(duration)
    extra_audio = [*sfx_clips, *([music_clip] if music_clip is not None else [])]
    full_audio = CompositeAudioClip([audio, *extra_audio]) if extra_audio else audio
    full_audio = full_audio.volumex(MASTER_VOLUME).set_duration(duration)
    # Last, so it takes the whole mix down together -- narration, effects
    # and bed. Faded one at a time they arrive at silence separately, which
    # is the thing that sounds wrong rather than the cut itself.
    end_fade = min(END_FADE_SECONDS, duration / 4)
    if end_fade > 0:
        full_audio = full_audio.fx(afx.audio_fadeout, end_fade).set_duration(duration)
    video = CompositeVideoClip(
        [
            background, car_positioned, *headline_clips, *caption_clips, *detail_clips, narrator_positioned,
            *decorative_clips, *stat_tracker_clips, *spec_clips, progress_clip,
            *([mark_clip] if mark_clip is not None else []),
        ],
        size=size,
    ).set_duration(duration).set_audio(full_audio)

    try:
        video.write_videofile(
            str(output_path), fps=24, codec="libx264", audio_codec="aac", preset="medium", threads=4,
        )
    finally:
        video.close()
        audio.close()
        if live_source is not None:
            live_source.close()
            live_path.unlink(missing_ok=True)
    return output_path


def _caption_frame_path(output_path, text, start, center_y, size):
    frame_path = output_path.parent / "_frames" / f"caption-{round(start, 2)}.png"
    _caption_frame(size, text, center_y, frame_path)
    return frame_path


def main():
    parser = argparse.ArgumentParser(description="Render a talking-narrator car video from a narration manifest.")
    parser.add_argument("--manifest", required=True, type=Path, help="manifest.json from narrator_script.py")
    parser.add_argument("--media", nargs="*", default=[], help="Car photo/video paths to show up top, in order.")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    output_path = render_narrator_video(args.media, manifest, args.output)
    print(output_path)


if __name__ == "__main__":
    main()
