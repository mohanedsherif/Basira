// Polling loop for the glasses' API. Plain JS (no React Native imports) so it is tested under Node.
//
// Rules, each one a fix for something measured on the old setInterval loop:
// - Never overlaps: the next round starts intervalMs after the previous one has finished. The old
//   loop started a round every 2 s while each request waited up to 5 s, so with the glasses off it
//   had up to 10 requests hanging at once, and a tapped SOS queued behind them.
// - Retries sooner while offline (0.5 s gap instead of 2 s), so the glasses are noticed soon after
//   they come back. Still one round (3 requests) at a time, and a round against glasses that are
//   off already lasts the 3 s read timeout.
// - pollNow() runs a round immediately (app back in the foreground) without starting a second loop.
// - stop() abandons a round in flight: its result is ignored, so it cannot update a screen that
//   has moved on.

export const POLL_INTERVAL_MS = 2000;
export const OFFLINE_RETRY_MS = 500;

export function startPolling({
  tick,
  onSuccess,
  onFailure,
  intervalMs = POLL_INTERVAL_MS,
  offlineRetryMs = OFFLINE_RETRY_MS,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
}) {
  let stopped = false;
  let running = false;
  let rerun = false;
  let failures = 0;
  let timer = null;

  async function round() {
    if (stopped) return;
    if (running) {            // pollNow() while a round is in flight: run once more afterwards
      rerun = true;
      return;
    }
    clearTimer(timer);
    running = true;
    try {
      const result = await tick();
      if (stopped) return;
      failures = 0;
      onSuccess?.(result);
    } catch (error) {
      if (stopped) return;
      failures += 1;
      onFailure?.(error, failures);
    } finally {
      running = false;
    }
    if (stopped) return;
    if (rerun) {
      rerun = false;
      round();
    } else {
      timer = setTimer(round, failures ? offlineRetryMs : intervalMs);
    }
  }

  round();
  return {
    pollNow: () => { round(); },
    stop: () => {
      stopped = true;
      clearTimer(timer);
    },
  };
}
