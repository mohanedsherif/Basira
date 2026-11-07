// node --test tests/api.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';

import {
  ApiError,
  TERMINAL_SOS_STATES,
  createClient,
  describeSosStatus,
  normaliseBaseUrl,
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
