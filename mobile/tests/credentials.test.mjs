// node --test tests/credentials.test.mjs
// Where the address and token are kept: SecureStore on Android/iOS, memory only on web.
import assert from 'node:assert/strict';
import test from 'node:test';

import { createClient, pairWithCode } from '../src/api.js';
import { ADDRESS_KEY, HOSTNAME_KEY, StorageError, TOKEN_KEY, createCredentialStore } from '../src/credentials.js';
import { startPolling } from '../src/poller.js';

const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// A stand-in for expo-secure-store on a phone: same function names, values in a Map that
// outlives any one credential store (like the Keystore outlives an app restart).
function fakeSecureStore() {
  const values = new Map();
  const calls = [];
  return {
    values,
    calls,
    getItemAsync: async (key) => { calls.push(['get', key]); return values.has(key) ? values.get(key) : null; },
    setItemAsync: async (key, value) => { calls.push(['set', key]); values.set(key, value); },
    deleteItemAsync: async (key) => { calls.push(['delete', key]); values.delete(key); },
  };
}

// What expo-secure-store 57 really is in a browser: its native module is `{}`, so each call
// throws this TypeError. Web must never reach it.
function browserSecureStore() {
  const fail = async () => { throw new TypeError('ExpoSecureStore.default.setValueWithKeyAsync is not a function'); };
  return { getItemAsync: fail, setItemAsync: fail, deleteItemAsync: fail };
}

// ── Web ──

test('web keeps the connection in memory and never calls SecureStore', async () => {
  const store = createCredentialStore({ platform: 'web', secureStore: browserSecureStore() });
  assert.equal(store.persistent, false);
  assert.deepEqual(await store.load(), { address: null, token: null });
  await store.save({ address: '192.168.100.252', token: 'tok-web' });
  assert.deepEqual(await store.load(), { address: '192.168.100.252', token: 'tok-web' });
});

test('web does not write the token to localStorage, sessionStorage or cookies', async () => {
  const touched = [];
  const spy = (name) => new Proxy({}, { get: (_, prop) => { touched.push(`${name}.${String(prop)}`); return () => null; } });
  const saved = { localStorage: globalThis.localStorage, sessionStorage: globalThis.sessionStorage, document: globalThis.document };
  globalThis.localStorage = spy('localStorage');
  globalThis.sessionStorage = spy('sessionStorage');
  globalThis.document = spy('document');
  try {
    const store = createCredentialStore({ platform: 'web', secureStore: browserSecureStore() });
    await store.save({ address: 'pi', token: 'tok-web' });
    await store.load();
    await store.clear();
  } finally {
    Object.assign(globalThis, saved);
  }
  assert.deepEqual(touched, []);
});

test('reloading the web page forgets the connection', async () => {
  const first = createCredentialStore({ platform: 'web', secureStore: browserSecureStore() });
  await first.save({ address: 'pi', token: 'tok-web' });
  const afterReload = createCredentialStore({ platform: 'web', secureStore: browserSecureStore() });
  assert.deepEqual(await afterReload.load(), { address: null, token: null });
});

test('web pairing: code -> token -> kept in memory -> authenticated status', async () => {
  const seen = [];
  const fetchImpl = async (url, options) => {
    seen.push({ path: new URL(url).pathname, auth: options.headers.Authorization });
    if (url.endsWith('/pair')) return reply(200, { token: 'tok-from-pi' });
    return reply(200, { camera: { connected: true } });
  };
  const store = createCredentialStore({ platform: 'web', secureStore: browserSecureStore() });
  const connection = await pairWithCode({ address: '192.168.100.252', code: '123456', fetchImpl });
  await createClient({ ...connection, fetchImpl }).status();
  await store.save({ address: '192.168.100.252', token: connection.token });

  const loaded = await store.load();
  await createClient({ baseUrl: 'http://192.168.100.252:8765', token: loaded.token, fetchImpl }).status();
  assert.deepEqual(seen, [
    { path: '/pair', auth: undefined },
    { path: '/status', auth: 'Bearer tok-from-pi' },
    { path: '/status', auth: 'Bearer tok-from-pi' },
  ]);
});

