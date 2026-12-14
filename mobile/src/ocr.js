// Text reading on the phone. Plain JS (no React Native imports) so it is tested under Node
// (tests/ocr.test.mjs). Two parts:
//
// 1. The WORKER: while the app is open in the foreground, it long-polls the glasses for reading
//    jobs, claims one, downloads the JPEG (raw bytes, claim token required), reads it with the
//    best permitted provider and posts the result. The picture is held in memory only and dropped
//    as soon as the provider has finished; nothing is written to the phone's storage.
//    Background: NOT supported. iOS suspends JavaScript in the background, and Android may too;
//    the glasses notice (no poll for a while) and say "needs the Basira app open on your phone".
//
// 2. The READ FLOW for the app's own "Read text" button: ask the glasses, then follow the job.

import { describeProviders } from './ocrProviders.js';

export const TERMINAL_OCR_STATES = ['completed', 'no_text', 'failed', 'cancelled', 'expired'];
export const DEFAULT_OCR_SETTINGS = Object.freeze({
  workerEnabled: true,       // this phone reads for the glasses while the app is open
  mode: 'offline',           // 'offline' (never cloud) or 'auto' (offline first, cloud if consented)
  cloudConsent: false,       // the user explicitly allowed pictures to go to the cloud service
  preferredLanguage: 'auto', // 'auto', 'en' or 'ar': a hint, sent with the request
  cloudEndpoint: '',
});
const MAX_LINES = 200;
const MAX_LINE_CHARS = 1000;
const PROVIDER_COOLDOWN_MS = 60000;   // a provider that said "unavailable" is not retried for a minute
const SUBMIT_ATTEMPTS = 3;

export function isTerminal(job) {
  return Boolean(job && TERMINAL_OCR_STATES.includes(job.state));
}

// Provider output -> the result lines the glasses accept. Confidence is passed on only when the
// provider really gave a number in 0..1; it is never invented.
export function normaliseLines(raw) {
  const out = [];
  for (const line of Array.isArray(raw) ? raw : []) {
    if (!line || typeof line.text !== 'string') continue;
    const text = line.text.normalize('NFC').replace(/[\u0000-\u001f\u007f]+/g, ' ').replace(/\s+/g, ' ').trim()
      .slice(0, MAX_LINE_CHARS);
    if (!text) continue;
    const confidence = typeof line.confidence === 'number' && line.confidence >= 0 && line.confidence <= 1
      ? line.confidence : null;
    const language = typeof line.language === 'string' && /^[a-z]{2,3}$/.test(line.language) ? line.language : null;
    out.push({ text, language, confidence });
    if (out.length >= MAX_LINES) break;
  }
  return out;
}

// Providers this phone may use right now, given the user's settings and the glasses' policy.
// Cloud needs: mode 'auto', the user's consent, and (per job) the glasses' allow_cloud.
export function permittedProviders(providers, settings) {
  return providers.filter((p) => p && (p.offline || (settings.mode === 'auto' && settings.cloudConsent)));
}

// Choose for one job: offline first; cloud only when permitted on both sides. Returns
// { provider, languages } or { error: { code, message } }.
export function chooseProvider(providers, job, settings, unavailableUntil = {}, now = Date.now()) {
  const hint = job.language_hint ?? (settings.preferredLanguage === 'auto' ? null : settings.preferredLanguage);
  const usable = permittedProviders(providers, settings)
    .filter((p) => p.available && !(unavailableUntil[p.id] > now))
    .filter((p) => p.offline || job.cloud_allowed === true);
  const speaks = (p) => !hint || p.languages.includes(hint);
  const pick = usable.find((p) => p.offline && speaks(p)) ?? usable.find((p) => !p.offline && speaks(p));
  if (pick) {
    const languages = hint ? [hint, ...pick.languages.filter((l) => l !== hint)] : pick.languages;
    return { provider: pick, languages };
  }
  if (usable.length) {
    return { error: { code: 'unsupported_language',
      message: hint === 'ar' ? 'This phone cannot read Arabic offline' : 'This phone cannot read that language' } };
  }
  return { error: { code: 'provider_unavailable', message: 'No text reader is available on this phone' } };
}

