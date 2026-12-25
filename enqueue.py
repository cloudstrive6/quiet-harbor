"""Put a finished video in the queue, or look at the queue. Works on a PC and in a cloud job (needs `gh` signed in).

  python enqueue.py add VIDEO.mp4 META.json [--cover COVER.jpg] [--replace]
  python enqueue.py list

META.json (all six fields, nothing else):
  {"title": "...", "captions": {"youtube": "...", "facebook": "...", "instagram": "...", "tiktok": "..."},
   "hashtags": ["#one", "#two"], "approved": true, "ai_generated": true, "youtube_altered_content": false}

The item is refused if any gate fails, so nothing broken waits in the queue. An item with "approved": false may be
queued; it is held and never posted. Run `add --replace` on it with "approved": true to release it, or to fix its words.
STATE_KEY comes from the environment, or on a PC from Windows Credential Manager (see private/local.json in README).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from harbor import gates
from harbor.core import Box, Stop, known

HERE = Path(__file__).resolve().parent


def run(args, data: bytes | None = None) -> tuple[int, bytes]:
    r = subprocess.run(args, input=data, capture_output=True)
    return r.returncode, r.stdout


def local() -> dict:
    f = HERE / "private" / "local.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def settings() -> tuple[str, Box, list]:
    conf = local()
    repo = os.environ.get("GITHUB_REPOSITORY") or conf.get("repo")
    key = os.environ.get("STATE_KEY")
    if not key and conf.get("vault"):
        from pc_vault import read
        key = read(conf["vault"] + "STATE_KEY")
    if not repo or not key:
        raise SystemExit("Need the repo name and STATE_KEY (environment, or private/local.json).")
    c = HERE / "private" / "config.json"
    text = os.environ.get("CONFIG") or (c.read_text(encoding="utf-8") if c.exists() else "")
    if not text:
        raise SystemExit("Need CONFIG (environment, or private/config.json).")
    return repo, Box(key), json.loads(text)["banned_words"]


class Queue:
    def __init__(self, repo, box, banned=(), run=run, sleep=time.sleep):
        self.repo, self.box, self.banned, self.run, self.sleep = repo, box, banned, run, sleep

    def gh(self, *args, ok404=False) -> bytes:
        code, out = self.run(["gh", *args])
        if code:
            if ok404 and b'"404"' in out:
                return b""
            raise SystemExit(f"gh {args[0]} failed. Nothing was released.")
        return out

    def record(self) -> dict:
        out = self.gh("api", f"repos/{self.repo}/contents/state.enc?ref=main", ok404=True)
        if not out:
            raise SystemExit("The post record is missing, so nothing was queued. In a repo that has ever posted, do not make a new one: read \"Lost record\" in the README.")
        return self.box.open(base64.b64decode(json.loads(out)["content"]))

    def releases(self) -> dict:
        out, page = {}, 1
        while True:
            rows = json.loads(self.gh("api", f"repos/{self.repo}/releases?per_page=100&page={page}"))
            out.update({r["tag_name"]: r for r in rows if r["tag_name"].startswith("q-")})
            if len(rows) < 100:
                return out
            page += 1

    def rename(self, rel, tag, name) -> None:
        """The tag goes along: GitHub gives a draft a new "untagged-..." tag when it is left out, and the queue would lose it."""
        now = json.loads(self.gh("api", "-X", "PATCH", f"repos/{self.repo}/releases/{rel['id']}", "-f", f"tag_name={tag}", "-f", f"name={name}", "-F", "draft=true"))
        if (now.get("tag_name"), now.get("name"), now.get("draft")) != (tag, name, True):
            raise SystemExit("GitHub did not keep the queue label. Look at the releases before the next slot.")

    def on_hold(self, tag) -> dict:
        """The draft as GitHub lists it. A new draft or a new name can take some seconds to show."""
        for wait in (0, 2, 4, 8, 16):
            if wait:
                self.sleep(wait)
            rel = self.releases().get(tag)
            if rel and rel.get("name") == "hold":
                break
        return rel or {}

    def add(self, video: Path, meta: dict, cover: Path | None = None, replace=False) -> str:
        bad = [b for b in gates.text_problems(meta, self.banned) if b != "not_approved"] + gates.file_problems(video, cover)
        if bad:
            raise SystemExit("Refused: " + ", ".join(bad))
        vsha, csha = gates.sha256(video), gates.sha256(cover) if cover else None
        iid, S = vsha[:12], self.record()
        tag, name = "q-" + iid, "ready" if meta["approved"] else "hold"
        rel = self.releases().get(tag)
        if iid in known(S) or (rel and rel.get("name") == "used"):
            raise SystemExit("This video was already posted or is being posted.")
        if rel and any(a["name"] == "item.enc" for a in rel["assets"]) and not replace:
            print(iid, "is already queued")
            return iid
        if not rel:
            self.gh("release", "create", tag, "--repo", self.repo, "--draft", "--title", "hold", "--notes", "")
            rel = self.on_hold(tag)
        if not rel or rel.get("draft") is not True:
            raise SystemExit("The release is not a draft. Nothing was uploaded.")
        if rel.get("name") != "hold":               # not ready while its files change
            self.rename(rel, tag, "hold")
        with tempfile.TemporaryDirectory() as t:
            def up(src: bytes, as_name: str):
                p = Path(t) / as_name
                p.write_bytes(src)
                self.gh("release", "upload", tag, "--repo", self.repo, "--clobber", str(p))
            if not any(a["name"] == "video.mp4" and a.get("size") == video.stat().st_size for a in rel["assets"]):
                up(video.read_bytes(), "video.mp4")
            if cover:
                up(cover.read_bytes(), "cover.jpg")
            up(self.box.seal({"meta": meta, "video_sha": vsha, "cover_sha": csha, "digest": gates.digest(meta, vsha, csha)}), "item.enc")
        if self.on_hold(tag).get("name") != "hold":
            raise SystemExit("The item was taken while its files changed. Look at the last run.")
        if name == "ready":                         # last: the cloud only takes items marked ready
            self.rename(rel, tag, "ready")
        print(iid, "queued" if name == "ready" else "queued on hold (not approved)")
        return iid

    def list(self) -> None:
        S = self.record()
        for x in S["items"].values():
            print(x["slot"], x["title"], {n: r["state"] + (" (seen)" if r.get("verified") else "") for n, r in x["p"].items()})
        for tag, r in sorted(self.releases().items(), key=lambda kv: kv[1]["id"]):
            if tag[2:] not in known(S):
                print("waiting", tag[2:], "refused" if tag[2:] in S["refused"] else r["name"])


def main(a) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true" and a[:1] == ["list"]:
        raise SystemExit("list shows titles, so it does not run where logs are public.")
    if a == ["list"]:
        return Queue(*settings()).list()
    replace = "--replace" in a
    a = [x for x in a if x != "--replace"]
    cover = None
    if "--cover" in a:
        i = a.index("--cover")
        cover = Path(a[i + 1])
        del a[i:i + 2]
    if len(a) != 3 or a[0] != "add":
        raise SystemExit(__doc__)
    Queue(*settings()).add(Path(a[1]), json.loads(Path(a[2]).read_text(encoding="utf-8")), cover, replace)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Stop as e:
        raise SystemExit("Stopped: " + e.code) from None
