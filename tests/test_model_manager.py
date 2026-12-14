"""Unit tests: format detection, path validation, backend selection, runtime checks."""

import importlib.util

import pytest

from basira.inference import model_manager as mm
from basira.inference.model_manager import (
    MissingRuntimeError, ModelLoadError, UnsupportedModelFormat,
    detect_format, normalize_backend, validate_model_path,
)


@pytest.mark.parametrize("name, fmt", [
    ("yolo11n.pt", "pytorch"),
    ("yolo11n_224.onnx", "onnx"),
    ("YOLO.ONNX", "onnx"),
    ("yolo11n_224_int8.tflite", "litert"),
    ("model.ncnn.param", "ncnn"),
])
def test_detect_format_by_suffix(tmp_path, name, fmt):
    assert detect_format(tmp_path / name) == fmt


def test_detect_format_ncnn_directory(tmp_path):
    d = tmp_path / "yolo11n_224_ncnn_model"
    d.mkdir()
    (d / "model.ncnn.param").write_text("x")
    (d / "model.ncnn.bin").write_bytes(b"x")
    assert detect_format(d) == "ncnn"


def test_detect_format_rejects_unknown(tmp_path):
    with pytest.raises(UnsupportedModelFormat):
        detect_format(tmp_path / "model.engine")
    with pytest.raises(UnsupportedModelFormat):
        detect_format(tmp_path / "m_edgetpu.tflite")
    empty = tmp_path / "empty_dir"
    empty.mkdir()
    with pytest.raises(UnsupportedModelFormat):
        detect_format(empty)


@pytest.mark.parametrize("alias, expected", [
    ("auto", "auto"), ("", "auto"), (None, "auto"), ("PT", "pytorch"), ("torch", "pytorch"),
    ("onnxruntime", "onnx"), ("tflite", "litert"), ("LiteRT", "litert"), ("ncnn", "ncnn"),
])
def test_normalize_backend(alias, expected):
    assert normalize_backend(alias) == expected


def test_normalize_backend_rejects_unknown():
    with pytest.raises(UnsupportedModelFormat):
        normalize_backend("tensorrt")


def test_validate_missing_file(tmp_path):
    with pytest.raises(ModelLoadError, match="not found"):
        validate_model_path(tmp_path / "nope.pt", "pytorch")


def test_validate_truncated_file(tmp_path):
    p = tmp_path / "tiny.onnx"
    p.write_bytes(b"\x00" * 10)
    with pytest.raises(ModelLoadError, match="truncated or corrupt"):
        validate_model_path(p, "onnx")


def test_validate_corrupt_pytorch_header(tmp_path):
    p = tmp_path / "bad.pt"
    p.write_bytes(b"NOTAZIP" + b"\x00" * 4096)
    with pytest.raises(ModelLoadError, match="zip header"):
        validate_model_path(p, "pytorch")


def test_validate_corrupt_tflite_magic(tmp_path):
    p = tmp_path / "bad.tflite"
    p.write_bytes(b"\x00" * 4096)
    with pytest.raises(ModelLoadError, match="flatbuffer"):
        validate_model_path(p, "litert")


def _ncnn_dir(tmp_path, name="m_ncnn_model", metadata=True, weights=True):
    d = tmp_path / name
    d.mkdir()
    (d / "model.ncnn.param").write_text("7767517")
    if weights:
        (d / "model.ncnn.bin").write_bytes(b"\x00" * 16)
    if metadata:
        (d / "metadata.yaml").write_text("names: {0: person}")
    return d


def test_validate_ncnn_ok(tmp_path):
    d = _ncnn_dir(tmp_path)
    assert validate_model_path(d, "ncnn") == d
    assert validate_model_path(d / "model.ncnn.param", "ncnn") == d


def test_validate_ncnn_requires_weights_name_and_metadata(tmp_path):
    with pytest.raises(ModelLoadError, match="weights missing"):
        validate_model_path(_ncnn_dir(tmp_path, "a_ncnn_model", weights=False), "ncnn")
    with pytest.raises(ModelLoadError, match="_ncnn_model"):
        validate_model_path(_ncnn_dir(tmp_path, "renamed"), "ncnn")
    with pytest.raises(ModelLoadError, match="metadata.yaml"):
        validate_model_path(_ncnn_dir(tmp_path, "b_ncnn_model", metadata=False), "ncnn")


def test_missing_runtime_reports_install_hint(monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(mm.importlib.util, "find_spec",
                        lambda name, *a: None if name == "ai_edge_litert" else real(name, *a))
    with pytest.raises(MissingRuntimeError, match="pip install ai-edge-litert"):
        mm.check_runtime("litert")


def test_backend_mismatch_is_rejected(pt_model):
    mgr = mm.ModelManager(warmup_runs=1, logger=lambda *_: None)
    with pytest.raises(UnsupportedModelFormat, match="BASIRA_MODEL_BACKEND=onnx"):
        mgr._load_one(pt_model, "onnx")


def test_thread_settings_survive_ultralytics_reset(pt_model):
    """Ultralytics resets torch threads when the predictor is built; the manager must win,
    and exported formats must not keep a full torch pool next to their own runtime pool."""
    import torch
    from conftest import exported_artifacts
    mgr = mm.ModelManager(threads=2, warmup_runs=1, logger=lambda *_: None)
    mgr.load(pt_model)
    assert torch.get_num_threads() == 2
    for art in exported_artifacts():
        fmt = detect_format(art)
        if all(importlib.util.find_spec(m) for m in mm.RUNTIME_MODULES[fmt]) and "int8" not in art.name:
            mgr.load(art)
            assert torch.get_num_threads() == 1, f"{fmt}: torch pool should be pinned to 1"
            if fmt == "ncnn":
                assert mgr._active.model.predictor.model.backend.net.opt.num_threads == 2
            if fmt == "onnx":
                sess = mgr._active.model.predictor.model.backend.session
                assert sess.get_session_options().intra_op_num_threads == 2


def test_pytorch_device_transfer_only_for_pt(pt_model, monkeypatch):
    """Regression for detector.py calling model.to(device) on every format."""
    from ultralytics import YOLO
    calls = []
    original = YOLO.to
    monkeypatch.setattr(YOLO, "to", lambda self, *a, **k: calls.append(a) or original(self, *a, **k))
    mgr = mm.ModelManager(warmup_runs=1, logger=lambda *_: None)
    mgr.load(pt_model)
    assert calls, "PyTorch model should be moved to its device"
    for art in __import__("conftest").exported_artifacts():
        if detect_format(art) == "onnx" and importlib.util.find_spec("onnxruntime"):
            calls.clear()
            mgr.load(art)
            assert not calls, "exported models must never get .to(device)"
            break
