#!/usr/bin/env python3
"""Batch Egyptian-Arabic narration with the packaged tiny-voca voice.

Loads the model once, then synthesises every line in the job list.

usage: say_arz.py <jobs.json>
jobs.json: [{"text": "...", "voice": "arzcs_male"|"arzcs_female", "out": "/path.wav", "speed": 1.0}]
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TTS = os.path.abspath(os.environ.get("KINORA_TTS_DIR", os.path.join(HERE, "..", "kinora-egyptian-tts")))
sys.path.insert(0, TTS)

import soundfile as sf  # noqa: E402
from speak import load_model, speak  # noqa: E402

PEAK = 0.9


def main():
    jobs = json.load(open(sys.argv[1], encoding="utf-8"))
    model = load_model()
    for j in jobs:
        audio = speak(model, j["text"], j.get("voice", "arzcs_male"), speed=j.get("speed", 1.0))
        peak = float(abs(audio).max()) or 1.0
        sf.write(j["out"], audio * (PEAK / peak), 24000)
        print("said", j["out"], round(len(audio) / 24000, 2), flush=True)


if __name__ == "__main__":
    main()
