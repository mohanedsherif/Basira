// Live camera preview for the demonstration view (GET /preview on the glasses). Plain JS, no React
// Native imports, so it is tested under Node (tests/preview.test.mjs); LivePreview.js only draws
// what createPreviewSession says.
//
// Privacy and battery: the preview is OFF until the user switches it on, and that choice is never
// saved: every app start, every new connection, and every time the diagnostics view is closed, it
// is off again. While it is off the app sends no /preview request at all. The glasses refuse the
// preview too unless they were started with BASIRA_PREVIEW_ENABLED=true.
//
// Synchronization: each reply carries ONE frame (as a JPEG) and the boxes the detector computed on
// that same frame, so the boxes drawn over the picture always belong to it.
//
// Honesty: a picture is called LIVE only while the glasses keep answering, the frame is recent and
// the phone has actually decoded it. Paused, frozen, stale or disconnected pictures are labelled so,
// dimmed, or removed; never shown as live.

import { boxLayout } from './diagnostics.js';

export const PREVIEW_DEFAULT_ENABLED = false;
export const PREVIEW_FPS_OPTIONS = [5, 10];
export const DEFAULT_PREVIEW_FPS = 5;
export const PAUSED_RETRY_MS = 1000;      // glasses busy reading text, frame stale, or no frame yet
export const ERROR_RETRY_MS = 1000;
export const MAX_FAILURES = 5;            // then the loop stops and says so (no silent retry forever)
export const DECODE_WAIT_MS = 50;         // while a picture is being decoded, no new request
export const DECODE_TIMEOUT_MS = 3000;    // a picture not decoded by then is dropped
export const MAX_DECODE_FAILURES = 3;     // in a row: say that this phone cannot show the pictures
export const LIVE_MAX_AGE_S = 2.0;        // an older picture is not called live
export const LIVE_MAX_SILENCE_MS = 2500;  // no answer from the glasses for this long: not live

const FINAL = new Set(['disabled', 'unsupported', 'unauthorized', 'stopped']);

export function clampFps(fps) {
  const value = Number(fps);
  if (!Number.isFinite(value)) return DEFAULT_PREVIEW_FPS;
  return Math.min(10, Math.max(1, value));
}

function newAbortController() {
  return typeof AbortController === 'function' ? new AbortController() : null;
}

// Polls fetchFrame(signal) at `fps`, measured from the start of one request to the start of the
// next, never overlapping. canRequest() false (a picture still being decoded) delays the next
// request. Stops for good on 403 preview_disabled, 401, 404, or after MAX_FAILURES failures in a
// row. stop() cancels the request in flight (AbortController) and ignores its answer.
export function startPreviewLoop({
  fetchFrame,
  onReply,
  onState,
  canRequest = () => true,
  fps = DEFAULT_PREVIEW_FPS,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
  now = () => Date.now(),
  makeAbortController = newAbortController,
}) {
  const periodMs = 1000 / clampFps(fps);
  let stopped = false;
  let timer = null;
  let inflight = null;
  let failures = 0;

  function schedule(delay) {
    if (!stopped) timer = setTimer(tick, Math.max(0, delay));
  }

  function finish(state) {
    stopped = true;
    onState?.(state);
  }

  async function tick() {
    timer = null;
    if (stopped) return;
    if (!canRequest()) {
      schedule(DECODE_WAIT_MS);
      return;
    }
    const started = now();
    const controller = makeAbortController();
    inflight = controller;
    let reply;
    try {
      reply = await fetchFrame(controller?.signal);
    } catch (error) {
      inflight = null;
      if (stopped || error?.cancelled) return;
      failures += 1;
      if (error?.status === 403 && error?.code === 'preview_disabled') {
        finish({ kind: 'disabled', message: 'The live preview is turned off on the glasses.' });
        return;
      }
      if (error?.status === 401) {
        finish({ kind: 'unauthorized', message: 'The glasses no longer accept this phone. Pair again.' });
        return;
      }
      if (error?.status === 404) {
        finish({ kind: 'unsupported', message: 'These glasses run an older BASIRA without the live preview.' });
        return;
      }
      if (failures >= MAX_FAILURES) {
        finish({ kind: 'stopped', message: `Preview stopped: ${error?.message ?? 'no answer from the glasses'}.` });
        return;
      }
      onState?.({ kind: 'error', message: `No preview frame: ${error?.message ?? 'no answer'}. Retrying.` });
      schedule(ERROR_RETRY_MS);
      return;
    }
    inflight = null;
    if (stopped) return;
    failures = 0;
    onReply?.(reply);
    if (reply?.paused === 'busy') {
      schedule(periodMs);           // the glasses are encoding for another phone: just ask again
      return;
    }
    if (reply?.paused) {
      onState?.({ kind: 'paused', reason: reply.paused, message: pausedText(reply.paused) });
      schedule(PAUSED_RETRY_MS);
      return;
    }
    onState?.({ kind: 'live', unchanged: Boolean(reply?.unchanged) });
    schedule(periodMs - (now() - started));
  }

  schedule(0);
  return {
    stop() {
      stopped = true;
      if (timer != null) clearTimer(timer);
      timer = null;
      inflight?.abort();
      inflight = null;
    },
  };
}

