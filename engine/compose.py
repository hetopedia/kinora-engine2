#!/usr/bin/env python3
"""Kinora zero-cost video composer.

prompt -> narration script -> stills from our shot bank -> narration audio
-> cinematic mp4. Everything runs on our own machine: Piper for voice,
numpy for music, ffmpeg for the edit. No paid model, no third-party video API.

usage:
  compose.py prepare <prompt> [--voice male|female|none|recording] [--recording FILE]
                               [--lines-file F] [--out DIR]
  compose.py clips   <DIR>
  compose.py finish  <DIR>
"""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import render as R  # noqa: E402

BANK = json.load(open(os.path.join(HERE, "bank.json"), encoding="utf-8"))
ARZ_VOICES = {"male": "arzcs_male", "female": "arzcs_female"}

SCRIPTS = [
    ["هنا، أول ما النور يطلع، المكان بيصحى من تاني.",
     "كل تفصيلة صغيرة فيها حكاية… وحكاية مستنية اللي يشوفها.",
     "الوقت بيمشي، والمشهد بيفضل.",
     "وفجأة كل حاجة بتبان أوضح مما كانت.",
     "وهنا بيبدأ بكرة."],
    ["في المكان ده، الهدوء ليه صوت.",
     "النور بيتغيّر على مهله، والضل بيرسم اللي إحنا مش بنقوله.",
     "وبعدين كل حاجة بترجع لأصلها… ويفضل الأثر.",
     "لحظة واحدة كفاية عشان تحس بالمكان.",
     "والمشهد بيفضل في الذاكرة."],
    ["لحظة واحدة تكفي عشان تشوف اللي ورا المشهد.",
     "البلد بتتنفس، والناس بتعدّي، والحكاية بتكبر.",
     "مش المهم إحنا واقفين فين، المهم إحنا شايفين إيه.",
     "ده المكان… وده بكرة."],
]


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ themes
def short_title(prompt, limit=30):
    """عنوان قصير عند حد كلمة، مش نص مقطوع في النص"""
    words, out = prompt.strip().split(), []
    for w in words:
        if len(" ".join(out + [w])) > limit:
            break
        out.append(w)
    return " ".join(out) if out else prompt[:limit]


def pick_theme(prompt):
    """Score every theme by keyword hits; fall back to the default theme."""
    text = prompt.lower()
    scores = {}
    for name, t in BANK["themes"].items():
        s = 0.0
        for kw in t["ar"] + t["en"]:
            k = kw.lower()
            if k and k in text:
                s += 2.0 if len(k) > 4 else 1.4
        scores[name] = s
    best = max(scores, key=scores.get)
    if scores[best] <= 0:
        return BANK["default_theme"], scores
    return best, scores


def shots_for(theme, n):
    shots = [os.path.join(HERE, "bank", f) for f in BANK["themes"][theme]["shots"]]
    shots = [s for s in shots if os.path.exists(s)]
    if not shots:
        return []
    out = []
    for i in range(n):
        out.append(shots[i % len(shots)])
    return out



# ------------------------------------------------------- prompt stills (Workers AI)
IMAGE_API = os.environ.get("KINORA_IMAGE_API", "").rstrip("/")
IMAGE_KEY = os.environ.get("KINORA_IMAGE_KEY", "")
STILLS_MAX = int(os.environ.get("KINORA_STILLS_MAX", "4") or 6)

# لقطات مقترحة لكل مشهد، عشان كل صورة تخدم السطر اللي بتتقال
SCENE_CUES = [
    "wide establishing shot, cinematic lighting, 35mm film look",
    "close detail shot, shallow depth of field, warm light",
    "aerial view, golden hour, soft haze",
    "low angle shot, dramatic sky, film grain",
    "medium shot of the place, evening light, quiet mood",
    "detail of texture and light, muted color grade",
    "wide landscape, long shadows, cinematic still",
    "intimate corner of the scene, soft window light",
]


