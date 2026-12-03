// One-tap voice question. The glasses do the recording (headset microphone) and the speech
// recognition; the app starts a session and shows the state the glasses report, never a local
// timer's guess. Plain JS (no React Native imports) so it is tested under Node (tests/voice.test.mjs).

import { startPolling } from './poller.js';

export const VOICE_POLL_MS = 700;
export const VOICE_MAX_FAILURES = 8;        // about 4 s of failed polls: the connection is lost
const ACTIVE = ['starting', 'recording', 'transcribing', 'processing'];

const BUTTON = {
  idle: 'Start Recording',
  starting: 'Listening...',
  recording: 'Listening...',
  transcribing: 'Understanding your voice...',
  processing: 'BASIRA is analyzing...',
};

const ERRORS = {
  mic_disconnected: 'The headset microphone is not connected to the glasses. Turn the headset on and check Bluetooth, then try again.',
  mic_unavailable: 'The glasses cannot record: the recorder is not installed or the microphone name is wrong.',
  mic_failed: 'Recording failed. The microphone may have disconnected. Try again.',
  mic_silent: 'The microphone recorded only silence. Check that the headset microphone is on and not muted.',
  no_speech: 'No speech was recognised. Tap Start Recording and speak after "Listening".',
  stt_unavailable: 'Speech recognition is not set up on the glasses (Vosk or its model is missing).',
  stt_missing: 'Speech recognition is not set up on the glasses (Vosk is not installed).',
  stt_model: 'The speech recognition model could not be loaded on the glasses.',
  stt_timeout: 'Speech recognition took too long. Try again.',
};

export function isActive(session) {
  return Boolean(session && ACTIVE.includes(session.state));
}

// What the big button says and whether it can be pressed.
export function voiceButton({ session, starting = false, online = true, available = true }) {
  if (starting) return { label: BUTTON.starting, disabled: true, active: true };
  if (isActive(session)) return { label: BUTTON[session.state], disabled: true, active: true };
  return { label: BUTTON.idle, disabled: !online || !available, active: false };
}

export function voiceErrorMessage(session) {
  if (!session || session.state !== 'failed') return '';
  return ERRORS[session.error_code] ?? session.error ?? 'The voice question failed. Try again.';
}

// Plain-language line about the microphone, from the glasses' own state.
export function microphoneLine(session, starting = false) {
  if (starting && !isActive(session)) return 'Asking the glasses to start the microphone...';
  if (!session) return 'Microphone off.';
  if (session.state === 'starting') return 'Getting ready: listen for "Listening" in the headset.';
  if (session.state === 'recording') {
    return `Microphone is recording on the glasses (about ${Math.round(session.record_seconds)} seconds). Ask your question now.`;
  }
  return 'Microphone off.';
}

export function startErrorMessage(error) {
  if (error?.status === 404) return 'The glasses software is too old for voice questions. Update the glasses.';
  if (error?.status === 503) return error.message.replace(/^voice assistant unavailable: /, 'Voice questions are not available: ');
  return `Could not start: ${error?.message ?? 'unknown error'}`;
}

// Start a question and follow it until it ends. Callbacks:
//   onSession(session)   every state the glasses report
//   onLost(message)      the session can no longer be followed (connection lost, glasses restarted)
// Returns { stop }. A 409 (a question already running, say from a second phone) follows that one.
export function runVoiceQuestion({ client, onSession, onLost, pollMs = VOICE_POLL_MS,
  maxFailures = VOICE_MAX_FAILURES, setTimer = setTimeout, clearTimer = clearTimeout }) {
  let poller = null;
  let stopped = false;
  let sessionId = null;

  const follow = () => {
    poller = startPolling({
      intervalMs: pollMs,
      offlineRetryMs: 500,
      setTimer,
      clearTimer,
      tick: () => client.voiceStatus(),
      onSuccess: (body) => {
        const session = body.session;
        if (!session || session.id !== sessionId) {
          poller.stop();
          onLost('The glasses restarted and the question was lost. Tap Start Recording to ask again.');
          return;
        }
        onSession(session);
        if (!isActive(session)) poller.stop();
      },
      onFailure: (error, failures) => {
        if (failures >= maxFailures) {
          poller.stop();
          onLost(`Lost the connection to the glasses during the question (${error.message}).`);
        }
      },
    });
  };

  const started = (async () => {
    let session;
    try {
      ({ session } = await client.voiceStart());
    } catch (error) {
      if (error.status !== 409) throw error;
      ({ session } = await client.voiceStatus());     // join the question already running
      if (!session) throw error;
    }
    if (stopped) return;
    sessionId = session.id;
    onSession(session);
    if (isActive(session)) follow();
  })();

  return {
    started,
    stop: () => {
      stopped = true;
      poller?.stop();
    },
  };
}
