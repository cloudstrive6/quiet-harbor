"""One film, from idea to the waiting queue, with nobody at a keyboard. Each command is a job or step of .github/workflows/studio.yml.

Trusted jobs (reserve, plan, accept, finish, decide, queue, fail) read the private store and never run anything an AI wrote.
AI jobs (write, build, judge) hold the Claude login; they and the render job also hold BOX_KEY, which opens nothing but the bundles
between the jobs of a run (box.py). None of them holds STATE_KEY. What they give back is untrusted data (checks.py).

State of each film: work/<num>/state.json. Steps:
  reserved > written > built > filmed > judged > ready > queued      (or skipped, or held)
Every run resumes the oldest open film from its last finished step. A step gets two tries. A confirmed usage limit is not a
try, but it may stop a step only PAUSES times. A low score alone never drops a film; anything unsafe, misleading, copied or
broken always does, whatever its average. Nothing private is printed: stories, scores and reasons go to the store and the notice.

Some films have a singer (slot() says when, the writer says whether). Between `written` and the build, the sing job makes a take with open
models inside the walls, and the voice job checks and keeps it. A song never holds a film: whatever goes wrong with it, drop_song()
takes it out and the film gets an instrumental score.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import agent  # noqa: E402
import box  # noqa: E402
import checks as C  # noqa: E402
import store as S  # noqa: E402

ATTEMPTS = 2            # tries per step
AI_CALLS = 18           # AI calls per film, hard cap (a normal film needs 6); a call that met the usage limit counts too
AI_MINUTES = 600        # minutes of model time per film, hard cap
PAUSES = 3              # waits for a usage limit per step; at the next one the film is dropped
RENDERS = 2             # render runs per version
FIX_ROUNDS = 2          # trips back to the builder per film; the second only for something broken, never for a low score
WRITE_ROUNDS, CRITIC_ROUNDS = 3, 2
STAGE_CALLS = {"write": 2 * WRITE_ROUNDS, "build": 2, "judge": 2}
STAGE_MINUTES = {"write": 90, "build": 280, "judge": 80}
SINGERS = 2             # machines that sing at the same time, four takes each (the matrix in studio.yml)
SING_TRIES = 2          # runs that may start on one film's song; one that ends without a take drops it at once
LEAST_MINUTES = 30      # no AI step starts with less
CRAFT_PASS = 4.3
PAUSE_HOURS = 3
STALL_HOURS = 24
NEXT = {"reserved": "write", "written": "build", "built": "render", "filmed": "judge", "judged": "decide", "ready": "queue"}
ORDER = ["reserve", "write", "plan", "voice", "build", "accept", "render", "finish", "judge", "decide", "queue"]
FILM = ("timing.json", "scene.js", "set.js")
SCORE_ERRORS = [
    r"^Virality Score \d+(\.\d+)? below pass \d+(\.\d+)?$",
    r"^brain-system sub-score below \d+(\.\d+)?: [\w -]+ \d+(\.\d+)?(, [\w -]+ \d+(\.\d+)?)*$",
    r"^below floor \d+(\.\d+)?: [\w-]+(, [\w-]+)*$",
    r"^fix round must not score lower: .*$",
    r"^score must rise: \d+(\.\d+)? is below the channel bar .*$",
]


class Stop(Exception):
    """This film cannot go on: another try cannot help."""


class Problem(Exception):
    """A counted failure."""


def now():
    return dt.datetime.now(dt.timezone.utc)


def rj(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def wj(p, obj):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def out_var(**kw):
    for k, v in kw.items():
        print(f"{k}={v}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                f.write(f"{k}={v}\n")


def settings():
    d = {"enabled": False, "new_per_day": 3, "waiting_max": 21, "day_minutes": 900, "kit": ""}
    try:
        d.update(json.loads(Path(os.environ.get("PP_SETTINGS") or REPO / "studio.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        print("studio.json cannot be read, so the studio stays off")
        d["enabled"] = False
    d["enabled"] = d["enabled"] is True         # only the word true
    return d


# ------------------------------------------------------------------ state
def wk(s, name):
    return f"work/{s['num']}/{name}"


def ver(s, name, v=None):
    return wk(s, f"v{v or s['v']}/{name}")


def items(st):
    """Every film: the open ones by their state, the closed ones by their row in one small index."""
    rows = {x["num"]: x for x in (st.json(k) for k in st.list("work/") if re.fullmatch(r"work/\d+/state\.json", k))}
    rows.update({x["num"]: x for x in st.json("index.json", [])})           # closed is closed, whatever is left of an old state
    return [rows[n] for n in sorted(rows)]


def save(st, s):
    s["updated"] = now().isoformat()
    st.put_json(wk(s, "state.json"), s)


def load(st, num):
    s = st.json(f"work/{int(num)}/state.json")
    if not s:
        raise Problem("this film is not in the store")
    return s


def log(s, text):
    s["log"] = (s.get("log") or [])[-60:] + [f"{now().isoformat(timespec='seconds')} {text[:400]}"]


def need(st, key):
    v = st.get(key)
    if v is None:
        raise Problem(f"{key.split('/')[-1]} is missing from the store")
    return v


def need_json(st, key):
    return json.loads(need(st, key))


def sha(b):
    return hashlib.sha256(b).hexdigest()


def close(st, s):
    """A film that is queued or dropped: its small files go into an archive of 25 films, one row into the index, and the rest away.
    GitHub allows 1000 files in a release, so files must not pile up. Safe to repeat: reserve does it again if it was cut off."""
    ar, mine = f"old/{(s['num'] - 1) // 25}.tar", wk(s, "")
    with tempfile.TemporaryDirectory() as t:
        old = st.get(ar)
        if old:
            box.unpack(old, t)
        for k in st.list(mine):
            if not k.endswith((".mp4", ".tar", ".wav", ".jpg")):
                p = Path(t) / str(s["num"]) / k[len(mine):]
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(st.get(k))
        st.put(ar, box.pack(t))
    row = {x: s.get(x) for x in ("num", "id", "step", "title", "truth", "object", "created", "ai_minutes", "ai_worth", "ai_calls", "approved", "sung")}
    st.put_json("index.json", [x for x in st.json("index.json", []) if x["num"] != s["num"]] + [row])
    sweep(st, s)


def sweep(st, s):
    for k in sorted(st.list(wk(s, "")), key=lambda k: k.endswith("/state.json")):        # the state last
        try:
            st.delete(k)
        except Exception as e:
            print("could not remove an old work file:", type(e).__name__)


def kit(st, dest) -> Path:
    """The private kit, only if it is exactly the one pinned in studio.json."""
    want = str(settings()["kit"])
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise Problem("studio.json pins no kit")
    data = need(st, f"kit/{want}")
    if sha(data) != want:
        raise Problem("the kit is not the pinned one; refusing to use it")
    box.unpack(data, dest)
    return Path(dest)


def copy_tree(src, dst):
    for p in sorted(Path(src).rglob("*")):
        if p.is_file():
            q = Path(dst) / p.relative_to(src)
            q.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, q)


def lessons(st, k):
    return st.json("lessons.json") or rj(k / "lessons.json")


def learn(st, k, new):
    st.put_json("lessons.json", (lessons(st, k) + new)[-40:])


def history(st, k, but=None):
    """What was already told: the films before the studio, and its own."""
    return rj(k / "history.json") + [{"title": x["title"], "truth": x["truth"], "object": x["object"]}
                                     for x in items(st) if x.get("title") and x["num"] != but]


# ------------------------------------------------------------------ songs
def slot(st, s):
    """The singer this film may have, or "none": about one film in three, and never the same singer twice in a row."""
    before = [x.get("sung") for x in items(st) if x["num"] < s["num"] and x["step"] != "skipped"]
    if any(before[-2:]):
        return "none"
    last = next((x for x in reversed(before) if x), None)
    return next(x for x in C.SINGERS if x != last)


def drop_song(st, s, why):
    """The film goes on without its singer. If its score was already written for the singer, only the score is made again."""
    s.update(song="dropped", sung=None)
    log(s, "the singer was taken out: " + why)
    st.delete(wk(s, "wip/score.json"))
    if s["step"] in ("written", "built"):
        if s["step"] == "built":
            s.update(step="written", v=s["v"] + 1, scene_done=True)
        s["problem"] = "score: this film has no singer any more. Write an instrumental score." + (f" Refused before that: {s['problem'][:600]}" if s.get("problem") else "")
    save(st, s)


def told_story(st, s):
    """The story as the builder and the judges get it: a song only when there is one."""
    story = need_json(st, wk(s, "story.json"))
    if s.get("song") != "ready":
        story.pop("song", None)
    return story


def give_voice(st, s, music):
    """The take beside compose.py."""
    if s.get("song") == "ready":
        (music / "voice").mkdir(parents=True, exist_ok=True)
        for n in ("take.wav", "voice.json"):
            (music / "voice" / n).write_bytes(need(st, wk(s, "song/" + n)))


# ------------------------------------------------------------------ the budget of AI calls and minutes
def budget_left(s, stage):
    """A build leaves what judging it takes: a film that nobody could judge is not worth building."""
    calls, minutes = AI_CALLS - s["ai_calls"], AI_MINUTES - s["ai_minutes"]
    return (calls - STAGE_CALLS["judge"], minutes - LEAST_MINUTES) if stage == "build" else (calls, minutes)


def affords(s, stage):
    calls, minutes = budget_left(s, stage)
    return calls >= min(2, STAGE_CALLS[stage]) and minutes >= LEAST_MINUTES


def can_mend(s, stage="build"):
    return s["fix_rounds"] < FIX_ROUNDS and affords(s, stage)


def charge(st, s, stage):
    """Taken before the job starts; settle() gives back what it did not use."""
    if not affords(s, stage):
        raise Stop(f"the cap of {AI_CALLS} AI calls or {AI_MINUTES} minutes of model time is reached")
    calls, left = budget_left(s, stage)
    c, m = min(STAGE_CALLS[stage], calls), min(STAGE_MINUTES[stage], left)
    s["ai_calls"] += c
    s["ai_minutes"] += m
    s["charged"] = [stage, c, m]
    save(st, s)
    return {"calls": c, "minutes": m}


def settle(s, status, stage):
    """Only a plain answer about this very step gives anything back; with none, the whole charge stands."""
    name, c, m = s.get("charged") or ["", 0, 0]
    s["charged"] = None
    whole = lambda v, top: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= top
    if name == stage and whole(status.get("calls"), c) and whole(status.get("minutes"), m):
        s["ai_calls"] -= c - status["calls"]
        s["ai_minutes"] -= m - status["minutes"]
    v = status.get("usd")
    if name == stage and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1000:
        s["ai_worth"] = round(s.get("ai_worth", 0) + v, 2)     # at API prices; only a measure, nothing is paid


# ------------------------------------------------------------------ what each untrusted job gets
def give(st, s, stage, out, tmp):
    k = kit(st, Path(tmp) / "kit")
    b = Path(tmp) / "bundle"
    b.mkdir()
    if stage == "write":
        topics = rj(k / "topics.json")
        # a second try at the story goes without a song: it may have been the song that nobody could pass
        s["slot"] = slot(st, s) if (k / "song/voices.json").exists() and not s["attempts"].get(f"write@{s['v']}") else "none"
        wj(b / "budget.json", charge(st, s, stage))
        wj(b / "ctx.json", {"past": history(st, k), "lessons": lessons(st, k)[-20:], "problem": s.get("problem") or "", "slot": s["slot"],
                            "topic": topics[(s["num"] - 1) % len(topics)]})
        shutil.copyfile(k / "config.json", b / "config.json")
        for n in ("write.md", "critic.md"):
            shutil.copyfile(k / "prompts" / n, b / n)
    elif stage == "sing":
        song, own = need_json(st, wk(s, "story.json"))["song"], rj(k / "song/voices.json")[need_json(st, wk(s, "story.json"))["song"]["voice"]]
        parts = lambda name: [x["words"] for x in song["lines"] if x["part"] == name]
        wj(b / "job.json", {"singer": song["voice"], "bpm": song["bpm"], "key": song["key"], "duration": own["duration"], "lines": [x["words"] for x in song["lines"]], "verse": len(parts("verse")), "split": own["split"], "like": own["like"],
                            "caption": own["caption"].replace("{bpm}", f"{song['bpm']:g}"), "lyrics": ["[verse]", *parts("verse"), "", "[chorus]", *parts("chorus"), "", "[outro]"],
                            "takes": [{"name": f"t{i + 1}", "seed": own["seed"] + i} for i in range(4 * SINGERS)]})
        shutil.copyfile(k / "song" / f"{song['voice']}.wav", b / "reference.wav")
        (b / "songs.json").write_bytes(st.get("songs.json") or (k / "song/songs.json").read_bytes())
    elif stage == "build":
        wj(b / "budget.json", charge(st, s, stage))
        engine(k, b)
        give_voice(st, s, b / "music")
        (b / "music/catalogue.json").write_bytes(st.get("catalogue.json") or (k / "music/catalogue.json").read_bytes())
        copy_tree(k / "draw/videos", b / "draw/videos")             # the approved films, as examples
        for n in ("scene.md", "score.md"):
            shutil.copyfile(k / "prompts" / n, b / n)
        wj(b / "story.json", told_story(st, s))
        (b / "id").write_text(s["id"], encoding="utf-8")
        text = []
        if s.get("notes"):
            text.append("# Fix these first (from the review of your last version)\n" + "\n".join("- " + x for x in s["notes"]))
        if s.get("problem"):
            text.append("# Your last version was not accepted by the checks\n- " + s["problem"])
        for n in (*FILM, "score.json"):
            old = st.get(wk(s, "wip/" + n))
            if old:
                p = b / "draw/videos/film" / n if n in FILM else b / "music/videos" / f"{s['id']}.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(old)
        if (b / "draw/videos/film").exists():
            text.append("# Your earlier work\nThe files in draw/videos/film are your own last version. Continue from them.")
        if s.get("scene_done"):
            (b / "scene_done").write_text("1", encoding="utf-8")
        (b / "notes.md").write_text("\n\n".join(text), encoding="utf-8")
        wj(b / "lessons.json", lessons(st, k)[-20:])
    elif stage == "render":
        n = s["renders"].get(str(s["v"]), 0) + 1
        if n > RENDERS:
            raise Stop(f"the cap of {RENDERS} render runs is reached")
        s["renders"][str(s["v"])] = n
        save(st, s)
        for part in ("film", "music"):                  # apart: the scene code and the score never share a folder
            engine(k, b / part, part)
            wj(b / part / "story.json", told_story(st, s))
            (b / part / "id").write_text(s["id"], encoding="utf-8")
            (b / part / "timing.json").write_bytes(need(st, ver(s, "timing.json")))
        (b / "music/music/catalogue.json").write_bytes(st.get("catalogue.json") or (k / "music/catalogue.json").read_bytes())
        give_voice(st, s, b / "music/music")
        (b / "music/music/videos").mkdir(exist_ok=True)
        (b / "music/music/videos" / f"{s['id']}.json").write_bytes(need(st, ver(s, "score.json")))
        for n in FILM:
            d = st.get(ver(s, n))
            if d:
                (b / "film/draw/videos/film").mkdir(parents=True, exist_ok=True)
                (b / "film/draw/videos/film" / n).write_bytes(d)
    elif stage == "judge":
        wj(b / "budget.json", charge(st, s, stage))
        box.unpack(need(st, ver(s, "look.tar")), b / "look")
        story, tech = told_story(st, s), need_json(st, ver(s, "technical.json"))
        areas = [{"area": c["id"], "name": c["name"], "anchors": c["anchors"]} for c in rj(k / "team/rubric.json")["criteria"]]     # never the weights
        wj(b / "ctx.json", {"subject": subject(st, s), "story": story, "areas": areas,
                            "sung": tech.get("sung", []), **{x: tech[x] for x in ("duration", "sound", "jumps", "events", "warnings")}})
        for n in ("panel.md", "craft.md"):
            shutil.copyfile(k / "prompts" / n, b / n)
    box.send(b, out, stage)


def engine(k, b, part=""):
    """The kit's own programs, without the example films."""
    b.mkdir(parents=True, exist_ok=True)
    if part != "music":
        for p in sorted((k / "draw").iterdir()):
            if p.name != "videos":
                copy_tree(p, b / "draw" / p.name) if p.is_dir() else ((b / "draw").mkdir(exist_ok=True), shutil.copyfile(p, b / "draw" / p.name))
    if part != "film":
        copy_tree(k / "music", b / "music")