def _post_json(url, payload, timeout=120):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"content-type": "application/json",
                                          "user-agent": "kinora-engine/1.0",
                                          "x-relay-key": IMAGE_KEY})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def still_dims(quality):
    """أبعاد الصورة المولّدة حسب الجودة — مربّعات 512 بتحدد التكلفة"""
    return {"480p": (1024, 576), "720p": (1280, 720), "1080p": (1536, 864)}.get(quality, (1024, 576))


def generated_shots(prompt, outdir, n, quality="720p"):
    """توليد أول n لقطة من الوصف نفسه. بترجع (paths, reason) — reason فاضي لو تمام."""
    if not IMAGE_API or not IMAGE_KEY:
        return [], "not_configured"
    if STILLS_MAX <= 0:
        return [], "disabled"
    want = min(int(n), STILLS_MAX)
    paths = []
    for i in range(want):
        q = "%s, %s" % (prompt, SCENE_CUES[i % len(SCENE_CUES)])
        try:
            w, h = still_dims(quality)
            out = _post_json(IMAGE_API + "/api/internal/image",
                             {"prompt": q, "steps": 4, "width": w, "height": h})
        except Exception as e:  # noqa: BLE001
            body = ""
            try:
                body = e.read().decode()[:200]
            except Exception:
                pass
            log("  image", i, "failed:", str(e)[:80], body)
            quota_hit = ("quota_exhausted" in body or "4006" in body
                         or "daily free allocation" in body or " 429" in " " + str(e))
            reason = "quota" if quota_hit else "error"
            return paths, reason
        b64 = out.get("image")
        if not b64:
            log("  image", i, "no image in response")
            return paths, "error"
        path = os.path.join(outdir, "gen%d.jpg" % i)
        with open(path, "wb") as f:
            f.write(base64.b64decode(b64))
        paths.append(path)
        log("  image", i, "ok", os.path.getsize(path), "bytes")
    return paths, ""


def stills_for(prompt, outdir, theme, n, quality="720p"):
    """لقطات الفيديو: من الوصف الأول، وبنك اللقطات بس كـ fallback."""
    gen, reason = generated_shots(prompt, outdir, n, quality)
    bank = shots_for(theme, n)
    images = list(gen[:n])
    while len(images) < n and bank:
        images.append(bank[len(images) % len(bank)])
    status = {"generated": len(gen), "bank": n - len(gen), "reason": reason or "ok"}
    with open(os.path.join(outdir, "images.json"), "w", encoding="utf-8") as f:
        json.dump(status, f)
    log("IMAGES gen=%d bank=%d reason=%s" % (status["generated"], status["bank"], status["reason"]))
    return images


