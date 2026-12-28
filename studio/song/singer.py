"""Sings a few lines with the open song engine ACE-Step 1.5, on the processor, offline. One step a call, so memory is given back between them:
  singer.py plan   <job.json> <folder>     the small language model lays out the song
  singer.py sing   <job.json> <folder>     the singer
  singer.py decode <job.json> <folder>     from the model's form to sound: <take>.wav
  singer.py hear   <job.json> <folder>     the voice alone (<take>.voice.wav), what two listeners understand, and the beat: <take>.heard.json
job.json: caption, lyrics (list of lines), bpm, key, duration, takes [{"name", "seed"}]. Prints times and memory only, never words."""
import json
import os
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
    from demucs.pretrained import get_model
    torch.set_num_threads(int(N))
    t, m, said = time.time(), get_model("htdemucs_6s", repo=ROOT / "models/demucs"), {}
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


if __name__ == "__main__":
    os.umask(0o022)
    folder = Path(sys.argv[3]).resolve()
    {"plan": plan, "sing": sing, "decode": decode, "hear": hear}[sys.argv[1]](json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")), folder)