test('web removes the token', async () => {
  const store = createCredentialStore({ platform: 'web', secureStore: browserSecureStore() });
  await store.save({ address: 'pi', token: 'tok-web' });
  await store.clear();
  assert.deepEqual(await store.load(), { address: null, token: null });
});

// ── Android / iOS ──

for (const platform of ['android', 'ios']) {
  test(`${platform} uses SecureStore with the same keys as before`, async () => {
    const secure = fakeSecureStore();
    const store = createCredentialStore({ platform, secureStore: secure });
    assert.equal(store.persistent, true);
    await store.save({ address: '192.168.100.252', token: 'tok-native' });
    assert.equal(secure.values.get(ADDRESS_KEY), '192.168.100.252');
    assert.equal(secure.values.get(TOKEN_KEY), 'tok-native');
    assert.deepEqual([ADDRESS_KEY, TOKEN_KEY], ['basira.address', 'basira.token']);
    assert.deepEqual(await store.load(), { address: '192.168.100.252', token: 'tok-native' });
  });
}

test('android: the saved connection survives an app restart', async () => {
  const secure = fakeSecureStore();
  await createCredentialStore({ platform: 'android', secureStore: secure }).save({ address: 'pi', token: 'tok' });
  const restarted = createCredentialStore({ platform: 'android', secureStore: secure });
  assert.deepEqual(await restarted.load(), { address: 'pi', token: 'tok' });
});

test('android removes the token from SecureStore', async () => {
  const secure = fakeSecureStore();
  const store = createCredentialStore({ platform: 'android', secureStore: secure });
  await store.save({ address: 'pi', token: 'tok' });
  await store.clear();
  assert.equal(secure.values.size, 0);
  assert.deepEqual(secure.calls.filter(([op]) => op === 'delete').map(([, key]) => key).sort(), [ADDRESS_KEY, HOSTNAME_KEY, TOKEN_KEY].sort());
});

// ── Failures ──

test('a storage failure is a StorageError with a fixed message, never the token', async () => {
  const leaky = {
    getItemAsync: async () => { throw new Error('keystore broken, value=tok-secret'); },
    setItemAsync: async () => { throw new Error('keystore broken, value=tok-secret'); },
    deleteItemAsync: async () => { throw new Error('keystore broken, value=tok-secret'); },
  };
  const store = createCredentialStore({ platform: 'android', secureStore: leaky });
  for (const action of [() => store.load(), () => store.save({ address: 'pi', token: 'tok-secret' }), () => store.clear()]) {
    const error = await action().catch((e) => e);
    assert.ok(error instanceof StorageError);
    assert.doesNotMatch(error.message, /tok-secret|keystore/);
    assert.equal(error.status, undefined, 'not an ApiError, so it is never shown as a network problem');
  }
});

test('the exact Expo Web error is contained if SecureStore is ever reached', async () => {
  const store = createCredentialStore({ platform: 'android', secureStore: browserSecureStore() });
  await assert.rejects(store.save({ address: 'pi', token: 't' }), (e) => e instanceof StorageError && /Could not save/.test(e.message));
});

// ── Reconnection with a stored token ──

test('after the glasses drop out, polling reconnects with the stored token', async () => {
  const store = createCredentialStore({ platform: 'web', secureStore: browserSecureStore() });
  await store.save({ address: 'pi', token: 'tok-kept' });
  const { token } = await store.load();
  let up = true;
  const auths = [];
  const fetchImpl = async (url, options) => {
    auths.push(options.headers.Authorization);
    if (!up) throw new TypeError('Network request failed');
    return reply(200, {});
  };
  const client = createClient({ baseUrl: 'http://pi:8765', token, fetchImpl });
  const events = [];
  const poller = startPolling({
    tick: () => client.status(),
    onSuccess: () => events.push('online'),
    onFailure: () => events.push('offline'),
    intervalMs: 5,
    offlineRetryMs: 5,
  });
  await sleep(30);
  up = false;
  await sleep(30);
  up = true;
  await sleep(30);
  poller.stop();
  assert.ok(events.indexOf('offline') > 0 && events.lastIndexOf('online') > events.indexOf('offline'));
  assert.ok(auths.every((auth) => auth === 'Bearer tok-kept'));
  assert.deepEqual(await store.load(), { address: 'pi', token: 'tok-kept' }, 'a network failure does not clear it');
});
