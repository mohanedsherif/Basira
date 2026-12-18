// node --test tests/health.test.mjs
// The health panel and the reading-service check: what the user sees before a demonstration.
import assert from 'node:assert/strict';
import test from 'node:test';

import { checkService, describeServiceHealth, recognizeImages } from '../src/cloudOcr.js';
import { HOSTNAME_KEY, createCredentialStore } from '../src/credentials.js';
import { connectionState, healthRows } from '../src/status.js';

const ENDPOINT = 'https://basira-ocr.example.app';
const TOKEN = 'k7m2p-9xq4r-t8w3n-b6c5d';
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });

function service(status, body) {
  const calls = [];
  const fetchImpl = async (url, init) => { calls.push({ url, init }); return reply(status, body); };
  return { fetchImpl, calls };
}

const READY = { service: 'basira-cloud-ocr', ready: true, configured: true, problems: [], model: 'gpt-6-luna',
  provider: { state: 'ok', code: null }, limits: { used_today: 2, per_day: 300 }, limit_reached: false };

// ── checkService ──

test('nothing is sent before the address and token are set, or while cloud reading is off', async () => {
  const { fetchImpl, calls } = service(200, READY);
  assert.equal((await checkService({ endpoint: '', token: TOKEN, fetchImpl })).state, 'not_set_up');
  assert.equal((await checkService({ endpoint: ENDPOINT, token: '', fetchImpl })).state, 'not_set_up');
  assert.equal((await checkService({ endpoint: 'http://192.168.1.5:8080', token: TOKEN, fetchImpl })).state, 'not_set_up');
  assert.equal((await checkService({ endpoint: ENDPOINT, token: TOKEN, enabled: false, fetchImpl })).state, 'off');
  assert.equal(calls.length, 0);
});

test('a ready service: one authenticated GET to /api/v1/status', async () => {
  const { fetchImpl, calls } = service(200, READY);
  const result = await checkService({ endpoint: `${ENDPOINT}/`, token: TOKEN, fetchImpl });
  assert.equal(result.state, 'ready');
  assert.equal(result.model, 'gpt-6-luna');
  assert.deepEqual(result.limits, { used_today: 2, per_day: 300 });
  assert.equal(calls[0].url, `${ENDPOINT}/api/v1/status`);
  assert.equal(calls[0].init.method, 'GET');
  assert.equal(calls[0].init.headers.Authorization, `Bearer ${TOKEN}`);
});

test('each failure has its own state and wording', async () => {
  const cases = [
    [service(401, { error: { code: 'unauthorized' } }), 'token_refused'],
    [service(200, { ...READY, ready: false, configured: false, problems: ['OPENAI_API_KEY is not set'] }), 'not_configured'],
    [service(200, { ...READY, ready: false, provider: { state: 'error', code: 'provider_auth' } }), 'provider_auth'],
    [service(200, { ...READY, ready: false, provider: { state: 'error', code: 'model_unavailable' } }), 'model_unavailable'],
    [service(200, { ...READY, ready: false, provider: { state: 'error', code: 'something_new' } }), 'provider_error'],
    [service(200, { ...READY, ready: false, limit_reached: true }), 'limit_reached'],
    [service(200, { hello: 'world' }), 'not_basira'],
    [service(502, {}), 'unavailable'],
  ];
  for (const [{ fetchImpl }, expected] of cases) {
    const { state } = await checkService({ endpoint: ENDPOINT, token: TOKEN, fetchImpl });
    assert.equal(state, expected);
    assert.ok(describeServiceHealth(state).text.length > 10);
  }
});

test('no internet and a silent service are told apart', async () => {
  const offline = async () => { throw new TypeError('Network request failed'); };
  assert.equal((await checkService({ endpoint: ENDPOINT, token: TOKEN, fetchImpl: offline })).state, 'no_internet');
  const silent = (url, { signal }) => new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
  });
  assert.equal((await checkService({ endpoint: ENDPOINT, token: TOKEN, fetchImpl: silent, timeoutMs: 20 })).state, 'timeout');
});

test('health wording levels: ready is ok, problems are danger or warning, unknown is unavailable', () => {
  assert.equal(describeServiceHealth('ready').level, 'ok');
  assert.equal(describeServiceHealth('token_refused').level, 'danger');
  assert.equal(describeServiceHealth('limit_reached').level, 'warning');
  assert.equal(describeServiceHealth('off').level, 'off');
  assert.equal(describeServiceHealth('nonsense'), describeServiceHealth('unavailable'));
});

test('a daily ceiling is reported as such to the user, and as rate_limited to the glasses', async () => {
  for (const code of ['daily_limit', 'service_daily_limit', 'daily_budget']) {
    const { fetchImpl } = service(429, { error: { code } });
    await assert.rejects(
      recognizeImages({ endpoint: ENDPOINT, token: TOKEN, images: [new Uint8Array([0xff, 0xd8, 0xff])], fetchImpl }),
      (e) => e.code === 'rate_limited' && /daily|today/i.test(e.message),
    );
  }
  const { fetchImpl } = service(429, { error: { code: 'rate_limited' } });
  await assert.rejects(
    recognizeImages({ endpoint: ENDPOINT, token: TOKEN, images: [new Uint8Array([0xff, 0xd8, 0xff])], fetchImpl }),
    (e) => e.code === 'rate_limited' && /moment/.test(e.message),
  );
});

test('a used-up testing allowance is reported as such', async () => {
  for (const code of ['total_limit', 'total_budget']) {
    const { fetchImpl } = service(429, { error: { code } });
    await assert.rejects(
      recognizeImages({ endpoint: ENDPOINT, token: TOKEN, images: [new Uint8Array([0xff, 0xd8, 0xff])], fetchImpl }),
      (e) => e.code === 'rate_limited' && /allowance/.test(e.message),
    );
  }
});

