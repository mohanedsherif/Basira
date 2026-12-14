// node --test tests/connection.test.mjs
// Polling, timeouts, offline start-up and reconnection, with a fake Pi in place of the glasses.
import assert from 'node:assert/strict';
import test from 'node:test';

import { createClient, pairWithCode } from '../src/api.js';
import { POLL_INTERVAL_MS, startPolling } from '../src/poller.js';
import { connectionErrorMessage, connectionState } from '../src/status.js';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });

// A fetch that never answers until aborted: what iOS does when the Pi is switched off.
function hangingFetch(counter) {
  return (url, { signal }) => new Promise((_, reject) => {
    counter.started += 1;
    counter.inFlight += 1;
    counter.max = Math.max(counter.max, counter.inFlight);
    signal.addEventListener('abort', () => {
      counter.inFlight -= 1;
      reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
    });
  });
}

// ── Backoff and the polling loop ──

test('waits 2 s between rounds, counted from the end of the previous round', async () => {
  assert.equal(POLL_INTERVAL_MS, 2000);
  const delays = [];
  let rounds = 0;
  const poller = startPolling({
    tick: async () => { rounds += 1; },
    setTimer: (fn, ms) => { delays.push(ms); return rounds < 3 ? setTimeout(fn, 0) : null; },
    clearTimer: () => {},
  });
  await sleep(200);
  poller.stop();
  assert.deepEqual(delays, [2000, 2000, 2000]);
});

test('retries after 0.5 s while offline, back to 2 s once the glasses answer', async () => {
  const delays = [];
  const outcomes = [false, false, true, true];
  let i = 0;
  const poller = startPolling({
    tick: async () => { if (!outcomes[i++]) throw new Error('Cannot reach the glasses'); },
    setTimer: (fn, ms) => { delays.push(ms); return i < outcomes.length ? setTimeout(fn, 0) : null; },
    clearTimer: () => {},
  });
  await sleep(200);
  poller.stop();
  assert.deepEqual(delays, [500, 500, 2000, 2000]);
});

test('a round never starts while the previous one is still waiting', async () => {
  const counter = { started: 0, inFlight: 0, max: 0 };
  const client = createClient({ baseUrl: 'http://pi', token: 't', readTimeoutMs: 60, fetchImpl: hangingFetch(counter) });
  const failures = [];
  const poller = startPolling({
    tick: () => Promise.all([client.status(), client.detections(), client.sosList()]),
    onFailure: (error, n) => failures.push(n),
    intervalMs: 10,
    offlineRetryMs: 10,
  });
  await sleep(400);
  poller.stop();
  // One round is three requests; the old setInterval loop reached 10 at once with the Pi off.
  assert.equal(counter.max, 3);
  assert.ok(failures.length >= 2, `expected several failed rounds, got ${failures.length}`);
  assert.deepEqual(failures.slice(0, 3), [1, 2, 3]);
});

test('reconnects on its own when the glasses come back', async () => {
  let up = false;
  const events = [];
  const poller = startPolling({
    tick: async () => {
      if (!up) throw Object.assign(new Error('Cannot reach the glasses'), { status: 0 });
      return 'status';
    },
    onSuccess: () => events.push('online'),
    onFailure: () => events.push('offline'),
    intervalMs: 5,
    offlineRetryMs: 5,
  });
  await sleep(60);
  up = true;
  await sleep(60);
  poller.stop();
  assert.equal(events[0], 'offline');
  assert.ok(events.includes('online'));
  assert.equal(events.at(-1), 'online');
  // Once back online it polls at the normal pace again (several successes in 60 ms at 5 ms).
  assert.ok(events.filter((e) => e === 'online').length >= 3);
});

test('pollNow during a round queues exactly one more round, never a parallel one', async () => {
  let running = 0;
  let maxRunning = 0;
  let rounds = 0;
  const poller = startPolling({
    tick: async () => {
      running += 1;
      maxRunning = Math.max(maxRunning, running);
      rounds += 1;
      await sleep(30);
      running -= 1;
    },
    intervalMs: 10_000,
  });
  await sleep(5);
  poller.pollNow();
  poller.pollNow();
  poller.pollNow();
  await sleep(100);
  poller.stop();
  assert.equal(maxRunning, 1);
  assert.equal(rounds, 2);
});

test('a stopped poller ignores the answer of a round still in flight', async () => {
  const seen = [];
  const poller = startPolling({
    tick: async () => { await sleep(20); return 'late'; },
    onSuccess: (value) => seen.push(value),
    intervalMs: 5,
  });
  poller.stop();
  await sleep(50);
  assert.deepEqual(seen, []);
});

