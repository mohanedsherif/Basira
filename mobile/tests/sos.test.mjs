// SOS on the phone (src/sos.js): location never blocks the alert, presses survive a lost
// connection without becoming a second alert, and the wording keeps "accepted by Telegram" apart
// from "a contact replied".
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createClient } from '../src/api.js';
import {
  FOLLOW_ACK_MS,
  QUEUE_MAX_AGE_MS,
  contactFormError,
  contactRows,
  createSosQueue,
  describeSosEvent,
  phoneLocation,
  positionToLocation,
  prepareLocation,
  pressSos,
  shouldFollowSos,
} from '../src/sos.js';
import { canMarkFalseAlarm, sosHistoryRows } from '../src/status.js';

const NOW = 1_800_000_000_000;
const now = () => NOW;

function memoryStorage() {
  let value = null;
  return { get: async () => value, set: async (v) => { value = v; }, raw: () => value };
}

function fakeLocation({ permission = 'granted', last = null, fresh = null, freshDelayMs = 0, lastDelayMs = 0,
  current = permission } = {}) {
  const wait = (ms, v) => new Promise((resolve) => setTimeout(() => resolve(v), ms));
  const fake = {
    requests: 0,
    Accuracy: { High: 4 },
    getForegroundPermissionsAsync: async () => ({ status: current }),
    requestForegroundPermissionsAsync: async () => { fake.requests += 1; return { status: permission }; },
    getLastKnownPositionAsync: () => wait(lastDelayMs, last),
    getCurrentPositionAsync: () => wait(freshDelayMs, fresh),
  };
  return fake;
}

const position = (ageMs, accuracy = 12) => ({
  coords: { latitude: 30.0444, longitude: 31.2357, accuracy },
  timestamp: NOW - ageMs,
});

function fakeClient({ fail = null } = {}) {
  const calls = [];
  return {
    calls,
    sos: async (body) => {
      calls.push(['sos', body]);
      if (fail) {
        const error = fail();
        if (error) throw error;
      }
      return { created: true, event: { id: `e-${body.requestId}`, status: 'pending', created_at: NOW / 1000 } };
    },
    sosLocation: async (id, loc) => {
      calls.push(['location', id, loc]);
      return { id, status: 'accepted', latitude: loc.latitude };
    },
  };
}

// ── location ────────────────────────────────────────────────────────────

test('a recent last-known position goes out with the alert', async () => {
  const loc = await phoneLocation(fakeLocation({ last: position(30_000) }), { now });
  assert.equal(loc.location_status, 'available');
  assert.equal(loc.location_source, 'last_known');
  assert.equal(loc.accuracy_m, 12);
  assert.equal(loc.location_at, (NOW - 30_000) / 1000);
});

test('an old last-known position is not passed off as current', async () => {
  const loc = await phoneLocation(fakeLocation({ last: position(10 * 60_000) }), { now });
  assert.deepEqual(loc, { location_status: 'no_fix' });
});

test('denied permission and a missing location module are reported, not hidden', async () => {
  assert.deepEqual(await phoneLocation(fakeLocation({ permission: 'denied' }), { now }),
    { location_status: 'permission_denied' });
  assert.deepEqual(await phoneLocation(null, { now }), { location_status: 'unavailable' });
});

test('a slow location service cannot hold the alert past its budget', async () => {
  const started = Date.now();
  const loc = await phoneLocation(fakeLocation({ last: position(0), lastDelayMs: 5000 }), { now, budgetMs: 50 });
  assert.deepEqual(loc, { location_status: 'no_fix' });
  assert.ok(Date.now() - started < 1000);
});

test('a throwing location service is treated as no fix', async () => {
  const broken = { requestForegroundPermissionsAsync: async () => { throw new Error('boom'); } };
  assert.deepEqual(await phoneLocation(broken, { now }), { location_status: 'no_fix' });
});

test('positions without coordinates are rejected', () => {
  assert.equal(positionToLocation({ coords: { latitude: NaN, longitude: 1 } }, 'fresh'), null);
  assert.equal(positionToLocation(null, 'fresh'), null);
});

// ── pressing SOS ─────────────────────────────────────────────────────────

test('a press sends at once with no position, then follows with a fresh fix', async () => {
  const client = fakeClient();
  const queue = createSosQueue(memoryStorage(), { now });
  const Location = fakeLocation({ fresh: position(0, 8) });
  const result = await pressSos({ client, queue, Location, requestId: 'r1', now });
  assert.equal(client.calls[0][0], 'sos');
  assert.equal(client.calls[0][1].location.location_status, 'no_fix');
  await result.follow;
  const [kind, id, loc] = client.calls[1];
  assert.equal(kind, 'location');
  assert.equal(id, 'e-r1');
  assert.equal(loc.location_source, 'fresh');
  assert.deepEqual(await queue.pending(), []);
});

