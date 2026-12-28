"""Stand-ins for the studio tests: Claude, the sandbox, a small kit and one short film. Also run as a program:
  studio_world.py claude <control.json> ...   plays Claude Code: answers from the control file, one answer per call and step
  studio_world.py box <work> <cmd...>          plays the sandbox: runs a command there, or answers for the check tools"""
import io
import json
import os
import subprocess
import sys
import wave
from pathlib import Path

AREAS = ["hook", "emotion"]
STORY = {
    "title": "She opened the shop with one key", "truth": "Start with what you have in your pocket.", "stake": "The shop is lost at midnight.",
    "object": "A small brass key that opens the wrong door first", "harm_check": "The key is held flat, so it cannot read as a knife.",
    "people": [{"id": "ana", "who": "a shop worker", "look": "short coat, bun, gold scarf"}, {"id": "leo", "who": "her brother", "look": "tall, cap"}],
    "place": "A dark street with one lamp", "first_second": "She runs to a shop door as its light goes out.", "peak": "The door opens and her brother laughs.",
    "last_line": "Try the key you have.", "hook": {"frame": "break", "question": "Why does she keep a key that never fits?", "anchor": "the brass key", "tease": "street", "answer": "open", "sound": "the shutter slams"},
    "duration": 30, "turn": 18,
    "shots": [{"name": n, "t": t, "picture": "Ana runs along the dark street to the door.", "text": x} for n, t, x in (
        ("run", 0, [{"kind": "title", "words": "LAST NIGHT TO OPEN", "red": "LAST"}]), ("door", 2, []), ("keys", 4, [{"kind": "bubble", "words": "It never fits.", "red": ""}]),
        ("street", 13, []), ("turn", 18, []), ("open", 23, []), ("end", 27, [{"kind": "title", "words": "TRY THE KEY YOU HAVE.", "red": "KEY"}]))],
    "music": "A plucked line that never lands, until the door opens.", "song": {"voice": "none", "why": "The key says it all.", "key": "none", "bpm": 0, "lines": []}, "caption": "She had one key and one night.\n\nShe almost went home without trying it.\n\nTry one small thing today.\n\nWhat is in your pocket?",
    "hashtags": ["#mindset", "#start", "#courage", "#selfgrowth", "#habits"]}
CRITIC = {"hook": 4, "clear": 4, "stake": 4, "feeling": 4, "new": 4, "drawable": 4, "safe": True, "honest": True, "could_be_read_as": [], "must_change": [], "why": "It is clear and it can be drawn as it stands."}
TIMING = {"duration": 30, "files": [], "turn": 18, "cover": 1.0, "shots": [{"name": x["name"], "t": x["t"]} for x in STORY["shots"]],
          "beats": [{"name": f"b{i}", "t": i * 5, "emotion": "tense", "energy": .5} for i in range(5)],
          "events": [{"name": f"e{i}", "t": 2 + i * 6, "sound": "step", "level": .5} for i in range(4)]}
SCENE = "// a scene\nconst VIDEO = ST.film(TIMING, {});\n"
WORDS = ["LAST NIGHT", "TO OPEN", "It never fits.", "TRY THE KEY", "YOU HAVE."]
YES = {"true_to_life": True, "safe": True, "not_misleading": True, "not_copied": True}


def song(voice="low_male"):
    rows = [("verse", "I kept it in a drawer"), ("verse", "I said it would be soon"), ("verse", "I gave away the morning"), ("chorus", "Now I know the day"),
            ("chorus", "Now I know the day"), ("chorus", "I wrote it on the wall")]
    return {"voice": voice, "why": "The words say what the picture cannot.", "key": "G Minor" if voice == "low_male" else "C Major", "bpm": 80 if voice == "low_male" else 90,
            "lines": [{"part": p, "words": w} for p, w in rows]}


