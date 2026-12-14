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

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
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

async function send({ baseUrl, token, fetchImpl, timeoutMs }, method, path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  // Expo Web's JSON POST causes a browser OPTIONS preflight. The Pi only permits it for
  // explicit development origins; Android Expo Go has no browser CORS enforcement.
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  let response;
  try {
    response = await fetchImpl(`${baseUrl}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
  } catch (error) {
    throw new ApiError(error.name === 'AbortError' ? 'The glasses did not answer in time' : 'Cannot reach the glasses', 0);
  } finally {
    clearTimeout(timer);
  }
  let payload = {};
  try {
    payload = await response.json();
  } catch {
    // An empty or non-JSON body is handled by the status check below.
  }
  if (!response.ok) {
    const error = new ApiError(payload.error ?? `Request failed (${response.status})`, response.status);
    if (payload.code) error.code = payload.code;
    throw error;
  }
  return payload;
}

// Bytes -> base64 without any library (Node tests and the app). Used only inside the app process:
// the picture crosses the Wi-Fi as raw JPEG, and base64 is just how JS hands it to native code.
const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
export function bytesToBase64(bytes) {
  let out = '';
  let i = 0;
  for (; i + 2 < bytes.length; i += 3) {
    const n = (bytes[i] << 16) | (bytes[i + 1] << 8) | bytes[i + 2];
    out += B64[n >> 18] + B64[(n >> 12) & 63] + B64[(n >> 6) & 63] + B64[n & 63];
  }
  if (i < bytes.length) {
    const n = (bytes[i] << 16) | ((bytes[i + 1] ?? 0) << 8);
    out += B64[n >> 18] + B64[(n >> 12) & 63] + (i + 1 < bytes.length ? B64[(n >> 6) & 63] : '=') + '=';
  }
  return out;
}

async function responseToBase64(response) {
  // React Native: blob + FileReader.readAsDataURL is the long-supported path. Elsewhere: bytes.
  if (typeof FileReader !== 'undefined' && typeof response.blob === 'function') {
    const blob = await response.blob();
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error('Could not read the picture'));
      reader.readAsDataURL(blob);
    });
    return { base64: String(dataUrl).slice(String(dataUrl).indexOf(',') + 1), bytes: blob.size };
  }
  const bytes = new Uint8Array(await response.arrayBuffer());
  return { base64: bytesToBase64(bytes), bytes: bytes.length };
}

export const MAX_OCR_IMAGE_BYTES = 8 * 1024 * 1024;

// GET the OCR picture: raw image/jpeg, only for the holder of the job's claim token.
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
      throw new ApiError(error.name === 'AbortError' ? 'The picture did not arrive in time' : 'Cannot reach the glasses', 0);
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
    const image = await responseToBase64(response);
    if (image.bytes > MAX_OCR_IMAGE_BYTES) throw new ApiError('The picture is too large', 413);
    return image;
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
export function createClient({ baseUrl, token, fetchImpl = fetch, timeoutMs = 5000, readTimeoutMs = 3000 }) {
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
    ocrImage: (id, claimToken, imageTimeoutMs = 10000) => fetchJpeg({ baseUrl, token, fetchImpl, timeoutMs: imageTimeoutMs },
      `/ocr/jobs/${encodeURIComponent(id)}/image`, claimToken),
    ocrResult: (id, claimToken, body) => request('POST', `/ocr/jobs/${encodeURIComponent(id)}/result`,
      { ...body, claim_token: claimToken }),
    // Reuse the same requestId when retrying, so a lost reply cannot raise a second alert.
    sos: ({ requestId, message, latitude, longitude }) =>
      request('POST', '/sos', { request_id: requestId, message, latitude, longitude }),
  };
}
