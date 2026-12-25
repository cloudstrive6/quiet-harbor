"""The queue and the post record, both inside this repo.

Queue: one DRAFT release per item (tag q-<id>) with video.mp4, an optional cover.jpg, then item.enc last. Drafts and
their files are only served to people who can push. item.enc is encrypted and carries the checksums.
The release's name says where it stands: hold, ready, used. It turns to used before anything is sent, and only ready ones
are ever taken, so a lost or older record cannot send a video again.
Record: state.enc, one encrypted file. It is written through the contents API with the version it was read at, so if two
runs ever overlap the second write is refused and that run stops before it posts.
"""
from __future__ import annotations

import base64
import hashlib
import json

from .core import Box, Clock, Stop, iso, known
from .net import NetError

API = "https://api.github.com"
BOT = {"name": "harbor-bot", "email": "harbor-bot@example.invalid"}


class Store:
    def __init__(self, http, repo: str, token: str, box: Box, clock: Clock):
        self.http, self.repo, self.token, self.box, self.clock = http, repo, token, box, clock
        self.sha, self.last = None, None

    def call(self, method: str, path: str, body: dict | None = None, accept="application/vnd.github+json"):
        return self.http(method, f"{API}/repos/{self.repo}/{path}",
                         {"Authorization": f"Bearer {self.token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"},
                         None if body is None else json.dumps(body).encode())

    def get(self, path: str, accept="application/vnd.github+json"):
        for i in range(4):
            try:
                r = self.call("GET", path, accept=accept)
                if r.status < 500 and r.status not in (403, 429):
                    return r
            except NetError:
                pass
            self.clock.sleep(5 * (i + 1))
        raise Stop("github_refused")

    # -------------------------------------------------------- record
    def _read(self):
        r = self.get("contents/state.enc?ref=main")
        if r.status == 404:
            return None, None
        if r.status != 200:
            raise Stop("github_refused")
        j = r.json()
        if j.get("encoding") != "base64":
            raise Stop("state_unreadable")
        return self.box.open(base64.b64decode(j["content"])), j["sha"]

    def load(self) -> dict:
        s, self.sha = self._read()
        if s is None:            # never start from nothing by accident: that would post everything again
            raise Stop("state_missing")
        self.last = json.dumps(s, sort_keys=True)
        return s

    def create(self) -> None:
        """Only for a new repo. With any queue release here, a record existed once and must not be started afresh."""
        if self._read()[0] is not None:
            raise Stop("state_exists")
        if self.queue()["all"]:
            raise Stop("queue_not_empty")
        self.save(self.empty([]))

    def empty(self, old) -> dict:
        return {"v": 2, "items": {}, "done": {}, "old": sorted(old), "n": {}, "refused": {}, "alerts": {}, "outbox": {}, "alive": iso(self.clock.now())}

    def repair(self) -> tuple[dict, list[str]]:
        """After the record was lost or put back to an older one: every used release counts as posted, for ever.
        Returns the record, not saved yet, and the ids it did not know, newest first."""
        s, self.sha = self._read()
        q = self.queue()
        s = s or self.empty([])
        new = q["used"] - known(s)
        s["old"] = sorted({*s["old"], *new})
        s["repaired"] = iso(self.clock.now())       # a slot that had begun may have been used by one of them
        age = {x["id"]: -x["n"] for x in q["items"]}
        return s, sorted(new, key=lambda i: (age.get(i, 0), i))

    def save(self, s: dict, message: str = "state") -> None:
        text = json.dumps(s, sort_keys=True)
        if text == self.last:
            return
        who = {**BOT, "date": iso(self.clock.now())}
        sealed = self.box.seal(s)                   # never the same twice, so its git hash tells our write from another run's
        mine = hashlib.sha1(b"blob %d\0" % len(sealed) + sealed).hexdigest()
        body = {"message": message, "branch": "main", "content": base64.b64encode(sealed).decode(),
                "author": who, "committer": who}
        if self.sha:
            body["sha"] = self.sha
        for i in range(5):
            try:
                r = self.call("PUT", "contents/state.enc", body)
                if r.status in (200, 201):
                    self.sha, self.last = r.json()["content"]["sha"], text
                    return
            except NetError:
                pass
            sha = self._read()[1]               # did it land after all, or did another run write?
            if sha == mine:
                self.sha, self.last = sha, text
                return
            if sha != self.sha:
                raise Stop("another_run_active")
            self.clock.sleep(4 * (i + 1))
        raise Stop("state_not_saved")

    # -------------------------------------------------------- queue
    def queue(self) -> dict:
        """items: finished drafts, oldest first. used, all: ids. leaked: a queue release was made public by mistake."""
        out, used, every, leaked, page = [], set(), set(), False, 1
        while True:
            r = self.get(f"releases?per_page=100&page={page}")
            if r.status != 200:
                raise Stop("github_refused")
            rows = json.loads(r.body)
            for x in rows:
                if not str(x.get("tag_name", "")).startswith("q-"):
                    continue
                every.add(x["tag_name"][2:])
                if x.get("name") == "used":
                    used.add(x["tag_name"][2:])
                if x.get("draft") is not True:
                    leaked = True
                    continue
                a = {f["name"]: f["id"] for f in x.get("assets", []) if f.get("state", "uploaded") == "uploaded"}
                if "item.enc" in a and "video.mp4" in a:
                    out.append({"id": x["tag_name"][2:], "n": x["id"], "name": x.get("name"), "ready": x.get("name") == "ready", "assets": a})
            if len(rows) < 100:
                return {"items": sorted(out, key=lambda q: q["n"]), "used": used, "all": every, "leaked": leaked}
            page += 1

    def mark_used(self, n: int, iid: str) -> None:
        """The tag goes with every change: GitHub gives a draft a new "untagged-..." tag when it is left out."""
        tag = "q-" + iid
        for i in range(4):
            try:
                r = self.call("PATCH", f"releases/{n}", {"tag_name": tag, "name": "used", "draft": True})
                if r.status == 200 and (r.json().get("name"), r.json().get("tag_name")) == ("used", tag):
                    return
            except NetError:
                pass
            self.clock.sleep(4 * (i + 1))
        raise Stop("github_refused")

    def link(self, asset: int) -> str:
        """A signed download link that dies within the hour. Meta fetches the video from it. Never log it."""
        r = self.get(f"releases/assets/{asset}", accept="application/octet-stream")
        loc = r.headers.get("location", "")
        if r.status not in (301, 302, 303, 307) or not loc.startswith("https://"):
            raise NetError("no link")
        return loc

    def download(self, asset: int) -> bytes:
        for i in range(3):
            try:
                r = self.http("GET", self.link(asset), {}, None, 600)       # no login is sent to the storage host
                if r.status == 200:
                    return r.body
            except NetError:
                pass
            self.clock.sleep(5 * (i + 1))
        raise NetError("download")