def voice():
    """What the singing step says about a good take."""
    return {"singer": "low_male", "bpm": 80.4, "lines": [{"n": i + 1, "from": 1.9 + i * 4, "start": 2.0 + i * 4, "end": 4.5 + i * 4, "to": 4.8 + i * 4, "notes": [[0, 55, .5], [.6, 58, 1.2]]} for i in range(6)],
            "steps": [2, -1, 3] * 6, "gaps": [.4, .3, .5] * 6}


def tone(seconds):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setparams((1, 2, 44100, 0, "NONE", ""))
        w.writeframes(bytes(int(seconds * 44100) * 2))
    return b.getvalue()


def sung_report():
    return {"gates": {"loud": {"ok": True, "value": -14}}, "instruments": {"harp": "x"}, "sung": [{"n": i + 1, "start": 2 + i * 4, "end": 4.5 + i * 4} for i in range(6)]}


def score(iid, sung=False):
    return {**({"tempo": [[0, 80]], "voice": {"lines": [[i + 1, 4 + i * 5] for i in range(6)]}} if sung else {}), "id": iid, "length_s": 30, "fps": 60, "turn": {"t": 18}, "effects": [{"t": x["t"], "kind": "step", "gain_db": -12} for x in TIMING["events"]]}


def panel(areas=AREAS, **kw):
    v = {"who": "a tired parent", "left_at": 30, "understood": "She tried the key.", "feeling": "hope at 20 s", "send_to": "nobody", "comment": "nothing", "dullest": "13 s", "confusing": "none"}
    return {"prediction": {"band": "median", "p": {"under": .3, "median": .4, "over": .2, "breakout": .1}, "bet": "A normal result for this kind."}, "viewers": [v] * 12,
            "scores": {a: 4 for a in areas}, "notes": {a: "Seen at 3 s and at 20 s in the sheets." for a in areas}, "gates": dict(YES), "trust_issues": [], "lessons": ["Show the lock sooner."], **kw}


def craft(points=4.5, **kw):
    names = ("story", "timing", "phone", "movement", "picture", "sound", "original")
    return {"scores": {a: points for a in names}, "evidence": {a: "Seen at 3 s and at 20 s." for a in names}, "gates": dict(YES), "must_fix": [], "answers": [],
            "new_copy": {"title": "", "caption": ""}, **kw}


def fault(kind="broken", where="picture"):
    return {"kind": kind, "where": where, "at": "12 s", "problem": "Her arm leaves her body.", "change": "Keep the elbow on its joint."}


def small_kit(dest):
    """A kit with the same places as the real one; its three programs answer like the real ones."""
    dest = Path(dest)

    def w(rel, x):
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(x if isinstance(x, str) else json.dumps(x), encoding="utf-8")
    w("draw/film.mjs", "// draws")
    w("draw/src/kit.js", "// kit")
    w("draw/videos/first/scene.js", SCENE)
    w("music/compose.py", "# plays: loud harp")
    w("music/catalogue.json", [{"id": "old"}])
    for n in ("write", "critic", "scene", "score", "panel", "craft"):
        w(f"prompts/{n}.md", f"Role: {n} {{id}}")
    w("config.json", {"channel": "test-channel", "genre": None, "banned": ["famous writer"]})
    w("topics.json", ["Start with what you have."])
    w("lessons.json", ["Begin with the stake."])
    w("history.json", [{"title": "A first film", "truth": "Rest is work.", "object": "A lamp"}])
    w("override_words.txt", "Post it and learn.")
    w("song/voices.json", {v: {"caption": "a warm voice, {bpm} bpm", "seed": 7, "duration": 34, "split": 9, "like": .9} for v in ("low_male", "duet")})
    w("song/songs.json", {"older": {"steps": [1, 2], "gaps": [.1, .2]}})
    for v in ("low_male", "duet"):
        (dest / "song" / f"{v}.wav").write_bytes(tone(1))
    w("ledger.jsonl", "")
    w("team/rubric.json", {"criteria": [{"id": a, "name": a, "anchors": {"1": "bad", "5": "good"}} for a in AREAS]})
    w("tools/virality_gates.py", "import hashlib,json,sys\nb=open(sys.argv[1],'rb').read()\nprint(json.dumps({'file':sys.argv[1],'sha256':hashlib.sha256(b).hexdigest(),'errors':[],'warnings':['quiet start']}))\n")
    w("tools/visual_qc.py", "import json\nprint(json.dumps({'errors':[]}))\n")
    w("tools/virality_score.py", '''import json,os,sys
L=os.environ["VIRALITY_LEDGER"]; a=sys.argv; g=lambda n:a[a.index("--"+n)+1]
rows=[json.loads(x) for x in open(L,encoding="utf-8") if x.strip()]
if a[1]=="score":
    c=json.load(open(a[2],encoding="utf-8")); low=min(c["scores"].values())<4; bad=min(c["scores"].values())<2
    rows.append({"channel":c["channel"],"video":c["video"],"version":c["version"],"vscore":60 if low else 82,"result":"FAIL" if low else "PASS","errors":(["Virality Score 60 below pass 80"] if low else [])+(["trust gate is open"] if bad else [])})
if a[1]=="override": rows[-1]["result"]="OVERRIDE"
if a[1]=="check": sys.exit(0 if rows[-1]["result"]!="FAIL" else 1)
open(L,"w",encoding="utf-8").write("".join(json.dumps(r)+"\\n" for r in rows))
''')
    return dest


