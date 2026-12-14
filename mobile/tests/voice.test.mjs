// node --test tests/voice.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';

import { ApiError, createClient } from '../src/api.js';
import {
  isActive,
  microphoneLine,
  runVoiceQuestion,
  startErrorMessage,
  voiceButton,
  voiceErrorMessage,
} from '../src/voice.js';

const session = (state, extra = {}) => ({ id: 's1', state, record_seconds: 7, ...extra });

test('button label follows the state the glasses report', () => {
  assert.deepEqual(voiceButton({ session: null }), { label: 'Start Recording', disabled: false, active: false });
  assert.equal(voiceButton({ session: null, starting: true }).label, 'Listening...');
  assert.equal(voiceButton({ session: session('recording') }).label, 'Listening...');
  assert.equal(voiceButton({ session: session('transcribing') }).label, 'Understanding your voice...');
  assert.equal(voiceButton({ session: session('processing') }).label, 'BASIRA is analyzing...');
  for (const end of ['done', 'failed', 'cancelled']) {
    assert.deepEqual(voiceButton({ session: session(end) }), { label: 'Start Recording', disabled: false, active: false });
  }
});

test('button cannot start a second question or start while offline or unavailable', () => {
  assert.equal(voiceButton({ session: session('recording') }).disabled, true);
  assert.equal(voiceButton({ session: null, starting: true }).disabled, true);
  assert.equal(voiceButton({ session: null, online: false }).disabled, true);
  assert.equal(voiceButton({ session: null, available: false }).disabled, true);
});

test('microphone line says when the glasses are recording', () => {
  assert.match(microphoneLine(session('recording')), /recording on the glasses \(about 7 seconds\)/);
  assert.equal(microphoneLine(session('processing')), 'Microphone off.');
  assert.equal(microphoneLine(null), 'Microphone off.');
  assert.match(microphoneLine(null, true), /start the microphone/);
  assert.match(microphoneLine(session('recording'), true), /recording on the glasses/);
  assert.equal(isActive(session('starting')), true);
  assert.equal(isActive(session('done')), false);
});

test('errors are explained in plain language', () => {
  assert.match(voiceErrorMessage(session('failed', { error_code: 'mic_disconnected' })), /headset microphone is not connected/);
  assert.match(voiceErrorMessage(session('failed', { error_code: 'no_speech' })), /No speech/);
  assert.equal(voiceErrorMessage(session('failed', { error_code: 'odd', error: 'Raw reason.' })), 'Raw reason.');
  assert.equal(voiceErrorMessage(session('done')), '');
  assert.match(startErrorMessage(new ApiError('not found', 404)), /too old/);
  assert.equal(startErrorMessage(new ApiError('voice assistant unavailable: model missing', 503)),
    'Voice questions are not available: model missing');
});

// Timers run immediately, so a whole question plays out without waiting.
const instant = { pollMs: 0, setTimer: (fn) => setImmediate(fn), clearTimer: (t) => t && clearImmediate(t) };

function fakeClient(script) {
  const calls = [];
  return {
    calls,
    voiceStart: async () => { calls.push('start'); return script.start(); },
    voiceStatus: async () => { calls.push('status'); return script.status(); },
  };
}

function until(predicate) {
  return new Promise((resolve) => {
    const check = () => (predicate() ? resolve() : setImmediate(check));
    check();
  });
}

test('follows one question from start to answer, then stops polling', async () => {
  const states = ['recording', 'transcribing', 'processing', 'done'];
  const client = fakeClient({
    start: () => ({ started: true, session: session('starting') }),
    status: () => ({ session: session(states.shift() ?? 'done', { response: 'I can see: chair' }) }),
  });
  const seen = [];
  runVoiceQuestion({ client, onSession: (s) => seen.push(s.state), onLost: assert.fail, ...instant });
  await until(() => seen.at(-1) === 'done');
  const polls = client.calls.length;
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(seen, ['starting', 'recording', 'transcribing', 'processing', 'done']);
  assert.equal(client.calls.length, polls, 'no polling after the question ended');
});

test('a question already running (409) is joined, not duplicated', async () => {
  const client = fakeClient({
    start: () => { throw new ApiError('a voice question is already in progress', 409); },
    status: () => ({ session: session('done') }),
  });
  const seen = [];
  const run = runVoiceQuestion({ client, onSession: (s) => seen.push(s.state), onLost: assert.fail, ...instant });
  await run.started;
  assert.deepEqual(seen, ['done']);
  assert.deepEqual(client.calls, ['start', 'status']);
});

test('a restart of the glasses mid-question is reported', async () => {
  const client = fakeClient({
    start: () => ({ session: session('recording') }),
    status: () => ({ session: null }),               // the new process has no session
  });
  let lost = '';
  runVoiceQuestion({ client, onSession: () => {}, onLost: (m) => { lost = m; }, ...instant });
  await until(() => lost);
  assert.match(lost, /restarted/);
});

test('losing the connection mid-question is reported after several failed polls', async () => {
  let fails = 0;
  const client = fakeClient({
    start: () => ({ session: session('recording') }),
    status: () => { fails += 1; throw new ApiError('Cannot reach the glasses', 0); },
  });
  let lost = '';
  runVoiceQuestion({ client, onSession: () => {}, onLost: (m) => { lost = m; }, maxFailures: 3, ...instant });
  await until(() => lost);
  assert.equal(fails, 3);
  assert.match(lost, /Lost the connection.*Cannot reach the glasses/);
});

test('a refused start is passed to the caller', async () => {
  const client = fakeClient({
    start: () => { throw new ApiError('voice assistant unavailable: off', 503); },
    status: () => assert.fail('must not poll'),
  });
  const run = runVoiceQuestion({ client, onSession: assert.fail, onLost: assert.fail, ...instant });
  await assert.rejects(run.started, (e) => e.status === 503);
});

test('client sends the voice requests with the token', async () => {
  const seen = [];
  const client = createClient({
    baseUrl: 'http://x',
    token: 'abc',
    fetchImpl: async (url, options) => {
      seen.push([options.method, url, options.headers.Authorization]);
      return { ok: true, status: 200, json: async () => ({}) };
    },
  });
  await client.voiceStart();
  await client.voiceStatus();
  await client.voiceCancel();
  assert.deepEqual(seen, [
    ['POST', 'http://x/voice/start', 'Bearer abc'],
    ['GET', 'http://x/voice', 'Bearer abc'],
    ['POST', 'http://x/voice/cancel', 'Bearer abc'],
  ]);
});
