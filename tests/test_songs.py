"""Films with a singer: the rules for the words and the take, and the whole way with every kind of failure. No network, no models."""
from __future__ import annotations

import copy
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "studio"), str(ROOT / "studio/song"), str(ROOT / "tests"), str(ROOT)]
import box  # noqa: E402
import agent  # noqa: E402
import checks as C  # noqa: E402
import pipe  # noqa: E402
import singer  # noqa: E402
import studio_world as W  # noqa: E402
import test_studio as T  # noqa: E402

CFG = {"banned": ["famous writer"]}


def sung_story(voice="low_male", **kw):
    s = copy.deepcopy(W.STORY)
    s["song"] = {**W.song(voice), **kw}
    return s


class Words(unittest.TestCase):
    def test_the_hook_and_its_answer(self):
        def errors(slow=None, **kw):
            s = copy.deepcopy(W.STORY)
            s["hook"].update(kw)
            if slow:
                s["shots"][2]["t"] = slow
            return " ".join(C.story_errors(agent.check(s, C.STORY), CFG, []))
        self.assertEqual(errors(), "")
        self.assertIn("by second 4.5", errors(slow=6))
        self.assertIn("question mark", errors(question="She keeps a key that never fits."))
        for name in ("keys", "turn", "nowhere"):                    # inside the hook, not before the turn, no such shot
            self.assertIn("`tease`", errors(tease=name))
        for name in ("street", "nowhere"):
            self.assertIn("`answer`", errors(answer=name))
        self.assertEqual(errors(answer="end"), "")
        none = {x: v for x, v in W.STORY.items() if x != "hook"}
        self.assertRaises(Exception, agent.check, none, C.STORY)    # a new story cannot leave it out

    def errors(self, story, slot="low_male"):
        return C.song_errors(story, CFG, slot)

    def test_a_good_song_passes_for_both_singers(self):
        for v in C.SINGERS:
            self.assertEqual(C.story_errors(sung_story(v), CFG, [], v), [])

    def test_the_tempo_of_each_singer(self):
        for v, good, bad in (("low_male", (78, 82), (77, 83, 88)), ("duet", (86, 90), (85, 91, 94))):
            self.assertEqual([self.errors(sung_story(v, bpm=b), v) for b in good], [[], []])
            self.assertTrue(all("sings in" in self.errors(sung_story(v, bpm=b), v)[0] for b in bad))

    def test_only_the_singer_whose_turn_it_is(self):
        self.assertIn("no singer for this film", self.errors(sung_story(), "none")[0])
        self.assertIn("the singer for this film is duet", self.errors(sung_story(), "duet")[0])
        self.assertEqual(self.errors({**W.STORY}, "duet"), [])          # the writer may always say no
        s = copy.deepcopy(W.STORY)
        s["song"]["lines"] = W.song()["lines"]
        self.assertTrue(self.errors(s))
        self.assertTrue(C.story_errors(sung_story(), CFG, []))          # no slot given means none

    def test_every_rule_of_the_words(self):
        def lines(f):
            x = W.song()["lines"]
            f(x)
            return x
        bad = {
            "sings in": [{"key": "C Major"}, {"bpm": 120}, {"bpm": 60}, {"bpm": 88}, {"key": "none"}],
            "6 or 7 lines": [{"lines": lines(lambda x: x.pop())}, {"lines": lines(lambda x: x.pop() and x.pop() and x.pop())}, {"lines": lines(lambda x: x.reverse())},
                             {"lines": [{**y, "part": "verse"} for y in W.song()["lines"]]}],
            "4 different": [{"lines": [{**y, "words": "I kept it in a drawer"} for y in W.song()["lines"]]}],
            "only letters": [{"lines": lines(lambda x: x[0].update(words="I kept it \u2014 in a drawer"))}, {"lines": lines(lambda x: x[0].update(words="[verse] in a drawer"))}],
            "syllables": [{"lines": lines(lambda x: x[0].update(words="Drawer"))}, {"lines": lines(lambda x: x[0].update(words="I kept it in a very old wooden drawer"))}],
            "drop": [{"lines": lines(lambda x: x[0].update(words="My famous writer said"))}]}
        for word, cases in bad.items():
            for kw in cases:
                with self.subTest(word=word, kw=str(kw)[:60]):
                    self.assertTrue(any(word in e for e in self.errors(sung_story(**kw))), self.errors(sung_story(**kw)))

    def test_room_to_listen(self):
        s = sung_story()
        for i in (4, 5):
            s["shots"][i]["text"] = [{"kind": "bubble", "words": "one two three four five six seven", "red": ""}] * 2
        self.assertTrue(any("nothing to read" in e for e in self.errors(s)))
        s = sung_story()
        s["shots"][1]["text"] = [{"kind": "bubble", "words": "word " * 11, "red": ""}] * 4
        self.assertTrue(any("at most 40 words" in e for e in self.errors(s)))


