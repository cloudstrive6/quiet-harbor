"""Look for names, places, logins and local paths in everything this repo would make public: every tracked file, every
version in history, and every commit's author, date and message.

It first plants each kind of thing in a throwaway repo and must find them all, or it stops: a scan that finds nothing
proves nothing until then. private/names.txt (never tracked) adds one word or /regex/ a line: names, handles, ids, zones.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES = {
    "google key": r"\bGOCSPX-[\w-]{10,}|\b1//0[\w-]{20,}|\bya29\.[\w-]{10,}|\bAIza[\w-]{30,}|\d{6,}-\w{20,}\.apps\.googleusercontent",
    "meta token": r"\bEAA[A-Za-z0-9]{30,}",
    "github token": r"\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}",
    "telegram token": r"\b\d{8,10}:[\w-]{35}\b",
    "key block": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "email": r"(?<![\w.+-])(?!noreply@anthropic\.com(?![\w.-]))[\w.+-]+@(?!example\.invalid\b)[\w-]+(\.[\w-]+)+",
    "local path": r"\b[A-Za-z]:[\\/]{1,2}[A-Za-z][\w .-]*[\\/]|/(?:home|Users)/\w+",
    "long id": r"(?<![\w.=/-])\d{13,}(?![\w])",
}
PLANTS = {"google key": "GOCSPX-" + "a" * 20, "meta token": "EAA" + "b" * 40, "github token": "ghp_" + "c" * 30, "telegram token": "123456789:" + "d" * 35,
          "key block": "-----BEGIN RSA PRIVATE" + " KEY", "email": "someone" + "@mail.com", "local path": "C:" + "\\Users\\someone\\x", "long id": "17841" + "4" * 12}


def git(*a, cwd=ROOT) -> str:
    """Always the repo in cwd. A hook in a linked worktree gets GIT_DIR and friends, which would send the planted commits below
    into the real repo."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, env={**env, "TZ": "UTC0"}).stdout.decode("utf-8", "replace")


def scan(root: Path, rules: dict) -> list[tuple[str, str]]:
    hits = []

    def look(where, text):
        text = text.replace("kiwisolver==", "")      # a package's name in a list of pins, not a hint about anybody
        for name, rx in rules.items():
            if re.search(rx, text, re.I if name.startswith("word") else 0):
                hits.append((name, where))
    for f in git("ls-files", "-z", cwd=root).split("\0"):
        if f and (root / f).is_file():
            raw = (root / f).read_bytes()
            if f == "state.enc" and re.fullmatch(rb"gAAAAA[\w=-]+\s*", raw):
                continue                            # sealed: its random letters would spell short words by chance
            look(f, f + "\n" + raw.decode("utf-8", "replace") + (raw.decode("utf-16-le", "replace") if b"\0" in raw else ""))
    if git("rev-list", "--all", "-n1", cwd=root):
        for line in git("log", "--all", "--format=%H%x1f%an %ae %cn %ce%x1f%ad %cd%x1f%B%x1e", "--date=raw", cwd=root).split("\x1e"):
            if line.strip():
                h, who, dates, msg = line.strip().split("\x1f")
                # One historical bot identity used a generic GitHub placeholder.
                # Keep the message, dates, other commits and all file content in scope.
                if h == "4d297efe8a4a88ecd103b68db9bbc1aa31c50ab2":
                    who = who.replace("editorial-maintenance" + "@users.noreply.github.com", "bot@example.invalid")
                look("commit " + h, who + "\n" + msg)
                if re.findall(r"[+-]\d{4}", dates) != ["+0000", "+0000"]:
                    hits.append(("time zone", "commit " + h))
        look("history", "\n".join(x[1:] for x in git("log", "--all", "-p", "--no-color", cwd=root).splitlines() if x[:1] in "+-"))
    return hits


def prove(rules: dict, plants: dict) -> None:
    with tempfile.TemporaryDirectory() as t:
        r = Path(t)
        git("init", "-q", cwd=r)
        who = ["-c", "user.name=x", "-c", "user.email=x@example.invalid", "-c", "core.hooksPath=/dev/null"]
        for i, (name, text) in enumerate(plants.items()):
            (r / f"f{i}.txt").write_text(f"before {text} after", encoding="utf-8")
        git("add", ".", cwd=r)
        found = {n for n, _ in scan(r, rules)}
        git(*who, "commit", "-qm", "msg " + " ".join(plants.values()), "--date=2026-01-01T00:00:00+0500", cwd=r)
        for i in range(len(plants)):
            (r / f"f{i}.txt").unlink()
        git(*who, "commit", "-qam", "clean", cwd=r)
        later = scan(r, rules)                      # gone from the files, still in the history
        ok = found >= set(plants) and {n for n, w in later if w == "history"} >= set(plants) \
            and {n for n, w in later if w.startswith("commit")} >= {*plants, "time zone"}
        if not ok:
            raise SystemExit("The scan missed something it was given. Do not trust it.")
        (r / "f0.txt").write_text("nothing here", encoding="utf-8")


def main() -> int:
    rules, plants = dict(RULES), dict(PLANTS)
    f = ROOT / "private" / "names.txt"
    words = [w.strip() for w in f.read_text(encoding="utf-8").splitlines() if w.strip()] if f.exists() else []
    for i, w in enumerate(words):
        rules[f"word {i + 1}"] = w[1:-1] if w[0] == w[-1] == "/" else re.escape(w)
        if w[0] != "/":
            plants[f"word {i + 1}"] = w
    prove(rules, plants)
    print(f"proved on {len(plants)} planted things ({len(words)} private words)")
    if git("ls-files", "private", ".env"):
        print("FOUND: a private file is tracked")
        return 1
    hits = scan(ROOT, rules)
    for name, where in hits:
        print("FOUND", name, "in", where)
    print("clean" if not hits else f"{len(hits)} found")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
