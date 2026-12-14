// node --test tests/api.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';

import {
  ApiError,
  TERMINAL_SOS_STATES,
  createClient,
  describeSosStatus,
  normaliseBaseUrl,
  pairWithCode,
} from '../src/api.js';

function reply(status, body) {
  return { ok: status < 400, status, json: async () => body };
}

test('adds the scheme and default port', () => {
  assert.equal(normaliseBaseUrl('192.168.1.20'), 'http://192.168.1.20:8765');
  assert.equal(normaliseBaseUrl(' pi.local:9000/ '), 'http://pi.local:9000');
  assert.equal(normaliseBaseUrl('https://glasses'), 'https://glasses:8765');
  assert.equal(normaliseBaseUrl('   '), '');
});

test('sends the bearer token', async () => {
  let seen;
  const client = createClient({
    baseUrl: 'http://x',
    token: 'abc',
    fetchImpl: async (url, options) => {
      seen = { url, options };
      return reply(200, {});
    },
  });
  await client.status();
  assert.equal(seen.url, 'http://x/status');
  assert.equal(seen.options.headers.Authorization, 'Bearer abc');
});

test('reports server errors with their status', async () => {
  const client = createClient({ baseUrl: 'http://x', token: 't', fetchImpl: async () => reply(401, { error: 'unauthorized' }) });
  await assert.rejects(client.status(), (e) => e instanceof ApiError && e.status === 401 && e.message === 'unauthorized');
});

test('reports an unreachable device without crashing', async () => {
  const client = createClient({
    baseUrl: 'http://x',
    token: 't',
    fetchImpl: async () => {
      throw new TypeError('Network request failed');
    },
  });
  await assert.rejects(client.status(), (e) => e.status === 0 && e.message === 'Cannot reach the glasses');
});

test('gives up on a device that never answers', async () => {
  const client = createClient({
    baseUrl: 'http://x',
    token: 't',
    timeoutMs: 20,
    fetchImpl: (url, { signal }) => new Promise((resolve, reject) => {
      signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    }),
  });
  await assert.rejects(client.status(), /did not answer/);
});

test('survives a non-JSON error page', async () => {
  const client = createClient({
    baseUrl: 'http://x',
    token: 't',
    fetchImpl: async () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError('html'); } }),
  });
  await assert.rejects(client.status(), /502/);
});

test('sends the idempotency key with an SOS', async () => {
  let body;
  const client = createClient({
    baseUrl: 'http://x',
    token: 't',
    fetchImpl: async (url, options) => {
      body = JSON.parse(options.body);
      return reply(200, { created: true, event: { id: '1', status: 'pending' } });
    },
  });
  await client.sos({ requestId: 'r1', message: 'help' });
  assert.equal(body.request_id, 'r1');
});

test('no SOS wording claims delivery', () => {
  for (const status of [...TERMINAL_SOS_STATES, 'pending', 'sending', 'retrying']) {
    assert.doesNotMatch(describeSosStatus(status), /\bdelivered\b/i);
  }
  assert.match(describeSosStatus('accepted'), /cannot confirm/);
  assert.match(describeSosStatus('unknown'), /may or may not/);
  assert.match(describeSosStatus('dry_run'), /nothing was sent/i);
});

// ── Roadmap 2.3: pairing with the 6-digit code from pair_phone.sh ──

test('pairing sends the code without any token and returns the connection', async () => {
  let seen;
  const connection = await pairWithCode({
    address: '192.168.100.20',
    code: ' 123 456 ',
    fetchImpl: async (url, options) => {
      seen = { url, options };
      return reply(200, { token: 'from-the-glasses' });
    },
  });
  assert.equal(seen.url, 'http://192.168.100.20:8765/pair');
  assert.equal(seen.options.method, 'POST');
  assert.equal(seen.options.headers.Authorization, undefined);
  assert.deepEqual(JSON.parse(seen.options.body), { pin: '123456' });
  assert.deepEqual(connection, { baseUrl: 'http://192.168.100.20:8765', token: 'from-the-glasses' });
});