// One preview session: the request loop, the picture being decoded (at most one), the picture on
// screen, and whether it may be called live. The screen reports decoding with loaded(seq) and
// decodeFailed(seq); seq numbers are given by the phone, so a late callback from a picture that was
// replaced, or a frame id reused after the glasses restarted, can never replace a newer picture.
// The frame id sent back as `after` is the one ON SCREEN (decoded), never one merely received.
export function createPreviewSession({
  fetchFrame,                 // ({ after, session }, signal) => reply
  fps = DEFAULT_PREVIEW_FPS,
  onChange,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
  now = () => Date.now(),
  makeAbortController = newAbortController,
  decodeTimeoutMs = DECODE_TIMEOUT_MS,
}) {
  let shown = null;           // decoded and on screen
  let pending = null;         // received, being decoded (hidden)
  let seq = 0;
  let loopState = { kind: 'starting' };
  let lastReplyAt = null;
  let shownAge = null;        // { ageS, at }: the shown frame's age as last reported by the glasses
  let decodeFailures = 0;
  let decodeTimer = null;
  let stopped = false;
  let loop = null;

  const changed = () => { if (!stopped) onChange?.(); };

  function clearDecodeTimer() {
    if (decodeTimer != null) clearTimer(decodeTimer);
    decodeTimer = null;
  }

  function dropPending() {
    pending = null;
    clearDecodeTimer();
  }

  function onReply(reply) {
    lastReplyAt = now();
    if (shown && reply?.session && reply.session !== shown.session) {
      shown = null;           // the glasses restarted: that picture belongs to the old run
      shownAge = null;
    }
    if (reply?.paused) {
      if (reply.paused !== 'busy') {
        dropPending();
        if (reply.paused !== 'ocr' && reply.paused !== 'ocr_unknown') {
          shown = null;       // stale frame, camera lost, no frame: nothing to show
          shownAge = null;
        }
      }
    } else if (reply?.unchanged) {
      if (shown && reply.frame_id === shown.frame_id) shownAge = { ageS: reply.age_s, at: lastReplyAt };
    } else if (reply?.image) {
      dropPending();
      const mine = seq + 1;
      seq = mine;
      pending = { ...reply, seq: mine, receivedAt: lastReplyAt };
      decodeTimer = setTimer(() => decodeFailed(mine, 'timed out'), decodeTimeoutMs);
    }
    changed();
  }

  function loaded(s) {
    if (stopped || !pending || pending.seq !== s) return false;      // late or replaced: ignore
    shown = pending;
    shownAge = { ageS: pending.age_s, at: pending.receivedAt };
    dropPending();
    decodeFailures = 0;
    changed();
    return true;
  }

  function decodeFailed(s) {
    if (stopped || !pending || pending.seq !== s) return false;
    dropPending();
    decodeFailures += 1;
    changed();
    return true;
  }

  function view() {
    const t = now();
    const ageS = shownAge ? (Number.isFinite(shownAge.ageS) ? shownAge.ageS : Infinity) + (t - shownAge.at) / 1000 : null;
    const silent = lastReplyAt == null || t - lastReplyAt > LIVE_MAX_SILENCE_MS;
    let status = 'live';
    let message = null;
    if (FINAL.has(loopState.kind)) {
      status = 'off';
      message = loopState.message;
    } else if (loopState.kind === 'paused') {
      status = 'paused';
      message = loopState.message;
    } else if (decodeFailures >= MAX_DECODE_FAILURES) {
      status = 'not_live';
      message = 'This phone could not show the camera pictures. Turn the preview off and on again.';
    } else if (!shown) {
      status = 'waiting';
      message = loopState.kind === 'error' ? loopState.message : null;
    } else if (loopState.kind === 'error' || silent) {
      status = 'not_live';
      message = loopState.message ?? 'No answer from the glasses: this picture is NOT live.';
    } else if (ageS > LIVE_MAX_AGE_S) {
      status = 'not_live';
      message = `This picture is ${ageS.toFixed(1)} s old: NOT live.`;
    }
    return { shown, pending, status, live: status === 'live', message, ageS };
  }

  return {
    start() {
      if (loop || stopped) return;
      loop = startPreviewLoop({
        fetchFrame: (signal) => fetchFrame(shown ? { after: shown.frame_id, session: shown.session } : {}, signal),
        onReply,
        onState: (state) => { loopState = state; changed(); },
        canRequest: () => pending == null,
        fps, setTimer, clearTimer, now, makeAbortController,
      });
    },
    stop() {
      stopped = true;
      loop?.stop();
      dropPending();
    },
    loaded,
    decodeFailed,
    view,
  };
}

