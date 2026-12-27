"""Break one rule at a time in a copy of this repo and check that the tests notice.   python tests/breaks.py [word]

A break only counts as caught when a test fails. A run that takes too long, or a break that no longer fits the code, does not.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUB, PLAT, STORE, YML = "harbor/publisher.py", "harbor/platforms.py", "harbor/store.py", ".github/workflows/publish.yml"
INTENT = "        self.save()                                 # the intent is on record before anything is sent\n"
BREAKS = [
    ("a second try without asking", PUB, "        if r[\"tries\"] and seen != NOT:", "        if False:"),
    ("no search before the first try", PUB, "        if seen == LIVE:", "        if seen == LIVE and r[\"tries\"]:"),
    ("first try without a search answer", PUB, "or (seen != NOT and not fresh)", ""),
    ("old posts count", PLAT, ">= when(r[\"first_at\"]) - dt.timedelta(minutes=minutes)", "> when(\"2000-01-01T00:00:00Z\")"),
    ("only the opening is compared", "harbor/core.py", ".strip().lower()", ".strip().lower()[:60]"),
    ("same Facebook words allowed", PUB, ',\n                short_hash("f" + norm(c["facebook"]))]', "]"),
    ("slot open again after a repair", PUB, ' and iso(slot) > self.S.get("repaired", "")', ""),
    ("repair tells nobody", PUB, "        if new:\n", "        if False:\n"),
    ("broken upload found again", PLAT, 'if (self.listed(vid) or {}).get("uploadStatus") not in self.BROKEN:', "if True:"),
    ("broken upload kept", PLAT, '        if s and s.get("uploadStatus") in self.BROKEN:\n            for k in ("vid", "session"):            #', '        if False:\n            for k in ("vid", "session"):            #'),
    ("new draft shows late", "enqueue.py", "for wait in (0, 2, 4, 8, 16):", "for wait in (0,):"),
    ("rename loses the queue label", "enqueue.py", '"-f", f"tag_name={tag}", ', ""),
    ("used mark loses the queue label", STORE, '"tag_name": tag, ', ""),
    ("item taken while it changes", "enqueue.py", 'if self.on_hold(tag).get("name") != "hold":', "if False:"),
    ("intent not saved first", PUB, INTENT, '        r["tries"] -= 1; self.save(); r["tries"] += 1\n'),
    ("sent before the release is marked", PUB, "        self.mark(x)\n        log(\"trying\"", "        log(\"trying\""),
    ("older record accepted", PUB, 'if q["used"] - known(self.S):', "if False:"),
    ("new record beside an old queue", STORE, 'if self.queue()["all"]:', "if False:"),
    ("missing record starts empty", STORE, 'raise Stop("state_missing")', "s = self.empty([])"),
    ("another run's write taken for ours", STORE, "if sha == mine:", "if sha != self.sha:"),
    ("clash ignored", STORE, '            if sha != self.sha:\n                raise Stop("another_run_active")', '            body["sha"] = self.sha = sha'),
    ("late limit ignored", PUB, "in_time = now - slot <= LATE", "in_time = True"),
    ("late claim has no time of its own", PUB, '"until": iso(now + POST_FOR)', '"until": iso(slot + LATE)'),
    ("switch accepts anything", "harbor/__main__.py", '== "yes"', '!= "no"'),
    ("three tries", "harbor/core.py", "MAX_TRIES = 2", "MAX_TRIES = 3"),
    ("approval not checked at the claim", PUB, 'if box["digest"] != gates.digest(item.meta, box["video_sha"], box["cover_sha"]) or box["video_sha"][:12] != item.id:', "if False:"),
    ("approval not checked later", PUB, 'ok = box["digest"] == x["digest"] and', "ok ="),
    ("catch-up takes uncertain ones", PUB, 'r["state"] in ("failed", "halted") and not r["tries"]', 'r["state"] in ("failed", "halted", "unsure")'),
    ("catch-up ignores the switch", PUB, '        queue = self.open()["items"]\n        if not self.enabled:', '        queue = self.open()["items"]\n        if False:'),
    ("alerts kept in memory only", PUB, "        self.S[\"outbox\"][key] = WORDS[word].format(**kw)\n        self.save()", "        self.S[\"outbox\"][key] = WORDS[word].format(**kw)"),
    ("dead timer not noticed", PUB, 'if self.S["backup"] >= 2:', "if False:"),
    ("no sign of life", PUB, 'iso(slot), iso(now), "slot"', 'iso(slot), iso(now), "state"'),
    ("quiet repo falls asleep", PUB, "        if not self.enabled:\n            if now", "        if not self.enabled:\n            if False and now"),
    ("YouTube public at once", PLAT, '"status": self.status_body(item, "private")}\n            a =', '"status": self.status_body(item, "public")}\n            a ='),
    ("made for kids", PLAT, '"selfDeclaredMadeForKids": False, "embeddable"', '"selfDeclaredMadeForKids": True, "embeddable"'),
    ("altered-content label always off", PLAT, '"containsSyntheticMedia": item.meta["youtube_altered_content"]', '"containsSyntheticMedia": False'),
    ("altered-content label not confirmed", PLAT, 'if item.meta["youtube_altered_content"] and got', "if False and got"),
    ("Facebook accepted forgotten", PLAT, '        r["accepted"] = True\n        for', "        for"),
    ("any Facebook page reads as hidden", PLAT, 'if re.search(r"video unavailable|this video may no longer exist|this content isn\'t available", seen)', 'if "unavailable" in t.lower()'),
    ("hidden reel ignored", PLAT, 'return "hidden"                         #', "return True  #"),
    ("one hidden look is enough", PLAT, " \\\n                and self.stranger(f\"https://www.facebook.com/reel/{r['vid']}/\") == \"hidden\":", ":"),
    ("TikTok failure believed", PLAT, "raise Doubt ", "raise Refused "),
    ("TikTok failure believed later", PLAT, "in seen.values()) else DOUBT", "in seen.values()) else NOT"),
    ("TikTok list not asked after a failure", PLAT, "                if self.on_feed(item, r):\n", "                if False:\n"),
    ("TikTok list not asked later", PLAT, "        if self.on_feed(item, r):\n            return LIVE", "        if False:\n            return LIVE"),
    ("TikTok private", PLAT, '"privacy_status": "public"', '"privacy_status": "private"'),
    ("index at the end allowed", "harbor/gates.py", "if not streamable(video):", "if False:"),
    ("30 fps allowed", "harbor/gates.py", "m[\"fps\"] != FPS", "not 24 <= m[\"fps\"] <= 60"),
    ("error text printed", "harbor/__main__.py", 'print("run_failed", os', 'print("run_failed", e, os'),
    ("repo key replaced", "push_secrets.py", '    if there:\n', "    if False:\n"),
    ("new key when this PC has none", "push_secrets.py", "if there and not key:", "if False:"),
    ("secrets to another repo", "push_secrets.py", "if code or not m or m[1].casefold() != repo.casefold():", "if False:"),
    ("used video queued again", "enqueue.py", ' or (rel and rel.get("name") == "used")', ""),
    ("crash report always", YML, "if: failure()", "if: always()"),
    ("crash report never", YML, "if: failure()", "if: cancelled()"),
    ("runs on forks", YML, "    if: github.ref == 'refs/heads/main' && github.event.repository.fork == false\n    runs-on: ubuntu-24.04\n    timeout-minutes: 60", "    if: github.ref == 'refs/heads/main'\n    runs-on: ubuntu-24.04\n    timeout-minutes: 60"),
    ("runs on any branch", YML, "    if: github.ref == 'refs/heads/main' && github.event.repository.fork == false\n    runs-on: ubuntu-24.04\n    timeout-minutes: 60", "    if: github.event.repository.fork == false\n    runs-on: ubuntu-24.04\n    timeout-minutes: 60"),
    ("studio woken on forks", YML, "    if: github.ref == 'refs/heads/main' && github.event.repository.fork == false\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5", "    if: github.ref == 'refs/heads/main'\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5"),
    ("runs overlap", YML, "group: publish\n", "group: publish-${{ github.run_id }}\n"),
    ("hung run never reported", YML, "        timeout-minutes: 50 ", "        # "),
]


def one(b):
    name, file, old, new = b
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        d = Path(t) / "r"
        shutil.copytree(ROOT, d, ignore=shutil.ignore_patterns(".venv", ".git", "private", "__pycache__"))
        text = (d / file).read_text(encoding="utf-8")
        if text.count(old) != 1:
            return name, "DOES NOT FIT"
        (d / file).write_text(text.replace(old, new), encoding="utf-8", newline="\n")
        # the slow tests with real video files only matter for the file gates
        parts = [("test_parts.py", ["Media"])] if file == "harbor/gates.py" else [
            ("test_parts.py", ["Privacy", "Workflow"]), ("test_publisher.py", ["Lost", "Rules", "Items"]), ("test_publisher.py", [])]        # quick ones first
        for part, names in parts:
            only = [x for n in names for x in ("-k", n)]
            try:
                r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-f", "-s", "tests", "-p", part, *only], cwd=d, capture_output=True, text=True, timeout=900)
            except subprocess.TimeoutExpired:
                return name, "TOO SLOW"
            if r.returncode:
                hit = [x for x in r.stderr.splitlines() if x.startswith(("FAIL:", "ERROR:"))]
                return name, "caught by " + hit[0].split()[1] if hit else "NOT RUN"
        return name, "MISSED"


if __name__ == "__main__":
    chosen = [b for b in BREAKS if not sys.argv[1:] or sys.argv[1] in b[0]]
    bad = 0
    with ThreadPoolExecutor(min(3, os.cpu_count() or 1)) as pool:
        for name, said in (f.result() for f in as_completed([pool.submit(one, b) for b in chosen])):
            bad += not said.startswith("caught")
            print(f"{name}: {said}", flush=True)
    print(f"{len(chosen) - bad} of {len(chosen)} breaks caught")
    sys.exit(bool(bad))
