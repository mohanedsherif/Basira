// node --test tests/ocr.test.mjs
// Every OCR provider here is a scripted stand-in: these tests check the worker's logic, consent
// rules and wire format. They say nothing about the accuracy of ML Kit, Vision or any cloud.
import assert from 'node:assert/strict';
import test from 'node:test';

import { ApiError, bytesToBase64, createClient } from '../src/api.js';
import {
  DEFAULT_OCR_SETTINGS,
  chooseProvider,
  createOcrWorker,
  describeJob,
  isRtl,
  normaliseLines,
  ocrText,
  permittedProviders,
  readText,
} from '../src/ocr.js';
import { ProviderError, cloudProvider, describeProviders, nativeProvider } from '../src/ocrProviders.js';

const JPEG = Uint8Array.from([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3, 4, 0xff, 0xd9]);
const settings = (extra = {}) => ({ ...DEFAULT_OCR_SETTINGS, ...extra });
const offline = (languages = ['en'], recognize = async () => ({ lines: [{ text: 'EXIT' }] })) => ({
  id: 'mlkit_latin', offline: true, languages, available: true, recognize,
});
const cloud = (recognize = async () => ({ lines: [{ text: 'صيدلية', language: 'ar', confidence: 0.9 }] })) => ({
  id: 'cloud_proxy', offline: false, languages: ['en', 'ar'], available: true, recognize,
});
const job = (extra = {}) => ({ id: '0123456789abcdef', state: 'pending', language_hint: null, cloud_allowed: false, ...extra });

// ── Capability detection ────────────────────────────────────────────────────

test('no native module (Expo Go, web) means no on-device provider', () => {
  assert.equal(nativeProvider(null), null);
  assert.equal(nativeProvider({}), null);
  assert.equal(nativeProvider({ recognizeAsync() {}, capabilities() { throw new Error('boom'); } }), null);
  assert.equal(nativeProvider({ recognizeAsync() {}, capabilities: () => ({}) }), null);
});

test('native capabilities are taken from the module, not assumed', async () => {
  const calls = [];
  const android = nativeProvider({
    capabilities: () => ({ engine: 'mlkit_latin', languages: ['en'], offline: true, handwriting: false }),
    recognizeAsync: async (b64, langs) => { calls.push([b64, langs]); return { lines: [] }; },
  });
  assert.deepEqual([android.id, android.languages, android.offline, android.available], ['mlkit_latin', ['en'], true, true]);
  await android.recognize('QUJD', ['en']);
  assert.deepEqual(calls, [['QUJD', ['en']]]);
  const iosWithoutArabic = nativeProvider({
    capabilities: () => ({ engine: 'apple_vision', languages: ['en', 'fr', 'BAD!'], handwriting: true }),
    recognizeAsync: async () => ({ lines: [] }),
  });
  assert.deepEqual(iosWithoutArabic.languages, ['en', 'fr']);
  const nothing = nativeProvider({ capabilities: () => ({ engine: 'x', languages: [] }), recognizeAsync() {} });
  assert.equal(nothing.available, false);
});

test('cloud provider exists only with an HTTPS address and a token', () => {
  assert.equal(cloudProvider({ endpoint: '', token: 't' }), null);
  assert.equal(cloudProvider({ endpoint: 'http://ocr.example.com', token: 't' }), null);
  assert.equal(cloudProvider({ endpoint: 'https://ocr.example.com', token: '' }), null);
  assert.equal(cloudProvider({ endpoint: 'https://ocr.example.com/', token: 't' }).id, 'cloud_proxy');
});

