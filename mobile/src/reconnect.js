// When to look for the glasses at another address. Plain JS (no React Native imports), tested under
// Node in tests/reconnect.test.mjs. The poller (src/poller.js) keeps retrying the saved address on
// its own; that covers a restart at the same address. This adds the search (src/discovery.js) for
// the case where the address changed:
//
// - only after SEARCH_AFTER_FAILURES failed rounds in a row (about 5-10 s), so a short Wi-Fi gap or
//   the glasses rebooting at the same address never triggers a scan;
// - only for "no answer" failures (status 0). A 401 means the glasses answered and refused the
//   token: searching cannot fix that, pairing again does;
// - one search at a time, at most one every SEARCH_EVERY_MS while the glasses stay away;
// - success() (the glasses answered again) cancels a search in flight.

export const SEARCH_AFTER_FAILURES = 3;
export const SEARCH_EVERY_MS = 20000;

export function createReconnector({
  discover,
  getPhoneIp = async () => null,
  onSearching = () => {},
  onFound = () => {},
  searchAfterFailures = SEARCH_AFTER_FAILURES,
  searchEveryMs = SEARCH_EVERY_MS,
  now = Date.now,
}) {
  let search = null;          // AbortController of the search in flight
  let lastStarted = -Infinity;
  let stopped = false;

  async function run(current) {
    const controller = new AbortController();
    search = controller;
    lastStarted = now();
    onSearching(true);
    try {
      let phoneIp = null;
      try { phoneIp = await getPhoneIp(); } catch { phoneIp = null; }
      if (controller.signal.aborted) return null;
      const found = await discover({ lastUrl: current.baseUrl, hostname: current.hostname, phoneIp,
        token: current.token, signal: controller.signal });
      if (found && !controller.signal.aborted && !stopped && found !== current.baseUrl) onFound(found);
      return found;
    } finally {
      if (search === controller) {
        search = null;
        if (!stopped) onSearching(false);
      }
    }
  }

  return {
    // Called by the poller's onFailure. Returns the search promise when one starts, else null.
    failure(failures, error, current) {
      if (stopped || search || !current?.token) return null;
      if (error?.status !== 0 || error?.cancelled) return null;
      if (failures < searchAfterFailures) return null;
      if (now() - lastStarted < searchEveryMs) return null;
      return run(current);
    },
    success() {
      lastStarted = -Infinity;
      if (search) {
        search.abort();
        search = null;
        onSearching(false);
      }
    },
    stop() {
      stopped = true;
      search?.abort();
      search = null;
    },
    get searching() { return Boolean(search); },
  };
}