class Take(unittest.TestCase):
    song = W.song()

    def test_a_take_is_numbers_only_and_the_words_are_the_storys(self):
        v = W.voice()
        v["lines"][0]["words"] = "something nobody wrote"
        out, tune = C.take(v, 30, self.song)
        self.assertEqual([x["words"] for x in out["lines"]], [x["words"] for x in self.song["lines"]])
        self.assertEqual(set(out), {"singer", "bpm", "key", "lines"})
        self.assertEqual(set(tune), {"steps", "gaps"})
        self.assertEqual(out["lines"][0]["notes"], [[0, "G3", .5], [.6, "Bb3", 1.2]])

    def test_bad_takes(self):
        def bad(f, seconds=30):
            v = W.voice()
            f(v)
            with self.assertRaises(C.Bad):
                C.take(v, seconds, self.song)
        for f in (lambda v: v.update(singer="duet"), lambda v: v.update(bpm=95), lambda v: v.update(bpm=float("nan")), lambda v: v.update(lines=v["lines"][:3]),
                  lambda v: v["lines"].reverse(), lambda v: v["lines"][0].update(n=True), lambda v: v["lines"][-1].update(n=9), lambda v: v["lines"][0].update(start=-1),
                  lambda v: v["lines"][0].update({"from": v["lines"][0]["start"] - 1}), lambda v: v["lines"][0].update(to=v["lines"][0]["end"] + 2),
                  lambda v: v["lines"][0].update(end=v["lines"][0]["start"] + .1), lambda v: v.pop("steps"), lambda v: v.update(gaps=[1]), lambda v: v.update(steps=["x"] * 20),
                  lambda v: v.update(lines="none"), lambda v: v["lines"][0].pop("notes"), lambda v: v["lines"][0].update(notes=[[0, "G3", 1]]),
                  lambda v: v["lines"][0].update(notes=[[0, 55, 1]] * 41), lambda v: v["lines"][0].update(notes=[[0, 255, 1]]),
                  lambda v: v.update(bpm=10 ** 400)):
            bad(f)
        bad(lambda v: None, seconds=10)             # lines outside the sound
        bad(lambda v: None, seconds=70)

    def test_the_sound_file(self):
        self.assertAlmostEqual(C.wav_seconds(W.tone(30)), 30, places=2)
        b = io.BytesIO()
        with wave.open(b, "wb") as w:
            w.setparams((1, 1, 44100, 0, "NONE", ""))
            w.writeframes(bytes(1000))
        for x in (b"", b"RIFF", W.tone(30)[:5000], b.getvalue()):
            with self.assertRaises(C.Bad):
                C.wav_seconds(x)

    def test_no_line_over_new_words(self):
        when = [["TRY THE KEY YOU HAVE", 20.0, 24.0]]
        self.assertEqual(C.over_words([(1, 17, 20.5), (2, 22.1, 24)], when), [])      # a held vowel, and words that were read
        self.assertEqual(len(C.over_words([(1, 17, 21), (2, 20.2, 23)], when)), 2)

    def test_seconds_of_the_lines(self):
        v = {"lines": [{"n": 1, "start": 1, "end": 3}, {"n": 2, "start": 4, "end": 5}]}
        s = {"tempo": [[0, 60], [10, 120]], "voice": {"lines": [[1, 4], [2, 12]]}}
        self.assertEqual(C.sung_lines(s, v), [(1, 4, 6), (2, 11, 12)])
        for x in ({}, {"voice": {}}, {"voice": {"lines": [[3, 1]]}}, {"voice": {"lines": [[1]]}}, {"voice": {"lines": 4}}):
            with self.assertRaises(C.Bad):
                C.sung_lines({"tempo": [[0, 60]], **x}, v)

    def test_the_report(self):
        v = C.take(W.voice(), 30, self.song)[0]
        rows = [{"n": x["n"], "start": x["start"], "end": x["end"], "words": "not ours"} for x in v["lines"]]
        self.assertEqual(C.sung_report({"sung": rows}, v, 30)[0][0], self.song["lines"][0]["words"])
        self.assertEqual(len(C.sung_report({"sung": rows[:3]}, v, 30)), 3)      # one line was not understood and left out
        for voice in ({"left_out": True}, {"left_out": False}):                 # only the listening step may say so
            with self.assertRaises(C.Bad):
                C.score({**W.score("n1"), "voice": voice}, W.TIMING, "n1")
        for x in ({}, {"sung": rows[:2]}, {"sung": rows * 5}, {"sung": [{**rows[0], "n": 99}, *rows[1:]]}, {"sung": [{**rows[0], "start": 40}, *rows[1:]]}, {"sung": "all"}):
            with self.assertRaises(C.Bad):
                C.sung_report(x, v, 30)


