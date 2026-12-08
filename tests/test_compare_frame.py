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
    text_left = int(compare_frame.label_column(SIZE, photos))
    heights = []
    for (bx, by, bw, bh) in boxes:
        rows = sorted({y for y in range(by, by + bh)
                       for x in range(text_left, SIZE[0], 3)
                       if frame.getpixel((x, y))[3] > 120})
        # The FIRST line only. A long name wraps onto a second line now,
        # so the ink from top to bottom of a label is how many lines it
        # took, not what size it was set in.
        first = []
        for row in rows:
            if first and row - first[-1] > 2:
                break
            first.append(row)
        heights.append((first[-1] - first[0]) if first else 0)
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


def test_a_spotlight_is_one_car_filling_the_same_box(tmp_path):
    """The video cuts between the stacked row and a close-up every few
    seconds, so the close-up has to be the same box, or the whole frame
    appears to jump."""
    photo = _photo(tmp_path, "one.png", (30, 200, 30, 255))
    frame = compare_frame.compose_spotlight(photo, label="BMW M3", sublabel="around $25,000",
                                            badge="#2", size=SIZE)
    assert frame.size == SIZE and frame.mode == "RGBA"
    painted = [(x, y) for x in range(0, SIZE[0], 4) for y in range(0, SIZE[1], 4)
               if frame.getpixel((x, y))[3] > 200]
    assert painted, "nothing was drawn"
    # Bigger than a band: a car that only ever has a third of the screen
    # is the problem the spotlight exists to fix.
    height = max(y for _, y in painted) - min(y for _, y in painted)
    assert height > compare_frame.band_boxes(SIZE, 3)[0][3], height


def test_the_spotlight_writes_its_name_and_its_price(tmp_path):
    """Without the name, a close-up of a silver German saloon is a silver
    German saloon. The name is what ties it back to the row."""
    photo = _photo(tmp_path, "one.png", (240, 240, 240, 255))
    bare = compare_frame.compose_spotlight(photo, size=SIZE)
    named = compare_frame.compose_spotlight(photo, label="Audi S4",
                                            sublabel="from $5,000", size=SIZE)
    ink = lambda frame: sum(1 for x in range(0, SIZE[0], 2) for y in range(0, SIZE[1], 2)
                            if frame.getpixel((x, y))[3] > 120)
    assert ink(named) > ink(bare)


def test_a_spotlight_with_no_photo_still_names_the_car(tmp_path):
    """A build that has researched and narrated three cars is not worth
    losing to one unreadable file."""
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    frame = compare_frame.compose_spotlight(broken, label="Audi S4", size=SIZE)
    assert frame.size == SIZE
    assert any(frame.getpixel((x, y))[3] > 120
               for x in range(0, SIZE[0], 2) for y in range(0, SIZE[1], 2))


def test_a_long_name_is_shrunk_rather_than_run_off_the_frame():
    """No photo here on purpose: a car photo fills the width by design,
    so the only ink that can reach the edge is the name."""
    frame = compare_frame.compose_spotlight(
        None, label="Mercedes-Benz C63 AMG Black Series Coupe", badge="#3", size=SIZE)
    for x in (1, SIZE[0] - 2):
        edge = [y for y in range(0, SIZE[1]) if frame.getpixel((x, y))[3] > 120]
        assert not edge, f"the name reaches x={x} at rows {edge[:5]}"


def test_the_spotlight_writes_a_file_where_it_is_told(tmp_path):
    photo = _photo(tmp_path, "p.png", (100, 100, 100, 255))
    out = tmp_path / "nested" / "spot.png"
    written = compare_frame.write_spotlight(photo, out, label="One", sublabel="$1")
    assert written == out and out.exists()
    with Image.open(out) as opened:
        assert opened.size == (1063, 879)


def test_the_names_start_where_the_photos_end(tmp_path):
    """Car photos are landscape and the bands are wider still, so a photo
    is limited by the band's HEIGHT and comes out about a third of the
    frame wide. Against a fixed column that left a third of the frame
    empty between each car and its own name."""
    photos = [_photo(tmp_path, f"{i}.png", (200, 200, 200, 255), size=(1200, 800))
              for i in range(3)]
    column = compare_frame.label_column(SIZE, photos)
    frame = compare_frame.compose_comparison(photos, labels=["A", "B", "C"], size=SIZE)
    right_edge = max(x for x in range(SIZE[0])
                     for y in range(0, SIZE[1], 4) if frame.getpixel((x, y))[3] > 200)
    assert column - right_edge < SIZE[0] * 0.1, (
        f"the names start at {column:.0f} and the photos end at {right_edge}")


