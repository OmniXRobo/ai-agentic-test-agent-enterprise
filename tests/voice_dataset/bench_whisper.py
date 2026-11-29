"""Latency and accuracy of a Faster-Whisper speech server script on the voice dataset recordings.

    python bench_whisper.py --server <whisper_server.py> --model <model dir> --audio <dir> [--language auto]
                            [--beam 5] [--threads 0] [--label old] [--json out.json] [--glob "*@175.wav"]

Starts the given server script exactly as SkyGuard starts it (its own process, 127.0.0.1), waits for the model,
sends every recording once to warm up nothing extra (the server warms itself), then each recording once and
records the wall time of the HTTP request as the application sees it.
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import statistics
import subprocess
import sys
import time
import unicodedata
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def post(url: str, wav: bytes, language: str) -> tuple[str, float]:
    b = uuid.uuid4().hex
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\n{language}\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"temperature\"\r\n\r\n0\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"s.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n").encode() + wav + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(url + "/inference", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as r:
        out = json.loads(r.read())
    return out.get("text", ""), (time.perf_counter() - t) * 1000


_AR_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", t or "").lower()
    t = re.sub(r"[ً-ْٰـ]", "", t).translate(_AR_FOLD)
    t = re.sub(r"[^\w\s]", " ", t)
    return " ".join(t.split())


def cer(ref: str, hyp: str) -> float:
    a, b = norm(ref).replace(" ", ""), norm(hyp).replace(" ", "")
    if not a:
        return 0.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return min(1.0, prev[-1] / len(a))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--language", default="auto")
    ap.add_argument("--beam", type=int, default=5)
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--extra", default="", help="more server arguments, space separated")
    ap.add_argument("--label", default="")
    ap.add_argument("--glob", default="*.wav")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    cases = {c["id"]: c for c in json.loads((HERE / "voice_commands.json").read_text(encoding="utf-8"))["cases"]}
    port = free_port()
    args = [sys.executable, "-s", a.server, "--model", a.model, "--port", str(port), "--language", a.language,
            "--beam-size", str(a.beam), "--threads", str(a.threads)] + a.extra.split()
    t0 = time.perf_counter()
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    try:
        while True:
            try:
                with urllib.request.urlopen(url + "/health", timeout=2) as r:
                    h = json.loads(r.read())
                if h.get("status") == "ok":
                    break
            except Exception:
                pass
            if proc.poll() is not None:
                raise SystemExit("server exited")
            time.sleep(0.2)
        ready_s = time.perf_counter() - t0
        rows = []
        for wav in sorted(Path(a.audio).glob(a.glob)):
            cid = wav.stem.split("@")[0]
            c = cases.get(cid)
            if not c:
                continue
            text, ms = post(url, wav.read_bytes(), a.language)
            dur = (wav.stat().st_size - 44) / 32000
            rows.append({"file": wav.name, "id": cid, "lang": c["lang"], "audio_s": round(dur, 2), "ms": round(ms),
                         "text": text, "cer": round(cer(c["text"], text), 3)})
        out = {"label": a.label, "server": a.server, "language": a.language, "beam": a.beam, "threads": a.threads,
               "extra": a.extra, "model_ready_s": round(ready_s, 1), "health": h, "rows": rows}
        for lang in ("en", "ar"):
            r = [x for x in rows if x["lang"] == lang]
            if r:
                ms = [x["ms"] for x in r]
                out[lang] = {"n": len(r), "median_ms": round(statistics.median(ms)), "p90_ms": round(sorted(ms)[int(0.9 * (len(ms) - 1))]),
                             "mean_cer": round(statistics.mean(x["cer"] for x in r), 3)}
        print(json.dumps({k: v for k, v in out.items() if k != "rows" and k != "health"}, ensure_ascii=False))
        if a.json:
            Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        proc.terminate()
        proc.wait(10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
