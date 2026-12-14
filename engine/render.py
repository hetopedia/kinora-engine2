#!/usr/bin/env python3
"""Kinora renderer: cinematic short from still images + narration + generated music.

Input: a JSON job file.
{
  "out": "/downloads/hs/gen/out/video.mp4",
  "workdir": "/downloads/hs/gen/work",
  "scenes": [{"image": "/path/a.png", "start": 0.0, "end": 2.52, "move": "in"}, ...],
  "narration": "/path/narration.wav",
  "title": null,   # optional; omitted = no burned-in text
  "end":   null,   # optional brand card; omitted = none
  "music": {"key": "Dm", "gain": 0.20}
}
"""
import json
import math
import os
import subprocess
import sys
import wave

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

W, H, FPS = 1920, 1080, 30
SR = 48000
HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(HERE, "fonts")


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(os.path.join(FONT_DIR, name), size)


def run(cmd, **kw):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    if p.returncode != 0:
        sys.stderr.write("CMD FAILED: %s\n%s\n" % (" ".join(map(str, cmd)), p.stderr.decode()[-4000:]))
        raise SystemExit(1)
    return p


# ---------------------------------------------------------------- overlays
def make_title(path, text, sub=None):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    size = 150 if len(text) <= 20 else (120 if len(text) <= 28 else 96)
    f = font("Amiri-Bold.ttf", size)
    cx, cy = W / 2, H / 2 - 40
    # soft dark halo so the title reads over bright skies
    _scrim(img, cx, cy + 30, 700, 230, strength=120)
    for dy, blur, alpha in ((5, 24, 220), (2, 9, 190)):
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).text((cx, cy + dy), text, font=f, fill=(0, 0, 0, alpha),
                                    anchor="mm", direction="rtl", language="ar")
        img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(blur)))
    d = ImageDraw.Draw(img)
    d.text((cx, cy), text, font=f, fill=(255, 248, 236, 255), anchor="mm", direction="rtl", language="ar")
    bb = d.textbbox((cx, cy), text, font=f, anchor="mm", direction="rtl", language="ar")
    lw = int((bb[2] - bb[0]) * 0.5)
    ly = bb[3] + 52
    d.line([(W / 2 - lw / 2, ly), (W / 2 + lw / 2, ly)], fill=(255, 240, 220, 140), width=3)
    if sub:
        fs = font("Cairo.ttf", 36)
        d.text((cx, ly + 46), sub, font=fs, fill=(255, 245, 232, 200), anchor="mm")
    img.save(path)


def make_caption(path, text, width=1500):
    """lower-third caption: readable over any frame"""
    f = font("Amiri-Bold.ttf", 62)
    pad = 34
    tmp = Image.new("RGBA", (10, 10))
    d0 = ImageDraw.Draw(tmp)
    bb = d0.textbbox((0, 0), text, font=f, anchor="mm", direction="rtl", language="ar")
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    bw, bh = min(W - 120, tw + pad * 2), th + pad * 2
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = W / 2, H - 150
    box = [cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2]
    d.rounded_rectangle(box, radius=18, fill=(0, 0, 0, 130))
    d.text((cx, cy), text, font=f, fill=(255, 250, 242, 255), anchor="mm", direction="rtl", language="ar")
    img.save(path)


def _scrim(img, cx, cy, rx, ry, strength=120):
    """soft elliptical dark scrim to keep light text legible over bright skies"""
    lay = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(lay)
    steps = 26
    for i in range(steps, 0, -1):
        a = strength * (i / steps) ** 2.2
        d.ellipse([cx - rx * i / steps, cy - ry * i / steps, cx + rx * i / steps, cy + ry * i / steps],
                  fill=int(a))
    lay = lay.filter(ImageFilter.GaussianBlur(40))
    black = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    img.alpha_composite(Image.composite(black, Image.new("RGBA", (W, H), (0, 0, 0, 0)), lay))


def make_end(path, text, brand):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    f = font("Amiri-Regular.ttf", 108)
    cx, cy = W / 2, H / 2 - 30
    _scrim(img, cx, cy + 40, 720, 260, strength=150)
    for dy, blur, alpha in ((6, 26, 235), (2, 10, 200)):
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(sh).text((cx, cy + dy), text, font=f, fill=(0, 0, 0, alpha),
                                anchor="mm", direction="rtl", language="ar")
        img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(blur)))
    d = ImageDraw.Draw(img)
    d.text((cx, cy), text, font=f, fill=(255, 251, 245, 255), anchor="mm", direction="rtl", language="ar")
    if brand:
        fb = font("Cairo.ttf", 46)
        d.text((cx, cy + 128), brand, font=fb, fill=(255, 246, 234, 235), anchor="mm")
    img.save(path)


