"""The maker's private memory: encrypted files on one draft release (tag "studio"). A draft and its files are shown only to people
who may write to this repo, and every file is sealed with STATE_KEY as well (box.py).

A file is never changed in place: a new version is uploaded beside the old one, then the old one goes. So a job that dies half
way leaves the last good version. PP_STORE=dir:<folder> uses a local folder instead (tests).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import box

TAG = "studio"
KEY = re.compile(r"[a-z0-9]+(?:[._/][a-z0-9]+)*")       # plain words with . _ and /, so the name survives GitHub unchanged
ASSET = re.compile(r"([a-z0-9._-]+)__(\d{1,9})")


class StoreError(Exception):
    pass


def asset_name(key, n):
    if not KEY.fullmatch(key) or "__" in key:
        raise ValueError("unsafe store key")
    return f"{key.replace('/', '--')}__{n}"


class Base:
    def json(self, key, default=None):
        b = self.get(key)
        return default if b is None else json.loads(b)

    def put_json(self, key, obj):
        self.put(key, json.dumps(obj, indent=1, ensure_ascii=False).encode())


class DirStore(Base):
    def __init__(self, root):
        self.root = Path(root)

    def get(self, key):
        asset_name(key, 0)
        p = self.root / key
        return p.read_bytes() if p.exists() else None

    def put(self, key, data):
        asset_name(key, 0)
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def list(self, prefix):
        return sorted(k for p in self.root.rglob("*") if p.is_file() and (k := p.relative_to(self.root).as_posix()).startswith(prefix))

    def delete(self, key):
        (self.root / key).unlink(missing_ok=True)


def gh(*args):
    r = subprocess.run(["gh", *args], capture_output=True)
    return r.returncode, r.stdout


class ReleaseStore(Base):
    def __init__(self, repo, run=gh, sleep=time.sleep):
        self.repo, self.run, self.sleep = repo, run, sleep
        self.rel = self._release()
        self.files = self._files()          # {key: [(version, asset id), ...]}

    def _gh(self, *args, tries=4):
        for i in range(tries):
            rc, out = self.run(*args)
            if rc == 0:
                return out
            if i + 1 < tries:
                self.sleep(5 * 3 ** i)
        raise StoreError(f"gh {args[0]} failed {tries} times")

    def _pages(self, path):
        page = 1
        while True:
            rows = json.loads(self._gh("api", f"{path}?per_page=100&page={page}"))
            yield from rows
            if len(rows) < 100:
                return
            page += 1

    def _release(self):
        got = [r for r in self._pages(f"repos/{self.repo}/releases") if r["tag_name"] == TAG]
        if len(got) != 1 or got[0].get("draft") is not True:
            raise StoreError("the store's draft release is missing, doubled or public")
        return got[0]["id"]

    def _files(self):
        out = {}
        for a in self._pages(f"repos/{self.repo}/releases/{self.rel}/assets"):
            m = ASSET.fullmatch(a["name"])
            if m and a.get("state") == "uploaded":
                out.setdefault(m[1].replace("--", "/"), []).append((int(m[2]), a["id"]))
        return {k: sorted(v) for k, v in out.items()}

    def get(self, key):
        asset_name(key, 0)
        if key not in self.files:
            return None
        n, aid = self.files[key][-1]
        b = self._gh("api", "-H", "Accept: application/octet-stream", f"repos/{self.repo}/releases/assets/{aid}")
        return box.unseal(b, box.state_key(), f"store|{key}|{n}")

    def put(self, key, data):
        old = self.files.get(key, [])
        n = (old[-1][0] if old else 0) + 1
        name = asset_name(key, n)
        blob = box.seal(data, box.state_key(), f"store|{key}|{n}")
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / name
            p.write_bytes(blob)
            self._gh("release", "upload", TAG, "--repo", self.repo, "--clobber", str(p))      # clobber: a second try after a cut-off one
        for wait in (0, 2, 4, 8, 16, 30):
            self.sleep(wait)
            hit = [a["id"] for a in self._pages(f"repos/{self.repo}/releases/{self.rel}/assets")
                   if a["name"] == name and a.get("state") == "uploaded" and a.get("size") == len(blob)]
            if hit:
                break
        else:
            raise StoreError("an uploaded file is not listed")
        self.files[key] = [*old, (n, hit[0])]
        for v in old:                       # only now
            self._drop(key, v)

    def _drop(self, key, v):
        rc, _ = self.run("api", "-X", "DELETE", f"repos/{self.repo}/releases/assets/{v[1]}")
        if rc == 0:
            self.files[key].remove(v)
        else:
            print("an old version stays for now")

    def list(self, prefix):
        return sorted(k for k in self.files if k.startswith(prefix))

    def delete(self, key):
        for v in list(self.files.get(key, [])):
            self._drop(key, v)
        if not self.files.get(key):
            self.files.pop(key, None)


def open_store():
    d = os.environ.get("PP_STORE", "")
    if d.startswith("dir:"):
        return DirStore(d[4:])
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise StoreError("GITHUB_REPOSITORY is not set")
    return ReleaseStore(repo)