test('the API client sends the location fields the glasses validate', async () => {
  let body;
  const client = createClient({
    baseUrl: 'http://x', token: 't',
    fetchImpl: async (url, options) => {
      body = JSON.parse(options.body);
      return { ok: true, status: 200, json: async () => ({ created: true, event: { id: '1' } }) };
    },
  });
  await client.sos({ requestId: 'r', message: 'm', location: positionToLocation(position(0), 'fresh') });
  assert.equal(body.request_id, 'r');
  assert.equal(body.location_status, 'available');
  assert.equal(body.location_source, 'fresh');
  assert.equal(typeof body.accuracy_m, 'number');
});

test('a press that cannot reach the glasses is kept with its request id', async () => {
  const storage = memoryStorage();
  const queue = createSosQueue(storage, { now });
  const client = fakeClient({ fail: () => Object.assign(new Error('Network request failed'), {}) });
  const result = await pressSos({ client, queue, Location: null, requestId: 'r2', now });
  assert.equal(result.queued, true);
  const pending = await queue.pending();
  assert.equal(pending.length, 1);
  assert.equal(pending[0].requestId, 'r2');
  assert.equal(pending[0].location.location_status, 'unavailable');
  // A restarted app reads the same storage and resends the SAME request id.
  const again = createSosQueue(storage, { now: () => NOW + 30_000 });
  const ok = fakeClient();
  const flushed = await again.flush(ok);
  assert.equal(flushed.sent.length, 1);
  assert.equal(ok.calls[0][1].requestId, 'r2');
  assert.deepEqual(await again.pending(), []);
});

test('a press resent late says so in its message', async () => {
  const storage = memoryStorage();
  const queue = createSosQueue(storage, { now });
  await queue.add({ requestId: 'r3', message: 'Sent from the mobile app', location: { location_status: 'no_fix' } });
  const later = createSosQueue(storage, { now: () => NOW + 5 * 60_000 });
  const client = fakeClient();
  await later.flush(client);
  assert.match(client.calls[0][1].message, /pressed 5 min earlier/);
});

test('a press too old to be useful is reported, never sent silently', async () => {
  const storage = memoryStorage();
  await createSosQueue(storage, { now }).add({ requestId: 'old', message: 'x', location: {} });
  const client = fakeClient();
  const result = await createSosQueue(storage, { now: () => NOW + QUEUE_MAX_AGE_MS + 1 }).flush(client);
  assert.equal(result.expired.length, 1);
  assert.equal(client.calls.length, 0);
});

test('a press the glasses refuse is dropped and reported', async () => {
  const queue = createSosQueue(memoryStorage(), { now });
  await queue.add({ requestId: 'bad', message: 'x', location: {} });
  const client = fakeClient({ fail: () => Object.assign(new Error('bad request'), { status: 400 }) });
  const result = await queue.flush(client);
  assert.equal(result.rejected.length, 1);
  assert.deepEqual(await queue.pending(), []);
});

test('a still-unreachable press stays queued for the next try', async () => {
  const queue = createSosQueue(memoryStorage(), { now });
  await queue.add({ requestId: 'r4', message: 'x', location: {} });
  const result = await queue.flush(fakeClient({ fail: () => Object.assign(new Error('timeout'), { status: 408 }) }));
  assert.equal(result.failed.length, 1);
  assert.equal((await queue.pending()).length, 1);
});

test('the queue keeps only the newest presses', async () => {
  const queue = createSosQueue(memoryStorage(), { now });
  for (let i = 0; i < 8; i += 1) await queue.add({ requestId: `r${i}`, message: 'x', location: {} });
  const ids = (await queue.pending()).map((e) => e.requestId);
  assert.deepEqual(ids, ['r3', 'r4', 'r5', 'r6', 'r7']);
});

test('corrupt queue storage does not crash the app', async () => {
  const queue = createSosQueue({ get: async () => '{not json', set: async () => {} }, { now });
  assert.deepEqual(await queue.pending(), []);
});

// ── status wording ───────────────────────────────────────────────────────

test('accepted is never worded as seen by a person', () => {
  const text = describeSosEvent({ status: 'accepted', recipients: 2, accepted_count: 2, acknowledged_count: 0 });
  assert.match(text, /No one has replied yet/);
  assert.doesNotMatch(text, /delivered|saw/i);
});

