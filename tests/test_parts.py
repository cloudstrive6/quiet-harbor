import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from world import CONFIG, JPG, SECRETS
import push_secrets
from harbor import gates, net
from harbor.core import EVENTS, log
from harbor.publisher import BUDGET

ROOT = Path(__file__).resolve().parents[1]


class Media(unittest.TestCase):
    """Real files through the real ffmpeg."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def make(self, name, size="1080x1920", seconds=4, volume="-11dB", audio=True, vcodec="libx264", rate=60, flags="+faststart"):
        import imageio_ffmpeg
        p = self.dir / (name + ".mp4")
        a = ["-f", "lavfi", "-i", f"sine=1000:d={seconds}"] if audio else []
        b = ["-af", f"volume={volume}", "-c:a", "aac", "-ac", "2"] if audio else []
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s={size}:r={rate}:d={seconds}", *a,
                        "-c:v", vcodec, "-preset" if vcodec == "libx264" else "-q:v", "ultrafast" if vcodec == "libx264" else "9", "-pix_fmt", "yuv420p", *b, "-movflags", flags, str(p)], check=True)
        return p

    def tuned(self, name, target, **kw):
        """A tone whose measured loudness is target."""
        base = gates.measure(self.make(name + "0", volume="0dB", **kw))["lufs"]
        return self.make(name, volume=f"{target - base}dB", **kw)

    def test_files(self):
        good = self.tuned("good", -14.0)
        m = gates.measure(good)
        self.assertEqual((m["w"], m["h"], m["vcodec"], m["acodec"]), (1080, 1920, "h264", "aac"))
        self.assertAlmostEqual(m["lufs"], -14.0, delta=0.4)
        self.assertAlmostEqual(m["seconds"], 4, delta=0.1)
        self.assertEqual(gates.file_problems(good), [])
        cases = {"loudness": self.tuned("quiet", -20.0), "not_1080x1920": self.tuned("wide", -14.0, size="1920x1080"), "no_audio": self.make("mute", audio=False),
                 "length": self.tuned("long", -14.0, seconds=60), "video_format": self.tuned("old", -14.0, vcodec="mpeg4"), "index_not_first": self.tuned("tail", -14.0, flags="0")}
        for word, f in cases.items():
            self.assertEqual(gates.file_problems(f), [word])
        for rate in ("24", "30", "60000/1001"):                        # 60 fps, nothing else
            self.assertEqual(gates.file_problems(self.tuned("slow" + rate[:2] + str(len(rate)), -14.0, rate=rate)), ["video_format"], rate)
        silent = self.make("silent", volume="-120dB")
        self.assertEqual(gates.file_problems(silent), ["loudness"])
        cut = self.dir / "cut.mp4"
        cut.write_bytes(good.read_bytes()[: good.stat().st_size // 2])
        junk = self.dir / "junk.mp4"
        junk.write_bytes(b"not a video")
        hole = self.dir / "hole.mp4"
        data = bytearray(good.read_bytes())
        data[20000:60000] = bytes(40000)
        hole.write_bytes(data)
        for f in (cut, junk, hole):
            self.assertEqual(gates.file_problems(f), ["does_not_decode"], f.name)
        c = self.dir / "c.jpg"
        c.write_bytes(b"\x89PNG")
        self.assertEqual(gates.file_problems(good, c), ["bad_cover"])
        c.write_bytes(JPG)
        self.assertEqual(gates.file_problems(good, c), [])


class Network(unittest.TestCase):
    """The one real network function, against a server on this machine."""
    def test_http(self):
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                n = int(self.headers.get("content-length") or 0)
                seen.append((self.command, self.path, self.rfile.read(n), self.headers.get("Authorization")))
                if self.path == "/drop":
                    self.close_connection = True
                    return
                code = {"/moved": 302, "/bad": 500, "/more": 308}.get(self.path, 200)
                self.send_response(code)
                if code in (302, 308):
                    self.send_header("Location", "/secret-place")
                    self.send_header("Range", "bytes=0-9")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}" if self.path != "/text" else b"hi")
            do_POST = do_PUT = do_GET
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (s.shutdown(), s.server_close()))
        u = f"http://127.0.0.1:{s.server_port}"
        self.assertEqual(net.http("PUT", u + "/ok", {"Authorization": "x"}, b"data").json(), {})
        self.assertEqual(seen[-1], ("PUT", "/ok", b"data", "x"))
        for path, code in (("/moved", 302), ("/more", 308), ("/bad", 500)):
            n = len(seen)
            r = net.http("PUT" if code == 308 else "GET", u + path, {}, b"" if code == 308 else None)
            self.assertEqual((r.status, len(seen)), (code, n + 1))         # not followed, not repeated
        self.assertEqual(net.http("PUT", u + "/more", {}, b"").headers["range"], "bytes=0-9")
        n = len(seen)
        with self.assertRaises(net.NetError):
            net.http("POST", u + "/drop", {}, b"x")
        self.assertEqual(len(seen), n + 1)
        with self.assertRaises(net.NetError):
            net.http("GET", u + "/text").json()
        s2 = http.server.HTTPServer(("127.0.0.1", 0), H)
        port = s2.server_port
        s2.server_close()
        with self.assertRaises(net.NetError):
            net.http("GET", f"http://127.0.0.1:{port}/", timeout=5)


class Privacy(unittest.TestCase):
    def test_log_takes_fixed_words_only(self):
        out = io.StringIO()
        with redirect_stdout(out):
            log("SECRETWORD")
            log("posted", "SECRETWORD")
            log("posted", platform="SECRETWORD")
            log("posted", "0123456789ab", "tiktok", 2)
        self.assertEqual(out.getvalue(), "run_failed\nrun_failed\nrun_failed\n012345 tiktok posted 2\n")

    def test_every_logged_word_is_known(self):
        text = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "harbor").glob("*.py"))
        used = set(re.findall(r'\blog\("(\w+)"', text)) | set(re.findall(r'Stop\("(\w+)"', text)) | set(re.findall(r'LoginBad\("(\w+)"', text))
        self.assertGreater(len(used), 40)
        self.assertEqual(used - EVENTS, set())

    def test_push_secrets(self):
        vault = {"V/" + k: v for k, v in SECRETS.items()}
        sent, out = {}, io.StringIO()

        remote = ["https://github.com/o/r.git"]
        listing = [0]

        def run(args, data=None):
            if args[0] == "git":
                return (0, remote[0].encode()) if remote[0] else (2, b"")
            if args[2] == "list" and listing[0]:
                return 1, b""
            if args[2] == "set":
                sent[args[3]] = data.decode()
                self.assertFalse(any(v in " ".join(args) for v in vault.values()))
                return 0, b""
            return 0, "\n".join(sent).encode()
        go = lambda send: push_secrets.push("o/r", "V/", json.dumps(CONFIG, indent=2), send, lambda k: vault.get(k, ""), vault.__setitem__, run)
        with redirect_stdout(out):
            go(False)
            self.assertEqual((sent, "V/STATE_KEY" in vault), ({}, False))
            go(True)
            key = sent["STATE_KEY"]
            go(True)
        self.assertEqual(sent, {**SECRETS, "STATE_KEY": key, "CONFIG": sent["CONFIG"]})
        self.assertEqual(json.loads(sent["CONFIG"]), CONFIG)
        with redirect_stdout(out):
            # the key on the repo is never replaced: not by another key here, not by a new one
            kept, vault["V/STATE_KEY"] = vault["V/STATE_KEY"], "another"
            go(True)
            self.assertEqual(sent["STATE_KEY"], key)
            sent["CONFIG"] = "untouched"
            del vault["V/STATE_KEY"]
            with self.assertRaises(SystemExit):
                go(True)
            self.assertEqual((sent["STATE_KEY"], sent["CONFIG"], "V/STATE_KEY" in vault), (key, "untouched", False))
            vault["V/STATE_KEY"] = kept
            listing[0] = 1
            with self.assertRaises(SystemExit):
                go(True)
            listing[0] = 0
            for url in ("https://github.com/o/other.git", "https://github.com/x/r", "", "https://example.com/o/r", "git" + "@github.com:o/r2.git"):
                remote[0] = url
                with self.assertRaises(SystemExit):
                    go(True)
            self.assertEqual(sent["CONFIG"], "untouched")
            remote[0] = "git" + "@github.com:O/R.git"
            go(True)
            self.assertNotEqual(sent["CONFIG"], "untouched")
        for v in [*vault.values(), "LABELWORD"]:
            self.assertNotIn(v, out.getvalue())
        del vault["V/YT_REFRESH_TOKEN"]
        sent.clear()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            go(True)
        self.assertEqual(sent, {})


class Workflow(unittest.TestCase):
    def test_workflows(self):
        w = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
        for t in (ROOT / ".github/workflows").glob("*.yml"):
            text = t.read_text(encoding="utf-8")
            uses = re.findall(r"uses: (\S+)", text)
            self.assertTrue(uses and all(re.fullmatch(r"[\w/-]+@[0-9a-f]{40}", u) for u in uses))
            self.assertIn("timeout-minutes", text)
            self.assertNotIn("pull_request", text)
            self.assertNotRegex(text, r"run:.*\$\{\{")          # nothing from outside is pasted into a shell line
            # an unquoted value with a colon and a space in it makes GitHub refuse the whole file (seen on the first push)
            for line in text.splitlines():
                v = re.match(r"\s*(?:- )?[\w-]+: +([^\s\"'\[{|>#].*)", line)
                self.assertFalse(v and re.search(r":\s", v[1].split(" #")[0]), line)
        # one run at a time, only on main of this repo, and a red run always reports
        self.assertRegex(w, r"(?m)^concurrency:\n  group: publish\n  cancel-in-progress: false\n")
        guarded = re.findall(r"(?m)^    if: github\.ref == 'refs/heads/main' && github\.event\.repository\.fork == false\n    runs-on", w)
        self.assertEqual((len(guarded), len(re.findall(r"(?m)^    runs-on", w))), (2, 2))
        self.assertRegex(w, r"(?m)^      - name: Report a failed run\n        if: failure\(\)\n        run: python3 -m harbor crashed\n")
        self.assertNotIn("continue-on-error", w)
        job, step = int(re.search(r"(?m)^    timeout-minutes: (\d+)", w)[1]), re.search(r"- name: Run\n        timeout-minutes: (\d+)", w)
        self.assertTrue(step and BUDGET.total_seconds() / 60 + 10 <= int(step[1]) <= job - 5)       # a hung run still reaches the report
        commands = re.search(r"default: tick\n\s+options: \[(.*)\]", w)[1].split(", ")
        import harbor.__main__ as m
        self.assertEqual(sorted(commands), sorted(set(re.findall(r"[a-z-]+", m.__doc__.split("harbor", 1)[1])) - {"crashed"}))
        self.assertIn("vars.PUBLISH_ENABLED", w)
        self.assertEqual(w.count("contents: write"), 1)
        for k in [*push_secrets.SECRETS, *push_secrets.OPTIONAL, "STATE_KEY", "CONFIG"]:
            self.assertIn(f"{k}: ${{{{ secrets.{k} }}}}", w)
        self.assertNotIn("secrets.", (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8"))
        reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        names = re.findall(r"^[\w-]+==\S+", reqs, re.M)
        self.assertEqual(len(names), 5)
        self.assertGreaterEqual(reqs.count("--hash=sha256:"), len(names))


class Scan(unittest.TestCase):
    def test_a_hook_in_a_linked_worktree_leaves_the_real_repo_alone(self):
        """Such a hook runs with GIT_DIR set: the planted commits must still go to the throwaway repo."""
        sys.path.insert(0, str(ROOT / "tools"))
        import scan
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        with tempfile.TemporaryDirectory() as t:
            run = lambda *a: subprocess.run(["git", "-C", t, "-c", "user.name=x", "-c", "user.email=x@example.invalid", *a], check=True, capture_output=True, text=True, env=clean).stdout
            run("init", "-q")
            run("commit", "-q", "--allow-empty", "-m", "one")
            before = run("rev-parse", "HEAD"), (Path(t) / ".git/config").read_text()
            with mock.patch.dict(os.environ, {"GIT_DIR": str(Path(t) / ".git"), "GIT_INDEX_FILE": str(Path(t) / ".git/index")}):
                scan.prove(dict(scan.RULES), dict(scan.PLANTS))
            self.assertEqual((run("rev-parse", "HEAD"), (Path(t) / ".git/config").read_text()), before)


if __name__ == "__main__":
    unittest.main()
