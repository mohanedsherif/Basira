// Runs the app's OCR worker and Read Text flow against a real Basira API server in mobile_cloud
// mode and a reading service. Started by tests/test_mobile_ocr_contract.py:
//
//   node tests/ocr_contract.mjs <glasses url> <glasses token> [<service url> <service token>]
//
// Without a service URL, a minimal stand-in service is started here (it checks the multipart
// upload and answers a scripted result). With one, the real backend (cloud/ocr_backend, OpenAI
// replaced by a stand-in) is used. No real OCR runs either way.
import assert from 'node:assert/strict';
import http from 'node:http';

import { createClient } from '../src/api.js';
import { createOcrWorker, readText } from '../src/ocr.js';

const [baseUrl, token, givenService, givenServiceToken] = process.argv.slice(2);
const client = createClient({ baseUrl, token });

const uploads = [];
let serviceUrl = givenService;
let serviceToken = givenServiceToken;
let server = null;
if (!serviceUrl) {
  serviceToken = 'stand-in-service-token-0123456789';
  server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const answer = (status, body) => { res.writeHead(status, { 'content-type': 'application/json' }); res.end(JSON.stringify(body)); };
    if (req.headers.authorization !== `Bearer ${serviceToken}`) return answer(401, { error: { code: 'unauthorized' } });
    const form = await new Response(Buffer.concat(chunks), { headers: { 'content-type': req.headers['content-type'] } }).formData();
    const images = await Promise.all(form.getAll('images').map(async (f) => Buffer.from(await f.arrayBuffer())));
    uploads.push({ images, language: form.get('language'), jobId: form.get('job_id') });
    return answer(200, { status: 'completed', text: 'Platform 3\nرصيف ٣', language: 'mixed', uncertain: false,
      lines: [{ text: 'Platform 3', language: 'en' }, { text: 'رصيف ٣', language: 'ar' }],
      image_count: images.length, processing_ms: 12, model_ms: 10, usage: { input_tokens: 1, output_tokens: 1 } });
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  serviceUrl = `http://127.0.0.1:${server.address().port}`;
}
// The loopback HTTP exception of normaliseEndpoint is for exactly this (and the Android emulator).
serviceUrl = serviceUrl.replace('127.0.0.1', 'localhost');

const settings = { cloudEnabled: true, cloudEndpoint: serviceUrl, preferredLanguage: 'auto' };
let phoneToken = serviceToken;
const worker = createOcrWorker({ client, workerId: 'contract-phone', getSettings: () => settings,
  getToken: () => phoneToken, waitS: 2 });
worker.start();

// The glasses learn about the phone from its first poll.
for (let i = 0; i < 50 && !(await client.ocrCapabilities()).worker_online; i += 1) {
  await new Promise((r) => setTimeout(r, 100));
}
const caps = await client.ocrCapabilities();
assert.equal(caps.mode, 'mobile_cloud');
assert.equal(caps.worker_online, true);
assert.equal(caps.capture_count, 3);

// 1. A reading that works.
const states = [];
const { job } = await readText({ client, onUpdate: (j) => states.push(j.state), pollMs: 100 });
assert.equal(job.state, 'completed', JSON.stringify(job));
assert.deepEqual(job.lines.map((l) => [l.text, l.language]), [['Platform 3', 'en'], ['رصيف ٣', 'ar']]);
assert.equal(job.image_count, 3);
assert.deepEqual(job.images, [], 'the photographs are gone once the job ends');
assert.equal(job.provider, 'cloud_openai');
assert.ok(Number.isFinite(job.timings_ms.cloud) && Number.isFinite(job.timings_ms.download));
if (server) {
  assert.equal(uploads.length, 1, 'one request to the service for the three photographs');
  assert.equal(uploads[0].images.length, 3);
  assert.equal(new Set(uploads[0].images.map((b) => b.toString('base64'))).size, 3, 'three different photographs');
  for (const image of uploads[0].images) assert.deepEqual([...image.subarray(0, 2)], [0xff, 0xd8]);
  assert.equal(uploads[0].jobId, job.id);
}

// The app can ask for it again, explicitly.
assert.deepEqual(await client.ocrSpeak(job.id), { speaking: true });

// A finished job's photographs cannot be fetched, whatever the token.
await assert.rejects(client.ocrImageBytes(job.id, 'anything', 0), (e) => [409, 410].includes(e.status));

// 2. The service refuses the phone (wrong token): the job fails with a code, nothing is spoken.
phoneToken = 'wrong-token-but-long-enough-000';
const refused = await readText({ client, pollMs: 100 });
assert.equal(refused.job.state, 'failed');
assert.equal(refused.job.error_code, 'cloud_auth');

// Without the glasses' API token nothing works.
const stranger = createClient({ baseUrl, token: 'wrong' });
await assert.rejects(stranger.ocrPoll({ worker_id: 'x', providers: [] }, 0), (e) => e.status === 401);
await assert.rejects(stranger.ocrJobs(), (e) => e.status === 401);

worker.stop();
server?.close();
console.log(`OCR CONTRACT OK (${[...new Set(states)].join(' -> ')})`);
process.exit(0);
