"""Tells a confirmed subscription usage limit from every other error."""
import json
import re

# Only explicit usage-limit wording counts: "You've hit your ... limit", "usage limit reached", "weekly/session/5-hour limit
# reached", "limit <dot> resets ...", "out of extra usage". A plain `rate_limit`, "hit your rate limit", an HTTP 429, "context limit reached" or a
# timeout does not.
LIMIT = re.compile(r"hit your (?!(?:[\w -]*\b)?rate )(?:[\w -]{0,35})limit\b|usage limit (?:hit|reached|exceeded)|"
                   r"(?:weekly|session|subscription|\d+-hour) limit (?:reached|hit|exceeded)|"
                   r"limit [\u00b7\u2022\u2219] resets|reached your (?:weekly|session|usage|subscription|\d+-hour) limit\b|"
                   r"out of (?:extra usage|usage credits)\b", re.I)


def final_result(lines):
    last = {}
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            last = event
    return last


def classify(lines, rc):
    """0 fine, 75 a confirmed usage limit, 1 anything else."""
    last = final_result(lines)
    if not last.get("is_error"):
        return 0 if last and rc == 0 else 1
    return 75 if LIMIT.search(str(last.get("result", "")) + " " + str(last.get("errors", ""))) else 1
