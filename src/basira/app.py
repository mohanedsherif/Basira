"""
Smart Glasses for Visually Impaired — Phase 1
Main entry point
"""

from .core.detector import DetectorThread
from .core.streamer import StreamerThread
from .core.voice import VoiceEngine
from .core.display import DisplayLoop
from .config import Config


def main():
    print("=" * 50)
    print("  Smart Glasses — Phase 1 Starting...")
    print(f"  Stream : {Config.STREAM_URL}")
    print(f"  Language: {Config.LANGUAGE}")
    print(f"  Features: Color + Emotion + Currency + Danger Zone")
    print("=" * 50)

    voice   = VoiceEngine()
    stream  = StreamerThread(Config.STREAM_URL)
    detect  = DetectorThread(stream, voice)
    display = DisplayLoop(stream, detect, voice)

    stream.start()
    detect.start()
    voice.start()

    print("Press Q to quit | S for scene summary | M to mute\n")
    display.run()   # blocks until Q pressed

    stream.stop()
    detect.stop()
    voice.stop()
    print("Stopped.")


if __name__ == "__main__":
    main()
