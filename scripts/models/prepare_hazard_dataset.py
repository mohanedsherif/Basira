"""
Build a leak-free hazard-detection dataset from ROD (Real-Time Obstacle Detection dataset,
Amirkabir University of Technology, MIT licence, huggingface.co/datasets/Abtinzandi/Obstacle-Detection-Dataset-YOLO).

Why a new split: ROD merges 26 Roboflow collections. Roboflow exports augmented copies of one photo
as `<photo>.rf.<hash>`, and many sources are frames of one video or photos of one session. The
published train/valid/test split puts copies of the same photo on both sides (measured below and
written to the manifest), so scores on it would be inflated. Here every image is assigned to a
group, and whole groups go to one split:

  * same source photo        (name before `.rf.<hash>`)
  * same video               (`<video>_mp4-<frame>`)
  * same timestamped session (date and hour in the file name)
  * near-identical pixels    (64-bit difference hash within HAMMING_MAX bits), which catches
                             bursts and re-uploads under other names

Classes: only the walking hazards that COCO (the deployed YOLO11n) has no class for. Everything
COCO already covers (person, car, bus, chair...) is left to the COCO model and is background here,
so the specialist cannot learn to fire on it. The COCO model itself is never retrained, so it
cannot forget anything.

    python scripts/models/prepare_hazard_dataset.py --rod datasets/rod_raw --out datasets/basira_hazard

Outputs <out>/{train,val,test}/{images,labels}, <out>/data.yaml, <out>/manifest.json and
<out>/coco_overlap_test.json (ROD test boxes of classes COCO also has, for evaluating the COCO
model on the same pedestrian-view images).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

ROD_NAMES = ['Bike', 'Building', 'Car', 'Person', 'Stairs', 'Traffic sign', 'Electrical Pole', 'Road',
             'Motorcycle', 'Dustbin', 'Dog', 'Manhole', 'Tree', 'Guard rail', 'Pedestrian crosswalk',
             'Truck', 'Bus', 'Bench', 'Traffic Cone', 'Fire hydrant', 'Teraffic Barrel', 'Plant Pot',
             'Electrical Box', 'Chair', 'Bicycle Rack']

# ROD class -> BASIRA hazard label. Not included: Building, Road, Pedestrian crosswalk (not
# obstacles), Traffic sign (boxes are the sign plate, usually above head height), and every class
# COCO already has.
HAZARD_CLASSES = {
    'Stairs': 'stairs',
    'Electrical Pole': 'pole',
    'Manhole': 'manhole',
    'Guard rail': 'guard rail',
    'Dustbin': 'trash bin',
    'Traffic Cone': 'traffic cone',
    'Teraffic Barrel': 'traffic barrel',
    'Plant Pot': 'plant pot',
    'Electrical Box': 'electrical box',
    'Bicycle Rack': 'bicycle rack',
    'Tree': 'tree',
}
HAZARD_NAMES = list(dict.fromkeys(HAZARD_CLASSES.values()))

# ROD classes that COCO also has, for evaluating the COCO detector on the same test images.
COCO_OVERLAP = {'Person': 'person', 'Car': 'car', 'Bike': 'bicycle', 'Motorcycle': 'motorcycle',
                'Bus': 'bus', 'Truck': 'truck', 'Dog': 'dog', 'Bench': 'bench', 'Chair': 'chair',
                'Fire hydrant': 'fire hydrant'}

SPLITS = {'train': 0.75, 'val': 0.10, 'test': 0.15}
HAMMING_MAX = 6
ROD_SPLIT_DIR = {'train': 'train', 'valid': 'valid', 'test': 'test'}


def source_keys(old_stem):
    """Group keys derived from the original (pre-ROD) file name."""
    base = old_stem.split('.rf.')[0]
    keys = ['photo:' + base.lower()]
    video = re.match(r'^(.*?)[_-](mp4|mov|avi|mkv|webm|m4v)[-_]\d+', base, re.I)
    if video:
        keys.append('video:' + video.group(1).lower())
    stamp = re.search(r'(20\d\d)[-_]?(\d\d)[-_]?(\d\d)[-_T ]+(\d\d)', base)
    if stamp:
        keys.append('session:' + ''.join(stamp.groups()))
    return keys


def dhash(path):
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    small = cv2.resize(img, (9, 8), interpolation=cv2.INTER_AREA).astype(np.int16)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return int(np.packbits(bits).view('>u8')[0])


class UnionFind:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def popcount64(x):
    x = x - ((x >> np.uint64(1)) & np.uint64(0x5555555555555555))
    x = (x & np.uint64(0x3333333333333333)) + ((x >> np.uint64(2)) & np.uint64(0x3333333333333333))
    x = (x + (x >> np.uint64(4))) & np.uint64(0x0F0F0F0F0F0F0F0F)
    return (x * np.uint64(0x0101010101010101)) >> np.uint64(56)


def near_duplicate_pairs(hashes, max_bits=HAMMING_MAX, chunk=1024):
    h = np.array(hashes, dtype=np.uint64)
    pairs = []
    for start in range(0, len(h), chunk):
        block = h[start:start + chunk, None] ^ h[None, :]
        dist = popcount64(block)
        ii, jj = np.nonzero(dist <= max_bits)
        for i, j in zip(ii + start, jj):
            if i < j:
                pairs.append((int(i), int(j)))
    return pairs


def load_images(rod):
    rename = {}
    with open(rod / 'rename_map.csv', encoding='utf-8') as f:
        for r in csv.DictReader(f):
            rename[r['new_stem']] = (r['split'], r['old_stem'])
    images = []
    for rod_split in ('train', 'valid', 'test'):
        with open(rod / rod_split / 'metadata.csv', encoding='utf-8') as f:
            for r in csv.DictReader(f):
                stem = Path(r['file_name']).stem
                boxes = json.loads(r['bboxes_yolo']) if r.get('bboxes_yolo') else []
                images.append({
                    'stem': stem, 'rod_split': rod_split,
                    'path': rod / rod_split / r['file_name'],      # train is sharded: images/0/...
                    'old_stem': rename.get(stem, (rod_split, stem))[1],
                    'boxes': [(int(b['class_id']), float(b['x_center']), float(b['y_center']),
                               float(b['width']), float(b['height'])) for b in boxes],
                })
    return images


def assign_splits(groups, images, seed):
    """Whole groups to one split, balancing hazard-class box counts: each group goes to the split
    furthest below its target share for the group's rarest hazard class."""
    rng = random.Random(seed)
    totals = Counter()
    group_counts = {}
    for g, members in groups.items():
        c = Counter(HAZARD_CLASSES[ROD_NAMES[b[0]]] for i in members for b in images[i]['boxes']
                    if ROD_NAMES[b[0]] in HAZARD_CLASSES)
        group_counts[g] = c
        totals.update(c)
    order = list(groups)
    rng.shuffle(order)
    # Rare classes first, so they are spread before common ones fill the splits.
    order.sort(key=lambda g: min((totals[k] for k in group_counts[g]), default=10 ** 9))
    have = {s: Counter() for s in SPLITS}
    n_imgs = Counter()
    assignment = {}
    n_total = len(images)
    for g in order:
        c = group_counts[g]
        if c:
            rare = min(c, key=lambda k: totals[k])
            deficit = {s: SPLITS[s] * totals[rare] - have[s][rare] for s in SPLITS}
        else:   # background-only group: balance image counts
            deficit = {s: SPLITS[s] * n_total - n_imgs[s] for s in SPLITS}
        split = max(deficit, key=lambda s: (deficit[s], rng.random()))
        assignment[g] = split
        have[split].update(c)
        n_imgs[split] += len(groups[g])
    return assignment