class Ears(unittest.TestCase):
    """The parts of the singing program that need no model."""
    said = lambda self, text, t=0.0: [[w, t + i * .4, t + i * .4 + .35, .9] for i, w in enumerate(text.split())]

    def test_lines_are_found_in_order(self):
        lines = ["I kept it in a drawer", "Now I know the day", "Now I know the day"]
        got = singer.place(lines, self.said("oh I kept it in the drawer now I know the day now I know the day yeah"))
        self.assertEqual([round(x[1], 1) for x in got], [.4, 2.8, 4.8])
        self.assertTrue(all(x[0] > .85 for x in got))
        got = singer.place(lines, self.said("now I know the day"))
        self.assertIsNone(got[0])
        self.assertEqual(sum(x is not None for x in got), 1)
        self.assertEqual(singer.place(lines, []), [None] * 3)
        self.assertLess(singer.place(["It was never my storm"], self.said("it was never my story"))[0][0], 1)

    def test_the_singer_cannot_take_the_machine_down(self):
        y = (ROOT / ".github/workflows/studio.yml").read_text(encoding="utf-8")
        self.assertRegex(y, r"systemd-run [^\n]*MemoryMax=13G[^\n]*\\\n[^\n]*make\.sh")

    def test_where_a_line_begins(self):
        y = [0.0] * 4 * 8000
        self.assertEqual(singer.starts(y, 8000, 1.1, 1.5), 1.5)         # two lines that run into each other
        self.assertEqual(singer.starts(y, 8000, 4.4, 0), 4.4)           # a word beyond the end

    def test_a_copied_tune(self):
        a = ([2, -1, 3, -2, 5, -4, 1, 2, -3, 1, 4], [.4, .3, .5, .4, .6, .3, .4, .5, .3, .4, .5])
        b = ([1, 1, -5, 7, -2, 2, 6, -1, -1, 3, -6], [.2] * 11)
        self.assertTrue(singer.copied(a, a))
        self.assertTrue(singer.copied((a[0] + [9, 9], a[1] + [1, 1]), ([7, 7] + a[0], [1, 1] + a[1])))
        self.assertFalse(singer.copied(a, b))

    def test_what_happens_between_two_plays(self):
        with tempfile.TemporaryDirectory() as t:
            s, h = Path(t) / "s.json", Path(t) / "h.json"

            def run(turn, lost, voice):
                s.write_text(json.dumps({"voice": voice}))
                h.write_text(json.dumps({"lost": lost}))
                rc = subprocess.run([sys.executable, str(ROOT / "studio/song/again.py"), str(s), str(turn), str(h)]).returncode
                return rc, json.loads(s.read_text())["voice"]
            v = {"lines": [[2, 9], [1, 1], [3, 20]], "level": 8}
            self.assertEqual(run(1, [], v), (0, v))
            self.assertEqual(run(1, [1], v), (10, {**v, "level": 9, "duck": 3}))
            self.assertEqual(run(2, [1], v), (10, {**v, "lines": [[1, 1], [3, 20]], "left_out": True}))      # the second one that is heard, not the second in the file