def test_nothing_is_drawn_against_the_edge_of_the_frame(tmp_path):
    """The frame is composited into the media box one to one, so ink at
    the last column is ink against the edge of the card."""
    photos = [_photo(tmp_path, f"{i}.png", (200, 200, 200, 255), size=(1200, 800))
              for i in range(3)]
    names = ["2010 Vauxhall Insignia VXR", "2005 Audi S4 Avant", "2008 BMW 335i"]
    frame = compare_frame.compose_comparison(photos, labels=names, size=SIZE)
    edge = [y for y in range(SIZE[1]) if frame.getpixel((SIZE[0] - 2, y))[3] > 120]
    assert not edge, f"a name reaches the right edge at rows {edge[:5]}"


def test_a_long_name_wraps_rather_than_shrinking_away(tmp_path):
    """Once the cars were given the room they deserved there was less of
    it beside them. "2014 Jeep Wrangler Unlimited Sport 4X4" at a size
    that fitted on one line would have been unreadable, so it ran off
    the frame instead. The bands are tall enough for a second line."""
    photos = [_photo(tmp_path, f"{i}.png", (200, 200, 200, 255), size=(1600, 700))
              for i in range(3)]
    names = ["2014 Jeep Wrangler Unlimited Sport 4X4", "2013 Porsche Cayenne S",
             "2001 Lexus LX 470"]
    frame = compare_frame.compose_comparison(photos, labels=names,
                                             sublabels=["$10K", "$11K", "$16K"], size=SIZE)
    # The right edge only: the photographs start hard against the left
    # one by design, and it is the names that used to run off.
    edge = [y for y in range(SIZE[1]) if frame.getpixel((SIZE[0] - 2, y))[3] > 120]
    assert not edge, edge[:5]
    # And it really did need two lines, or this proves nothing.
    font = compare_frame._font(compare_frame.LABEL_MIN_SIZE)
    column = compare_frame.label_column(SIZE, photos)
    assert len(compare_frame.wrap_label(names[0], font, SIZE[0] - column)) == 2


def test_wrapping_breaks_on_a_word_and_keeps_every_one():
    font = compare_frame._font(28)
    lines = compare_frame.wrap_label("2014 Jeep Wrangler Unlimited Sport 4X4", font, 220)
    assert len(lines) == 2, lines
    assert " ".join(lines).split() == "2014 Jeep Wrangler Unlimited Sport 4X4".split()
    assert all(line == line.strip() for line in lines)


def test_a_name_that_fits_is_left_on_one_line():
    font = compare_frame._font(28)
    assert compare_frame.wrap_label("2001 Lexus LX 470", font, 900) == ["2001 Lexus LX 470"]


def test_wrapping_never_runs_past_two_lines():
    """A name is read at a glance or not at all."""
    font = compare_frame._font(28)
    lines = compare_frame.wrap_label(" ".join(f"word{i}" for i in range(20)), font, 120)
    assert len(lines) <= compare_frame.LABEL_MAX_LINES


def test_trimming_makes_a_cut_out_car_fill_its_band(tmp_path):
    """Exteriors arrive with their backgrounds removed, on the original
    photograph's canvas: measured across one build the cars filled 1726
    x 751 of an 1800 x 1199 frame. A band is limited by its height, so
    fitting the untrimmed image shrank every car to fit a margin that
    was not there."""
    canvas = Image.new("RGBA", (1800, 1200), (0, 0, 0, 0))
    canvas.paste(Image.new("RGBA", (1700, 700), (40, 90, 200, 255)), (50, 250))
    path = tmp_path / "cutout.png"
    canvas.save(path)

    def car_height(image):
        pixels = [(x, y) for x in range(0, SIZE[0], 2) for y in range(0, SIZE[1], 2)
                  if image.getpixel((x, y))[3] > 200]
        return max(y for _, y in pixels) - min(y for _, y in pixels)

    trimmed = compare_frame.compose_comparison([path, None, None], size=SIZE)
    original = compare_frame._trim
    compare_frame._trim = lambda image: image
    try:
        untrimmed = compare_frame.compose_comparison([path, None, None], size=SIZE)
    finally:
        compare_frame._trim = original
    assert car_height(trimmed) > car_height(untrimmed) * 1.4, (
        car_height(untrimmed), car_height(trimmed))


def test_a_photograph_with_no_margin_is_left_alone():
    solid = Image.new("RGBA", (400, 300), (10, 10, 10, 255))
    assert compare_frame._trim(solid).size == (400, 300)
