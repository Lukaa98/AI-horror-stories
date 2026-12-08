"""Put two or three cars in one frame, the same view of each.

A comparison only works if the cars are on screen together. Showing them
one after another is a countdown, which is a different video: the whole
point of "the C63 against the M3" is that you can see both while the
sentence is being said.

Stacked, not side by side, and that is arithmetic rather than taste. The
media box is 1063x879, so two side by side give each car a 531x879 slot
-- a portrait hole for a landscape photograph, which would sit as a thin
strip with white above and below it. Stacked, each car gets 1063x439, a
2.42:1 band that a car photo fills along its long side. Three stacked is
1063x293, still wider than a car photo is.

Fitting a 1.5:1 photo into a 2.42:1 band leaves about four hundred pixels
of width spare, which is where the name goes. That is not decoration: two
grey German saloons in the same body style are genuinely hard to tell
apart, and a comparison nobody can follow is worse than no comparison.
"""
from pathlib import Path

from PIL import Image, ImageDraw

from generate_sample import _font


# Breathing room between the stacked bands, and inside each one, as a
# fraction of the band's height. Without a gap two photographs of the same
# silver car read as one tall picture.
BAND_GAP_RATIO = 0.04
# Was 0.04 top and bottom, which spent eight per cent of a band's height
# on nothing. The gap between bands already separates them.
BAND_PAD_RATIO = 0.012

# How much of a band's width the photo may take before the label is
# squeezed. A photo wider than this is allowed to grow into the label's
# space only until this line, because a name that has to wrap is a name
# nobody reads at this size.
#
# It is a ceiling, not a column. Car photos are wider than they are tall
# and the bands are wider still, so a photo is almost always limited by
# the band's height and comes out narrower than this -- a 3:2 photo in a
# three-car band reaches about a third of the width. Measuring the photos
# first and starting the names after the widest one closes a gap that was
# otherwise a third of the frame of nothing.
PHOTO_WIDTH_SHARE = 0.68

# Clear of the right edge. The frame is composited into the media box one
# to one, so ink at x = width is ink against the edge of the card.
EDGE_MARGIN_RATIO = 0.03

# At most two lines, because a name is read at a glance or not at all,
# and below this size it is not read at any number of lines.
LABEL_MAX_LINES = 2
LABEL_MIN_SIZE = 20

LABEL_COLOR = (23, 23, 28, 255)
SUBLABEL_COLOR = (93, 93, 107, 255)


def wrap_label(text, font, limit, max_lines=LABEL_MAX_LINES):
    """`text` as at most `max_lines` lines, each no wider than `limit`."""
    words = str(text or "").split()
    if not words:
        return []
    lines, current = [], words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if font.getlength(candidate) <= limit or len(lines) + 1 >= max_lines:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:max_lines]


def _wrapped_width(text, font, limit):
    """The widest line `text` makes once wrapped to `limit`."""
    return max((font.getlength(line) for line in wrap_label(text, font, limit)), default=0)


def band_boxes(size, count, gap_ratio=BAND_GAP_RATIO):
    """(x, y, w, h) for each car's band, top to bottom.

    Equal shares, which is the point: a comparison where one car gets more
    room than another has already made its argument before a word is said.
    """
    width, height = int(size[0]), int(size[1])
    if count < 1:
        return []
    gap = height * gap_ratio
    band_h = (height - gap * (count - 1)) / count
    return [(0, round(index * (band_h + gap)), width, round(band_h))
            for index in range(count)]


def _trim(image):
    """The picture without its empty margin.

    Exteriors arrive with their backgrounds removed, on the original
    photograph's canvas: measured across one build the cars filled 1726
    x 751 of an 1800 x 1199 frame, so more than a third of the height
    was transparency. A band is limited by its height, so fitting the
    untrimmed image shrank every car to fit a margin that was not there.
    Trimming first made the same car 1.6 times longer on screen.

    A photograph with no transparency -- an interior, an engine bay --
    has no margin to lose and comes back unchanged.
    """
    box = image.getbbox()
    return image.crop(box) if box and box != (0, 0, image.width, image.height) else image


