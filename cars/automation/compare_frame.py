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
BAND_PAD_RATIO = 0.04

# How much of a band's width the photo may take before the label is
# squeezed. A photo wider than this is allowed to grow into the label's
# space only until this line, because a name that has to wrap is a name
# nobody reads at this size.
PHOTO_WIDTH_SHARE = 0.68

LABEL_COLOR = (23, 23, 28, 255)
SUBLABEL_COLOR = (93, 93, 107, 255)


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


def _fit(image, box_w, box_h):
    """The photo scaled to sit inside box_w x box_h, keeping its shape."""
    if image.width <= 0 or image.height <= 0:
        return image
    scale = min(box_w / image.width, box_h / image.height)
    if scale <= 0:
        return image
    return image.resize((max(1, int(image.width * scale)),
                         max(1, int(image.height * scale))), Image.LANCZOS)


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
    # One size for every name, chosen from the longest. Sized per band,
    # "Diablo" came out larger than "Lamborghini Murcielago LP640" beside
    # it, and a row of names at three different sizes reads as a mistake
    # rather than as a list.
    band_h = boxes[0][3] if boxes else height
    photo_w = width * PHOTO_WIDTH_SHARE
    available = max(40, width - photo_w - band_h * 0.06)
    font = _font(max(18, int(band_h * 0.17)))
    while labels and font.size > 18 and max(
            (font.getlength(text) for text in labels if text), default=0) > available:
        font = _font(font.size - 2)
    sub_font = _font(max(15, int(font.size * 0.72)))
    while sublabels and sub_font.size > 15 and max(
            (sub_font.getlength(text) for text in sublabels if text), default=0) > available:
        sub_font = _font(sub_font.size - 2)

    for index, (path, (bx, by, bw, bh)) in enumerate(zip(paths, boxes)):
        pad = bh * BAND_PAD_RATIO
        inner_h = max(1, bh - 2 * pad)
        photo_w = bw * PHOTO_WIDTH_SHARE
        if path:
            try:
                with Image.open(path) as opened:
                    photo = _fit(opened.convert("RGBA"), photo_w, inner_h)
            except Exception:  # noqa: BLE001 - a missing photo is an empty band
                photo = None
            if photo is not None:
                # Left of its band, vertically centred: a row of photos
                # sharing a left edge reads as a list, which is what this
                # is, where centring each one makes them look scattered.
                frame.alpha_composite(photo, (int(bx), int(by + (bh - photo.height) / 2)))

        label = labels[index] if index < len(labels) else ""
        if not label:
            continue
        text_x = int(bx + photo_w + bh * 0.06)
        text_y = by + bh / 2 - font.size * (0.95 if sublabels else 0.55)
        draw.text((text_x, text_y), label, font=font, fill=LABEL_COLOR)

        sub = sublabels[index] if index < len(sublabels) else ""
        if sub:
            draw.text((text_x, text_y + font.size * 1.15), sub,
                      font=sub_font, fill=SUBLABEL_COLOR)
    return frame


def write_comparison(photo_paths, out_path, labels=None, size=(1063, 879), sublabels=None):
    """compose_comparison, saved. Returns the path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    compose_comparison(photo_paths, labels=labels, size=size, sublabels=sublabels).save(out_path)
    return out_path
