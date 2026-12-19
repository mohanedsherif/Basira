// What the app shows about the glasses' voice and SOS alerts. Plain functions over the API's
// JSON, so the wording and the rules are tested under Node (tests/api.test.mjs).

import { describeSosEvent } from './sos.js';

// The glasses accept a cancel only while an alert waits to be sent: never mid-send, because the
// message may already be with Telegram (services/sos.py), and never once it has ended.
const CANCELLABLE = ['pending', 'retrying'];

export function canCancelSos(event) {
  return Boolean(event && CANCELLABLE.includes(event.status));
}

// A false-alarm notice only makes sense once something may have reached a contact.
export function canMarkFalseAlarm(event) {
  return Boolean(event && ['accepted', 'unknown', 'dry_run'].includes(event.status));
}

export function cancelErrorMessage(error) {
  if (error?.status === 409) {
    return 'Too late to cancel: it is being sent or has already ended. Check its status below.';
  }
  return `Could not cancel: ${error?.message ?? 'unknown error'}`;
}

// What to tell the user when talking to the glasses failed. A rejected token needs a new pairing
// code, which the bare server message ("unauthorized") does not say.
export function connectionErrorMessage(error) {
  if (error?.status === 401) {
    return 'The glasses rejected the saved connection. Run pair_phone.sh on the glasses and enter the new code.';
  }
  return error?.message ?? 'Cannot reach the glasses';
}

// Header pill. "Connecting" while the saved connection is read and until the glasses first answer
// or fail, so a slow or absent Pi is never shown as an empty screen.
export function connectionState({ restoring, client, online, answered, searching = false }) {
  if (online) return { text: 'Online', label: 'Glasses connected', style: null };
  if (searching) return { text: 'Searching', label: 'Looking for the glasses on the network', style: 'wait' };
  if (restoring || (client && !answered)) {
    return { text: 'Connecting', label: 'Connecting to the glasses', style: 'wait' };
  }
  return { text: 'Offline', label: 'Glasses not connected', style: 'off' };
}

// level: "danger" (no warning can be heard), "warning" (some speech is off), "ok".
export function audioStatus(status) {
  const voice = status?.voice;
  if (!voice) return { level: 'warning', text: 'Voice status unknown.' };
  if (!voice.running) {
    return { level: 'danger', text: 'Voice is not running: warnings are not spoken.' };
  }
  if (!voice.audio_output_ok) {
    // The player only knows its output works after playing something.
    if (!voice.spoken && !voice.failed) {
      return { level: 'warning', text: 'Speaker not confirmed yet: nothing has been played.' };
    }
    return { level: 'danger', text: 'No working speaker: warnings cannot be heard.' };
  }
  if (voice.muted) {
    return { level: 'warning', text: 'Muted: only danger warnings and SOS messages are spoken.' };
  }
  return { level: 'ok', text: 'Voice on.' };
}

function formatTime(seconds) {
  const when = new Date(seconds * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())} `
    + `${pad(when.getHours())}:${pad(when.getMinutes())}`;
}

// Rows for the SOS history screen, newest first as the API sends them.
export function sosHistoryRows(events, limit = 10) {
  return (events ?? []).slice(0, limit).map((event) => ({
    id: event.id,
    when: formatTime(event.created_at),
    source: event.source,
    status: event.status,
    text: describeSosEvent(event),
    cancellable: canCancelSos(event),
    falseAlarm: canMarkFalseAlarm(event),
  }));
}

// camera.state comes from the glasses (camera/frames.py camera_state); older glasses send only
// connected. "capturing": live pictures, and so obstacle warnings, pause for the photographs.
function cameraHealth(camera) {
  if (camera?.state === 'capturing') return { level: 'warning', text: 'Taking photographs for a reading' };
  if (camera?.connected) return { level: 'ok', text: 'Working' };
  if (camera?.state === 'starting') return { level: 'warning', text: 'Starting...' };
  if (camera?.state === 'stalled') return { level: 'danger', text: 'No pictures arriving' };
  return { level: 'danger', text: 'Lost' };
}

// The health panel at the top of the screen: one row per part the demonstration depends on.
// level: ok | warning | danger | off. Every value comes from the glasses' /status or from the
// reading service's /api/v1/status (src/cloudOcr.js checkService); nothing is assumed.
export function healthRows({ online, searching = false, status = null, reading = null }) {
  const rows = [];
  if (online) rows.push({ key: 'glasses', label: 'Glasses', level: 'ok', text: 'Connected' });
  else if (searching) rows.push({ key: 'glasses', label: 'Glasses', level: 'warning', text: 'Searching the network...' });
  else rows.push({ key: 'glasses', label: 'Glasses', level: 'danger', text: 'Not connected' });
  if (online && status) {
    rows.push({ key: 'camera', label: 'Camera', ...cameraHealth(status.camera) });
    rows.push(status.detector?.detection_state === 'ACTIVE'
      ? { key: 'detection', label: 'Obstacle detection', level: 'ok', text: 'Active (offline)' }
      : { key: 'detection', label: 'Obstacle detection', level: 'danger', text: 'Not working' });
    const audio = audioStatus(status);
    rows.push({ key: 'voice', label: 'Voice', level: audio.level, text: audio.text });
  }
  if (reading) rows.push({ key: 'reading', label: 'Reading service', level: reading.level, text: reading.text });
  return rows;
}