class Jobs(unittest.TestCase):
    """The online jobs as they are written down."""
    @classmethod
    def setUpClass(cls):
        text = (ROOT / ".github/workflows/studio.yml").read_text(encoding="utf-8").split("\njobs:\n")[1]
        cls.jobs = {p.split(":", 1)[0].strip(): p for p in re.split(r"(?m)^(?=  [a-z]+:$)", text) if re.match(r"  [a-z]+:\n", p)}

    def needs(self, job):
        return re.search(r"(?m)^    needs: \[(.*)\]$", self.jobs[job])[1].split(", ")

    def test_the_singing_job_can_neither_see_nor_stop_anything(self):
        j = self.jobs["sing"]
        for word in ("STATE_KEY", "GH_TOKEN", "CLAUDE", "contents: write"):
            self.assertNotIn(word, j)
        self.assertIn("\n    continue-on-error: true\n", j)
        self.assertRegex(j, r'sandbox\.sh run /box/w bash /opt/song/make\.sh /box/w "\$PART" > /box/log/log\.txt 2>&1')
        for other in ("fail", "next", "build"):
            self.assertNotIn("sing", self.needs(other))

    def test_the_two_machines_fit_together(self):
        n = [str(i + 1) for i in range(pipe.SINGERS)]
        self.assertIn("fail-fast: false\n      matrix: { part: [" + ", ".join(n) + "] }", self.jobs["sing"])
        self.assertEqual((self.jobs["sing"].count("matrix.part }}"), self.jobs["sing"].count('"$PART"')), (2, 3))
        self.assertEqual(re.findall(r"name: (out-sing\d), path: in/(out-sing\d) ", self.jobs["voice"]), [(f"out-sing{i}",) * 2 for i in n])
        text = (ROOT / "studio/song/make.sh").read_text(encoding="utf-8")
        self.assertIn("n=$(( (${2:-1} - 1) * 4 ))", text)
        self.assertIn("for takes in $n:$((n + 2)) $((n + 2)):$((n + 4)); do", text)

    def test_the_voice_job_is_part_of_the_chain(self):
        for other in ("fail", "next", "build"):
            self.assertIn("voice", self.needs(other))
        self.assertIn("needs.plan.outputs.sing != 'yes' || needs.voice.result == 'success'", self.jobs["build"])
        for j in ("sing", "voice"):
            self.assertIn("needs.plan.outputs.sing == 'yes'", self.jobs[j])
        self.assertLess(self.jobs["render"].index("music/voice/voice.json"), self.jobs["render"].index("mkdir -m 0700 /box/log"))