def _fit(image, box_w, box_h):
    """The photo scaled to sit inside box_w x box_h, keeping its shape."""
    if image.width <= 0 or image.height <= 0:
        return image
    scale = min(box_w / image.width, box_h / image.height)
    if scale <= 0:
        return image
    return image.resize((max(1, int(image.width * scale)),
                         max(1, int(image.height * scale))), Image.LANCZOS)


def _fitted_photos(photo_paths, boxes):
    """Each car's photo scaled into its band, or None where there is none."""
    photos = []
    for path, (_, _, bw, bh) in zip(photo_paths, boxes):
        inner_h = max(1, bh - 2 * bh * BAND_PAD_RATIO)
        photo = None
        if path:
            try:
                with Image.open(path) as opened:
                    photo = _fit(_trim(opened.convert("RGBA")), bw * PHOTO_WIDTH_SHARE, inner_h)
            except Exception:  # noqa: BLE001 - a missing photo is an empty band
                photo = None
        photos.append(photo)
    return photos


def label_column(size, photo_paths):
    """Where the names start, in pixels from the left of the frame.

    One column for all of them, set by the widest photo: ragged left
    edges read as three separate captions rather than as a list.
    """
    paths = list(photo_paths or [])
    if not paths:
        return 0
    boxes = band_boxes(size, len(paths))
    gap = (boxes[0][3] if boxes else size[1]) * 0.06
    widest = max((photo.width for photo in _fitted_photos(paths, boxes) if photo), default=0)
    return min(widest + gap, size[0] * PHOTO_WIDTH_SHARE)


def compose_comparison(photo_paths, labels=None, size=(1063, 879), sublabels=None):
    """One RGBA frame holding every car, same view, equal room.

    photo_paths may carry a None where a car has no photo of this view --
    that band is left empty with its label, rather than the cars shifting
    up and a viewer reading the wrong car's interior. Keeping the position
    is what makes the whole sequence legible: car one is always the top
    band, in every scene.
    """
    width, height = int(size[0]), int(size[1])
    frame = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)
    paths = list(photo_paths or [])
    if not paths:
        return frame
    labels = list(labels or [])
    sublabels = list(sublabels or [])
    boxes = band_boxes((width, height), len(paths))
    band_h = boxes[0][3] if boxes else height

    # Fit every photo before anything is drawn, because where the names
    # start depends on how wide the photos actually came out. Sizing the
    # photos against a fixed column left the names stranded a third of a
    # frame away from the cars they name.
    photos = _fitted_photos(paths, boxes)
    text_x = label_column((width, height), paths)
    available = max(40, width - text_x - width * EDGE_MARGIN_RATIO)

    # One size for every name, chosen from the longest. Sized per band,
    # "Diablo" came out larger than "Lamborghini Murcielago LP640" beside
    # it, and a row of names at three different sizes reads as a mistake
    # rather than as a list.
    #
    # Two lines are allowed before the type shrinks any further. Once the
    # cars were given the room they deserved there was less of it beside
    # them, and "2014 Jeep Wrangler Unlimited Sport 4X4" on one line at a
    # size that fitted would have been unreadable -- it ran off the frame
    # instead. The bands are tall enough for a second line.
    font = _font(max(LABEL_MIN_SIZE, int(band_h * 0.17)))
    while font.size > LABEL_MIN_SIZE and max(
            (_wrapped_width(text, font, available) for text in labels if text),
            default=0) > available:
        font = _font(font.size - 2)
    sub_font = _font(max(15, int(font.size * 0.72)))
    while sublabels and sub_font.size > 15 and max(
            (sub_font.getlength(text) for text in sublabels if text), default=0) > available:
        sub_font = _font(sub_font.size - 2)

    for index, (photo, (bx, by, bw, bh)) in enumerate(zip(photos, boxes)):
        if photo is not None:
            # Left of its band, vertically centred: a row of photos
            # sharing a left edge reads as a list, which is what this
            # is, where centring each one makes them look scattered.
            frame.alpha_composite(photo, (int(bx), int(by + (bh - photo.height) / 2)))

        label = labels[index] if index < len(labels) else ""
        if not label:
            continue
        lines = wrap_label(label, font, available)
        block_h = font.size * 1.12 * len(lines) + (sub_font.size * 1.2 if sublabels else 0)
        text_y = by + (bh - block_h) / 2
        for line in lines:
            draw.text((int(bx + text_x), text_y), line, font=font, fill=LABEL_COLOR)
            text_y += font.size * 1.12

        sub = sublabels[index] if index < len(sublabels) else ""
        if sub:
            draw.text((int(bx + text_x), text_y + font.size * 0.08), sub,
                      font=sub_font, fill=SUBLABEL_COLOR)
    return frame


