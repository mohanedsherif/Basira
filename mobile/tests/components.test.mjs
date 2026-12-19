// node --test tests/components.test.mjs   (needs the app's dependencies: npm ci)
//
// Component-level tests: the REAL LivePreview and DiagnosticsPanel components (src/), compiled with
// Babel's JSX transform and rendered by a small hook renderer (tests/component/react.mjs) with
// host components standing in for React Native (tests/component/react-native.mjs). Timers and the
// clock are node:test mock timers; the glasses are a fake client whose answers the test releases.
import assert from 'node:assert/strict';
import { register } from 'node:module';
import test from 'node:test';

register('./component/loader.mjs', import.meta.url);

const { render, jsx } = await import('react');
const { AppState, StyleSheet } = await import('react-native');
const { default: LivePreview } = await import('../src/LivePreview.js');
const { default: DiagnosticsPanel } = await import('../src/DiagnosticsPanel.js');
const { DECODE_TIMEOUT_MS, MAX_DECODE_FAILURES } = await import('../src/preview.js');

const settle = async () => {
  for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

function frame(id, extra = {}) {
  return {
    enabled: true, session: 's1', paused: null, unchanged: false, frame_id: id, width: 640, height: 480,
    image_width: 480, image_height: 360, image: `IMG${id}`, bytes: 9000, age_s: 0.2,
    objects: [{ label: 'car', confidence: 0.8, bbox: [64, 48, 320, 240], track_id: 3, priority: 'high', source: 'coco' }],
    ...extra,
  };
}

const DIAG = {
  server_time: 1010,
  source: { mode: 'LIVE', backend: 'picamera2', source: 'Raspberry Pi camera' },
  camera: 'CONNECTED',
  detector: { model: 'yolo11n', format: 'ncnn', input_size: 416, confidence_threshold: 0.4, state: 'ACTIVE' },
  frame: { frame_id: 42, width: 640, height: 480, age_s: 0.3, inference_ms: 36.4, alerts_allowed: true },
  objects: [],
  alerts: [],
  performance: { inference_fps: 7.5, latency_median_ms: 36, latency_p95_ms: 141 },
  voice_assistant: null,
  preview: { enabled: true, max_fps: 10, active: false },
};

// The glasses, as the app's API client: every /preview request waits until the test answers it.
function fakeClient(diag = DIAG) {
  const client = {
    diag,
    diagError: null,
    calls: [],
    waiting: [],
    aborted: 0,
    async diagnostics() {
      if (client.diagError) throw client.diagError;
      return client.diag;
    },
    preview({ after, session, signal } = {}) {
      client.calls.push({ after, session });
      return new Promise((resolve, reject) => {
        const entry = { resolve, reject, done: false };
        client.waiting.push(entry);
        signal?.addEventListener('abort', () => {
          if (entry.done) return;
          entry.done = true;
          client.aborted += 1;
          reject(Object.assign(new Error('Cancelled'), { cancelled: true }));
        });
      });
    },
    async answer(reply) {
      while (client.waiting[0]?.done) client.waiting.shift();       // cancelled requests
      const entry = client.waiting.shift();
      assert.ok(entry, 'no preview request is waiting');
      entry.done = true;
      entry.resolve(reply);
      await settle();
    },
  };
  return client;
}

function setup(t, state = 'active') {
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval', 'Date'], now: 1_000_000 });
  AppState.currentState = state;
}

async function advance(t, ms) {
  t.mock.timers.tick(ms);
  await settle();
}

const style = (node) => StyleSheet.flatten(node.props.style);
const badge = (r) => r.textOf(r.byTestId('preview-badge')[0]);

async function mountPreview(t, props = {}) {
  const client = fakeClient();
  const r = render(jsx(LivePreview, { client, fps: 5, width: 320, ...props }));
  await advance(t, 0);
  return { client, r };
}

// ── LivePreview ─────────────────────────────────────────

test('a frame is shown only after it has decoded; then its boxes and LIVE appear', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  assert.equal(client.calls.length, 1);
  assert.deepEqual(client.calls[0], { after: undefined, session: undefined });
  assert.equal(badge(r), 'NOT LIVE');

  await client.answer(frame(1));
  const [pending] = r.byTestId('preview-image-pending');
  assert.equal(style(pending).opacity, 0, 'decoded hidden first');
  assert.equal(pending.props.source.uri, 'data:image/jpeg;base64,IMG1');
  assert.equal(r.byTestId('preview-box').length, 0, 'no boxes before the picture is on screen');
  assert.equal(badge(r), 'NOT LIVE');

  pending.props.onLoad();
  const [shown] = r.byTestId('preview-image-shown');
  assert.equal(shown.key, pending.key, 'the element that decoded the picture is the one shown');
  assert.equal(style(shown).opacity, undefined);
  assert.equal(r.byTestId('preview-box').length, 1);
  assert.equal(badge(r), 'LIVE');
  assert.match(r.text(), /Frame #1/);

  await advance(t, 200);                                  // 5 FPS
  assert.deepEqual(client.calls[1], { after: 1, session: 's1' }, 'acknowledges only the decoded frame');
  r.unmount();
});

test('while a picture is decoding no new request is sent (at most one pending picture)', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  await client.answer(frame(1));
  await advance(t, 1000);
  assert.equal(client.calls.length, 1, 'no request while frame 1 is still decoding');
  assert.equal(r.byTestId('preview-image-pending').length, 1);
  r.unmount();
});

