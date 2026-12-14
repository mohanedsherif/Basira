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
  try {
    response = await fetchImpl(`${url}/api/v1/ocr`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': contentType },
      body,
      signal: controller.signal,
    });
  } catch (error) {
    // No answer at all: the phone has no internet, or the service cannot be reached from it.
    throw error?.name === 'AbortError'
      ? new CloudError('backend_timeout', 'The reading service took too long.')
      : new CloudError('no_internet', 'The phone cannot reach the reading service. Check its internet connection.');
  } finally {
    clearTimeout(timer);
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) throw failureFor(response.status, payload?.error?.code);
  return { result: validateCloudResult(payload), cloudMs: now() - started };
}
