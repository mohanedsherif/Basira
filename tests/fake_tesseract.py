"""
A stand-in for the `tesseract` program, run as a real subprocess by the tests.

    --list-langs / --version   like Tesseract
    stdin stdout ... tsv       reads the image from stdin, prints FAKE_TESS_TSV (a file path)
FAKE_TESS_SLEEP=<seconds> makes recognition hang (timeout / cancellation tests);
FAKE_TESS_LANGS overrides the installed languages; FAKE_TESS_ARGS records the arguments.
"""

import os
import sys
import time

args = sys.argv[1:]
if "--list-langs" in args:
    langs = os.environ.get("FAKE_TESS_LANGS", "ara eng osd").split()
    print('List of available languages in "/usr/share/tesseract-ocr/5/tessdata/" (%d):' % len(langs))
    print("\n".join(langs))
    sys.exit(0)
if "--version" in args:
    print("tesseract 5.3.0 (fake)")
    sys.exit(0)

data = sys.stdin.buffer.read()
if not data.startswith(b"\x89PNG"):
    sys.stderr.write("Error: not a PNG on stdin\n")
    sys.exit(1)
if os.environ.get("FAKE_TESS_ARGS"):
    with open(os.environ["FAKE_TESS_ARGS"], "a", encoding="utf-8") as f:
        f.write(" ".join(args) + "\n")
time.sleep(float(os.environ.get("FAKE_TESS_SLEEP", "0")))
with open(os.environ["FAKE_TESS_TSV"], encoding="utf-8") as f:
    sys.stdout.buffer.write(f.read().encode("utf-8"))