def write_comparison(photo_paths, out_path, labels=None, size=(1063, 879), sublabels=None):
    """compose_comparison, saved. Returns the path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    compose_comparison(photo_paths, labels=labels, size=size, sublabels=sublabels).save(out_path)
    return out_path


# The spotlight beat: one car filling the box while the others wait.
#
# A comparison that never leaves the stacked view gives each car a third
# of the screen for the whole minute, and at that size an interior is a
# smudge. The format that works is both: everyone together for the hook
# and the verdict, one car at a time for the beat that is actually about
# it. The badge and the name at the top are what tie the close-up back to
# the row, so a viewer knows which of the three they are looking at.
BADGE_COLOR = (182, 58, 48, 255)


def compose_spotlight(photo_path, label="", sublabel="", badge="", size=(1063, 879)):
    """One RGBA frame holding a single car, named and badged.

    Same box, same type, same colours as the stacked frame, because the
    video cuts between the two every few seconds and a close-up styled
    differently reads as a different video.
    """
    width, height = int(size[0]), int(size[1])
    frame = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)

    font = _font(max(22, int(height * 0.062)))
    while font.size > 22 and (font.getlength(f"{badge}  {label}" if badge else label)
                              > width * (1 - 2 * EDGE_MARGIN_RATIO)):
        font = _font(font.size - 2)
    sub_font = _font(max(18, int(font.size * 0.74)))

    top = height * 0.02
    text = f"{badge}  {label}".strip() if badge else (label or "")
    if text:
        # Centred, because a lone car in a wide box centred low and named
        # off to the left looks like a mistake rather than a layout.
        draw.text((width / 2, top), text, font=font, fill=LABEL_COLOR, anchor="ma")
        top += font.size * 1.25
        if badge:
            # The badge again in the accent colour, over the top of the
            # black one, so it reads as a position rather than as part of
            # the car's name.
            offset = (width - font.getlength(text)) / 2
            draw.text((offset, top - font.size * 1.25), badge, font=font, fill=BADGE_COLOR)
    if sublabel:
        draw.text((width / 2, top), sublabel, font=sub_font, fill=SUBLABEL_COLOR, anchor="ma")
        top += sub_font.size * 1.35

    if photo_path:
        try:
            with Image.open(photo_path) as opened:
                photo = _fit(_trim(opened.convert("RGBA")), width, max(1, height - top))
        except Exception:  # noqa: BLE001 - a missing photo is a named empty frame
            photo = None
        if photo is not None:
            frame.alpha_composite(photo, (int((width - photo.width) / 2),
                                          int(top + (height - top - photo.height) / 2)))
    return frame


def write_spotlight(photo_path, out_path, label="", sublabel="", badge="", size=(1063, 879)):
    """compose_spotlight, saved. Returns the path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    compose_spotlight(photo_path, label=label, sublabel=sublabel,
                      badge=badge, size=size).save(out_path)
    return out_path
