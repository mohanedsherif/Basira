// Finding the glasses again after their address changed (a Pi restart got a new DHCP lease, or the
// phone and the glasses moved to another network, such as the phone's hotspot). Plain JS, no React
// Native imports, so it is tested under Node.
//
// The phone never sends its API token to a device it has not verified. It asks each candidate
// GET /health?challenge=<32 hex>, and only glasses that hold the same token can answer with
//   proof = HMAC-SHA256(key = token, "basira-discovery-v1:" + challenge)
// (src/basira/api/server.py). The proof does not reveal the token, and a fresh challenge is used
// for every search, so an old answer cannot be replayed.
//
// Candidates, in order: the saved address; <hostname>.local (the name the glasses reported in
// /status; resolved by phones whose system supports mDNS); every address of the saved address's
// /24 network, nearest first; the phone's own /24 network; and the iPhone hotspot's fixed range.

export const DISCOVERY_CONTEXT = 'basira-discovery-v1:';
export const DEFAULT_PORT = 8765;
export const IPHONE_HOTSPOT = '172.20.10';

// ── SHA-256 and HMAC (FIPS 180-4, RFC 2104). Hermes has no WebCrypto; this is small and tested
// against Node's crypto in tests/discovery.test.mjs. ──

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

const utf8 = (text) => new TextEncoder().encode(text);

