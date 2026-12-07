import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import compare_frame  # noqa: E402


SIZE = (1063, 879)


def _photo(tmp_path, name, colour, size=(900, 600)):
    path = tmp_path / name
    Image.new("RGBA", size, colour).save(path)
    return path


def _band_colours(frame, count):
    """The dominant opaque colour found inside each band."""
    found = []
    for (bx, by, bw, bh) in compare_frame.band_boxes(frame.size, count):
        region = frame.crop((bx, by, bx + bw, by + bh))
        colours = [c for n, c in region.getcolors(maxcolors=1_000_000) or [] if c[3] > 200]
        found.append(max(colours, key=lambda c: sum(c[:3])) if colours else None)
    return found


def test_the_bands_split_the_box_equally():
    """A comparison where one car gets more room than another has made its
    argument before a word is said."""
    for count in (2, 3):
        boxes = compare_frame.band_boxes(SIZE, count)
        assert len(boxes) == count
        heights = {h for (_, _, _, h) in boxes}
        assert len(heights) == 1, heights
        # Inside the box, in order, not overlapping.
        assert boxes[0][1] == 0
        for earlier, later in zip(boxes, boxes[1:]):
            assert later[1] >= earlier[1] + earlier[3]
        last = boxes[-1]
        assert last[1] + last[3] <= SIZE[1]


def test_each_car_lands_in_its_own_band(tmp_path):
    """Position is the whole legibility of the sequence: car one is the top
    band in every scene, so a viewer can follow which interior belongs to
    which car."""
    red = _photo(tmp_path, "r.png", (220, 30, 30, 255))
    green = _photo(tmp_path, "g.png", (30, 200, 30, 255))
    blue = _photo(tmp_path, "b.png", (30, 30, 220, 255))
    frame = compare_frame.compose_comparison([red, green, blue], size=SIZE)
    colours = _band_colours(frame, 3)
    assert colours[0][0] > 150 and colours[0][1] < 100, colours
    assert colours[1][1] > 150 and colours[1][0] < 100, colours
    assert colours[2][2] > 150 and colours[2][0] < 100, colours


def test_a_car_with_no_photo_of_this_view_leaves_its_band_empty(tmp_path):
    """Not shifted up. If a missing engine bay moved the cars, a viewer
    would read the second car's interior as the first car's."""
    red = _photo(tmp_path, "r.png", (220, 30, 30, 255))
    blue = _photo(tmp_path, "b.png", (30, 30, 220, 255))
    frame = compare_frame.compose_comparison([red, None, blue], size=SIZE)
    colours = _band_colours(frame, 3)
    assert colours[0] is not None and colours[0][0] > 150
    assert colours[1] is None, colours[1]
    assert colours[2] is not None and colours[2][2] > 150


def test_the_frame_is_exactly_the_box_it_was_asked_for():
    """It is composited into the media box one to one, so a frame of the
    wrong size would be rescaled and the bands would stop lining up
    between scenes."""
    frame = compare_frame.compose_comparison([None, None], size=SIZE)
    assert frame.size == SIZE
    assert frame.mode == "RGBA"


def test_a_tall_photo_is_not_stretched_to_fill_its_band(tmp_path):
    """Bands are wide and car photos are not. A photo stretched to fill
    one would be the only distorted thing on the channel."""
    tall = _photo(tmp_path, "t.png", (10, 10, 10, 255), size=(400, 800))
    frame = compare_frame.compose_comparison([tall, None], size=SIZE)
    dark = [(x, y) for x in range(0, SIZE[0], 4) for y in range(0, SIZE[1] // 2, 4)
            if frame.getpixel((x, y))[3] > 200]
    assert dark, "the photo did not render"
    width = max(x for x, _ in dark) - min(x for x, _ in dark)
    height = max(y for _, y in dark) - min(y for _, y in dark)
    # Still taller than wide, as it started.
    assert height > width, (width, height)


@pytest.mark.parametrize("count", [2, 3])
def test_labels_are_all_one_size(count, tmp_path):
    """Sized per band, "Diablo" came out larger than the longer name next
    to it, and a row of names at three sizes reads as a mistake rather
    than as a list. Measured as rendered: the tallest ink in each label's
    column must match."""
    photos = [_photo(tmp_path, f"{i}.png", (240, 240, 240, 255)) for i in range(count)]
    # Every label carries the same ascender and descender ("A" and "y"),
    # so the ink each one spans depends on the font size and nothing else.
    # Without that, "A" measures shorter than a name containing a "y" and
    # the test reports a size difference that is not there.
    labels = ["Ay", "Ay A Very Much Longer Car Name Indeed", "Ay Mid Length"][:count]
    frame = compare_frame.compose_comparison(photos, labels=labels, size=SIZE)
    boxes = compare_frame.band_boxes(SIZE, count)
    text_left = int(SIZE[0] * compare_frame.PHOTO_WIDTH_SHARE)
    heights = []
    for (bx, by, bw, bh) in boxes:
        rows = [y for y in range(by, by + bh)
                for x in range(text_left, SIZE[0], 3)
                if frame.getpixel((x, y))[3] > 120]
        heights.append((max(rows) - min(rows)) if rows else 0)
    assert all(h > 0 for h in heights), heights
    assert max(heights) - min(heights) <= 3, heights


def test_it_writes_a_file_where_it_is_told(tmp_path):
    photo = _photo(tmp_path, "p.png", (100, 100, 100, 255))
    out = tmp_path / "nested" / "frame.png"
    written = compare_frame.write_comparison([photo, photo], out, labels=["One", "Two"])
    assert written == out and out.exists()
    with Image.open(out) as opened:
        assert opened.size == (1063, 879)


def test_no_photos_at_all_is_an_empty_frame_not_a_crash():
    frame = compare_frame.compose_comparison([], size=SIZE)
    assert frame.size == SIZE


def test_a_photo_that_will_not_open_leaves_its_band_rather_than_failing(tmp_path):
    """A build that has already researched and narrated two cars is not
    worth losing to one unreadable file."""
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    good = _photo(tmp_path, "g.png", (30, 200, 30, 255))
    frame = compare_frame.compose_comparison([broken, good], size=SIZE)
    colours = _band_colours(frame, 2)
    assert colours[0] is None
    assert colours[1] is not None and colours[1][1] > 150
