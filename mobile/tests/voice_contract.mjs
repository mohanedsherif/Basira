// Runs the app's voice flow against a real Basira API server with a simulated microphone.
// Started by tests/test_voice_assistant.py:  node tests/voice_contract.mjs <base url> <token>
import assert from 'node:assert/strict';

import { createClient } from '../src/api.js';
import { runVoiceQuestion, voiceButton } from '../src/voice.js';

const [baseUrl, token] = process.argv.slice(2);
const client = createClient({ baseUrl, token });

const info = await client.voiceStatus();
assert.equal(info.available, true);
assert.equal(voiceButton({ session: info.session }).label, 'Start Recording');

const states = [];
let finished;
const done = new Promise((resolve, reject) => { finished = { resolve, reject }; });
const run = runVoiceQuestion({
  client,
  pollMs: 50,
  onSession: (session) => {
    states.push(session.state);
    if (!['starting', 'recording', 'transcribing', 'processing'].includes(session.state)) finished.resolve(session);
  },
  onLost: (message) => finished.reject(new Error(message)),
});
await run.started;

// A second tap while the first question runs joins it instead of starting another recording.
const second = await client.voiceStart().catch((e) => e);
assert.equal(second.status, 409);

const session = await done;
assert.equal(session.state, 'done', JSON.stringify(session));
assert.equal(session.transcript, 'what can you see in front of me');
assert.equal(session.action_label, 'Scene summary');
assert.equal(session.response, 'I can detect two chairs and a person.');
assert.ok(states.includes('recording'), states.join(','));
assert.equal(voiceButton({ session }).label, 'Start Recording');
console.log(`VOICE CONTRACT OK (${[...new Set(states)].join(' -> ')})`);
