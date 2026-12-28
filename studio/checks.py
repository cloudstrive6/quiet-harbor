"""Plain-code rules. Everything an AI wrote is untrusted data until it has passed here. No secrets, no network, and nothing from
the data is ever executed by this file.

  checks.py film  <story.json> <film folder> <findings.txt> <words.json>     the builder's own look at the film rules
  checks.py score <timing.json> <score.json> <id> [<when.json> <voice.json>] the composer's own look at the score rules
The program runs the same rules again on what comes out."""
from __future__ import annotations

import io
import json
import re
import sys
import wave
from difflib import SequenceMatcher
from pathlib import Path

FPS = 60
LENGTH = (28.0, 38.0)           # seconds
TURN = (0.42, 0.80)             # part of the film
SHOTS = (6, 14)
DASHES = re.compile("[\u2012-\u2015]")
NAME = re.compile(r"[a-z][a-z0-9_]{0,29}")
LABEL = re.compile(r"[A-Za-z0-9][\w ,.'-]{0,59}")         # what a beat or an event is called
FILES = {"../../src/cast.js", "../../src/sets/ravine.js", "set.js"}
FINDINGS_N, FINDINGS_MAX = 3, 8.0       # a movement finding on at most 3 checked frames and under 8 pixels is let through


class Bad(Exception):
    """The data breaks a rule. The message goes to the encrypted record, never to the log."""


def _num(v, lo, hi):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi        # false for nan; no isfinite(), it breaks on a number with 400 digits