function withTimeout(promise, ms, setTimer, clearTimer) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimer(() => reject(Object.assign(new Error('Reading took too long'), { code: 'timeout' })), ms);
    }),
  ]).finally(() => clearTimer(timer));
}

const PROVIDER_CODES = ['timeout', 'network', 'unsupported_language', 'image_decode_failed', 'provider_error',
  'provider_unavailable', 'malformed_response'];

export function failureCode(error) {
  return PROVIDER_CODES.includes(error?.code) ? error.code : 'provider_error';
}

// The worker. getSettings() is read for every job, so a changed setting applies at once.
// Events (onEvent): online, offline, idle, claimed, reading, submitted, skipped, error.
export function createOcrWorker({
  client, providers, getSettings, workerId, platform = null, appVersion = null,
  onEvent = () => {}, waitS = 10, recognizeTimeoutMs = 20000, now = Date.now,
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  setTimer = setTimeout, clearTimer = clearTimeout,
}) {
  let stopped = false;
  let running = null;
  let glassesAllowCloud = false;      // from the last poll; cloud is never offered before it says yes
  const unavailableUntil = {};

  const capabilities = () => {
    const settings = getSettings();
    const usable = permittedProviders(providers, settings).filter((p) => p.offline || glassesAllowCloud);
    return describeProviders(usable, unavailableUntil, now());
  };

  async function submit(job, token, body) {
    for (let attempt = 1; ; attempt += 1) {
      try {
        return await client.ocrResult(job.id, token, body);
      } catch (error) {
        // 4xx: the glasses decided (job ended, claim lapsed, malformed): retrying changes nothing.
        if (error.status >= 400 && error.status < 500) {
          onEvent({ type: 'skipped', job, reason: error.code ?? error.message });
          return null;
        }
        if (attempt >= SUBMIT_ATTEMPTS || stopped) throw error;
        await sleep(300 * attempt);    // same token and body: the glasses accept it once
      }
    }
  }

  async function handle(job) {
    const settings = getSettings();
    const choice = chooseProvider(providers, job, settings, unavailableUntil, now());
    let claim;
    try {
      claim = await client.ocrClaim(job.id, workerId);
    } catch (error) {
      if (error.status === 409 || error.status === 404 || error.status === 410) {
        onEvent({ type: 'skipped', job, reason: 'taken' });   // another phone, or it ended
        return;
      }
      throw error;
    }
    const token = claim.claim_token;
    onEvent({ type: 'claimed', job: claim.job ?? job });
    const started = now();
    let body;
    if (choice.error) {
      body = { status: 'failed', provider: 'none', error_code: choice.error.code, error: choice.error.message };
    } else {
      const { provider, languages } = choice;
      let image = null;
      try {
        image = await client.ocrImage(job.id, token);
      } catch (error) {
        if (error.status === 409 || error.status === 410) {
          onEvent({ type: 'skipped', job, reason: 'ended' });
          return;
        }
        throw error;
      }
      onEvent({ type: 'reading', job, provider: provider.id, bytes: image.bytes });
      try {
        const raw = await withTimeout(Promise.resolve(provider.recognize(image.base64, languages)),
          recognizeTimeoutMs, setTimer, clearTimer);
        const lines = normaliseLines(raw?.lines);
        body = { status: lines.length ? 'completed' : 'no_text', provider: provider.id, lines,
          processing_ms: now() - started };
      } catch (error) {
        const code = failureCode(error);
        if (code === 'provider_unavailable') unavailableUntil[provider.id] = now() + PROVIDER_COOLDOWN_MS;
        body = { status: 'failed', provider: provider.id, error_code: code,
          error: String(error?.message ?? 'Reading failed').slice(0, 200), processing_ms: now() - started };
      } finally {
        image = null;           // the only reference to the picture: gone
      }
    }
    const reply = await submit(job, token, body);
    if (reply) onEvent({ type: 'submitted', job: reply.job ?? job, body, duplicate: Boolean(reply.duplicate) });
  }

  async function loop() {
    let failures = 0;
    while (!stopped) {
      // Offline providers decide whether to poll at all; a cloud-only phone polls (with no
      // providers announced) just to learn whether the glasses allow cloud.
      const caps = capabilities();
      const cloudCandidate = permittedProviders(providers, getSettings()).some((p) => !p.offline && p.available);
      if ((!caps.some((p) => p.available) && !cloudCandidate) || !getSettings().workerEnabled) {
        onEvent({ type: 'idle', reason: caps.length ? 'disabled' : 'no_provider' });
        await sleep(2000);
        continue;
      }
      const pollStarted = now();
      try {
        const reply = await client.ocrPoll({ worker_id: workerId, providers: caps, platform, app_version: appVersion },
          waitS);
        const jobs = reply?.jobs;
        glassesAllowCloud = reply?.allow_cloud === true;
        if (stopped) break;
        failures = 0;
        onEvent({ type: 'online' });
        for (const job of jobs ?? []) {
          if (stopped) break;
          await handle(job);
        }
        // A poll that came back at once with nothing (glasses that do not hold the request)
        // must not turn into a busy loop.
        if (!jobs?.length && now() - pollStarted < 250) await sleep(1000);
      } catch (error) {
        if (stopped) break;
        failures += 1;
        onEvent({ type: failures > 1 ? 'offline' : 'error', error });
        await sleep(Math.min(5000, 500 * failures));
      }
    }
  }

  return {
    start() {
      if (!running) running = loop().finally(() => { running = null; });
      return running;
    },
    stop() { stopped = true; },
    capabilities,
  };
}

