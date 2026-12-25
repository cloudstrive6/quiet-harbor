import http.server
import io
import json
import re
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from world import CONFIG, JPG, SECRETS
import push_secrets
from harbor import gates, net
from harbor.core import EVENTS, log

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

    def make(self, name, size="1080x1920", seconds=4, volume="-11dB", audio=True, vcodec="libx264"):
        import imageio_ffmpeg
        p = self.dir / (name + ".mp4")
        a = ["-f", "lavfi", "-i", f"sine=1000:d={seconds}"] if audio else []
        b = ["-af", f"volume={volume}", "-c:a", "aac", "-ac", "2"] if audio else []
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s={size}:r=24:d={seconds}", *a,
                        "-c:v", vcodec, "-preset" if vcodec == "libx264" else "-q:v", "ultrafast" if vcodec == "libx264" else "9", "-pix_fmt", "yuv420p", *b, str(p)], check=True)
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
                 "length": self.tuned("long", -14.0, seconds=60), "video_format": self.tuned("old", -14.0, vcodec="mpeg4")}
        for word, f in cases.items():
            self.assertEqual(gates.file_problems(f), [word])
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

        def run(args, data=None):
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
        self.assertIn("cancel-in-progress: false", w)
        self.assertIn("vars.PUBLISH_ENABLED", w)
        self.assertEqual(w.count("contents: write"), 1)
        for k in [*push_secrets.SECRETS, *push_secrets.OPTIONAL, "STATE_KEY", "CONFIG"]:
            self.assertIn(f"{k}: ${{{{ secrets.{k} }}}}", w)
        self.assertNotIn("secrets.", (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8"))
        reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        names = re.findall(r"^[\w-]+==\S+", reqs, re.M)
        self.assertEqual(len(names), 5)
        self.assertGreaterEqual(reqs.count("--hash=sha256:"), len(names))


if __name__ == "__main__":
    unittest.main()
