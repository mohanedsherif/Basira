// node --test tests/ocr.test.mjs
// The glasses and the reading service are scripted stand-ins: these tests check the worker's
// logic, consent rules and wire formats. They say nothing about real OCR accuracy or timings.
import assert from 'node:assert/strict';
import test from 'node:test';

import { ApiError, createClient } from '../src/api.js';
import {
  CloudError, buildMultipart, classifyCloudFailure, cloudConfigured, normaliseEndpoint, probeService,
  recognizeImages, validateCloudResult,
} from '../src/cloudOcr.js';
import {
  DEFAULT_OCR_SETTINGS, createOcrWorker, describeJob, describeReader, downloadFailureCode, isRtl, ocrText, readText,
  toGlassesResult,
} from '../src/ocr.js';
import { createOcrSettingsStore, sanitiseOcrSettings } from '../src/ocrSettings.js';

const jpeg = (n) => Uint8Array.from([0xff, 0xd8, 0xff, 0xe0, n, n + 1, n + 2, 0xff, 0xd9]);
const TOKEN = 'phone-token-0123456789abcdef';
const ON = { cloudEnabled: true, cloudEndpoint: 'https://ocr.example.org', preferredLanguage: 'auto' };
const job = (extra = {}) => ({ id: '0123456789abcdef', state: 'pending', language_hint: null, image_count: 3, ...extra });
const okResult = { status: 'completed', text: 'play good', language: 'en', uncertain: false,
  lines: [{ text: 'play good', language: 'en' }], processing_ms: 2400, model_ms: 1900,
  usage: { input_tokens: 7400, output_tokens: 20 } };

// ── Consent and configuration ───────────────────────────────────────────────

test('cloud reading is off by default and needs consent, an HTTPS address and a token', () => {
  assert.equal(DEFAULT_OCR_SETTINGS.cloudEnabled, false);
  assert.equal(describeReader(DEFAULT_OCR_SETTINGS, TOKEN)[0].available, false);
  assert.equal(describeReader({ ...ON, cloudEnabled: false }, TOKEN)[0].available, false);
  assert.equal(describeReader(ON, '')[0].available, false);
  assert.equal(describeReader(ON, 'short')[0].available, false);
  assert.equal(describeReader({ ...ON, cloudEndpoint: 'http://ocr.example.org' }, TOKEN)[0].available, false);
  assert.deepEqual(describeReader(ON, TOKEN), [{ id: 'cloud_openai', languages: ['en', 'ar'], offline: false, available: true }]);
});

test('only HTTPS addresses, plus loopback HTTP for development', () => {
  assert.equal(normaliseEndpoint('https://ocr.example.org/'), 'https://ocr.example.org');
  assert.equal(normaliseEndpoint('https://ocr.example.org/basira'), 'https://ocr.example.org/basira');
  assert.equal(normaliseEndpoint('http://ocr.example.org'), '');
  assert.equal(normaliseEndpoint('http://192.168.1.10:8080'), '');
  assert.equal(normaliseEndpoint('http://10.0.2.2:8080'), 'http://10.0.2.2:8080');
  assert.equal(normaliseEndpoint('http://localhost:8080'), 'http://localhost:8080');
  assert.equal(normaliseEndpoint('javascript:alert(1)'), '');
  assert.equal(normaliseEndpoint('https://a b'), '');
  assert.equal(cloudConfigured('https://ocr.example.org', TOKEN), true);
});

test('settings: consent never survives without a usable address; old settings become "off"', () => {
  assert.deepEqual(sanitiseOcrSettings(null), DEFAULT_OCR_SETTINGS);
  assert.equal(sanitiseOcrSettings({ cloudEnabled: true }).cloudEnabled, false);
  assert.equal(sanitiseOcrSettings({ cloudEnabled: true, cloudEndpoint: 'http://x.org' }).cloudEnabled, false);
  assert.equal(sanitiseOcrSettings({ cloudEnabled: 'yes', cloudEndpoint: 'https://x.org' }).cloudEnabled, false);
  assert.equal(sanitiseOcrSettings({ cloudEnabled: true, cloudEndpoint: 'https://x.org' }).cloudEnabled, true);
  // Saved by the previous (native OCR) version of the app: consent is asked again.
  assert.equal(sanitiseOcrSettings({ mode: 'auto', cloudConsent: true, cloudEndpoint: 'https://x.org' }).cloudEnabled, false);
  assert.equal(sanitiseOcrSettings({ preferredLanguage: 'fr' }).preferredLanguage, 'auto');
});