test('cloud provider errors are classified, malformed answers rejected', async () => {
  const reply = (status, body) => async () => ({ ok: status < 400, status, json: async () => body });
  const make = (fetchImpl) => cloudProvider({ endpoint: 'https://ocr.example.com', token: 't', fetchImpl });
  await assert.rejects(make(reply(401, {})).recognize('x', []), (e) => e.code === 'provider_unavailable');
  await assert.rejects(make(reply(500, {})).recognize('x', []), (e) => e.code === 'provider_error');
  await assert.rejects(make(reply(200, { lines: 'no' })).recognize('x', []), (e) => e.code === 'malformed_response');
  await assert.rejects(make(async () => { throw new TypeError('down'); }).recognize('x', []), (e) => e.code === 'network');
  let sent;
  const ok = make(async (url, init) => { sent = { url, init }; return { ok: true, status: 200, json: async () => ({ lines: [] }) }; });
  await ok.recognize('QUJD', ['ar']);
  assert.equal(sent.url, 'https://ocr.example.com/v1/ocr');
  assert.equal(sent.init.headers.Authorization, 'Bearer t');
  assert.deepEqual(JSON.parse(sent.init.body), { image_base64: 'QUJD', languages: ['ar'] });
});

// ── Selection and consent ───────────────────────────────────────────────────

test('offline is preferred and cloud needs consent on the phone AND on the glasses', () => {
  const both = [cloud(), offline()];
  assert.equal(chooseProvider(both, job(), settings()).provider.id, 'mlkit_latin');
  const arabic = job({ language_hint: 'ar', cloud_allowed: true });
  assert.equal(chooseProvider(both, arabic, settings()).error.code, 'unsupported_language');              // offline-only mode
  assert.equal(chooseProvider(both, arabic, settings({ mode: 'auto' })).error.code, 'unsupported_language'); // no consent
  assert.equal(chooseProvider(both, job({ language_hint: 'ar' }), settings({ mode: 'auto', cloudConsent: true })).error.code,
    'unsupported_language');                                                                                 // glasses say no
  const chosen = chooseProvider(both, arabic, settings({ mode: 'auto', cloudConsent: true }));
  assert.equal(chosen.provider.id, 'cloud_proxy');
  assert.deepEqual(chosen.languages, ['ar', 'en']);
  assert.equal(chooseProvider([], job(), settings()).error.code, 'provider_unavailable');
  assert.deepEqual(permittedProviders(both, settings()).map((p) => p.id), ['mlkit_latin']);
});

test('preferred language from settings is a hint when the request has none', () => {
  const r = chooseProvider([offline(['en'])], job(), settings({ preferredLanguage: 'ar' }));
  assert.equal(r.error.code, 'unsupported_language');
  assert.match(r.error.message, /Arabic/);
});

test('a provider marked unavailable is not offered again during its cooldown', () => {
  const caps = describeProviders([offline()], { mlkit_latin: 2000 }, 1000);
  assert.equal(caps[0].available, false);
  assert.equal(describeProviders([offline()], { mlkit_latin: 2000 }, 3000)[0].available, true);
});

test('lines are normalised and confidence is never invented', () => {
  assert.deepEqual(normaliseLines([
    { text: '  Room\t204 ' }, { text: '' }, { text: 5 }, null, { text: 'x', confidence: 7 },
    { text: 'مرحبا', language: 'ar', confidence: 0.8 }, { text: 'bad\u0000chars' },
  ]), [
    { text: 'Room 204', language: null, confidence: null },
    { text: 'x', language: null, confidence: null },
    { text: 'مرحبا', language: 'ar', confidence: 0.8 },
    { text: 'bad chars', language: null, confidence: null },
  ]);
  assert.deepEqual(normaliseLines('nope'), []);
});

// ── The worker against a scripted glasses API ───────────────────────────────

function fakeGlasses({ jobs = [job()], allowCloud = false, claim, image, result } = {}) {
  const calls = [];
  let queue = [...jobs];
  return {
    calls,
    ocrPoll: async (worker, waitS) => {
      calls.push(['poll', worker, waitS]);
      const out = queue;
      queue = [];
      return { jobs: out, allow_cloud: allowCloud };
    },
    ocrClaim: async (id, workerId) => {
      calls.push(['claim', id, workerId]);
      if (claim) return claim(id);
      return { claim_token: 'tok', job: { id, state: 'claimed' } };
    },
    ocrImage: async (id, token) => {
      calls.push(['image', id, token]);
      if (image) return image(id);
      return { base64: bytesToBase64(JPEG), bytes: JPEG.length };
    },
    ocrResult: async (id, token, body) => {
      calls.push(['result', id, token, body]);
      if (result) return result(body);
      return { accepted: true, duplicate: false, job: { id, state: body.status } };
    },
  };
}