export function sha256(bytes) {
  const length = bytes.length;
  const padded = new Uint8Array(((length + 9 + 63) >> 6) << 6);
  padded.set(bytes);
  padded[length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(padded.length - 8, Math.floor(length / 0x20000000), false);
  view.setUint32(padded.length - 4, (length << 3) >>> 0, false);
  const h = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
  const w = new Uint32Array(64);
  const rotr = (x, n) => (x >>> n) | (x << (32 - n));
  for (let offset = 0; offset < padded.length; offset += 64) {
    for (let i = 0; i < 16; i += 1) w[i] = view.getUint32(offset + i * 4, false);
    for (let i = 16; i < 64; i += 1) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i += 1) {
      const t1 = (hh + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
      const t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
  }
  const out = new Uint8Array(32);
  const outView = new DataView(out.buffer);
  for (let i = 0; i < 8; i += 1) outView.setUint32(i * 4, h[i], false);
  return out;
}

const hex = (bytes) => Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');

export function hmacSha256Hex(key, message) {
  let k = utf8(key);
  if (k.length > 64) k = sha256(k);
  const block = new Uint8Array(64);
  block.set(k);
  const inner = new Uint8Array(64);
  const outer = new Uint8Array(64);
  for (let i = 0; i < 64; i += 1) {
    inner[i] = block[i] ^ 0x36;
    outer[i] = block[i] ^ 0x5c;
  }
  const msg = utf8(message);
  const innerInput = new Uint8Array(64 + msg.length);
  innerInput.set(inner);
  innerInput.set(msg, 64);
  const innerHash = sha256(innerInput);
  const outerInput = new Uint8Array(64 + 32);
  outerInput.set(outer);
  outerInput.set(innerHash, 64);
  return hex(sha256(outerInput));
}

// Constant time for equal lengths: how much of a proof matched is not revealed by the timing.
function sameHex(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export function randomChallenge(getRandomValues = globalThis.crypto?.getRandomValues?.bind(globalThis.crypto)) {
  const bytes = new Uint8Array(16);
  if (getRandomValues) getRandomValues(bytes);
  else for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  return hex(bytes);
}

// ── Candidate addresses ──

const IPV4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;

export function parseIpv4(text) {
  const m = IPV4.exec(String(text ?? '').trim());
  if (!m) return null;
  const parts = m.slice(1).map(Number);
  return parts.every((p) => p <= 255) ? parts : null;
}

// Only home, hotspot and other private networks are searched, never a public range.
export function isPrivateIpv4(parts) {
  if (!parts) return false;
  const [a, b] = parts;
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

export function splitBaseUrl(baseUrl) {
  const m = /^(https?):\/\/([^/:]+)(?::(\d+))?/i.exec(String(baseUrl ?? '').trim());
  if (!m) return null;
  return { scheme: m[1].toLowerCase(), host: m[2], port: m[3] ? Number(m[3]) : DEFAULT_PORT };
}

function subnetSweep(parts, scheme, port, skip) {
  if (!isPrivateIpv4(parts)) return [];
  const [a, b, c, d] = parts;
  // Nearest first: DHCP servers tend to hand out the next free address near the old one.
  const hosts = [];
  for (let i = 1; i <= 254; i += 1) hosts.push(i);
  hosts.sort((x, y) => Math.abs(x - d) - Math.abs(y - d) || x - y);
  return hosts.map((h) => `${scheme}://${a}.${b}.${c}.${h}:${port}`).filter((url) => !skip.has(url));
}

export function candidateUrls({ lastUrl, hostname = null, phoneIp = null, includeIphoneHotspot = true }) {
  const last = splitBaseUrl(lastUrl);
  const scheme = last?.scheme ?? 'http';
  const port = last?.port ?? DEFAULT_PORT;
  const out = [];
  const seen = new Set();
  const add = (url) => {
    if (url && !seen.has(url)) {
      seen.add(url);
      out.push(url);
    }
  };
  if (last) add(`${last.scheme}://${last.host}:${last.port}`);
  const name = String(hostname ?? '').trim().toLowerCase();
  if (/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(name)) add(`${scheme}://${name}.local:${port}`);
  const lastIp = parseIpv4(last?.host);
  for (const url of subnetSweep(lastIp, scheme, port, seen)) add(url);
  const phone = parseIpv4(phoneIp);
  if (phone) {
    // The phone's own address is never the glasses.
    seen.add(`${scheme}://${phone.join('.')}:${port}`);
    for (const url of subnetSweep(phone, scheme, port, seen)) add(url);
  }
  if (includeIphoneHotspot) {
    for (let h = 2; h <= 14; h += 1) add(`${scheme}://${IPHONE_HOTSPOT}.${h}:${port}`);
  }
  return out;
}

// ── Probing ──

// Resolves true only for glasses that prove they hold `token`. Never sends the token itself.
export async function probe(baseUrl, token, { fetchImpl = fetch, timeoutMs = 1200, signal, challenge = randomChallenge() } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const cancel = () => controller.abort();
  signal?.addEventListener?.('abort', cancel);
  try {
    const response = await fetchImpl(`${baseUrl}/health?challenge=${challenge}`, { method: 'GET', signal: controller.signal });
    if (!response.ok) return false;
    const body = await response.json();
    return body?.service === 'basira'
      && sameHex(String(body.proof ?? '').toLowerCase(), hmacSha256Hex(token, `${DISCOVERY_CONTEXT}${challenge}`));
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener?.('abort', cancel);
  }
}

// Tries the candidates, `concurrency` at a time, and stops at the first verified one: its base URL,
// or null. The saved address and the .local name are tried on their own first, so the common case
// (same address, glasses just restarting) costs one request.
export async function discoverGlasses({ lastUrl, hostname = null, phoneIp = null, token, fetchImpl = fetch,
  timeoutMs = 1200, concurrency = 32, signal, includeIphoneHotspot = true, onProgress }) {
  if (!token) return null;
  const urls = candidateUrls({ lastUrl, hostname, phoneIp, includeIphoneHotspot });
  const challenge = randomChallenge();
  const stop = new AbortController();
  const abortAll = () => stop.abort();
  if (signal?.aborted) return null;
  signal?.addEventListener?.('abort', abortAll);
  const priority = urls.filter((u) => u.endsWith(`.local:${splitBaseUrl(u)?.port}`) || u === urls[0]);
  const rest = urls.filter((u) => !priority.includes(u));
  let found = null;
  let tried = 0;
  const attempt = async (url) => {
    if (found || stop.signal.aborted) return;
    const ok = await probe(url, token, { fetchImpl, timeoutMs, signal: stop.signal, challenge });
    tried += 1;
    onProgress?.({ tried, total: urls.length });
    if (ok && !found) {
      found = url;
      stop.abort();
    }
  };
  try {
    await Promise.all(priority.map(attempt));
    let next = 0;
    const lane = async () => {
      while (!found && !stop.signal.aborted && next < rest.length) {
        const url = rest[next];
        next += 1;
        await attempt(url);
      }
    };
    await Promise.all(Array.from({ length: Math.max(1, concurrency) }, lane));
  } finally {
    signal?.removeEventListener?.('abort', abortAll);
  }
  return found;
}