def subject(st, s):
    """What a verdict is about: the film, the story and the post's words, as they are now."""
    return {"film": sha(need(st, ver(s, "final.mp4"))), "story": sha(need(st, wk(s, "story.json")))}


# ------------------------------------------------------------------ reserve
def queued_ahead(st):
    """Films that wait in the poster's queue, ready or on hold. None in a local test."""
    if not isinstance(st, S.ReleaseStore):
        return 0
    return sum(1 for r in st._pages(f"repos/{st.repo}/releases") if r["tag_name"].startswith("q-") and r.get("draft") and r.get("name") != "used")


def cmd_reserve(a):
    cfg = settings()
    if not (cfg["enabled"] or os.environ.get("PP_FORCE") == "1"):
        out_var(stage="none")
        return 0
    if os.environ.get("PP_FORCE") != "1" and cfg.get("not_before") and now() < dt.datetime.fromisoformat(cfg["not_before"]):
        out_var(stage="none")                   # the timer waits until then; a start by hand does not
        print("the timer starts later")
        return 0
    box.box_key()                               # before anything is charged
    st, t = S.open_store(), now()
    all_ = items(st)
    closed = {x["num"] for x in st.json("index.json", [])}
    for x in all_:                              # closings that were cut off
        if x["num"] in closed and st.list(wk(x, "")):
            sweep(st, x)
        elif x["step"] in ("queued", "skipped") and x["num"] not in closed:
            close(st, x)
    waiting = [s for s in all_ if s["step"] in NEXT]
    open_ = sorted((s for s in waiting if not s.get("wait_until") or dt.datetime.fromisoformat(s["wait_until"]) <= t),
                   key=lambda s: (-list(NEXT).index(s["step"]), s["num"]))          # what is nearly done first
    if open_:
        s = open_[0]
    else:
        day = lambda x: t - dt.datetime.fromisoformat(x["created"]) < dt.timedelta(hours=24)
        why = ("work is open but waits for its pause to end" if waiting else
               "the number of new films for 24 hours is reached" if sum(map(day, all_)) >= int(cfg["new_per_day"]) else
               "the model time for 24 hours is used" if sum(x["ai_minutes"] for x in all_ if day(x)) >= int(cfg["day_minutes"]) else
               "enough films wait" if queued_ahead(st) >= int(cfg["waiting_max"]) else "")
        if why:
            out_var(stage="none")
            print(why)
            return 0
        n = 1 + max([x["num"] for x in all_] + [st.json("counter.json", {"last": 0})["last"]])
        st.put_json("counter.json", {"last": n})
        s = {"num": n, "id": f"n{n:04d}", "step": "reserved", "attempts": {}, "pauses": {}, "ai_calls": 0, "ai_minutes": 0,
             "renders": {}, "v": 1, "fix_rounds": 0, "created": t.isoformat(), "log": []}
        save(st, s)
    stage, alert = NEXT[s["step"]], ""
    age = (t - dt.datetime.fromisoformat(s["created"])).total_seconds() / 3600
    if age > STALL_HOURS and not s.get("stall_told"):
        s["stall_told"] = True
        save(st, s)
        alert = f"{s['id']} has been open for {age:.0f} h and is at {stage}"
    out_var(stage=stage, num=s["num"], alert=alert)
    if stage == "write":
        return hand_out(a, st, s, "write")
    return 0