async function runWorker(client, providers, opts = {}) {
  const events = [];
  let worker;
  const done = new Promise((resolve) => {
    worker = createOcrWorker({
      client, providers, workerId: 'phone-1', getSettings: () => settings(opts.settings),
      sleep: async () => { if (!opts.keepGoing) worker.stop(); },
      onEvent: (e) => {
        events.push(e);
        if (['submitted', 'skipped'].includes(e.type)) resolve();
      },
      recognizeTimeoutMs: opts.recognizeTimeoutMs ?? 1000,
    });
    worker.start().then(resolve);
  });
  await done;
  worker.stop();
  return events;
}

test('worker claims, fetches the picture, reads it and posts the result', async () => {
  const glasses = fakeGlasses();
  const seen = [];
  const events = await runWorker(glasses, [offline(['en'], async (b64, langs) => {
    seen.push([b64, langs]);
    return { lines: [{ text: 'EXIT' }, { text: '  ' }] };
  })]);
  assert.deepEqual(glasses.calls.map((c) => c[0]), ['poll', 'claim', 'image', 'result']);
  assert.deepEqual(glasses.calls[0][1].providers, [{ id: 'mlkit_latin', languages: ['en'], offline: true, available: true }]);
  assert.equal(seen[0][0], Buffer.from(JPEG).toString('base64'));
  const body = glasses.calls[3][3];
  assert.equal(glasses.calls[3][2], 'tok');
  assert.equal(body.status, 'completed');
  assert.equal(body.provider, 'mlkit_latin');
  assert.deepEqual(body.lines, [{ text: 'EXIT', language: null, confidence: null }]);
  assert.equal(typeof body.processing_ms, 'number');
  assert.ok(events.some((e) => e.type === 'submitted'));
});

test('a job another phone took is skipped without reading anything', async () => {
  const glasses = fakeGlasses({ claim: async () => { throw new ApiError('taken', 409); } });
  let read = false;
  await runWorker(glasses, [offline(['en'], async () => { read = true; return { lines: [] }; })]);
  assert.equal(read, false);
  assert.deepEqual(glasses.calls.map((c) => c[0]), ['poll', 'claim']);
});

test('a job cancelled before the picture arrives is dropped', async () => {
  const glasses = fakeGlasses({ image: async () => { throw new ApiError('gone', 410); } });
  await runWorker(glasses, [offline()]);
  assert.deepEqual(glasses.calls.map((c) => c[0]), ['poll', 'claim', 'image']);
});

test('no text and provider failures are reported, never a fake success', async () => {
  let glasses = fakeGlasses();
  await runWorker(glasses, [offline(['en'], async () => ({ lines: [] }))]);
  assert.equal(glasses.calls.at(-1)[3].status, 'no_text');

  glasses = fakeGlasses();
  await runWorker(glasses, [offline(['en'], async () => { throw new ProviderError('image_decode_failed', 'bad'); })]);
  assert.deepEqual([glasses.calls.at(-1)[3].status, glasses.calls.at(-1)[3].error_code], ['failed', 'image_decode_failed']);

  glasses = fakeGlasses();
  await runWorker(glasses, [offline(['en'], () => new Promise(() => {}))], { recognizeTimeoutMs: 20 });
  assert.equal(glasses.calls.at(-1)[3].error_code, 'timeout');
});

test('unsupported language fails fast without downloading the picture', async () => {
  const glasses = fakeGlasses({ jobs: [job({ language_hint: 'ar' })] });
  await runWorker(glasses, [offline(['en'])]);
  assert.deepEqual(glasses.calls.map((c) => c[0]), ['poll', 'claim', 'result']);
  assert.equal(glasses.calls.at(-1)[3].error_code, 'unsupported_language');
});

test('cloud is never called without consent, even if the glasses allow it', async () => {
  let cloudCalls = 0;
  const glasses = fakeGlasses({ jobs: [job({ language_hint: 'ar', cloud_allowed: true })], allowCloud: true });
  await runWorker(glasses, [offline(['en']), cloud(async () => { cloudCalls += 1; return { lines: [] }; })],
    { settings: { mode: 'auto', cloudConsent: false } });
  assert.equal(cloudCalls, 0);
  assert.equal(glasses.calls.at(-1)[3].error_code, 'unsupported_language');
});

