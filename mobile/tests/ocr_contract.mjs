// Runs the app's OCR worker and Read Text flow against a real Basira API server in mobile mode.
// The OCR provider is a scripted stand-in (no real OCR engine runs under Node).
// Started by tests/test_mobile_ocr_contract.py:  node tests/ocr_contract.mjs <base url> <token>
import assert from 'node:assert/strict';

import { createClient } from '../src/api.js';
import { DEFAULT_OCR_SETTINGS, createOcrWorker, readText } from '../src/ocr.js';

const [baseUrl, token] = process.argv.slice(2);
const client = createClient({ baseUrl, token });

const seenImages = [];
const provider = {
  id: 'scripted', offline: true, languages: ['en', 'ar'], available: true,
  recognize: async (base64) => {
    seenImages.push(Buffer.from(base64, 'base64'));
    return { lines: [{ text: 'Platform 3' }, { text: 'رصيف ٣' }] };
  },
};
const worker = createOcrWorker({ client, providers: [provider], workerId: 'contract-phone',
  getSettings: () => DEFAULT_OCR_SETTINGS, waitS: 2 });
worker.start();

// The glasses learn about the phone from its first poll.
for (let i = 0; i < 50 && !(await client.ocrCapabilities()).worker_online; i += 1) {
  await new Promise((r) => setTimeout(r, 100));
}
const caps = await client.ocrCapabilities();
assert.equal(caps.mode, 'mobile');
assert.equal(caps.worker_online, true);
assert.equal(caps.allow_cloud, false);

const states = [];
const { job } = await readText({ client, onUpdate: (j) => states.push(j.state), pollMs: 100 });
assert.equal(job.state, 'completed', JSON.stringify(job));
assert.deepEqual(job.lines.map((l) => [l.text, l.language]), [['Platform 3', 'en'], ['رصيف ٣', 'ar']]);
assert.equal(job.image, null, 'the picture is gone once the job ends');
assert.equal(seenImages.length, 1);
assert.deepEqual([...seenImages[0].subarray(0, 2)], [0xff, 0xd8]);

// The app can ask for it again, explicitly.
assert.deepEqual(await client.ocrSpeak(job.id), { speaking: true });

// A finished job's picture cannot be fetched, whatever the token.
await assert.rejects(client.ocrImage(job.id, 'anything'), (e) => [409, 410].includes(e.status));

// Without the API token nothing works.
const stranger = createClient({ baseUrl, token: 'wrong' });
await assert.rejects(stranger.ocrPoll({ worker_id: 'x', providers: [] }, 0), (e) => e.status === 401);
await assert.rejects(stranger.ocrJobs(), (e) => e.status === 401);

worker.stop();
console.log(`OCR CONTRACT OK (${[...new Set(states)].join(' -> ')})`);
process.exit(0);
