"""Currency dataset preparation rules (scripts/models/prepare_currency_dataset.py) on tiny
generated images. These test the split rules only; they are not banknote data."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "models"))
import prepare_currency_dataset as P  # noqa: E402


def image(path, seed):
    rng = np.random.default_rng(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), (rng.random((48, 64, 3)) * 255).astype(np.uint8))


@pytest.fixture
def raw(tmp_path):
    root = tmp_path / "raw"
    seed = 0
    for cls in ("egp_50", "egp_100"):
        for note in range(4):
            for session in ("s1", "s2"):
                for k in range(3):
                    seed += 1
                    image(root / "own" / cls / f"n{note}__{session}" / f"{k}.jpg", seed)
    return root


def test_a_public_source_without_a_licence_is_refused(raw):
    image(raw / "public" / "someset" / "egp_50" / "a.jpg", 999)
    _, problems, _ = P.collect(raw)
    assert any("someset" in p and "licence" in p for p in problems)
    with pytest.raises(SystemExit, match="problems"):
        P.main(["--raw", str(raw), "--out", str(raw.parent / "out")])


def test_inventory_reports_gaps_against_the_plan(raw):
    result = P.main(["--raw", str(raw), "--inventory"])
    rows = {r["class"]: r for r in result["rows"]}
    assert rows["egp_50"]["notes"] == 4 and rows["egp_50"]["sessions"] == 2
    assert any("egp_50" in g and "physical notes" in g for g in result["gaps"])
    assert any("not_a_note" in g for g in result["gaps"])


def test_note_sessions_never_straddle_splits_and_public_is_train_only(raw):
    (raw / "SOURCES.csv").write_text("source,url,licence,approved_by,approved_on\n"
                                     "someset,https://example.invalid,CC BY 4.0,me,2026-12-16\n", encoding="utf-8")
    for k in range(3):
        image(raw / "public" / "someset" / "egp_100" / f"p{k}.jpg", 500 + k)
    out = raw.parent / "out"
    manifest = P.main(["--raw", str(raw), "--out", str(out)])
    assert manifest["public_in_val_or_test"] == 0
    assert manifest["cross_split_near_duplicates"] == 0
    splits_per_group = {}
    for f in manifest["files"]:
        splits_per_group.setdefault(f["group"], set()).add(f["split"])
    assert all(len(s) == 1 for s in splits_per_group.values())
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8"))["files"]


def test_a_near_duplicate_joins_the_group_of_its_original(raw):
    # The same picture filed under another note/session must not end up in a different split.
    src = raw / "own" / "egp_50" / "n0__s1" / "0.jpg"
    dup = raw / "own" / "egp_50" / "n3__s2" / "copy.jpg"
    dup.write_bytes(src.read_bytes())
    images, _, _ = P.collect(raw)
    hashes = [P.dhash(im["path"]) for im in images]
    groups = P.group_images(images, hashes, P.HAMMING_MAX)
    i = next(n for n, im in enumerate(images) if im["path"] == src)
    j = next(n for n, im in enumerate(images) if im["path"] == dup)
    assert any(i in m and j in m for m in groups.values())


def test_an_existing_output_is_never_overwritten(raw):
    out = raw.parent / "out"
    out.mkdir()
    with pytest.raises(SystemExit, match="exists"):
        P.main(["--raw", str(raw), "--out", str(out)])
