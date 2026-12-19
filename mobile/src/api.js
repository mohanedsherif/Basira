// Client for the Basira local API (src/basira/api/server.py). No React Native imports, so the
// same file runs under Node for the contract tests.

export const TERMINAL_SOS_STATES = ['accepted', 'failed', 'unknown', 'dry_run', 'cancelled'];

// Worded to claim only what the glasses know. "accepted" is not "delivered": Telegram took the
// message, and nothing reports whether a person read it.
const SOS_TEXT = {
  pending: 'Saved on the glasses, sending now.',
  sending: 'Sending now.',
  retrying: 'Could not send yet. Still trying.',
  accepted: 'Accepted by Telegram. We cannot confirm anyone has read it. Call someone if you can.',
  failed: 'Could not be sent. Call for help another way.',
  unknown: 'Delivery unknown: it may or may not have arrived. Call for help another way.',
  dry_run: 'Test mode: nothing was sent to anyone.',
  cancelled: 'Cancelled.',
};

export function describeSosStatus(status) {
  return SOS_TEXT[status] ?? `Unknown status: ${status}`;
}

import { untilAborted } from './abort.js';

// kind says why a request without an HTTP answer failed, for the reading diagnostics:
// 'timeout' (no answer before the deadline), 'network' (no connection, or it dropped) or
// 'cancelled'. A request the glasses answered has kind 'http'.
export class ApiError extends Error {
  constructor(message, status, kind = status ? 'http' : 'network') {
    super(message);
    this.status = status;
    this.kind = kind;
  }
}

export function normaliseBaseUrl(address) {
  const trimmed = address.trim().replace(/\/+$/, '');
  if (!trimmed) return '';
  const withScheme = /^https?:\/\//i.test(trimmed) ? trimmed : `http://${trimmed}`;
  return /:\d+$/.test(withScheme) ? withScheme : `${withScheme}:8765`;
}