test('with consent on both sides Arabic goes to the cloud provider', async () => {
  const glasses = fakeGlasses({ jobs: [job({ language_hint: 'ar', cloud_allowed: true })], allowCloud: true });
  await runWorker(glasses, [offline(['en']), cloud()], { settings: { mode: 'auto', cloudConsent: true } });
  const body = glasses.calls.at(-1)[3];
  assert.equal(body.provider, 'cloud_proxy');
  assert.deepEqual(body.lines, [{ text: 'صيدلية', language: 'ar', confidence: 0.9 }]);
});

test('cloud is not announced to glasses that have not allowed it', async () => {
  const glasses = fakeGlasses({ jobs: [], allowCloud: false });
  const worker = createOcrWorker({ client: glasses, providers: [cloud()], workerId: 'p',
    getSettings: () => settings({ mode: 'auto', cloudConsent: true }), sleep: async () => worker.stop() });
  await worker.start();
  assert.deepEqual(glasses.calls[0][1].providers, []);
});

test('a lost result reply is retried with the same token and body; a 409 is not retried', async () => {
  let attempts = 0;
  const glasses = fakeGlasses({ result: async (body) => {
    attempts += 1;
    if (attempts < 3) throw new ApiError('Cannot reach the glasses', 0);
    return { accepted: false, duplicate: true, job: { state: body.status } };
  } });
  await runWorker(glasses, [offline()], { keepGoing: true });
  const results = glasses.calls.filter((c) => c[0] === 'result');
  assert.equal(results.length, 3);
  assert.ok(results.every((c) => c[2] === 'tok' && JSON.stringify(c[3]) === JSON.stringify(results[0][3])));

  const stale = fakeGlasses({ result: async () => { throw new ApiError('stale', 409); } });
  await runWorker(stale, [offline()]);
  assert.equal(stale.calls.filter((c) => c[0] === 'result').length, 1);
});

test('no provider or worker switched off: the phone does not poll for jobs', async () => {
  for (const [providers, extra] of [[[], {}], [[offline()], { workerEnabled: false }]]) {
    const glasses = fakeGlasses();
    const events = [];
    const worker = createOcrWorker({ client: glasses, providers, workerId: 'p', getSettings: () => settings(extra),
      onEvent: (e) => events.push(e), sleep: async () => worker.stop() });
    await worker.start();
    assert.equal(glasses.calls.length, 0);
    assert.equal(events[0].type, 'idle');
  }
});

test('network loss is reported and the worker keeps trying until stopped', async () => {
  let polls = 0;
  const events = [];
  const client = { ocrPoll: async () => { polls += 1; throw new ApiError('Cannot reach the glasses', 0); } };
  const worker = createOcrWorker({ client, providers: [offline()], workerId: 'p', getSettings: () => settings(),
    onEvent: (e) => events.push(e.type), sleep: async () => { if (polls >= 3) worker.stop(); } });
  await worker.start();
  assert.equal(polls, 3);
  assert.deepEqual(events, ['error', 'offline', 'offline']);
});

// ── Wire format of the client calls ─────────────────────────────────────────

function recordingFetch(responses) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    const r = responses.shift();
    return r;
  };
  return { calls, fetchImpl };
}

const jsonResponse = (status, body) => ({ ok: status < 400, status, json: async () => body,
  headers: new Headers({ 'content-type': 'application/json' }) });

test('image is fetched as raw JPEG with the claim token header', async () => {
  const { calls, fetchImpl } = recordingFetch([new Response(JPEG, { status: 200, headers: { 'content-type': 'image/jpeg' } })]);
  const client = createClient({ baseUrl: 'http://glasses:8765', token: 'api', fetchImpl });
  const image = await client.ocrImage('0123456789abcdef', 'claim-1');
  assert.equal(calls[0].url, 'http://glasses:8765/ocr/jobs/0123456789abcdef/image');
  assert.equal(calls[0].init.headers['X-Basira-Claim'], 'claim-1');
  assert.equal(calls[0].init.headers.Authorization, 'Bearer api');
  assert.deepEqual(image, { base64: Buffer.from(JPEG).toString('base64'), bytes: JPEG.length });
});

