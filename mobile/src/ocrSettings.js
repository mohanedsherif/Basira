// Text-reading preferences, kept on the phone. Plain JS (no React Native imports) so it is tested
// under Node; App.js passes in Platform.OS and expo-secure-store, as for src/credentials.js.
//
// The cloud token is a secret and lives in its own secure-store entry; the other preferences are
// not secret but use the same store so nothing new has to be installed. On web: memory only.
// Cloud consent is never stored as "on" without an explicit user action: a value that cannot be
// read falls back to the defaults (cloud off, offline only).

import { DEFAULT_OCR_SETTINGS } from './ocr.js';

export const OCR_SETTINGS_KEY = 'basira.ocr.settings';
export const OCR_CLOUD_TOKEN_KEY = 'basira.ocr.cloudToken';

const MODES = ['offline', 'auto'];
const LANGUAGES = ['auto', 'en', 'ar'];

export function sanitiseOcrSettings(value) {
  const v = value && typeof value === 'object' ? value : {};
  const endpoint = typeof v.cloudEndpoint === 'string' && /^https:\/\/[^\s]+$/i.test(v.cloudEndpoint.trim())
    ? v.cloudEndpoint.trim().slice(0, 300) : '';
  const mode = MODES.includes(v.mode) ? v.mode : DEFAULT_OCR_SETTINGS.mode;
  return {
    workerEnabled: typeof v.workerEnabled === 'boolean' ? v.workerEnabled : DEFAULT_OCR_SETTINGS.workerEnabled,
    mode,
    // Consent only counts together with a cloud-capable mode and a configured service.
    cloudConsent: v.cloudConsent === true && mode === 'auto' && Boolean(endpoint),
    preferredLanguage: LANGUAGES.includes(v.preferredLanguage) ? v.preferredLanguage : DEFAULT_OCR_SETTINGS.preferredLanguage,
    cloudEndpoint: endpoint,
  };
}

export function createOcrSettingsStore({ platform, secureStore }) {
  const memory = new Map();
  const backend = platform === 'web' || !secureStore
    ? { get: async (k) => memory.get(k) ?? null, set: async (k, v) => { memory.set(k, v); }, remove: async (k) => { memory.delete(k); } }
    : { get: (k) => secureStore.getItemAsync(k), set: (k, v) => secureStore.setItemAsync(k, v), remove: (k) => secureStore.deleteItemAsync(k) };

  return {
    async load() {
      let settings = { ...DEFAULT_OCR_SETTINGS };
      let cloudToken = '';
      try {
        const raw = await backend.get(OCR_SETTINGS_KEY);
        if (raw) settings = sanitiseOcrSettings(JSON.parse(raw));
        cloudToken = (await backend.get(OCR_CLOUD_TOKEN_KEY)) ?? '';
      } catch {
        // Unreadable: defaults (cloud off). The error is not shown: it could echo stored values.
      }
      return { settings, cloudToken };
    },
    async save(settings) {
      await backend.set(OCR_SETTINGS_KEY, JSON.stringify(sanitiseOcrSettings(settings)));
    },
    async saveCloudToken(token) {
      if (token) await backend.set(OCR_CLOUD_TOKEN_KEY, String(token).slice(0, 512));
      else await backend.remove(OCR_CLOUD_TOKEN_KEY);
    },
  };
}
