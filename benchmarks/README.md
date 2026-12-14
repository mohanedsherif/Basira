# BASIRA benchmarks

Methodology, commands and interpretation: [docs/raspberry_pi_optimization.md](../docs/raspberry_pi_optimization.md).

Each folder in `results/` is one benchmark session and always contains `environment.json`.
Folders measured on a development PC say `NOT A RASPBERRY PI` in every summary. Never
quote those numbers as Raspberry Pi performance.

| Folder | Host | Contents |
|---|---|---|
| `results/accuracy_*_x86/` | Windows 11 x86-64 PC (not a Pi) | ground truth on 2,000 held-out COCO val2017 images. Accuracy only |
| `results/speed_x86/` | Windows 11 x86-64 PC (not a Pi) | inference speed. Speed only |
| `results/speed_gpu_x86/` | Windows 11 x86-64 PC (not a Pi) | PyTorch CPU and CUDA speed. Speed only |
| `results/depth_x86/` | Windows 11 x86-64 PC (not a Pi) | MiDaS speed and stability |
| `results/quality_dev_x86/` | Windows 11 x86-64 PC (not a Pi) | older run on COCO128. Those images are from the training split, so its mAP figures overstate accuracy |
| `results/dev_x86_windows/` | Windows 11 x86-64 PC (not a Pi) | per-image detections from an older run; its summary files were not kept |
| Raspberry Pi | **pending** | produced by `scripts/deploy/run_pi_validation.sh` on the device |

Files per model benchmark: `benchmark_results.csv` / `.json`, `benchmark_summary.md`,
`environment.json`, `detections/` (per-image outputs for consistency checks) and
`soak_*.csv` for sustained runs.
