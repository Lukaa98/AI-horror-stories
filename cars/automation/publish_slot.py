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
import sys
from datetime import datetime, timedelta
from pathlib import Path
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


# How far ahead to look for a free slot. Two a day, so a week of
# lookahead is a queue nobody would want to be further down anyway.
LOOKAHEAD_DAYS = 7


def next_slot(now=None, zone=CHANNEL_ZONE, slots=SLOTS, lead_minutes=LEAD_MINUTES, taken=()):
    """The next free publish time at or after `now`, as an aware datetime.

    `taken` holds the slots already spoken for by videos waiting to go
    out. Without it every build that finished in the same window asked
    for the same slot and the whole queue landed at once: four videos
    scheduled for one evening, which is a day's work published as a
    single dump and then nothing.
    """
    now = (now or datetime.now(zone)).astimezone(zone)
    earliest = now + timedelta(minutes=lead_minutes)
    claimed = {moment.astimezone(zone).replace(second=0, microsecond=0)
               for moment in taken or ()}
    for day in range(LOOKAHEAD_DAYS):
        date = (now + timedelta(days=day)).date()
        for hour, minute in sorted(slots):
            # Built from the local date and time so the offset is the one
            # in force on that date, not today's.
            candidate = datetime(date.year, date.month, date.day, hour, minute, tzinfo=zone)
            if candidate >= earliest and candidate not in claimed:
                return candidate
    raise ValueError(
        f"every slot for the next {LOOKAHEAD_DAYS} days is already spoken for")


def scheduled_publish_times(youtube):
    """When every video already waiting to go out is due.

    Read from the channel's own uploads list rather than kept locally:
    the queue is whatever YouTube thinks it is, including anything moved
    by hand in Studio.
    """
    channel = youtube.channels().list(part="contentDetails", mine=True).execute()
    uploads = channel["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    ids, request = [], youtube.playlistItems().list(
        part="contentDetails", playlistId=uploads, maxResults=50)
    while request is not None and len(ids) < 200:
        response = request.execute()
        ids.extend(item["contentDetails"]["videoId"] for item in response.get("items", []))
        request = youtube.playlistItems().list_next(request, response)
    found = []
    for start in range(0, len(ids), 50):
        batch = youtube.videos().list(
            part="status", id=",".join(ids[start:start + 50]), maxResults=50).execute()
        for video in batch.get("items", []):
            when = (video.get("status") or {}).get("publishAt")
            if when:
                found.append(datetime.fromisoformat(when.replace("Z", "+00:00")))
    return found


def main():
    """Print the next free slot, as UTC, for --publish-at.

    Asks the channel what is already queued when it can. A build that
    cannot reach the API still gets a slot rather than no answer: one
    video landing on an occupied slot is a worse outcome than no video.
    """
    taken = []
    try:
        # The repository root, because a script's own directory is what
        # Python puts on the path, not the directory it was run from.
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from youtube_tools.youtube_client import get_authenticated_service

        taken = scheduled_publish_times(get_authenticated_service())
    except Exception as error:  # noqa: BLE001 - a slot beats no answer
        print(f"[slot] Could not read the queue ({error}); taking the next slot blind.",
              file=sys.stderr)
    chosen = next_slot(taken=taken)
    if taken:
        print(f"[slot] {len(taken)} video(s) already queued; this one goes out "
              f"{chosen:%a %d %b %H:%M} Eastern.", file=sys.stderr)
    print(chosen.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S+00:00"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