def hand_out(a, st, s, stage):
    try:
        with tempfile.TemporaryDirectory() as tmp:
            give(st, s, stage, a.out, tmp)
        return 0
    except Exception as e:
        return stopped(st, s, stage, e)


def stopped(st, s, stage, e):
    """Leave the reason in the private store for the fail job, and end this job as failed."""
    st.put_json(wk(s, "last_error.json"), {"stage": stage, "result": "blocked" if isinstance(e, Stop) else "failed",
                                           "reason": f"{type(e).__name__}: {e}"[:1500], "run": os.environ.get("GITHUB_RUN_ID", "")})
    print(f"::error::{stage} stopped ({type(e).__name__}); the reason is in the private store")
    return 1


def trusted(stage):
    """Run a trusted job's work: any error is recorded privately and never printed."""
    def wrap(fn):
        def run(a):
            st = S.open_store()
            s = load(st, a.num)
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    return fn(a, st, s, Path(tmp)) or 0
            except Exception as e:
                return stopped(st, s, stage, e)
        return run
    return wrap


def took(a, stage, dest, names, **limits):
    """Open what a job gave back: only the named files are kept."""
    got = box.take_back(Path(a.box) / f"out-{stage}", dest, stage, allow=lambda n: n in names or n == "status.json", skip_unknown=True, **limits)
    status = C.json_file(Path(dest) / "status.json", 1 << 16) if "status.json" in got else {}
    return got, status if isinstance(status, dict) else {}


def step_is(s, *want):
    if s["step"] not in want:
        raise Problem(f"unexpected step {s['step']}")


# ------------------------------------------------------------------ the AI jobs
EXTRA = {}              # what else an AI job wants its status to say