def link_or_copy(src, dst):
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--rod', type=Path, default=Path('datasets/rod_raw'))
    ap.add_argument('--out', type=Path, default=Path('datasets/basira_hazard'))
    ap.add_argument('--seed', type=int, default=20261203)
    ap.add_argument('--hamming', type=int, default=HAMMING_MAX)
    args = ap.parse_args(argv)

    images = load_images(args.rod)
    missing = [im for im in images if not im['path'].is_file()]
    if missing:
        sys.exit(f'{len(missing)} images missing (first: {missing[0]["path"]}); finish the download first')
    print(f'{len(images)} images')

    uf = UnionFind(len(images))
    first = {}
    for i, im in enumerate(images):
        for key in source_keys(im['old_stem']):
            if key in first:
                uf.union(first[key], i)
            else:
                first[key] = i
    print('hashing...')
    hashes = [dhash(im['path']) for im in images]
    pairs = near_duplicate_pairs([h or 0 for h in hashes], args.hamming)
    # Constant images (all-black, all-white) hash alike without being duplicates.
    flat = {0, 0xFFFFFFFFFFFFFFFF}
    near = 0
    for i, j in pairs:
        if hashes[i] in flat or hashes[i] is None or hashes[j] is None:
            continue
        if uf.find(i) != uf.find(j):
            near += 1
        uf.union(i, j)
    groups = defaultdict(list)
    for i in range(len(images)):
        groups[uf.find(i)].append(i)
    print(f'{len(groups)} groups ({near} merges from near-identical pixels)')

    # How leaky is the published split? An image leaks if its group also has a train image.
    group_rod_splits = defaultdict(set)
    for g, members in groups.items():
        for i in members:
            group_rod_splits[g].add(images[i]['rod_split'])
    leak = {}
    for s in ('valid', 'test'):
        idx = [i for i, im in enumerate(images) if im['rod_split'] == s]
        n_leak = sum(1 for i in idx if 'train' in group_rod_splits[uf.find(i)])
        leak[s] = {'images': len(idx), 'leaking_into_train': n_leak, 'share': round(n_leak / len(idx), 4)}
    print('published split leakage:', leak)

    assignment = assign_splits(groups, images, args.seed)
    out = args.out
    if out.exists():
        shutil.rmtree(out)
    counts = {s: Counter() for s in SPLITS}
    n_images = Counter()
    background = Counter()
    hazard_index = {name: k for k, name in enumerate(HAZARD_NAMES)}
    coco_test = []
    split_of_image = {}
    for g, members in groups.items():
        split = assignment[g]
        for i in members:
            im = images[i]
            split_of_image[im['stem']] = split
            (out / split / 'images').mkdir(parents=True, exist_ok=True)
            (out / split / 'labels').mkdir(parents=True, exist_ok=True)
            link_or_copy(im['path'], out / split / 'images' / im['path'].name)
            lines = []
            for cls, xc, yc, w, h in im['boxes']:
                rod_name = ROD_NAMES[cls]
                if rod_name in HAZARD_CLASSES:
                    name = HAZARD_CLASSES[rod_name]
                    lines.append(f'{hazard_index[name]} {xc:.6f} {yc:.6f} {w:.6f} {h:.6f}')
                    counts[split][name] += 1
            (out / split / 'labels' / f'{im["stem"]}.txt').write_text('\n'.join(lines) + ('\n' if lines else ''))
            n_images[split] += 1
            background[split] += not lines
            if split == 'test':
                coco_boxes = [{'label': COCO_OVERLAP[ROD_NAMES[c]], 'xywhn': [xc, yc, w, h]}
                              for c, xc, yc, w, h in im['boxes'] if ROD_NAMES[c] in COCO_OVERLAP]
                if coco_boxes:
                    coco_test.append({'image': f'test/images/{im["path"].name}', 'boxes': coco_boxes,
                                      'labelled_classes': sorted({b['label'] for b in coco_boxes})})

    (out / 'data.yaml').write_text(
        f'path: {out.resolve().as_posix()}\ntrain: train/images\nval: val/images\ntest: test/images\n'
        f'nc: {len(HAZARD_NAMES)}\nnames: {json.dumps(HAZARD_NAMES)}\n')
    (out / 'coco_overlap_test.json').write_text(json.dumps(coco_test, indent=1))
    manifest = {
        'source': 'ROD-Dataset, huggingface.co/datasets/Abtinzandi/Obstacle-Detection-Dataset-YOLO (MIT)',
        'seed': args.seed, 'hamming_max_bits': args.hamming,
        'images': len(images), 'groups': len(groups), 'near_duplicate_merges': near,
        'published_split_leakage': leak,
        'classes': HAZARD_NAMES, 'rod_class_map': HAZARD_CLASSES,
        'split_images': dict(n_images), 'split_background_images': dict(background),
        'split_boxes': {s: dict(counts[s]) for s in SPLITS},
        'coco_overlap_test_images': len(coco_test),
    }
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    print(json.dumps({k: manifest[k] for k in ('groups', 'split_images', 'split_boxes')}, indent=1))


if __name__ == '__main__':
    main()
