// OCR providers the phone can use. Plain JS (no React Native imports) so it is tested under Node.
//
// A provider is { id, offline, languages, available, handwriting, recognize(base64Jpeg, languages) }
// where recognize resolves to { lines: [{ text, language?, confidence? }] }.
//
// Only providers that can really run are ever returned: no native module (Expo Go, web) means no
// on-device provider, and an unconfigured cloud service means no cloud provider. Nothing here
// returns a made-up result.

// The native module (mobile/modules/basira-ocr): ML Kit Latin on Android, Apple Vision on iOS.
// `nativeModule` is what requireOptionalNativeModule('BasiraOcr') returned (null when absent).
export function nativeProvider(nativeModule) {
  if (!nativeModule || typeof nativeModule.recognizeAsync !== 'function') return null;
  let caps;
  try {
    caps = nativeModule.capabilities();
  } catch {
    return null;
  }
  if (!caps || typeof caps.engine !== 'string') return null;
  const languages = Array.isArray(caps.languages) ? caps.languages.filter((l) => /^[a-z]{2,3}$/.test(l)) : [];
  return {
    id: caps.engine,
    offline: true,
    languages,
    available: languages.length > 0,
    handwriting: Boolean(caps.handwriting),
    recognize: (base64, wanted) => nativeModule.recognizeAsync(base64, wanted ?? []),
  };
}

export class ProviderError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

// A cloud OCR service run by the project owner (for example a small server that calls Google
// Cloud Vision DOCUMENT_TEXT_DETECTION with its own service account). The phone never holds a
// Google credential: it holds only this service's address and a revocable per-user token.
// HTTPS only. Used only when the user consented in the app AND the glasses allow cloud.
//
//   POST <endpoint>/v1/ocr   Authorization: Bearer <token>
//        {"image_base64": "...", "languages": ["ar", "en"]}
//   200  {"lines": [{"text": "...", "language": "ar", "confidence": 0.93 | null}]}
export function cloudProvider({ endpoint, token, fetchImpl = fetch, timeoutMs = 15000 }) {
  const url = String(endpoint ?? '').trim().replace(/\/+$/, '');
  if (!/^https:\/\/[^\s/]+/i.test(url) || !token) return null;
  return {
    id: 'cloud_proxy',
    offline: false,
    languages: ['en', 'ar'],
    available: true,
    handwriting: true,
    recognize: async (base64, languages) => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      let response;
      try {
        response = await fetchImpl(`${url}/v1/ocr`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
          body: JSON.stringify({ image_base64: base64, languages: languages ?? [] }),
          signal: controller.signal,
        });
      } catch (error) {
        throw new ProviderError(error.name === 'AbortError' ? 'timeout' : 'network',
          'The cloud reading service could not be reached');
      } finally {
        clearTimeout(timer);
      }
      if (response.status === 401 || response.status === 403) {
        throw new ProviderError('provider_unavailable', 'The cloud reading service refused this phone');
      }
      if (!response.ok) throw new ProviderError('provider_error', `The cloud reading service failed (${response.status})`);
      let body;
      try {
        body = await response.json();
      } catch {
        throw new ProviderError('malformed_response', 'The cloud reading service sent an unreadable answer');
      }
      if (!body || !Array.isArray(body.lines)) {
        throw new ProviderError('malformed_response', 'The cloud reading service sent an unreadable answer');
      }
      return { lines: body.lines };
    },
  };
}

// Capabilities as the glasses see them (POST /ocr/worker/poll "providers").
export function describeProviders(providers, unavailableUntil = {}, now = Date.now()) {
  return providers.map((p) => ({
    id: p.id,
    languages: p.languages,
    offline: p.offline,
    available: p.available && !(unavailableUntil[p.id] > now),
  }));
}