test('settings round-trip through secure storage; the token is kept apart', async () => {
  const values = new Map();
  const secureStore = {
    getItemAsync: async (k) => values.get(k) ?? null,
    setItemAsync: async (k, v) => { values.set(k, v); },
    deleteItemAsync: async (k) => { values.delete(k); },
  };
  const store = createOcrSettingsStore({ platform: 'android', secureStore });
  await store.save({ ...ON, preferredLanguage: 'ar' });
  await store.saveCloudToken(` ${TOKEN} `);
  const loaded = await store.load();
  assert.deepEqual(loaded.settings, { ...ON, preferredLanguage: 'ar' });
  assert.equal(loaded.cloudToken, TOKEN);
  assert.ok(!values.get('basira.ocr.settings').includes(TOKEN));
  await store.saveCloudToken('');
  assert.equal(values.has('basira.ocr.cloudToken'), false);
  values.set('basira.ocr.settings', '{not json');
  assert.deepEqual((await store.load()).settings, DEFAULT_OCR_SETTINGS);
});

// ── Multipart and the reading service ───────────────────────────────────────

test('multipart body carries every image byte for byte, in order', async () => {
  const images = [jpeg(1), jpeg(2), jpeg(3)];
  const { body, contentType } = buildMultipart({ language: 'ar', job_id: '0123456789abcdef', empty: '' }, images);
  assert.ok(body instanceof Uint8Array);
  const form = await new Response(body, { headers: { 'content-type': contentType } }).formData();
  assert.equal(form.get('language'), 'ar');
  assert.equal(form.get('job_id'), '0123456789abcdef');
  assert.equal(form.has('empty'), false);
  const files = form.getAll('images');
  assert.equal(files.length, 3);
  for (const [i, file] of files.entries()) {
    assert.equal(file.type, 'image/jpeg');
    assert.deepEqual(new Uint8Array(await file.arrayBuffer()), images[i]);
  }
});

function backend(responses) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    const next = responses.shift();
    if (next instanceof Error) throw next;
    return next;
  };
  return { calls, fetchImpl };
}
const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

test('one authenticated request with all three photographs', async () => {
  const { calls, fetchImpl } = backend([json(200, okResult)]);
  const images = [jpeg(1), jpeg(2), jpeg(3)];
  const { result } = await recognizeImages({ endpoint: 'https://ocr.example.org/', token: TOKEN, images,
    language: 'en', jobId: '0123456789abcdef', fetchImpl });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'https://ocr.example.org/api/v1/ocr');
  assert.equal(calls[0].init.headers.Authorization, `Bearer ${TOKEN}`);
  const form = await new Response(calls[0].init.body, { headers: { 'content-type': calls[0].init.headers['Content-Type'] } }).formData();
  assert.equal(form.getAll('images').length, 3);
  assert.deepEqual(result.lines, [{ text: 'play good', language: 'en' }]);
  assert.equal(result.modelMs, 1900);
});

test('failures become codes the glasses can speak', async () => {
  const cases = [
    [new TypeError('Network request failed'), 'no_internet'],
    [Object.assign(new Error('aborted'), { name: 'AbortError' }), 'backend_timeout'],
    [json(401, { error: { code: 'unauthorized' } }), 'cloud_auth'],
    [json(429, { error: { code: 'rate_limited' } }), 'rate_limited'],
    [json(503, { error: { code: 'provider_unreachable' } }), 'cloud_unavailable'],
    [json(502, { error: { code: 'provider_auth' } }), 'cloud_unavailable'],   // invalid OpenAI key on the server
    [json(504, { error: { code: 'provider_timeout' } }), 'backend_timeout'],
    [json(502, { error: { code: 'malformed_model_output' } }), 'malformed_response'],
    [json(413, { error: { code: 'request_too_large' } }), 'cloud_rejected'],
    [new Response('<html>', { status: 200 }), 'malformed_response'],
    [json(200, { status: 'done', lines: [], uncertain: false }), 'malformed_response'],
    [json(200, { ...okResult, uncertain: 'no' }), 'malformed_response'],
  ];
  for (const [answer, code] of cases) {
    // A connection that fails outright is tried twice (src/cloudOcr.js), so it fails twice here.
    const { fetchImpl } = backend(answer instanceof TypeError ? [answer, answer] : [answer]);
    await assert.rejects(recognizeImages({ endpoint: 'https://o.org', token: TOKEN, images: [jpeg(1)], fetchImpl }),
      (e) => e instanceof CloudError && e.code === code, `expected ${code}`);
  }
  await assert.rejects(recognizeImages({ endpoint: '', token: TOKEN, images: [jpeg(1)] }), (e) => e.code === 'cloud_disabled');
});

test('the cloud call is bounded by its timeout', async () => {
  const fetchImpl = (url, init) => new Promise((_, reject) => {
    init.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
  });
  const started = Date.now();
  await assert.rejects(recognizeImages({ endpoint: 'https://o.org', token: TOKEN, images: [jpeg(1)], fetchImpl, timeoutMs: 50 }),
    (e) => e.code === 'backend_timeout');
  assert.ok(Date.now() - started < 1000);
});

