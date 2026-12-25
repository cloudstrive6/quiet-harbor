"""Settings, slots, encryption and the only log function. Nothing here talks to a network."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
import zlib
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc
PLATFORMS = ("youtube", "facebook", "instagram", "tiktok")
LATE = dt.timedelta(hours=3)            # a slot may be claimed up to this long after it starts
POST_FOR = dt.timedelta(hours=3)        # and from the claim, posting gets this long of its own
MAX_TRIES = 2                           # per platform per item, for ever
LOW_STOCK = 9                           # three days at three a day
SECRETS = ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN", "META_PAGE_ACCESS_TOKEN", "META_PAGE_ID",
           "META_IG_USER_ID", "POSTFORME_API_KEY")


class Stop(Exception):
    """End the run now. code is one of the fixed words in EVENTS."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Clock:
    def now(self) -> dt.datetime:
        return dt.datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


# ---------------------------------------------------------------- log: fixed words only, because run logs are public
EVENTS = frozenset("""
switch_off_dry_run would_post would_reject not_due slot_already_used queue_empty nothing_approved claimed trying posted
failed_will_retry failed_final outcome_unknown outcome_still_unknown found_already_posted waiting_to_look_again
outside_window halted verified not_verified_yet unverified hidden_from_public public_test_inconclusive item_rejected
slot_missed low_stock login_ok login_bad login_unchecked wrong_account missing_secret alert_sent alert_not_sent
another_run_active state_missing state_unreadable state_not_saved state_exists state_created config_invalid
item_unreadable release_is_public cover_set cover_not_set label_refused platform_code_error run_failed done
ready on_hold days_left posted_total failed_total unsure_total minutes_to_next_slot resumed control_visible
control_not_visible telegram_ok telegram_missing telegram_bad state_ok too_long_running github_refused
record_behind queue_not_empty repaired counted_as_used nothing_to_catch_up backup_timer_opened
""".split())


def log(event: str, item: str = "", platform: str = "", n: int | None = None) -> None:
    if event not in EVENTS or (item and not re.fullmatch(r"[0-9a-f]{12}", item)) or (platform and platform not in PLATFORMS):
        event, item, platform, n = "run_failed", "", "", None
    print(" ".join(x for x in (item[:6], platform, event, "" if n is None else str(int(n))) if x), flush=True)


# ---------------------------------------------------------------- settings
CONFIG_KEYS = {"label": str, "timezone": str, "slot_hours": list, "yt_handle": str, "fb_page_name": str, "ig_username": str,
               "tiktok_name": str, "fb_control_url": str, "meta_app_live": bool, "banned_words": list}


def read_config(text: str) -> dict:
    """The CONFIG secret: one JSON object. Everything that names the channel lives here, never in the code."""
    try:
        c = json.loads(text)
        assert isinstance(c, dict) and set(c) == set(CONFIG_KEYS)
        assert all(type(c[k]) is t for k, t in CONFIG_KEYS.items())
        assert all(c[k].strip() for k, t in CONFIG_KEYS.items() if t is str)
        assert c["fb_control_url"].startswith("https://www.facebook.com/")
        ZoneInfo(c["timezone"])
        h = c["slot_hours"]
        assert h and h == sorted(set(h)) and all(type(x) is int and 0 <= x <= 23 for x in h)
        # slots must be further apart than the late window, clock changes included, or two could be open at once
        assert all((b - a) % 24 > 4 for a, b in zip(h, h[1:] + h[:1])) or len(h) == 1
        assert all(isinstance(w, str) and w.strip() for w in c["banned_words"])
        return c
    except Exception:
        raise Stop("config_invalid") from None


# ---------------------------------------------------------------- slots
def slots_between(cfg: dict, start: dt.datetime, end: dt.datetime) -> list[dt.datetime]:
    """Every slot with start < slot <= end, in UTC. Local wall-clock hours, so a clock change moves the UTC time."""
    tz, out = ZoneInfo(cfg["timezone"]), []
    day, last = start.astimezone(tz).date() - dt.timedelta(days=1), end.astimezone(tz).date() + dt.timedelta(days=1)
    while day <= last:
        for h in cfg["slot_hours"]:
            t = dt.datetime(day.year, day.month, day.day, h, tzinfo=tz).astimezone(UTC)
            if start < t <= end:
                out.append(t)
        day += dt.timedelta(days=1)
    return sorted(set(out))


def current_slot(cfg: dict, now: dt.datetime) -> dt.datetime:
    return slots_between(cfg, now - dt.timedelta(days=2), now)[-1]


def next_slot(cfg: dict, now: dt.datetime) -> dt.datetime:
    return slots_between(cfg, now, now + dt.timedelta(days=2))[0]


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def when(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---------------------------------------------------------------- encryption (authenticated, so an edited file is refused)
class Box:
    def __init__(self, key: str):
        try:
            from cryptography.fernet import Fernet      # here, so the crash alert works even if the install failed
            self.f = Fernet(key.strip().encode())
        except Exception:
            raise Stop("missing_secret") from None

    def seal(self, obj) -> bytes:
        return self.f.encrypt(zlib.compress(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(), 9))

    def open(self, data: bytes):
        try:
            return json.loads(zlib.decompress(self.f.decrypt(data.strip())))
        except Exception:
            raise Stop("state_unreadable") from None


def known(s: dict) -> set:
    """Every item the record has ever started."""
    return {*s["items"], *s["done"], *s["old"]}


def norm(text: str) -> str:
    """The whole caption without hashtags, case or spacing. Never only its opening: a series shares those."""
    return re.sub(r"\s+", " ", re.sub(r"#\S+", " ", text or "")).strip().lower()


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]
