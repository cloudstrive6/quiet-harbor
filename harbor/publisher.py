"""One tick: check what went out before, finish what is unfinished, then fill the open slot with the oldest ready item.

Rules it keeps:
  - a slot is claimed in the saved record before anything is sent, so it never takes two items
  - an intent is saved before every try; if the outcome is not known, the platform is asked, never posted to again blindly
  - two tries per platform per item, then it stops and alerts; one platform never blocks or repeats another
"""
from __future__ import annotations

import datetime as dt
import tempfile
import urllib.parse
from pathlib import Path

from . import gates
from .core import LATE, LOW_STOCK, MAX_TRIES, PLATFORMS, Stop, current_slot, iso, log, next_slot, norm, short_hash, slots_between, when
from .net import NetError
from .platforms import ALL, LIVE, NOT, Item, LoginBad, Refused, Unsure

SETTLE = dt.timedelta(minutes=10)       # "not there" is only believed this long after a try
GIVE_UP = dt.timedelta(hours=24)        # an outcome nobody can tell goes to a person after this
KEEP = dt.timedelta(days=60)
BUDGET = dt.timedelta(minutes=35)       # nothing new is started later than this into a run
CHECKS = 3
FINAL = ("posted", "failed", "unsure", "halted")

WORDS = {
    "login": "{p}: the login does not work or points at another account. Nothing goes out there until it is fixed.",
    "failed": "{p}: \"{t}\" was not posted after {n} tries. It will not be tried again.",
    "window": "{p}: \"{t}\" was not posted in time and will not be tried again.",
    "unsure": "{p}: nobody can tell if \"{t}\" is live. Please look. It will not be sent again.",
    "unverified": "{p}: \"{t}\" was accepted but could not be seen on the platform. Please look.",
    "hidden": "Facebook: the public cannot see \"{t}\" although a known public reel loads. Facebook posting is stopped. Check that the Meta app is Live, then run resume-facebook.",
    "app_live": "Facebook posting is off: CONFIG does not say that the Meta app is Live.",
    "label": "{p}: the AI label was refused, so \"{t}\" goes out without it. Please set it by hand.",
    "cover": "{p}: the cover of \"{t}\" could not be set.",
    "empty": "The queue is empty. This slot has nothing to post.",
    "low": "Only {n} videos are waiting, less than three days.",
    "missed": "{n} slot(s) passed without a post.",
    "rejected": "\"{t}\" was refused and will not be posted: {why}.",
    "public": "A queue release was made public. Make it a draft again now.",
    "broken": "A queue item could not be read, so it was passed over.",
}