test('answers are checked; statuses without text never carry text', () => {
  const r = validateCloudResult({ status: 'inconsistent_images', lines: [{ text: 'stray', language: 'en' }], uncertain: true });
  assert.deepEqual(r.lines, []);
  const mixed = validateCloudResult({ status: 'partial', uncertain: true, lines: [
    { text: 'صيدلية  النور', language: 'ar' }, { text: 'Exit [?]\u0007', language: 'en' }, { text: '  ', language: 'en' }] });
  assert.deepEqual(mixed.lines, [{ text: 'صيدلية النور', language: 'ar' }, { text: 'Exit [?]', language: 'en' }]);
  assert.throws(() => validateCloudResult({ status: 'completed', lines: [{ text: 5 }], uncertain: false }), CloudError);
  assert.throws(() => validateCloudResult(null), CloudError);
});

test('glasses result keeps the recognition status and measured times, invents no confidence', () => {
  const body = toGlassesResult(validateCloudResult(okResult), { download: 300, cloud: 2500, model: 1900 });
  assert.deepEqual(body, { status: 'completed', provider: 'cloud_openai', uncertain: false, processing_ms: 2500,
    lines: [{ text: 'play good', language: 'en', confidence: null }],
    timings_ms: { download: 300, cloud: 2500, model: 1900 } });
});

// ── The worker ──────────────────────────────────────────────────────────────

function fakeGlasses({ jobs = [job()], listing, bytes, result, claim, health } = {}) {
  const calls = [];
  let queue = [...jobs];
  return {
    calls,
    health: async () => {
      calls.push(['health']);
      if (health) return health();
      return { ok: true };
    },
    ocrPoll: async (worker, waitS) => {
      calls.push(['poll', worker, waitS]);
      const out = queue;
      queue = [];
      return { jobs: out };
    },
    ocrClaim: async (id, workerId) => {
      calls.push(['claim', id, workerId]);
      if (claim) return claim(id);
      return { claim_token: 'claim-1', job: { id, state: 'claimed' } };
    },
    ocrImages: async (id, token) => {
      calls.push(['images', id, token]);
      if (listing) return listing();
      return { images: [{ index: 0 }, { index: 1 }, { index: 2 }] };
    },
    ocrImageBytes: async (id, token, index) => {
      calls.push(['bytes', id, token, index]);
      if (bytes) return bytes(index);
      return jpeg(index * 10);
    },
    ocrResult: async (id, token, body) => {
      calls.push(['result', id, token, body]);
      if (result) return result(body);
      return { accepted: true, duplicate: false, job: { id, state: body.status } };
    },
  };
}

async function runWorker(client, { settings = ON, token = TOKEN, recognize, keepGoing = false,
  service = 'ok', probes = [] } = {}) {
  const events = [];
  const recognized = [];
  let worker;
  const done = new Promise((resolve) => {
    worker = createOcrWorker({
      client, workerId: 'phone-1', getSettings: () => settings, getToken: () => token,
      // Never the real internet in tests: the free status probe is a stand-in.
      probeCloud: async (args) => { probes.push(args); return typeof service === 'function' ? service() : service; },
      recognize: async (args) => {
        recognized.push(args);
        return recognize ? recognize(args) : { result: validateCloudResult(okResult), cloudMs: 2500 };
      },
      sleep: async () => { if (!keepGoing) worker.stop(); },
      onEvent: (e) => { events.push(e); if (['submitted', 'skipped'].includes(e.type)) resolve(); },
    });
    worker.start().then(resolve);
  });
  await done;
  worker.stop();
  return { events, recognized };
}

test('worker: claim, download the three photographs, one cloud call, post the checked result', async () => {
  const glasses = fakeGlasses({ jobs: [job({ language_hint: 'ar' })] });
  const { events, recognized } = await runWorker(glasses);
  assert.deepEqual(glasses.calls.map((c) => c[0]), ['poll', 'claim', 'images', 'bytes', 'bytes', 'bytes', 'result']);
  assert.ok(glasses.calls.filter((c) => c[0] !== 'poll' && c[0] !== 'claim').every((c) => c[2] === 'claim-1'));
  assert.equal(recognized.length, 1);
  assert.deepEqual(recognized[0].images, [jpeg(0), jpeg(10), jpeg(20)]);
  assert.equal(recognized[0].language, 'ar');
  assert.equal(recognized[0].jobId, '0123456789abcdef');
  assert.equal(recognized[0].token, TOKEN);
  const body = glasses.calls.at(-1)[3];
  assert.equal(body.status, 'completed');
  assert.equal(body.provider, 'cloud_openai');
  assert.equal(body.timings_ms.cloud, 2500);
  assert.deepEqual(events.map((e) => e.type), ['online', 'claimed', 'downloading', 'sending', 'submitted']);
  assert.deepEqual(glasses.calls[0][1].providers, describeReader(ON, TOKEN));
});

