"""
How long from an alert being raised until its audio starts, on this machine.

Plays nothing audible: audio goes to a null player, so this measures queueing and synthesis,
not the sound device. Cached phrases are the normal case; uncached shows the first-use cost.

    python scripts/benchmarks/benchmark_voice.py --out benchmarks/results/voice_x86
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=30)
    ap.add_argument("--out", default="benchmarks/results/voice")
    args = ap.parse_args()

    os.environ["BASIRA_TTS_ENGINE"] = "auto"
    os.environ["BASIRA_AUDIO_OUTPUT"] = "null"
    from basira.config import Config
    from basira.speech import phrases
    from basira.speech.tts import build_engines
    from basira.speech.voice import VoiceEngine
    from basira.inference.metrics import latency_summary
    from basira.utils.performance_monitor import collect_environment

    Config.TTS_ENGINE, Config.AUDIO_OUTPUT = "auto", "null"
    cache = tempfile.mkdtemp(prefix="basira_voice_")
    Config.AUDIO_CACHE_DIR = cache
    report = {"host": collect_environment()["host_label"],
              "engines": [e.name for e in build_engines()], "results": {}}

    for lang, voice_name in (("en", Config.VOICE_EN), ("ar", Config.VOICE_AR)):
        Config.LANGUAGE = lang
        voice = VoiceEngine()
        voice.start()
        for engine in voice._engines:
            if hasattr(engine, "warm"):
                engine.warm()
        pair = phrases.danger_phrase("car")

        def timed(say):
            before = len(voice.start_latency_ms)
            started = time.perf_counter()
            say()
            while voice.spoken_count + voice.failed_count == getattr(timed, "done", 0):
                time.sleep(0.001)
            timed.done = voice.spoken_count + voice.failed_count
            return (time.perf_counter() - started) * 1000 if len(voice.start_latency_ms) > before else None

        timed.done = 0
        uncached = []
        for i in range(args.runs):
            text = f"Test sentence number {i}, obstacle on your left"
            value = timed(lambda: voice.say(text, f"جملة اختبار رقم {i}، عائق على يسارك", "danger"))
            if value:
                uncached.append(value)
        voice.say(*pair, "danger")
        time.sleep(1.5)
        cached = []
        for _ in range(args.runs):
            value = timed(lambda: voice.say(*pair, "danger"))
            if value:
                cached.append(value)
        report["results"][lang] = {"cached_ms": latency_summary(cached), "uncached_ms": latency_summary(uncached),
                                   "status": {k: v for k, v in voice.status().items() if k != "start_latency_ms"}}
        print(lang, f"cached median {report['results'][lang]['cached_ms']['median_ms']:.1f} ms, "
                    f"uncached median {report['results'][lang]['uncached_ms']['median_ms']:.1f} ms", flush=True)
        voice.stop()

    shutil.rmtree(cache, ignore_errors=True)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "voice_latency.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"Results: {out / 'voice_latency.json'}")


if __name__ == "__main__":
    main()