// The app's "Read text" button: ask the glasses, then follow the job to its end.
// onUpdate(job) for every state seen. Resolves to { job } or { refused: message }.
export async function readText({ client, language = null, onUpdate = () => {}, pollMs = 700, maxMs = 60000,
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)), now = Date.now }) {
  const reply = await client.ocrRequest({ language });
  if (!reply.accepted || !reply.job) {
    return { refused: reply.result?.text ?? 'The glasses did not start a reading.' };
  }
  let job = reply.job;
  onUpdate(job);
  const deadline = now() + maxMs;
  let failures = 0;
  while (!isTerminal(job) && now() < deadline) {
    await sleep(pollMs);
    try {
      job = await client.ocrJob(job.id);
      failures = 0;
      onUpdate(job);
    } catch (error) {
      failures += 1;
      if (failures >= 8) throw error;
    }
  }
  return { job };
}

// ── Words shown to the user (English and Arabic) ─────────────────────────────

const TEXT = {
  en: {
    title: 'Read text',
    read: 'Read Text',
    reading: 'Reading...',
    cancel: 'Cancel reading',
    retry: 'Try again',
    readAloud: 'Read aloud on the glasses',
    clear: 'Clear result',
    states: {
      capturing: 'The glasses are taking a picture...',
      pending: 'Waiting for the phone to read it...',
      claimed: 'The phone is fetching the picture...',
      processing: 'The phone is reading the text...',
      completed: 'Read.',
      no_text: 'No readable text was found.',
      failed: 'Reading failed.',
      cancelled: 'Reading cancelled.',
      expired: 'The reading did not finish in time.',
    },
    errors: {
      camera_failed: 'The glasses could not take a picture.',
      timeout: 'The reading did not finish in time. Try again.',
      worker_timeout: 'The phone stopped responding during the reading. Keep the app open and try again.',
      unsupported_language: 'This phone cannot read that language offline.',
      provider_unavailable: 'No text reader is available on this phone.',
      provider_error: 'The text reader on this phone failed. Try again.',
      network: 'The phone could not reach the reading service.',
      image_decode_failed: 'The picture could not be opened.',
      malformed_response: 'The reading service sent an unreadable answer.',
    },
    provider: 'Reader',
    language: 'Language',
    duration: 'Time',
    workerOn: 'This phone reads text for the glasses while the app is open.',
    workerNoProvider: 'This phone has no on-device text reader in this build. A development build of the app is needed (Expo Go cannot load it).',
    workerOff: 'Reading on this phone is switched off.',
    workerOffline: 'Cannot reach the glasses for reading jobs.',
    background: 'Reading stops when the app is in the background or the phone is locked.',
    languages: { en: 'English', ar: 'Arabic', auto: 'Automatic' },
  },
  ar: {
    title: 'قراءة النص',
    read: 'اقرأ النص',
    reading: 'جارٍ القراءة...',
    cancel: 'إلغاء القراءة',
    retry: 'حاول مرة أخرى',
    readAloud: 'اقرأ بصوت عالٍ على النظارة',
    clear: 'مسح النتيجة',
    states: {
      capturing: 'النظارة تلتقط صورة...',
      pending: 'في انتظار قراءة الهاتف...',
      claimed: 'الهاتف يستلم الصورة...',
      processing: 'الهاتف يقرأ النص...',
      completed: 'تمت القراءة.',
      no_text: 'لم يتم العثور على نص واضح.',
      failed: 'فشلت القراءة.',
      cancelled: 'تم إلغاء القراءة.',
      expired: 'لم تنته القراءة في الوقت المحدد.',
    },
    errors: {
      camera_failed: 'لم تتمكن النظارة من التقاط صورة.',
      timeout: 'لم تنته القراءة في الوقت المحدد. حاول مرة أخرى.',
      worker_timeout: 'توقف الهاتف عن الاستجابة أثناء القراءة. أبقِ التطبيق مفتوحاً وحاول مرة أخرى.',
      unsupported_language: 'لا يستطيع هذا الهاتف قراءة هذه اللغة دون اتصال.',
      provider_unavailable: 'لا يوجد قارئ نصوص متاح على هذا الهاتف.',
      provider_error: 'فشل قارئ النصوص على هذا الهاتف. حاول مرة أخرى.',
      network: 'تعذر على الهاتف الوصول إلى خدمة القراءة.',
      image_decode_failed: 'تعذر فتح الصورة.',
      malformed_response: 'أرسلت خدمة القراءة إجابة غير مفهومة.',
    },
    provider: 'القارئ',
    language: 'اللغة',
    duration: 'المدة',
    workerOn: 'يقرأ هذا الهاتف النصوص للنظارة ما دام التطبيق مفتوحاً.',
    workerNoProvider: 'لا يوجد قارئ نصوص على الجهاز في هذا الإصدار. يلزم إصدار تطويري من التطبيق (لا يستطيع Expo Go تحميله).',
    workerOff: 'القراءة على هذا الهاتف متوقفة.',
    workerOffline: 'تعذر الوصول إلى النظارة لاستلام مهام القراءة.',
    background: 'تتوقف القراءة عندما يكون التطبيق في الخلفية أو الهاتف مقفلاً.',
    languages: { en: 'الإنجليزية', ar: 'العربية', auto: 'تلقائي' },
  },
};

export function ocrText(language) {
  return TEXT[language === 'ar' ? 'ar' : 'en'];
}

// One line describing a job's outcome or progress, in the UI language.
export function describeJob(job, language = 'en') {
  const t = ocrText(language);
  if (!job) return '';
  if ((job.state === 'failed' || job.state === 'expired') && job.error_code && t.errors[job.error_code]) {
    return t.errors[job.error_code];
  }
  return t.states[job.state] ?? job.state;
}

export function jobLanguage(job) {
  const langs = [...new Set((job?.lines ?? []).map((l) => l.language).filter(Boolean))];
  return langs;
}

export function isRtl(text) {
  return /[؀-ۿݐ-ݿࢠ-ࣿ]/.test(text ?? '');
}
