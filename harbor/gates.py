"""Everything an item must pass. The same code runs when it is queued and again in the cloud right before posting."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

W, H, FPS, MAX_SECONDS, MIN_SECONDS, LUFS, LUFS_TOL = 1080, 1920, 60, 60.0, 3.0, -14.0, 1.5
MAX_VIDEO, MAX_COVER, MAX_TAGS = 300_000_000, 2_000_000, 5
CAPTIONS = ("youtube", "facebook", "instagram", "tiktok")
KEYS = {"title", "captions", "hashtags", "approved", "ai_generated", "youtube_altered_content"}
LIMITS = {"youtube": 5000, "facebook": 2200, "instagram": 2200, "tiktok": 2200}
NAMING = re.compile(r"source|author|book|article|credit|citation|reference|url|link|quote", re.I)
NAMED = re.compile(r"(?im)^\s*(sources?|authors?|books?|credits?|references?|citations?)\s*:|\baccording to\b|\bbased on the book\b")


def sha256(path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def digest(meta: dict, video_sha: str, cover_sha: str | None) -> str:
    """Ties the approval to these exact words and these exact files."""
    return hashlib.sha256(json.dumps([meta, video_sha, cover_sha], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def final_text(meta: dict, platform: str) -> str:
    """What is sent. Hashtags are added on every platform but Facebook."""
    cap = meta["captions"][platform].strip()
    return cap if platform == "facebook" or not meta["hashtags"] else cap + "\n\n" + " ".join(meta["hashtags"])


def text_problems(meta, banned=()) -> list[str]:
    """Fixed words, empty when all is well."""
    if not isinstance(meta, dict):
        return ["bad_shape"]
    bad = []
    if any(NAMING.search(str(k)) for k in set(meta) - KEYS):
        bad.append("source_field")
    if set(meta) != KEYS:
        return bad + ["bad_shape"]
    c, tags, title = meta["captions"], meta["hashtags"], meta["title"]
    if not (isinstance(title, str) and isinstance(c, dict) and set(c) == set(CAPTIONS) and all(isinstance(v, str) and v.strip() for v in c.values())
            and isinstance(tags, list) and all(isinstance(t, str) and re.fullmatch(r"#\w+", t) for t in tags)
            and all(type(meta[k]) is bool for k in ("approved", "ai_generated", "youtube_altered_content"))):
        return bad + ["bad_shape"]
    if not meta["approved"]:
        bad.append("not_approved")
    if not title.strip() or len(title) > 100 or "\n" in title:
        bad.append("title_length")
    texts = {p: final_text(meta, p) for p in CAPTIONS}
    if any(len(t.encode("utf-16-le")) // 2 > LIMITS[p] for p, t in texts.items()) or len(texts["youtube"].encode()) > 5000:
        bad.append("caption_length")
    if re.search(r"[<>]", title + texts["youtube"]):
        bad.append("angle_bracket")              # YouTube refuses them
    if any(len(re.findall(r"[#\uff03]\w+", texts[p])) > MAX_TAGS for p in ("instagram", "tiktok")):
        bad.append("too_many_hashtags")
    whole = "\n".join([title, *texts.values()])
    if re.search(r"[\u2012-\u2015]", whole):
        bad.append("dash")
    if NAMED.search(whole) or any(w.casefold() in whole.casefold() for w in banned):
        bad.append("names_a_source")
    return bad


def measure(path) -> dict:
    """Decode the whole file with ffmpeg: size, length, codecs, loudness. Raises ValueError if it does not decode."""
    import imageio_ffmpeg
    r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-nostats", "-xerror", "-i", str(path),
                        "-map", "0:v:0", "-map", "0:a:0?", "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    t = r.stderr.split("Stream mapping:")[0]                       # the input part only
    v = re.search(r"Stream #0:\d+.*?Video: (\w+).*?\b(\d{2,5})x(\d{2,5})\b(.*)", t)
    a = re.search(r"Stream #0:\d+.*?Audio: (\w+)", t)
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    if r.returncode or not v or not d:
        raise ValueError("does not decode")
    loud = re.findall(r"^\s+I:\s+(-?[\d.]+|-inf|nan) LUFS", r.stderr, re.M)
    sar = re.search(r"SAR (\d+):(\d+)", v[4])
    fps = re.search(r"([\d.]+) fps", v[4])
    return {"w": int(v[2]), "h": int(v[3]), "vcodec": v[1], "acodec": a and a[1], "fps": float(fps[1]) if fps else 0,
            "square": not sar or sar[1] == sar[2], "rotated": "rotation of" in t,
            "seconds": int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]), "lufs": float(loud[-1]) if loud else None}


def streamable(path) -> bool:
    """The index (moov) comes before the picture data, so a platform can start reading at once."""
    size, at = Path(path).stat().st_size, 0
    with open(path, "rb") as f:
        while at + 8 <= size:
            f.seek(at)
            head = f.read(16)
            n, kind = int.from_bytes(head[:4], "big"), head[4:8]
            if kind in (b"moov", b"mdat"):
                return kind == b"moov"
            n = int.from_bytes(head[8:16], "big") if n == 1 else n
            if n < 8:
                return False
            at += n
    return False


def file_problems(video, cover=None, measured: dict | None = None) -> list[str]:
    if Path(video).stat().st_size > MAX_VIDEO:
        return ["file_too_big"]
    try:
        m = measured or measure(video)
    except (ValueError, subprocess.SubprocessError, OSError):
        return ["does_not_decode"]
    bad = []
    if (m["w"], m["h"]) != (W, H) or not m["square"] or m["rotated"]:
        bad.append("not_1080x1920")
    if not MIN_SECONDS <= m["seconds"] < MAX_SECONDS:
        bad.append("length")
    if m["vcodec"] != "h264" or m["fps"] != FPS:      # the owner's rule: 60, nothing less
        bad.append("video_format")
    if not streamable(video):
        bad.append("index_not_first")
    if m["acodec"] != "aac" or m["lufs"] is None:
        bad.append("no_audio" if not m["acodec"] else "audio_format")
    elif not abs(m["lufs"] - LUFS) <= LUFS_TOL:
        bad.append("loudness")
    if cover is not None:
        head = Path(cover).read_bytes()[:3]
        if head != b"\xff\xd8\xff" or Path(cover).stat().st_size > MAX_COVER:
            bad.append("bad_cover")
    return bad
