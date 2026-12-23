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


def test_an_unrecorded_upload_can_be_recorded_without_sending_it_again(monkeypatch):
    """A failed write-back leaves a build that is on the channel and
    does not know it: unschedulable by build id, and liable to be
    uploaded a second time."""
    from youtube_tools import upload_build

    written = {}
    monkeypatch.setattr(upload_build.gh, "write_json",
                        lambda repo, token, branch, path, payload, message:
                        written.update(payload=payload, message=message))

    class Args:
        record_video_id = " abc123 "
        build_id = "compare-x-20261221223744"
        branch = "cars-output"
        force = False

    upload_build.record_existing("o/r", "t", Args(), {"title": "T"}, "p/upload.json")
    assert written["payload"]["video_id"] == "abc123"
    assert written["payload"]["video_url"] == "https://youtu.be/abc123"
    assert written["payload"]["status"] == "uploaded"
    assert written["payload"]["title"] == "T", "it must not blank the listing"
    assert "abc123" in written["message"]


def test_recording_over_a_different_video_needs_force(monkeypatch):
    """Two ids for one build means one of them is a video nobody is
    tracking any more."""
    from youtube_tools import upload_build

    monkeypatch.setattr(upload_build.gh, "write_json", lambda *a, **k: None)

    class Args:
        record_video_id = "new1"
        build_id = "b"
        branch = "cars-output"
        force = False

    try:
        upload_build.record_existing("o/r", "t", Args(), {"video_id": "old1"}, "p")
    except SystemExit as error:
        assert "already recorded as old1" in str(error)
    else:
        raise AssertionError("it overwrote a recorded video silently")

    forced = Args()
    forced.force = True
    upload_build.record_existing("o/r", "t", forced, {"video_id": "old1"}, "p")


def test_the_workflow_offers_the_repair():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "youtube-upload.yml").read_text())
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert "record_video_id" in inputs
    step = [s for s in workflow["jobs"][list(workflow["jobs"])[0]]["steps"]
            if "--record-video-id" in str(s.get("run") or "")][0]
    # Through an env var, never interpolated into the command line.
    assert "RECORD_VIDEO_ID" in step["env"]
    assert "${{ inputs.record_video_id }}" not in step["run"]
