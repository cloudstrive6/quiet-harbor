"""The queue and the post record, both inside this repo.

Queue: one DRAFT release per item (tag q-<id>) with video.mp4, an optional cover.jpg, then item.enc last. Drafts and
their files are only served to people who can push. item.enc is encrypted and carries the checksums.
Record: state.enc, one encrypted file. It is written through the contents API with the version it was read at, so if two
runs ever overlap the second write is refused and that run stops before it posts.
"""
from __future__ import annotations

import base64
import json

from .core import Box, Clock, Stop, iso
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
        if self._read()[0] is not None:
            raise Stop("state_exists")
        self.save({"v": 1, "items": {}, "old": [], "refused": {}, "alerts": {}})

    def save(self, s: dict) -> None:
        text = json.dumps(s, sort_keys=True)
        if text == self.last:
            return
        who = {**BOT, "date": iso(self.clock.now())}
        body = {"message": "state", "branch": "main", "content": base64.b64encode(self.box.seal(s)).decode(),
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
            now, sha = self._read()             # did it land after all, or did another run write?
            if now is not None and json.dumps(now, sort_keys=True) == text:
                self.sha, self.last = sha, text
                return
            if sha != self.sha:
                raise Stop("another_run_active")
            self.clock.sleep(4 * (i + 1))
        raise Stop("state_not_saved")

    # -------------------------------------------------------- queue
    def queue(self) -> tuple[list[dict], bool]:
        """(finished draft items, oldest first; True if a queue release was made public by mistake)."""
        out, leaked, page = [], False, 1
        while True:
            r = self.get(f"releases?per_page=100&page={page}")
            if r.status != 200:
                raise Stop("github_refused")
            rows = json.loads(r.body)
            for x in rows:
                if not str(x.get("tag_name", "")).startswith("q-"):
                    continue
                if x.get("draft") is not True:
                    leaked = True
                    continue
                a = {f["name"]: f["id"] for f in x.get("assets", []) if f.get("state", "uploaded") == "uploaded"}
                if "item.enc" in a and "video.mp4" in a:
                    out.append({"id": x["tag_name"][2:], "n": x["id"], "ready": x.get("name") == "ready", "assets": a})
            if len(rows) < 100:
                return sorted(out, key=lambda q: q["n"]), leaked
            page += 1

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
