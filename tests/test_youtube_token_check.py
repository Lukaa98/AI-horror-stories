"""A dead publishing token should be known before the build, not after."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from youtube_tools.check_token import channel_is_reachable, main  # noqa: E402


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def execute(self):
        return self.payload


class _Channels:
    def __init__(self, payload):
        self.payload = payload

    def list(self, **kwargs):
        return _Response(self.payload)


class _YouTube:
    def __init__(self, payload):
        self.payload = payload

    def channels(self):
        return _Channels(self.payload)


def test_a_live_token_names_the_channel():
    ok, detail = channel_is_reachable(
        lambda: _YouTube({"items": [{"snippet": {"title": "ChasingRedLine"}}]}))
    assert ok and detail == "ChasingRedLine"


def test_an_expired_token_says_what_to_do_about_it():
    """Every step of a build succeeded and the upload failed at the very
    end with invalid_grant, twice in one morning. The message has to name
    the cure, because the cure is a button somebody has to press."""
    def explode():
        raise RuntimeError(
            "('invalid_grant: Token has been expired or revoked.', {'error': 'invalid_grant'})")

    ok, detail = channel_is_reachable(explode)
    assert not ok
    assert "Re-authorise" in detail
    assert "seven days" in detail
    assert "In production" in detail


def test_credentials_that_answer_with_no_channel_are_not_a_pass():
    ok, detail = channel_is_reachable(lambda: _YouTube({"items": []}))
    assert not ok and "no channel" in detail


def test_any_other_failure_is_reported_as_itself():
    def explode():
        raise RuntimeError("the network is on fire")

    ok, detail = channel_is_reachable(explode)
    assert not ok and "on fire" in detail


def test_it_never_stops_the_build(monkeypatch, capsys):
    """The video is worth making either way: it is committed to the
    output branch and uploads the moment the token is renewed."""
    import youtube_tools.check_token as module

    monkeypatch.setattr(module, "channel_is_reachable", lambda *a, **k: (False, "dead"))
    assert main() == 0
    assert "CANNOT PUBLISH" in capsys.readouterr().out


def test_the_daily_build_asks_before_it_spends_anything():
    """Two scheduled runs each spent twenty-five minutes and a real bill
    to produce a video that could not be published, because the token
    was only exercised by the upload at the very end."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    steps = workflow["jobs"]["build"]["steps"]
    names = [step.get("name") or step.get("uses") for step in steps]
    check = names.index("Can we still publish?")
    assert check < names.index("Build one car"), names
    assert check < names.index("Build a comparison"), names
    # And it must not be what stops the build: the video is worth making.
    assert steps[check].get("continue-on-error") is True


def test_a_dead_token_does_not_fail_the_run_or_lose_the_video():
    """The build is committed to the output branch either way, and the
    summary has to say how to send it up once the token is renewed."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "cars-daily.yml").read_text())
    steps = {step.get("name"): step for step in workflow["jobs"]["build"]["steps"]}
    publish = steps["Publish it"]
    assert publish.get("continue-on-error") is True
    assert publish.get("id") == "publish"
    # The commit happens before the upload, so a failed upload keeps it.
    order = [step.get("name") for step in workflow["jobs"]["build"]["steps"]]
    assert order.index("Commit the build") < order.index("Publish it")
    said = steps["Say what happened"]["run"]
    assert "steps.publish.outcome" in said
    assert "Re-authorise" in said and "Upload a build" in said
