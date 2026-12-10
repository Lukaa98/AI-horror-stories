"""Can this run reach the channel? Asked before a build, not after it.

The refresh token Actions uses is minted by the re-authorise button, and
while the Google app is in Testing a refresh token expires after seven
days. When it does, every step of a build still succeeds -- the research,
the render, the gate, the commit -- and the upload at the very end fails
with "invalid_grant: Token has been expired or revoked". Two scheduled
runs went that way on the same morning, each spending twenty-five minutes
and a real bill to produce a video that could not be published.

The video is still worth building: it is committed to the output branch
and can be uploaded the moment the token is renewed. So this reports
rather than blocks, early enough that the log says what is wrong at the
top instead of at the bottom.
"""
import sys


def channel_is_reachable(build_service=None):
    """(True, title) if the channel answers, (False, why) if it does not."""
    try:
        if build_service is None:
            from youtube_tools.youtube_client import get_authenticated_service

            build_service = get_authenticated_service
        youtube = build_service()
        response = youtube.channels().list(part="snippet", mine=True).execute()
        items = response.get("items") or []
        if not items:
            return False, "the credentials work but no channel came back"
        return True, items[0]["snippet"]["title"]
    except Exception as error:  # noqa: BLE001 - the reason is the whole point
        text = str(error)
        if "invalid_grant" in text or "expired or revoked" in text:
            return False, (
                "the refresh token has expired or been revoked. While the Google app is "
                "in Testing a refresh token lasts seven days. Run the "
                "\"YouTube - Re-authorise (Manual)\" workflow to mint a new one, or move "
                "the app to In production in the Google Cloud console to stop it expiring."
            )
        return False, text


def main():
    ok, detail = channel_is_reachable()
    print(f"[youtube] Channel reachable: {detail}" if ok
          else f"[youtube] CANNOT PUBLISH -- {detail}", flush=True)
    # Zero either way: a dead token must not stop the video being made.
    # It is committed to the output branch and uploads once renewed.
    return 0


if __name__ == "__main__":
    sys.exit(main())
