"""The upload happening and the note of it being written are two things.

A token that had expired made the second one fail, and the run reported
failure for an upload that had already put the video on the channel.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from youtube_tools import gh  # noqa: E402


def test_a_github_refusal_says_which_token_and_what_it_means(monkeypatch):
    """It surfaced as a bare "HTTP Error 403: Forbidden" at the bottom of
    a traceback, which names neither the token nor the cure."""
    import io
    import json
    import urllib.error

    def refuse(request, timeout=None):
        raise urllib.error.HTTPError(
            "https://api.github.com/repos/x/y/contents/z", 403, "Forbidden", {},
            io.BytesIO(json.dumps({"message": "Resource not accessible"}).encode()))

    monkeypatch.setattr(gh.urllib.request, "urlopen", refuse)
    try:
        gh.api("x/y", "token", "/contents/z", method="PUT", body={})
    except RuntimeError as error:
        text = str(error)
        assert "403" in text
        assert "Resource not accessible" in text
        assert "GH_PAT" in text
        assert "expired" in text
    else:
        raise AssertionError("a 403 passed silently")


def test_a_missing_file_is_still_just_none(monkeypatch):
    import io
    import urllib.error

    def missing(request, timeout=None):
        raise urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(gh.urllib.request, "urlopen", missing)
    assert gh.api("x/y", "token", "/contents/z") is None


def test_a_failed_write_back_does_not_report_the_upload_as_failed():
    """Reporting failure hides a video that is already on the channel,
    and invites somebody to upload it again."""
    import inspect

    from youtube_tools import upload_build

    source = inspect.getsource(upload_build.main)
    index = source.index('f"youtube: uploaded {args.build_id} as {video_id}"')
    around = source[max(0, index - 400):index + 700]
    assert "try:" in around
    assert "UPLOADED but could not record it" in around
    assert "return 0" in around
