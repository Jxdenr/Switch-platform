"""Make the IVR library's audio with free natural (neural) voices: python scripts/make_ivr_library_audio.py

Uses edge-tts (Microsoft Edge's free read-aloud voices). Writes voice/library_audio/<key>.mp3 for every
clip in voice/library.py, skipping files that are already there unless --all is given (and redoing any
whose words or voice changed, tracked in voice/library_audio/made.json). Needs internet, so it runs in
the "Make IVR library audio" GitHub job rather than on the switch.
"""
import asyncio
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import edge_tts

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("library", ROOT / "voice" / "library.py")
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
OUT = ROOT / "voice" / "library_audio"


async def make(key, voice, text):
    path = OUT / f"{key}.mp3"
    # A touch slower than normal reads better down a phone line.
    await edge_tts.Communicate(text, voice, rate="-5%").save(str(path))
    if path.stat().st_size < 2000:
        raise SystemExit(f"{key}: audio looks empty")
    return path


async def main(redo_all):
    OUT.mkdir(exist_ok=True)
    made_file = OUT / "made.json"
    made = json.loads(made_file.read_text()) if made_file.exists() else {}
    wanted = set()
    for key, voice, text in library.clips():
        wanted.add(key)
        stamp = hashlib.sha256(f"{voice}|{text}".encode()).hexdigest()[:16]
        if not redo_all and made.get(key) == stamp and (OUT / f"{key}.mp3").exists():
            continue
        for attempt in range(4):
            try:
                await make(key, voice, text)
                break
            except Exception as e:  # the free service sometimes drops a request
                if attempt == 3:
                    raise
                print(f"{key}: retrying after {e!r}")
                await asyncio.sleep(3 * (attempt + 1))
        made[key] = stamp
        print(f"made {key} ({voice})")
    for old in OUT.glob("*.mp3"):
        if old.stem not in wanted:
            old.unlink()
            made.pop(old.stem, None)
    made_file.write_text(json.dumps(dict(sorted(made.items())), indent=1) + "\n")


if __name__ == "__main__":
    asyncio.run(main("--all" in sys.argv))