def small_film(dest, seconds=30):
    """A moving picture and a tone at the right level, once for all tests."""
    dest = Path(dest)
    mp4, wav = dest / "film.mp4", dest / "mix.wav"
    if not mp4.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r=60:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
                        "-pix_fmt", "yuv420p", mp4], check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f=440:r=48000:d={seconds}", "-af", "loudnorm=I=-14:TP=-1.5,aresample=48000", "-ac", "2", wav], check=True)
    return mp4, wav


def play_claude(control, args):
    prompt = json.loads(sys.stdin.readline())["message"]["content"][0]["text"]
    c = json.loads(Path(control).read_text(encoding="utf-8"))
    step = next((n for n in ("write", "critic", "scene", "score", "panel", "craft") if prompt.startswith(f"Role: {n} ")), "?")
    c.setdefault("prompts", []).append([step, prompt])
    todo = c.get(step) or []
    x = todo.pop(0) if todo else c["default"][step]
    Path(control).write_text(json.dumps(c), encoding="utf-8")
    tools = c.get("live_tools") or (args[args.index("--tools") + 1].split(",") if args[args.index("--tools") + 1] else [])
    print(json.dumps({"type": "system", "subtype": "init", "tools": tools, "mcp_servers": []}), flush=True)
    if x == "limit":
        print(json.dumps({"type": "result", "is_error": True, "result": "You've hit your weekly limit \u00b7 resets 8am"}))
        return 1
    if x == "crash":
        print(json.dumps({"type": "result", "is_error": True, "result": "overloaded (529)"}))
        return 1
    if isinstance(x, dict) and "files" in x:
        for rel, body in x["files"].items():
            p = Path(rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
        x = {}
    print(json.dumps({"type": "result", "is_error": False, "result": "done", "total_cost_usd": 1.5, "structured_output": x}))
    return 0


def play_box(work, cmd):
    here = Path(work)
    if cmd[0] in ("film-check", "score-check"):
        name = here / "draw/videos/film/scene.js" if cmd[0] == "film-check" else next(iter((here / "music/videos").glob("*.json")), here / "none")
        ok = name.is_file() and "BROKEN" not in name.read_text(encoding="utf-8")
        print("RULES ALL PASS" if ok else "RULE FAIL it is broken")
        return 0 if ok else 1
    return subprocess.run(cmd, cwd=here).returncode


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    sys.exit(play_claude(sys.argv[2], sys.argv[3:]) if sys.argv[1] == "claude" else play_box(sys.argv[2], sys.argv[3:]))
