# Basira — Release Manifest

Generated from commit `01b4d70` (`01b4d70613e0f2bc9c33d775aab29554610fa46a`, branch `pi-migration-baseline`) by `scripts/deploy/build_release.py --edition core --archive`. Core archive: `dist/basira-core-01b4d70.tar.gz`, 135,588,524 bytes, SHA-256 `957fced907cc1c28e0568ca28ea0cd19755d2abdc20a402c535696183d7dc688` (116 files; model files identical to the earlier `c25ccfb` build). Inside the archive, `RELEASE_MANIFEST.json` lists the exact Python pins per OS and the SHA-256 of every file. The Full edition is not built for this deployment. Model checksums depend only on file contents; app checksums are regenerated on every build and verified on the Pi by `deploy_pi.sh` and `verify_pi.sh`.

> Nothing has been transferred to the Raspberry Pi yet.

## Summary

| Edition | Profile | App files | App size | Model files | Model size | Python pins (Bookworm / Trixie) |
|---|---|---|---|---|---|---|
| core | `basira-core` | 105 | 620 KB | 10 | 140.6 MB | 47 / 47 |
| full (figures from the earlier `aa23ef6+dirty` build; not rebuilt) | `basira-full` | 103 | 572 KB | 18 | 535.8 MB | 70 / 70 + easyocr 1.7.2 (--no-deps) |

## Models

Every file below is verified with SHA-256 on the Pi. **Mandatory** means `build_release.py` refuses to build that edition without it.