test('a picture that fails to decode is dropped and never acknowledged; repeated failures are reported', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  for (let i = 1; i <= MAX_DECODE_FAILURES; i += 1) {
    await client.answer(frame(i));
    r.byTestId('preview-image-pending')[0].props.onError();
    assert.equal(r.byTestId('preview-image-pending').length, 0);
    assert.equal(r.byTestId('preview-image-shown').length, 0);
    await advance(t, 200);
    assert.deepEqual(client.calls.at(-1), { after: undefined, session: undefined }, 'the failed frame is not acknowledged');
  }
  assert.match(r.text(), /could not show the camera pictures/);
  assert.equal(badge(r), 'NOT LIVE');
  r.unmount();
});

test('a picture whose onLoad never comes is dropped after the decode timeout, and a late onLoad is ignored', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  await client.answer(frame(1));
  const late = r.byTestId('preview-image-pending')[0].props.onLoad;
  await advance(t, DECODE_TIMEOUT_MS);
  assert.equal(r.byTestId('preview-image-pending').length, 0, 'dropped by the watchdog');

  await advance(t, 200);
  await client.answer(frame(2));
  late();                                                // frame 1's onLoad arrives far too late
  assert.equal(r.byTestId('preview-image-shown').length, 0, 'the stale callback replaced nothing');
  const [pending] = r.byTestId('preview-image-pending');
  assert.equal(pending.props.source.uri, 'data:image/jpeg;base64,IMG2');
  pending.props.onLoad();
  assert.equal(r.byTestId('preview-image-shown')[0].props.source.uri, 'data:image/jpeg;base64,IMG2');
  r.unmount();
});

test('restarted glasses reuse frame ids: the old picture goes, the new one is a new element', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  await client.answer(frame(5));
  r.byTestId('preview-image-pending')[0].props.onLoad();
  const oldKey = r.byTestId('preview-image-shown')[0].key;
  await advance(t, 200);
  await client.answer(frame(5, { session: 's2', image: 'NEW5' }));    // same id, new run
  assert.equal(r.byTestId('preview-image-shown').length, 0, 'the old run\'s picture is not kept');
  const [pending] = r.byTestId('preview-image-pending');
  assert.notEqual(pending.key, oldKey);
  pending.props.onLoad();
  assert.equal(r.byTestId('preview-image-shown')[0].props.source.uri, 'data:image/jpeg;base64,NEW5');
  await advance(t, 200);
  assert.deepEqual(client.calls.at(-1), { after: 5, session: 's2' });
  r.unmount();
});

test('a frozen frame is labelled NOT LIVE and dimmed, never presented as live', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  await client.answer(frame(1));
  r.byTestId('preview-image-pending')[0].props.onLoad();
  assert.equal(badge(r), 'LIVE');
  await advance(t, 200);
  await client.answer({ ...frame(1), unchanged: true, image: null, age_s: 3.1 });  // detector stuck
  assert.equal(badge(r), 'NOT LIVE');
  assert.match(r.text(), /s old: NOT live/);
  assert.equal(style(r.byTestId('live-preview-frame')[0]).opacity, 0.45);
  r.unmount();
});

