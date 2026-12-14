#!/usr/bin/env python3
"""Kinora two-pass assembler (keeps each pass short enough for a 2-minute window).

usage: assemble.py passA|passB <job.json>
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import render as R  # noqa: E402

XF = 0.5


def run(cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        sys.stderr.write(p.stderr.decode()[-3000:])
        raise SystemExit(1)


QUALITY = {
    "480p": (854, 480, "ultrafast", "veryfast", "27"),
    "720p": (1280, 720, "ultrafast", "veryfast", "23"),
    "1080p": (1920, 1080, "ultrafast", "veryfast", "20"),
}


def q(job):
    return QUALITY.get(job.get("quality", "720p"), QUALITY["720p"])


def pass_a(job):
    work = job["workdir"]
    scenes = job["scenes"]
    total = scenes[-1]["end"]
    inputs = []
    for i in range(len(scenes)):
        inputs += ["-i", os.path.join(work, f"clip{i:02d}.mp4")]
    filt, prev, off = [], "[0:v]", 0.0
    for i in range(1, len(scenes)):
        off += scenes[i - 1]["end"] - scenes[i - 1]["start"]
        lab = f"[v{i}]"
        filt.append(f"{prev}[{i}:v]xfade=transition=fade:duration={XF}:offset={off:.3f}{lab}")
        prev = lab
    filt.append(f"{prev}eq=contrast=1.05:saturation=1.04:brightness=-0.008,vignette=PI/5,format=yuv420p[vout]")
    run(["ffmpeg", "-y", "-loglevel", "error"] + inputs + [
        "-filter_complex", ";".join(filt), "-map", "[vout]", "-t", f"{total:.3f}", "-r", str(R.FPS),
        "-s", f"{q(job)[0]}x{q(job)[1]}",
        "-c:v", "libx264", "-preset", q(job)[2], "-crf", "16", "-pix_fmt", "yuv420p",
        os.path.join(work, "passA.mp4")])
    print("passA ok", total)


def pass_b(job):
    work = job["workdir"]
    total = job["scenes"][-1]["end"]
    title = job.get("title")
    end = job.get("end")
    R.make_title(os.path.join(work, "title.png"), title["text"], title.get("sub")) if title else None
    R.make_end(os.path.join(work, "end.png"), end["text"], end.get("brand")) if end else None

    inputs = ["-i", os.path.join(work, "passA.mp4")]
    filt, ov, idx = [], "[0:v]", 1
    if title:
        inputs += ["-loop", "1", "-i", os.path.join(work, "title.png")]
        st, en = title["at"], title["until"]
        fade = min(0.7, (en - st) / 3)
        filt.append(f"[{idx}:v]scale={q(job)[0]}:{q(job)[1]},format=rgba,fade=t=in:st=0:d={fade:.2f}:alpha=1,"
                    f"fade=t=out:st={en - st - fade:.2f}:d={fade:.2f}:alpha=1,"
                    f"trim=duration={en - st:.2f},setpts=PTS-STARTPTS+{st}/TB[t{idx}]")
        filt.append(f"{ov}[t{idx}]overlay=0:0:enable='between(t,{st},{en})'[vx{idx}]")
        ov = f"[vx{idx}]"
        idx += 1
    if end:
        inputs += ["-loop", "1", "-i", os.path.join(work, "end.png")]
        st, en = end["at"], end["until"]
        fade = min(0.8, (en - st) / 3)
        filt.append(f"[{idx}:v]scale={q(job)[0]}:{q(job)[1]},format=rgba,fade=t=in:st=0:d={fade:.2f}:alpha=1,"
                    f"fade=t=out:st={en - st - fade:.2f}:d={fade:.2f}:alpha=1,"
                    f"trim=duration={en - st:.2f},setpts=PTS-STARTPTS+{st}/TB[t{idx}]")
        filt.append(f"{ov}[t{idx}]overlay=0:0:enable='between(t,{st},{en})'[vx{idx}]")
        ov = f"[vx{idx}]"
        idx += 1

    for ci, cap in enumerate(job.get("captions") or []):
        png = os.path.join(work, f"cap{ci}.png")
        R.make_caption(png, cap["text"])
        inputs += ["-loop", "1", "-i", png]
        st, en = cap["start"], cap["end"]
        fade = min(0.35, (en - st) / 4)
        filt.append(f"[{idx}:v]scale={q(job)[0]}:{q(job)[1]},format=rgba,fade=t=in:st=0:d={fade:.2f}:alpha=1,"
                    f"fade=t=out:st={en - st - fade:.2f}:d={fade:.2f}:alpha=1,"
                    f"trim=duration={en - st:.2f},setpts=PTS-STARTPTS+{st}/TB[c{idx}]")
        filt.append(f"{ov}[c{idx}]overlay=0:0:enable='between(t,{st},{en})'[vx{idx}]")
        ov = f"[vx{idx}]"
        idx += 1

    music = os.path.join(work, "music.wav")
    if not os.path.exists(music):
        R.synth_music(total, music)
    mgain = job.get("music", {}).get("gain", 0.20)
    ni = idx
    if job.get("narration"):
        inputs += ["-i", job["narration"], "-i", music]
        filt.append(f"[{ni}:a]aresample=48000,aformat=channel_layouts=stereo[na]")
        filt.append(f"[{ni + 1}:a]aresample=48000,aformat=channel_layouts=stereo,volume={mgain}[ma0]")
        filt.append("[na]asplit=2[n1][n2]")
        filt.append("[ma0][n1]sidechaincompress=threshold=0.05:ratio=6:attack=25:release=420[ma]")
        filt.append(f"[n2][ma]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                    f"apad,atrim=0:{total:.3f},"
                    f"afade=t=out:st={total - 1.2:.2f}:d=1.2,loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
    else:
        inputs += ["-i", music]
        filt.append(f"[{ni}:a]aresample=48000,aformat=channel_layouts=stereo,volume={mgain},"
                    f"apad,atrim=0:{total:.3f},"
                    f"afade=t=out:st={total - 1.6:.2f}:d=1.6,loudnorm=I=-18:TP=-1.5:LRA=11[aout]")

    out = job["out"]
    os.makedirs(os.path.dirname(out), exist_ok=True)
    run(["ffmpeg", "-y", "-loglevel", "error"] + inputs + [
        "-filter_complex", ";".join(filt), "-map", (ov if ov != "[0:v]" else "0:v"), "-map", "[aout]",
        "-t", f"{total:.3f}", "-r", str(R.FPS),
        "-s", f"{q(job)[0]}x{q(job)[1]}",
        "-c:v", "libx264", "-preset", q(job)[3], "-crf", q(job)[4], "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", out])
    print("passB ok", out, os.path.getsize(out))


if __name__ == "__main__":
    job = json.load(open(sys.argv[2], encoding="utf-8"))
    {"passA": pass_a, "passB": pass_b}[sys.argv[1]](job)