def ai_job(stage):
    """Run an AI job's work and always leave a status for the trusted side."""
    def wrap(fn):
        def run(a):
            EXTRA.clear()
            work = Path(a.work)
            res = Path(a.result) if a.result else work / "result"
            res.mkdir(parents=True, exist_ok=True)
            result, why, rc = "ok", "", 0
            try:
                agent.reset(**rj(work / "budget.json"))
                fn(a, work, res)
            except agent.Paused as e:
                result, why, rc = "paused", str(e), 75
            except (agent.Failed, C.Bad) as e:
                result, why, rc = "failed", str(e), 1
            except Exception as e:
                result, why, rc = "failed", f"{type(e).__name__}: {e}", 1
            wj(res / "status.json", {"stage": stage, "result": result, "reason": why[:1500], "calls": agent.CALLS["n"],
                                     "minutes": -int(-agent.CALLS["seconds"] // 60), "usd": round(agent.CALLS["usd"], 2), **EXTRA})
            print(f"{stage}: {result}")
            return rc
        return run
    return wrap


def bullets(rows):
    return "\n".join("- " + x for x in rows)


import creative_guidance

STORY_CHOICE = """\n\nPer-video creative selection v1. Optional treatments [For a misconception, show a counterexample then explain why. For a mystery, plant a visible clue then revisit its meaning. For scale, establish a familiar landmark then match framing across the change. For atmosphere, follow a quiet action then hold for its effect. When motion helps a spoken reveal, land the camera reveal on the key word then hold for clarity. When an object carries the story, show it clearly on the decisive beat then check that hands and captions leave the detail visible. When the outcome raises a useful question, show the verified result first then explain only supported causes without delaying warnings.] Keep all format, safety and approval rules. Story check v2. Where useful, show who cares and why, invite a fair guess, then answer it with evidence, a choice or a consequence. Let the answer cause the next question or stop. In longer work give each chapter a result that advances or complicates the central question and room to absorb it. Check that available material earns the runtime. Keep warnings and direct fixes immediate. Respect locked work and the required output. Within the required format and channel rules, compare two ways to tell this
specific story before drafting. Choose for the audience's starting knowledge, purpose, available evidence,
runtime and payoff. Prefer comparable audience results when supplied. For example, compare a familiar habit
with a hidden cost against a clue whose meaning changes. Match the chosen approach to a permitted hook frame.
Keep it legible with the sound off. Combine the strongest compatible opening, cause and effect, pacing, visual
action, sound and ending. Show the promise immediately, renew attention with meaningful new information and
deliver the payoff when earned. Reject invented stakes, copied staging and filler. Check the choice against
this material and fix weak beats. Keep the comparison internal and return only the required output."""

SCENE_CHOICE = """\n\nPer-video creative selection v1. Optional treatments [For a misconception, show a counterexample then explain why. For a mystery, plant a visible clue then revisit its meaning. For scale, establish a familiar landmark then match framing across the change. For atmosphere, follow a quiet action then hold for its effect. When motion helps a spoken reveal, land the camera reveal on the key word then hold for clarity. When an object carries the story, show it clearly on the decisive beat then check that hands and captions leave the detail visible. When the outcome raises a useful question, show the verified result first then explain only supported causes without delaying warnings.] Keep all format, safety and approval rules. Story check v2. Where useful, show who cares and why, invite a fair guess, then answer it with evidence, a choice or a consequence. Let the answer cause the next question or stop. In longer work give each chapter a result that advances or complicates the central question and room to absorb it. Check that available material earns the runtime. Keep warnings and direct fixes immediate. Respect locked work and the required output. Preserve the locked script, timing, look and required output. Compare two
original ways to stage the key change, such as a continuous action and an evidence cut. Use the clearest
option for this audience and the available assets. Show cause before reaction, let the eye find the clue, and
time movement and sound to the payoff. Apply relevant prior results if supplied. Keep the comparison internal."""


@ai_job("write")
def cmd_write(a, work, res):
    ctx, cfg = rj(work / "ctx.json"), rj(work / "config.json")
    md = lambda n: (work / n).read_text(encoding="utf-8")
    base = (md("write.md") + creative_guidance.refresh(STORY_CHOICE, offline=__name__ != "__main__") + "\n\n## Start from this idea\n" + ctx["topic"] + "\nKeep its truth; the scene may become your own. If that truth "
            "is already told below, find a new one close to it.\n\n## Lessons from earlier films\n" + bullets(ctx["lessons"]) +
            "\n\n## Already told (never repeat a truth, an object or a title)\n" + bullets(f"{x['title']}: {x['truth']} Object: {x['object']}" for x in ctx["past"]) +
            "\n\n## The song\n" + (f"A singer is free for this film: {ctx['slot']}. Use the song only if this story suits one (see `song` above); otherwise voice none."
                                 if ctx["slot"] != "none" else "No singer for this film: voice none, key none, bpm 0, no lines.") +
            (f"\n\n## Why the last try was refused\n{ctx['problem']}" if ctx["problem"] else ""))
    note, story, critics = "", None, 0
    for n in range(WRITE_ROUNDS):
        story = agent.run("write", base + (f"\n\n## Fix this draft\nProblems:\n{note}\n\nDraft:\n{json.dumps(story, ensure_ascii=False)}" if note else ""),
                          C.STORY, timeout=1500)
        for x in story["song"]["lines"]:
            x["words"] = x["words"].replace("\u2019", "'").strip()
        errs = C.story_errors(story, cfg, ctx["past"], ctx["slot"])
        if errs and n == WRITE_ROUNDS - 1:      # a good story is never lost for its song
            plain = {**story, "song": C.NO_SONG}
            if not C.story_errors(plain, cfg, ctx["past"], ctx["slot"]):
                story, errs = plain, []
        if errs:
            note = bullets(errs)
            continue
        critics += 1
        last = critics >= CRITIC_ROUNDS or n == WRITE_ROUNDS - 1
        said = agent.run("critic", md("critic.md") + "\n\nThe story:\n" + json.dumps(story, ensure_ascii=False), C.CRITIC, timeout=1200)
        good = said["safe"] and said["honest"]
        # from the second critic on, wishes no longer hold a story; one that is unsafe or untrue is mended while drafts are left
        if good and (not said["must_change"] or last):
            wj(res / "story.json", story)
            wj(res / "critic.json", said)
            return
        note = bullets(said["must_change"] + [f"it can be read as: {x}" for x in said["could_be_read_as"]] + ([] if good else ["the critic calls it unsafe or untrue: " + said["why"]]))
    raise agent.Failed("no story passed: " + note[:1200])


def cage(mode, work, *cmd, seconds):
    """A program inside the walls, without any login. Returns (exit code, output)."""
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG", "PP_BOX_USER", "pythonLocation") if k in os.environ}
    env["PP_BOX_SECONDS"] = str(seconds)
    pre = json.loads(os.environ.get("PP_SANDBOX_RUN", "[]")) or ["bash", str(HERE / "sandbox.sh"), mode, str(work)]
    try:
        r = subprocess.run([*pre, *cmd], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=seconds + 60)
    except subprocess.TimeoutExpired:
        return 124, "out of time"
    return r.returncode, r.stdout + r.stderr


def wrong(out):
    lines = [x for x in out.splitlines() if re.search(r"FAIL|rror|STOPPED|refused", x)]
    return " | ".join(lines or [out[-600:]])[:1200]


@ai_job("build")
def cmd_build(a, work, res):
    """Two calls: the pictures first, then the music for the times the pictures ended up with. Work that already passes is kept."""
    iid = (work / "id").read_text(encoding="utf-8").strip()
    notes = (work / "notes.md").read_text(encoding="utf-8")
    # what the checks below can see decides by itself; anything else that was refused needs new work
    said = notes.partition("not accepted by the checks\n- ")[2]
    fix = "# Fix these first" in notes or bool(said and not re.match(r"(film-check|score-check|scene|score|the build job)\b", said))
    fix_scene = fix and not (work / "scene_done").exists()      # it was mended before the last run stopped
    tail = "\n\n## Lessons from earlier films\n" + bullets(rj(work / "lessons.json")) + ("\n\n" + notes if notes else "")
    pre = json.loads(os.environ.get("PP_SANDBOX_AI", "[]")) or ["bash", str(HERE / "sandbox.sh"), "ai", str(work)]
    halt = () if os.environ.get("PP_SANDBOX_AI") else ["bash", str(HERE / "sandbox.sh"), "stop"]
    film, score = work / "draw/videos/film", work / "music/videos" / f"{iid}.json"
    # read before the folder is lent: afterwards these names may be links to anything
    briefs = {n: (work / f"{n}.md").read_text(encoding="utf-8").replace("{id}", iid) + tail for n in ("scene", "score")}
    briefs["scene"] += creative_guidance.refresh(SCENE_CHOICE, offline=__name__ != "__main__")

    def ask(name, minutes):
        try:
            agent.build(name, briefs[name], HERE, prefix=pre, turns=500, timeout=minutes * 60,
                        sock=json.loads(os.environ.get("PP_SOCK", '"/box/proxy/sock"')), halt=halt)
        except agent.Failed as e:               # out of time or turns: what it left may still be good, and the check says so
            if not re.search(r": (timed out after|used all its turns)", str(e)):
                raise

    def keep():
        for p, name in [(film / n, n) for n in FILM] + [(score, "score.json")]:
            b = box.plain(work, p)              # never through a link, on any part of the way
            if b is not None and len(b) < 1 << 20:
                (res / name).write_bytes(b)

    def passes(tool):
        rc, out = cage("run", work, tool, seconds=600)
        return "" if rc == 0 else f"{tool} does not pass: {wrong(out)}"
    try:
        if fix_scene or not (film / "scene.js").is_file() or passes("film-check"):
            ask("scene", 200)
            bad = passes("film-check")
            if bad:
                raise agent.Failed(bad)
        EXTRA["scene_done"] = True
        # new pictures move the sounds, so an old score is checked against the new times before it is kept
        if fix or not score.is_file() or passes("score-check"):
            ask("score", 75)
            bad = passes("score-check")
            if bad:
                raise agent.Failed(bad)
    finally:
        keep()


@ai_job("judge")
def cmd_judge(a, work, res):
    ctx, look = rj(work / "ctx.json"), work / "look"
    idx, story = rj(look / "index.json"), ctx["story"]
    md = lambda n: (work / n).read_text(encoding="utf-8")
    key = lambda part: "\n".join(f"- image {i + 1}, tiles in reading order, seconds: {', '.join(f'{t:g}' for t in x['at'])}" for i, x in enumerate(part))
    post = json.dumps({"title": story["title"], "caption": story["caption"], "seconds": ctx["duration"]}, ensure_ascii=False)
    voice = ("there is no voice" if not ctx["sung"] else "there is no narrator; a singer is part of the music and sings these words, as [words, first second, last second]: " +
             json.dumps(ctx["sung"], ensure_ascii=False) + ". Judge them like words on screen: true, safe, promising nothing, and right for this story at that second")
    panel = agent.run("panel", md("panel.md") + "\n\nAreas and what 1, 3 and 5 mean:\n" + json.dumps(ctx["areas"], ensure_ascii=False) +
                      "\n\nPicture sheets:\n" + key(idx["whole"]) + "\n\nThe post:\n" + post + f"\n\nThe sound, measured ({voice}):\n" + json.dumps(ctx["sound"]),
                      C.panel_schema([x["area"] for x in ctx["areas"]]), images=[look / x["file"] for x in idx["whole"]], timeout=1800)
    wj(res / "panel.json", panel)
    issues = [{"id": f"T{i + 1}", "issue": x} for i, x in enumerate(panel["trust_issues"])]
    every = idx["whole"] + idx["close"] + idx["extra"]
    craft = agent.run("craft", md("craft.md") + f"\n\nThe first {len(idx['whole'])} sheets are the whole film. The next {len(idx['close'])} show each cut (last and first frame) and each contact (before, at, after). "
                      "The last ones are single frames from anywhere; something that shows for a moment only and does not belong is a fault.\n" +
                      key(every) + "\n\nThe post:\n" + post + "\n\nThe planned story:\n" + json.dumps({x: story[x] for x in ("truth", "people", "shots", "peak", "last_line", "hashtags")}, ensure_ascii=False) +
                      f"\n\nThe voice: {voice}." + "\n\nMeasured sound and the contacts it must meet, as [second, strength from 0 to 1]:\n" + json.dumps([ctx["sound"], ctx["events"]]) + "\n\nJoints that move suddenly, from a program (some are meant):\n" + json.dumps(ctx["jumps"]) +
                      "\n\nWarnings from the file checks:\n" + json.dumps(ctx["warnings"]) + "\n\nRaised issues to answer, each by its id:\n" + json.dumps(issues, ensure_ascii=False),
                      C.CRAFT, images=[look / x["file"] for x in every], timeout=2400)
    wj(res / "craft.json", craft)               # before the check below: a fault in it counts even if the review is not complete
    bad = C.craft_answers(craft, [x["id"] for x in issues])
    if bad:
        raise agent.Failed("the craft review is not complete: " + bad)
    wj(res / "subject.json", ctx["subject"])


# ------------------------------------------------------------------ plan and accept
def trusted_story(st, s, k, story):
    """The rules of the studio and of the poster, on the trusted side."""
    story = {"song": C.NO_SONG, **story}        # films written before there were songs
    old = s["step"] != "reserved" and "hook" not in story      # a story accepted before hooks were asked for
    agent.check(story, {**C.STORY, "required": [x for x in C.STORY["required"] if x != "hook"]} if old else C.STORY)
    sys.path.insert(0, str(REPO))
    from harbor import gates
    cfg = rj(k / "config.json")
    return C.story_errors(story, cfg, history(st, k, s["num"]), s.get("slot", "none")) + gates.text_problems(C.meta(story), cfg["banned"])


@trusted("plan")
def cmd_plan(a, st, s, tmp):
    if s["step"] == "reserved":
        _, status = took(a, "write", tmp / "got", ("story.json", "critic.json"))
        settle(s, status, "write")
        save(st, s)
        if status.get("result") != "ok":
            raise Problem("the writer gave no story")
        story = C.json_file(tmp / "got/story.json")
        errs = trusted_story(st, s, kit(st, tmp / "k"), story)
        if errs:
            raise Problem("the story does not pass the trusted checks: " + "; ".join(errs))
        st.put_json(wk(s, "story.json"), story)
        s.update(step="written", title=story["title"], truth=story["truth"], object=story["object"], problem=None)
        voice = story["song"]["voice"]
        if voice != "none":
            s.update(song="wanted", sung=voice, song_tries=0)
        log(s, "story accepted" + (f", with a song for {voice}" if voice != "none" else ""))
        save(st, s)
    step_is(s, "written")
    if s.get("song") == "wanted":
        s["song_tries"] += 1
        if s["song_tries"] > SING_TRIES:
            drop_song(st, s, "its runs stopped before a take was kept")
        else:
            save(st, s)
            try:
                with tempfile.TemporaryDirectory() as t:
                    give(st, s, "sing", a.out, t)
                out_var(sing="yes")
                return
            except Exception as e:
                drop_song(st, s, f"its work could not be prepared ({type(e).__name__}: {str(e)[:200]})")
    (tmp / "g").mkdir()
    give(st, s, "build", a.out, tmp / "g")


@trusted("voice")
def cmd_voice(a, st, s, tmp):
    """Keep the take if it passes; without one, the film goes on as an instrumental."""
    step_is(s, "written")
    if s.get("song") == "wanted":
        best, why = None, []
        for n in range(1, SINGERS + 1):             # each machine by itself: a lost or a bad one never costs the other's take
            got = tmp / f"got{n}"
            try:
                names, _ = took(a, f"sing{n}", got, ("voice.json", "take.wav", "log.txt"), max_bytes=80 << 20)
                if "log.txt" in names:
                    st.put(wk(s, f"song/log{n}.txt"), (got / "log.txt").read_bytes()[-200_000:])
                if not {"voice.json", "take.wav"} <= set(names):
                    raise Problem("no take passed its checks")
                wav = (got / "take.wav").read_bytes()
                voice, tune = C.take(C.json_file(got / "voice.json"), C.wav_seconds(wav), need_json(st, wk(s, "story.json"))["song"])
                if best is None or len(voice["lines"]) > len(best[1]["lines"]):
                    best = wav, voice, tune
            except (Problem, C.Bad, box.BadBox, OSError, ValueError, KeyError, TypeError) as e:
                why.append(f"machine {n}: {str(e)[:200]}")
        if best:
            wav, voice, tune = best
            st.put(wk(s, "song/take.wav"), wav)
            st.put_json(wk(s, "song/voice.json"), voice)
            st.put_json(wk(s, "song/tune.json"), tune)
            s["song"] = "ready"
            log(s, "; ".join([f"a take with {len(voice['lines'])} good lines was kept", *why]))
            save(st, s)
        else:
            drop_song(st, s, "; ".join(why))
    (tmp / "g").mkdir()
    give(st, s, "build", a.out, tmp / "g")


def keep_wip(st, s, got):
    for n in (*FILM, "score.json"):
        if (Path(got) / n).is_file():
            st.put(wk(s, "wip/" + n), (Path(got) / n).read_bytes())


@trusted("accept")
def cmd_accept(a, st, s, tmp):
    if s["step"] == "written":
        got = tmp / "got"
        _, status = took(a, "build", got, (*FILM, "score.json"))
        settle(s, status, "build")
        save(st, s)
        keep_wip(st, s, got)
        if status.get("result") != "ok":
            raise Problem("the builder did not finish: " + str(status.get("reason", ""))[:900])
        files = C.film_files(got, need_json(st, wk(s, "story.json")))
        score = C.score(C.json_file(got / "score.json"), json.loads(files["timing.json"]), s["id"])
        if s.get("song") == "ready":
            C.sung_lines(score, need_json(st, wk(s, "song/voice.json")))
        elif "voice" in score:
            raise C.Bad("score.json: this film has no singer")
        for n, b in files.items():
            st.put(ver(s, n), b)
        st.put_json(ver(s, "score.json"), score)
        s.update(step="built", problem=None, notes=None, scene_done=None)
        log(s, f"version {s['v']} accepted")
        save(st, s)
    step_is(s, "built")
    (tmp / "g").mkdir()
    give(st, s, "render", a.out, tmp / "g")


# ------------------------------------------------------------------ finish: join, measure, make the review pictures
def tool(args, timeout=1200, **kw):
    """A program that reads media or scores. It gets no key: they stay out of its environment, and lock_memory() keeps ours shut."""
    kw.setdefault("env", {x: v for x, v in os.environ.items() if x.upper() in ("PATH", "HOME", "LANG", "TEMP", "TMP", "TMPDIR", "SYSTEMROOT", "USERPROFILE", "LD_LIBRARY_PATH")})
    r = subprocess.run([str(x) for x in args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, **kw)
    return r.returncode, (r.stdout or ""), (r.stderr or "")


def must(args, what, **kw):
    rc, out, err = tool(args, **kw)
    if rc:
        raise Problem(f"{what} failed (exit code {rc}): {(err or out)[-900:]}")
    return out


def grid(mp4, frames, dest, cols=6, rows=3, width=360):
    """Sheets of these frames (numbers, in order). Returns [{"file", "at"}]."""
    frames, out = sorted(set(frames)), []
    for i in range(0, len(frames), cols * rows):
        part = frames[i:i + cols * rows]
        f = Path(dest) / f"{Path(dest).name}-{i // (cols * rows):02d}.jpg"
        f.parent.mkdir(parents=True, exist_ok=True)
        pick = "+".join(f"eq(n\\,{n})" for n in part)
        must(["ffmpeg", "-v", "error", "-y", "-i", mp4, "-vf", f"select='{pick}',scale={width}:-2,tile={cols}x{-(-len(part) // cols)}:padding=6:color=gray",
              "-fps_mode", "passthrough", "-frames:v", "1", "-q:v", "3", f], "a review sheet")
        out.append({"file": f"{Path(dest).name}/{f.name}", "at": [round(n / C.FPS, 2) for n in part]})
    return out


def surprise(mp4, end, seen, cuts, chance=24, most=12):
    """Frame numbers: some at random, and the ones that differ most from the frame before (cuts are known, so they do not count)."""
    w, h = 36, 64
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-vf", f"scale={w}:{h}:flags=area,format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
                       capture_output=True, timeout=900, env={x: v for x, v in os.environ.items() if x.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP")})
    b, n = r.stdout, w * h
    if r.returncode or len(b) != n * end:
        raise Problem("the film could not be read frame by frame")
    # the largest change in any of 16 bands, so a small mark counts as much as a large slow move
    size = n // 16
    change = []
    for i in range(1, end):
        x, y = b[(i - 1) * n:i * n], b[i * n:(i + 1) * n]
        if x != y:
            d = [abs(p - q) for p, q in zip(x, y)]
            change.append((max(sum(d[j:j + size]) for j in range(0, n, size)), i))
    got = []
    for _, i in sorted(change, reverse=True):
        if len(got) >= 2 * most:
            break
        if all(abs(i - c) > 1 for c in cuts) and i not in got:
            got += [x for x in (i - 1, i) if x not in got]         # both sides: what came, and what went
    rest = sorted(set(range(end)) - seen - set(got))
    return got + secrets.SystemRandom().sample(rest, min(chance, len(rest)))


@trusted("finish")
def cmd_finish(a, st, s, tmp):
    if s["step"] == "built":
        got = tmp / "got"
        names, _ = took(a, "render", got, ("film.mp4", "mix.wav", "findings.txt", "words.json", "jumps.txt", "catalogue.json", "report.json", "log.txt"))
        if "log.txt" in names:                      # never in the public log
            st.put(ver(s, "log.txt"), (got / "log.txt").read_bytes()[-200_000:])
        for n in ("film.mp4", "mix.wav", "findings.txt", "words.json", "jumps.txt", "catalogue.json", "report.json"):
            if n not in names:
                raise Problem(f"the render gave no {n}")
        k = kit(st, tmp / "k")
        story, t = need_json(st, wk(s, "story.json")), need_json(st, ver(s, "timing.json"))
        read = lambda n: (got / n).read_text(encoding="utf-8", errors="replace")[:200_000]
        bad = C.movement(read("findings.txt")) + C.screen_words(C.json_file(got / "words.json"), story)
        if bad:
            raise Problem("the film breaks its rules: " + "; ".join(bad))
        final, cover, look = tmp / "final.mp4", tmp / "cover.jpg", tmp / "look"
        must(["ffmpeg", "-v", "error", "-y", "-protocol_whitelist", "file", "-f", "mov", "-i", got / "film.mp4",
              "-protocol_whitelist", "file", "-f", "wav", "-i", got / "mix.wav", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
              "-b:a", "256k", "-ar", "48000", "-ac", "2", "-map_metadata", "-1", "-movflags", "+faststart", final], "joining picture and sound")
        for q in (3, 5, 8):
            must(["ffmpeg", "-v", "error", "-y", "-ss", f"{t['cover']:.3f}", "-i", final, "-frames:v", "1", "-q:v", str(q), cover], "the cover")
            if cover.stat().st_size < 1_900_000:
                break
        sys.path.insert(0, str(REPO))
        from harbor import gates
        bad = gates.file_problems(final, cover)
        info = json.loads(must(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,nb_frames,duration", "-of", "json", final], "reading the film"))["streams"]
        frames = [int(x["nb_frames"]) for x in info if x["codec_type"] == "video"]
        end = round(t["duration"] * C.FPS)
        if frames != [end] or any(abs(float(x["duration"]) - t["duration"]) > .1 for x in info):
            bad.append("the picture or the sound has the wrong length")
        rc, out, _ = tool([sys.executable, "-I", k / "tools/virality_gates.py", final, "--format", "short", "--json"])
        g = json.loads(out)
        bad += g["errors"]
        rc, out, _ = tool([sys.executable, "-I", k / "tools/visual_qc.py", final, "--size", "1080x1920", "--fps", "60", "--pix-th", "0.04", "--outdir", tmp / "qc", "--json"])
        q = json.loads(out)
        bad += q.get("errors", []) if isinstance(q.get("errors"), list) else (["the picture check failed"] if rc else [])
        if bad:
            raise Problem("the finished file does not pass: " + "; ".join(map(str, bad))[:1200])
        # every shot at least twice, then both sides of each cut and the moments round each clear contact
        f = lambda x: max(0, min(end - 1, round(x * C.FPS)))
        cuts = [x["t"] for x in t["shots"]] + [t["duration"]]
        whole = [f(i * .5) for i in range(int(t["duration"] * 2) + 1)] + [f(p + (q_ - p) * w) for p, q_ in zip(cuts, cuts[1:]) for w in (.25, .75)]
        seen = {*whole, f(t["cover"])}
        whole = [*whole, f(t["cover"])]
        # frames nobody could foresee, and those where the picture changes most, so nothing can hide between the fixed ones
        extra = surprise(final, end, seen, [f(c) for c in cuts])
        close = [n for c in cuts[1:-1] for n in (f(c) - 1, f(c))] + [f(x["t"] + d) for x in t["events"] if x["level"] >= .3 for d in (-.12, 0, .12)]
        wj(look / "index.json", {"whole": grid(final, whole, look / "whole"), "close": grid(final, close, look / "close"), "extra": grid(final, extra, look / "extra")})
        rep = C.json_file(got / "report.json")
        sung = C.sung_report(rep, need_json(st, wk(s, "song/voice.json")), t["duration"]) if s.get("song") == "ready" else []
        known = set(re.findall(r"[a-z][a-z0-9_]{1,30}", " ".join(p.read_text(encoding="utf-8", errors="replace") for p in (k / "music").rglob("*") if p.suffix in (".py", ".md"))))
        film = final.read_bytes()
        st.put(ver(s, "final.mp4"), film)
        st.put(ver(s, "cover.jpg"), cover.read_bytes())
        st.put(ver(s, "look.tar"), box.pack(look))
        st.put_json(ver(s, "gates.json"), g)
        st.put_json(ver(s, "technical.json"), {
            "sha256": sha(film), "duration": t["duration"], "jumps": C.jumps(read("jumps.txt")), "events": [[x["t"], x["level"]] for x in t["events"]],
            "warnings": [str(x) for x in g["warnings"]][:20],
            "sound": {**{x: g.get(x) for x in ("lufs_hook_3s", "lufs_whole", "sound_start")}, "turn": t["turn"], **C.sound_report(rep, known)}, "sung": sung})
        st.put_json(ver(s, "tune.json"), C.tune(C.json_file(got / "catalogue.json", 8 << 20), s["id"]))
        s["step"] = "filmed"
        log(s, f"version {s['v']} finished")
        save(st, s)
    step_is(s, "filmed")
    (tmp / "g").mkdir()
    give(st, s, "judge", a.out, tmp / "g")


# ------------------------------------------------------------------ decide (no AI)
def back_to_build(st, s, notes):
    if s["fix_rounds"] >= FIX_ROUNDS:
        raise Stop("still wrong after the last fix round: " + "; ".join(notes)[:1000])
    if not can_mend(s):
        raise Stop("wrong, and the cap of AI calls or minutes leaves no room to fix it: " + "; ".join(notes)[:900])
    s.update(step="written", v=s["v"] + 1, fix_rounds=s["fix_rounds"] + 1, notes=[x[:900] for x in notes][:20], problem=None, scene_done=None)
    log(s, "sent back to the builder")
    save(st, s)
    if s.get("song") == "ready" and not s.get("best") and budget_left(s, "build")[0] < STAGE_CALLS["build"] + 2:
        drop_song(st, s, "too few AI calls are left to write another score if the singer were refused")


def craft_score(craft):
    return round(sum(craft["scores"][x] for x in C.CRAFT_AREAS) / len(C.CRAFT_AREAS), 2)


def take_verdict(a, st, s, k, got):
    """The judges' whole answer, checked and kept."""
    areas, about = [c["id"] for c in rj(k / "team/rubric.json")["criteria"]], subject(st, s)
    _, status = took(a, "judge", got, ("panel.json", "craft.json", "subject.json"))
    settle(s, status, "judge")
    save(st, s)
    if status.get("result") != "ok":
        raise Problem("the judges gave no verdict")
    panel, craft = agent.check(C.json_file(got / "panel.json"), C.panel_schema(areas)), agent.check(C.json_file(got / "craft.json"), C.CRAFT)
    bad = C.craft_answers(craft, [f"T{i + 1}" for i in range(len(panel["trust_issues"]))])
    if bad:
        raise Problem("the craft review is not complete: " + bad)
    if C.json_file(got / "subject.json", 1 << 16) != about:
        raise Problem("the verdict is about another film or story")
    st.put_json(ver(s, "verdict.json"), {"panel": panel, "craft": craft, "about": about})
    s["step"] = "judged"
    save(st, s)
    learn(st, k, [f"{x} ({s['id']})" for x in panel["lessons"]])


@trusted("decide")
def cmd_decide(a, st, s, tmp):
    k = kit(st, tmp / "k")
    areas = [c["id"] for c in rj(k / "team/rubric.json")["criteria"]]
    about = subject(st, s)
    if s["step"] == "filmed":
        take_verdict(a, st, s, k, tmp / "got")
    step_is(s, "judged")
    v = need_json(st, ver(s, "verdict.json"))
    panel, craft = agent.check(v["panel"], C.panel_schema(areas)), agent.check(v["craft"], C.CRAFT)
    if v["about"] != about:
        s["step"] = "filmed"
        save(st, s)
        raise Problem("the film or its words changed after the verdict")
    points, faults = craft_score(craft), C.verdict_faults(panel, craft)
    if faults and C.only_the_copy(panel, craft):
        if not can_mend(s, "judge"):
            raise Stop("the title or caption is still wrong: " + "; ".join(faults)[:900])
        story = need_json(st, wk(s, "story.json"))
        story.update({n: x.strip() for n, x in craft["new_copy"].items() if x.strip()})
        errs = trusted_story(st, s, k, story)
        if errs or sha(json.dumps(story, indent=1, ensure_ascii=False).encode()) == about["story"]:
            raise Stop("the title or caption is wrong and the new one cannot be used: " + "; ".join(errs + faults)[:900])
        st.put_json(wk(s, "story.json"), story)
        s.update(step="filmed", fix_rounds=s["fix_rounds"] + 1, title=story["title"], best=None)
        log(s, "the title or caption was replaced; the film is judged again with it")
        save(st, s)
        return 0
    wishes = [f"[{x['kind']}, {x['where']}, at {x['at']}] {x['problem']} Change: {x['change']}" for x in craft["must_fix"] if x["kind"] == "quality"]
    low = [f"{n} scored {craft['scores'][n]}: {craft['evidence'][n]}" for n in C.CRAFT_AREAS if craft["scores"][n] < CRAFT_PASS]
    best = s.get("best")                        # an earlier version with nothing wrong but a low score
    if faults:
        # only when the new pictures or sound came out broken; a no about the story or its safety counts for both versions
        if best and C.only_broken(panel, craft):
            use_best(st, s)
            return 0
        if s["fix_rounds"] and not C.only_broken(panel, craft):
            raise Stop("still refused after a fix round: " + "; ".join(faults)[:1000])
        back_to_build(st, s, faults + [f"said by the panel: {x}" for x in panel["trust_issues"]] + low + wishes)
        return 0
    if best and best["craft"] > points:
        use_best(st, s)
        return 0
    if points < CRAFT_PASS and not s["fix_rounds"] and can_mend(s):
        s["best"] = {"v": s["v"], "craft": points, "song": s.get("song"), "sung": s.get("sung")}
        back_to_build(st, s, low + wishes)
        return 0
    approve(st, s, k, panel, points, low, tmp)
    out_var(ready="yes")


def use_best(st, s):
    """The fix round did not make it better: go back to the version that only had a low score, with its own verdict."""
    b = s.pop("best")
    s.update(step="judged", v=b["v"], song=b.get("song"), sung=b.get("sung"), problem=None, notes=None, fix_rounds=FIX_ROUNDS)
    log(s, "the earlier version is used")
    save(st, s)


def approve(st, s, k, panel, points, low, tmp):
    row = virality(st, s, k, panel, tmp)
    s["approved"] = {"subject": subject(st, s), "v": s["v"], "craft": points, "virality": row.get("vscore"), "result": row["result"], "at": now().isoformat()}
    if points < CRAFT_PASS:                     # a low score alone never holds a film; its lessons go to the next one
        s["approved"]["craft_override"] = (k / "override_words.txt").read_text(encoding="utf-8").strip()
        learn(st, k, [f"{x[:380]} ({s['id']})" for x in low[:3]])
    s["step"] = "ready"
    rows = st.json("catalogue.json") or rj(k / "music/catalogue.json")
    st.put_json("catalogue.json", [r for r in rows if r["id"] != s["id"]] + [need_json(st, ver(s, "tune.json"))])       # from now on no other film may have this tune
    if s.get("song") == "ready":                # and no other song this sung tune
        songs = st.json("songs.json") or rj(k / "song/songs.json")
        songs[s["id"]] = need_json(st, wk(s, "song/tune.json"))
        st.put_json("songs.json", songs)
    log(s, f"approved, craft {points}, {row['result']} {row.get('vscore')}")
    save(st, s)


def virality(st, s, k, panel, tmp):
    """Score with the team's own tool on the private ledger. A low score never holds a film: the owner's standing words are recorded
    as the override. Any other error does hold it."""
    cfg, tech = rj(k / "config.json"), need_json(st, ver(s, "technical.json"))
    mp4, ledger = tmp / f"{s['id']}.mp4", tmp / "ledger.jsonl"
    mp4.write_bytes(need(st, ver(s, "final.mp4")))
    if sha(mp4.read_bytes()) != tech["sha256"]:
        raise Stop("the finished file changed after its checks")
    ledger.write_bytes(st.get("ledger.jsonl") or (k / "ledger.jsonl").read_bytes())
    g = need_json(st, ver(s, "gates.json"))
    g["file"] = str(mp4.resolve())
    wj(tmp / "gates.json", g)
    p, ch, vv = panel["prediction"]["p"], cfg["channel"], f"v{s['v']}"
    total = sum(p.values())
    if total <= 0:
        raise Problem("the prediction has no chances")
    wj(tmp / "card.json", {"channel": ch, "video": s["id"], "version": vv, "format": "short", "genre": cfg["genre"], "stage": "final",
                           "scorer": f"cloud panel of {C.VIEWERS} simulated viewers, one agent without tools", "title": s["title"], "trust_gate": "pass",
                           "prediction": {**panel["prediction"], "p": {x: v / total for x, v in p.items()}},
                           "inputs": ["picture sheets", "title and caption", "measured sound"], "scores": panel["scores"], "notes": panel["notes"]})
    env = {**{x: v for x, v in os.environ.items() if x.upper() in ("PATH", "HOME", "LANG", "TEMP", "TMP", "SYSTEMROOT", "USERPROFILE")}, "VIRALITY_LEDGER": str(ledger)}
    run = lambda *x: tool([sys.executable, "-I", k / "tools/virality_score.py", *x], env=env)
    mine = lambda: [r for r in (json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines() if x.strip())
                    if (r.get("channel"), r.get("video"), r.get("version")) == (ch, s["id"], vv)]
    if not mine():
        rc, out, err = run("score", tmp / "card.json", "--record", "--gates-json", tmp / "gates.json")
        if len(mine()) != 1:
            raise Problem("the scoring tool recorded nothing: " + (out + err)[-600:])
    row = mine()[-1]
    if row["result"] == "FAIL":
        errs = row.get("errors")
        if not errs or not all(any(re.match(x, e) for x in SCORE_ERRORS) for e in errs):
            raise Problem("the score has errors that are not about the score: " + json.dumps(errs))
        run("override", "--channel", ch, "--video", s["id"], "--version", vv, "--words", (k / "override_words.txt").read_text(encoding="utf-8").strip(),
            "--lessons", f"studio lessons {now().date()}: " + "; ".join(panel["lessons"])[:600])
        row = mine()[-1]
    rc, out, err = run("check", "--channel", ch, "--video", s["id"], "--version", vv, "--file", mp4)
    if rc or row["result"] not in ("PASS", "OVERRIDE"):
        raise Problem("the publishing check refused the file: " + (out + err)[-600:])
    st.put("ledger.jsonl", ledger.read_bytes())
    st.put_json(ver(s, "row.json"), row)
    return row


# ------------------------------------------------------------------ queue: hand it to the poster
@trusted("queue")
def cmd_queue(a, st, s, tmp):
    step_is(s, "ready")
    if s["approved"]["subject"] != subject(st, s) or s["approved"]["v"] != s["v"]:
        raise Stop("the film or its words are not the approved ones")
    for n in ("final.mp4", "cover.jpg"):
        (tmp / n).write_bytes(need(st, ver(s, n)))
    wj(tmp / "meta.json", C.meta(need_json(st, wk(s, "story.json"))))
    # --replace: a try that broke half way is finished, and a film that was posted is still refused
    must([sys.executable, *json.loads(os.environ.get("PP_ENQUEUE", json.dumps([str(REPO / "enqueue.py")]))), "add", tmp / "final.mp4", tmp / "meta.json",
          "--cover", tmp / "cover.jpg", "--replace"], "the queue", cwd=str(REPO), env=dict(os.environ))       # our own program, and it needs the keys
    s["step"] = "queued"
    log(s, "in the queue")
    save(st, s)
    x = s["approved"]
    notice(f"{s['id']} \"{s['title']}\" waits in the queue. Craft {x['craft']}, audience {x['virality']} ({x['result']}). {s['ai_minutes']} model minutes in {s['ai_calls']} calls.")
    close(st, s)


# ------------------------------------------------------------------ fail
def unfinished_nos(got):
    """What judges that never finished had already found. A later judge must not get to pass a film that somebody has said no to."""
    nos = []
    for who, name in (("the audience panel", "panel.json"), ("the craft reviewer", "craft.json")):
        if (Path(got) / name).is_file():
            try:
                x = C.json_file(Path(got) / name)
                nos += [f"{who} says no to {g}" for g in C.GATES if x["gates"].get(g) is not True]
                nos += [f"{who}: {y['problem']}" for y in x.get("must_fix", []) if y["kind"] in C.BLOCKING]
            except (C.Bad, AttributeError, TypeError, KeyError):
                nos.append(f"{who} gave an answer that cannot be read")
    return nos


def cmd_fail(a):
    """Count a failed try, keep unfinished work, skip after the cap, and tell the owner."""
    st = S.open_store()
    s = load(st, a.num)
    needs = json.loads(os.environ.get("NEEDS", "{}"))
    broke = [j for j in ORDER if (needs.get(j) or {}).get("result") in ("failure", "cancelled")]
    if not broke or s["step"] not in NEXT:
        return 0
    job, stage = broke[0], NEXT[s["step"]]
    err = st.json(wk(s, "last_error.json")) or {}
    err = err if err.get("run") == os.environ.get("GITHUB_RUN_ID", "") else {}
    result, why = err.get("result", "failed"), err.get("reason", f"the {job} job stopped (time limit or crash)")
    nos = []
    with tempfile.TemporaryDirectory() as tmp:
        if job in STAGE_CALLS and not err:
            try:
                _, status = took(a, job, Path(tmp) / "got", (*FILM, "score.json", "panel.json", "craft.json"))
                if status.get("result") in ("paused", "failed"):
                    result, why = status["result"], str(status.get("reason", ""))[:900]
                settle(s, status, job)
                if job == "build":
                    keep_wip(st, s, Path(tmp) / "got")
                    s["scene_done"] = status.get("scene_done") is True
            except (box.BadBox, C.Bad):
                pass
        if stage == "judge" and job == "decide" and not err:       # the judges were done; only the deciding broke
            try:
                take_verdict(a, st, s, kit(st, Path(tmp) / "k"), Path(tmp) / "whole")
                stage = "decide"
            except Exception as e:
                print("the verdict could not be kept:", type(e).__name__)
        if stage == "judge" and job in ("judge", "decide"):
            try:
                took(a, "judge", Path(tmp) / "said", ("panel.json", "craft.json"))
                nos = unfinished_nos(Path(tmp) / "said")
            except (box.BadBox, C.Bad):
                pass
            if nos:
                result, why = "blocked", "its judging never ended, but a judge had already found: " + "; ".join(nos)
        if job == "render" and not err:
            try:
                took(a, "render", Path(tmp) / "log", ("log.txt",))
                text = (Path(tmp) / "log/log.txt").read_bytes()[-200_000:]
                st.put(ver(s, "log.txt"), text)
                why = "the render stopped: " + " ".join(text.decode("utf-8", "replace").split())[-800:]
            except (box.BadBox, C.Bad, OSError):
                pass
    if result == "failed" and job in ("write", "plan", "build", "accept", "render", "finish"):
        s["problem"] = why[:1200]
    if result == "paused":
        n = s["pauses"].get(stage, 0)
        if n >= PAUSES or not affords(s, stage):
            result, why = "blocked", f"the usage limit was met {n + 1} times at this step, or no AI calls or minutes are left. {why}"
        else:
            s["pauses"][stage] = n + 1
            s["wait_until"] = (now() + dt.timedelta(hours=PAUSE_HOURS)).isoformat()
            log(s, f"paused at {stage}: {why}")
            save(st, s)
            notice(f"{s['id']} waits at {stage} for {PAUSE_HOURS} h and goes on by itself. {why[:300]}")
            return 0
    k = f"{stage}@{s['v']}"
    n = s["attempts"][k] = s["attempts"].get(k, 0) + 1
    log(s, f"failed at {stage} ({n} of {ATTEMPTS}): {why}")
    told = ""
    # the song goes before the film does: when the sound broke, or at the last try
    if s.get("song") in ("wanted", "ready") and s["step"] in ("written", "built") and stage in ("build", "render") and result == "failed" and affords(s, "build") and \
            (n >= ATTEMPTS or s["song"] == "ready" and re.search(r"score-check does not pass|score\.json|the singer|the listeners", why)):
        s["attempts"][k] = n - 1                # a try that the song used up is not the film's; this happens once in a film's life
        drop_song(st, s, why)
        return 0
    if result == "blocked" or n >= ATTEMPTS:
        # a film with only a low score may still go out when its fix round comes to nothing, unless a judge has said no since
        if s.get("best") and (stage in ("build", "render") or stage == "judge" and not nos):
            use_best(st, s)
        elif stage == "queue":                  # an approved film is never thrown away
            s["step"] = "held"
            told = f"{s['id']} \"{s.get('title', '')}\" is approved but could not be queued, so it is on hold. {why[:500]}"
        else:
            s["step"] = "skipped"
            told = f"{s['id']} \"{s.get('title', 'no title yet')}\" was skipped at {stage}. {why[:500]}"
    elif stage == "render" and job == "finish" and re.search("breaks its rules|file does not pass", why) and can_mend(s):
        back_to_build(st, s, [why])             # a new render of the same scene would break the same rule
    save(st, s)
    if told:
        notice(told)
    if s["step"] == "skipped":
        close(st, s)
    return 0


def notice(text):
    """The private notice (Telegram). Never stops the work; never printed."""
    text = f"Studio: {text} {os.environ.get('RUN_URL', '')}".strip()[:3500]
    if os.environ.get("PP_NOTICE_FILE"):
        with open(os.environ["PP_NOTICE_FILE"], "a", encoding="utf-8") as f:
            f.write(text + "\n")
        return
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        print("no notice is set up")
        return
    import urllib.parse
    import urllib.request
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text, "disable_web_page_preview": "true"}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=40).read()
    except Exception as e:
        print("the notice was not sent:", type(e).__name__)


def cmd_alert(a):
    notice(os.environ.get("ALERT", "")[:300])
    return 0


def lock_memory():
    """No other program of this user may read our memory or environment, where the keys are (Linux)."""
    if sys.platform == "linux":
        import ctypes
        if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0):      # PR_SET_DUMPABLE
            raise SystemExit("this program could not be closed to others")


def main(argv=None):
    lock_memory()
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=[n[4:] for n in globals() if n.startswith("cmd_")])
    p.add_argument("--num", default=os.environ.get("PP_NUM") or "0")
    for n, d in (("box", "in"), ("out", "out"), ("work", ""), ("result", "")):
        p.add_argument("--" + n, default=d)
    a = p.parse_args(argv)
    return globals()["cmd_" + a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
