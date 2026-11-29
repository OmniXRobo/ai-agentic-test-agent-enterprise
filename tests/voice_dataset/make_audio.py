"""Make the voice benchmark recordings from voice_commands.json with espeak-ng (development PC only).

    python make_audio.py OUT_DIR [--noise] [--speeds 130,175,210]

Writes OUT_DIR/<id>@<speed>[_noise].wav (16 kHz mono 16-bit). Synthetic speech is only a stand-in for people:
it measures latency and routing fairly, but recognition accuracy on a real Gulf Arabic speaker will differ.
Recordings a person made can be dropped into the same folder with the same names instead.
"""
from __future__ import annotations

import argparse
import json
import random
import struct
import subprocess
import sys
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
AR_VOICE = "mb-ar1" if Path("/usr/share/mbrola/ar1").exists() else "ar"


def synth(text: str, lang: str, speed: int, out: Path) -> None:
    # Arabic: the MBROLA diphone voice (apt install mbrola-ar1) sounds far closer to a person than espeak's own
    voice = (AR_VOICE if lang == "ar" else "en-us")
    raw = out.with_suffix(".raw.wav")
    subprocess.run(["espeak-ng", "-v", voice, "-s", str(speed), "-w", str(raw), text], check=True)
    # espeak writes 22.05 kHz; resample to 16 kHz with linear interpolation (standard library only)
    with wave.open(str(raw)) as w:
        rate, n = w.getframerate(), w.getnframes()
        pcm = struct.unpack(f"<{n}h", w.readframes(n))
    raw.unlink()
    m = int(len(pcm) * 16000 / rate)
    res = []
    for i in range(m):
        x = i * rate / 16000
        j = int(x)
        a = pcm[min(j, len(pcm) - 1)]
        b = pcm[min(j + 1, len(pcm) - 1)]
        res.append(int(a + (b - a) * (x - j)))
    # 300 ms of quiet before and after, as a microphone recording has
    pad = [0] * 4800
    samples = pad + res + pad
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def add_noise(path: Path, out: Path, snr_db: float = 15.0) -> None:
    with wave.open(str(path)) as w:
        n = w.getnframes()
        pcm = struct.unpack(f"<{n}h", w.readframes(n))
    power = sum(s * s for s in pcm) / max(1, len(pcm))
    sigma = (power / (10 ** (snr_db / 10))) ** 0.5
    rnd = random.Random(7)
    noisy = [max(-32768, min(32767, int(s + rnd.gauss(0, sigma)))) for s in pcm]
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack(f"<{len(noisy)}h", *noisy))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--speeds", default="160")
    ap.add_argument("--noise", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cases = json.loads((HERE / "voice_commands.json").read_text(encoding="utf-8"))["cases"]
    for c in cases:
        if c.get("heard"):
            continue  # a misrecognition is a text, not something a person says
        for sp in [int(s) for s in a.speeds.split(",")]:
            p = out / f"{c['id']}@{sp}.wav"
            synth(c["text"], c["lang"], sp, p)
            if a.noise:
                add_noise(p, out / f"{c['id']}@{sp}_noise.wav")
    print(f"recordings in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