test('no answer from the glasses: the picture stops being called live', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  await client.answer(frame(1));
  r.byTestId('preview-image-pending')[0].props.onLoad();
  await advance(t, 200);                        // the next request hangs
  assert.equal(badge(r), 'LIVE');
  await advance(t, 3000);
  assert.equal(badge(r), 'NOT LIVE');
  assert.match(r.text(), /NOT live/);
  r.unmount();
});

test('paused for OCR keeps the picture dimmed as PAUSED; stale/camera loss removes it', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  await client.answer(frame(1));
  r.byTestId('preview-image-pending')[0].props.onLoad();
  await advance(t, 200);
  await client.answer({ enabled: true, session: 's1', paused: 'ocr', image: null, objects: [] });
  assert.equal(badge(r), 'PAUSED');
  assert.match(r.text(), /photographs for a reading/);
  assert.equal(style(r.byTestId('live-preview-frame')[0]).opacity, 0.45);
  await advance(t, 1000);
  await client.answer({ enabled: true, session: 's1', paused: 'camera', image: null, objects: [] });
  assert.equal(r.byTestId('preview-image-shown').length, 0);
  assert.match(r.text(), /lost their camera/);
  r.unmount();
});

test('backgrounding cancels the request in flight and stops polling; foreground resumes', async (t) => {
  setup(t);
  const { client, r } = await mountPreview(t);
  assert.equal(client.waiting.length, 1);
  AppState.set('background');
  await settle();
  assert.equal(client.aborted, 1, 'the request in flight was cancelled');
  await advance(t, 5000);
  assert.equal(client.calls.length, 1, 'no request in the background');
  assert.equal(badge(r), 'PAUSED');
  assert.equal(r.byTestId('preview-image-shown').length, 0);
  AppState.set('active');
  await advance(t, 0);
  assert.equal(client.calls.length, 2);
  r.unmount();
});

test('an app that starts inactive sends no preview request', async (t) => {
  setup(t, 'inactive');
  const { client, r } = await mountPreview(t);
  await advance(t, 5000);
  assert.equal(client.calls.length, 0);
  r.unmount();
});

test('unmounting cancels the request in flight, stops polling and removes listeners', async (t) => {
  setup(t);
  const before = AppState.listenerCount();
  const { client, r } = await mountPreview(t);
  assert.equal(AppState.listenerCount(), before + 1);
  r.unmount();
  assert.equal(client.aborted, 1);
  await advance(t, 5000);
  assert.equal(client.calls.length, 1);
  assert.equal(AppState.listenerCount(), before);
});

// ── DiagnosticsPanel ────────────────────────────────────

async function mountPanel(t, client) {
  const r = render(jsx(DiagnosticsPanel, { client }));
  await advance(t, 0);
  const sized = r.all('View').find((n) => typeof n.props.onLayout === 'function');
  sized.props.onLayout({ nativeEvent: { layout: { width: 320 } } });
  return r;
}

const switchOf = (r) => r.byTestId('preview-switch')[0];
const pressFps = (r, fps) => r.byTestId(`preview-fps-${fps}`)[0].props.onPress();

test('panel: first render has the preview off, sends no preview request, shows box positions only', async (t) => {
  setup(t);
  const client = fakeClient();
  const r = await mountPanel(t, client);
  assert.equal(switchOf(r).props.value, false);
  assert.equal(switchOf(r).props.disabled, false);
  assert.equal(r.byTestId('live-preview-frame').length, 0);
  assert.equal(r.byTestId('preview-fps-5').length, 0);
  assert.match(r.text(), /Box positions only: preview off/);
  await advance(t, 3000);
  assert.equal(client.calls.length, 0);
  r.unmount();
});

