"""Sings a few lines with the open song engine ACE-Step 1.5, on the processor, offline. One step a call, so memory is given back between them:
  singer.py plan   <job.json> <folder>     the small language model lays out the song
  singer.py sing   <job.json> <folder>     the singer
  singer.py decode <job.json> <folder>     from the model's form to sound: <take>.wav
  singer.py hear   <job.json> <folder>     the voice alone (<take>.voice.wav), what two listeners understand, and the beat: <take>.heard.json
  singer.py pick   <job.json> <folder>     the best take that passes: result/take.wav and result/voice.json (exit code 3 when none does)
  singer.py mix    <mix.wav> <folder>      are the sung lines still understood in the finished sound? <folder>/voice/voice.json, report.json
SONG_TAKES=0:2 works on the first two takes only.
job.json: singer, caption, lyrics (list of lines), lines (the words, in order), verse (how many of them), bpm, key, duration, split, like,
takes [{"name", "seed"}]. Prints times and memory only, never words."""
import difflib
import json
import math
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("SONG_ROOT", "/opt/song"))
N = str(os.cpu_count() or 4)
os.environ.update(CUDA_VISIBLE_DEVICES="-1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", OMP_NUM_THREADS=N, MKL_NUM_THREADS=N, TOKENIZERS_PARALLELISM="false",
                  PYTHONUTF8="1", ACESTEP_DISABLE_TQDM="1", ACESTEP_CHECKPOINTS_DIR=str(ROOT / "engine/checkpoints"))