export function newRequestId() {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

async function send({ baseUrl, token, fetchImpl, timeoutMs, claimToken, signal }, method, path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  // The caller may cancel too (the live preview on unmount, backgrounding or disconnection).
  const cancel = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener?.('abort', cancel);
  // Expo Web's JSON POST causes a browser OPTIONS preflight. The Pi only permits it for
  // explicit development origins; Android Expo Go has no browser CORS enforcement.
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (claimToken) headers['X-Basira-Claim'] = claimToken;
  let response;
  let payload = {};
  let parsed = true;
  try {
    response = await fetchImpl(`${baseUrl}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
    try {
      payload = await untilAborted(response.json(), controller.signal);   // same deadline as the request
    } catch (error) {
      if (controller.signal.aborted) throw error;
      parsed = false;         // an empty or non-JSON body
    }
  } catch (error) {
    if (signal?.aborted) {
      const cancelled = new ApiError('Cancelled', 0, 'cancelled');
      cancelled.cancelled = true;
      throw cancelled;
    }
    throw error.name === 'AbortError'
      ? new ApiError('The glasses did not answer in time', 0, 'timeout')
      : new ApiError('Cannot reach the glasses', 0, 'network');
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener?.('abort', cancel);
  }
  if (!response.ok) {
    const error = new ApiError(payload?.error ?? `Request failed (${response.status})`, response.status);
    if (payload?.code) error.code = payload.code;
    throw error;
  }
  // A success the app cannot read is a failure, never an empty object that later screens
  // would mistake for "no data" (or crash on).
  if (!parsed || payload === null || typeof payload !== 'object') {
    throw new ApiError('The glasses sent an unreadable answer', 0, 'malformed');
  }
  return payload;
}

export const MAX_OCR_IMAGE_BYTES = 8 * 1024 * 1024;

// GET one OCR photograph as raw bytes (Uint8Array): image/jpeg, only for the holder of the job's
// claim token. fetchImpl must support arrayBuffer(): the app passes expo/fetch (bundled with Expo,
// so it works in Expo Go); Node's fetch has it too. No base64 anywhere on this path.
async function fetchJpeg({ baseUrl, token, fetchImpl, timeoutMs }, path, claimToken) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    let response;
    try {
      response = await fetchImpl(`${baseUrl}${path}`, {
        method: 'GET',
        headers: { Authorization: `Bearer ${token}`, 'X-Basira-Claim': claimToken },
        signal: controller.signal,
      });
    } catch (error) {
      throw error.name === 'AbortError'
        ? new ApiError('The picture did not arrive in time', 0, 'timeout')
        : new ApiError('Cannot reach the glasses', 0, 'network');
    }
    if (!response.ok) {
      let payload = {};
      try { payload = await response.json(); } catch { /* not JSON */ }
      const error = new ApiError(payload.error ?? `Request failed (${response.status})`, response.status);
      error.code = payload.code;
      throw error;
    }
    const type = response.headers.get('content-type') ?? '';
    const length = Number(response.headers.get('content-length') ?? 0);
    if (!type.startsWith('image/jpeg')) throw new ApiError('The glasses sent something that is not a JPEG picture', 502);
    if (length > MAX_OCR_IMAGE_BYTES) throw new ApiError('The picture is too large', 413);
    // The body has its own deadline: a read that never ends must fail, not hang the reading.
    let bodyTimer;
    const deadline = new Promise((_, reject) => {
      bodyTimer = setTimeout(() => reject(new ApiError('The picture did not arrive in time', 0, 'timeout')), timeoutMs);
    });
    let bytes;
    try {
      bytes = new Uint8Array(await Promise.race([response.arrayBuffer(), deadline]));
    } catch (error) {
      if (error instanceof ApiError) throw error;
      // The connection dropped part-way through the picture.
      throw new ApiError('The picture stopped arriving', 0, 'network');
    } finally {
      clearTimeout(bodyTimer);
    }
    if (bytes.length > MAX_OCR_IMAGE_BYTES) throw new ApiError('The picture is too large', 413);
    if (bytes[0] !== 0xff || bytes[1] !== 0xd8) throw new ApiError('The glasses sent something that is not a JPEG picture', 502);
    return bytes;
  } finally {
    clearTimeout(timer);
  }
}

// Exchange the 6-digit code printed by scripts/deploy/pair_phone.sh on the glasses for the API
// token. Returns { baseUrl, token } to keep in secure storage. No token is needed to call it.
export async function pairWithCode({ address, code, fetchImpl = fetch, timeoutMs = 5000 }) {
  const baseUrl = normaliseBaseUrl(address ?? '');
  const pin = String(code ?? '').replace(/\s+/g, '');
  if (!baseUrl) throw new ApiError('Enter the glasses address.', 0);
  if (!/^\d{6}$/.test(pin)) throw new ApiError('The pairing code has 6 digits.', 0);
  try {
    const { token } = await send({ baseUrl, fetchImpl, timeoutMs }, 'POST', '/pair', { pin });
    return { baseUrl, token };
  } catch (error) {
    if (error.status === 403) throw new ApiError('Wrong pairing code. Check it and try again.', 403);
    if (error.status === 409) {
      throw new ApiError('Pairing is not open, or the code was used or expired. Run pair_phone.sh on the glasses and use the new code.', 409);
    }
    throw error;
  }
}

// Reads that the app repeats every couple of seconds use readTimeoutMs: the glasses answer them in
// well under a second on the local network (measured 80-260 ms), so waiting longer only delays
// noticing that they are off. Actions (commands, settings, SOS) keep the longer timeoutMs.
// binaryFetchImpl downloads the OCR photographs (raw bytes); the app passes expo/fetch.
export function createClient({ baseUrl, token, fetchImpl = fetch, binaryFetchImpl = fetchImpl, timeoutMs = 5000,
  readTimeoutMs = 3000 }) {
  const request = (method, path, body) => send({ baseUrl, token, fetchImpl, timeoutMs }, method, path, body);
  const read = (path) => send({ baseUrl, token, fetchImpl, timeoutMs: readTimeoutMs }, 'GET', path);

  return {
    health: () => read('/health'),
    // Opens a pairing window for another phone; answers { pin, expires_in }.
    startPairing: () => request('POST', '/pairing/start'),
    status: () => read('/status'),
    detections: () => read('/detections'),
    // Demonstration view: models, objects with track ids, alert reasons, measured performance.
    diagnostics: () => read('/diagnostics'),
    // Live camera preview (off unless the user turns it on): one JPEG frame (base64) and the boxes
    // of that same frame. after + session = the frame already shown; then an unchanged frame has
    // no image. signal (AbortSignal) cancels the request.
    preview: ({ after = null, session = null, signal } = {}) => {
      const query = [];
      if (after != null) query.push(`after=${encodeURIComponent(after)}`);
      if (after != null && session) query.push(`session=${encodeURIComponent(session)}`);
      return send({ baseUrl, token, fetchImpl, timeoutMs: readTimeoutMs, signal }, 'GET',
        query.length ? `/preview?${query.join('&')}` : '/preview');
    },
    command: (name) => request('POST', `/commands/${name}`),
    settings: (values) => request('POST', '/settings', values),
    faces: () => read('/faces'),
    deleteFace: (id) => request('DELETE', `/faces/${encodeURIComponent(id)}`),
    sosList: () => read('/sos'),
    sosEvent: (id) => read(`/sos/${encodeURIComponent(id)}`),
    sosCancel: (id) => request('POST', `/sos/${encodeURIComponent(id)}/cancel`),
    // Voice assistant: the glasses record and transcribe; the app starts it and follows its state.
    voiceStatus: () => read('/voice'),
    voiceStart: () => request('POST', '/voice/start'),
    voiceCancel: () => request('POST', '/voice/cancel'),
    // Text reading (audit_reports/MOBILE_OCR_API_CONTRACT.md).
    ocrCapabilities: () => read('/ocr/capabilities'),
    ocrRequest: ({ english = false, language = null } = {}) => request('POST', '/ocr/request', { english, language }),
    ocrCancel: () => request('POST', '/ocr/cancel'),
    ocrJobs: () => read('/ocr/jobs'),
    ocrJob: (id) => read(`/ocr/jobs/${encodeURIComponent(id)}`),
    ocrSpeak: (id) => request('POST', `/ocr/jobs/${encodeURIComponent(id)}/speak`),
    // Long poll: the glasses hold the request up to waitS seconds until a job is ready.
    ocrPoll: (worker, waitS = 10) => send({ baseUrl, token, fetchImpl, timeoutMs: (waitS + 5) * 1000 },
      'POST', '/ocr/worker/poll', { ...worker, wait_s: waitS }),
    ocrClaim: (id, workerId) => request('POST', `/ocr/jobs/${encodeURIComponent(id)}/claim`, { worker_id: workerId }),
    // The photographs of a claimed job: their list, then each one's JPEG bytes.
    ocrImages: (id, claimToken) => send({ baseUrl, token, fetchImpl, timeoutMs: readTimeoutMs, claimToken },
      'GET', `/ocr/jobs/${encodeURIComponent(id)}/images`),
    ocrImageBytes: (id, claimToken, index, imageTimeoutMs = 10000) => fetchJpeg(
      { baseUrl, token, fetchImpl: binaryFetchImpl, timeoutMs: imageTimeoutMs },
      `/ocr/jobs/${encodeURIComponent(id)}/images/${Number(index)}`, claimToken),
    ocrResult: (id, claimToken, body) => request('POST', `/ocr/jobs/${encodeURIComponent(id)}/result`,
      { ...body, claim_token: claimToken }),
    // Reuse the same requestId when retrying, so a lost reply cannot raise a second alert.
    // location: the fields from src/sos.js (location_status, latitude, longitude, accuracy_m,
    // location_at, location_source). latitude/longitude alone still work for older callers.
    sos: ({ requestId, message, latitude, longitude, location }) =>
      request('POST', '/sos', { request_id: requestId, message, latitude, longitude, ...(location ?? {}) }),
    // A fresh position for an alert already raised (sent as a follow-up message).
    sosLocation: (id, location) => request('POST', `/sos/${encodeURIComponent(id)}/location`, location),
    // Tells the contacts an alert was a false alarm; only for an alert that was already sent.
    sosFalseAlarm: (id) => request('POST', `/sos/${encodeURIComponent(id)}/false-alarm`, { confirm: true }),
    sosContacts: () => read('/sos/contacts'),
    addSosContact: ({ name, address }) => request('POST', '/sos/contacts', { name, address, channel: 'telegram' }),
    updateSosContact: (id, fields) => request('POST', `/sos/contacts/${encodeURIComponent(id)}`, fields),
    deleteSosContact: (id) => request('DELETE', `/sos/contacts/${encodeURIComponent(id)}`),
    // Sends a test message to one contact (nothing is sent while the glasses are in SOS test mode).
    testSosContact: (id) => request('POST', `/sos/contacts/${encodeURIComponent(id)}/test`),
  };
}