// ── Health panel rows ──

const STATUS = { camera: { connected: true }, detector: { detection_state: 'ACTIVE' },
  voice: { running: true, audio_output_ok: true, muted: false } };

test('all well: glasses, camera, detection, voice and reading are green', () => {
  const rows = healthRows({ online: true, status: STATUS, reading: describeServiceHealth('ready') });
  assert.deepEqual(rows.map((r) => r.key), ['glasses', 'camera', 'detection', 'voice', 'reading']);
  assert.ok(rows.every((r) => r.level === 'ok'));
});

test('problems are shown, not hidden', () => {
  const rows = healthRows({ online: true,
    status: { ...STATUS, camera: { connected: false }, detector: { detection_state: 'LOADING' } },
    reading: describeServiceHealth('no_internet') });
  const level = Object.fromEntries(rows.map((r) => [r.key, r.level]));
  assert.equal(level.camera, 'danger');
  assert.equal(level.detection, 'danger');
  assert.equal(level.reading, 'danger');
});

test('offline or searching: only the glasses row (and reading), no stale camera state', () => {
  const searching = healthRows({ online: false, searching: true, status: STATUS, reading: null });
  assert.deepEqual(searching.map((r) => [r.key, r.level]), [['glasses', 'warning']]);
  const offline = healthRows({ online: false, status: STATUS, reading: describeServiceHealth('ready') });
  assert.deepEqual(offline.map((r) => r.key), ['glasses', 'reading']);
  assert.equal(offline[0].level, 'danger');
});

test('the header pill says Searching while the glasses are looked for', () => {
  assert.equal(connectionState({ client: {}, online: false, answered: true, searching: true }).text, 'Searching');
  assert.equal(connectionState({ client: {}, online: true, answered: true, searching: true }).text, 'Online');
});

// ── Stored address and hostname ──

test('a new address replaces the old one and keeps the token; the hostname is kept and cleared', async () => {
  const values = new Map();
  const secureStore = {
    getItemAsync: async (k) => values.get(k) ?? null,
    setItemAsync: async (k, v) => { values.set(k, v); },
    deleteItemAsync: async (k) => { values.delete(k); },
  };
  const store = createCredentialStore({ platform: 'android', secureStore });
  await store.save({ address: '192.168.1.30', token: 'tok' });
  await store.saveAddress('http://192.168.1.77:8765');
  assert.deepEqual(await store.load(), { address: 'http://192.168.1.77:8765', token: 'tok' });
  await store.saveHostname('basira');
  assert.equal(await store.loadHostname(), 'basira');
  assert.equal(values.get(HOSTNAME_KEY), 'basira');
  await store.clear();
  assert.equal(await store.loadHostname(), null);
});

test('a success reply that is not JSON is a failure, never an empty object', async () => {
  const { createClient } = await import('../src/api.js');
  const broken = createClient({ baseUrl: 'http://glasses', token: 't',
    fetchImpl: async () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError('JSON Parse error'); } }) });
  await assert.rejects(broken.detections(), (e) => e.status === 0 && /unreadable/.test(e.message));
  const nullBody = createClient({ baseUrl: 'http://glasses', token: 't',
    fetchImpl: async () => ({ ok: true, status: 200, json: async () => null }) });
  await assert.rejects(nullBody.status(), /unreadable/);
});

test('a reading whose connection fails once is sent again, once', async () => {
  let calls = 0;
  const fetchImpl = async () => {
    calls += 1;
    if (calls === 1) throw new TypeError('Network request failed');
    return reply(200, { status: 'completed', lines: [{ text: 'Platform 3', language: 'en' }], uncertain: false });
  };
  const out = await recognizeImages({ endpoint: ENDPOINT, token: TOKEN, images: [new Uint8Array([0xff, 0xd8, 0xff])], fetchImpl });
  assert.equal(calls, 2);
  assert.equal(out.result.status, 'completed');
  let calls2 = 0;
  const alwaysDown = async () => { calls2 += 1; throw new TypeError('Network request failed'); };
  await assert.rejects(recognizeImages({ endpoint: ENDPOINT, token: TOKEN, images: [new Uint8Array([1])], fetchImpl: alwaysDown }),
    (e) => e.code === 'no_internet');
  assert.equal(calls2, 2);
});

test('a retry that finds the job already read says the connection dropped', async () => {
  let calls = 0;
  const fetchImpl = async () => {
    calls += 1;
    if (calls === 1) throw new TypeError('Network request failed');
    return reply(409, { error: { code: 'duplicate_request' } });
  };
  await assert.rejects(recognizeImages({ endpoint: ENDPOINT, token: TOKEN, images: [new Uint8Array([1])], jobId: '0123456789abcdef', fetchImpl }),
    (e) => e.code === 'cloud_unavailable' && /dropped/.test(e.message));
});

test('the service indicator asks twice before reporting no connection', async () => {
  let calls = 0;
  const flaky = async () => { calls += 1; if (calls === 1) throw new TypeError('Network request failed'); return reply(200, READY); };
  assert.equal((await checkService({ endpoint: ENDPOINT, token: TOKEN, fetchImpl: flaky })).state, 'ready');
  let down = 0;
  const offline = async () => { down += 1; throw new TypeError('Network request failed'); };
  assert.equal((await checkService({ endpoint: ENDPOINT, token: TOKEN, fetchImpl: offline })).state, 'no_internet');
  assert.equal(down, 2);
});