test('worker with cloud reading off still polls, and answers a job without uploading anything', async () => {
  const glasses = fakeGlasses();
  const { recognized } = await runWorker(glasses, { settings: { ...ON, cloudEnabled: false } });
  assert.equal(glasses.calls[0][1].providers[0].available, false);
  assert.equal(recognized.length, 0);
  assert.ok(!glasses.calls.some((c) => c[0] === 'bytes'));
  assert.deepEqual(glasses.calls.at(-1)[3], { status: 'failed', provider: 'cloud_openai', error_code: 'cloud_disabled',
    error: 'Cloud reading is switched off in the app' });
});

test('worker: no internet or a failing service is reported to the glasses with its code', async () => {
  for (const code of ['no_internet', 'backend_timeout', 'cloud_unavailable', 'rate_limited', 'malformed_response']) {
    const glasses = fakeGlasses();
    // A failure without the request phase (an answer arrived) is passed on as it is.
    await runWorker(glasses, { recognize: async () => { throw new CloudError(code, 'x'); } });
    const body = glasses.calls.at(-1)[3];
    assert.equal(body.status, 'failed');
    assert.equal(body.error_code, code);
    assert.ok(Number.isFinite(body.timings_ms.download));
  }
  const glasses = fakeGlasses();
  await runWorker(glasses, { recognize: async () => { throw new Error('unexpected'); } });
  assert.equal(glasses.calls.at(-1)[3].error_code, 'provider_error');
});

test('worker: a job cancelled or expired meanwhile is dropped, never sent to the cloud', async () => {
  const glasses = fakeGlasses({ listing: () => { throw new ApiError('ended', 410); } });
  const { events, recognized } = await runWorker(glasses);
  assert.equal(recognized.length, 0);
  assert.ok(!glasses.calls.some((c) => c[0] === 'result'));
  assert.equal(events.at(-1).reason, 'ended');
  const taken = fakeGlasses({ claim: () => { throw new ApiError('taken', 409); } });
  assert.equal((await runWorker(taken)).events.at(-1).reason, 'taken');
});

test('worker: a refused result is not retried; a lost one is retried with the same body', async () => {
  const refused = fakeGlasses({ result: () => { throw Object.assign(new ApiError('stale', 409), { code: 'stale_claim' }); } });
  await runWorker(refused);
  assert.equal(refused.calls.filter((c) => c[0] === 'result').length, 1);
  let attempts = 0;
  const flaky = fakeGlasses({ result: (body) => {
    attempts += 1;
    if (attempts < 3) throw new ApiError('Cannot reach the glasses', 0);
    return { accepted: true, job: { id: 'x', state: body.status } };
  } });
  await runWorker(flaky, { keepGoing: true });
  const bodies = flaky.calls.filter((c) => c[0] === 'result').map((c) => JSON.stringify(c[3]));
  assert.equal(bodies.length, 3);
  assert.equal(new Set(bodies).size, 1);
});

test('an empty poll that returns at once does not become a busy loop', async () => {
  const pauses = [];
  let polls = 0;
  const client = { ocrPoll: async () => { polls += 1; return { jobs: [] }; } };
  const worker = createOcrWorker({ client, workerId: 'p', getSettings: () => ON, getToken: () => TOKEN,
    sleep: async (ms) => { pauses.push(ms); if (pauses.length >= 3) worker.stop(); } });
  await worker.start();
  assert.equal(polls, 3);
  assert.deepEqual(pauses, [1000, 1000, 1000]);
});

test('network loss is reported and the worker keeps trying until stopped', async () => {
  let polls = 0;
  const events = [];
  const client = { ocrPoll: async () => { polls += 1; throw new ApiError('Cannot reach the glasses', 0); } };
  const worker = createOcrWorker({ client, workerId: 'p', getSettings: () => ON, getToken: () => TOKEN,
    onEvent: (e) => events.push(e.type), sleep: async () => { if (polls >= 3) worker.stop(); } });
  await worker.start();
  assert.deepEqual(events, ['error', 'offline', 'offline']);
});

// ── Wire format of the glasses calls ────────────────────────────────────────

function recordingFetch(responses) {
  const calls = [];
  return { calls, fetchImpl: async (url, init) => { calls.push({ url, init }); return responses.shift(); } };
}

test('photographs are listed and fetched as raw JPEG bytes with the claim token', async () => {
  const listing = recordingFetch([json(200, { images: [{ index: 0 }] })]);
  const binary = recordingFetch([new Response(jpeg(7), { status: 200, headers: { 'content-type': 'image/jpeg' } })]);
  const client = createClient({ baseUrl: 'http://glasses:8765', token: 'api', fetchImpl: listing.fetchImpl,
    binaryFetchImpl: binary.fetchImpl });
  await client.ocrImages('0123456789abcdef', 'claim-1');
  assert.equal(listing.calls[0].url, 'http://glasses:8765/ocr/jobs/0123456789abcdef/images');
  assert.equal(listing.calls[0].init.headers['X-Basira-Claim'], 'claim-1');
  const bytes = await client.ocrImageBytes('0123456789abcdef', 'claim-1', 2);
  assert.equal(binary.calls[0].url, 'http://glasses:8765/ocr/jobs/0123456789abcdef/images/2');
  assert.equal(binary.calls[0].init.headers['X-Basira-Claim'], 'claim-1');
  assert.equal(binary.calls[0].init.headers.Authorization, 'Bearer api');
  assert.deepEqual(bytes, jpeg(7));
});