| File | Bytes | Feature | Mandatory | core | full | SHA-256 |
|---|---|---|---|---|---|---|
| `exported/yolo11n/yolo11n_416_ncnn_model/metadata.yaml` | 1,581 | object detection (production, BASIRA_MODEL_PATH) | yes | ✓ | ✓ | `16971807e48cc9ab665e19ae97f7e426772b0dc7437294fb4033b320d8e43005` |
| `exported/yolo11n/yolo11n_416_ncnn_model/model.ncnn.param` | 22,711 | object detection (production, BASIRA_MODEL_PATH) | yes | ✓ | ✓ | `1bbfb090664754d6656c0b929777e45102aa03f920a088da3811b3ed86ed5534` |
| `exported/yolo11n/yolo11n_416_ncnn_model/model.ncnn.bin` | 10,507,932 | object detection (production, BASIRA_MODEL_PATH) | yes | ✓ | ✓ | `619e1f7263b1dec5e0647e6fabe25757fcd85a8f68ee721f55eb9e961af54d08` |
| `exported/yolo11n/yolo11n_320_ncnn_model/metadata.yaml` | 1,581 | object detection (fallback, BASIRA_FALLBACK_MODEL_PATH) | yes | ✓ | ✓ | `343dfbdf13f555222500dc7cac41546599e63f0159ee5b4e3596d5d561f97546` |
| `exported/yolo11n/yolo11n_320_ncnn_model/model.ncnn.param` | 22,711 | object detection (fallback, BASIRA_FALLBACK_MODEL_PATH) | yes | ✓ | ✓ | `c11546d47158550bedbabe2126a3904f07a07c156c0e5cd04b5ddc04887f9fd5` |
| `exported/yolo11n/yolo11n_320_ncnn_model/model.ncnn.bin` | 10,490,544 | object detection (fallback, BASIRA_FALLBACK_MODEL_PATH) | yes | ✓ | ✓ | `7cc9cf4a4a431642c912e2b583c0d25de262299ab04b140004e1a6caa4901d1c` |
| `piper/en_US-lessac-medium.onnx` | 63,201,294 | offline English voice | yes | ✓ | ✓ | `5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f` |
| `piper/en_US-lessac-medium.onnx.json` | 4,885 | offline English voice | yes | ✓ | ✓ | `efe19c417bed055f2d69908248c6ba650fa135bc868b0e6abb3da181dab690a0` |
| `piper/ar_JO-kareem-medium.onnx` | 63,201,294 | offline Arabic voice | yes | ✓ | ✓ | `9e95cab07b679da603bba17c4dec7ab3111320571964ee95c0379603c086491e` |
| `piper/ar_JO-kareem-medium.onnx.json` | 5,024 | offline Arabic voice | yes | ✓ | ✓ | `ea6d9b9d9076dbdb6bf5c98c6a141ef154959d2359709b37855727964e7d6c4d` |
| `easyocr/craft_mlt_25k.pth` | 83,152,330 | OCR (text detection + Arabic/English recognition) | yes | — | ✓ | `4a5efbfb48b4081100544e75e1e2b57f8de3d84f213004b14b85fd4b3748db17` |
| `easyocr/arabic.pth` | 215,400,714 | OCR (text detection + Arabic/English recognition) | yes | — | ✓ | `2a9afd42c374deb98aed0b53c9b77d75e1d00d4e0501f3b0276c54190c89b1a8` |
| `face_detection_yunet_2023mar.onnx` | 232,589 | face recognition | yes | — | ✓ | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |
| `face_recognition_sface_2021dec.onnx` | 38,696,353 | face recognition | yes | — | ✓ | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` |
| `midas_v21_small_256.tflite` | 66,338,288 | depth estimation (LiteRT; feature off until validated) | yes | — | ✓ | `93d871071edff1218973ce25ee27ce95ccd20450c70a55e1b89efa3f5a772cdd` |
| `exported/yolo11n/yolo11n_224_ncnn_model/metadata.yaml` | 1,581 | validation only: speed comparison in run_pi_validation.sh | no | — | ✓ | `7a1272fa52cc7e836cc2da3e03bd050383cbac782ca7d49ede0030224f29d89a` |
| `exported/yolo11n/yolo11n_224_ncnn_model/model.ncnn.param` | 22,702 | validation only: speed comparison in run_pi_validation.sh | no | — | ✓ | `ec73b79447a843104179079aba91d492f541750de848b2586cd862637febd6d2` |
| `exported/yolo11n/yolo11n_224_ncnn_model/model.ncnn.bin` | 10,477,692 | validation only: speed comparison in run_pi_validation.sh | no | — | ✓ | `84c559cfd568a59b2577991d8bfa3ccc87f1076991ef3e0d8764930874477a1b` |

## Not shipped (stay on the PC)

| Item | Why |
|---|---|
| `models/yolo11n.pt` | No Pi profile loads it; the NCNN 320 model is the fallback |
| `models/midas_v21_small_256.onnx` | Duplicate of the `.tflite`; only needed if LiteRT fails on the Pi |
| `models/yolo26n.pt`, `models/exported/yolo26n/` | Evaluated, not adopted |
| `models/exported/yolo11n/*.onnx`, `*_int8.onnx` | Benchmarks only; INT8 rejected for accuracy |
| `*_ncnn_model/model_ncnn.py` | Example script written by the exporter |
| `.venv/` (3.9 GB) | Windows CPython with CUDA torch; the Pi builds its own aarch64 venv |
| `mobile/` incl. `node_modules` (293 MB) | Runs on the phone |
| `hardware/` | ESP32 firmware, flashed separately |
| `datasets/` (447 MB), `benchmarks/results/` | Development data and measurements |
| `.env`, faces, SOS database | Secrets and personal data; `.env` is created on the Pi, data is migrated only with `--migrate-data` and consent |
| `prototypes/`, `docs/report/`, caches | Not part of the runtime |

## Application files (core and full are identical)

Top-level groups in `app/` with file counts:

| Path | Files |
|---|---|
| `.env.example` | 1 |
| `README.md` | 1 |
| `RELEASE` | 1 |
| `config` | 5 |
| `deployment` | 5 |
| `docs` | 1 |
| `pyproject.toml` | 1 |
| `requirements-pi.txt` | 1 |
| `requirements.txt` | 1 |
| `scripts/benchmarks` | 6 |
| `scripts/deploy` | 10 |
| `scripts/evaluation` | 6 |
| `src/basira` | 5 |
| `src/basira/api` | 2 |
| `src/basira/camera` | 4 |
| `src/basira/control` | 5 |
| `src/basira/inference` | 4 |
| `src/basira/perception` | 11 |
| `src/basira/services` | 2 |
| `src/basira/speech` | 4 |
| `src/basira/tools` | 3 |
| `src/basira/utils` | 2 |
| `tests` | 22 |

