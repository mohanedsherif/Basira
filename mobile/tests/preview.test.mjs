// node --test tests/preview.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';

import { createClient } from '../src/api.js';
import {
  DEFAULT_PREVIEW_FPS,
  MAX_FAILURES,
  PAUSED_RETRY_MS,
  PREVIEW_DEFAULT_ENABLED,
  PREVIEW_FPS_OPTIONS,
  clampFps,
  createPreviewSession,
  imageUri,
  previewAvailability,
  previewCaption,
  previewLayout,
  startPreviewLoop,
} from '../src/preview.js';

// A fake timer and clock: each scheduled callback is run by the test, never by real time.
function fakeTimers() {
  const queue = [];
  let now = 0;
  return {
    queue,
    setTimer: (fn, delay) => { const entry = { fn, delay }; queue.push(entry); return entry; },
    clearTimer: (entry) => { const i = queue.indexOf(entry); if (i >= 0) queue.splice(i, 1); },
    now: () => now,
    advance: (ms) => { now += ms; },
    async runNext() {
      // The timer due first (a decode watchdog waits longer than the next request).
      assert.ok(queue.length, 'nothing scheduled');
      const next = queue.reduce((a, b) => (b.delay < a.delay ? b : a));
      queue.splice(queue.indexOf(next), 1);
      await next.fn();
      return next.delay;
    },
  };
}

function frame(id, extra = {}) {
  return {
    frame_id: id, width: 640, height: 480, image_width: 480, image_height: 360, image: 'AAAA',
    bytes: 30000, age_s: 0.1, paused: null, unchanged: false,
    objects: [{ label: 'car', confidence: 0.82, bbox: [64, 48, 320, 240], track_id: 3, priority: 'high', source: 'coco' }],
    ...extra,
  };
}

test('the preview is off by default, at 5 FPS, with 5 and 10 FPS choices', () => {
  assert.equal(PREVIEW_DEFAULT_ENABLED, false);
  assert.equal(DEFAULT_PREVIEW_FPS, 5);
  assert.deepEqual(PREVIEW_FPS_OPTIONS, [5, 10]);
  assert.equal(clampFps(30), 10);
  assert.equal(clampFps(0), 1);
  assert.equal(clampFps('x'), 5);
});

test('client.preview sends the token, the frame already shown and its session, and can be cancelled', async () => {
  const seen = [];
  const fetchImpl = (url, options) => {
    seen.push({ url, auth: options.headers.Authorization });
    if (url.startsWith('http://hang')) {
      return new Promise((_, reject) => options.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))));
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
  };
  const client = createClient({ baseUrl: 'http://x', token: 'abc', fetchImpl });
  await client.preview();
  await client.preview({ after: 42 });
  await client.preview({ after: 42, session: 'ab12' });
  assert.deepEqual(seen, [
    { url: 'http://x/preview', auth: 'Bearer abc' },
    { url: 'http://x/preview?after=42', auth: 'Bearer abc' },
    { url: 'http://x/preview?after=42&session=ab12', auth: 'Bearer abc' },
  ]);
  const controller = new AbortController();
  const hanging = createClient({ baseUrl: 'http://hang', token: 'abc', fetchImpl }).preview({ signal: controller.signal });
  controller.abort();
  await assert.rejects(hanging, (e) => e.cancelled === true && e.status === 0);
});

test('the loop polls at the chosen rate, counting the request time', async () => {
  const t = fakeTimers();
  const replies = [];
  let id = 0;
  startPreviewLoop({
    fps: 5, ...t,
    fetchFrame: async () => { t.advance(50); id += 1; return frame(id); },
    onReply: (r) => replies.push(r.frame_id),
  });
  assert.equal(await t.runNext(), 0);          // first request at once
  assert.equal(t.queue[0].delay, 150);         // 200 ms period minus the 50 ms request
  await t.runNext();
  assert.deepEqual(replies, [1, 2]);
});

test('the loop waits while canRequest() is false (a picture still decoding)', async () => {
  const t = fakeTimers();
  let calls = 0;
  let decoding = true;
  startPreviewLoop({ ...t, canRequest: () => !decoding, fetchFrame: async () => { calls += 1; return frame(1); } });
  await t.runNext();
  assert.equal(calls, 0);
  assert.equal(t.queue[0].delay, 50);
  decoding = false;
  await t.runNext();
  assert.equal(calls, 1);
});

test('busy (another phone is encoding) retries at the normal rate without a paused state', async () => {
  const t = fakeTimers();
  const states = [];
  startPreviewLoop({ ...t, fps: 10, fetchFrame: async () => ({ paused: 'busy', image: null }), onState: (s) => states.push(s) });
  await t.runNext();
  assert.equal(states.length, 0);
  assert.equal(t.queue[0].delay, 100);
});

test('a session acknowledges only decoded frames and ignores late callbacks and unchanged frames', async () => {
  const t = fakeTimers();
  const queries = [];
  const replies = [frame(1, { session: 's' }), frame(2, { session: 's' }), { ...frame(2, { session: 's' }), unchanged: true, image: null }];
  const session = createPreviewSession({ ...t, fetchFrame: async (q) => { queries.push(q); return replies.shift(); } });
  session.start();
  await t.runNext();
  const first = session.view().pending;
  assert.equal(first.frame_id, 1);
  assert.equal(session.view().shown, null);
  assert.equal(session.decodeFailed(first.seq), true);       // the phone could not decode it
  await t.runNext();
  assert.deepEqual(queries[1], {}, 'frame 1 was never on screen, so it is not acknowledged');
  const second = session.view().pending;
  assert.equal(session.loaded(first.seq), false, 'a late callback of a dropped picture changes nothing');
  assert.equal(session.loaded(second.seq), true);
  assert.equal(session.view().shown.frame_id, 2);
  assert.equal(session.view().live, true);
  await t.runNext();
  assert.deepEqual(queries[2], { after: 2, session: 's' });
  assert.equal(session.view().pending, null, 'an unchanged frame is not decoded again');
  session.stop();
  assert.equal(session.loaded(second.seq), false);
});