test('a photograph that is not a JPEG, too large, or stale is refused', async () => {
  const client = (response) => createClient({ baseUrl: 'http://g', token: 't', fetchImpl: async () => response });
  await assert.rejects(client(new Response('<html>', { status: 200, headers: { 'content-type': 'text/html' } }))
    .ocrImageBytes('a', 'b', 0), (e) => e.status === 502);
  await assert.rejects(client(new Response('GIF89a', { status: 200, headers: { 'content-type': 'image/jpeg' } }))
    .ocrImageBytes('a', 'b', 0), (e) => e.status === 502);
  await assert.rejects(client(new Response(jpeg(1), { status: 200,
    headers: { 'content-type': 'image/jpeg', 'content-length': String(9 * 1024 * 1024) } })).ocrImageBytes('a', 'b', 0),
  (e) => e.status === 413);
  await assert.rejects(client(new Response(JSON.stringify({ error: 'no', code: 'stale_claim' }), { status: 409 }))
    .ocrImageBytes('a', 'b', 0), (e) => e.status === 409 && e.code === 'stale_claim');
});

test('result and poll bodies', async () => {
  const { calls, fetchImpl } = recordingFetch([json(200, { accepted: true }), json(200, { jobs: [] })]);
  const client = createClient({ baseUrl: 'http://g', token: 't', fetchImpl });
  await client.ocrResult('0123456789abcdef', 'tok', { status: 'no_text', provider: 'p', lines: [] });
  assert.deepEqual(JSON.parse(calls[0].init.body), { status: 'no_text', provider: 'p', lines: [], claim_token: 'tok' });
  await client.ocrPoll({ worker_id: 'w', providers: [] }, 7);
  assert.deepEqual(JSON.parse(calls[1].init.body), { worker_id: 'w', providers: [], wait_s: 7 });
});

// ── The app's Read Text button ──────────────────────────────────────────────

test('read flow follows the job to its end', async () => {
  const states = ['pending', 'processing', 'completed'];
  const client = {
    ocrRequest: async () => ({ accepted: true, job: { id: 'j', state: 'capturing' } }),
    ocrJob: async () => ({ id: 'j', state: states.shift(), lines: [{ text: 'EXIT', language: 'en' }] }),
  };
  const seen = [];
  const { job: done } = await readText({ client, onUpdate: (j) => seen.push(j.state), sleep: async () => {} });
  assert.deepEqual(seen, ['capturing', 'pending', 'processing', 'completed']);
  assert.equal(done.state, 'completed');
});

test('read flow reports a refusal from the glasses in their words', async () => {
  const client = { ocrRequest: async () => ({ accepted: false, job: null, result: { text: 'The phone is not connected' } }) };
  assert.deepEqual(await readText({ client }), { refused: 'The phone is not connected' });
});

// ── Words, Arabic and RTL ───────────────────────────────────────────────────

test('job descriptions in English and Arabic, with specific failure reasons', () => {
  assert.equal(describeJob({ state: 'capturing' }, 'en'), 'The glasses are capturing three photographs...');
  assert.equal(describeJob({ state: 'capturing' }, 'ar'), 'النظارة تلتقط ثلاث صور...');
  assert.equal(describeJob({ state: 'failed', error_code: 'no_internet' }, 'en'),
    'Internet connection is unavailable, so cloud reading is unavailable.');
  assert.equal(describeJob({ state: 'failed', error_code: 'inconsistent_images' }, 'ar'),
    'الصور لم تُظهر النص نفسه. ثبّت رأسك وحاول مرة أخرى.');
  assert.equal(describeJob({ state: 'expired', error_code: 'timeout' }, 'en'), 'The reading request timed out. Try again.');
  assert.equal(describeJob({ state: 'failed', error_code: 'weird' }, 'en'), 'Reading failed.');
  for (const lang of ['en', 'ar']) {
    const t = ocrText(lang);
    for (const key of ['states', 'errors', 'stages']) {
      assert.deepEqual(Object.keys(t[key]).sort(), Object.keys(ocrText('en')[key]).sort());
    }
    assert.ok(t.privacy.includes('OpenAI'));
  }
  assert.equal(isRtl('صيدلية 24'), true);
  assert.equal(isRtl('Room 204'), false);
});

// ── Broken transfers (seen in the Android emulator: "unexpected end of stream") ──

