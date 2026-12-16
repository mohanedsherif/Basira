// Runs the real mobile client against a real Basira API server.
// Started by tests/test_mobile_contract.py:  node tests/contract.mjs <base url> <token>
import assert from 'node:assert/strict';

import { TERMINAL_SOS_STATES, createClient, newRequestId, pairWithCode } from '../src/api.js';
import { audioStatus, canCancelSos, sosHistoryRows } from '../src/status.js';

const [baseUrl, token] = process.argv.slice(2);
const client = createClient({ baseUrl, token });

assert.deepEqual(await client.health(), { ok: true });

const status = await client.status();
assert.equal(typeof status.camera.connected, 'boolean');
assert.equal(typeof status.detector.detection_state, 'string');
assert.equal(typeof status.language, 'string');
assert.equal(status.sos.dry_run, true, 'contract test must only ever run in dry run');

const detections = await client.detections();
assert.ok(Array.isArray(detections.boxes) && Array.isArray(detections.alerts));
for (const box of detections.boxes) {
  assert.ok('label' in box && 'priority' in box && 'direction' in box && 'dist' in box);
}

assert.equal((await client.command('summary')).accepted, true);
assert.equal(typeof (await client.command('mute')).muted, 'boolean');
await client.command('mute');
assert.equal((await client.settings({ language: 'ar' })).language, 'ar');

const requestId = newRequestId();
const first = await client.sos({ requestId, message: 'contract test' });
assert.equal(first.created, true);
assert.ok(TERMINAL_SOS_STATES.includes(first.event.status));
const repeat = await client.sos({ requestId, message: 'contract test' });
assert.equal(repeat.created, false);
assert.equal(repeat.event.id, first.event.id);
const event = await client.sosEvent(first.event.id);
assert.ok(event.history.length >= 1);

// Roadmap 2.9: history and cancel, as the app uses them.
const { events } = await client.sosList();
const rows = sosHistoryRows(events);
assert.ok(rows.some((row) => row.id === first.event.id && row.status === first.event.status));
assert.equal(canCancelSos(first.event), false, 'a dry-run alert has already ended');
await assert.rejects(client.sosCancel(first.event.id), (e) => e.status === 409);

// Voice fields the app's audio/mute banner reads, from the real voice engine.
for (const field of ['running', 'muted', 'audio_output_ok', 'spoken', 'failed']) {
  assert.ok(field in status.voice, `status.voice.${field} is missing`);
}
assert.ok(['ok', 'warning', 'danger'].includes(audioStatus(status).level));

assert.ok(Array.isArray((await client.faces()).faces));

// Pairing: a paired client opens a window, a new phone exchanges the code for the token.
const { pin } = await client.startPairing();
const paired = await pairWithCode({ address: baseUrl, code: pin });
assert.equal(paired.token, token);
await assert.rejects(pairWithCode({ address: baseUrl, code: pin }), (e) => e.status === 409);

// Live preview (opt-in on the glasses, off in the app by default; the contract only checks what
// the glasses serve once it is enabled).
const preview = await client.preview();
assert.equal(preview.paused, null);
assert.match(preview.session, /^[0-9a-f]{8}$/);
assert.equal(preview.frame_id, 5);
assert.deepEqual([preview.width, preview.height], [640, 480]);
assert.ok(preview.image_width <= 640 && preview.image_height <= 480);
const jpeg = Buffer.from(preview.image, 'base64');
assert.ok(jpeg[0] === 0xff && jpeg[1] === 0xd8, 'preview image is a JPEG');
assert.equal(jpeg.length, preview.bytes);
assert.equal(preview.objects[0].label, 'car');
assert.deepEqual(preview.objects[0].bbox, [1, 2, 3, 4]);
const unchanged = await client.preview({ after: preview.frame_id, session: preview.session });
assert.equal(unchanged.unchanged, true);
assert.equal(unchanged.image, null);
const otherRun = await client.preview({ after: preview.frame_id, session: '0badc0de' });
assert.equal(otherRun.unchanged, false, 'a frame id of another run of the glasses is not "already shown"');
assert.ok(otherRun.image);

const wrongToken = createClient({ baseUrl, token: 'wrong' });
await assert.rejects(wrongToken.status(), (e) => e.status === 401);
await assert.rejects(wrongToken.preview(), (e) => e.status === 401);

console.log('CONTRACT OK');
