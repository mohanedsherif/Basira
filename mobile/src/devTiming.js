// TEMPORARY, development builds only: startup timings printed to the Metro terminal, so they can be
// read from a real iPhone in Expo Go. Does nothing in a production build. Remove once measured.
//
// Times are milliseconds since this module was evaluated, which is the first thing index.js does,
// so they cover JS initialisation and React rendering but not Expo Go downloading the bundle.

const enabled = typeof __DEV__ !== 'undefined' && __DEV__;
const origin = Date.now();
const seen = new Set();

export function markTiming(label) {
  if (!enabled || seen.has(label)) return;
  seen.add(label);
  // eslint-disable-next-line no-console
  console.log(`[basira timing] +${Date.now() - origin} ms  ${label}`);
}

markTiming('JS bundle started');