test('a photograph whose transfer breaks once is fetched again', async () => {
  let failed = false;
  const glasses = fakeGlasses({ bytes: (index) => {
    if (index === 1 && !failed) { failed = true; throw new Error('java.net.ProtocolException: unexpected end of stream'); }
    return jpeg(index * 10);
  } });
  const { recognized } = await runWorker(glasses, { keepGoing: true });
  assert.equal(glasses.calls.filter((c) => c[0] === 'bytes').length, 4);
  assert.deepEqual(recognized[0].images, [jpeg(0), jpeg(10), jpeg(20)]);
});

test('a refusal from the glasses is not retried', async () => {
  const glasses = fakeGlasses({ bytes: () => { throw new ApiError('stale claim', 409); } });
  const { events } = await runWorker(glasses, { keepGoing: true });
  assert.ok(events.some((e) => e.type === 'skipped' && e.reason === 'ended'));
  assert.equal(glasses.calls.filter((c) => c[0] === 'bytes').length, 3);
});

test('photographs that cannot be collected are reported to the glasses at once, without a cloud call', async () => {
  const glasses = fakeGlasses({ bytes: () => { throw new Error('unexpected end of stream'); } });
  const { recognized } = await runWorker(glasses, { keepGoing: true });
  assert.equal(recognized.length, 0);
  const result = glasses.calls.find((c) => c[0] === 'result');
  assert.equal(result[3].status, 'failed');
  // A transfer that broke is a lost link to the glasses, not an unclear photograph.
  assert.equal(result[3].error_code, 'glasses_unreachable');
  assert.equal(result[3].timings_ms.image_retries, 9);
  assert.equal(glasses.calls.filter((c) => c[0] === 'bytes').length, 9);     // 3 images x 3 attempts
});

test('a photograph body that never ends fails at its deadline instead of hanging', async () => {
  const stuck = { ok: true, status: 200, headers: new Headers({ 'content-type': 'image/jpeg' }),
    arrayBuffer: () => new Promise(() => {}) };
  const client = createClient({ baseUrl: 'http://glasses:8765', token: 'api', fetchImpl: async () => stuck,
    binaryFetchImpl: async () => stuck });
  const started = Date.now();
  await assert.rejects(client.ocrImageBytes('a', 'b', 0, 80), /did not arrive in time/);
  assert.ok(Date.now() - started < 1000);
});

// ── Connectivity diagnostics: which link broke ─────────────────────────────

function noAnswer(code, phase = 'request') {
  return Object.assign(new CloudError(code, 'x'), { phase, attempts: 2, elapsedMs: 21000, uploadBytes: 2_000_000 });
}

test('download failures: a lost link is glasses_unreachable; anything the glasses answered stays images_unusable', () => {
  assert.equal(downloadFailureCode(new ApiError('Cannot reach the glasses', 0, 'network')), 'glasses_unreachable');
  assert.equal(downloadFailureCode(new ApiError('The picture did not arrive in time', 0, 'timeout')), 'glasses_unreachable');
  assert.equal(downloadFailureCode(new Error('unexpected end of stream')), 'glasses_unreachable');
  assert.equal(downloadFailureCode(new ApiError('not a JPEG', 502)), 'images_unusable');
  assert.equal(downloadFailureCode(new ApiError('too large', 413)), 'images_unusable');
  assert.equal(downloadFailureCode(new ApiError('unreadable', 0, 'malformed')), 'images_unusable');
});

test('a picture whose body stops part-way is a network failure, not an unreadable picture', async () => {
  const broken = { ok: true, status: 200, headers: new Headers({ 'content-type': 'image/jpeg' }),
    arrayBuffer: async () => { throw new TypeError('Network request failed'); } };
  const client = createClient({ baseUrl: 'http://glasses:8765', token: 'api', fetchImpl: async () => broken,
    binaryFetchImpl: async () => broken });
  await assert.rejects(client.ocrImageBytes('a', 'b', 0, 500), (e) => e.kind === 'network' && e.status === 0);
  const refused = createClient({ baseUrl: 'http://glasses:8765', token: 'api',
    fetchImpl: async () => { throw new TypeError('Network request failed'); } });
  await assert.rejects(refused.status(), (e) => e.kind === 'network');
});

