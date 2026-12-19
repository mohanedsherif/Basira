// node --test tests/deadlines.test.mjs
// The connection can vanish AFTER the headers arrived. Every request must still end at its deadline:
// a read that never ends used to stop the poller, the live preview or the OCR worker for good.
import assert from 'node:assert/strict';
import test from 'node:test';

import { createClient } from '../src/api.js';
import { checkService, recognizeImages } from '../src/cloudOcr.js';
import { createOcrWorker } from '../src/ocr.js';
import { healthRows } from '../src/status.js';

const never = () => new Promise(() => {});
const hungBody = async () => ({ ok: true, status: 200, json: never, headers: { get: () => null } });
const ENDPOINT = 'https://basira-ocr.example.app';
const TOKEN = 'k7m2p-9xq4r-t8w3n-b6c5d';

test('glasses: an answer whose body never ends fails at the deadline', async () => {
  const client = createClient({ baseUrl: 'http://10.0.0.2:8765', token: 't', fetchImpl: hungBody, readTimeoutMs: 30 });
  await assert.rejects(client.status(), /did not answer in time/);
  await assert.rejects(client.preview(), /did not answer in time/);
});

test('glasses: the preview can be cancelled while the body is being read', async () => {
  const client = createClient({ baseUrl: 'http://10.0.0.2:8765', token: 't', fetchImpl: hungBody, readTimeoutMs: 5000 });
  const controller = new AbortController();
  const request = client.preview({ signal: controller.signal });
  setTimeout(() => controller.abort(), 10);
  await assert.rejects(request, (error) => error.cancelled === true);
});

test('cloud: an answer whose body never ends is a time-out, not an endless reading', async () => {
  await assert.rejects(
    recognizeImages({ endpoint: ENDPOINT, token: TOKEN, images: [new Uint8Array([0xff, 0xd8])], fetchImpl: hungBody, timeoutMs: 30 }),
    (error) => error.code === 'backend_timeout');
  assert.equal((await checkService({ endpoint: ENDPOINT, token: TOKEN, fetchImpl: hungBody, timeoutMs: 20 })).state, 'timeout');
});

test('worker: after readings that failed or lost the internet, the next one still works', async () => {
  const bodies = [];
  const jobs = ['a', 'b', 'c', 'd'].map((id) => ({ id }));
  let worker;
  const client = {
    health: async () => ({ ok: true }),
    ocrPoll: async () => ({ jobs: jobs.splice(0, 1) }),
    ocrClaim: async (id) => ({ claim_token: `claim-${id}` }),
    ocrImages: async () => ({ images: [{ index: 0 }] }),
    ocrImageBytes: async () => new Uint8Array([0xff, 0xd8, 1]),
    ocrResult: async (id, token, body) => {
      bodies.push([id, body.status, body.error_code ?? null]);
      if (bodies.length === 4) worker.stop();
      return { job: { id } };
    },
  };
  const answer = { status: 'completed', lines: [{ text: 'EXIT', language: 'en' }], uncertain: false };
  const replies = {
    a: async () => { throw new TypeError('Network request failed'); },                          // no internet
    b: hungBody,                                                                                // lost mid-answer
    c: async () => ({ ok: false, status: 502, json: async () => ({ error: { code: 'x' } }) }),  // upload failed
    d: async () => ({ ok: true, status: 200, json: async () => answer }),
  };
  const probes = [];
  const order = ['a', 'a', 'b', 'c', 'd'];        // the first one is tried twice (one retry)
  worker = createOcrWorker({
    client, workerId: 'w', getToken: () => TOKEN, cloudTimeoutMs: 9000, sleep: async () => {},
    getSettings: () => ({ cloudEnabled: true, preferredLanguage: 'auto', cloudEndpoint: ENDPOINT }),
    recognize: (args) => recognizeImages({ ...args, timeoutMs: args.jobId === 'b' ? 30 : args.timeoutMs }),
    cloudFetch: (...args) => replies[order.shift()](...args),
    // After a request without an answer the phone checks both links (free status page stand-in):
    // a: the service is unreachable while the glasses answer -> still no_internet;
    // b: the service answers its status page -> the reading was just too slow (backend_timeout).
    probeCloud: async () => (probes.push(1) === 1 ? 'unreachable' : 'ok'),
  });
  await worker.start();
  assert.deepEqual(bodies, [['a', 'failed', 'no_internet'], ['b', 'failed', 'backend_timeout'],
    ['c', 'failed', 'cloud_unavailable'], ['d', 'completed', null]]);
  assert.equal(probes.length, 2);           // only the two readings that got no answer
});

test('health panel: the camera row says what the camera is doing', () => {
  const row = (camera) => healthRows({ online: true, status: { camera } }).find((r) => r.key === 'camera');
  assert.equal(row({ connected: true, state: 'live' }).text, 'Working');
  assert.deepEqual([row({ connected: true, state: 'capturing' }).level, row({ connected: true, state: 'capturing' }).text],
    ['warning', 'Taking photographs for a reading']);
  assert.equal(row({ connected: false, state: 'stalled' }).text, 'No pictures arriving');
  assert.equal(row({ connected: false, state: 'lost' }).text, 'Lost');
  assert.equal(row({ connected: true }).text, 'Working', 'older glasses send only connected');
});