class Publisher:
    def __init__(self, store, cfg, secrets, http, clock, enabled: bool, telegram: tuple[str, str] | None):
        self.store, self.cfg, self.http, self.clock, self.enabled, self.telegram = store, cfg, http, clock, enabled, telegram
        self.p = {n: c(http, secrets, cfg, clock) for n, c in ALL.items()}
        self.S: dict = {}
        self.pending: list[tuple[str, str]] = []
        self.logins: dict[str, bool] = {}
        self.t0 = clock.now()

    def save(self):
        self.store.save(self.S)

    # ------------------------------------------------------------ alerts
    def alert(self, key: str, word: str, **kw):
        last = self.S["alerts"].get(key)
        if (last and self.clock.now() - when(last) < dt.timedelta(hours=24)) or key in dict(self.pending):
            return
        self.pending.append((key, WORDS[word].format(**kw)))

    def flush(self) -> int:
        """Send through this channel's own bot. If that cannot be done, the run itself fails so it is seen."""
        lost = 0
        for key, text in self.pending:
            if self.telegram and telegram(self.http, *self.telegram, f"{self.cfg['label']}: {text}"):
                log("alert_sent")
            else:
                lost += 1
                log("alert_not_sent")
            self.S["alerts"][key] = iso(self.clock.now())
        self.pending = []
        return 1 if lost else 0

    # ------------------------------------------------------------ items
    def waiting(self, queue) -> list[dict]:
        """Not started yet. A refused item comes back only when its item.enc has been replaced."""
        return [q for q in queue if q["id"] not in self.S["items"] and q["id"] not in self.S["old"]
                and self.S["refused"].get(q["id"]) != q["assets"]["item.enc"]]

    def load(self, q: dict, folder: Path, with_files=True) -> tuple[Item, dict]:
        box = self.store.box.open(self.store.download(q["assets"]["item.enc"]))
        video = cover = None
        if with_files:
            video = folder / "video.mp4"
            video.write_bytes(self.store.download(q["assets"]["video.mp4"]))
            if box["cover_sha"]:
                cover = folder / "cover.jpg"
                cover.write_bytes(self.store.download(q["assets"]["cover.jpg"]))
        return Item(q["id"], box["meta"], video, cover, lambda name: self.store.link(q["assets"][name])), box

    def problems(self, item: Item, box: dict, files=True) -> list[str]:
        bad = gates.text_problems(item.meta, self.cfg["banned_words"])
        if box["digest"] != gates.digest(item.meta, box["video_sha"], box["cover_sha"]) or box["video_sha"][:12] != item.id:
            bad.append("approval_mismatch")
        used = {h for x in self.S["items"].values() for h in x["texts"]}
        if "bad_shape" not in bad and used & set(self.texts(item.meta)):
            bad.append("same_words_as_before")      # lookups tell posts apart by their words
        if files and not bad:
            if gates.sha256(item.video) != box["video_sha"] or (item.cover and gates.sha256(item.cover) != box["cover_sha"]):
                bad.append("checksum")
            else:
                bad += gates.file_problems(item.video, item.cover)
        return bad

    @staticmethod
    def texts(meta) -> list[str]:
        c = meta["captions"]
        return [short_hash("t" + meta["title"].casefold()), short_hash("i" + norm(c["instagram"])), short_hash("k" + norm(c["tiktok"]))]

    # ------------------------------------------------------------ the tick
    def tick(self) -> int:
        self.S = self.store.load()
        queue, leaked = self.store.queue()
        waiting = self.waiting(queue)
        now = self.clock.now()
        slot = current_slot(self.cfg, now)
        is_open = now - slot <= LATE and not self.used(slot)
        if not self.enabled:
            return self.dry(waiting, is_open, files=False)
        if leaked:
            log("release_is_public")
            self.alert("public", "public")
        if not self.cfg["meta_app_live"]:
            self.alert("app-live", "app_live")
        self.recheck()
        self.finish_open(queue)
        self.missed(now, slot)
        if is_open:
            self.fill(slot, waiting)
        elif self.used(slot):
            log("slot_already_used")
        else:
            log("not_due")
        if self.S.get("fb_halt"):
            self.alert("fb-hidden", "hidden", t=self.S["fb_halt"])
        code = self.flush()
        self.compact()
        self.save()
        log("done")
        return code

    def used(self, slot) -> bool:
        return any(x["slot"] == iso(slot) for x in self.S["items"].values())

    def dry(self, waiting, is_open, files) -> int:
        """Says what a real tick would do. Sends nothing and saves nothing."""
        log("switch_off_dry_run")
        if not is_open and not files:
            log("not_due")
            return 0
        for q in [q for q in waiting if q["ready"]][:3]:
            with tempfile.TemporaryDirectory() as t:
                try:
                    bad = self.problems(*self.load(q, Path(t), files), files)
                except (Stop, NetError, KeyError, TypeError):
                    log("item_unreadable", q["id"])
                    continue
            if bad:
                log("would_reject", q["id"])
                continue
            for name in PLATFORMS:
                log("would_post", q["id"], name)
            return 0
        log("queue_empty")
        return 0

    def fill(self, slot, waiting):
        """Claim the open slot for the oldest item that passes every gate, then post it."""
        if not any(self.login(n) for n in PLATFORMS if not self.blocked(n)):
            return                                  # nothing works: keep the item, a later tick may still make the slot
        bad_files = 0
        for i, q in enumerate(waiting):
            if not q["ready"]:
                continue
            with tempfile.TemporaryDirectory() as t:
                try:
                    item, box = self.load(q, Path(t))
                    bad = self.problems(item, box)
                except NetError:
                    log("item_unreadable", q["id"])
                    return                          # GitHub trouble, not the item's fault: keep the order, try next tick
                except (Stop, KeyError, TypeError, AttributeError) as e:
                    if isinstance(e, Stop) and e.code != "state_unreadable":
                        raise
                    log("item_unreadable", q["id"])
                    self.alert("broken-" + q["id"], "broken")
                    continue
                if bad == ["not_approved"]:
                    continue
                if bad:
                    log("item_rejected", q["id"])
                    self.S["refused"][q["id"]] = q["assets"]["item.enc"]
                    self.alert("rejected-" + q["id"], "rejected", t=str((item.meta or {}).get("title"))[:80] if isinstance(item.meta, dict) else "?", why=", ".join(bad))
                    self.save()
                    bad_files += 1
                    if bad_files == 5:
                        return
                    continue
                self.S["items"][item.id] = {"slot": iso(slot), "title": item.meta["title"], "texts": self.texts(item.meta),
                                            "digest": box["digest"], "p": {n: {"state": "todo", "tries": 0} for n in PLATFORMS}}
                self.save()                         # the claim. If another run got there first this stops the run
                log("claimed", item.id)
                self.work(item)
            left = sum(1 for x in waiting[i + 1:] if x["ready"])
            if left < LOW_STOCK:
                log("low_stock", n=left)
                self.alert("low", "low", n=left)
            return
        log("queue_empty")
        self.S["empty"] = iso(slot)
        self.alert("empty-" + iso(slot), "empty")

    def blocked(self, name) -> bool:
        return name == "facebook" and bool(self.S.get("fb_halt") or not self.cfg["meta_app_live"])

    def login(self, name) -> bool:
        if name not in self.logins:
            try:
                self.p[name].login()
                self.logins[name] = True
            except LoginBad as e:
                log(e.args[0], platform=name)
                self.alert("login-" + name, "login", p=name.title())
                self.logins[name] = False
            except (Unsure, Refused, KeyError, TypeError, IndexError):
                log("login_unchecked", platform=name)
                self.logins[name] = False
        return self.logins[name]

    def finish_open(self, queue):
        by_id = {q["id"]: q for q in queue}
        for iid, x in self.S["items"].items():
            if all(r["state"] in FINAL for r in x["p"].values()):
                continue
            with tempfile.TemporaryDirectory() as t:
                try:
                    item, box = self.load(by_id[iid], Path(t))
                    ok = box["digest"] == x["digest"] and gates.sha256(item.video) == box["video_sha"]
                except (Stop, NetError, KeyError, TypeError):
                    ok = False
                if not ok:
                    log("item_unreadable", iid)
                    self.alert("broken-" + iid, "broken")
                    if self.clock.now() - when(x["slot"]) > GIVE_UP:
                        for r in x["p"].values():
                            if r["state"] not in FINAL:
                                r["state"] = "unsure" if r["tries"] else "failed"
                    self.save()
                    continue
                self.work(item)

    def work(self, item):
        x = self.S["items"][item.id]
        for name in PLATFORMS:
            if x["p"][name]["state"] in FINAL:
                continue
            if self.clock.now() - self.t0 > BUDGET:
                log("too_long_running")
                return
            self.one(item, x, name)
            self.save()

    def one(self, item, x, name):
        """Move one platform of one item one step on."""
        r, plat, now = x["p"][name], self.p[name], self.clock.now()
        late, title = now - when(x["slot"]) > LATE, x["title"][:80]

        def end(state, word, event):
            r["state"] = state
            log(event, item.id, name)
            self.alert(f"{word}-{item.id}-{name}", word, p=name.title(), t=title, n=r["tries"])

        if r["tries"]:                              # something was tried before: ask first, whatever we think happened
            if now - when(r["at"]) < SETTLE:
                log("waiting_to_look_again", item.id, name)
                return
            try:
                seen = plat.lookup(item, r) if self.login(name) else None
            except (Unsure, Refused, LoginBad, NetError, KeyError, TypeError, ValueError, IndexError):
                seen = None
            if seen == LIVE:
                log("found_already_posted", item.id, name)
                return self.live(item, r, name)
            if seen != NOT:
                log("outcome_still_unknown", item.id, name)
                if now - when(x["slot"]) > GIVE_UP:
                    end("unsure", "unsure", "unsure_total")
                return
            r["state"] = "todo"
            if r["tries"] >= MAX_TRIES:
                return end("failed", "failed", "failed_final")
        if self.blocked(name):
            r["state"] = "halted"
            log("halted", item.id, name)
            return
        if late:
            return end("failed", "window", "outside_window")
        if not self.login(name):
            return
        r["tries"] += 1
        r["state"], r["at"] = "intent", iso(now)
        r.setdefault("first_at", iso(now))
        self.save()                                 # the intent is on record before anything is sent
        log("trying", item.id, name, r["tries"])
        try:
            plat.post(item, r, self.save)
        except Refused:
            r["state"] = "todo"
            if r.get("nolabel"):
                self.no_label(item, name, title)
            log("failed_will_retry", item.id, name)     # after the last try the next tick looks once more, then gives up
            return
        except LoginBad:                            # may have happened after the post, so the outcome is not known
            self.logins.pop(name, None)
            self.alert("login-" + name, "login", p=name.title())
            log("outcome_unknown", item.id, name)
            return
        except (Unsure, NetError):
            log("outcome_unknown", item.id, name)
            return
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            log("platform_code_error", item.id, name)
            return
        self.live(item, r, name)

    def no_label(self, item, name, title):
        log("label_refused", item.id, name)
        self.alert(f"label-{item.id}-{name}", "label", p=name.title(), t=title)

    def live(self, item, r, name):
        r.update(state="posted", live_at=iso(self.clock.now()), checks=0)
        for k in ("session", "finishing", "accepted"):
            r.pop(k, None)
        self.save()
        log("posted", item.id, name)
        title = item.meta["title"][:80]
        if r.get("nolabel"):
            self.no_label(item, name, title)
        if item.cover and r.get("vid") and name in ("youtube", "facebook"):
            for i in range(2):
                try:
                    self.p[name].cover(item, r)
                    log("cover_set", item.id, name)
                    break
                except (Refused, Unsure, LoginBad):
                    self.clock.sleep(15)
            else:
                log("cover_not_set", item.id, name)
                self.alert(f"cover-{item.id}-{name}", "cover", p=name.title(), t=title)
        elif r.get("nocover"):
            log("cover_not_set", item.id, name)
            self.alert(f"cover-{item.id}-{name}", "cover", p=name.title(), t=title)

    # ------------------------------------------------------------ after posting
    def recheck(self):
        """See each post on its platform, on ticks after the one that posted it, before anything new goes out."""
        for iid, x in self.S["items"].items():
            for name, r in x["p"].items():
                if r["state"] != "posted" or r.get("verified") is not None or self.clock.now() - when(r["live_at"]) < SETTLE:
                    continue
                if not self.login(name):
                    continue
                try:
                    seen = self.p[name].verify(r)
                except (Unsure, Refused, LoginBad, NetError, KeyError, TypeError, ValueError):
                    seen = False
                r["checks"] += 1
                if seen is True:
                    r["verified"] = True
                    log("verified", iid, name)
                elif r["checks"] < 2 or (seen is False and r["checks"] < CHECKS):
                    log("not_verified_yet", iid, name)
                else:
                    r["verified"] = False
                    if seen == "hidden":
                        log("hidden_from_public", iid, name)
                        self.S["fb_halt"] = x["title"][:80]
                    else:
                        log("unverified", iid, name)
                        self.alert(f"unverified-{iid}-{name}", "unverified", p=name.title(), t=x["title"][:80])
        self.save()

    def missed(self, now, slot):
        """Count slots whose three hours ran out with no item."""
        if "seen" not in self.S:                    # first live tick: nothing before today's open slot counts
            self.S["seen"] = iso(slot - dt.timedelta(seconds=1) if now - slot <= LATE else slot)
        over = slots_between(self.cfg, when(self.S["seen"]), now - LATE - dt.timedelta(seconds=1))
        gone = [s for s in over if not self.used(s)]
        if gone:
            log("slot_missed", n=len(gone))
            if [s for s in gone if iso(s) != self.S.get("empty")]:      # an empty queue was already reported
                self.alert("missed-" + iso(gone[-1]), "missed", n=len(gone))
        if over:
            self.S["seen"] = iso(over[-1])

    def compact(self):
        now = self.clock.now()
        for iid in [i for i, x in self.S["items"].items() if now - when(x["slot"]) > KEEP and all(r["state"] in FINAL for r in x["p"].values())]:
            del self.S["items"][iid]
            self.S["old"].append(iid)               # the id stays for ever, so the item can never come back
        self.S["alerts"] = {k: v for k, v in self.S["alerts"].items() if now - when(v) < dt.timedelta(days=3)}

    # ------------------------------------------------------------ other commands
    def dry_run(self) -> int:
        self.S = self.store.load()
        return self.dry(self.waiting(self.store.queue()[0]), True, files=True)

    def check(self) -> int:
        """Read only: the four logins, the record, the logged-out Facebook test on the control reel, the alert bot."""
        self.S = self.store.load()
        log("state_ok")
        good = True
        for n in PLATFORMS:
            if self.login(n):
                log("login_ok", platform=n)
            else:
                good = False
        if self.p["facebook"].stranger(self.cfg["fb_control_url"]) == "visible":
            log("control_visible", platform="facebook")
        else:
            good = False
            log("control_not_visible", platform="facebook")
        if not self.cfg["meta_app_live"]:
            good = False
            log("halted", platform="facebook")
        if not self.telegram:
            log("telegram_missing")
        else:
            try:
                ok = self.http("GET", f"https://api.telegram.org/bot{self.telegram[0]}/getMe", {}, None, 60).status == 200
            except NetError:
                ok = False
            good &= ok
            log("telegram_ok" if ok else "telegram_bad")
        return 0 if good else 1

    def status(self) -> int:
        self.S = self.store.load()
        q = self.waiting(self.store.queue()[0])
        ready, states = sum(x["ready"] for x in q), [r["state"] for x in self.S["items"].values() for r in x["p"].values()]
        log("ready", n=ready)
        log("on_hold", n=len(q) - ready)
        log("days_left", n=ready // len(self.cfg["slot_hours"]))
        for k in ("posted", "failed", "unsure"):
            log(k + "_total", n=states.count(k))
        now = self.clock.now()
        log("minutes_to_next_slot", n=int((next_slot(self.cfg, now) - now).total_seconds() // 60))
        if self.blocked("facebook"):
            log("halted", platform="facebook")
        if not self.enabled:
            log("switch_off_dry_run")
        return 0

    def resume_facebook(self) -> int:
        self.S = self.store.load()
        self.S.pop("fb_halt", None)
        self.save()
        log("resumed", platform="facebook")
        return 0


def telegram(http, token, chat, text) -> bool:
    for _ in range(2):
        try:
            if http("POST", f"https://api.telegram.org/bot{token}/sendMessage", {"Content-Type": "application/x-www-form-urlencoded"},
                    urllib.parse.urlencode({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"}).encode(), 40).status == 200:
                return True
        except NetError:
            pass
    return False
