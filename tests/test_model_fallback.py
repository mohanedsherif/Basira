"""Fallback, health tracking and safe runtime switching."""

import numpy as np
import pytest

from basira.inference.model_manager import (
    InferenceError, ModelLoadError, ModelManager, ModelUnavailableError,
)


def quiet(**kw):
    return ModelManager(warmup_runs=1, logger=lambda *_: None, **kw)


def test_missing_primary_uses_validated_fallback(tmp_path, pt_model):
    mgr = quiet()
    info = mgr.load(tmp_path / "missing_224.onnx", fallback_path=pt_model)
    assert info.is_fallback
    assert info.format == "pytorch"
    assert "not found" in info.primary_error
    assert mgr.healthy


def test_corrupt_primary_uses_fallback(tmp_path, pt_model):
    bad = tmp_path / "broken.pt"
    bad.write_bytes(b"PK" + b"\x00" * 4096)          # passes header check, fails to load
    mgr = quiet()
    info = mgr.load(bad, fallback_path=pt_model)
    assert info.is_fallback and "could not load" in info.primary_error


def test_no_model_available_raises_and_is_not_healthy(tmp_path):
    mgr = quiet()
    with pytest.raises(ModelUnavailableError) as exc:
        mgr.load(tmp_path / "a.pt", fallback_path=tmp_path / "b.pt")
    assert len(exc.value.errors) == 2
    assert not mgr.available and not mgr.healthy
    with pytest.raises(ModelUnavailableError):
        mgr.predict(np.zeros((224, 224, 3), np.uint8))


def test_fallback_equal_to_primary_is_not_retried(tmp_path):
    attempts = []
    mgr = quiet()
    original = mgr._load_one
    mgr._load_one = lambda p, b: attempts.append(p) or original(p, b)
    missing = tmp_path / "same.pt"
    with pytest.raises(ModelUnavailableError):
        mgr.load(missing, fallback_path=missing)
    assert len(attempts) == 1


def test_switch_failure_keeps_current_model(tmp_path, pt_model):
    mgr = quiet()
    mgr.load(pt_model)
    with pytest.raises(ModelLoadError):
        mgr.switch(tmp_path / "missing.onnx")
    assert mgr.info.path == str(pt_model) and mgr.healthy


def test_consecutive_failures_mark_unhealthy_then_restore_once(pt_model):
    mgr = quiet(max_consecutive_failures=3)
    mgr.load(pt_model, fallback_path=pt_model)
    model = mgr._active.model

    def boom(*a, **k):
        raise RuntimeError("simulated runtime crash")

    model.predict = boom
    for _ in range(3):
        with pytest.raises(InferenceError):
            mgr.predict(np.zeros((224, 224, 3), np.uint8))
    assert not mgr.healthy and mgr.consecutive_failures == 3
    assert "simulated runtime crash" in mgr.last_error
    # fallback is the same file as the active model -> nothing to restore, no loop
    assert mgr.try_restore_fallback() is False


def test_restore_fallback_happens_at_most_once(tmp_path, pt_model):
    mgr = quiet(max_consecutive_failures=1)
    mgr.load(pt_model)
    mgr._fallback_path = tmp_path / "missing_fallback.pt"
    assert mgr.try_restore_fallback() is False      # attempted, failed
    assert mgr.try_restore_fallback() is False      # never retried
    assert mgr.info.path == str(pt_model)


def test_slow_inference_is_reported_stale(pt_model):
    mgr = quiet(inference_timeout_ms=0.001, max_consecutive_failures=2)
    mgr.load(pt_model)
    r = mgr.predict(np.zeros((224, 224, 3), np.uint8))
    assert r.extra.get("stale") is True
    assert mgr.consecutive_failures == 1
