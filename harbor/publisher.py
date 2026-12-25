"""One tick: check what went out before, finish what is unfinished, then fill the open slot with the oldest ready item.

Rules it keeps:
  - a slot is claimed in the saved record before anything is sent, so it never takes two items
  - an intent is saved before every try; if the outcome is not known, the platform is asked, never posted to again blindly
  - before the first try too, the account is searched for the same words, in case the record was lost
  - two tries per platform per item, then it stops and alerts; one platform never blocks or repeats another
"""
from __future__ import annotations

import datetime as dt
import tempfile
import urllib.parse
from pathlib import Path

from . import gates
from .core import LATE, LOW_STOCK, MAX_TRIES, PLATFORMS, POST_FOR, Stop, current_slot, iso, known, log, next_slot, norm, short_hash, slots_between, when
from .net import NetError
from .platforms import ALL, DOUBT, LIVE, NOT, Doubt, Item, LoginBad, Refused, Unsure

SETTLE = dt.timedelta(minutes=10)       # "not there" is only believed this long after a try
GIVE_UP = dt.timedelta(hours=24)        # an outcome nobody can tell goes to a person after this
FULL_DAYS, OPEN_DAYS, WORD_DAYS = 1, 7, 21      # how long an item keeps its full record; the same if a platform is missing; its word hashes
ALIVE = dt.timedelta(days=30)           # GitHub stops schedules after 60 quiet days, so a quiet repo gets one save a month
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
    "timer": "The last {n} slots were opened by GitHub's backup schedule. The outside timer looks dead.",
    "repaired": "The record was repaired. {n} video(s) it did not know now count as posted: {ids}. Look whether each one is really on the accounts.",
    "public": "A queue release was made public. Make it a draft again now.",
    "broken": "A queue item could not be read, so it was passed over.",
}