test('a malformed code or address never reaches the network', async () => {
  const fetchImpl = async () => assert.fail('no request expected');
  await assert.rejects(pairWithCode({ address: '192.168.1.2', code: '12345', fetchImpl }), /6 digits/);
  await assert.rejects(pairWithCode({ address: ' ', code: '123456', fetchImpl }), /address/);
});

test('pairing errors are explained', async () => {
  const answer = (status) => async () => reply(status, { error: 'x' });
  await assert.rejects(pairWithCode({ address: 'pi', code: '123456', fetchImpl: answer(403) }), /Wrong pairing code/);
  await assert.rejects(pairWithCode({ address: 'pi', code: '123456', fetchImpl: answer(409) }), /pair_phone\.sh/);
  await assert.rejects(pairWithCode({ address: 'pi', code: '123456', fetchImpl: answer(500) }), /x/);
});

// ── Roadmap 2.9: SOS cancel and history, audio and mute status ──

import { audioStatus, canCancelSos, cancelErrorMessage, sosHistoryRows } from '../src/status.js';

test('only alerts waiting to be sent can be cancelled', () => {
  for (const status of ['pending', 'retrying']) assert.equal(canCancelSos({ status }), true);
  for (const status of ['sending', 'accepted', 'failed', 'unknown', 'dry_run', 'cancelled']) {
    assert.equal(canCancelSos({ status }), false, status);
  }
  assert.equal(canCancelSos(null), false);
});

test('a refused cancel is explained, not reported as cancelled', () => {
  assert.match(cancelErrorMessage({ status: 409, message: 'alert cannot be cancelled' }), /Too late to cancel/);
  assert.match(cancelErrorMessage({ status: 0, message: 'Cannot reach the glasses' }), /Cannot reach/);
});

test('cancel calls the API with the alert id', async () => {
  let seen;
  const client = createClient({
    baseUrl: 'http://x',
    token: 't',
    fetchImpl: async (url, options) => {
      seen = { url, method: options.method };
      return reply(200, { id: 'a/b', status: 'cancelled' });
    },
  });
  assert.equal((await client.sosCancel('a/b')).status, 'cancelled');
  assert.deepEqual(seen, { url: 'http://x/sos/a%2Fb/cancel', method: 'POST' });
});

test('history rows carry honest wording and the cancel rule', () => {
  const rows = sosHistoryRows([
    { id: '2', created_at: 1763730000, source: 'mobile', status: 'retrying' },
    { id: '1', created_at: 1763720000, source: 'button', status: 'unknown' },
  ]);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].cancellable, true);
  assert.equal(rows[1].cancellable, false);
  assert.match(rows[1].text, /may or may not/);
  assert.match(rows[0].when, /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  assert.equal(sosHistoryRows(undefined).length, 0);
  assert.equal(sosHistoryRows(Array.from({ length: 30 }, (_, i) => ({ id: `${i}`, created_at: 0, status: 'failed' }))).length, 10);
});

test('audio status puts a missing speaker before mute', () => {
  const voice = (fields) => ({ voice: { running: true, muted: false, audio_output_ok: true, spoken: 3, failed: 0, ...fields } });
  assert.equal(audioStatus(voice({})).level, 'ok');
  assert.deepEqual(audioStatus(voice({ muted: true })),
    { level: 'warning', text: 'Muted: only danger warnings and SOS messages are spoken.' });
  assert.equal(audioStatus(voice({ audio_output_ok: false, failed: 2 })).level, 'danger');
  assert.equal(audioStatus(voice({ audio_output_ok: false, failed: 2, muted: true })).level, 'danger');
  assert.equal(audioStatus(voice({ audio_output_ok: false, spoken: 0 })).level, 'warning');   // not played yet
  assert.equal(audioStatus(voice({ running: false })).level, 'danger');
  assert.equal(audioStatus({}).level, 'warning');
});
