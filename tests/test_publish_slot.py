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