// ── Timeouts ──

test('status reads give up at the short read timeout, actions keep the longer one', async () => {
  const timings = {};
  const fetchImpl = (url, { signal }) => new Promise((_, reject) => {
    const begun = Date.now();
    signal.addEventListener('abort', () => {
      timings[new URL(url).pathname] = Date.now() - begun;
      reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
    });
  });
  const client = createClient({ baseUrl: 'http://pi', token: 't', fetchImpl, readTimeoutMs: 30, timeoutMs: 120 });
  await assert.rejects(client.status(), /did not answer in time/);
  await assert.rejects(client.command('read'), /did not answer in time/);
  assert.ok(timings['/status'] < 100, `status waited ${timings['/status']} ms`);
  assert.ok(timings['/commands/read'] >= 110, `command waited only ${timings['/commands/read']} ms`);
});

test('the default read timeout is 3 s and the action timeout 5 s', async () => {
  const seen = [];
  const realSetTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms) => { seen.push(ms); return realSetTimeout(fn, 0); };
  try {
    const fetchImpl = (url, { signal }) => new Promise((_, reject) => {
      signal.addEventListener('abort', () => reject(Object.assign(new Error('a'), { name: 'AbortError' })));
    });
    const client = createClient({ baseUrl: 'http://pi', token: 't', fetchImpl });
    await assert.rejects(client.status());
    await assert.rejects(client.sos({ requestId: 'r', message: 'm' }));
  } finally {
    globalThis.setTimeout = realSetTimeout;
  }
  assert.deepEqual(seen, [3000, 5000]);
});

// ── Pairing and authentication ──

test('an expired or already-used pairing code asks for a new one', async () => {
  const expired = async () => reply(409, { error: 'pairing is not open' });
  await assert.rejects(
    pairWithCode({ address: '192.168.100.185', code: '123456', fetchImpl: expired }),
    (e) => e.status === 409 && /expired/.test(e.message) && /pair_phone\.sh/.test(e.message),
  );
});

test('pairing with the glasses off fails with a clear message instead of hanging', async () => {
  const counter = { started: 0, inFlight: 0, max: 0 };
  const begun = Date.now();
  await assert.rejects(
    pairWithCode({ address: '192.168.100.185', code: '123456', timeoutMs: 40, fetchImpl: hangingFetch(counter) }),
    /did not answer in time/,
  );
  assert.ok(Date.now() - begun < 500);
  assert.equal(counter.inFlight, 0, 'the request is aborted, not left open');
});

test('a rejected saved token tells the user to pair again', async () => {
  const client = createClient({ baseUrl: 'http://pi', token: 'old', fetchImpl: async () => reply(401, { error: 'unauthorized' }) });
  const error = await client.status().catch((e) => e);
  assert.equal(error.status, 401);
  assert.match(connectionErrorMessage(error), /pair_phone\.sh/);
  assert.equal(connectionErrorMessage({ status: 0, message: 'Cannot reach the glasses' }), 'Cannot reach the glasses');
  assert.equal(connectionErrorMessage(undefined), 'Cannot reach the glasses');
});

// ── Start-up states ──

test('start-up shows Connecting, then Online or Offline, never a blank Offline at first', () => {
  const client = {};
  // Reading SecureStore.
  assert.equal(connectionState({ restoring: true, client: null, online: false, answered: false }).text, 'Connecting');
  // Saved connection found, waiting for the first answer.
  assert.equal(connectionState({ restoring: false, client, online: false, answered: false }).text, 'Connecting');
  // The glasses are off.
  assert.equal(connectionState({ restoring: false, client, online: false, answered: true }).text, 'Offline');
  // First launch, nothing saved.
  assert.equal(connectionState({ restoring: false, client: null, online: false, answered: false }).text, 'Offline');
  assert.equal(connectionState({ restoring: false, client, online: true, answered: true }).label, 'Glasses connected');
});

test('offline start-up: the first failure is reported within the read timeout', async () => {
  const counter = { started: 0, inFlight: 0, max: 0 };
  const client = createClient({ baseUrl: 'http://pi', token: 't', readTimeoutMs: 50, fetchImpl: hangingFetch(counter) });
  const begun = Date.now();
  const firstFailure = await new Promise((resolve) => {
    const poller = startPolling({
      tick: () => Promise.all([client.status(), client.detections(), client.sosList()]),
      onFailure: (error) => { poller.stop(); resolve({ error, ms: Date.now() - begun }); },
    });
  });
  assert.equal(firstFailure.error.status, 0);
  assert.ok(firstFailure.ms < 300, `took ${firstFailure.ms} ms`);
});
