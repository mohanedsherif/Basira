// Text reading through the phone (glasses provider mobile_cloud). Plain JS (no React Native
// imports) so it is tested under Node (tests/ocr.test.mjs). Two parts:
//
// 1. The WORKER: while the app is open in the foreground, it long-polls the glasses for reading
//    jobs, claims one, downloads its photographs (raw JPEG bytes, claim token required), sends them
//    in ONE request to the BASIRA cloud OCR backend, and posts the checked result to the glasses.
//    The photographs are held in memory only and dropped as soon as the request is over.
//    The phone does no OCR itself and holds no OpenAI key.
//    Background: NOT supported. Android and iOS may suspend JavaScript in the background; the
//    glasses notice (no poll for a while, or a claim that lapses) and say so.
//
// 2. The READ FLOW for the app's own "Read text" button: ask the glasses, then follow the job.

import { CLOUD_PROVIDER_ID, CloudError, classifyCloudFailure, cloudConfigured, probeService,
  recognizeImages } from './cloudOcr.js';

export const TERMINAL_OCR_STATES = ['completed', 'no_text', 'failed', 'cancelled', 'expired'];
export const DEFAULT_OCR_SETTINGS = Object.freeze({
  cloudEnabled: false,       // the user explicitly switched cloud reading on (consent): off by default
  preferredLanguage: 'auto', // 'auto', 'en' or 'ar': a hint, sent with the request
  cloudEndpoint: '',
});
// The result is retried for this long: a Wi-Fi gap of a few seconds must not lose a reading
// whose answer is already on the phone (the glasses accept the same body once).
const SUBMIT_WINDOW_MS = 12000;

export function isTerminal(job) {
  return Boolean(job && TERMINAL_OCR_STATES.includes(job.state));
}

// What the glasses are told about this phone's reader (POST /ocr/worker/poll "providers").
// available is false when cloud reading is off or not set up: the glasses then say so at once.
export function describeReader(settings, token) {
  return [{ id: CLOUD_PROVIDER_ID, languages: ['en', 'ar'], offline: false,
    available: Boolean(settings.cloudEnabled && cloudConfigured(settings.cloudEndpoint, token)) }];
}

// A cloud answer -> the result body the glasses accept (perception/ocr_jobs.py parse_result).
export function toGlassesResult(result, timings) {
  return {
    status: result.status,
    provider: CLOUD_PROVIDER_ID,
    lines: result.lines.map((line) => ({ text: line.text, language: line.language, confidence: null })),
    uncertain: result.uncertain,
    processing_ms: timings.cloud ?? null,
    timings_ms: timings,
  };
}

// One line per reading stage in the device log (adb logcat ReactNativeJS), never an image or any
// recognised text: job id, counts, milliseconds and error codes only.
function trace(...parts) {
  // eslint-disable-next-line no-console
  console.log('[basira ocr]', ...parts);
}

const IMAGE_ATTEMPTS = 3;

// A photograph that did not arrive because the phone could not reach the glasses (no connection,
// a dropped connection, no answer in time) -> glasses_unreachable. Anything the glasses answered
// (a refusal, a damaged picture) stays images_unusable.
export function downloadFailureCode(error) {
  if (error?.status || error?.kind === 'malformed') return 'images_unusable';
  return 'glasses_unreachable';
}

// The reading's stage timings that the glasses keep (perception/ocr_jobs.py PHONE_TIMINGS):
// milliseconds (image_retries is a count), never an image, a token or any text.
function stageTimings(stages) {
  const out = {};
  for (const [key, value] of Object.entries(stages)) {
    if (Number.isFinite(value) && value >= 0) out[key] = Math.min(600000, Math.round(value));
  }
  return out;
}