class Publisher:
    def __init__(self, store, cfg, secrets, http, clock, enabled: bool, telegram: tuple[str, str] | None, trigger: str = ""):
        self.store, self.cfg, self.http, self.clock, self.enabled, self.telegram = store, cfg, http, clock, enabled, telegram
        self.p = {n: c(http, secrets, cfg, clock) for n, c in ALL.items()}
        self.S: dict = {}
        self.trigger, self.read_only, self.word = trigger, False, "state"
        self.logins: dict[str, bool] = {}
        self.t0 = clock.now()

    def save(self):
        self.store.save(self.S, self.word)
        self.word = "state"

    def open(self) -> dict:
        """Load the record and the queue, and stop if the record is older than what was really sent."""
        self.S = self.store.load()
        q = self.store.queue()
        if q["used"] - known(self.S):
            raise Stop("record_behind")
        return q

    # ------------------------------------------------------------ alerts
    def alert(self, key: str, word: str, **kw):
        """Written into the record at once, so a run that dies later still leaves the alert for the next one to send."""
        last = self.S["alerts"].get(key)
        if self.read_only or (last and self.clock.now() - when(last) < dt.timedelta(hours=24)):
            return
        self.S["alerts"][key] = iso(self.clock.now())
        self.S["outbox"][key] = WORDS[word].format(**kw)
        self.save()

    def flush(self) -> int:
        """Send through this channel's own bot. If that cannot be done, the run itself fails so it is seen."""
        lost = 0
        for key, text in list(self.S["outbox"].items()):
            if self.telegram and telegram(self.http, *self.telegram, f"{self.cfg['label']}: {text}"):
                log("alert_sent")
            else:
                lost += 1
                log("alert_not_sent")
                if self.telegram:
                    continue                        # a bot that is down gets it again next time
            del self.S["outbox"][key]
        return 1 if lost else 0

    # ------------------------------------------------------------ items
    def waiting(self, queue) -> list[dict]:
        """Not started yet. A refused item comes back only when its item.enc has been replaced."""
        return [q for q in queue if q["id"] not in known(self.S) and q["name"] != "used"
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
        used = {h for x in self.S["items"].values() for h in x["texts"]} | {h for x in self.S["done"].values() for h in x[1:]}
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
        return [short_hash("t" + meta["title"].casefold()), short_hash("i" + norm(c["instagram"])), short_hash("k" + norm(c["tiktok"])),
                short_hash("f" + norm(c["facebook"]))]

    # ------------------------------------------------------------ the tick
    def tick(self) -> int:
        q = self.open()
        waiting, now = self.waiting(q["items"]), self.clock.now()
        slot = current_slot(self.cfg, now)
        in_time = now - slot <= LATE
        is_open = in_time and not self.used(slot) and iso(slot) > self.S.get("repaired", "")
        if not self.enabled:
            if now - when(self.S["alive"]) > ALIVE:
                self.S["alive"] = iso(now)
                self.save()
            return self.dry(waiting, is_open, files=False)
        if in_time and self.S.get("opened") != iso(slot):
            self.opened(slot, now)
        if q["leaked"]:
            log("release_is_public")
            self.alert("public", "public")
        if not self.cfg["meta_app_live"]:
            self.alert("app-live", "app_live")
        self.recheck()
        self.finish_open(q["items"])
        self.missed(now, slot)
        if is_open:
            self.fill(slot, waiting)
        elif self.used(slot):
            log("slot_already_used")
        else:
            log("not_due")
        if self.S.get("fb_halt"):
            self.alert("fb-hidden", "hidden", t=self.S["fb_halt"])
        if now - when(self.S["alive"]) > ALIVE:
            self.S["alive"] = iso(now)
        return self.close()

    def close(self) -> int:
        self.trim()
        if self.S["outbox"]:
            self.save()                             # results first: sending alerts must not be able to lose them
        code = self.flush()
        self.save()
        log("done")
        return code

    def opened(self, slot, now):
        """First run in a slot. Its save is named "slot": a public, neutral sign of life that a watcher elsewhere can read."""
        self.S["opened"], self.S["alive"], self.word = iso(slot), iso(now), "slot"
        self.S["backup"] = self.S.get("backup", 0) + 1 if self.trigger == "schedule" else 0
        if self.S["backup"]:
            log("backup_timer_opened", n=self.S["backup"])
        if self.S["backup"] >= 2:
            self.alert("timer", "timer", n=self.S["backup"])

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
                now = self.clock.now()
                self.S["items"][item.id] = {"slot": iso(slot), "at": iso(now), "until": iso(now + POST_FOR), "n": q["n"], "title": item.meta["title"],
                                            "texts": self.texts(item.meta), "digest": box["digest"],
                                            "p": {n: {"state": "todo", "tries": 0, "first_at": iso(slot)} for n in PLATFORMS}}
                log("claimed", item.id)             # the first save makes it real. If another run got there first, that save stops this run
                self.work(item, fresh=True)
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

    def finish_open(self, queue, only=None):
        by_id = {q["id"]: q for q in queue}
        for iid, x in self.S["items"].items():
            if only not in (None, iid) or all(r["state"] in FINAL for r in x["p"].values()):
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
                    if self.clock.now() - when(x["at"]) > GIVE_UP:
                        for r in x["p"].values():
                            if r["state"] not in FINAL:
                                r["state"] = "unsure" if r["tries"] else "failed"
                    continue
                self.work(item)

    def work(self, item, fresh=False):
        x = self.S["items"][item.id]
        for name in PLATFORMS:
            if x["p"][name]["state"] in FINAL:
                continue
            if self.clock.now() - self.t0 > BUDGET:
                log("too_long_running")
                break
            self.one(item, x, name, fresh)          # its result is saved with the next step, or below
        self.save()
        self.mark(x)

    def mark(self, x):
        """The release itself says "used" before anything is sent, so no lost or older record can send it again."""
        if not x.get("marked"):
            self.store.mark_used(x["n"], next(i for i, y in self.S["items"].items() if y is x))
            x["marked"] = True

    def one(self, item, x, name, fresh):
        """Move one platform of one item one step on."""
        r, plat, now, title = x["p"][name], self.p[name], self.clock.now(), x["title"][:80]
        over = now > when(r.get("until") or x["until"])

        def end(state, word, event):
            r["state"] = state
            log(event, item.id, name)
            self.alert(f"{word}-{item.id}-{name}", word, p=name.title(), t=title, n=r["tries"])

        if self.blocked(name) and not r["tries"]:
            r["state"] = "halted"
            log("halted", item.id, name)
            return
        if r["tries"] and now - when(r["at"]) < SETTLE:
            log("waiting_to_look_again", item.id, name)
            return
        seen = None
        if self.login(name):                        # ask first, whatever the record says happened
            try:
                seen = plat.lookup(item, r)
            except (Unsure, Refused, LoginBad, NetError, KeyError, TypeError, ValueError, IndexError):
                pass
        if seen == LIVE:
            log("found_already_posted", item.id, name)
            return self.live(item, r, name)
        if seen == DOUBT:
            return end("unsure", "unsure", "unsure_total")
        if r["tries"] and seen != NOT:
            log("outcome_still_unknown", item.id, name)
            if now - when(r["at"]) > GIVE_UP:
                end("unsure", "unsure", "unsure_total")
            return
        if r["tries"] >= MAX_TRIES:
            return end("failed", "failed", "failed_final")
        r["state"] = "todo"
        if self.blocked(name):
            r["state"] = "halted"
            log("halted", item.id, name)
            return
        if over:
            return end("failed", "window", "outside_window")
        if not self.login(name) or (seen != NOT and not fresh):
            return                                  # only an item taken from "ready" a moment ago may go without that answer
        r["tries"] += 1
        r["state"], r["at"] = "intent", iso(now)
        self.save()                                 # the intent is on record before anything is sent
        self.mark(x)
        log("trying", item.id, name, r["tries"])
        try:
            plat.post(item, r, self.save)
        except Refused:
            r["state"] = "todo"
            if r.get("nolabel"):
                self.no_label(item, name, title)
            log("failed_will_retry", item.id, name)     # after the last try the next tick looks once more, then gives up
            return
        except Doubt:
            return end("unsure", "unsure", "unsure_total")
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

    def trim(self):
        """Finished items shrink to word hashes, then to their id, which stays for ever."""
        now, S = self.clock.now(), self.S
        for iid, x in list(S["items"].items()):
            rs = list(x["p"].values())
            if any(r["state"] not in FINAL or (r["state"] == "posted" and r.get("verified") is None) for r in rs):
                if now - when(x["at"]) < dt.timedelta(days=OPEN_DAYS):
                    continue
            if now - when(x["at"]) < dt.timedelta(days=FULL_DAYS if all(r["state"] == "posted" for r in rs) else OPEN_DAYS):
                continue
            for r in rs:
                S["n"][r["state"]] = S["n"].get(r["state"], 0) + 1
            S["done"][iid] = [x["at"][:10], *x["texts"]]
            del S["items"][iid]
        for iid, d in list(S["done"].items()):
            if d[0] < iso(now - dt.timedelta(days=WORD_DAYS))[:10]:
                del S["done"][iid]
                S["old"].append(iid)
        S["alerts"] = {k: v for k, v in S["alerts"].items() if now - when(v) < dt.timedelta(days=2)}

    # ------------------------------------------------------------ other commands
    def dry_run(self) -> int:
        return self.dry(self.waiting(self.open()["items"]), True, files=True)

    def catch_up(self, platform: str = "") -> int:
        """By hand: the oldest kept item gets another chance on platforms where it was never tried. Uncertain ones stay out."""
        queue = self.open()["items"]
        if not self.enabled:
            log("switch_off_dry_run")
            return 0
        for iid, x in self.S["items"].items():
            names = [n for n, r in x["p"].items() if r["state"] in ("failed", "halted") and not r["tries"] and not self.blocked(n) and platform in ("", n)]
            if names:
                for n in names:
                    x["p"][n].update(state="todo", until=iso(self.clock.now() + POST_FOR))
                self.finish_open(queue, only=iid)
                return self.close()
        log("nothing_to_catch_up")
        return 0

    def check(self) -> int:
        """Read only: the four logins, the record, the logged-out Facebook test on the control reel, the alert bot."""
        self.read_only = True
        self.open()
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
        q = self.waiting(self.open()["items"])
        ready, states = sum(x["ready"] for x in q), [r["state"] for x in self.S["items"].values() for r in x["p"].values()]
        log("ready", n=ready)
        log("on_hold", n=len(q) - ready)
        log("days_left", n=ready // len(self.cfg["slot_hours"]))
        for k in ("posted", "failed", "unsure"):
            log(k + "_total", n=states.count(k) + self.S["n"].get(k, 0))
        now = self.clock.now()
        log("minutes_to_next_slot", n=int((next_slot(self.cfg, now) - now).total_seconds() // 60))
        if self.blocked("facebook"):
            log("halted", platform="facebook")
        if not self.enabled:
            log("switch_off_dry_run")
        return 0

    def repair(self) -> int:
        self.S, new = self.store.repair()
        for i in new[:40]:
            log("counted_as_used", i)
        if new:
            self.alert("repair-" + self.S["repaired"], "repaired", n=len(new), ids=", ".join(new[:40]) + (" and older ones" if new[40:] else ""))
        self.save()
        code = self.flush()
        self.save()
        log("repaired", n=len(new))
        return code

    def resume_facebook(self) -> int:
        self.open()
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
