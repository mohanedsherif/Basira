import assert from 'node:assert/strict';
import test from 'node:test';

import {
  alertRows, boxLayout, detectorRows, frameState, modeBadge, objectRows, performanceRows, voiceRows,
} from '../src/diagnostics.js';

const DIAG = {
  server_time: 1010,
  source: { mode: 'LIVE', backend: 'picamera2', source: 'Raspberry Pi camera' },
  camera: 'CONNECTED',
  detector: { model: 'yolo11n_416_ncnn_model', format: 'ncnn', input_size: 416, confidence_threshold: 0.4, state: 'ACTIVE' },
  hazard_model: { enabled: false, loaded: false, error: null },
  frame: { frame_id: 42, width: 640, height: 480, age_s: 0.3, inference_ms: 36.4, hazard_ran: false, alerts_allowed: true },
  objects: [
    { label: 'person', confidence: 0.91, bbox: [0, 0, 320, 240], track_id: 3, confirmed: true, direction: 'left', priority: 'high', source: 'coco', status: 'supported' },
    { label: 'stairs', confidence: 0.55, bbox: [100, 300, 500, 480], track_id: 'H1', confirmed: false, direction: 'ahead', priority: 'high', source: 'hazard', status: 'unreliable' },
  ],
  alerts: [
    { time: 1000, text: 'Someone, left', priority: 'high', reason: 'new object, seen in 2 of the last 3 frames', track_id: 3 },
    { time: 1008, text: 'Danger! Car is very close, stop immediately', priority: 'danger', reason: 'box covers 41% of the view', track_id: 5 },
  ],
  performance: { inference_fps: 7.5, latency_median_ms: 36, latency_p95_ms: 141, e2e_median_ms: null, environment: 'Raspberry Pi 5' },
  voice_assistant: null,
};

test('mode badge comes from the glasses, and only LIVE looks live', () => {
  assert.equal(modeBadge(DIAG).mode, 'LIVE');
  assert.equal(modeBadge(DIAG).style, 'live');
  const recorded = modeBadge({ source: { mode: 'RECORDED', source: 'corridor_01.mp4' } });
  assert.equal(recorded.style, 'notLive');
  assert.match(recorded.detail, /not a live view/);
  assert.equal(modeBadge({ source: { mode: 'made-up' } }).mode, 'UNKNOWN');
  assert.equal(modeBadge(null).style, 'notLive');
});

test('old frames are labelled as not current', () => {
  assert.equal(frameState(DIAG).stale, false);
  assert.match(frameState(DIAG).text, /Frame #42 · 640×480 · detector 36 ms/);
  const old = frameState({ ...DIAG, frame: { ...DIAG.frame, age_s: 7.2 } });
  assert.equal(old.stale, true);
  assert.match(old.text, /NOT current/);
  assert.equal(frameState({}).stale, true);
});

test('objects show class, confidence, track id and supported/experimental status', () => {
  const [person, stairs] = objectRows(DIAG);
  assert.equal(person.title, 'person 91%');
  assert.equal(person.track, 'track 3');
  assert.equal(person.tag, 'SUPPORTED');
  assert.equal(stairs.experimental, true);
  assert.equal(stairs.tag, 'NOT RELIABLE (not spoken)');
  assert.match(stairs.detail, /not yet confirmed/);
});

test('boxes keep the frame aspect ratio', () => {
  const layout = boxLayout(DIAG, 320);
  assert.equal(layout.height, 240);
  assert.deepEqual([layout.boxes[0].left, layout.boxes[0].top, layout.boxes[0].width, layout.boxes[0].height], [0, 0, 160, 120]);
  assert.equal(layout.boxes[1].experimental, true);
  assert.equal(boxLayout({}, 320).boxes.length, 0);
});

test('alerts are newest first with their reason', () => {
  const rows = alertRows(DIAG);
  assert.equal(rows[0].risk, 'DANGER');
  assert.equal(rows[0].when, '2.0 s ago');
  assert.equal(rows[0].reason, 'box covers 41% of the view');
  assert.equal(alertRows({ alerts: [{ text: 'x' }] })[0].reason, 'reason not recorded');
});

test('missing measurements say so and gates are judged honestly', () => {
  const rows = Object.fromEntries(performanceRows(DIAG));
  assert.equal(rows['Inference latency, median'], '36 ms (≤ 100 ms gate: met)');
  assert.equal(rows['Inference latency, p95'], '141 ms (≤ 130 ms gate: NOT met)');
  assert.equal(rows['Frame to result, median'], 'not measured');
  assert.equal(rows['CPU temperature'], 'not measured');
});

test('voice and model rows never invent values', () => {
  assert.deepEqual(voiceRows(DIAG), [['Voice assistant', 'not running on the glasses']]);
  const v = Object.fromEntries(voiceRows({ voice_assistant: {
    state: 'done', question: 'what can you see in front of me', action: 'Scene summary',
    response: 'I can detect two people and a chair.', timings: { transcription_s: 1.24, answer_s: null }, notes: [] } }));
  assert.equal(v['Answer'], 'I can detect two people and a chair.');
  assert.equal(v['Speech recognition took'], '1.2 s');
  assert.equal(v['Answer took'], undefined);
  const d = Object.fromEntries(detectorRows(DIAG));
  assert.equal(d['Detector'], 'yolo11n_416_ncnn_model (ncnn, 416 px)');
  assert.equal(d['Hazard model (EXPERIMENTAL)'], 'off');
});
