"""Generate the scribe demo audio and reference transcripts (macOS only).

Uses the built-in ``say`` voices (Rishi/Aman/Tara for Indian English, Lekha
for Hindi) and ``afconvert``, then joins the turns into one 16 kHz mono WAV per
sample with short pauses between speakers.

    python -m backend.scripts.make_scribe_samples
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

SAMPLES_DIR = Path(__file__).resolve().parents[2] / "data" / "scribe_samples"
PAUSE_SECONDS = 0.6
RATE = 16000


def synthesize(text: str, voice: str, rate: int | None, out: Path) -> None:
    aiff = out.with_suffix(".aiff")
    cmd = ["say", "-v", voice, "-o", str(aiff)]
    if rate:
        cmd += ["-r", str(rate)]
    subprocess.run(cmd + [text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{RATE}", "-c", "1", str(aiff), str(out)],
                   check=True)
    aiff.unlink()


def main() -> None:
    if not shutil.which("say") or not shutil.which("afconvert"):
        raise SystemExit("This script needs macOS (say + afconvert). The generated files are committed.")
    meta = json.loads((SAMPLES_DIR / "samples.json").read_text())
    for sample in meta["samples"]:
        with tempfile.TemporaryDirectory() as tmp:
            parts = []
            for i, turn in enumerate(sample["turns"]):
                part = Path(tmp) / f"{i:02d}.wav"
                synthesize(turn["text"], turn["voice"], turn.get("rate"), part)
                parts.append(part)
            out = SAMPLES_DIR / f"{sample['id']}.wav"
            with wave.open(str(out), "wb") as dst:
                dst.setnchannels(1)
                dst.setsampwidth(2)
                dst.setframerate(RATE)
                silence = b"\x00\x00" * int(RATE * PAUSE_SECONDS)
                for part in parts:
                    with wave.open(str(part), "rb") as src:
                        dst.writeframes(src.readframes(src.getnframes()))
                    dst.writeframes(silence)
        transcript = "\n".join(t["text"] for t in sample["turns"])
        (SAMPLES_DIR / f"{sample['id']}.txt").write_text(transcript + "\n", encoding="utf-8")
        print(f"wrote {out.name} and {sample['id']}.txt")


if __name__ == "__main__":
    main()