test('classification: local Wi-Fi loss, internet outage, failed upload and slow service are told apart', () => {
  assert.equal(classifyCloudFailure('no_internet', { glasses: 'unreachable', service: 'unreachable' }), 'wifi_lost');
  assert.equal(classifyCloudFailure('no_internet', { glasses: 'timeout', service: 'timeout' }), 'wifi_lost');
  assert.equal(classifyCloudFailure('no_internet', { glasses: 'ok', service: 'unreachable' }), 'no_internet');
  assert.equal(classifyCloudFailure('no_internet', { glasses: 'ok', service: 'ok' }), 'cloud_upload_failed');
  assert.equal(classifyCloudFailure('no_internet', { glasses: 'unreachable', service: 'ok' }), 'cloud_upload_failed');
  assert.equal(classifyCloudFailure('backend_timeout', { glasses: 'ok', service: 'ok' }), 'backend_timeout');
  assert.equal(classifyCloudFailure('backend_timeout', { glasses: 'ok', service: 'timeout' }), 'no_internet');
  assert.equal(classifyCloudFailure('backend_timeout', { glasses: 'unreachable', service: 'unreachable' }), 'wifi_lost');
  // Codes from an answer the service gave are never reclassified.
  assert.equal(classifyCloudFailure('rate_limited', { glasses: 'unreachable', service: 'unreachable' }), 'rate_limited');
});

test('worker: a cloud request with no answer probes both links once and reports the named failure', async () => {
  const cases = [
    ['no_internet', 'ok', () => ({ ok: true }), 'cloud_upload_failed'],
    ['no_internet', 'unreachable', () => ({ ok: true }), 'no_internet'],
    ['no_internet', 'unreachable', () => { throw new ApiError('Cannot reach the glasses', 0, 'network'); }, 'wifi_lost'],
    ['backend_timeout', 'ok', () => ({ ok: true }), 'backend_timeout'],
  ];
  for (const [thrown, service, health, expected] of cases) {
    const probes = [];
    const glasses = fakeGlasses({ health });
    await runWorker(glasses, { recognize: async () => { throw noAnswer(thrown); }, service, probes, keepGoing: true });
    const body = glasses.calls.find((c) => c[0] === 'result')[3];
    assert.equal(body.error_code, expected, `${thrown}/${service}`);
    assert.equal(probes.length, 1);
    assert.equal(probes[0].endpoint, ON.cloudEndpoint);
    assert.equal(glasses.calls.filter((c) => c[0] === 'health').length, 1);
    assert.ok(Number.isFinite(body.timings_ms.probe));
    assert.equal(body.timings_ms.cloud, 21000);
  }
});

test('worker: a service that answered with an error is not probed', async () => {
  const probes = [];
  const glasses = fakeGlasses();
  await runWorker(glasses, { recognize: async () => { throw new CloudError('cloud_unavailable', 'x', 503); }, probes });
  assert.equal(probes.length, 0);
  assert.ok(!glasses.calls.some((c) => c[0] === 'health'));
});

test('worker: stage timings reach the glasses as numbers only', async () => {
  const glasses = fakeGlasses();
  await runWorker(glasses);
  const timings = glasses.calls.at(-1)[3].timings_ms;
  for (const key of ['claim', 'list', 'download', 'image_max', 'image_retries', 'cloud']) {
    assert.ok(Number.isInteger(timings[key]) && timings[key] >= 0, key);
  }
  assert.equal(timings.image_retries, 0);
  assert.ok(Object.values(timings).every((v) => typeof v === 'number'));
});

test('worker: a result is retried through a Wi-Fi gap of several seconds, then given up', async () => {
  let clock = 0;
  let attempts = 0;
  const flaky = fakeGlasses({ result: (body) => {
    attempts += 1;
    if (attempts < 6) throw new ApiError('Cannot reach the glasses', 0, 'network');
    return { accepted: true, job: { id: 'x', state: body.status } };
  } });
  const events = [];
  await new Promise((resolve) => {
    const worker = createOcrWorker({
      client: flaky, workerId: 'p', getSettings: () => ON, getToken: () => TOKEN, now: () => clock,
      probeCloud: async () => 'ok',
      recognize: async () => ({ result: validateCloudResult(okResult), cloudMs: 1 }),
      sleep: async (ms) => { clock += ms; },
      onEvent: (e) => { events.push(e); if (e.type === 'submitted') { worker.stop(); resolve(); } },
    });
    worker.start();
  });
  assert.equal(attempts, 6);                      // 300+600+900+1200+1500 ms of waiting: under 12 s
  assert.ok(clock < 12000);

  clock = 0;
  let tries = 0;
  const gone = fakeGlasses({ result: () => { tries += 1; throw new ApiError('Cannot reach the glasses', 0, 'network'); } });
  await new Promise((resolve) => {
    const worker = createOcrWorker({
      client: gone, workerId: 'p', getSettings: () => ON, getToken: () => TOKEN, now: () => clock,
      probeCloud: async () => 'ok',
      recognize: async () => ({ result: validateCloudResult(okResult), cloudMs: 1 }),
      sleep: async (ms) => { clock += ms; if (clock > 20000) { worker.stop(); resolve(); } },
      onEvent: (e) => { if (e.type === 'error' || e.type === 'offline') { worker.stop(); resolve(); } },
    });
    worker.start();
  });
  assert.ok(tries > 3 && tries < 15, `bounded: ${tries}`);
});

