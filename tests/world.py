"""A pretend internet: GitHub, YouTube, Facebook, Instagram, TikTok's poster, Telegram and a clock. No network."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import urllib.parse
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import enqueue  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
from harbor import gates  # noqa: E402
from harbor.__main__ import main  # noqa: E402
from harbor.core import UTC, Box, iso, when  # noqa: E402
from harbor.net import NetError, Resp  # noqa: E402

TZ = os.environ.get("QH_TEST_TZ", "America/New_York")
HOURS = json.loads(os.environ.get("QH_TEST_HOURS", "[1, 9, 17]"))
REPO = "someone/some-repo"
CONTROL = "https://www.facebook.com/reel/999/"
CONFIG = {"label": "LABELWORD", "timezone": TZ, "slot_hours": HOURS, "yt_handle": "@HandleWord", "fb_page_name": "Pageword One",
          "ig_username": "igword", "tiktok_name": "Tokword One", "fb_control_url": CONTROL, "meta_app_live": True, "banned_words": ["Famous Writer"]}
KEY = Fernet.generate_key().decode()
SECRETS = {"YT_CLIENT_ID": "cidSECRET", "YT_CLIENT_SECRET": "csSECRET", "YT_REFRESH_TOKEN": "rtSECRET", "META_PAGE_ACCESS_TOKEN": "ptSECRET",
           "META_PAGE_ID": "777001", "META_IG_USER_ID": "777002", "POSTFORME_API_KEY": "pkSECRET"}
TELEGRAM = {"TELEGRAM_BOT_TOKEN": "tgSECRET", "TELEGRAM_CHAT_ID": "777003"}
PRIVATE = [*SECRETS.values(), *TELEGRAM.values(), KEY, "LABELWORD", "HandleWord", "Pageword", "igword", "Tokword", "TITLEWORD", "CAPWORD", "signedlink", TZ]
GOOD = {"w": 1080, "h": 1920, "vcodec": "h264", "acodec": "aac", "fps": 30.0, "square": True, "rotated": False, "seconds": 30.0, "lufs": -14.1}
# the page Facebook really gives a stranger for a reel it will not show (shortened): its scripts say "Unavailable" on every page
SCRIPT = b'<html><head><style>.a{}</style><script>requireLazy({"enableLoadingUnavailableResources":true})</script></head><body>'
HIDDEN = SCRIPT + b'<div class="_3i0o _50f7">Video unavailable</div><div class="_3i0p">This video may no longer exist, or you don&#039;t have permission to view it.</div>'
UNCLEAR = SCRIPT + b"<div>Please wait</div>"
JPG = b"\xff\xd8\xff" + b"cover"


class Crash(BaseException):
    """The machine died."""


def meta(n, **kw):
    c = f"CAPWORD number {n} about a calm morning"
    return {"title": f"TITLEWORD {n}", "captions": {p: c for p in gates.CAPTIONS}, "hashtags": ["#one", "#two"], "approved": True,
            "ai_generated": True, "youtube_altered_content": False, **kw}


class World:
    def __init__(self, start="2026-06-01T00:00:00Z", init=True, telegram=True):
        self.t, self.calls, self.hook = when(start), 0, None
        self.state, self.state_sha, self.commits = None, None, []
        self.rel, self.asset, self.nid = {}, {}, 100
        self.slow_list = self.late = 0
        self.yt, self.sess, self.fb, self.ig, self.igm, self.tt, self.ttm = {}, {}, {}, {}, {}, {}, {}
        self.sent, self.log, self.fb_hidden, self.control_ok, self.bad = [], "", False, True, {}
        self.enabled, self.config, self.telegram = "yes", dict(CONFIG), telegram
        self.on_call, self.trigger, self.platform, self.names = None, "workflow_dispatch", "all", []
        if init:
            assert self.cmd("init") == 0

    # clock
    def now(self):
        return self.t

    def sleep(self, s):
        self.t += dt.timedelta(seconds=s)

    def new(self):
        self.nid += 1
        return self.nid

    def env(self):
        return {"GITHUB_REPOSITORY": REPO, "GH_TOKEN": "ghSECRET", "STATE_KEY": KEY, "CONFIG": json.dumps(self.config), "PUBLISH_ENABLED": self.enabled,
                "GITHUB_EVENT_NAME": self.trigger, "PLATFORM": self.platform,
                **SECRETS, **(TELEGRAM if self.telegram else {})}

    def cmd(self, name="tick", at=None):
        if at:
            self.t = max(self.t, when(at) if isinstance(at, str) else at)
        out = io.StringIO()
        try:
            with redirect_stdout(out):
                return main([name], self.env(), self.http, self)
        finally:
            self.last = out.getvalue()
            self.log += self.last

    def add(self, n, cover=True, video=None, replace=False, **kw):
        with tempfile.TemporaryDirectory() as t, redirect_stdout(io.StringIO()):
            v, c = Path(t) / "v.mp4", Path(t) / "c.jpg"
            v.write_bytes(b"\0\0\0\x08moov" + (video or f"video {n}".encode() * 50))
            c.write_bytes(JPG)
            return enqueue.Queue(REPO, Box(KEY), ["Famous Writer"], self.gh, lambda s: None).add(v, meta(n, **kw), c if cover else None, replace=replace)

    @property
    def S(self):
        return Box(KEY).open(self.state)

    def live(self):
        """Every public post, per platform, as the item number in its text."""
        num = lambda s: int(re.search(r"(?:TITLE|CAP)WORD(?: number)? (\d+)", s)[1])
        return {"youtube": sorted(num(v["title"]) for v in self.yt.values() if v["public_times"]),
                "facebook": sorted(num(v["text"]) for v in self.fb.values() if v["published"]),
                "instagram": sorted(num(m["caption"]) for m in self.igm.values()),
                "tiktok": sorted(num(m["caption"]) for m in self.ttm.values())}

    # the `gh` program, as enqueue.py calls it
    def gh(self, a, data=None):
        assert a[0] == "gh"
        a = a[1:]
        if a[:2] == ["release", "create"]:
            i = self.new()
            assert "--draft" in a
            self.late = self.slow_list
            self.rel[i] = {"id": i, "tag_name": a[2], "name": a[a.index("--title") + 1], "draft": True, "assets": []}
            return 0, b""
        if a[:2] == ["release", "upload"]:
            r = next(x for x in self.rel.values() if x["tag_name"] == a[2])
            p = Path(a[-1])
            r["assets"] = [x for x in r["assets"] if x["name"] != p.name]
            i = self.new()
            self.asset[i] = p.read_bytes()
            r["assets"].append({"id": i, "name": p.name, "state": "uploaded", "size": len(self.asset[i])})
            return 0, b""
        if a[:3] == ["api", "-X", "PATCH"]:
            r = self.rel[int(a[3].rsplit("/", 1)[1])]
            f = dict(x.split("=", 1) for x in a[5::2])
            r.update(name=f["name"], tag_name=f.get("tag_name", f"untagged-{r['id']}"))       # as GitHub does
            return 0, json.dumps(r).encode()
        if "/releases?" in a[1] and self.late:       # the list does not show a new draft yet
            self.late -= 1
            return 0, b"[]"
        r = self.github("GET", "https://api.github.com/" + a[1], None)
        return (0 if r.status == 200 else 1), r.body

    # the one network function
    def http(self, method, url, headers=None, body=None, timeout=0):
        self.calls += 1
        n, host = self.calls, urllib.parse.urlparse(url).hostname
        assert headers is not None and url.startswith("https://")
        if self.on_call:
            self.on_call(n, method, url)
        fault = self.hook and self.hook(n, method, url)
        if fault == "die-before":
            raise Crash
        if fault == "lose-before":
            raise NetError("t")
        if isinstance(fault, Resp):
            return fault
        r = {"api.github.com": self.github, "files.example": self.files, "oauth2.googleapis.com": self.oauth, "www.googleapis.com": self.google,
             "graph.facebook.com": self.graph, "rupload.facebook.com": self.rupload, "www.facebook.com": self.public_fb,
             "www.youtube.com": self.public_yt, "api.postforme.dev": self.pfm, "store.example": self.pfm_store,
             "api.telegram.org": self.tg}[host](method, url, body, headers=headers)
        if fault == "die-after":
            raise Crash
        if fault == "lose-after":
            raise NetError("t")
        return r

    @staticmethod
    def j(obj, status=200, **h):
        return Resp(status, h, json.dumps(obj).encode())

    def github(self, method, url, body, headers=None):
        p = urllib.parse.urlparse(url)
        path, q = p.path.split(f"/repos/{REPO}/")[1], dict(urllib.parse.parse_qsl(p.query))
        if path == "contents/state.enc":
            if method == "GET":
                if self.state is None:
                    return self.j({"message": "Not Found", "status": "404"}, 404)
                return self.j({"encoding": "base64", "content": base64.b64encode(self.state).decode(), "sha": self.state_sha})
            b = json.loads(body)
            if b.get("sha") != self.state_sha:
                return self.j({"message": "conflict"}, 409)
            for k in ("author", "committer"):
                assert b[k]["date"].endswith("Z") and b[k]["name"] == "harbor-bot"
            self.state = base64.b64decode(b["content"])
            self.state_sha = hashlib.sha1(b"blob %d\0" % len(self.state) + self.state).hexdigest()
            self.commits.append(self.t)
            self.names.append(b["message"])
            self.grown = getattr(self, "grown", 0) + len(self.state)
            return self.j({"content": {"sha": self.state_sha}})
        m = re.fullmatch(r"releases/(\d+)", path)
        if method == "PATCH" and m:
            if self.bad.get("mark"):
                return self.j({}, 500)
            b = json.loads(body)
            assert b["draft"] is True
            self.rel[int(m[1])].update(name=b["name"], tag_name=b.get("tag_name", f"untagged-{m[1]}"))       # as GitHub does
            return self.j(self.rel[int(m[1])])
        assert method == "GET", path
        if path == "releases":
            rows = sorted(self.rel.values(), key=lambda r: -r["id"])
            n, i = int(q["per_page"]), int(q["page"]) - 1
            return self.j(rows[i * n:(i + 1) * n])
        m = re.fullmatch(r"releases/assets/(\d+)", path)
        return Resp(302, {"Location": f"https://files.example/signedlink/{m[1]}"}, b"")

    def files(self, method, url, body, headers):
        assert "Authorization" not in headers
        return Resp(200, {}, self.asset[int(url.rsplit("/", 1)[1])])

    def oauth(self, method, url, body, headers):
        if self.bad.get("youtube") == "login":
            return self.j({"error": "invalid_grant", "error_description": "rtSECRET"}, 400)
        return self.j({"access_token": "ytSECRET"})

    def down(self, name):
        if self.bad.get(name) == "down":
            return self.j({"error": {"message": "CAPWORD", "code": 2}}, 503)
        if self.bad.get(name) == "refuse":
            return self.j({"error": {"message": "CAPWORD", "code": 368}}, 400)

    def google(self, method, url, body, headers):
        p = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(p.query))
        if p.path.startswith("/session/"):
            s = self.sess[p.path.rsplit("/", 1)[1]]
            rng = headers["Content-Range"]
            if rng.startswith("bytes */"):
                return self.j({"id": s["vid"]}) if s["vid"] else Resp(308, {"Range": f"bytes=0-{len(s['got']) - 1}"} if s["got"] else {}, b"")
            assert int(re.match(r"bytes (\d+)-", rng)[1]) == len(s["got"])
            if self.bad.get("yt_half"):
                self.bad.pop("yt_half")
                s["got"] = body[:len(body) // 2]
                raise NetError("cut")
            s["got"] += body
            vid = s["vid"] = f"yt{self.new()}"
            assert len(s["got"]) == s["size"] and s["status"]["privacyStatus"] == "private"
            self.yt[vid] = {"title": s["snippet"]["title"], "at": iso(self.t), "status": dict(s["status"]), "public_times": 0, "polls": 0}
            return self.j({"id": vid})
        assert headers["Authorization"] == "Bearer ytSECRET"
        if p.path.endswith("/channels"):
            return self.j({"items": [{"snippet": {"customUrl": "@handleword"}, "contentDetails": {"relatedPlaylists": {"uploads": "UU"}}}]})
        if method != "GET" and self.down("youtube"):
            return self.down("youtube")
        if p.path == "/upload/youtube/v3/videos":
            k, b = str(self.new()), json.loads(body)
            self.sess[k] = {"got": b"", "vid": None, "size": int(headers["X-Upload-Content-Length"]), **b}
            return Resp(200, {"Location": f"https://www.googleapis.com/session/{k}"}, b"")
        if p.path.endswith("/thumbnails/set"):
            self.yt[q["videoId"]]["cover"] = body
            return self.j({})
        if p.path.endswith("/playlistItems"):
            return self.j({"items": [{"snippet": {"title": v["title"], "publishedAt": v["at"], "resourceId": {"videoId": k}}} for k, v in list(self.yt.items())[::-1][:50]]})
        if method == "PUT":
            b = json.loads(body)
            v = self.yt[b["id"]]
            if b["status"]["privacyStatus"] == "public" and v["status"]["privacyStatus"] != "public":
                v["public_times"] += 1
            v["status"] = dict(b["status"])
            v.setdefault("puts", []).append(dict(b["status"]))
            if self.bad.get("yt_label"):
                b["status"].pop("containsSyntheticMedia")
            return self.j({"id": b["id"], "status": b["status"]})
        v = self.yt.get(q["id"])
        if not v:
            return self.j({"items": []})
        v["polls"] += 1
        v["broken"] = v.get("broken") or self.bad.pop("yt_broken", None)
        return self.j({"items": [{"status": {"privacyStatus": v["status"]["privacyStatus"], "selfDeclaredMadeForKids": False,
                      "madeForKids": bool(self.bad.get("kids")), "uploadStatus": "failed" if v["broken"] else "processed" if v["polls"] > 1 else "uploaded"}}]})

    def public_yt(self, method, url, body, headers):
        assert "Authorization" not in headers
        vid = re.search(r"v%3D(\w+)", url)[1]
        return Resp(200 if self.yt[vid]["status"]["privacyStatus"] == "public" else 401, {}, b"{}")

    def graph(self, method, url, body, headers):
        name = "instagram" if "/777002" in url or "/ig" in url else "facebook"
        if self.bad.get(name) == "login":
            return self.j({"error": {"message": "ptSECRET", "code": 190}}, 400)
        assert headers["Authorization"] == "Bearer ptSECRET" and "ptSECRET" not in url
        p = urllib.parse.urlparse(url).path.split("/v24.0/")[1]
        d = dict(urllib.parse.parse_qsl((body or b"").decode("latin1"))) if method == "POST" and not p.endswith("/thumbnails") else {}
        if method == "POST" and self.down(name):
            return self.down(name)
        if p == "777001":
            return self.j({"id": "777001", "name": "Pageword One"})
        if p == "777002":
            return self.j({"id": "777002", "username": "igword"})
        if p == "777001/video_reels" and method == "GET":
            return self.j({"data": [{"id": k, "description": v["text"], "created_time": v["at"].replace("Z", "+0000")} for k, v in list(self.fb.items())[::-1][:25] if v["published"]]})
        if p == "777001/video_reels":
            if d["upload_phase"] == "start":
                k = f"55{self.new()}"
                self.fb[k] = {"bytes": 0, "published": 0, "text": "", "finish": 0, "polls": 0, "at": iso(self.t)}
                return self.j({"video_id": k})
            v = self.fb[d["video_id"]]
            if self.bad.get("fb_label") and d.get("is_ai_generated"):
                return self.j({"error": {"code": 100, "message": "x"}}, 400)
            v.update(text=d["description"], finish=v["finish"] + 1, label=d.get("is_ai_generated"))
            return self.j({"success": True})
        if p.endswith("/thumbnails"):
            assert JPG in body
            self.fb[p.split("/")[0]]["cover"] = True
            return self.j({"success": True})
        if p == "777002/media" and method == "POST":
            assert "signedlink" in d["video_url"]
            k = f"igc{self.new()}"
            self.ig[k] = {"caption": d["caption"], "polls": 0, "media": None, "label": d.get("is_ai_generated"), "cover": d.get("cover_url")}
            return self.j({"id": k})
        if p == "777002/media":
            return self.j({"data": [{"id": k, "caption": m["caption"], "timestamp": m["at"].replace("Z", "+0000")} for k, m in list(self.igm.items())[::-1][:25]]})
        if p == "777002/media_publish":
            c = self.ig[d["creation_id"]]
            assert not c["media"], "container published twice"
            c["media"] = f"igm{self.new()}"
            self.igm[c["media"]] = {"caption": c["caption"], "at": iso(self.t)}
            return self.j({"id": c["media"]})
        if p in self.igm:
            return self.j({"id": p, "permalink": "https://www.instagram.com/reel/x/"})
        if p in self.ig:
            c = self.ig[p]
            c["polls"] += 1
            return self.j({"status_code": "PUBLISHED" if c["media"] else "FINISHED" if c["polls"] > 1 else "IN_PROGRESS"})
        v = self.fb[p]
        v["polls"] += 1
        if v["finish"] and v["polls"] % 2 == 0 and not self.bad.get("fb_slow"):
            v["published"] = 1
        return self.j({"status": {"video_status": "ready" if v["published"] else "processing",
                                  "uploading_phase": {"status": "complete" if v["bytes"] else "not_started", "bytes_transferred": v["bytes"]},
                                  "publishing_phase": {"status": "complete", "publish_status": "published"} if v["published"] else {"status": "not_started"}}})

    def rupload(self, method, url, body, headers):
        assert headers["Authorization"] == "OAuth ptSECRET"
        self.fb[url.rsplit("/", 1)[1]]["bytes"] = 0 if self.bad.get("fb_empty") else len(body)
        return self.j({"success": True})

    def public_fb(self, method, url, body, headers):
        assert "Authorization" not in headers
        k = re.search(r"reel%2F(\d+)", url)[1]
        ok = self.control_ok if k == "999" else not self.fb_hidden and self.fb[k]["published"]
        return Resp(200, {}, b'"hd_src":"https:\\/\\/v.example\\/a.mp4"' if ok else UNCLEAR if self.bad.get("fb_page") else HIDDEN)

    def pfm(self, method, url, body, headers):
        p = urllib.parse.urlparse(url)
        path, q = p.path.split("/v1/")[1], dict(urllib.parse.parse_qsl(p.query))
        if self.bad.get("tiktok") == "login":
            return self.j({"message": "pkSECRET"}, 401)
        assert headers["Authorization"] == "Bearer pkSECRET"
        if method == "POST" and self.down("tiktok"):
            return self.down("tiktok")
        if path == "social-accounts":
            return self.j({"data": [{"id": "acc", "username": "Tokword One", "status": "connected", "platform": "tiktok"}]})
        if path == "media/create-upload-url":
            return self.j({"upload_url": "https://store.example/up", "media_url": "https://store.example/m"})
        if path == "social-posts" and method == "POST":
            b, k = json.loads(body), f"sp{self.new()}"
            self.tt[k] = {**b, "polls": 0}
            if not self.bad.get("tt_fail"):
                self.ttm[k] = {"caption": b["caption"], "at": iso(self.t)}
            return self.j({"id": k})
        if path == "social-posts":
            return self.j({"data": [{"id": k, "external_id": v["external_id"]} for k, v in self.tt.items() if v["external_id"] == q["external_id"]]})
        if path == "social-post-results":
            v = self.tt[q["post_id"]]
            v["polls"] += 1
            if v["polls"] < 2:
                return self.j({"data": []})
            ok = q["post_id"] in self.ttm and not self.bad.get("tt_false_fail")
            return self.j({"data": [{"success": ok, "error": None if ok else "CAPWORD", "platform_data": {"url": "https://www.tiktok.com/x"}}]})
        if self.bad.get("tt_lag"):
            return self.j({"data": []})
        return self.j({"data": [{"caption": m["caption"], "posted_at": m["at"], "platform_url": "https://www.tiktok.com/x"} for m in self.ttm.values()]})

    def pfm_store(self, method, url, body, headers):
        assert "Authorization" not in headers
        return Resp(200, {}, b"")

    def tg(self, method, url, body, headers):
        if method == "POST":
            if self.bad.get("telegram"):
                return self.j({}, 401)
            self.sent.append(dict(urllib.parse.parse_qsl(body.decode()))["text"])
        return self.j({"ok": True})