class Way(T.Studio):
    """The whole way of a film with a singer."""
    def setUp(self):
        super().setUp()
        self.control["default"]["write"] = sung_story()
        self.control["default"]["score"] = {"files": {"music/videos/n0001.json": W.score("n0001", sung=True)}}
        self.spoil = {"report.json": json.dumps(W.sung_report())}

    def prompts(self, step):
        return [p for n, p in self.control.get("prompts", []) if n == step]

    def test_a_sung_film_goes_all_the_way(self):
        res = self.run_once()
        self.assertEqual(set(res.values()), {"success"}, (res, self.state()["log"]))
        s = self.state()
        self.assertEqual((s["step"], s["song"], s["sung"]), ("queued", "ready", "low_male"))
        for who in ("panel", "craft"):
            self.assertIn("I kept it in a drawer", self.prompts(who)[0])
            self.assertNotIn("there is no voice", self.prompts(who)[0])
        self.assertIn("A singer is free for this film: low_male", self.prompts("write")[0])
        self.assertEqual(set(self.st.json("songs.json")), {"older", "n0001"})
        self.assertEqual(self.st.json("index.json")[0]["sung"], "low_male")
        self.assertNotIn("drawer", self.log)

    def test_whose_turn(self):
        rows = []
        slot = lambda: pipe.slot(self.st, {"num": len(rows) + 1})

        def film(sung, step="queued"):
            rows.append({"num": len(rows) + 1, "step": step, "sung": sung})
            self.st.put_json("index.json", rows)
        self.assertEqual(slot(), "low_male")
        got = []
        for _ in range(9):
            got.append(slot())
            film(None if got[-1] == "none" else got[-1])
        self.assertEqual(got, ["low_male", "none", "none", "duet", "none", "none", "low_male", "none", "none"])
        film(None)
        self.assertEqual(slot(), "duet")                # a turn that was not taken stays open
        film("duet", "skipped")
        self.assertEqual(slot(), "duet")                # a film that never came out does not count

    def test_one_machine_is_enough(self):
        for how in (("broke", ""), ("", "broke"), ("bad", ""), ("fewer", ""), ("", "fewer")):
            with self.subTest(how=how):
                self.setUp()
                self.sing = how
                self.run_once()
                s = self.state()
                self.assertEqual((s["step"], s["song"], s["sung"]), ("queued", "ready", "low_male"), s["log"])
                said = [x for x in s["log"] if "good lines was kept" in x]
                self.assertEqual([f"a take with {len(W.voice()['lines'])} good lines" in x for x in said], [True], s["log"])

    def test_no_take_means_an_instrumental(self):
        plain = {"files": {"music/videos/n0001.json": W.score("n0001")}}
        for sing in ("none", "broke", "nothing", "bad", "short"):
            with self.subTest(sing=sing):
                self.setUp()
                self.sing, self.control["default"]["score"], self.spoil = sing, plain, {}
                res = self.run_once()
                s = self.state()
                self.assertEqual((s["step"], s["song"], s["sung"]), ("queued", "dropped", None), (res, s["log"]))
                self.assertIn("there is no voice", self.prompts("panel")[0])
                self.assertNotIn("drawer", self.prompts("craft")[0])
                self.assertEqual(self.notice().count("skipped"), 0)
                self.assertIsNone(self.st.json("songs.json"))

    def test_a_score_that_forgets_the_singer_costs_the_song_and_not_the_film(self):
        self.control["score"] = [{"files": {"music/videos/n0001.json": W.score("n0001")}}]
        self.control["default"]["score"] = {"files": {"music/videos/n0001.json": W.score("n0001")}}
        self.spoil = {}
        self.assertEqual(self.run_once()["accept"], "failure")
        self.assertEqual((self.state()["step"], self.state()["song"]), ("written", "dropped"))
        self.run_once()
        self.assertEqual(self.state()["step"], "queued", self.state()["log"])
        self.assertEqual(len(self.prompts("scene")), 1)         # the pictures were kept

    def test_a_singer_nobody_understands_is_taken_out(self):
        self.stop_render = "the singer cannot be understood"
        self.assertEqual(self.run_once()["render"], "failure")
        s = self.state()
        self.assertEqual((s["step"], s["song"], s["v"]), ("written", "dropped", 2), s["log"])
        self.stop_render, self.spoil = "", {}
        self.control["default"]["score"] = {"files": {"music/videos/n0001.json": W.score("n0001")}}
        self.run_once()
        self.assertEqual(self.state()["step"], "queued", self.state()["log"])
        self.assertEqual((len(self.prompts("scene")), len(self.prompts("score"))), (1, 2))
        self.assertIn("Write an instrumental score", self.prompts("score")[1])

    def test_a_render_that_hides_what_is_sung_is_refused(self):
        self.spoil = {}
        self.assertEqual(self.run_once()["finish"], "failure")
        self.assertEqual(self.state()["song"], "dropped")

    def test_a_voice_in_a_film_without_a_singer_is_refused(self):
        self.control["default"]["write"] = W.STORY
        self.assertEqual(self.run_once()["accept"], "failure")
        self.assertIn("no singer", self.state()["problem"])

    def test_runs_that_die_while_singing(self):
        for song in ("wanted", "dropped"):
            self.assertEqual(self.run_once(crash=("voice",))["voice"], "failure")
            self.assertEqual((self.state()["step"], self.state()["song"]), ("written", song), self.state()["log"])
        self.control["default"]["score"], self.spoil = {"files": {"music/videos/n0001.json": W.score("n0001")}}, {}
        self.run_once()
        self.assertEqual((self.state()["step"], self.state()["song"]), ("queued", "dropped"), self.state()["log"])

    def test_a_good_story_is_never_lost_for_its_song(self):
        self.control["default"]["write"] = sung_story(bpm=119)      # the writer never gets it right
        self.control["default"]["score"], self.spoil = {"files": {"music/videos/n0001.json": W.score("n0001")}}, {}
        self.run_once()
        self.assertEqual((self.state()["step"], self.state().get("song"), len(self.prompts("write"))), ("queued", None, pipe.WRITE_ROUNDS), self.state()["log"])

    def test_the_second_try_at_a_story_has_no_song(self):
        self.control["default"]["critic"] = {**self.control["default"]["critic"], "safe": False}
        self.run_once()
        self.assertIn("A singer is free", self.prompts("write")[0])
        before = len(self.prompts("write"))
        self.run_once()
        self.assertIn("No singer for this film", self.prompts("write")[before])

    def test_a_kit_without_singers(self):
        shutil.rmtree(self.t / "kit/song")
        data = box.pack(self.t / "kit")
        self.st.put("kit/" + pipe.sha(data), data)
        self.settings["kit"] = pipe.sha(data)
        self.control["default"]["write"] = W.STORY
        self.control["default"]["score"], self.spoil = {"files": {"music/videos/n0001.json": W.score("n0001")}}, {}
        self.run_once()
        self.assertIn("No singer for this film", self.prompts("write")[0])
        self.assertEqual(self.state()["step"], "queued", self.state()["log"])

    def test_a_song_does_not_use_up_a_try_of_the_film(self):
        self.stop_render = "the singer cannot be understood"
        self.run_once()
        self.assertEqual([v for x, v in self.state()["attempts"].items() if x.startswith("render")], [0])

    def test_films_from_before_there_were_songs(self):
        story = {x: v for x, v in W.STORY.items() if x != "song"}
        (self.t / "studio.json").write_text(json.dumps(self.settings))
        k = pipe.kit(self.st, self.t / "k")
        self.assertEqual(pipe.trusted_story(self.st, {"num": 1, "step": "filmed"}, k, story), [])

    def test_films_from_before_there_were_hooks(self):
        story = {x: v for x, v in W.STORY.items() if x != "hook"}
        (self.t / "studio.json").write_text(json.dumps(self.settings))
        k = pipe.kit(self.st, self.t / "k")
        self.assertEqual(pipe.trusted_story(self.st, {"num": 1, "step": "filmed"}, k, story), [])       # its title or caption may still be replaced
        self.assertRaises(Exception, pipe.trusted_story, self.st, {"num": 1, "step": "reserved"}, k, story)


# the tests of the parent class run where they belong
for _n in [n for n in dir(T.Studio) if n.startswith("test_")]:
    setattr(Way, _n, None)


if __name__ == "__main__":
    unittest.main()