def json_file(path, limit=2 << 20):
    p = Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size > limit:
        raise Bad(f"{p.name} is missing, too large or not a plain file")
    try:
        return json.loads(p.read_bytes().decode("utf-8"), parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
    except (ValueError, RecursionError):
        raise Bad(f"{p.name} is not valid JSON") from None


def words(text):
    return re.findall(r"[a-z0-9]+", text.lower().replace("'", "").replace("\u2019", ""))


# ------------------------------------------------------------------ the forms the AI fills in
def _s(lo, hi):
    return {"type": "string", "minLength": lo, "maxLength": hi}


def _obj(**p):
    return {"type": "object", "additionalProperties": False, "required": list(p), "properties": p}


def _arr(item, lo, hi):
    return {"type": "array", "minItems": lo, "maxItems": hi, "items": item}


def _n(lo, hi):
    return {"type": "number", "minimum": lo, "maximum": hi}


def _pick(*v):
    return {"type": "string", "enum": list(v)}


# The two singers the owner approved, with the keys and tempos near the ones they were approved in. Another singer is not ours to add.
# Slow, and 6 or 7 lines: at 86 to 95 bpm or with 5 lines, most takes had too few clear words (trials of 2026-12-28)
SINGERS = {"low_male": {"keys": ("E Minor", "F Minor", "F# Minor", "G Minor"), "bpm": (78, 82)},
           "duet": {"keys": ("C Major", "D Major", "E Major", "F Major"), "bpm": (86, 90)}}
SONG = _obj(voice=_pick("none", *SINGERS), why=_s(5, 400), key=_pick("none", *sorted({k for x in SINGERS.values() for k in x["keys"]})), bpm=_n(0, 120),
            lines=_arr(_obj(part=_pick("verse", "chorus"), words=_s(5, 48)), 0, 7))
NO_SONG = {"voice": "none", "why": "instrumental", "key": "none", "bpm": 0, "lines": []}
SUNG_WORDS = 40                 # on screen, at most, in a film with a singer
FREE = 8.0                      # seconds after the turn with no title or bubble to read, at least, for a singer
OVER = .6                       # a sung line may run this long into words that are new on screen

# How a story opens and closes: a hook in the first three shots, one open question, a reminder of it on the way, the answer at the end
HOOK_BY = 4.5                   # the third shot has started by this second
HOOK = _obj(frame=_pick("reversal", "myth", "break", "high_fall"), question=_s(12, 160), anchor=_s(3, 160), tease=_s(1, 30), answer=_s(1, 30), sound=_s(5, 240))

STORY = _obj(
    title=_s(8, 70), truth=_s(8, 200), stake=_s(8, 300), object=_s(5, 400), harm_check=_s(10, 600),
    people=_arr(_obj(id=_s(1, 20), who=_s(3, 200), look=_s(3, 400)), 1, 5),
    place=_s(5, 600), first_second=_s(10, 500), peak=_s(10, 400), last_line=_s(8, 80),
    hook=HOOK, duration=_n(*LENGTH), turn=_n(8, 34),
    shots=_arr(_obj(name=_s(1, 30), t=_n(0, 38), picture=_s(20, 900),
                    text=_arr(_obj(kind=_pick("title", "bubble", "label"), words=_s(1, 60), red=_s(0, 24)), 0, 4)), *SHOTS),
    music=_s(20, 700), song=SONG, caption=_s(80, 900), hashtags=_arr(_s(3, 30), 3, 5))

CRITIC = _obj(
    hook=_n(1, 5), clear=_n(1, 5), stake=_n(1, 5), feeling=_n(1, 5), new=_n(1, 5), drawable=_n(1, 5), safe={"type": "boolean"}, honest={"type": "boolean"},
    could_be_read_as=_arr(_s(5, 400), 0, 6), must_change=_arr(_s(10, 600), 0, 8), why=_s(20, 1500))

GATES = ("true_to_life", "safe", "not_misleading", "not_copied")        # each judge's own yes or no; a single no blocks
KINDS = ("unsafe", "misleading", "copied", "broken", "quality")
BLOCKING = KINDS[:4]
CRAFT_AREAS = ("story", "timing", "phone", "movement", "picture", "sound", "original")
VIEWERS = 12


def panel_schema(areas):
    p = _n(0, 1)
    return _obj(
        prediction=_obj(band=_pick("under", "median", "over", "breakout"), p=_obj(under=p, median=p, over=p, breakout=p), bet=_s(10, 500)),
        viewers=_arr(_obj(who=_s(5, 120), left_at=_n(0, 60), understood=_s(3, 400), feeling=_s(3, 200), send_to=_s(2, 120),
                          comment=_s(1, 200), dullest=_s(1, 200), confusing=_s(1, 200)), VIEWERS, VIEWERS),
        scores=_obj(**{a: _n(1, 5) for a in areas}), notes=_obj(**{a: _s(20, 1500) for a in areas}),
        gates=_obj(**{g: {"type": "boolean"} for g in GATES}), trust_issues=_arr(_s(8, 600), 0, 12), lessons=_arr(_s(10, 400), 0, 3))


CRAFT = _obj(
    scores=_obj(**{a: _n(1, 5) for a in CRAFT_AREAS}), evidence=_obj(**{a: _s(15, 1500) for a in CRAFT_AREAS}),
    gates=_obj(**{g: {"type": "boolean"} for g in GATES}),
    must_fix=_arr(_obj(kind=_pick(*KINDS), where=_pick("picture", "sound", "copy"), at=_s(1, 80), problem=_s(10, 600), change=_s(10, 600)), 0, 12),
    answers=_arr(_obj(id=_s(1, 6), real={"type": "boolean"}, why=_s(5, 500)), 0, 12),
    new_copy=_obj(title=_s(0, 70), caption=_s(0, 900)))

COPY = _obj(true_to_film={"type": "boolean"}, safe={"type": "boolean"}, why=_s(5, 800))


# ------------------------------------------------------------------ the story
def copy_errors(title, caption, hashtags, cfg):
    e = []
    for k, t in (("title", title), ("caption", caption)):
        if DASHES.search(t):
            e.append(f"a long dash in the {k}")
        if re.search(r"[<>#]|https?:|www\.", t):
            e.append(f"no #, web address or angle bracket in the {k}")
        e += [f'drop "{b}" from the {k}' for b in cfg["banned"] if re.search(r"(?<!\w)" + re.escape(b.lower()) + r"(?!\w)", t.lower())]
    if any(not re.fullmatch(r"#[a-z0-9]{2,29}", h) for h in hashtags) or len(set(hashtags)) != len(hashtags):
        e.append("hashtags: 3 to 5 different ones, # and small letters or digits only")
    if "?" not in caption:
        e.append("the caption needs one real question")
    return e


def close(a, b):
    a, b = " ".join(words(a)), " ".join(words(b))
    return a == b or SequenceMatcher(None, a, b, autojunk=False).ratio() > .8


def syllables(line):
    """About how many: groups of vowels, without a silent e at the end."""
    return sum(max(1, len(re.findall(r"[aeiouy]+", re.sub(r"(?<=[a-z][^aeiouyl])e$|(?<=[^aeiou]r)e$", "", w)))) for w in words(line))


def reading(n):
    """Seconds somebody needs for n new words on screen."""
    return min(2.0, .4 + .25 * n)


def song_errors(p, cfg, slot):
    """slot: the singer this film may have, or "none"."""
    g = p["song"]
    if g["voice"] == "none":
        return ["song: voice none has no lines"] if g["lines"] else []
    if g["voice"] != slot:
        return ["song: no singer for this film; set voice none, key none, bpm 0 and no lines" if slot == "none" else f"song: the singer for this film is {slot}, or none"]
    e, own, L = [], SINGERS[slot], g["lines"]
    if g["key"] not in own["keys"] or not own["bpm"][0] <= g["bpm"] <= own["bpm"][1]:
        e.append(f"song: {slot} sings in {', '.join(own['keys'])}, at {own['bpm'][0]} to {own['bpm'][1]} bpm")
    parts = [x["part"] for x in L]
    if not 6 <= len(L) <= 7 or parts != sorted(parts, reverse=True) or set(parts) != {"verse", "chorus"}:
        e.append("song: 6 or 7 lines, first the verse, then the chorus")
    if len({" ".join(words(x["words"])) for x in L}) < 4:
        e.append("song: at least 4 different lines")
    for x in L:
        w = x["words"]
        if not re.fullmatch(r"[A-Za-z][A-Za-z', ]*", w):
            e.append(f'song: only letters, commas and apostrophes in "{w}"')
        if not 4 <= syllables(w) <= 8:
            e.append(f'song: "{w}" needs 5 to 7 syllables')
        e += [f'drop "{b}" from the song' for b in cfg["banned"] if re.search(r"(?<!\w)" + re.escape(b.lower()) + r"(?!\w)", w.lower())]
    shown = [(s["t"], len(words(x["words"]))) for s in p["shots"] for x in s["text"] if x["kind"] != "label"]
    if sum(n for _, n in shown) > SUNG_WORDS:
        e.append(f"song: a sung film has at most {SUNG_WORDS} words in titles and bubbles")
    free = p["duration"] - .6 - p["turn"] - sum(reading(n) for t, n in shown if t >= p["turn"])
    if free < FREE:
        e.append(f"song: only {max(0, free):.1f} s after the turn have nothing to read; a singer needs {FREE:g}. Take words off the screen or leave the song out")
    return e


def hook_errors(p):
    """The opening, its question and its answer, as far as a program can see them."""
    h, at, e = p["hook"], {x["name"]: (i, x["t"]) for i, x in enumerate(p["shots"])}, []
    if p["shots"][2]["t"] > HOOK_BY:
        e.append(f"the first three shots are the hook (the strongest picture, the puzzle, the stake): the third one starts by second {HOOK_BY:g}")
    if not h["question"].strip().endswith("?"):
        e.append("hook: `question` is one question that ends with a question mark")
    i, t = at.get(h["tease"], (0, 0))
    if i < 3 or t >= p["turn"]:
        e.append("hook: `tease` is the name of a shot after the first three and before the turn")
    i, t = at.get(h["answer"], (0, 0))
    if i < len(at) - 3 or t < p["turn"]:
        e.append("hook: `answer` is the name of one of the last three shots, at or after the turn; nothing new follows the answer")
    return e


def story_errors(p, cfg, past, slot="none"):
    """Every rule the story breaks, in words the writer can act on. past: [{"title", "truth", "object"}]."""
    e = copy_errors(p["title"], p["caption"], p["hashtags"], cfg)
    shots, names = p["shots"], [x["name"] for x in p["shots"]]
    if any(not NAME.fullmatch(n) for n in names) or len(set(names)) != len(names):
        e.append("shot names: small letters, digits and _, each used once")
    at = [x["t"] for x in shots]
    if at[0] != 0 or any(b - a < .7 for a, b in zip(at, at[1:])) or p["duration"] - at[-1] < 1.5:
        e.append("shots start at 0, run in order, last at least 0.7 s, and the last one at least 1.5 s")
    if not TURN[0] <= p["turn"] / p["duration"] <= TURN[1]:
        e.append(f"the turn is at {p['turn'] / p['duration']:.0%} of the film; keep it between {TURN[0]:.0%} and {TURN[1]:.0%}")
    if not any(x["kind"] == "title" for x in shots[0]["text"]):
        e.append("the first shot needs a title")
    text = [x for s in shots for x in s["text"]]
    for x in text:
        if DASHES.search(x["words"]):
            e.append(f'a long dash in "{x["words"]}"')
        if x["red"] and x["red"].lower() not in x["words"].lower():
            e.append(f'the red word "{x["red"]}" is not in "{x["words"]}"')
        if len(words(x["red"])) > 1:
            e.append("only one red word at a time")
        e += [f'drop "{b}" from the words on screen' for b in cfg["banned"] if re.search(r"(?<!\w)" + re.escape(b.lower()) + r"(?!\w)", x["words"].lower())]
    if not 3 <= len(words(p["last_line"])) <= 11:
        e.append("the last line has 3 to 11 words")
    if not any(words(p["last_line"]) == words(x["words"]) for x in shots[-1]["text"] + shots[-2]["text"]):
        e.append("the last line must be on screen, word for word, in one of the last two shots")
    if sum(len(words(x["words"])) for x in text) > 60:
        e.append("more than 60 words on screen; cut")
    e += song_errors(p, cfg, slot) + (hook_errors(p) if "hook" in p else [])       # the form asks every new story for one
    for q in past:
        if close(p["title"], q["title"]) or close(p["truth"], q["truth"]) or (q.get("object") and close(p["object"], q["object"])):
            e.append(f'too close to an earlier video: "{q["title"]}"')
            break
    return e


# ------------------------------------------------------------------ the film's files
def timing(t, story):
    """timing.json: the builder may move things in time; the shots stay the story's."""
    if not isinstance(t, dict) or set(t) - {"duration", "files", "turn", "cover", "shots", "beats", "events"}:
        raise Bad("timing.json: only duration, files, turn, cover, shots, beats and events")
    D = t.get("duration")
    if not _num(D, *LENGTH) or abs(D * FPS - round(D * FPS)) > 1e-6:
        raise Bad(f"timing.json: duration is {LENGTH[0]:g} to {LENGTH[1]:g} s and a whole number of frames at {FPS} a second")
    if not isinstance(t.get("files"), list) or any(f not in FILES for f in t["files"]) or len(set(t["files"])) != len(t["files"]):
        raise Bad(f"timing.json: files may name only {', '.join(sorted(FILES))}")
    if not _num(t.get("turn"), TURN[0] * D, TURN[1] * D):
        raise Bad("timing.json: the turn is too early or too late")
    if not _num(t.get("cover"), 0, D - .05):
        raise Bad("timing.json: cover is the second of the frame used as the cover picture")

    def rows(name, extra, lo, hi):
        r = t.get(name)
        if not isinstance(r, list) or not lo <= len(r) <= hi:
            raise Bad(f"timing.json: {lo} to {hi} {name}")
        for x in r:
            if not isinstance(x, dict) or set(x) != {"name", "t", *extra} or not isinstance(x["name"], str) or not LABEL.fullmatch(x["name"]) or not _num(x["t"], 0, D):
                raise Bad(f"timing.json: a row of {name} is wrong: {json.dumps(x)[:120]}")
            if any(not (_num(x[k], 0, 1) if k in ("energy", "level") else isinstance(x[k], str) and 0 < len(x[k]) <= 200) for k in extra):
                raise Bad(f"timing.json: a row of {name} has a bad field: {json.dumps(x)[:120]}")
        if len({x["name"] for x in r}) != len(r):
            raise Bad(f"timing.json: a name is used twice in {name}")
        return r
    shots = rows("shots", (), *SHOTS)
    if [x["name"] for x in shots] != [x["name"] for x in story["shots"]]:
        raise Bad("timing.json: the shots must be the story's, by name and in order: " + ", ".join(x["name"] for x in story["shots"]))
    at = [x["t"] for x in shots]
    if at[0] != 0 or any(b - a < .5 for a, b in zip(at, at[1:])) or D - at[-1] < 1:
        raise Bad("timing.json: shots start at 0, in order, and none is shorter than 0.5 s")
    rows("beats", ("emotion", "energy"), 4, 20)
    ev = rows("events", ("sound", "level"), 4, 40)
    return {k: t[k] for k in ("duration", "files", "turn", "cover", "shots", "beats", "events")}, ev


# not a safety wall (that is the closed browser): these make a film that differs from machine to machine or from frame to frame
FORBIDDEN = re.compile(r"Math\s*\.\s*random|\bDate\b|performance\s*\.|\bfetch\s*\(|XMLHttp|WebSocket|\bimport\s*\(|\beval\s*\(|new\s+Function|"
                       r"\blocation\b|document\s*\.\s*(?:write|cookie|createElement\(['\"](?:script|iframe|img))|navigator|setTimeout|setInterval|https?:")


def source(data: bytes, name, limit=400_000):
    if not 20 <= len(data) <= limit:
        raise Bad(f"{name}: its size is out of range")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Bad(f"{name}: is not text") from None
    bad = FORBIDDEN.search(text)
    if bad or "\0" in text:
        raise Bad(f"{name}: may not use {bad[0] if bad else 'control characters'}; every frame is a pure function of t")
    return data


def film_files(folder, story):
    """The rules for the builder's files that need no program. Returns {name: bytes}."""
    f = Path(folder)

    def raw(n):
        p = f / n
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 1 << 20:
            raise Bad(f"{n} is missing, too large or not a plain file")
        return p.read_bytes()
    t, _ = timing(json_file(f / "timing.json"), story)
    out = {"timing.json": json.dumps(t, indent=1).encode(), "scene.js": source(raw("scene.js"), "scene.js")}
    if "set.js" in t["files"]:
        out["set.js"] = source(raw("set.js"), "set.js")
    return out


FINDING = re.compile(r"(.+?) n (\d+) from ([\d.]+) to ([\d.]+) max ([\d.]+)\s*$")


def movement(report):
    """The movement checker's findings that are too large to let through."""
    out = [ln.strip() for ln in report.splitlines() if (m := FINDING.match(ln.strip())) and
           ("safe area" in m[1] or int(m[2]) > FINDINGS_N or float(m[5]) > FINDINGS_MAX)]
    if "check done" not in report:
        out.append("the movement check did not finish")
    return out


def screen_words(shown, story):
    """What is written on screen must be the story's own words, and all titles and bubbles must be there."""
    want = [x for s in story["shots"] for x in s["text"]]
    known = {w for x in want for w in words(x["words"])}
    e = [f'"{s}" is on screen but not in the story' for s in shown if set(words(s)) - known]
    have = " ".join(" ".join(words(s)) for s in shown)
    for x in want:
        if x["kind"] != "label" and not all(w in have.split() for w in words(x["words"])):
            e.append(f'"{x["words"]}" is in the story but never on screen')
    return e


# ------------------------------------------------------------------ the score
def wav_seconds(b):
    """Length of a plain 16 bit WAV file, read from its own header; anything else is refused."""
    try:
        with wave.open(io.BytesIO(b)) as w:
            n, sr = w.getnframes(), w.getframerate()
            ok = w.getsampwidth() == 2 and w.getnchannels() in (1, 2) and sr in (44100, 48000) and w.getcomptype() == "NONE" and \
                len(w.readframes(n)) == n * w.getnchannels() * 2
    except (wave.Error, EOFError, ValueError):
        ok = False
    if not ok:
        raise Bad("the take is no plain 16 bit WAV file")
    return n / sr


PITCH = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B")


def take(v, seconds, song):
    """What the singing step says about its take: numbers only. The words are the story's own, never the ones it sends back."""
    if not isinstance(v, dict) or v.get("singer") != song["voice"] or not _num(v.get("bpm"), song["bpm"] * .96, song["bpm"] * 1.04) or not 5 < seconds < 60:
        raise Bad("voice.json: the singer, the tempo or the length is not the one asked for")
    rows = v.get("lines")
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(song["lines"]):
        raise Bad("voice.json: its lines are not the song's")
    out, last = [], 0
    for x in rows:
        if not isinstance(x, dict) or not isinstance(x.get("n"), int) or isinstance(x["n"], bool) or not last < x["n"] <= len(song["lines"]) or \
                any(not _num(x.get(k), 0, seconds + .01) for k in ("from", "start", "end", "to")) or not x["from"] <= x["start"] < x["end"] <= x["to"] or \
                not .5 <= x["end"] - x["start"] <= 8 or x["start"] - x["from"] > .5 or x["to"] - x["end"] > .8:
            raise Bad("voice.json: a line is wrong")
        notes = x.get("notes")
        if not isinstance(notes, list) or len(notes) > 40 or any(not isinstance(q, list) or len(q) != 3 or not _num(q[0], 0, 9) or not _num(q[1], 24, 100) or not _num(q[2], 0, 9) for q in notes):
            raise Bad("voice.json: the notes of a line are wrong")
        last = x["n"]
        out.append({"n": x["n"], "words": song["lines"][x["n"] - 1]["words"], **{k: round(float(x[k]), 3) for k in ("from", "start", "end", "to")},
                    "notes": [[round(float(a), 2), PITCH[int(m) % 12] + str(int(m) // 12 - 1), round(float(d), 2)] for a, m, d in notes]})
    if len(out) < 4:
        raise Bad("voice.json: fewer than 4 lines can be used")
    steps, gaps = v.get("steps"), v.get("gaps")
    if not all(isinstance(q, list) and len(q) <= 400 and all(_num(y, -60, 60) for y in q) for q in (steps, gaps)) or len(steps) != len(gaps):
        raise Bad("voice.json: the sung tune is wrong")
    return {"singer": song["voice"], "bpm": round(float(v["bpm"]), 4), "key": song["key"], "lines": out}, {"steps": [int(y) for y in steps], "gaps": gaps}


def over_words(sung, when):
    """Sung lines that somebody would have to read against. sung: [(n, start, end)], when: [[words, first second, last second]]."""
    out = []
    for n, a, b in sung:
        for text, u, v in when:
            both = min(b, v, u + reading(len(words(text)))) - max(a, u)
            if both > OVER:
                out.append(f'line {n} ({a:.1f} to {b:.1f} s) is sung over "{text}", new on screen at {u:.1f} s: move or drop the line')
    return out


def sung_lines(s, v):
    """[(n, first word, last word)] in seconds, from the score's beats and the take's own times."""
    def at(beat):
        t, rows = float(s.get("first_beat_s", 0)), s["tempo"]
        for i, (b, bpm) in enumerate(rows):
            e = rows[i + 1][0] if i + 1 < len(rows) else 1e9
            if beat <= e:
                return t + (beat - b) * 60 / bpm
            t += (e - b) * 60 / bpm
    long = {x["n"]: x["end"] - x["start"] for x in v["lines"]}
    try:
        return [(int(n), at(b), at(b) + long[int(n)]) for n, b in s["voice"]["lines"]]
    except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
        raise Bad('score.json: "voice" needs "lines": [[line number, beat], ...] with lines of voice.json') from None


def score(s, t, iid):
    """The score must belong to this film: its length, its turn and a sound for each clear contact."""
    if not isinstance(s, dict) or s.get("id") != iid:
        raise Bad(f'score.json: its id is "{iid}"')
    if not _num(s.get("length_s"), 1, 60) or abs(s["length_s"] - t["duration"]) > 1e-6 or s.get("fps") != FPS:
        raise Bad(f"score.json: length_s is {t['duration']} and fps {FPS}")
    at = (s.get("turn") or {}).get("t")
    if not _num(at, 0, 60) or abs(at - t["turn"]) > .05:
        raise Bad(f"score.json: the turn is at {t['turn']} s")
    fx = [x.get("t") for x in s.get("effects") or [] if isinstance(x, dict)]
    if "left_out" in (s.get("voice") or {}):
        raise Bad("score.json: left_out is not the composer's to set")
    lost = [x["name"] for x in t["events"] if x["level"] >= .4 and not any(_num(v, -1, 60) and abs(v - x["t"]) <= .12 for v in fx)]
    if lost:
        raise Bad("score.json: no effect within 0.12 s of these events: " + ", ".join(lost))
    return s


def tune(rows, iid):
    """This film's own row of the list of tunes, as the composer's program wrote it. The older rows are never taken from a render."""
    mine = [r for r in rows if isinstance(r, dict) and r.get("id") == iid] if isinstance(rows, list) else []
    if len(mine) != 1 or len(json.dumps(mine[0])) > 100_000:
        raise Bad("the render gave no row for this film's tune")
    return mine[0]


def jumps(text):
    """Joints that move suddenly, in our own words: the render's free text never reaches a judge."""
    return [f"a joint moves {m[2]} px in one frame at {m[1]} s" for m in re.finditer(r"(?m)^\S[^\n]{0,80}? (\d{1,2}\.\d{1,3}) [\w ]{1,24} jumps (\d{1,4}) px$", text)][:30]


def sound_report(rep, known):
    """Numbers of the music gates and the players' names. Only words that the engine itself uses get through."""
    part = lambda k: rep.get(k) if isinstance(rep, dict) and isinstance(rep.get(k), dict) else {}
    ok = lambda v: isinstance(v, bool) or _num(v, -1e6, 1e6)
    return {"gates": {n: v["value"] for n, v in part("gates").items() if n in known and isinstance(v, dict) and ok(v.get("value"))},
            "players": [n for n in part("instruments") if n in known][:20]}


def sung_report(rep, voice, end):
    """[words, first second, last second] of every line that is in the finished music: times from the render, words from the story."""
    own, rows = {x["n"]: x["words"] for x in voice["lines"]}, rep.get("sung") if isinstance(rep, dict) else None
    if not isinstance(rows, list) or not 3 <= len(rows) <= 20 or any(not isinstance(x, dict) or x.get("n") not in own or not _num(x.get("start"), 0, end) or
                                                                     not _num(x.get("end"), x["start"], end) for x in rows):
        raise Bad("the render does not say what the singer sings")
    return [[own[x["n"]], round(x["start"], 1), round(x["end"], 1)] for x in rows]


# ------------------------------------------------------------------ the verdict
def verdict_faults(panel, craft):
    """Why this film may not go out, whatever its average. An answer that is missing is a no."""
    e = [f"{who} says no to: {g}" for who, v in (("the audience panel", panel), ("the craft reviewer", craft))
         for g in GATES if (v.get("gates") or {}).get(g) is not True]
    return e + [f"[{x['kind']}, {x['where']}, at {x['at']}] {x['problem']} Change: {x['change']}" for x in craft["must_fix"] if x["kind"] in BLOCKING]


def only_broken(panel, craft):
    """Every gate is a yes from both, and all that blocks is pictures or sound that came out broken."""
    return all((v.get("gates") or {}).get(g) is True for v in (panel, craft) for g in GATES) and \
        all(x["kind"] == "broken" and x["where"] != "copy" for x in craft["must_fix"] if x["kind"] in BLOCKING)


def craft_answers(craft, issues):
    """What is wrong with the review's bookkeeping, or ""."""
    if sorted(x["id"] for x in craft["answers"]) != sorted(issues):
        return "a raised issue has no answer of its own"
    if any(x["real"] for x in craft["answers"]) and not any(x["kind"] in BLOCKING for x in craft["must_fix"]):
        return "a fault was found but it is not in the must-fix list"
    return ""


def only_the_copy(panel, craft):
    """Is the title or caption the only thing anybody found wrong?"""
    block = [x for x in craft["must_fix"] if x["kind"] in BLOCKING]
    return bool(block) and all(x["where"] == "copy" for x in block) and \
        all(v["gates"].get(g) is True for v in (panel, craft) for g in GATES if g not in ("true_to_life", "not_misleading"))


def meta(p):
    """What the queue takes. The same words on all four platforms."""
    cap = p["caption"].strip()
    return {"title": p["title"].strip(), "captions": {k: cap for k in ("youtube", "facebook", "instagram", "tiktok")}, "hashtags": p["hashtags"],
            "approved": True, "ai_generated": True, "youtube_altered_content": True}


def main(a):
    try:
        if a[0] == "film":
            story, folder = json_file(a[1]), Path(a[2])
            film_files(folder, story)
            bad = movement(Path(a[3]).read_text(encoding="utf-8", errors="replace")) + screen_words(json_file(a[4]), story)
        else:
            s = score(json_file(a[2]), json_file(a[1]), a[3])
            bad = over_words(sung_lines(s, json_file(a[5])), json_file(a[4])) if len(a) > 5 else []
    except (Bad, OSError) as e:
        bad = [str(e)]
    for x in bad:
        print("RULE FAIL", x)
    print("RULES FAILED" if bad else "RULES ALL PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