test('image that is not a JPEG, or too large, is refused', async () => {
  const html = recordingFetch([new Response('<html>', { status: 200, headers: { 'content-type': 'text/html' } })]);
  await assert.rejects(createClient({ baseUrl: 'http://g', token: 't', fetchImpl: html.fetchImpl }).ocrImage('a', 'b'),
    (e) => e.status === 502);
  const huge = recordingFetch([new Response(JPEG, { status: 200,
    headers: { 'content-type': 'image/jpeg', 'content-length': String(9 * 1024 * 1024) } })]);
  await assert.rejects(createClient({ baseUrl: 'http://g', token: 't', fetchImpl: huge.fetchImpl }).ocrImage('a', 'b'),
    (e) => e.status === 413);
  const stale = recordingFetch([new Response(JSON.stringify({ error: 'no', code: 'stale_claim' }), { status: 409 })]);
  await assert.rejects(createClient({ baseUrl: 'http://g', token: 't', fetchImpl: stale.fetchImpl }).ocrImage('a', 'b'),
    (e) => e.status === 409 && e.code === 'stale_claim');
});

test('result and poll bodies', async () => {
  const { calls, fetchImpl } = recordingFetch([jsonResponse(200, { accepted: true }), jsonResponse(200, { jobs: [] })]);
  const client = createClient({ baseUrl: 'http://g', token: 't', fetchImpl });
  await client.ocrResult('0123456789abcdef', 'tok', { status: 'no_text', provider: 'p', lines: [] });
  assert.deepEqual(JSON.parse(calls[0].init.body), { status: 'no_text', provider: 'p', lines: [], claim_token: 'tok' });
  await client.ocrPoll({ worker_id: 'w', providers: [] }, 7);
  assert.deepEqual(JSON.parse(calls[1].init.body), { worker_id: 'w', providers: [], wait_s: 7 });
});

test('base64 encoder matches Node for every length', () => {
  for (let n = 0; n < 40; n += 1) {
    const bytes = Uint8Array.from({ length: n }, (_, i) => (i * 37 + 11) & 255);
    assert.equal(bytesToBase64(bytes), Buffer.from(bytes).toString('base64'));
  }
});

// ── The app's Read Text button ──────────────────────────────────────────────

test('read flow follows the job to its end', async () => {
  const states = ['pending', 'processing', 'completed'];
  const client = {
    ocrRequest: async ({ language }) => ({ accepted: true, job: { id: 'j', state: 'capturing', language } }),
    ocrJob: async () => ({ id: 'j', state: states.shift(), lines: [{ text: 'EXIT', language: 'en' }] }),
  };
  const seen = [];
  const { job } = await readText({ client, onUpdate: (j) => seen.push(j.state), sleep: async () => {} });
  assert.deepEqual(seen, ['capturing', 'pending', 'processing', 'completed']);
  assert.equal(job.state, 'completed');
});

test('read flow reports a refusal from the glasses in their words', async () => {
  const client = { ocrRequest: async () => ({ accepted: false, job: null,
    result: { text: 'Text reading needs the Basira app open on your phone' } }) };
  assert.deepEqual(await readText({ client }), { refused: 'Text reading needs the Basira app open on your phone' });
});

// ── Words, Arabic and RTL ───────────────────────────────────────────────────

test('job descriptions in English and Arabic, with specific failure reasons', () => {
  assert.equal(describeJob({ state: 'processing' }, 'en'), 'The phone is reading the text...');
  assert.equal(describeJob({ state: 'processing' }, 'ar'), 'الهاتف يقرأ النص...');
  assert.equal(describeJob({ state: 'failed', error_code: 'camera_failed' }, 'en'), 'The glasses could not take a picture.');
  assert.equal(describeJob({ state: 'expired', error_code: 'timeout' }, 'ar'), 'لم تنته القراءة في الوقت المحدد. حاول مرة أخرى.');
  assert.equal(describeJob({ state: 'failed', error_code: 'weird' }, 'en'), 'Reading failed.');
  assert.equal(ocrText('both').read, 'Read Text');
  assert.equal(ocrText('ar').read, 'اقرأ النص');
  for (const lang of ['en', 'ar']) {
    const t = ocrText(lang);
    assert.deepEqual(Object.keys(t.states).sort(), Object.keys(ocrText('en').states).sort());
    assert.deepEqual(Object.keys(t.errors).sort(), Object.keys(ocrText('en').errors).sort());
  }
  assert.equal(isRtl('صيدلية 24'), true);
  assert.equal(isRtl('Room 204'), false);
});

