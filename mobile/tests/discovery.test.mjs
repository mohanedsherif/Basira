// node --test tests/discovery.test.mjs
// Finding the glasses after an address change: the hash, the proof, the candidate order, and a
// fake network with the real glasses, an impostor and silent addresses.
import assert from 'node:assert/strict';
import { createHash, createHmac, randomBytes } from 'node:crypto';
import test from 'node:test';

import {
  DISCOVERY_CONTEXT,
  candidateUrls,
  discoverGlasses,
  hmacSha256Hex,
  isPrivateIpv4,
  parseIpv4,
  probe,
  randomChallenge,
  sha256,
} from '../src/discovery.js';

const TOKEN = 'glasses-token-for-tests-0123456789';
const hex = (bytes) => Buffer.from(bytes).toString('hex');

// ── Hashing ──

test('sha256 matches Node for empty, block-boundary and long inputs', () => {
  for (const length of [0, 1, 55, 56, 63, 64, 65, 119, 120, 1000, 4096]) {
    const data = randomBytes(length);
    assert.equal(hex(sha256(new Uint8Array(data))), createHash('sha256').update(data).digest('hex'), `length ${length}`);
  }
  assert.equal(hex(sha256(new TextEncoder().encode('abc'))),
    'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
});

test('hmacSha256Hex matches Node, including keys longer than a block and Unicode', () => {
  for (const key of ['k', TOKEN, 'x'.repeat(64), 'y'.repeat(200), 'مفتاح']) {
    for (const message of ['', 'hello', `${DISCOVERY_CONTEXT}${'ab'.repeat(16)}`, 'نص']) {
      assert.equal(hmacSha256Hex(key, message), createHmac('sha256', key).update(message).digest('hex'));
    }
  }
});

test('challenges are 32 hex characters and differ', () => {
  const a = randomChallenge();
  assert.match(a, /^[0-9a-f]{32}$/);
  assert.notEqual(a, randomChallenge());
  assert.match(randomChallenge(null), /^[0-9a-f]{32}$/);          // fallback without crypto
});

// ── Candidates ──

test('only private IPv4 networks are searched', () => {
  assert.equal(isPrivateIpv4(parseIpv4('192.168.1.20')), true);
  assert.equal(isPrivateIpv4(parseIpv4('10.0.0.5')), true);
  assert.equal(isPrivateIpv4(parseIpv4('172.20.10.3')), true);
  assert.equal(isPrivateIpv4(parseIpv4('8.8.8.8')), false);
  assert.equal(isPrivateIpv4(parseIpv4('172.32.0.1')), false);
  assert.equal(parseIpv4('300.1.1.1'), null);
  assert.equal(parseIpv4('glasses.local'), null);
  const urls = candidateUrls({ lastUrl: 'http://8.8.8.8:8765', includeIphoneHotspot: false });
  assert.deepEqual(urls, ['http://8.8.8.8:8765']);
});

test('saved address first, then .local, then the old network nearest first, then the phone network', () => {
  const urls = candidateUrls({ lastUrl: 'http://192.168.100.193:8765', hostname: 'basira',
    phoneIp: '192.168.8.40' });
  assert.equal(urls[0], 'http://192.168.100.193:8765');
  assert.equal(urls[1], 'http://basira.local:8765');
  assert.deepEqual(urls.slice(2, 5), ['http://192.168.100.192:8765', 'http://192.168.100.194:8765',
    'http://192.168.100.191:8765']);
  assert.ok(urls.includes('http://192.168.8.1:8765'));
  assert.ok(!urls.includes('http://192.168.8.40:8765'), 'the phone itself is skipped');
  assert.ok(urls.includes('http://172.20.10.2:8765') && urls.includes('http://172.20.10.14:8765'));
  assert.equal(new Set(urls).size, urls.length, 'no duplicates');
  assert.equal(urls.length, 1 + 1 + 253 + 253 + 13);
});

test('a hostname that is not a plain DNS label is ignored', () => {
  const urls = candidateUrls({ lastUrl: 'http://10.0.0.2:8765', hostname: 'evil.example.com/x', includeIphoneHotspot: false });
  assert.ok(!urls.some((u) => u.includes('evil')));
});

// ── A fake network ──

function network({ glasses = null, impostors = [], token = TOKEN, latencyMs = 1 }) {
  const calls = [];
  const fetchImpl = (url, { signal }) => new Promise((resolve, reject) => {
    calls.push(url);
    const { origin, searchParams } = new URL(url);
    const reply = () => {
      if (origin === glasses) {
        const challenge = searchParams.get('challenge');
        const proof = createHmac('sha256', token).update(`${DISCOVERY_CONTEXT}${challenge}`).digest('hex');
        resolve({ ok: true, json: async () => ({ ok: true, service: 'basira', proof }) });
      } else if (impostors.includes(origin)) {
        resolve({ ok: true, json: async () => ({ ok: true, service: 'basira', proof: 'f'.repeat(64) }) });
      } else {
        // A silent address: no answer until the timeout aborts the request.
        const abort = () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
        if (signal.aborted) abort();
        else signal.addEventListener('abort', abort);
      }
    };
    setTimeout(reply, latencyMs);
  });
  return { fetchImpl, calls };
}

test('probe accepts the glasses and refuses an impostor and a wrong token, never sending the token', async () => {
  const net = network({ glasses: 'http://192.168.1.30:8765', impostors: ['http://192.168.1.31:8765'] });
  assert.equal(await probe('http://192.168.1.30:8765', TOKEN, { fetchImpl: net.fetchImpl }), true);
  assert.equal(await probe('http://192.168.1.31:8765', TOKEN, { fetchImpl: net.fetchImpl }), false);
  assert.equal(await probe('http://192.168.1.30:8765', 'another-token', { fetchImpl: net.fetchImpl }), false);
  assert.equal(await probe('http://192.168.1.32:8765', TOKEN, { fetchImpl: net.fetchImpl, timeoutMs: 20 }), false);
  assert.ok(net.calls.every((url) => !url.includes(TOKEN)));
});

test('the glasses at the saved address are found with one request', async () => {
  const net = network({ glasses: 'http://192.168.1.30:8765' });
  const found = await discoverGlasses({ lastUrl: 'http://192.168.1.30:8765', token: TOKEN, fetchImpl: net.fetchImpl });
  assert.equal(found, 'http://192.168.1.30:8765');
  assert.equal(net.calls.length, 1);
});

test('glasses with a new address on the same network are found, past an impostor', async () => {
  const net = network({ glasses: 'http://192.168.1.77:8765', impostors: ['http://192.168.1.31:8765'] });
  const found = await discoverGlasses({ lastUrl: 'http://192.168.1.30:8765', token: TOKEN, fetchImpl: net.fetchImpl,
    timeoutMs: 15, concurrency: 64, includeIphoneHotspot: false });
  assert.equal(found, 'http://192.168.1.77:8765');
  assert.ok(net.calls.every((url) => !url.includes(TOKEN)));
});

test('glasses on the phone hotspot are found from another network', async () => {
  const net = network({ glasses: 'http://172.20.10.4:8765' });
  const found = await discoverGlasses({ lastUrl: 'http://192.168.100.193:8765', token: TOKEN,
    fetchImpl: net.fetchImpl, timeoutMs: 10, concurrency: 128 });
  assert.equal(found, 'http://172.20.10.4:8765');
});

test('glasses on the phone\'s current network are found', async () => {
  const net = network({ glasses: 'http://10.42.0.9:8765' });
  const found = await discoverGlasses({ lastUrl: 'http://192.168.100.193:8765', phoneIp: '10.42.0.1', token: TOKEN,
    fetchImpl: net.fetchImpl, timeoutMs: 10, concurrency: 128, includeIphoneHotspot: false });
  assert.equal(found, 'http://10.42.0.9:8765');
});

test('nothing found gives null; a cancelled search stops early', async () => {
  const net = network({});
  assert.equal(await discoverGlasses({ lastUrl: 'http://192.168.1.30:8765', token: TOKEN, fetchImpl: net.fetchImpl,
    timeoutMs: 5, concurrency: 128, includeIphoneHotspot: false }), null);
  const cancel = new AbortController();
  const slow = network({});
  const search = discoverGlasses({ lastUrl: 'http://192.168.1.30:8765', token: TOKEN, fetchImpl: slow.fetchImpl,
    timeoutMs: 5000, concurrency: 8, signal: cancel.signal, includeIphoneHotspot: false });
  setTimeout(() => cancel.abort(), 20);
  const started = Date.now();
  assert.equal(await search, null);
  assert.ok(Date.now() - started < 1000);
  assert.ok(slow.calls.length < 30);
  assert.equal(await discoverGlasses({ lastUrl: 'http://192.168.1.30:8765', token: '' }), null);
});
