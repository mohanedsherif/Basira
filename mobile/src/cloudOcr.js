// The BASIRA cloud OCR backend, from the phone. Plain JS (no React Native imports) so it is tested
// under Node. The phone holds only the backend's address and its own revocable token; the OpenAI
// key never leaves the backend (cloud/ocr_backend).
//
//   POST <endpoint>/api/v1/ocr   Authorization: Bearer <token>
//        multipart/form-data: images (JPEG, in capture order), language, job_id
//   200  { status, text, language, lines: [{ text, language }], uncertain, processing_ms, model_ms, usage }
//
// The multipart body is built here as bytes and sent with a fetch that accepts a Uint8Array body:
// expo/fetch in the app (part of Expo, so no native module and it runs in Expo Go), Node's fetch
// in the tests. No image is written to the phone's storage.

import { untilAborted } from './abort.js';

export const CLOUD_PROVIDER_ID = 'cloud_openai';
export const RECOGNITION_STATUSES = ['completed', 'partial', 'no_text', 'unreadable', 'inconsistent_images'];
const MAX_LINES = 200;
const MAX_LINE_CHARS = 1000;
const encoder = new TextEncoder();

export class CloudError extends Error {
  constructor(code, message, status = 0) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

// HTTPS only. Plain HTTP is accepted for the loopback addresses used in development (the Android
// emulator reaches the PC as 10.0.2.2), never for a real network address.
export function normaliseEndpoint(value) {
  const url = String(value ?? '').trim().replace(/\/+$/, '');
  if (/^https:\/\/[^\s/?#]+(\/[^\s?#]*)?$/i.test(url)) return url;
  if (/^http:\/\/(localhost|127\.0\.0\.1|10\.0\.2\.2)(:\d+)?$/i.test(url)) return url;
  return '';
}

export function cloudConfigured(endpoint, token) {
  return Boolean(normaliseEndpoint(endpoint) && typeof token === 'string' && token.trim().length >= 16);
}

function randomBoundary() {
  let out = 'basira-';
  for (let i = 0; i < 24; i += 1) out += 'abcdefghijklmnopqrstuvwxyz0123456789'[Math.floor(Math.random() * 36)];
  return out;
}

// fields: { name: string value }, images: [Uint8Array]. Returns { body: Uint8Array, contentType }.
export function buildMultipart(fields, images, boundary = randomBoundary()) {
  const parts = [];
  for (const [name, value] of Object.entries(fields)) {
    if (value === undefined || value === null || value === '') continue;
    parts.push(encoder.encode(`--${boundary}\r\nContent-Disposition: form-data; name="${name}"\r\n\r\n${value}\r\n`));
  }
  images.forEach((bytes, index) => {
    parts.push(encoder.encode(`--${boundary}\r\nContent-Disposition: form-data; name="images"; `
      + `filename="image${index + 1}.jpg"\r\nContent-Type: image/jpeg\r\n\r\n`));
    parts.push(bytes);
    parts.push(encoder.encode('\r\n'));
  });
  parts.push(encoder.encode(`--${boundary}--\r\n`));
  const body = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let offset = 0;
  for (const part of parts) {
    body.set(part, offset);
    offset += part.length;
  }
  return { body, contentType: `multipart/form-data; boundary=${boundary}` };
}

// The backend's answer, checked again here: the glasses get nothing the phone did not verify.
export function validateCloudResult(body) {
  const bad = () => new CloudError('malformed_response', 'The reading service sent an unreadable answer', 200);
  if (!body || typeof body !== 'object' || !RECOGNITION_STATUSES.includes(body.status)) throw bad();
  if (!Array.isArray(body.lines) || typeof body.uncertain !== 'boolean') throw bad();
  const lines = [];
  for (const line of body.lines.slice(0, MAX_LINES)) {
    if (!line || typeof line.text !== 'string') throw bad();
    const text = line.text.normalize('NFC').replace(/[\u0000-\u001f\u007f]+/g, ' ').replace(/\s+/g, ' ').trim()
      .slice(0, MAX_LINE_CHARS);
    if (text) lines.push({ text, language: ['en', 'ar'].includes(line.language) ? line.language : null });
  }
  const speaks = body.status === 'completed' || body.status === 'partial';
  return {
    status: body.status,
    lines: speaks ? lines : [],
    uncertain: body.uncertain,
    modelMs: Number.isFinite(body.model_ms) ? body.model_ms : null,
    backendMs: Number.isFinite(body.processing_ms) ? body.processing_ms : null,
    usage: body.usage && typeof body.usage === 'object' ? body.usage : null,
  };
}

// HTTP status / backend code -> the code the glasses turn into speech (controller.FAILURE_PHRASES).
function failureFor(status, code) {
  if (status === 401 || status === 403) {
    return new CloudError('cloud_auth', 'The reading service refused this phone. Check the token in Reading settings.', status);
  }
  if (status === 429 && ['total_limit', 'total_budget'].includes(code)) {
    return new CloudError('rate_limited', 'The reading service\'s testing allowance is used up. Its owner must raise it.', status);
  }
  if (status === 429 && ['daily_limit', 'service_daily_limit', 'daily_budget'].includes(code)) {
    // Still "rate_limited" for the glasses (a code they speak); the phone says which ceiling.
    return new CloudError('rate_limited', 'Today\'s reading limit is reached. Readings resume tomorrow.', status);
  }
  if (status === 429) return new CloudError('rate_limited', 'Too many readings. Wait a moment.', status);
  if (status === 504 || code === 'provider_timeout') {
    return new CloudError('backend_timeout', 'The reading service took too long.', status);
  }
  if (status === 502 && ['malformed_model_output', 'incomplete_model_output', 'model_refused'].includes(code)) {
    return new CloudError('malformed_response', 'The AI reader gave no usable answer.', status);
  }
  if (status >= 500) return new CloudError('cloud_unavailable', 'The reading service is unavailable right now.', status);
  return new CloudError('cloud_rejected', 'The reading service refused the photographs.', status);
}

// Send the photographs in one request. Resolves to { result, cloudMs } or throws CloudError.
export async function recognizeImages({ endpoint, token, images, language = null, jobId = null,
  fetchImpl = fetch, timeoutMs = 30000, now = Date.now }) {
  const url = normaliseEndpoint(endpoint);
  if (!url || !token) throw new CloudError('cloud_disabled', 'No reading service is set up on this phone');
  const { body, contentType } = buildMultipart({ language: language ?? 'auto', job_id: jobId ?? '' }, images);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const started = now();
  let response;
  let payload = null;
  let retried = false;
  // What a failure without an answer looks like, for the diagnostics (never any image or text).
  const fail = (code, message, phase) => Object.assign(new CloudError(code, message), {
    phase, attempts: retried ? 2 : 1, elapsedMs: now() - started, uploadBytes: body.length });
  try {
    for (;;) {
      try {
        response = await fetchImpl(`${url}/api/v1/ocr`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${token}`, 'Content-Type': contentType },
          body,
          signal: controller.signal,
        });
        break;
      } catch (error) {
        // No answer at all. A connection that failed outright is tried once more while time is
        // left (lossy routes drop some connections); the job id stops the service from reading the
        // same photographs twice if the first attempt did arrive.
        if (error?.name !== 'AbortError' && !retried && now() - started < timeoutMs - 8000) {
          retried = true;
          continue;
        }
        // phase 'request': nothing came back, not even the headers (the upload, or the wait for
        // the answer, failed or timed out).
        throw error?.name === 'AbortError'
          ? fail('backend_timeout', 'The reading service took too long.', 'request')
          : fail('no_internet', 'The phone cannot reach the reading service. Check its internet connection.', 'request');
      }
    }
    // The answer's body is under the same deadline: the internet can vanish after the headers.
    try {
      payload = await untilAborted(response.json(), controller.signal);
    } catch {
      if (controller.signal.aborted) throw fail('backend_timeout', 'The reading service took too long.', 'answer');
      payload = null;
    }
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) {
    if (retried && payload?.error?.code === 'duplicate_request') {
      // The first attempt reached the service but its answer was lost on the way back.
      throw new CloudError('cloud_unavailable', 'The connection to the reading service dropped. Try again.', response.status);
    }
    throw failureFor(response.status, payload?.error?.code);
  }
  return { result: validateCloudResult(payload), cloudMs: now() - started };
}

// ── Reading service health (GET <endpoint>/api/v1/status, cloud/ocr_backend) ──
// Free for the service: it never calls a paid OpenAI API. level: ok | warning | danger | off.
export const SERVICE_HEALTH_TEXT = {
  not_set_up: { level: 'off', text: 'Not set up: enter the service address and token in Reading settings.' },
  off: { level: 'off', text: 'Cloud reading is switched off in Reading settings.' },
  checking: { level: 'warning', text: 'Checking the reading service...' },
  ready: { level: 'ok', text: 'Reading service ready.' },
  no_internet: { level: 'danger', text: 'The phone cannot reach the reading service. Check the internet connection.' },
  timeout: { level: 'danger', text: 'The reading service did not answer in time.' },
  token_refused: { level: 'danger', text: 'The reading service refused this phone\'s token. Check it in Reading settings.' },
  not_configured: { level: 'danger', text: 'The reading service is missing its server settings (OpenAI key or phone token digest).' },
  provider_auth: { level: 'danger', text: 'OpenAI refused the service\'s API key.' },
  model_unavailable: { level: 'danger', text: 'The configured AI model is not available to the service.' },
  provider_unreachable: { level: 'danger', text: 'The reading service cannot reach OpenAI right now.' },
  provider_busy: { level: 'warning', text: 'OpenAI is busy or the account\'s quota is used up.' },
  provider_error: { level: 'warning', text: 'The reading service could not check OpenAI.' },
  limit_reached: { level: 'warning', text: 'The reading limit is reached (today\'s, or the testing allowance). No more readings are sent.' },
  not_basira: { level: 'danger', text: 'That address is not a BASIRA reading service.' },
  unavailable: { level: 'danger', text: 'The reading service is unavailable right now.' },
};

// After a reading that got no answer from the service, the phone asks two cheap questions at once:
// can it still reach the glasses, and can it still reach the service's free status page? The
// answers name the failure (classifyCloudFailure). Resolves to 'ok', 'timeout', 'unreachable' or
// 'refused'; never throws, never spends a paid reading.
export async function probeService({ endpoint, token, fetchImpl = fetch, timeoutMs = 4000 }) {
  const { state } = await checkServiceOnce({ endpoint, token, enabled: true, fetchImpl, timeoutMs });
  if (state === 'no_internet') return 'unreachable';
  if (state === 'timeout') return 'timeout';
  if (state === 'token_refused' || state === 'not_set_up' || state === 'not_basira') return 'refused';
  return 'ok';                // it answered: the internet path to the service works
}

// code: the CloudError code of a request that got no answer (no_internet or backend_timeout).
// glasses / service: 'ok', 'timeout', 'unreachable' or 'refused' from the probes after it.
//   both unreachable       -> wifi_lost            the phone's own network went away
//   glasses ok, service not -> no_internet          the local Wi-Fi works, the internet does not
//   service ok              -> cloud_upload_failed  the service is reachable: the upload itself broke
//                              (or backend_timeout:  the service was too slow to answer)
export function classifyCloudFailure(code, { glasses, service }) {
  if (code !== 'no_internet' && code !== 'backend_timeout') return code;
  if (service === 'ok' || service === 'refused') {
    return code === 'backend_timeout' ? 'backend_timeout' : 'cloud_upload_failed';
  }
  if (glasses !== 'ok') return 'wifi_lost';
  return 'no_internet';
}

export function describeServiceHealth(state) {
  return SERVICE_HEALTH_TEXT[state] ?? SERVICE_HEALTH_TEXT.unavailable;
}

// Resolves to { state, limits?, model? }; never throws. The token goes only to an HTTPS address
// (or the development loopback addresses that normaliseEndpoint allows).
export async function checkService({ endpoint, token, enabled = true, fetchImpl = fetch, timeoutMs = 8000 }) {
  const first = await checkServiceOnce({ endpoint, token, enabled, fetchImpl, timeoutMs });
  // One lost connection must not turn the indicator red: ask once more before saying so.
  if (first.state === 'no_internet' || first.state === 'timeout') {
    return checkServiceOnce({ endpoint, token, enabled, fetchImpl, timeoutMs });
  }
  return first;
}

async function checkServiceOnce({ endpoint, token, enabled, fetchImpl, timeoutMs }) {
  const url = normaliseEndpoint(endpoint);
  if (!url || !cloudConfigured(endpoint, token)) return { state: 'not_set_up' };
  if (!enabled) return { state: 'off' };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let response;
  let body = null;
  try {
    response = await fetchImpl(`${url}/api/v1/status`, {
      method: 'GET', headers: { Authorization: `Bearer ${token}` }, signal: controller.signal,
    });
    try {
      body = await untilAborted(response.json(), controller.signal);
    } catch (error) {
      if (controller.signal.aborted) throw error;
      body = null;
    }
  } catch (error) {
    return { state: error?.name === 'AbortError' ? 'timeout' : 'no_internet' };
  } finally {
    clearTimeout(timer);
  }
  if (response.status === 401 || response.status === 403) return { state: 'token_refused' };
  if (!response.ok) return { state: 'unavailable' };
  if (!body || body.service !== 'basira-cloud-ocr') return { state: 'not_basira' };
  const extra = { limits: body.limits ?? null, model: typeof body.model === 'string' ? body.model : null };
  if (!body.configured) return { state: 'not_configured', ...extra };
  if (body.provider?.state === 'error') {
    const code = body.provider.code;
    return { state: SERVICE_HEALTH_TEXT[code] ? code : 'provider_error', ...extra };
  }
  if (body.limit_reached) return { state: 'limit_reached', ...extra };
  return { state: body.ready ? 'ready' : 'unavailable', ...extra };
}