for (const fps of [5, 10]) {
  test(`panel: switching on at ${fps} FPS polls at that rate; switching off stops and cancels`, async (t) => {
    setup(t);
    const client = fakeClient();
    const r = await mountPanel(t, client);
    switchOf(r).props.onValueChange(true);
    await advance(t, 0);
    assert.equal(switchOf(r).props.value, true);
    assert.equal(r.byTestId('live-preview-frame').length, 1);
    if (fps !== 5) {
      pressFps(r, fps);
      await advance(t, 0);
    }
    assert.equal(r.byTestId(`preview-fps-${fps}`)[0].props.accessibilityState.selected, true);
    const start = client.calls.length;
    for (let i = 0; i < 10; i += 1) {
      await client.answer(frame(100 + i));
      r.byTestId('preview-image-pending')[0].props.onLoad();
      await advance(t, 1000 / fps);
    }
    assert.equal(client.calls.length - start, 10, `one request every ${1000 / fps} ms`);
    assert.equal(r.byTestId('preview-box').length, 1);

    switchOf(r).props.onValueChange(false);
    await settle();
    assert.equal(r.byTestId('live-preview-frame').length, 0);
    assert.ok(client.aborted >= 1, 'the request in flight was cancelled');
    const after = client.calls.length;
    await advance(t, 3000);
    assert.equal(client.calls.length, after, 'no request once switched off');
    r.unmount();
  });
}

test('panel: older glasses (no preview field) are told apart from glasses that turned it off', async (t) => {
  setup(t);
  const { preview, ...older } = DIAG;
  const r1 = await mountPanel(t, fakeClient(older));
  assert.equal(switchOf(r1).props.disabled, true);
  assert.match(r1.text(), /older BASIRA without the live preview/);
  r1.unmount();

  const r2 = await mountPanel(t, fakeClient({ ...DIAG, preview: { enabled: false } }));
  assert.equal(switchOf(r2).props.disabled, true);
  assert.match(r2.text(), /turned off on the glasses.*BASIRA_PREVIEW_ENABLED=true/);
  r2.unmount();
});

test('panel: a disconnection unmounts the preview (no old picture stays) and reconnection resumes it', async (t) => {
  setup(t);
  const client = fakeClient();
  const r = await mountPanel(t, client);
  switchOf(r).props.onValueChange(true);
  await advance(t, 0);
  await client.answer(frame(1));
  r.byTestId('preview-image-pending')[0].props.onLoad();
  assert.equal(r.byTestId('preview-image-shown').length, 1);

  client.diagError = Object.assign(new Error('Cannot reach the glasses'), { status: 0 });
  for (let i = 0; i < 6 && r.byTestId('live-preview-frame').length; i += 1) await advance(t, 1000);
  assert.equal(r.byTestId('live-preview-frame').length, 0, 'preview unmounted after three lost polls');
  assert.equal(switchOf(r).props.value, false);
  assert.match(r.text(), /No answer from the glasses: the live preview is stopped/);
  const calls = client.calls.length;
  await advance(t, 3000);
  assert.equal(client.calls.length, calls, 'no preview request while disconnected');

  client.diagError = null;
  await advance(t, 1000);
  assert.equal(r.byTestId('live-preview-frame').length, 1, 'resumes: the user had it on');
  assert.equal(r.byTestId('preview-image-shown').length, 0, 'starts from nothing, not the old picture');
  r.unmount();
});

test('panel: one lost diagnostics answer does not close a working preview', async (t) => {
  setup(t);
  const client = fakeClient();
  const r = await mountPanel(t, client);
  switchOf(r).props.onValueChange(true);
  await advance(t, 0);
  await client.answer(frame(1));
  r.byTestId('preview-image-pending')[0].props.onLoad();
  client.diagError = Object.assign(new Error('The glasses did not answer in time'), { status: 0 });
  await advance(t, 1000);
  assert.match(r.text(), /Values below are NOT current/);
  assert.equal(r.byTestId('preview-image-shown').length, 1, 'the picture stays');
  client.diagError = null;
  await advance(t, 1000);
  assert.equal(r.byTestId('preview-image-shown').length, 1);
  assert.doesNotMatch(r.text(), /NOT current/);
  r.unmount();
});

test('panel: a new connection starts with the preview off again', async (t) => {
  setup(t);
  const first = fakeClient();
  const r = render(jsx(DiagnosticsPanel, { client: first }));
  await advance(t, 0);
  switchOf(r).props.onValueChange(true);
  await advance(t, 0);
  assert.equal(switchOf(r).props.value, true);
  const second = fakeClient();
  r.rerender(jsx(DiagnosticsPanel, { client: second }));
  await advance(t, 0);
  assert.equal(switchOf(r).props.value, false);
  assert.ok(first.aborted >= 1, 'the old connection\'s request was cancelled');
  await advance(t, 3000);
  assert.equal(second.calls.length, 0);
  r.unmount();
});