// Whether the preview can be offered at all, from GET /diagnostics (polled by DiagnosticsPanel).
// One lost diagnostics answer does not close a preview that is still getting pictures (it labels
// itself NOT LIVE when they stop); MAX_DIAGNOSTICS_FAILURES in a row does. failures: in a row so far.
export const MAX_DIAGNOSTICS_FAILURES = 3;

export function previewAvailability({ client, diag, error, failures = Infinity }) {
  if (!client || !diag) return { kind: 'disconnected', message: 'Not connected to the glasses.' };
  if (error && failures >= MAX_DIAGNOSTICS_FAILURES) return { kind: 'disconnected', message: 'No answer from the glasses: the live preview is stopped.' };
  if (diag.preview == null || typeof diag.preview !== 'object') {
    return { kind: 'unsupported', message: 'These glasses run an older BASIRA without the live preview.' };
  }
  if (diag.preview.enabled !== true) {
    return {
      kind: 'disabled',
      message: 'The live preview is turned off on the glasses. For a demonstration, start them with BASIRA_PREVIEW_ENABLED=true.',
    };
  }
  return { kind: 'available', message: null };
}

export function pausedText(reason) {
  if (reason === 'ocr') return 'Preview paused while the photographs for a reading are taken and sent: they get the camera and Wi-Fi first.';
  if (reason === 'ocr_unknown') return 'Preview paused: the glasses could not tell whether text is being read.';
  if (reason === 'no_frame') return 'Waiting for the detector\'s first frame…';
  if (reason === 'stale') return 'No recent camera frame on the glasses (detector stopped or slow): nothing live to show.';
  if (reason === 'camera') return 'The glasses lost their camera: nothing live to show.';
  return `Preview paused (${reason}).`;
}

export function imageUri(reply) {
  return reply?.image ? `data:image/jpeg;base64,${reply.image}` : null;
}

// The picture and its boxes scaled into a view `viewWidth` wide. Boxes are in the coordinates of
// the full frame (reply.width x reply.height), whatever size the JPEG was sent at.
export function previewLayout(reply, viewWidth) {
  if (!reply?.width || !reply?.height || !viewWidth) return { height: 0, boxes: [] };
  return boxLayout({ frame: { width: reply.width, height: reply.height }, objects: reply.objects ?? [] }, viewWidth);
}

export function previewCaption(reply, fps, ageS = reply?.age_s) {
  if (!reply) return '';
  const age = Number(ageS);
  const kb = Number.isFinite(reply.bytes) ? `${Math.round(reply.bytes / 1024)} KB/frame` : null;
  return [
    `Frame #${reply.frame_id}`,
    ageS != null && Number.isFinite(age) ? `${age.toFixed(1)} s old` : null,
    `${reply.objects?.length ?? 0} object(s)`,
    kb,
    `up to ${clampFps(fps)} FPS`,
  ].filter(Boolean).join(' · ');
}
