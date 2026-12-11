"""Distance from the lens datasheet (spec method), the camera's sensor mode, and spoken distance
updates. Optical numbers are for the Raspberry Pi Camera Module 3 (IMX708, 4.74 mm lens,
1.4 um pixels) with the sensor modes `rpicam-hello --list-cameras` reported on the user's Pi 5.
These tests prove the arithmetic and the gating; whether the spoken metres are right on the
real glasses is decided by the tape-measured check on the Pi, not here."""

import time

import pytest

import fake_picamera2
from basira.camera import sources as cam
from basira.config import Config
from basira.perception import distance as dist
from test_alert_policy import secs
from test_detection_sequences import run  # noqa: F401  (fixture)
from test_detector_logic import H, W, det, detector, process  # noqa: F401  (fixture)

FULL = {"model": "imx708", "frame_size": (640, 480), "sensor_size": (2304, 1296),
        "scaler_crop": (576, 0, 3456, 2592)}
CROPPED = {"model": "imx708", "frame_size": (640, 480), "sensor_size": (1536, 864),
           "scaler_crop": (768 + 192, 432, 2304, 1728)}


@pytest.fixture(autouse=True)
def isolated_calibration(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "CALIBRATION_FILE", str(tmp_path / "cal.json"))
    monkeypatch.setattr(Config, "DISTANCE_MODE", "auto")
    dist._cache["key"] = None
    yield
    dist._cache["key"] = None


# ── Lens arithmetic ──────────────────────────────────────────

def test_spec_focal_ratio_full_sensor_mode():
    assert dist.spec_focal_ratio(FULL) == pytest.approx(4.74 / (0.0014 * 2592), rel=1e-9)
    assert dist.spec_focal_ratio(FULL) == pytest.approx(1.306, abs=0.001)


def test_cropped_mode_magnifies_the_image():
    """The 1536x864 mode reads 1728 sensor rows: 1.5x the focal ratio of the full mode."""
    assert dist.spec_focal_ratio(CROPPED) == pytest.approx(1.959, abs=0.001)


def test_field_of_view_of_both_modes():
    assert dist.field_of_view(FULL) == pytest.approx((54.1, 41.9), abs=0.2)
    assert dist.field_of_view(CROPPED) == pytest.approx((37.6, 28.6), abs=0.2)


def test_wide_lens_and_unknown_sensors():
    assert dist.spec_focal_ratio({**FULL, "model": "imx708_wide"}) == pytest.approx(0.758, abs=0.001)
    assert dist.spec_focal_ratio({**FULL, "model": "ov5647"}) is None
    assert dist.spec_focal_ratio({**FULL, "scaler_crop": None}) is None
    assert dist.spec_focal_ratio(None) is None


# ── Spec check gating ────────────────────────────────────────

def box_for(distance, height=1.75, optics=FULL):
    return height * dist.spec_focal_ratio(optics) / distance


def test_one_accurate_check_validates_the_spec():
    c = dist.check_spec_calibration(FULL, [(3.0, box_for(3.2), 1.75)], "picamera2", (640, 480))
    assert c.method == "spec" and c.validated
    assert c.holdout_error == pytest.approx(0.2 / 3.0, abs=0.001)


def test_a_check_off_by_more_than_15_percent_is_rejected():
    c = dist.check_spec_calibration(FULL, [(3.0, box_for(3.6), 1.75)])
    assert not c.validated


def test_spec_check_needs_lens_data():
    with pytest.raises(ValueError):
        dist.check_spec_calibration({**FULL, "model": "ov5647"}, [(3.0, 0.5, 1.75)])
    with pytest.raises(ValueError):
        dist.check_spec_calibration(FULL, [])


def test_spec_calibration_round_trips_with_method_and_sensor_area():
    dist.save_calibration(dist.check_spec_calibration(FULL, [(3.0, box_for(3.0), 1.75)]))
    loaded = dist.load_calibration()
    assert loaded is not None and loaded.method == "spec"
    assert loaded.scaler_crop == FULL["scaler_crop"]
    assert loaded.matches(FULL) and not loaded.matches(CROPPED)


def test_rejected_spec_check_speaks_no_metres():
    dist.save_calibration(dist.check_spec_calibration(FULL, [(3.0, box_for(4.5), 1.75)]))
    assert dist.load_calibration() is None


