import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import publish_slot  # noqa: E402

EASTERN = ZoneInfo("America/New_York")


def _at(text):
    return datetime.fromisoformat(text).replace(tzinfo=EASTERN)


def test_the_two_slots_are_half_past_twelve_and_half_past_seven():
    assert publish_slot.SLOTS == ((12, 30), (19, 30))


def test_a_morning_run_lands_at_lunchtime():
    assert publish_slot.next_slot(_at("2026-12-08T11:05")) == _at("2026-12-08T12:30")


def test_an_afternoon_run_lands_in_the_evening():
    assert publish_slot.next_slot(_at("2026-12-08T18:05")) == _at("2026-12-08T19:30")


def test_a_run_that_overran_takes_the_next_slot_not_a_random_hour():
    """Cron is best-effort and has been hours late. The point of a fixed
    slot is that a late run waits rather than publishing at midnight."""
    assert publish_slot.next_slot(_at("2026-12-08T13:40")) == _at("2026-12-08T19:30")
    assert publish_slot.next_slot(_at("2026-12-08T23:50")) == _at("2026-12-09T12:30")


def test_a_run_that_finishes_inside_a_slot_does_not_race_it():
    """Scheduling a video for one minute from now is a race between
    YouTube's scheduler and the upload finishing."""
    assert publish_slot.next_slot(_at("2026-12-08T12:28")) == _at("2026-12-08T19:30")
    assert publish_slot.next_slot(_at("2026-12-08T12:20")) == _at("2026-12-08T12:30")


def test_the_slot_follows_daylight_saving_without_being_told():
    """Cron is UTC and has no idea about it, which is why the slot is a
    local clock time and the cron entry only has to be early enough."""
    summer = publish_slot.next_slot(_at("2026-07-08T09:00"))
    winter = publish_slot.next_slot(_at("2026-12-08T09:00"))
    assert summer.hour == winter.hour == 12 and summer.minute == winter.minute == 30
    # The same wall clock, a different UTC hour.
    assert summer.utcoffset() != winter.utcoffset()


def test_it_prints_a_utc_timestamp_youtube_accepts(capsys):
    publish_slot.main()
    printed = capsys.readouterr().out.strip()
    assert printed.endswith("+00:00")
    assert datetime.fromisoformat(printed) > datetime.now(ZoneInfo("UTC"))


def test_the_workflow_aims_at_a_slot_rather_than_at_the_clock():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    publish = [step for step in workflow["jobs"]["build"]["steps"]
               if step.get("name") == "Publish it"][0]
    assert "publish_slot.py" in publish["run"], publish["run"]
    assert "+30 minutes" not in publish["run"]


def test_every_schedule_leaves_time_to_build_before_its_slot():
    """A build is about 25 minutes and GitHub has started these over an
    hour late. A cron that fires after its own slot would publish the
    video a day later than intended, silently."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    crons = [entry["cron"] for entry in workflow[True]["schedule"]]
    assert len(crons) == len(publish_slot.SLOTS), (crons, publish_slot.SLOTS)
    for cron in crons:
        minute, hour = cron.split()[:2]
        # A winter date, when Eastern is furthest behind UTC and the fire
        # time is therefore earliest in local terms.
        fired = datetime(2026, 12, 8, int(hour), int(minute),
                         tzinfo=ZoneInfo("UTC")).astimezone(publish_slot.CHANNEL_ZONE)
        slot = publish_slot.next_slot(fired)
        assert slot - fired >= timedelta(minutes=90), (
            f"cron {cron} fires at {fired:%H:%M} Eastern and its slot is {slot:%H:%M}, "
            "which leaves no room for a late start")


def test_two_videos_never_take_the_same_slot():
    """Every build that finished in the same window asked for the same
    slot, so four videos were scheduled for one evening: a day's work
    published as a single dump and then nothing."""
    first = publish_slot.next_slot(_at("2026-12-08T09:00"))
    second = publish_slot.next_slot(_at("2026-12-08T09:05"), taken=[first])
    third = publish_slot.next_slot(_at("2026-12-08T09:10"), taken=[first, second])
    assert first == _at("2026-12-08T12:30")
    assert second == _at("2026-12-08T19:30")
    assert third == _at("2026-12-09T12:30")


def test_a_slot_claimed_in_another_timezone_still_counts():
    """The queue comes back from YouTube as UTC."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    utc_claim = datetime(2026, 12, 8, 17, 30, tzinfo=ZoneInfo("UTC"))  # 12:30 Eastern
    assert publish_slot.next_slot(_at("2026-12-08T09:00"),
                                  taken=[utc_claim]) == _at("2026-12-08T19:30")


def test_a_queue_of_things_in_the_past_does_not_push_today_out():
    """Videos that already went public are not holding a slot."""
    taken = [_at("2026-12-01T12:30"), _at("2026-12-07T19:30")]
    assert publish_slot.next_slot(_at("2026-12-08T09:00"), taken=taken) == _at("2026-12-08T12:30")


def test_a_full_week_is_refused_rather_than_guessed():
    taken = []
    for day in range(publish_slot.LOOKAHEAD_DAYS + 1):
        for hour, minute in publish_slot.SLOTS:
            taken.append(_at(f"2026-12-{8 + day:02d}T{hour:02d}:{minute:02d}"))
    try:
        publish_slot.next_slot(_at("2026-12-08T09:00"), taken=taken)
    except ValueError as error:
        assert "spoken for" in str(error)
    else:
        raise AssertionError("it invented a slot")


def test_the_queue_is_read_from_the_channel_not_from_a_local_file():
    """Whatever YouTube thinks the queue is, including anything moved by
    hand in Studio."""
    class FakeRequest:
        def __init__(self, payload):
            self.payload = payload

        def execute(self):
            return self.payload

    class FakePlaylistItems:
        def list(self, **kwargs):
            return FakeRequest({"items": [{"contentDetails": {"videoId": "a"}},
                                          {"contentDetails": {"videoId": "b"}}]})

        def list_next(self, request, response):
            return None

    class FakeVideos:
        def list(self, **kwargs):
            return FakeRequest({"items": [
                {"status": {"publishAt": "2026-12-09T17:30:00Z"}},
                {"status": {"privacyStatus": "public"}},
            ]})

    class FakeChannels:
        def list(self, **kwargs):
            return FakeRequest({"items": [{"contentDetails": {
                "relatedPlaylists": {"uploads": "UU123"}}}]})

    class FakeYouTube:
        channels = lambda self: FakeChannels()  # noqa: E731
        playlistItems = lambda self: FakePlaylistItems()  # noqa: E731
        videos = lambda self: FakeVideos()  # noqa: E731

    found = publish_slot.scheduled_publish_times(FakeYouTube())
    assert len(found) == 1, found
    assert found[0].hour == 17 and found[0].minute == 30
