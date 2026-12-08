"""When today's video should go public.

The schedule used to be "half an hour from now", which made the publish
time a consequence of when GitHub got round to starting the run. GitHub
cron is best-effort and has been hours late, so the slot moved every
day: two videos meant to land at lunchtime and in the evening went out
at midnight and again before dawn.

The slots are fixed clock times instead, and the build aims at the next
one. A run that starts early waits; a run that starts late takes the
following slot rather than publishing at a random hour.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# The channel's audience is American, so the slots are Eastern and they
# follow daylight saving on their own. Cron cannot do that, which is why
# the cron entries only have to be roughly early enough.
CHANNEL_ZONE = ZoneInfo("America/New_York")
SLOTS = ((12, 30), (19, 30))

# A video scheduled for one minute from now is a race between YouTube's
# scheduler and the upload finishing. Inside this window, skip to the
# next slot.
LEAD_MINUTES = 5


def next_slot(now=None, zone=CHANNEL_ZONE, slots=SLOTS, lead_minutes=LEAD_MINUTES):
    """The next publish time at or after `now`, as an aware datetime."""
    now = (now or datetime.now(zone)).astimezone(zone)
    earliest = now + timedelta(minutes=lead_minutes)
    for day in (0, 1):
        date = (now + timedelta(days=day)).date()
        for hour, minute in sorted(slots):
            # Built from the local date and time so the offset is the one
            # in force on that date, not today's.
            candidate = datetime(date.year, date.month, date.day, hour, minute, tzinfo=zone)
            if candidate >= earliest:
                return candidate
    raise ValueError("no slot found, which cannot happen with a day of lookahead")


def main():
    print(next_slot().astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S+00:00"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
