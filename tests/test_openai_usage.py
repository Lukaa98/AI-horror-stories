import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "cars" / "automation")]

import openai_retry  # noqa: E402
import openai_usage  # noqa: E402


@pytest.fixture(autouse=True)
def _clean():
    openai_usage.reset()
    yield
    openai_usage.reset()


def _response(model, got_in=0, got_out=0, total=None, style="responses"):
    """A stand-in for one API response, in the shape that endpoint uses."""
    class Usage:
        pass

    usage = Usage()
    if style == "responses":
        usage.input_tokens, usage.output_tokens = got_in, got_out
        usage.total_tokens = total if total is not None else got_in + got_out
    elif style == "chat":
        usage.prompt_tokens, usage.completion_tokens = got_in, got_out
        usage.total_tokens = total if total is not None else got_in + got_out
    else:
        usage = None

    class Response:
        pass

    response = Response()
    response.model = model
    if usage is not None:
        response.usage = usage
    return response


def test_every_call_through_the_retry_wrapper_is_counted():
    """One hook, on purpose. Every paid call in this pipeline goes through
    with_openai_retry, so a new call site cannot be added without being
    metered and no call site has to remember anything."""
    openai_retry.with_openai_retry(lambda: _response("gpt-6.2-sol", 12000, 1800))
    for _ in range(14):
        openai_retry.with_openai_retry(lambda: _response("gpt-4o-mini", 900, 40))
    totals = openai_usage.totals()
    assert totals["gpt-6.2-sol"]["calls"] == 1
    assert totals["gpt-6.2-sol"]["total"] == 13800
    assert totals["gpt-4o-mini"]["calls"] == 14
    assert totals["gpt-4o-mini"]["input"] == 12600


def test_the_other_endpoints_name_their_tokens_differently():
    """The Responses API and the chat API disagree about these names, and
    a counter that knew only one would silently record zeros for half a
    build -- which looks exactly like a stage that costs nothing."""
    openai_usage.record(_response("gpt-4o", 500, 100, style="chat"))
    assert openai_usage.totals()["gpt-4o"]["input"] == 500
    assert openai_usage.totals()["gpt-4o"]["output"] == 100


def test_a_response_with_no_usage_still_counts_as_a_call():
    """Audio endpoints often return none. A call that cannot report its
    tokens is still a call that was paid for, and hiding it would make a
    stage look free."""
    openai_usage.record(_response("gpt-audio", style="none"))
    row = openai_usage.totals()["gpt-audio"]
    assert row["calls"] == 1
    assert row["total"] == 0


def test_counting_never_breaks_a_build():
    """Bookkeeping must not be able to fail a render that has otherwise
    succeeded."""
    class Hostile:
        @property
        def usage(self):
            raise RuntimeError("no")

        @property
        def model(self):
            raise RuntimeError("no")

    openai_usage.record(Hostile())  # must not raise
    # And the wrapper still returns what the call returned.
    sentinel = _response("gpt-4o-mini", 1, 1)
    assert openai_retry.with_openai_retry(lambda: sentinel) is sentinel


def test_a_failing_call_is_not_counted_as_a_success():
    calls = []

    def boom():
        calls.append(1)
        raise ValueError("permanent")

    with pytest.raises(ValueError):
        openai_retry.with_openai_retry(boom)
    assert openai_usage.totals() == {}
    assert len(calls) == 1


def test_the_table_leads_with_the_biggest_consumer():
    openai_usage.record(_response("small", 100, 10))
    openai_usage.record(_response("huge", 90000, 9000))
    lines = openai_usage.summary_lines()
    body = [line for line in lines if "model" not in line and "ALL" not in line]
    assert "huge" in body[0], lines


def test_the_table_says_tokens_are_not_money():
    """The mistake this table exists to stop: a token on the newest large
    model can cost a hundred times a token on a mini, so the biggest row
    is not automatically the biggest line on the bill."""
    openai_usage.record(_response("gpt-4o-mini", 90000, 500))
    openai_usage.record(_response("gpt-6.2-sol", 9000, 2000))
    joined = "\n".join(openai_usage.summary_lines())
    assert "not money" in joined, joined


def test_an_empty_build_says_so_rather_than_printing_nothing():
    assert "No paid calls" in "\n".join(openai_usage.summary_lines())


def test_a_build_reports_what_it_spent():
    """The report has to actually run at the end of a build, not merely
    exist -- which is the failure mode two features in this repo already
    had: written, tested, and never called."""
    import inspect

    import single_car_short

    source = inspect.getsource(single_car_short.build_short)
    assert "openai_usage.print_summary()" in source
    # After the video is written, so a build that fails still fails loudly
    # rather than being summarised.
    assert source.index("render_narrator_video") < source.index("openai_usage.print_summary()")
