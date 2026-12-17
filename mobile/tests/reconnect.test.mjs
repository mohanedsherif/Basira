// node --test tests/reconnect.test.mjs
// When the app searches for the glasses at a new address, and what it does with the result.
import assert from 'node:assert/strict';
import test from 'node:test';

import { createReconnector } from '../src/reconnect.js';

const offline = { status: 0, message: 'Cannot reach the glasses' };
const current = { baseUrl: 'http://192.168.1.30:8765', token: 'tok-0123456789abcdef', hostname: 'basira' };

function setup(result = 'http://192.168.1.77:8765', overrides = {}) {
  const log = { searching: [], found: [], discover: [] };
  let clock = 0;
  const reconnector = createReconnector({
    discover: async (args) => { log.discover.push(args); return typeof result === 'function' ? result(args) : result; },
    getPhoneIp: async () => '192.168.1.50',
    onSearching: (v) => log.searching.push(v),
    onFound: (url) => log.found.push(url),
    now: () => clock,
    ...overrides,
  });
  return { reconnector, log, advance: (ms) => { clock += ms; } };
}

test('no search for the first failures: a restart at the same address is the poller\'s job', () => {
  const { reconnector, log } = setup();
  assert.equal(reconnector.failure(1, offline, current), null);
  assert.equal(reconnector.failure(2, offline, current), null);
  assert.equal(log.discover.length, 0);
});

test('after three failures it searches once with the saved address, hostname and phone IP', async () => {
  const { reconnector, log } = setup();
  await reconnector.failure(3, offline, current);
  assert.equal(log.discover.length, 1);
  const args = log.discover[0];
  assert.equal(args.lastUrl, current.baseUrl);
  assert.equal(args.hostname, 'basira');
  assert.equal(args.phoneIp, '192.168.1.50');
  assert.deepEqual(log.searching, [true, false]);
  assert.deepEqual(log.found, ['http://192.168.1.77:8765']);
});

test('the same address found again is not reported as a move', async () => {
  const { reconnector, log } = setup(current.baseUrl);
  await reconnector.failure(3, offline, current);
  assert.deepEqual(log.found, []);
});

test('a refused token or a cancelled request never starts a search', () => {
  const { reconnector, log } = setup();
  assert.equal(reconnector.failure(5, { status: 401 }, current), null);
  assert.equal(reconnector.failure(5, { status: 0, cancelled: true }, current), null);
  assert.equal(reconnector.failure(5, offline, { ...current, token: '' }), null);
  assert.equal(log.discover.length, 0);
});

test('one search at a time, then at most one every 20 s', async () => {
  let release;
  const { reconnector, log, advance } = setup(() => new Promise((r) => { release = r; }));
  const first = reconnector.failure(3, offline, current);
  assert.ok(first);
  assert.equal(reconnector.failure(4, offline, current), null);   // already searching
  await new Promise((r) => setImmediate(r));
  release(null);
  await first;
  advance(5000);
  assert.equal(reconnector.failure(5, offline, current), null);    // too soon
  advance(15000);
  const second = reconnector.failure(6, offline, current);
  assert.ok(second);
  await new Promise((r) => setImmediate(r));
  release(null);
  await second;
  assert.equal(log.discover.length, 2);
});

test('the glasses answering again cancels the search and allows an immediate one next time', async () => {
  let signal;
  const { reconnector, log } = setup((args) => new Promise((resolve) => {
    signal = args.signal;
    args.signal.addEventListener('abort', () => resolve(null));
  }));
  const pending = reconnector.failure(3, offline, current);
  await new Promise((r) => setImmediate(r));
  reconnector.success();
  await pending;
  assert.equal(signal.aborted, true);
  assert.equal(reconnector.searching, false);
  assert.deepEqual(log.found, []);
  assert.ok(reconnector.failure(3, offline, current));
});

test('a phone IP that cannot be read still searches', async () => {
  const { reconnector, log } = setup('http://172.20.10.3:8765', { getPhoneIp: async () => { throw new Error('no wifi'); } });
  await reconnector.failure(3, offline, current);
  assert.equal(log.discover[0].phoneIp, null);
  assert.deepEqual(log.found, ['http://172.20.10.3:8765']);
});

test('after stop nothing is reported', async () => {
  let release;
  const { reconnector, log } = setup(() => new Promise((r) => { release = r; }));
  const pending = reconnector.failure(3, offline, current);
  await new Promise((r) => setImmediate(r));
  reconnector.stop();
  release('http://192.168.1.99:8765');
  await pending;
  assert.deepEqual(log.found, []);
  assert.equal(reconnector.failure(9, offline, current), null);
});
