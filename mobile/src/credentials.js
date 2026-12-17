// Where the app keeps the glasses' address and API token. Plain JS (no React Native imports) so
// it is tested under Node; App.js passes in Platform.OS and expo-secure-store.
//
// Android and iOS: expo-secure-store (Android Keystore / iOS Keychain), exactly as before.
// Web (development only): memory only. expo-secure-store has no web implementation (its web
// module is empty, so every call throws "...setValueWithKeyAsync is not a function"), and the
// token is not written to localStorage, sessionStorage or cookies. Reloading the page forgets
// the connection, so the browser must be paired again.

export const ADDRESS_KEY = 'basira.address';
export const TOKEN_KEY = 'basira.token';
// The glasses' hostname from /status (not secret): <hostname>.local is a second way to find them.
export const HOSTNAME_KEY = 'basira.hostname';

export class StorageError extends Error {}

function memoryBackend() {
  const values = new Map();
  return {
    get: async (key) => (values.has(key) ? values.get(key) : null),
    set: async (key, value) => { values.set(key, value); },
    remove: async (key) => { values.delete(key); },
  };
}

function secureStoreBackend(secureStore) {
  return {
    get: (key) => secureStore.getItemAsync(key),
    set: (key, value) => secureStore.setItemAsync(key, value),
    remove: (key) => secureStore.deleteItemAsync(key),
  };
}

export function createCredentialStore({ platform, secureStore }) {
  const persistent = platform !== 'web';
  const backend = persistent ? secureStoreBackend(secureStore) : memoryBackend();

  // Storage errors are reported as StorageError with a fixed message: the underlying error is
  // never shown or logged, so nothing about the stored values can leak through it.
  async function guarded(action, message) {
    try {
      return await action();
    } catch {
      throw new StorageError(message);
    }
  }

  return {
    // True when the connection survives an app restart (false on web: memory only).
    persistent,
    // { address, token }, each null when not stored.
    load: () => guarded(async () => {
      const [address, token] = await Promise.all([backend.get(ADDRESS_KEY), backend.get(TOKEN_KEY)]);
      return { address: address ?? null, token: token ?? null };
    }, 'Could not read the saved connection.'),
    save: ({ address, token }) => guarded(async () => {
      await backend.set(ADDRESS_KEY, address);
      await backend.set(TOKEN_KEY, token);
    }, 'Could not save the connection on this device.'),
    clear: () => guarded(async () => {
      await Promise.all([backend.remove(ADDRESS_KEY), backend.remove(TOKEN_KEY), backend.remove(HOSTNAME_KEY)]);
    }, 'Could not remove the saved connection.'),
    // After the glasses were found at a new address: keep the token, replace the address.
    saveAddress: (address) => guarded(() => backend.set(ADDRESS_KEY, address), 'Could not save the new address.'),
    loadHostname: () => guarded(async () => (await backend.get(HOSTNAME_KEY)) ?? null, 'Could not read the saved name.'),
    saveHostname: (hostname) => guarded(() => backend.set(HOSTNAME_KEY, hostname), 'Could not save the glasses name.'),
  };
}