# ---------------------------------------------------------------- music
def adsr(n, a, r):
    env = np.ones(n, dtype=np.float32)
    a = max(1, int(a * SR))
    r = max(1, int(r * SR))
    env[:a] = np.linspace(0, 1, a) ** 1.6
    env[-r:] = np.linspace(1, 0, r) ** 1.8
    return env


def note(freq, dur, amp=0.2, detune=0.002, harm=(1.0, 0.5, 0.28, 0.14, 0.07), atk=1.6, rel=2.2):
    n = int(dur * SR)
    t = np.arange(n, dtype=np.float32) / SR
    out = np.zeros(n, dtype=np.float32)
    for k, h in enumerate(harm, start=1):
        vib = 1.0 + 0.0015 * np.sin(2 * np.pi * (0.17 + 0.03 * k) * t)
        for sgn in (-1, 1):
            f = freq * k * (1 + sgn * detune)
            out += h * np.sin(2 * np.pi * f * t * vib + sgn * 0.7)
    out /= (len(harm) * 2)
    return out * amp * adsr(n, atk, rel)


def lowpass(x, cutoff):
    # one-pole
    a = math.exp(-2 * math.pi * cutoff / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = (1 - a) * x[i] + a * acc
        y[i] = acc
    return y


def reverb(x, decay=1.7, mix=0.32):
    n = int(decay * SR)
    rng = np.random.default_rng(7)
    ir = rng.standard_normal(n).astype(np.float32) * np.exp(-np.linspace(0, 6, n))
    ir[: int(0.02 * SR)] = 0
    ir /= np.max(np.abs(ir))
    n2 = 1 << (len(x) + len(ir) - 1).bit_length()
    wet = np.fft.irfft(np.fft.rfft(x, n2) * np.fft.rfft(ir, n2), n2)[: len(x)].astype(np.float32)
    wet /= max(1e-6, np.max(np.abs(wet)))
    return (1 - mix) * x + mix * wet


NOTE_FREQ = {
    "D2": 73.42, "F2": 87.31, "A2": 110.00, "Bb2": 116.54, "C3": 130.81, "D3": 146.83,
    "E3": 164.81, "F3": 174.61, "G3": 196.00, "A3": 220.00, "Bb3": 233.08, "C4": 261.63,
    "D4": 293.66, "E4": 329.63, "F4": 349.23, "G4": 392.00, "A4": 440.00, "D5": 587.33,
    "A5": 880.00, "F5": 698.46,
}


def synth_music(dur, path):
    """Slow minor-key pad bed: Dm - Bb - F - C, drone, shimmer."""
    n = int((dur + 1.0) * SR)
    buf = np.zeros(n, dtype=np.float32)
    chords = [("D3", "F3", "A3"), ("Bb2", "D3", "F3"), ("F2", "A2", "C3"), ("C3", "E3", "G3")]
    seg = dur / len(chords)
    for i, ch in enumerate(chords):
        start = int(i * seg * SR)
        length = seg * 1.9  # overlap between chords
        for name in ch:
            piece = note(NOTE_FREQ[name], length, amp=0.16, atk=2.4, rel=3.0)
            end = min(n, start + len(piece))
            buf[start:end] += piece[: end - start]
    # low drone
    d = note(NOTE_FREQ["D2"], dur + 1.0, amp=0.16, harm=(1.0, 0.25, 0.08), atk=3.0, rel=4.0)
    buf[: len(d)] += d[: n]
    # high shimmer, very quiet
    for name, ph in (("D5", 0.0), ("A5", 1.3)):
        s = note(NOTE_FREQ[name], dur + 1.0, amp=0.022, harm=(1.0, 0.1), atk=4.0, rel=5.0)
        t = np.arange(len(s), dtype=np.float32) / SR
        s *= (0.55 + 0.45 * np.sin(2 * np.pi * 0.06 * t + ph))
        buf[: len(s)] += s[: n]
    buf = lowpass(buf, 4200)
    buf = reverb(buf, decay=1.9, mix=0.34)
    # gentle fade in / out
    fi, fo = int(1.6 * SR), int(2.6 * SR)
    buf[:fi] *= np.linspace(0, 1, fi) ** 1.4
    buf[-fo:] *= np.linspace(1, 0, fo) ** 1.6
    buf = buf / max(1e-9, np.max(np.abs(buf))) * 0.72
    pcm = (buf * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


# ---------------------------------------------------------------- video
MOVES = {
    "in":    ("1+0.10*on/{n}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "out":   ("1.12-0.10*on/{n}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
    "left":  ("1.10", "(iw-iw/zoom)*(1-on/{n})", "ih/2-(ih/zoom/2)"),
    "right": ("1.10", "(iw-iw/zoom)*(on/{n})", "ih/2-(ih/zoom/2)"),
    "up":    ("1.10", "iw/2-(iw/zoom/2)", "(ih-ih/zoom)*(1-on/{n})"),
    "down":  ("1.10", "iw/2-(iw/zoom/2)", "(ih-ih/zoom)*(on/{n})"),
}


def build_clip(image, dur, move, out_path, size=(1920, 1080), preset="veryfast"):
    frames = max(2, int(round(dur * FPS)))
    W, H = size
    z, x, y = MOVES.get(move, MOVES["in"])
    zf = z.format(n=frames)
    xf = x.format(n=frames)
    yf = y.format(n=frames)
    src = f"{max(W, 1280)}:{max(H, 720)}"
    vf = (
        f"scale={src}:flags=bilinear,"
        f"zoompan=z='{zf}':x='{xf}':y='{yf}':d={frames}:s={W}x{H}:fps={FPS},"
        "setsar=1"
    )
    run([
        "ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", image,
        "-vf", vf, "-frames:v", str(frames), "-r", str(FPS),
        "-c:v", "libx264", "-preset", preset, "-crf", "18", "-pix_fmt", "yuv420p",
        out_path,
    ])


def main(job_path):
    job = json.load(open(job_path, encoding="utf-8"))
    work = job["workdir"]
    os.makedirs(work, exist_ok=True)
    scenes = job["scenes"]
    total = max(s["end"] for s in scenes)
    xf = 0.5  # crossfade length

    # 1. clips (each extended by the crossfade so the timeline stays exact)
    phase = sys.argv[2] if len(sys.argv) > 2 else "all"
    clips = []
    for i, sc in enumerate(scenes):
        d = sc["end"] - sc["start"]
        pad = xf if i < len(scenes) - 1 else 0.0
        p = os.path.join(work, f"clip{i:02d}.mp4")
        if phase != "assemble":
            build_clip(sc["image"], d + pad, sc.get("move", "in"), p)
        clips.append((p, d, pad))
        print(f"clip {i} {sc['image']} {d + pad:.2f}s", flush=True)

    # 2. crossfade chain
    inputs = []
    for p, _, _ in clips:
        inputs += ["-i", p]
    filt = []
    prev = "[0:v]"
    offset = 0.0
    for i in range(1, len(clips)):
        offset += clips[i - 1][1]
        lab = f"[v{i}]"
        filt.append(f"{prev}[{i}:v]xfade=transition=fade:duration={xf}:offset={offset:.3f}{lab}")
        prev = lab
    grade = (
        "eq=contrast=1.05:saturation=1.04:brightness=-0.008,"
        "unsharp=5:5:0.35:5:5:0.0,"
        "vignette=PI/5,"
        "noise=alls=4:allf=t"
    )
    filt.append(f"{prev}{grade}[vg]")

    # 3. overlays
    extra_inputs = []
    idx = len(clips)
    ov = "[vg]"
    for key, maker in (("title", make_title), ("end", make_end)):
        spec = job.get(key)
        if not spec:
            continue
        png = os.path.join(work, f"{key}.png")
        if key == "title":
            make_title(png, spec["text"], spec.get("sub"))
        else:
            make_end(png, spec["text"], spec.get("brand"))
        extra_inputs += ["-loop", "1", "-i", png]
        st, en = spec["at"], spec["until"]
        fade = min(0.8, (en - st) / 3)
        filt.append(
            f"[{idx}:v]format=rgba,fade=t=in:st=0:d={fade:.2f}:alpha=1,"
            f"fade=t=out:st={en - st - fade:.2f}:d={fade:.2f}:alpha=1,"
            f"trim=duration={en - st:.2f},setpts=PTS-STARTPTS+{st}/TB[o{idx}]"
        )
        filt.append(f"{ov}[o{idx}]overlay=0:0:enable='between(t,{st},{en})'[vx{idx}]")
        ov = f"[vx{idx}]"
        idx += 1

    # 4. audio
    narr = job["narration"]
    music = os.path.join(work, "music.wav")
    synth_music(total, music)
    mgain = job.get("music", {}).get("gain", 0.20)
    filt.append(f"[{idx}:a]aresample={SR},aformat=channel_layouts=stereo[na]")
    filt.append(f"[{idx + 1}:a]aresample={SR},aformat=channel_layouts=stereo,volume={mgain}[ma0]")
    filt.append("[na]asplit=2[n1][n2]")
    filt.append("[ma0][n1]sidechaincompress=threshold=0.05:ratio=6:attack=25:release=420:makeup=1[ma]")
    filt.append(
        f"[n2][ma]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
        f"afade=t=out:st={total - 1.2:.2f}:d=1.2,loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
    )
    inputs += extra_inputs + ["-i", narr, "-i", music]

    out = job["out"]
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error"] + inputs + [
        "-filter_complex", ";".join(filt),
        "-map", ov, "-map", "[aout]",
        "-t", f"{total:.3f}", "-r", str(FPS),
        "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SR),
        "-movflags", "+faststart", out,
    ]
    run(cmd)
    print("OK", out, os.path.getsize(out))


if __name__ == "__main__":
    main(sys.argv[1])