// The worker. getSettings() and getToken() are read for every job, so a changed setting applies
// at once. Events (onEvent): online, offline, idle, claimed, downloading, sending, submitted,
// skipped, error. recognize is injectable for tests.
export function createOcrWorker({
  client, getSettings, getToken, workerId, platform = null, appVersion = null,
  onEvent = () => {}, waitS = 10, cloudTimeoutMs = 30000, cloudFetch = fetch, recognize = recognizeImages,
  probeCloud = probeService, now = Date.now, sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
}) {
  let stopped = false;
  let running = null;

  const reader = () => describeReader(getSettings(), getToken());

  async function submit(job, token, body) {
    const started = now();
    for (let attempt = 1; ; attempt += 1) {
      try {
        const reply = await client.ocrResult(job.id, token, body);
        if (attempt > 1) trace('result delivered', job.id, `attempt ${attempt}`, `${now() - started} ms`);
        return reply;
      } catch (error) {
        // 4xx: the glasses decided (job ended, claim lapsed, malformed): retrying changes nothing.
        if (error.status >= 400 && error.status < 500) {
          onEvent({ type: 'skipped', job, reason: error.code ?? error.message });
          return null;
        }
        if (stopped || now() - started >= SUBMIT_WINDOW_MS) {
          trace('result not delivered', job.id, error.kind ?? '', `attempt ${attempt}`, `${now() - started} ms`);
          throw error;
        }
        await sleep(Math.min(2000, 300 * attempt));   // same token and body: the glasses accept it once
      }
    }
  }

  // A broken transfer (a stream that ends early, a reset connection) is retried twice; a refusal
  // from the glasses (4xx: the job ended, the claim lapsed) is not.
  async function downloadWithRetry(job, claimToken, index, stats) {
    const started = now();
    for (let attempt = 1; ; attempt += 1) {
      const tried = now();
      try {
        const bytes = await client.ocrImageBytes(job.id, claimToken, index);
        stats.slowest = Math.max(stats.slowest, now() - started);
        trace('image', job.id, index, `${bytes.length} bytes`, `${now() - tried} ms`, `attempt ${attempt}`);
        return bytes;
      } catch (error) {
        stats.retries += 1;
        stats.slowest = Math.max(stats.slowest, now() - started);
        trace('image failed', job.id, index, error.status ?? 0, error.kind ?? String(error?.name ?? ''),
          `${now() - tried} ms`, `attempt ${attempt}`);
        if ((error.status >= 400 && error.status < 500) || attempt >= IMAGE_ATTEMPTS || stopped) throw error;
        await sleep(150 * attempt);
      }
    }
  }

  // Can the phone still reach the glasses and the service? Both asked at once, a few seconds each.
  async function probe(settings, token) {
    const glasses = Promise.resolve().then(() => client.health()).then(() => 'ok',
      (error) => (error?.status ? 'ok' : (error?.kind === 'timeout' ? 'timeout' : 'unreachable')));
    const service = Promise.resolve()
      .then(() => probeCloud({ endpoint: settings.cloudEndpoint, token, fetchImpl: cloudFetch }))
      .catch(() => 'unreachable');
    const [g, s] = await Promise.all([glasses, service]);
    return { glasses: g, service: s };
  }

  async function handle(job) {
    const settings = getSettings();
    const token = getToken();
    let claim;
    const stages = {};
    const claimStarted = now();
    try {
      claim = await client.ocrClaim(job.id, workerId);
    } catch (error) {
      if (error.status === 409 || error.status === 404 || error.status === 410) {
        onEvent({ type: 'skipped', job, reason: 'taken' });   // another phone, or it ended
        return;
      }
      throw error;
    }
    const claimToken = claim.claim_token;
    stages.claim = now() - claimStarted;
    onEvent({ type: 'claimed', job: claim.job ?? job });
    const started = now();
    let body;
    if (!reader()[0].available) {
      body = { status: 'failed', provider: CLOUD_PROVIDER_ID, error_code: 'cloud_disabled',
        error: 'Cloud reading is switched off in the app' };
    } else {
      let images = [];
      let downloadError = null;
      const stats = { slowest: 0, retries: 0 };
      try {
        onEvent({ type: 'downloading', job });
        trace('downloading', job.id, `claim ${stages.claim} ms`);
        const listing = await client.ocrImages(job.id, claimToken);
        stages.list = now() - started;
        images = await Promise.all((listing.images ?? []).map((image) => downloadWithRetry(job, claimToken, image.index, stats)));
      } catch (error) {
        if (error.status === 409 || error.status === 410) {
          onEvent({ type: 'skipped', job, reason: 'ended' });   // cancelled or expired meanwhile
          return;
        }
        downloadError = error;
      }
      if (downloadError) {
        // Tell the glasses at once, so they speak now rather than after their deadline.
        const code = downloadFailureCode(downloadError);
        trace('download failed', job.id, code, downloadError.status ?? 0, downloadError.kind ?? String(downloadError.name ?? ''),
          String(downloadError.message ?? '').slice(0, 120), `${now() - started} ms`, `${stats.retries} retries`);
        const reply = await submit(job, claimToken, { status: 'failed', provider: CLOUD_PROVIDER_ID,
          error_code: code,
          error: code === 'glasses_unreachable'
            ? 'The phone lost its connection to the glasses while collecting the photographs'
            : 'The phone could not use the photographs from the glasses',
          timings_ms: stageTimings({ ...stages, download: now() - started, image_max: stats.slowest,
            image_retries: stats.retries }) });
        if (reply) onEvent({ type: 'submitted', job: reply.job ?? job, duplicate: Boolean(reply.duplicate) });
        return;
      }
      const download = now() - started;
      Object.assign(stages, { download, image_max: stats.slowest, image_retries: stats.retries });
      onEvent({ type: 'sending', job, count: images.length, bytes: images.reduce((n, i) => n + i.length, 0) });
      trace('sending', job.id, `${images.length} images`, `${images.reduce((n, i) => n + i.length, 0)} bytes`, `download ${download} ms`);
      const language = job.language_hint ?? (settings.preferredLanguage === 'auto' ? null : settings.preferredLanguage);
      try {
        const { result, cloudMs } = await recognize({ endpoint: settings.cloudEndpoint, token, images, language,
          jobId: job.id, fetchImpl: cloudFetch, timeoutMs: cloudTimeoutMs, now });
        body = toGlassesResult(result, stageTimings({ ...stages, cloud: cloudMs, model: result.modelMs ?? undefined }));
        trace('answer', job.id, result.status, `cloud ${cloudMs} ms`);
      } catch (error) {
        images = [];            // not needed for the probes
        let code = error instanceof CloudError ? error.code : 'provider_error';
        let message = String(error?.message ?? 'Reading failed').slice(0, 200);
        const timings = { ...stages, cloud: error?.elapsedMs };
        if (error instanceof CloudError && error.phase) {
          // No answer from the service. Which link broke? Ask the glasses and the free status page.
          const probeStarted = now();
          const seen = await probe(settings, token);
          timings.probe = now() - probeStarted;
          const named = classifyCloudFailure(code, seen);
          trace('no answer', job.id, code, error.phase, `${error.attempts} attempt(s)`, `${error.uploadBytes} bytes`,
            `${error.elapsedMs} ms`, `glasses ${seen.glasses}`, `service ${seen.service}`, '->', named);
          if (named !== code) message = WHY[named] ?? message;
          code = named;
        } else {
          trace('failed', job.id, code, error instanceof CloudError ? (error.status ?? '') : String(error?.name ?? 'Error'));
        }
        body = { status: 'failed', provider: CLOUD_PROVIDER_ID, error_code: code, error: message,
          timings_ms: stageTimings(timings) };
      } finally {
        images = [];            // the only references to the photographs: gone
      }
    }
    const reply = await submit(job, claimToken, body);
    trace('submitted', job.id, body.status, reply ? 'accepted' : 'skipped');
    if (reply) onEvent({ type: 'submitted', job: reply.job ?? job, body, duplicate: Boolean(reply.duplicate) });
  }

  async function loop() {
    let failures = 0;
    while (!stopped) {
      // The phone always polls while connected, also with cloud reading off: the glasses can then
      // say "cloud reading is turned off" instead of "the phone is not connected".
      const pollStarted = now();
      try {
        const reply = await client.ocrPoll({ worker_id: workerId, providers: reader(), platform, app_version: appVersion },
          waitS);
        const jobs = reply?.jobs;
        if (stopped) break;
        failures = 0;
        onEvent({ type: reader()[0].available ? 'online' : 'idle' });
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
    reader,
  };
}

// The message the glasses keep with a classified failure (shown in the app's job details).
const WHY = {
  wifi_lost: 'The phone lost its network connection: it could reach neither the glasses nor the reading service',
  no_internet: 'The phone reaches the glasses but not the reading service: the internet connection is down',
  cloud_upload_failed: 'The reading service is reachable, but sending the photographs to it failed',
};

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
      capturing: 'The glasses are capturing three photographs...',
      pending: 'Waiting for this phone to collect the photographs...',
      claimed: 'Collecting the photographs from the glasses...',
      processing: 'The AI reader is reading the text...',
      completed: 'Read.',
      no_text: 'No text was found in the photographs.',
      failed: 'Reading failed.',
      cancelled: 'Reading cancelled.',
      expired: 'The reading request timed out.',
    },
    stages: {
      downloading: 'Collecting the photographs from the glasses...',
      sending: 'Sending the photographs to the AI reader and waiting for the text...',
    },
    errors: {
      camera_failed: 'The glasses could not take the photographs.',
      images_unusable: 'The photographs are unclear (almost black or blank). Please try again.',
      glasses_unreachable: 'The phone lost its connection to the glasses while collecting the photographs. Check the Wi-Fi and try again.',
      wifi_lost: 'The phone lost its network connection during the reading. Check the Wi-Fi and try again.',
      cloud_upload_failed: 'Sending the photographs to the reading service failed. The service is reachable; try again.',
      timeout: 'The reading request timed out. Try again.',
      worker_timeout: 'The phone stopped responding during the reading. Keep the app open and try again.',
      backend_timeout: 'The reading service took too long. Try again.',
      no_internet: 'Internet connection is unavailable, so cloud reading is unavailable.',
      cloud_unavailable: 'Cloud reading is unavailable right now. Try again later.',
      cloud_disabled: 'Cloud reading is switched off in Reading settings.',
      cloud_auth: 'The reading service refused this phone. Check the token in Reading settings.',
      cloud_rejected: 'The reading service refused the photographs.',
      rate_limited: 'Too many readings. Wait a moment and try again.',
      malformed_response: 'The AI reader gave no usable answer. Try again.',
      unreadable: 'The photographs are unclear. Please try again.',
      inconsistent_images: 'The photographs did not show the same text. Hold still and try again.',
      provider_error: 'Reading failed on this phone. Try again.',
    },
    uncertain: 'Some text could not be read clearly ([?] marks an unclear word).',
    provider: 'Reader',
    language: 'Language',
    duration: 'Total time',
    aiTime: 'AI',
    workerReady: 'Cloud reading is on: this phone sends the glasses\' photographs to the reading service while the app is open.',
    workerOff: 'Cloud reading is off. Turn it on in Reading settings to read text.',
    workerNotSetUp: 'Cloud reading is not set up: enter the service address and token in Reading settings.',
    workerOffline: 'Cannot reach the glasses for reading jobs.',
    background: 'Reading stops when the app is in the background or the phone is locked.',
    privacy: 'When you ask to read text, the glasses take three photographs. This phone sends them to the BASIRA reading service, which sends them to OpenAI to recognise the text. Nothing is sent at any other time. The photographs are deleted from the glasses and this phone when the reading ends; OpenAI may keep request data for up to 30 days for abuse monitoring, and deleting local copies does not delete it there.',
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
      capturing: 'النظارة تلتقط ثلاث صور...',
      pending: 'في انتظار أن يستلم هذا الهاتف الصور...',
      claimed: 'جارٍ استلام الصور من النظارة...',
      processing: 'القارئ الذكي يقرأ النص...',
      completed: 'تمت القراءة.',
      no_text: 'لم يُعثر على نص في الصور.',
      failed: 'فشلت القراءة.',
      cancelled: 'تم إلغاء القراءة.',
      expired: 'انتهت مهلة طلب القراءة.',
    },
    stages: {
      downloading: 'جارٍ استلام الصور من النظارة...',
      sending: 'جارٍ إرسال الصور إلى القارئ الذكي وانتظار النص...',
    },
    errors: {
      camera_failed: 'لم تتمكن النظارة من التقاط الصور.',
      images_unusable: 'الصور غير واضحة (شبه سوداء أو فارغة). حاول مرة أخرى.',
      glasses_unreachable: 'انقطع اتصال الهاتف بالنظارة أثناء استلام الصور. تحقق من شبكة Wi-Fi وحاول مرة أخرى.',
      wifi_lost: 'فقد الهاتف اتصاله بالشبكة أثناء القراءة. تحقق من شبكة Wi-Fi وحاول مرة أخرى.',
      cloud_upload_failed: 'فشل إرسال الصور إلى خدمة القراءة. الخدمة متاحة؛ حاول مرة أخرى.',
      timeout: 'انتهت مهلة طلب القراءة. حاول مرة أخرى.',
      worker_timeout: 'توقف الهاتف عن الاستجابة أثناء القراءة. أبقِ التطبيق مفتوحاً وحاول مرة أخرى.',
      backend_timeout: 'استغرقت خدمة القراءة وقتاً طويلاً. حاول مرة أخرى.',
      no_internet: 'الاتصال بالإنترنت غير متاح، لذلك القراءة السحابية غير متاحة.',
      cloud_unavailable: 'القراءة السحابية غير متاحة الآن. حاول لاحقاً.',
      cloud_disabled: 'القراءة السحابية متوقفة في إعدادات القراءة.',
      cloud_auth: 'رفضت خدمة القراءة هذا الهاتف. تحقق من الرمز في إعدادات القراءة.',
      cloud_rejected: 'رفضت خدمة القراءة الصور.',
      rate_limited: 'طلبات قراءة كثيرة. انتظر قليلاً وحاول مرة أخرى.',
      malformed_response: 'لم يقدّم القارئ الذكي إجابة صالحة. حاول مرة أخرى.',
      unreadable: 'الصور غير واضحة. حاول مرة أخرى.',
      inconsistent_images: 'الصور لم تُظهر النص نفسه. ثبّت رأسك وحاول مرة أخرى.',
      provider_error: 'فشلت القراءة على هذا الهاتف. حاول مرة أخرى.',
    },
    uncertain: 'تعذرت قراءة بعض النص بوضوح (العلامة [?] تعني كلمة غير واضحة).',
    provider: 'القارئ',
    language: 'اللغة',
    duration: 'المدة الكلية',
    aiTime: 'الذكاء الاصطناعي',
    workerReady: 'القراءة السحابية مفعّلة: يرسل هذا الهاتف صور النظارة إلى خدمة القراءة ما دام التطبيق مفتوحاً.',
    workerOff: 'القراءة السحابية متوقفة. فعّلها في إعدادات القراءة لقراءة النصوص.',
    workerNotSetUp: 'القراءة السحابية غير مُعدّة: أدخل عنوان الخدمة والرمز في إعدادات القراءة.',
    workerOffline: 'تعذر الوصول إلى النظارة لاستلام مهام القراءة.',
    background: 'تتوقف القراءة عندما يكون التطبيق في الخلفية أو الهاتف مقفلاً.',
    privacy: 'عندما تطلب قراءة نص، تلتقط النظارة ثلاث صور. يرسلها هذا الهاتف إلى خدمة قراءة بصيرة، التي ترسلها إلى OpenAI للتعرف على النص. لا يُرسل شيء في أي وقت آخر. تُحذف الصور من النظارة ومن هذا الهاتف عند انتهاء القراءة؛ وقد تحتفظ OpenAI ببيانات الطلب حتى 30 يوماً لمراقبة إساءة الاستخدام، وحذف النسخ المحلية لا يحذفها هناك.',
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
