"""Count what a build actually spends, per model, and say so at the end.

Written because a whole afternoon nearly went into making the photo review
cheaper. The review runs ten to twenty times a build, which sounds like
the place the money goes -- and it is on gpt-4o-mini-class work, while the
research call next to it runs on whatever the newest, largest model on the
account is, with web search, up to three times. Nobody knew which of those
was the bill, because nothing had ever counted.

So this counts. Not an estimate and not a price: token counts per model,
measured off the responses the API already returns, printed at the end of
a build. Prices change and differ per account, so turning tokens into
money is left to whoever reads the OpenAI dashboard next to this table --
the useful half is knowing that one stage is a hundred times another, and
that is a ratio, which needs no price list at all.

Deliberately one hook. Every paid call in this pipeline goes through
with_openai_retry, so recording there catches the research, the repairs,
the classifications, the photo review and the narration without touching
a single call site -- and cannot drift out of date when a new one is
added.
"""
import threading


# model -> {"calls": n, "input": n, "output": n, "total": n, "other": n}
_TOTALS = {}
_LOCK = threading.Lock()


def _usage_of(response):
    """(input, output, total) from whatever shape the response carries.

    Defensive on purpose. The Responses API, the chat API and the audio
    endpoints do not agree on these names, and an audio response may carry
    no usage at all -- none of which is worth an exception inside a build
    that has otherwise succeeded.
    """
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    def read(*names):
        for name in names:
            value = getattr(usage, name, None)
            if isinstance(value, (int, float)):
                return int(value)
        return 0
    got_in = read("input_tokens", "prompt_tokens")
    got_out = read("output_tokens", "completion_tokens")
    total = read("total_tokens") or (got_in + got_out)
    if not (got_in or got_out or total):
        return None
    return got_in, got_out, total


def record(response, model=None):
    """Note one call's usage. Never raises: this is bookkeeping."""
    try:
        name = model or getattr(response, "model", None) or "unknown"
        counts = _usage_of(response)
        with _LOCK:
            row = _TOTALS.setdefault(str(name), {"calls": 0, "input": 0, "output": 0, "total": 0})
            row["calls"] += 1
            if counts:
                got_in, got_out, total = counts
                row["input"] += got_in
                row["output"] += got_out
                row["total"] += total
    except Exception:  # noqa: BLE001 - a counter must never break a build
        pass


def totals():
    with _LOCK:
        return {model: dict(row) for model, row in _TOTALS.items()}


def reset():
    with _LOCK:
        _TOTALS.clear()


def summary_lines():
    """The table, biggest spender first, as lines of text."""
    rows = totals()
    if not rows:
        return ["[usage] No paid calls were made."]
    ordered = sorted(rows.items(), key=lambda item: item[1]["total"], reverse=True)
    width = max(len(model) for model, _ in ordered)
    lines = [f"[usage] {'model'.ljust(width)}  calls      input     output      total"]
    for model, row in ordered:
        lines.append(
            f"[usage] {model.ljust(width)}  {row['calls']:>5}  {row['input']:>9,}  "
            f"{row['output']:>9,}  {row['total']:>9,}")
    grand = sum(row["total"] for row in rows.values())
    calls = sum(row["calls"] for row in rows.values())
    lines.append(f"[usage] {'ALL'.ljust(width)}  {calls:>5}  {'':>9}  {'':>9}  {grand:>9,}")
    # The ratio is the point. A model that is 1% of the tokens is not where
    # a build's money goes, however many times it was called.
    if grand:
        top_model, top_row = ordered[0]
        share = top_row["total"] / grand * 100
        lines.append(f"[usage] {top_model} is {share:.0f}% of this build's tokens.")
    if len(ordered) > 1:
        # Said out loud because it is the mistake this table exists to
        # stop. Tokens are not money: a token on the newest large model
        # can cost a hundred times a token on a mini, so the biggest row
        # here is not automatically the biggest line on the bill. Read
        # these counts next to the per-model prices, not instead of them.
        lines.append("[usage] Tokens, not money -- a large model's token costs many times a "
                     "mini's. Price these per model.")
    return lines


def print_summary():
    for line in summary_lines():
        print(line)