test('a session stops cleanly: the request in flight is aborted and its answer ignored', async () => {
  const t = fakeTimers();
  let signal;
  let release;
  const session = createPreviewSession({
    ...t,
    fetchFrame: (q, s) => { signal = s; return new Promise((resolve) => { release = () => resolve(frame(1)); }); },
  });
  session.start();
  const tick = t.runNext();
  session.stop();
  assert.equal(signal.aborted, true);
  release();
  await tick;
  assert.equal(session.view().pending, null);
  assert.equal(t.queue.length, 0);
});

test('availability tells older glasses, a disabled preview and a disconnection apart', () => {
  const client = {};
  assert.equal(previewAvailability({ client: null, diag: {}, error: '' }).kind, 'disconnected');
  assert.equal(previewAvailability({ client, diag: null, error: '' }).kind, 'disconnected');
  assert.equal(previewAvailability({ client, diag: { preview: { enabled: true } }, error: 'No answer' }).kind, 'disconnected');
  for (const [failures, kind] of [[1, 'available'], [2, 'available'], [3, 'disconnected']]) {
    assert.equal(previewAvailability({ client, diag: { preview: { enabled: true } }, error: 'No answer', failures }).kind, kind);
  }
  assert.equal(previewAvailability({ client, diag: {}, error: '' }).kind, 'unsupported');
  const off = previewAvailability({ client, diag: { preview: { enabled: false } }, error: '' });
  assert.equal(off.kind, 'disabled');
  assert.match(off.message, /BASIRA_PREVIEW_ENABLED=true/);
  assert.equal(previewAvailability({ client, diag: { preview: { enabled: true } }, error: '' }).kind, 'available');
});

test('a rejected token stops the loop and says so', async () => {
  const t = fakeTimers();
  const states = [];
  startPreviewLoop({ ...t, fetchFrame: async () => { throw Object.assign(new Error('no'), { status: 401 }); }, onState: (s) => states.push(s) });
  await t.runNext();
  assert.equal(states.at(-1).kind, 'unauthorized');
  assert.equal(t.queue.length, 0);
});

test('paused while the glasses read text: no frame, slower retry, says why', async () => {
  const t = fakeTimers();
  const states = [];
  const frames = [];
  startPreviewLoop({
    ...t,
    fetchFrame: async () => ({ paused: 'ocr', image: null, objects: [] }),
    onReply: (r) => { if (r.image) frames.push(r); },
    onState: (s) => states.push(s),
  });
  await t.runNext();
  assert.equal(frames.length, 0);
  assert.equal(states[0].kind, 'paused');
  assert.match(states[0].message, /photographs for a reading/);
  assert.equal(t.queue[0].delay, PAUSED_RETRY_MS);
});

test('turned off on the glasses: stops at once and says so', async () => {
  const t = fakeTimers();
  const states = [];
  startPreviewLoop({
    ...t,
    fetchFrame: async () => { throw Object.assign(new Error('off'), { status: 403, code: 'preview_disabled' }); },
    onState: (s) => states.push(s),
  });
  await t.runNext();
  assert.equal(states.at(-1).kind, 'disabled');
  assert.equal(t.queue.length, 0);
});

test('older glasses without /preview: stops at once', async () => {
  const t = fakeTimers();
  const states = [];
  startPreviewLoop({ ...t, fetchFrame: async () => { throw Object.assign(new Error('nf'), { status: 404 }); }, onState: (s) => states.push(s) });
  await t.runNext();
  assert.equal(states.at(-1).kind, 'unsupported');
  assert.equal(t.queue.length, 0);
});

test('network errors retry, then stop after MAX_FAILURES in a row', async () => {
  const t = fakeTimers();
  const states = [];
  startPreviewLoop({ ...t, fetchFrame: async () => { throw Object.assign(new Error('down'), { status: 0 }); }, onState: (s) => states.push(s) });
  for (let i = 0; i < MAX_FAILURES; i += 1) await t.runNext();
  assert.equal(states.at(-1).kind, 'stopped');
  assert.equal(t.queue.length, 0);
});

test('stop() abandons a request in flight: its frame is never shown', async () => {
  const t = fakeTimers();
  const frames = [];
  let release;
  const loop = startPreviewLoop({
    ...t,
    fetchFrame: () => new Promise((resolve) => { release = () => resolve(frame(1)); }),
    onReply: (r) => frames.push(r),
  });
  const pending = t.runNext();
  loop.stop();
  release();
  await pending;
  assert.equal(frames.length, 0);
  assert.equal(t.queue.length, 0);
});

test('boxes are scaled from full-frame coordinates, whatever size the JPEG was sent at', () => {
  const layout = previewLayout(frame(1), 320);          // 640x480 frame into a 320 px view
  assert.equal(layout.height, 240);
  const [box] = layout.boxes;
  assert.deepEqual([box.left, box.top, box.width, box.height], [32, 24, 128, 96]);
  assert.match(box.label, /car 82% #3/);
  assert.deepEqual(previewLayout(null, 320), { height: 0, boxes: [] });
});

test('image uri and caption', () => {
  assert.equal(imageUri(frame(1)), 'data:image/jpeg;base64,AAAA');
  assert.equal(imageUri({ image: null }), null);
  assert.equal(previewCaption(frame(7), 10), 'Frame #7 · 0.1 s old · 1 object(s) · 29 KB/frame · up to 10 FPS');
});