test('a contact reply is reported as a reply', () => {
  const text = describeSosEvent({ status: 'accepted', recipients: 2, accepted_count: 2, acknowledged_count: 1 });
  assert.match(text, /1 of 2 contact\(s\) replied/);
});

test('partial acceptance while retrying is explicit', () => {
  const text = describeSosEvent({ status: 'retrying', recipients: 3, accepted_count: 1, acknowledged_count: 0 });
  assert.match(text, /1 of 3 contacts\. Still trying the others/);
});

test('location wording follows the status the glasses stored', () => {
  assert.match(describeSosEvent({ status: 'dry_run', location_status: 'permission_denied' }), /permission is off/);
  assert.match(describeSosEvent({ status: 'dry_run', latitude: 1, longitude: 2, accuracy_m: 14.6 }),
    /within about 15 m/);
});

test('history rows use the full wording and the false-alarm rule', () => {
  const rows = sosHistoryRows([
    { id: '1', created_at: NOW / 1000, source: 'mobile', status: 'accepted', recipients: 1, accepted_count: 1 },
    { id: '2', created_at: NOW / 1000, source: 'button', status: 'pending' },
  ]);
  assert.equal(rows[0].falseAlarm, true);
  assert.equal(rows[1].falseAlarm, false);
  assert.equal(canMarkFalseAlarm({ status: 'unknown' }), true);
  assert.equal(canMarkFalseAlarm({ status: 'failed' }), false);
});

test('the app keeps following an accepted alert for a contact reply, then stops', () => {
  const event = { status: 'accepted', created_at: NOW / 1000, accepted_count: 1, acknowledged_count: 0 };
  assert.equal(shouldFollowSos(event, NOW + 60_000), true);
  assert.equal(shouldFollowSos(event, NOW + FOLLOW_ACK_MS + 1), false);
  assert.equal(shouldFollowSos({ ...event, acknowledged_count: 1 }, NOW), false);
  assert.equal(shouldFollowSos({ status: 'retrying' }, NOW), true);
  assert.equal(shouldFollowSos({ status: 'failed' }, NOW), false);
});

// ── contacts ─────────────────────────────────────────────────────────────

test('contact form checks the chat id before it reaches the glasses', () => {
  assert.equal(contactFormError({ name: 'Mona', address: '123456789' }), null);
  assert.match(contactFormError({ name: '', address: '123456789' }), /name/);
  assert.match(contactFormError({ name: 'Mona', address: '@mona' }), /chat id/);
});

test('contact rows show only the masked id and the tested state', () => {
  const [row] = contactRows([{ id: 'c1', name: 'Mona', address: '…6789', enabled: true, verified: false }]);
  assert.equal(row.title, 'Mona');
  assert.match(row.detail, /…6789, not tested yet/);
});

// ── Phase 3 review ───────────────────────────────────────────────────────

test('permission is asked ahead of time, and only checked at the press', async () => {
  const Location = fakeLocation({ current: 'undetermined', permission: 'granted', last: position(1000) });
  assert.equal(await prepareLocation(Location), 'granted');
  assert.equal(Location.requests, 1);
  const granted = fakeLocation({ current: 'granted', last: position(1000) });
  await phoneLocation(granted, { now });
  assert.equal(granted.requests, 0);                 // no system dialog during the emergency
  assert.equal(await prepareLocation(null), null);
});

test('a refused token keeps the press for after pairing again', async () => {
  const queue = createSosQueue(memoryStorage(), { now });
  const result = await pressSos({ client: fakeClient({ fail: () => Object.assign(new Error('unauthorized'), { status: 401 }) }),
    queue, Location: null, requestId: 'r401', now });
  assert.equal(result.queued, true);
  assert.equal((await queue.pending())[0].requestId, 'r401');
});

test('a press added while a flush runs is not lost', async () => {
  const storage = memoryStorage();
  const queue = createSosQueue(storage, { now });
  await queue.add({ requestId: 'a', message: 'x', location: {} });
  let release;
  const slow = { sos: (body) => new Promise((resolve) => { release = () => resolve({ event: { id: body.requestId } }); }) };
  const flushing = queue.flush(slow);
  await new Promise((r) => setTimeout(r, 0));
  const adding = queue.add({ requestId: 'b', message: 'y', location: {} });
  release();
  await flushing;
  await adding;
  assert.deepEqual((await queue.pending()).map((e) => e.requestId), ['b']);
});
