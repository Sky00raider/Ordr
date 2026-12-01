"""Time ElevenLabs text-to-speech models on the read-back (PRD v1.5 section 11D).

Uses the real ElevenLabsTts class (same request and OGG Opus path as the bot). Reads the
key and voice IDs from the given .env file and never prints them, nor any response body.

    PYTHONPATH=src python scripts/tts_check.py --env .env --out <dir outside the repo>
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

from dotenv import dotenv_values

from ordr.bot.tts import ElevenLabsTts, TtsError

MODELS = ("eleven_v3", "eleven_v4_turbo", "eleven_v3_conversational")
TEXTS = {
    "en": (
        "Amma, your list: Annapurna Whole Wheat Atta, 5 kilo. Kaveri Toned Milk, 1 litre. "
        "Total 345 rupees. Tap the green tick to confirm."
    ),
    "kn": (
        "ಅಮ್ಮ, ನಿಮ್ಮ ಪಟ್ಟಿ: ಅನ್ನಪೂರ್ಣ ಗೋಧಿ ಹಿಟ್ಟು, 5 ಕಿಲೋ. ಕಾವೇರಿ ಹಾಲು, 1 ಲೀಟರ್. "
        "ಒಟ್ಟು 345 ರೂಪಾಯಿ. ಖಚಿತಪಡಿಸಲು ಹಸಿರು ಗುರುತು ಒತ್ತಿ."
    ),
}


async def run(env: dict[str, str | None], out: Path) -> int:
    key = (env.get("ELEVENLABS_API_KEY") or "").strip()
    voices = {
        "en": env.get("ELEVENLABS_VOICE_EN") or "",
        "kn": env.get("ELEVENLABS_VOICE_KN") or "",
    }
    if not key or not any(v.strip() for v in voices.values()):
        print("no ElevenLabs key or voice ID in that .env; skipped")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    print(f"{'model':<26} {'lang':<4} {'ms':>6} {'bytes':>7}  result")
    for model in MODELS:
        speaker = ElevenLabsTts(api_key=key, voices=voices, model=model, timeout=60.0)
        try:
            for lang, text in TEXTS.items():
                start = time.perf_counter()
                try:
                    audio, _mime = await speaker.synthesize(text, lang)
                except TtsError as exc:  # status code only, never a body
                    ms = (time.perf_counter() - start) * 1000
                    print(f"{model:<26} {lang:<4} {ms:>6.0f} {'-':>7}  error: {exc}")
                    continue
                ms = (time.perf_counter() - start) * 1000
                path = out / f"{model}_{lang}.ogg"
                path.write_bytes(audio)
                ogg = "OggS" if audio.startswith(b"OggS") else "not OggS"
                print(f"{model:<26} {lang:<4} {ms:>6.0f} {len(audio):>7}  {ogg}  {path}")
        finally:
            await speaker.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", required=True, help="path to a .env with ElevenLabs settings")
    parser.add_argument("--out", required=True, help="folder for .ogg files, outside the repo")
    args = parser.parse_args(argv)
    return asyncio.run(run(dotenv_values(args.env), Path(args.out)))


if __name__ == "__main__":
    sys.exit(main())