# ------------------------------------------------------------------ audio
def say_batch(jobs):
    """jobs: [{"text","voice","out"}] -> rendered by one long-lived Egyptian TTS process."""
    import json as _json
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        _json.dump(jobs, f, ensure_ascii=False)
    p = subprocess.run([sys.executable, os.path.join(HERE, "say_arz.py"), path],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise SystemExit("tts failed: " + p.stderr.decode()[-3000:])
    os.unlink(path)
    for j in jobs:
        log("  " + os.path.basename(j["out"]), round(probe_duration(j["out"]), 2), j["text"][:44])


def probe_duration(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", path], stdout=subprocess.PIPE)
    return float(p.stdout.decode().strip())


def read_wav(path):
    with wave.open(path, "rb") as w:
        sr = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() == 2:
            data = data.reshape(-1, 2).mean(axis=1).astype(np.int16)
    return sr, data


def write_wav(path, sr, data):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(data.astype(np.int16).tobytes())
    return path


def concat_audio(parts, gap_s, out):
    chunks, sr = [], None
    for i, p in enumerate(parts):
        sr, data = read_wav(p)
        chunks.append(data)
        if i < len(parts) - 1:
            chunks.append(np.zeros(int(gap_s * sr), dtype=np.int16))
    return write_wav(out, sr, np.concatenate(chunks))


def split_on_silence(path, min_gap=0.55, noise="-35dB"):
    """Return [(start, end)] of speech runs, used to time scenes to a recording."""
    p = subprocess.run(["ffmpeg", "-hide_banner", "-i", path, "-af",
                        f"silencedetect=noise={noise}:d={min_gap}", "-f", "null", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    txt = p.stdout.decode()
    starts = [float(m) for m in re.findall(r"silence_start: ([\d.]+)", txt)]
    ends = [float(m) for m in re.findall(r"silence_end: ([\d.]+)", txt)]
    dur = probe_duration(path)
    # speech runs = between a silence_end and the next silence_start
    runs, t = [], 0.0
    for s, e in zip(starts, ends + [None]):
        if e is not None:
            if e - t > 0.35:
                runs.append((t, e))
            t = e
    if dur - t > 0.35:
        runs.append((t, dur))
    return runs or [(0.0, dur)]


# ------------------------------------------------------------------ prepare
def prepare(prompt, outdir, voice="male", recording=None, lines=None, captions=False, seconds=30, quality="720p"):
    os.makedirs(outdir, exist_ok=True)
    h = int(hashlib.sha1(prompt.encode()).hexdigest(), 16)
    theme, scores = pick_theme(prompt)
    log("theme:", theme, {k: round(v, 1) for k, v in scores.items() if v})
    target = max(15, min(180, int(seconds or 30)))
    if not lines:
        # نجمع نص أطول شوية من المطلوب، وبعدين نختار منه لحد ما نوصل للمدة
        pool, i = [], 0
        while len(pool) < 26:
            v = SCRIPTS[(h + i) % len(SCRIPTS)]
            for l in v:
                pool.append(l)
            i += 1
        lines = pool

    if voice == "recording":
        if not recording or not os.path.exists(recording):
            raise SystemExit("recording file missing")
        narr = os.path.join(outdir, "narration.wav")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", recording,
                        "-ac", "1", "-ar", "24000", narr], check=True)
        runs = split_on_silence(narr)
        log("recording segments:", len(runs))
        n_scenes = max(3, min(len(runs), 8))
        # merge runs down to n_scenes evenly if there are many
        if len(runs) > n_scenes:
            step = len(runs) / n_scenes
            runs = [(runs[int(i * step)][0], runs[min(len(runs) - 1, int((i + 1) * step))][1])
                    for i in range(n_scenes)]
        cuts = runs
        ndur = probe_duration(narr)
    elif voice == "none":
        narr = None
        n_scenes = min(len(lines), 6)
        per = 3.4
        cuts = [(0.8 + i * per, 0.8 + (i + 1) * per) for i in range(n_scenes)]
        ndur = cuts[-1][1]
    else:
        # نولّد مجموعة سطور مرة واحدة (عملية واحدة للموديل)، وبعدين نختار اللي يوصل للمدة
        pool_n = min(len(lines), 26)
        pool_files = [os.path.join(outdir, f"line{i}.wav") for i in range(pool_n)]
        say_batch([{"text": lines[i], "voice": ARZ_VOICES.get(voice, "arzcs_male"), "out": pool_files[i]}
                   for i in range(pool_n)])
        durs = [probe_duration(f) for f in pool_files]
        GAP = 0.55
        parts, chosen, acc = [], [], 0.0
        for i in range(pool_n):
            if acc >= target - 1.2:
                break
            if chosen and acc + durs[i] + GAP > target + 1.0:
                break
            chosen.append(i)
            parts.append(pool_files[i])
            acc += durs[i] + GAP
        lines = [lines[i] for i in chosen]
        narr = concat_audio(parts, GAP, os.path.join(outdir, "narration.wav"))
        ndur = probe_duration(narr)
        # one scene per line, cut at the gap between lines
        cuts, t = [], 0.0
        for i, p in enumerate(parts):
            d = probe_duration(p)
            cuts.append((t, t + d))
            t += d + (0.55 if i < len(parts) - 1 else 0)
        n_scenes = len(cuts)

    log("narration", round(ndur, 2), "scenes", n_scenes)

    images = stills_for(prompt, outdir, theme, n_scenes, quality)
    if len(images) < n_scenes:
        raise SystemExit("shot bank missing images for " + theme)
    log("shots:", [os.path.basename(i) for i in images])

    lead, tail = 0.7, 1.2
    moves = ["in", "left", "in", "right", "out", "in", "left", "out"]
    scenes = []
    for i, (s, e) in enumerate(cuts):
        scenes.append({"image": images[i], "start": round(s + lead, 3),
                       "end": round(e + lead, 3), "move": moves[i % len(moves)]})
    total = round(scenes[-1]["end"] + tail, 3)
    # الطول اللي المستخدم اختاره: نمدد المشاهد بعد التعليق لحد ما نوصل للهدف
    target = max(15, min(180, int(seconds or 30)))
    i = 0
    while total < target - 1.2 and i < 60:
        d = min(6.5, target - total)
        if d < 1.2:
            break
        scenes.append({"image": images[(len(scenes)) % len(images)],
                       "start": round(total, 3), "end": round(total + d, 3),
                       "move": moves[(len(scenes)) % len(moves)]})
        total = round(total + d, 3)
        i += 1
    scenes[-1]["end"] = total

    job = {
        "out": os.path.join(outdir, "video.mp4"),
        "workdir": os.path.join(outdir, "work"),
        "narration": narr,
        "scenes": scenes,
        "music": {"gain": 0.20 if narr else 0.34},
        "quality": quality,
        "voice": voice,
        "theme": theme,
    }
    if captions:
        # النص مكتوب على الشاشة: مستقل عن اختيار الصوت
        caps = []
        for i in range(n_scenes):
            text = lines[i] if i < len(lines) else ""
            if not text:
                continue
            start = round(cuts[i][0] + lead + 0.15, 2)
            end = round(cuts[i][1] + lead - 0.15, 2)
            if end - start < 1.0:
                end = start + 1.0
            caps.append({"text": text, "start": start, "end": end})
        job["captions"] = caps
    jp = os.path.join(outdir, "job.json")
    json.dump(job, open(jp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    log("job", jp, "video", total)
    return jp


def main():
    args = sys.argv[1:]
    cmd = args[0]
    if cmd == "prepare":
        prompt = args[1]
        voice, recording, lines = "male", None, None
        if "--voice" in args:
            voice = args[args.index("--voice") + 1]
        if "--recording" in args:
            recording = args[args.index("--recording") + 1]
        captions = "--captions" in args
        seconds = 30
        quality = "720p"
        if "--quality" in args:
            quality = args[args.index("--quality") + 1]
        if "--seconds" in args:
            seconds = int(args[args.index("--seconds") + 1])
        if "--lines-file" in args:
            lines = [l.strip() for l in open(args[args.index("--lines-file") + 1], encoding="utf-8") if l.strip()]
        outdir = os.path.join(HERE, "out", hashlib.sha1((prompt + voice + str(seconds) + quality).encode()).hexdigest()[:10])
        prepare(prompt, outdir, voice, recording, lines, captions, seconds, quality)
        print("DIR", outdir)
    elif cmd in ("clips", "finish"):
        outdir = args[1]
        job = json.load(open(os.path.join(outdir, "job.json"), encoding="utf-8"))
        if cmd == "clips":
            os.makedirs(job["workdir"], exist_ok=True)
            xf = 0.5
            size = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080)}.get(job.get("quality", "720p"), (1280, 720))
            for i, sc in enumerate(job["scenes"]):
                d = sc["end"] - sc["start"]
                pad = xf if i < len(job["scenes"]) - 1 else 0.0
                out = os.path.join(job["workdir"], f"clip{i:02d}.mp4")
                if os.path.exists(out):
                    print("clip", i, "cached", flush=True)
                    continue
                R.build_clip(sc["image"], d + pad, sc.get("move", "in"), out, size=size, preset="ultrafast")
                print("clip", i, flush=True)
        else:
            for phase in ("passA", "passB"):
                subprocess.run([sys.executable, os.path.join(HERE, "assemble.py"), phase,
                                os.path.join(outdir, "job.json")], check=True)
    else:
        raise SystemExit("usage: compose.py prepare|clips|finish")


if __name__ == "__main__":
    main()