def told(what, t0):
    import resource
    print(json.dumps({"did": what, "seconds": round(time.time() - t0), "peak_gb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1)}), flush=True)


def engine():
    sys.path.insert(0, str(ROOT / "engine"))
    os.chdir(ROOT / "engine")
    import torch
    torch.set_num_threads(int(N))


def plan(job, out):
    t0 = time.time()
    engine()
    from acestep.llm_inference import LLMHandler
    lm = LLMHandler()
    msg, ok = lm.initialize(str(ROOT / "engine/checkpoints"), "acestep-5Hz-lm-1.7B", backend="pt", device="cpu")
    if not ok:
        sys.exit("the planner did not load: " + str(msg)[-600:])
    told("load the planner", t0)
    for k in job["takes"]:
        t = time.time()
        r = lm.generate_with_stop_condition(
            caption=job["caption"], lyrics="\n".join(job["lyrics"]), infer_type="llm_dit", temperature=.85, cfg_scale=2.0, negative_prompt="", top_k=None, top_p=.9,
            target_duration=job["duration"], user_metadata={"bpm": job["bpm"], "keyscale": job["key"], "timesignature": "4", "duration": int(job["duration"])},
            use_cot_caption=False, use_cot_language=False, use_cot_metas=False, use_constrained_decoding=True, batch_size=1, seeds=[k["seed"]])
        if not r.get("success"):
            sys.exit("no plan: " + str(r.get("error"))[-600:])
        c = r["audio_codes"]
        (out / f"{k['name']}.codes.txt").write_text(c[0] if isinstance(c, list) else c, encoding="utf-8")
        told("plan", t)


def sing(job, out):
    t0 = time.time()
    engine()
    import numpy as np
    import torch
    from acestep.handler import AceStepHandler
    from acestep.inference import GenerationConfig, GenerationParams, generate_music
    from acestep.llm_inference import LLMHandler
    dit, now = AceStepHandler(), [""]

    def keep(latents, *a, **k):         # the sound is made by decode(), with far less memory
        np.save(out / f"{now[0]}.latent.npy", latents.detach().float().cpu().numpy())
        return torch.zeros(latents.shape[0], 2, 48000) + .01 * torch.randn(1, 2, 48000)
    dit.tiled_decode = keep
    import pytorch_wavelets  # noqa: F401  without it the engine only warns, and the singer is another one than was approved
    msg, ok = dit.initialize_service(project_root=str(ROOT / "engine"), config_path="acestep-v15-turbo", device="cpu")
    if not ok:
        sys.exit("the singer did not load: " + str(msg)[-600:])
    told("load the singer", t0)
    for k in job["takes"]:
        t, now[0] = time.time(), k["name"]
        p = GenerationParams(caption=job["caption"], lyrics="\n".join(job["lyrics"]), instrumental=False, vocal_language="en", bpm=job["bpm"], keyscale=job["key"],
                             timesignature="4", duration=job["duration"], inference_steps=8, shift=3.0, thinking=False, use_cot_metas=False, use_cot_caption=False,
                             use_cot_language=False, audio_codes=(out / f"{k['name']}.codes.txt").read_text(encoding="utf-8"))
        r = generate_music(dit, LLMHandler(), p, GenerationConfig(batch_size=1, audio_format="wav", use_random_seed=False, seeds=[k["seed"]]), save_dir=str(out / "raw"))
        if not r.success or not (out / f"{k['name']}.latent.npy").exists():
            sys.exit("no take: " + str(r.error)[-600:])
        told("sing", t)


def decode(job, out):
    import numpy as np
    import soundfile as sf
    import torch
    from diffusers.models import AutoencoderOobleck
    torch.set_num_threads(int(N))
    v, C, P = AutoencoderOobleck.from_pretrained(str(ROOT / "engine/checkpoints/vae")).float().eval(), 128, 24
    for k in job["takes"]:
        t = time.time()
        z = torch.from_numpy(np.load(out / f"{k['name']}.latent.npy")).float()
        T, parts = z.shape[-1], []
        with torch.inference_mode():
            for a in range(0, T, C):
                lo, hi = max(0, a - P), min(T, a + C + P)
                y = v.decode(z[..., lo:hi]).sample[0]
                h = y.shape[-1] // (hi - lo)
                parts.append(y[:, (a - lo) * h:(min(T, a + C) - lo) * h])
        y = torch.cat(parts, 1).numpy().T
        sf.write(out / f"{k['name']}.wav", y * (.891 / np.abs(y).max()), 48000, subtype="PCM_24")
        told("decode", t)


def ears():
    from faster_whisper import WhisperModel
    for n in ("ear1", "ear2"):
        yield n, WhisperModel(str(ROOT / "models" / n), device="cpu", compute_type="int8", cpu_threads=int(N), local_files_only=True)


def listen(model, y16):
    seg, _ = model.transcribe(y16, language="en", beam_size=5, temperature=0, condition_on_previous_text=False, word_timestamps=True, vad_filter=False)
    return [[w.word.strip(), round(float(w.start), 2), round(float(w.end), 2), round(float(w.probability), 2)] for s in seg for w in s.words]


def hear(job, out):
    import librosa
    import numpy as np
    import soundfile as sf
    import torch
    from demucs.apply import apply_model
    from demucs.hf import load_safetensors_model
    torch.set_num_threads(int(N))
    t, m, said = time.time(), load_safetensors_model(ROOT / "models/demucs/5c90dfd2.safetensors").eval(), {}
    for k in job["takes"]:
        x, sr = librosa.load(out / f"{k['name']}.wav", sr=m.samplerate, mono=False)
        x = torch.from_numpy(x)
        ref = x.mean(0)
        with torch.inference_mode():
            s = apply_model(m, ((x - ref.mean()) / ref.std())[None], shifts=0, split=True, overlap=.25, device="cpu")[0] * ref.std() + ref.mean()
        s = {n: v.numpy() for n, v in zip(m.sources, s)}
        sf.write(out / f"{k['name']}.voice.wav", s["vocals"].T, m.samplerate, subtype="PCM_24")
        y, r = librosa.load(out / f"{k['name']}.wav", sr=22050)
        tempo, b = librosa.beat.beat_track(y=y, sr=r, start_bpm=job["bpm"], units="time")
        said[k["name"]] = {"beats": [round(float(q), 3) for q in b], "seconds": round(x.shape[-1] / m.samplerate, 2)}
    told("separate", t)
    t = time.time()
    for n, e in ears():
        for k in job["takes"]:
            said[k["name"]][n] = listen(e, librosa.load(out / f"{k['name']}.voice.wav", sr=16000)[0])
        del e
    for n, v in said.items():
        (out / f"{n}.heard.json").write_text(json.dumps(v), encoding="utf-8")
    told("listen", t)


# ------------------------------------------------------------------ is it the right singer, and the right words?
GOOD, ALSO = .85, .6            # how much of a line the better and the other listener must have understood
MIN_LINES = 4


def letters(s):
    return re.sub(r"[^a-z]", "", s.lower())


def same(a, b):
    return difflib.SequenceMatcher(None, letters(a), letters(b), autojunk=False).ratio() if letters(a) and letters(b) else 0.0


def place(lines, heard):
    """The stretch of heard words that is most like each line, all in order: [(likeness, first second, last second) or None]."""
    n = len(heard)
    best = [[0.0] * (n + 1) for _ in range(len(lines) + 1)]
    how = {}
    for i in range(len(lines) - 1, -1, -1):
        size = len(lines[i].split())
        got = {}
        for a in range(n):
            for b in range(a + max(1, size - 2), min(n, a + size + 3) + 1):
                got[a, b] = same(" ".join(w[0] for w in heard[a:b]), lines[i])
        for p in range(n, -1, -1):
            best[i][p], how[i, p] = best[i + 1][p], None
            for (a, b), q in got.items():
                if a >= p and q >= .5 and q - .001 * (a - p) + best[i + 1][b] > best[i][p]:
                    best[i][p], how[i, p] = q - .001 * (a - p) + best[i + 1][b], (q, a, b)
    out, p = [], 0
    for i in range(len(lines)):
        x = how[i, p]
        out.append(None if x is None else (round(x[0], 2), heard[x[1]][1], heard[x[2] - 1][2]))
        p = p if x is None else x[2]
    return out


def likeness():
    """A small network that turns a voice into 256 numbers; the same person gives nearly the same ones."""
    import librosa
    import numpy as np
    import torch
    from safetensors.torch import load_file

    class Net(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.lstm, self.proj = torch.nn.LSTM(40, 256, 3, batch_first=True), torch.nn.Linear(256, 256)

        def forward(self, m):
            e = torch.relu(self.proj(self.lstm(m)[1][0][-1]))
            return e / e.norm(dim=1, keepdim=True)
    net = Net().eval()
    lost = net.load_state_dict(load_file(str(ROOT / "models/who/ve.safetensors")), strict=False)
    if lost.missing_keys:
        sys.exit("the voice model is not the expected one")
    mel = librosa.filters.mel(sr=16000, n_fft=400, n_mels=40, fmin=0, fmax=8000)

    def of(y):
        y = y / (np.sqrt((y ** 2).mean()) + 1e-9) * 10 ** (-27 / 20)
        q = librosa.feature.rms(y=y, frame_length=1600, hop_length=160)[0]
        y = np.concatenate([y[i * 160:(i + 1) * 160] for i in range(len(y) // 160) if q[i] > q.max() * .08])
        m = (mel @ (np.abs(librosa.stft(y, n_fft=400, hop_length=160)) ** 2)).T.astype("f4")
        with torch.inference_mode():
            e = net(torch.from_numpy(np.stack([m[a:a + 160] for a in range(0, max(1, len(m) - 159), 40)]))).numpy().mean(0)
        return e / np.linalg.norm(e)
    return of


def tune(y, sr):
    """The steps between sung notes and the time between them (a new key does not hide a copy), and the notes: (second, midi number, length)."""
    import librosa
    import numpy as np
    p, v, _ = librosa.pyin(y, fmin=75, fmax=900, sr=sr, frame_length=2048)
    q = librosa.feature.rms(y=y, frame_length=2048, hop_length=512)[0][:len(p)]
    m, h, notes, i = np.where(v & (q > q.max() * .07), librosa.hz_to_midi(np.where(p > 0, p, 440)), np.nan), 512 / sr, [], 0
    while i < len(m):
        if np.isnan(m[i]):
            i += 1
            continue
        k = i
        while k + 1 < len(m) and not np.isnan(m[k + 1]) and abs(m[k + 1] - np.median(m[i:k + 1])) < .7:
            k += 1
        if (k - i + 1) * h >= .09:
            notes.append((i * h, int(round(np.median(m[i:k + 1]))), (k - i + 1) * h))
        i = k + 1
    out = []
    for x in notes:
        if out and out[-1][1] == x[1] and x[0] - out[-1][0] - out[-1][2] < .05:
            out[-1] = (out[-1][0], x[1], x[0] + x[2] - out[-1][0])
        else:
            out.append(x)
    return [b[1] - a[1] for a, b in zip(out, out[1:])], [round(float(b[0] - a[0]), 3) for a, b in zip(out, out[1:])], out


def copied(a, b):
    """Refused: 7 equal steps in a row in the same rhythm, 10 whatever the rhythm, or 78 percent of the whole."""
    (s, t), (u, w) = a[:2], b[:2]

    def run(ok):
        prev, top = [0] * (len(u) + 1), 0
        for i in range(len(s)):
            cur = [0] * (len(u) + 1)
            for j in range(len(u)):
                cur[j + 1] = prev[j] + 1 if ok(i, j) else 0
            prev, top = cur, max(top, *cur)
        return top
    beat = lambda i, j: abs(math.log2(max(t[i], .05) / max(w[j], .05))) < .45
    D = [list(range(len(u) + 1))]
    for i in range(len(s)):
        D.append([i + 1])
        for j in range(len(u)):
            D[-1].append(min(D[i][j] + min(1, abs(s[i] - u[j]) / 3), D[i][j + 1] + 1, D[-1][j] + 1))
    return run(lambda i, j: s[i] == u[j] and beat(i, j)) >= 7 or run(lambda i, j: s[i] == u[j]) >= 10 or 1 - D[-1][-1] / max(len(s), len(u), 1) >= .78


def tempo(beats, bpm):
    """The take's own tempo: a straight line through its beats, if they are near what was asked for."""
    import numpy as np
    if len(beats) >= 16:
        v = 60 / np.polyfit(np.arange(len(beats)), beats, 1)[0]
        if abs(v / bpm - 1) <= .035:
            return round(float(v), 3)
    return float(bpm)


def starts(y, sr, a, before):
    """Where the voice really begins near second a: listeners are off by a tenth or two."""
    lo, hi, h = max(before, a - .3), min(a + .3, len(y) / sr - .03), int(.01 * sr)
    if hi - lo < .05:                           # the line before runs into this one, or the take is over
        return round(max(before, a), 3)
    import numpy as np
    e = np.array([np.sqrt((y[i:i + 2 * h] ** 2).mean()) for i in range(int(lo * sr), int(hi * sr), h)])
    top = np.percentile(np.abs(y), 99) * .5
    k = int(np.argmin(e[:max(1, int((a + .1 - lo) / .01))]))
    up = np.where(e[k:] > max(top * .12, e[k] * 2))[0]
    return round(lo + (k + int(up[0])) * .01, 3) if len(up) else a


def pick(job, out):
    import librosa
    import numpy as np
    import soundfile as sf
    t0, of, rows = time.time(), likeness(), []
    ref, _ = librosa.load(out.parent / "reference.wav", sr=16000)
    cut = int(job["split"] * 16000)
    whole, first, second = of(ref), of(ref[:cut]), of(ref[cut:])
    old = json.loads((out.parent / "songs.json").read_text(encoding="utf-8"))
    for k in job["takes"]:
        h = json.loads((out / f"{k['name']}.heard.json").read_text(encoding="utf-8"))
        x, sr = sf.read(out / f"{k['name']}.voice.wav", always_2d=True)
        y, y16 = x.mean(1), librosa.load(out / f"{k['name']}.voice.wav", sr=16000)[0]
        found, lines, before = [place(job["lines"], h[n]) for n in ("ear1", "ear2")], [], 0.0
        for i, words in enumerate(job["lines"]):
            two = [f[i] for f in found]
            if None in two or max(q[0] for q in two) < GOOD or min(q[0] for q in two) < ALSO or abs(two[0][1] - two[1][1]) > .6:
                continue
            a, b = starts(y, sr, sum(q[1] for q in two) / 2, before), max(q[2] for q in two)
            if not .7 <= b - a <= 7.5:
                continue
            lines.append({"n": i + 1, "from": round(max(before, a - .08), 3), "start": a, "end": round(b, 3), "to": round(min(len(y) / sr, b + .35), 3)})
            before = b
        for p, q in zip(lines, lines[1:]):      # no line may take the first breath of the next
            p["to"] = round(max(p["end"], min(p["to"], q["start"] - .04)), 3)
        lines = [q for q in lines if q["from"] <= q["start"] < q["end"] <= q["to"]]
        row = {"take": k["name"], "good": len(lines), "like": round(float(of(y16) @ whole), 3), "why": []}
        if len(lines) < min(MIN_LINES, len(job["lines"])):
            row["why"].append("words")
        if row["like"] < job["like"]:
            row["why"].append("another singer")
        if job["singer"] == "duet" and lines:
            part = lambda keep: np.concatenate([y16[int(q["start"] * 16000):int(q["end"] * 16000)] for q in lines if keep(q["n"])] or [np.zeros(1600)])
            v, c = part(lambda n: n <= job["verse"]), part(lambda n: n > job["verse"])
            if min(len(v), len(c)) < 24000 or of(v) @ first < of(v) @ second or of(c) @ second < of(c) @ first:
                row["why"].append("not the two voices")
            else:
                row["parts"] = [round(float(z), 3) for z in (of(v) @ first, of(v) @ second, of(c) @ first, of(c) @ second)]
        steps = tune(librosa.resample(y, orig_sr=sr, target_sr=22050), 22050)
        if len(steps[0]) < 9:
            row["why"].append("hardly any singing")
        elif any(copied(steps, (c["steps"], c["gaps"])) for c in old.values()):
            row["why"].append("a tune we had")
        rows.append((row, lines, steps, tempo(h["beats"], job["bpm"]), x, sr))
        print(json.dumps({**row, "bpm": rows[-1][3]}), flush=True)
    fine = [q for q in rows if not q[0]["why"]]
    told("pick", t0)
    if not fine:
        return 3
    row, lines, steps, bpm, x, sr = max(fine, key=lambda q: (q[0]["good"], q[0]["like"]))
    for q in lines:                             # what is sung, for whoever writes the chords under it: [seconds after the first word, midi number, length]
        q["notes"] = [[round(max(0.0, float(a - q["start"])), 2), m, round(float(d), 2)] for a, m, d in steps[2] if q["start"] - .1 <= a < q["end"]][:40]
    res = out.parent / "result"
    res.mkdir(exist_ok=True)
    sf.write(res / "take.wav", x, sr, subtype="PCM_16")
    (res / "voice.json").write_text(json.dumps({"singer": job["singer"], "bpm": bpm, "lines": lines, "steps": steps[0], "gaps": steps[1]}), encoding="utf-8")
    return 0


def mix(wav, folder):
    """Prints the numbers of the lines that got lost in the finished music, for music-render. Never the words."""
    import librosa
    own = {x["n"]: x["words"] for x in json.loads((folder / "voice/voice.json").read_text(encoding="utf-8"))["lines"]}
    y, lost = librosa.load(wav, sr=16000)[0], {}
    sung = json.loads((folder / "report.json").read_text(encoding="utf-8"))["sung"]
    for _, e in ears():
        w = listen(e, y)
        for i, x in enumerate(sung):
            near = [q[0] for q in w if q[2] > x["start"] - .3 and q[1] < x["end"] + .3]
            tries = [same(" ".join(near[a:b]), own[x["n"]]) for a in range(min(3, len(near))) for b in range(max(a + 1, len(near) - 2), len(near) + 1)]
            lost.setdefault(i, []).append(max(tries, default=0))
        del e
    bad = [i for i, q in lost.items() if max(q) < .8 or min(q) < .5]
    (folder / "heard.json").write_text(json.dumps({"lost": bad, "scores": {sung[i]["n"]: [round(z, 2) for z in q] for i, q in lost.items()}}), encoding="utf-8")
    print("lines understood in the music:", len(lost) - len(bad), "of", len(lost), flush=True)


if __name__ == "__main__":
    os.umask(0o022)
    what, given, folder = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    if what == "mix":
        mix(given, folder)
        sys.exit(0)
    work = json.loads(given.read_text(encoding="utf-8"))
    if os.environ.get("SONG_TAKES"):
        work["takes"] = work["takes"][slice(*map(int, os.environ["SONG_TAKES"].split(":")))]
    folder.mkdir(exist_ok=True)
    sys.exit({"plan": plan, "sing": sing, "decode": decode, "hear": hear, "pick": pick}[what](work, folder) or 0)