test('an empty poll that returns at once does not become a busy loop', async () => {
  const pauses = [];
  let polls = 0;
  const client = { ocrPoll: async () => { polls += 1; return { jobs: [] }; } };
  const worker = createOcrWorker({ client, providers: [offline()], workerId: 'p', getSettings: () => settings(),
    sleep: async (ms) => { pauses.push(ms); if (pauses.length >= 3) worker.stop(); } });
  await worker.start();
  assert.equal(polls, 3);
  assert.deepEqual(pauses, [1000, 1000, 1000]);
});

// ── Settings on the phone ───────────────────────────────────────────────────

import { createOcrSettingsStore, sanitiseOcrSettings } from '../src/ocrSettings.js';

test('cloud consent only counts with a cloud mode and an HTTPS service; defaults are private', () => {
  assert.deepEqual(sanitiseOcrSettings(null), DEFAULT_OCR_SETTINGS);
  assert.equal(DEFAULT_OCR_SETTINGS.cloudConsent, false);
  assert.equal(DEFAULT_OCR_SETTINGS.mode, 'offline');
  assert.equal(sanitiseOcrSettings({ cloudConsent: true, mode: 'auto' }).cloudConsent, false);
  assert.equal(sanitiseOcrSettings({ cloudConsent: true, mode: 'offline', cloudEndpoint: 'https://x.org' }).cloudConsent, false);
  assert.equal(sanitiseOcrSettings({ cloudConsent: true, mode: 'auto', cloudEndpoint: 'http://x.org' }).cloudConsent, false);
  assert.equal(sanitiseOcrSettings({ cloudConsent: 'yes', mode: 'auto', cloudEndpoint: 'https://x.org' }).cloudConsent, false);
  assert.equal(sanitiseOcrSettings({ cloudConsent: true, mode: 'auto', cloudEndpoint: 'https://x.org' }).cloudConsent, true);
  assert.equal(sanitiseOcrSettings({ mode: 'cloud-always', preferredLanguage: 'fr' }).mode, 'offline');
});

test('settings round-trip through secure storage; unreadable storage gives the private defaults', async () => {
  const values = new Map();
  const secureStore = {
    getItemAsync: async (k) => values.get(k) ?? null,
    setItemAsync: async (k, v) => { values.set(k, v); },
    deleteItemAsync: async (k) => { values.delete(k); },
  };
  const store = createOcrSettingsStore({ platform: 'android', secureStore });
  await store.save({ ...DEFAULT_OCR_SETTINGS, preferredLanguage: 'ar', mode: 'auto', cloudConsent: true,
    cloudEndpoint: 'https://ocr.example.org' });
  await store.saveCloudToken('secret-1');
  const loaded = await store.load();
  assert.equal(loaded.settings.preferredLanguage, 'ar');
  assert.equal(loaded.settings.cloudConsent, true);
  assert.equal(loaded.cloudToken, 'secret-1');
  assert.ok(!values.get('basira.ocr.settings').includes('secret-1'), 'the token is stored apart from the settings');
  await store.saveCloudToken('');
  assert.equal(values.has('basira.ocr.cloudToken'), false);
  values.set('basira.ocr.settings', '{not json');
  assert.deepEqual((await store.load()).settings, DEFAULT_OCR_SETTINGS);
  const web = createOcrSettingsStore({ platform: 'web', secureStore });
  await web.save({ ...DEFAULT_OCR_SETTINGS, preferredLanguage: 'en' });
  assert.equal((await web.load()).settings.preferredLanguage, 'en');
});