test('the new failure codes have English and Arabic explanations', () => {
  for (const code of ['glasses_unreachable', 'wifi_lost', 'cloud_upload_failed']) {
    assert.ok(ocrText('en').errors[code]);
    assert.ok(ocrText('ar').errors[code]);
    assert.ok(isRtl(ocrText('ar').errors[code]));
    assert.equal(describeJob({ state: 'failed', error_code: code }, 'en'), ocrText('en').errors[code]);
  }
});

test('the cloud call says how a request without an answer failed', async () => {
  const fetchImpl = async () => { throw new TypeError('Network request failed'); };
  let clock = 0;
  await assert.rejects(recognizeImages({ endpoint: 'https://ocr.example.org', token: TOKEN, images: [jpeg(1)],
    fetchImpl, now: () => clock }), (e) => e.code === 'no_internet' && e.phase === 'request' && e.attempts === 2
      && e.uploadBytes > 0 && Number.isFinite(e.elapsedMs));
});

test('the free service probe names reachability and spends no reading', async () => {
  const urls = [];
  const ok = async (url) => { urls.push(url); return new Response(JSON.stringify({ service: 'basira-cloud-ocr', configured: true, ready: true }), { status: 200 }); };
  assert.equal(await probeService({ endpoint: 'https://ocr.example.org', token: TOKEN, fetchImpl: ok }), 'ok');
  assert.deepEqual(urls, ['https://ocr.example.org/api/v1/status']);
  assert.equal(await probeService({ endpoint: 'https://ocr.example.org', token: TOKEN,
    fetchImpl: async () => { throw new TypeError('failed'); } }), 'unreachable');
  assert.equal(await probeService({ endpoint: 'https://ocr.example.org', token: TOKEN,
    fetchImpl: async () => new Response('{}', { status: 401 }) }), 'refused');
  assert.equal(await probeService({ endpoint: 'https://ocr.example.org', token: TOKEN, timeoutMs: 30,
    fetchImpl: (url, { signal }) => new Promise((_, reject) => signal.addEventListener('abort', () => reject(Object.assign(new Error('a'), { name: 'AbortError' })))) }), 'timeout');
});

// ── Safety of the retries and the diagnostics ──────────────────────────────

test('result retries go only to the glasses: the paid cloud request is made once', async () => {
  let attempts = 0;
  const flaky = fakeGlasses({ result: (body) => {
    attempts += 1;
    if (attempts < 4) throw new ApiError('Cannot reach the glasses', 0, 'network');
    return { accepted: true, job: { id: 'x', state: body.status } };
  } });
  const { recognized } = await runWorker(flaky, { keepGoing: true });
  assert.equal(recognized.length, 1);
  const bodies = flaky.calls.filter((c) => c[0] === 'result').map((c) => JSON.stringify(c[3]));
  assert.equal(bodies.length, 4);
  assert.equal(new Set(bodies).size, 1);        // byte-identical: the glasses accept it once
});

test('the probes after a failed upload carry no photographs', async () => {
  const probes = [];
  const glasses = fakeGlasses();
  await runWorker(glasses, { recognize: async () => { throw noAnswer('no_internet'); }, probes, keepGoing: true });
  assert.deepEqual(Object.keys(probes[0]).sort(), ['endpoint', 'fetchImpl', 'token']);
});

test('device log lines carry no token, claim token, photograph bytes or recognised text', async () => {
  const lines = [];
  const original = console.log;
  console.log = (...parts) => lines.push(parts.map(String).join(' '));
  try {
    await runWorker(fakeGlasses());                                                     // success
    await runWorker(fakeGlasses({ bytes: () => { throw new Error('unexpected end of stream'); } }), { keepGoing: true });
    await runWorker(fakeGlasses({ health: () => { throw new ApiError('x', 0, 'network'); } }),
      { recognize: async () => { throw noAnswer('no_internet'); }, service: 'unreachable', keepGoing: true });
  } finally {
    console.log = original;
  }
  const log = lines.filter((l) => l.startsWith('[basira ocr]')).join('\n');
  assert.ok(log.includes('answer') && log.includes('download failed') && log.includes('wifi_lost'));
  for (const secret of [TOKEN, 'claim-1', 'play good', 'Bearer']) assert.ok(!log.includes(secret), secret);
  assert.ok(!/255,216|\\xff\\xd8|ÿØ/.test(log));
});

test('failure bodies sent to the glasses hold codes, fixed messages and numbers only', async () => {
  const glasses = fakeGlasses();
  await runWorker(glasses, { recognize: async () => { throw noAnswer('no_internet'); }, service: 'ok', keepGoing: true });
  const body = glasses.calls.find((c) => c[0] === 'result')[3];
  assert.deepEqual(Object.keys(body).sort(), ['error', 'error_code', 'provider', 'status', 'timings_ms']);
  assert.ok(!JSON.stringify(body).includes(TOKEN));
  assert.ok(Object.values(body.timings_ms).every((v) => Number.isInteger(v)));
});