def test_old_fit_file_without_method_still_loads():
    dist.save_calibration(dist.fit_calibration([(1.5, 0.80, 1.7), (2.5, 0.48, 1.7), (4.0, 0.30, 1.7)]))
    loaded = dist.load_calibration()
    assert loaded.method == "fit" and loaded.matches(CROPPED)      # no recorded area: no veto


# ── Camera sensor mode ───────────────────────────────────────

@pytest.fixture
def picam(monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_RETRY_DELAY", 0.01)
    fake = fake_picamera2.install(monkeypatch)
    fake.cameras = [{"Model": "imx708", "Id": "/base/axi/csi", "Num": 0}]
    return fake


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_requested_sensor_mode_is_passed_and_the_real_area_recorded(picam, monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_SENSOR_SIZE", "2304x1296")
    camera = cam.Picamera2Camera(width=640, height=480)
    camera.start()
    try:
        assert wait_for(lambda: camera.optics is not None)
        assert picam.instances[0].configured["sensor"] == {"output_size": (2304, 1296)}
        assert camera.optics == FULL
        assert dist.spec_focal_ratio(camera.optics) == pytest.approx(1.306, abs=0.001)
    finally:
        camera.stop()


def test_default_mode_is_left_to_libcamera_and_reported_as_cropped(picam, monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_SENSOR_SIZE", "")
    camera = cam.Picamera2Camera(width=640, height=480)
    camera.start()
    try:
        assert wait_for(lambda: camera.optics is not None)
        assert picam.instances[0].configured["sensor"] == {}
        assert camera.optics["scaler_crop"][3] == 1728
    finally:
        camera.stop()


@pytest.mark.parametrize("text, size", [("2304x1296", (2304, 1296)), ("", None), ("2304", None),
                                        ("0x10", None), ("axb", None)])
def test_parse_size(text, size):
    assert cam.parse_size(text) == size


def test_malformed_sensor_size_is_a_config_problem(monkeypatch):
    monkeypatch.setattr(Config, "CAMERA_SENSOR_SIZE", "2304*1296")
    assert any("SENSOR_SIZE" in p for p in Config.validate())


# ── Detector: metres only for the checked sensor area ────────

def test_metres_switch_off_when_the_camera_runs_another_sensor_area(detector):  # noqa: F811
    detector._calibration = dist.check_spec_calibration(FULL, [(3.0, box_for(3.0), 1.75)])
    detector.streamer.optics = CROPPED
    process(detector, det("person", 280, 100, 360, 380))
    assert detector.get_boxes()[0]["dist"] is None
    assert detector._calibration is None
    assert detector.voice.texts() == ["Someone is ahead of you"]


def test_metres_from_the_spec_for_the_checked_area(detector):  # noqa: F811
    detector._calibration = dist.check_spec_calibration(FULL, [(3.0, box_for(3.0), 1.75)])
    detector.streamer.optics = FULL
    h = 1.7 * dist.spec_focal_ratio(FULL) / 4.0 * H          # a 1.70 m person 4 m away
    process(detector, det("person", 280, 100, 360, int(100 + h)))
    assert detector.voice.texts() == ["Someone is 4 meters ahead of you"]


# ── Spoken distance updates (event policy, fake clock) ───────

def person_at(metres, cx=W / 2):
    h = 1.7 * dist.spec_focal_ratio(FULL) / metres * H
    top = (H - h) / 2
    return det("person", int(cx - 40), int(top), int(cx + 40), int(top + h), conf=0.85)


def steps(*plan):
    """plan: (metres, seconds) holds joined by gradual 3 s walks (one tracker identity)."""
    frames, last = [], None
    for metres, seconds in plan:
        if last is not None:
            n = secs(3.0)
            frames += [[person_at(last + (metres - last) * i / n)] for i in range(1, n + 1)]
        frames += [[person_at(metres)]] * secs(seconds)
        last = metres
    return frames


@pytest.fixture
def calibrated(run):  # noqa: F811
    run.detector._calibration = dist.check_spec_calibration(FULL, [(3.0, box_for(3.0), 1.75)])
    return run


def test_distance_is_said_with_the_first_announcement_and_not_repeated(calibrated):
    assert calibrated(steps((5.0, 30))) == ["Someone is 5 meters ahead of you"]


def test_a_real_change_of_distance_is_announced_once(calibrated):
    """Said while still walking, as soon as the change has held: here at 4-4.5 m on the way to
    3.5 m. The last 0.5 m is below the threshold, so there is no third announcement."""
    said = calibrated(steps((6.0, 5), (3.5, 8)))
    assert said[0] == "Someone is 6 meters ahead of you"
    assert len(said) == 2 and said[1] in ("Someone is 4.5 meters ahead of you",
                                          "Someone is 4 meters ahead of you")


def test_half_metre_jitter_is_not_news(calibrated):
    frames = [[person_at(4.5 if i % 3 else 4.0)] for i in range(secs(30))]
    assert calibrated(frames) == ["Someone is 4 meters ahead of you"]


def test_small_change_far_away_is_not_news(calibrated):
    """1 m at 8 m is only 12%: below the 25% share, so not announced."""
    assert calibrated(steps((8.0, 5), (7.0, 8))) == ["Someone is 8 meters ahead of you"]


def test_distance_updates_are_at_least_the_update_gap_apart(calibrated):
    said = calibrated(steps((7.0, 0.2), (4.5, 0.2), (2.5, 8)))
    assert said[0] == "Someone is 7 meters ahead of you"
    assert len(said) <= 3
    times = [a["time"] for a in calibrated.detector.recent_alerts]
    assert len(times) == len(said)
    assert all(b - a >= Config.DIRECTION_UPDATE_GAP - 1e-6 for a, b in zip(times, times[1:]))


# ── Trained distance model (KITTI, laser-measured) + lens data ──

MODEL = {"kind": "basira-distance-pinhole", "classes": {
    "person": {"a": 1.83, "b": 1.0, "passed": True},
    "car": {"a": 1.70, "b": 1.0, "passed": True},
    "truck": {"a": 3.66, "b": 1.0, "passed": False}}}


@pytest.fixture
def model_file(tmp_path, monkeypatch):
    import json
    path = tmp_path / "distance_model.json"
    path.write_text(json.dumps(MODEL), encoding="utf-8")
    monkeypatch.setattr(Config, "DISTANCE_MODEL_FILE", str(path))
    dist._model_cache["key"] = None
    yield path
    dist._model_cache["key"] = None


def test_only_classes_that_passed_the_held_out_test_are_loaded(model_file):
    assert dist.load_distance_model() == {"person": 1.83, "car": 1.70}


def test_distance_model_is_off_with_distance_mode_off(model_file, monkeypatch):
    monkeypatch.setattr(Config, "DISTANCE_MODE", "off")
    assert dist.load_distance_model() == {}


def test_malformed_model_is_ignored(model_file):
    model_file.write_text('{"kind": "something else", "classes": {}}', encoding="utf-8")
    assert dist.load_distance_model() == {}


def test_repo_model_was_trained_and_gates_classes():
    """The shipped file: trained on KITTI, person passed, truck failed and is excluded."""
    import json
    data = json.loads(open(Config.DISTANCE_MODEL_FILE, encoding="utf-8").read())
    person = data["classes"]["person"]
    assert person["passed"] and person["held_out_days"]["median_error"] <= 0.15
    assert data["classes"]["truck"]["passed"] is False
    assert "truck" not in dist.load_distance_model()


# ── Which metres may be SPOKEN (2026-12 safety fix) ─────────────────────────
# The trained model has never passed a check on the glasses; the one tape check there gave 127 %
# error and the glasses kept speaking the model's metres. Now: metres only from a validated
# on-device check, the model only as an explicit opt-in, and never after a failed check.

def save_check(samples):
    from test_distance_and_depth import BAD, GOOD  # noqa: F401
    cal = dist.fit_calibration(samples, camera="imx708", frame_size=(W, H))
    dist.save_calibration(cal, Config.CALIBRATION_FILE)
    dist._cache["key"] = None
    return cal


def test_default_mode_speaks_no_model_metres_without_an_on_device_check():
    assert Config.DISTANCE_MODE == "auto"
    assert dist.load_distance_model(), "the shipped model stays loadable (evaluation, diagnostics)"
    assert dist.spoken_distance_model() == {}
    assert dist.calibration_state() == "missing"


def test_default_detector_says_direction_only_although_the_lens_is_known(detector):  # noqa: F811
    from basira.perception.detector import DetectorThread
    fresh = DetectorThread(detector.streamer, detector.voice)
    fresh._models, fresh._running = detector._models, True
    fresh._active_objects, fresh._spoken_objects = fresh._select_active_objects()
    fresh.streamer.optics = FULL
    h = 1.83 * dist.spec_focal_ratio(FULL) / 3.0 * H
    process(fresh, det("person", 280, 40, 360, int(40 + h)))
    assert fresh.voice.texts() == ["Someone is ahead of you"]               # no metres
    info = fresh.diagnostics()["distance"]
    assert info["mode"] == "direction only" and info["metres"].startswith("none: no validated")


def test_model_mode_is_an_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(Config, "DISTANCE_MODE", "model")
    assert set(dist.spoken_distance_model()) == {"person", "car"}
    assert dist.metres_status(None, {"person": 1.83}).startswith("UNVERIFIED")


def test_a_failed_on_device_check_blocks_model_metres_even_when_opted_in(monkeypatch):
    from test_distance_and_depth import BAD
    monkeypatch.setattr(Config, "DISTANCE_MODE", "model")
    cal = save_check(BAD)
    assert not cal.validated
    assert dist.load_calibration() is None
    assert dist.calibration_state() == "failed"
    assert dist.spoken_distance_model() == {}
    assert "check failed" in dist.metres_status(None, {})


def test_an_unreadable_check_blocks_model_metres_too(monkeypatch):
    monkeypatch.setattr(Config, "DISTANCE_MODE", "model")
    with open(Config.CALIBRATION_FILE, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    dist._cache["key"] = None
    assert dist.spoken_distance_model() == {}
    assert dist.calibration_state() == "unreadable"


def test_a_validated_on_device_check_still_gives_metres():
    from test_distance_and_depth import GOOD
    cal = save_check(GOOD)
    assert cal.validated and dist.load_calibration() is not None
    assert dist.calibration_state() == "validated"
    assert dist.metres_status(dist.load_calibration(), {}).startswith("validated on-device check")


def test_distance_mode_off_and_unknown_values(monkeypatch):
    monkeypatch.setattr(Config, "DISTANCE_MODE", "off")
    assert dist.spoken_distance_model() == {} and dist.calibration_state() == "off"
    monkeypatch.setattr(Config, "DISTANCE_MODE", "metres")
    assert any("BASIRA_DISTANCE_MODE" in p for p in Config.validate())


def test_model_distance_arithmetic():
    focal = dist.spec_focal_ratio(FULL)
    box = 1.83 * focal / 3.0
    assert dist.model_distance("person", box, False, focal, {"person": 1.83}) == 3.0
    assert dist.model_distance("person", box, True, focal, {"person": 1.83}) is None   # cut off
    assert dist.model_distance("truck", box, False, focal, {"person": 1.83}) is None
    assert dist.model_distance("person", box, False, None, {"person": 1.83}) is None


def detector_with_model(detector, optics):  # noqa: F811
    detector._calibration = None
    detector._distance_model = {"person": 1.83, "car": 1.70}
    detector.streamer.optics = optics
    return detector


def test_metres_from_trained_model_and_lens_without_tape_calibration(detector):  # noqa: F811
    detector_with_model(detector, FULL)
    h = 1.83 * dist.spec_focal_ratio(FULL) / 3.0 * H
    process(detector, det("person", 280, 40, 360, int(40 + h)))
    assert detector.voice.texts() == ["Someone is 3 meters ahead of you"]
    assert "trained model" in detector.diagnostics()["distance"]["mode"]


def test_no_metres_before_the_camera_reports_its_optics(detector):  # noqa: F811
    detector_with_model(detector, None)
    process(detector, det("person", 280, 40, 360, 400))
    assert detector.voice.texts() == ["Someone is ahead of you"]
    assert detector.diagnostics()["distance"]["mode"] == "direction only"


def test_cropped_mode_gives_the_right_metres_too(detector):  # noqa: F811
    """The lens data follows the sensor area: a person looks bigger in the crop at the same distance."""
    detector_with_model(detector, CROPPED)
    h = 1.83 * dist.spec_focal_ratio(CROPPED) / 4.0 * H
    process(detector, det("person", 280, 20, 360, int(20 + h)))
    assert detector.voice.texts() == ["Someone is 4 meters ahead of you"]
