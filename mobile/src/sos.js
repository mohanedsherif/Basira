// SOS on the phone: location, an offline queue of presses, and honest status wording.
// Plain JavaScript with every native module passed in, so the rules run under Node
// (tests/sos.test.mjs). The glasses own the alert itself (src/basira/services/sos.py): they store
// it, retry it and send it to Telegram. The phone only has to get the press, and where the user is,
// to the glasses without ever holding the press up.

import { describeSosStatus } from './api.js';

// A last-known position younger than this is sent with the alert at once.
export const LAST_KNOWN_MAX_AGE_MS = 2 * 60 * 1000;
// The quick look for a position before the alert goes out. Location never blocks the SOS: after
// this the alert is sent with whatever is known, and a fresh fix follows separately.
export const QUICK_LOCATION_BUDGET_MS = 1500;
// The fresh fix that follows the alert.
export const FRESH_LOCATION_BUDGET_MS = 10000;
// A press that could not reach the glasses is kept and resent for this long. Older presses are
// reported to the user as not sent, never sent silently hours later.
export const QUEUE_MAX_AGE_MS = 30 * 60 * 1000;
// After Telegram accepted the alert the app keeps asking for a contact's reply this long.
export const FOLLOW_ACK_MS = 30 * 60 * 1000;
// SecureStore warns above about 2 KB per value; an entry is about 250 bytes. Repeated presses
// within one outage are kept newest first, which is the one that matters.
export const QUEUE_MAX_ENTRIES = 5;

const ACTIVE = ['pending', 'sending', 'retrying'];

function withTimeout(promise, ms) {
  let timer;
  const timeout = new Promise((resolve) => { timer = setTimeout(() => resolve(null), ms); });
  return Promise.race([promise.catch(() => null), timeout]).finally(() => clearTimeout(timer));
}

// expo-location position -> the API's location fields (src/basira/services/sos.py validate_location).
export function positionToLocation(position, source) {
  const c = position?.coords;
  if (!c || !Number.isFinite(c.latitude) || !Number.isFinite(c.longitude)) return null;
  return {
    location_status: 'available',
    location_source: source,
    latitude: c.latitude,
    longitude: c.longitude,
    accuracy_m: Number.isFinite(c.accuracy) ? c.accuracy : null,
    location_at: Number.isFinite(position.timestamp) ? position.timestamp / 1000 : null,
  };
}

export function noLocation(status) {
  return { location_status: status };
}

// Ask for location permission ahead of time (after pairing), so the system dialog never appears
// for the first time in the middle of an emergency. Returns the permission status, or null.
export async function prepareLocation(Location) {
  if (!Location) return null;
  try {
    const current = await Location.getForegroundPermissionsAsync();
    if (current?.status !== 'undetermined') return current?.status ?? null;
    return (await Location.requestForegroundPermissionsAsync())?.status ?? null;
  } catch {
    return null;
  }
}

// A refusal that resending cannot change (bad request, unknown alert). 401/403 are NOT in it: a
// rejected token is fixed by pairing again, and the press must still be there afterwards.
export function isPermanentRefusal(status) {
  return [400, 404, 409, 413, 422].includes(status);
}

// Location, or why there is none. Location is expo-location, or null when it is not installed:
// then the alert says "unavailable" and is sent anyway.
// mode "quick": permission + last known position only, within budgetMs.
// mode "fresh": a new fix, within budgetMs.
export async function phoneLocation(Location, { mode = 'quick', budgetMs, now = Date.now } = {}) {
  if (!Location) return noLocation('unavailable');
  const budget = budgetMs ?? (mode === 'quick' ? QUICK_LOCATION_BUDGET_MS : FRESH_LOCATION_BUDGET_MS);
  const work = (async () => {
    // Checked, not requested, at the press when possible: prepareLocation() asked earlier. If it
    // was never asked, asking now cannot delay the alert (the budget below still applies).
    let permission = Location.getForegroundPermissionsAsync
      ? await Location.getForegroundPermissionsAsync() : null;
    if (!permission || permission.status === 'undetermined') {
      permission = await Location.requestForegroundPermissionsAsync();
    }
    if (permission?.status !== 'granted') return noLocation('permission_denied');
    if (mode === 'quick') {
      const last = await Location.getLastKnownPositionAsync({ maxAge: LAST_KNOWN_MAX_AGE_MS });
      const loc = positionToLocation(last, 'last_known');
      if (loc && (loc.location_at == null || now() - loc.location_at * 1000 <= LAST_KNOWN_MAX_AGE_MS)) return loc;
      return noLocation('no_fix');
    }
    const fresh = await Location.getCurrentPositionAsync({ accuracy: Location.Accuracy?.High ?? 4 });
    return positionToLocation(fresh, 'fresh') ?? noLocation('no_fix');
  })();
  return (await withTimeout(work, budget)) ?? noLocation('no_fix');
}

export function newSosRequestId() {
  const rand = Math.random().toString(36).slice(2, 10);
  return `sos-${Date.now().toString(36)}-${rand}`;
}

// Presses that have not reached the glasses yet, kept across app restarts. storage: { get():
// Promise<string|null>, set(string): Promise } (SecureStore in the app, a Map in tests). Each entry
// keeps its request id, so resending can never raise a second alert for the same press.
export function createSosQueue(storage, { now = Date.now, maxAgeMs = QUEUE_MAX_AGE_MS } = {}) {
  const load = async () => {
    try {
      const parsed = JSON.parse((await storage.get()) ?? '[]');
      return Array.isArray(parsed) ? parsed.filter((e) => e && typeof e.requestId === 'string') : [];
    } catch {
      return [];
    }
  };
  const save = (entries) => storage.set(JSON.stringify(entries));
  // Each change is read-modify-write across awaits: run them one at a time, or a press made while
  // a flush is running could be overwritten and lost.
  let chain = Promise.resolve();
  const serial = (fn) => {
    const run = chain.then(fn, fn);
    chain = run.catch(() => {});
    return run;
  };
  const remove = (requestId) => serial(async () => {
    await save((await load()).filter((e) => e.requestId !== requestId));
  });

  return {
    pending: load,
    add: (entry) => serial(async () => {
      const entries = (await load()).filter((e) => e.requestId !== entry.requestId);
      entries.push({ pressedAt: now(), ...entry });
      await save(entries.slice(-QUEUE_MAX_ENTRIES));
    }),
    remove,
    // Send every waiting press. Returns { sent: [event], expired: [entry], failed: [entry] }.
    // A permanent refusal from the glasses (isPermanentRefusal) drops the press: resending would
    // only be refused again, and the user is told it was not sent.
    async flush(client) {
      const result = { sent: [], expired: [], failed: [], rejected: [] };
      for (const entry of await load()) {
        if (now() - entry.pressedAt > maxAgeMs) {
          result.expired.push(entry);
          await remove(entry.requestId);
          continue;
        }
        try {
          const late = now() - entry.pressedAt > 60000;
          const message = late
            ? `${entry.message} (pressed ${Math.round((now() - entry.pressedAt) / 60000)} min earlier; the phone could not reach the glasses)`
            : entry.message;
          const body = await client.sos({ requestId: entry.requestId, message, location: entry.location });
          result.sent.push(body.event);
          await remove(entry.requestId);
        } catch (e) {
          if (isPermanentRefusal(e?.status)) {
            result.rejected.push({ ...entry, error: e.message });
            await remove(entry.requestId);
          } else {
            result.failed.push({ ...entry, error: e?.message });
          }
        }
      }
      return result;
    },
  };
}

// One press: queue it first (so a crash or a lost reply cannot lose it), take a quick look for a
// position, send, then follow with a fresh fix. Never waits more than QUICK_LOCATION_BUDGET_MS for
// location before sending. Returns { event } or { queued: true, error }.
export async function pressSos({ client, queue, Location, message = 'Sent from the mobile app', requestId,
  now = Date.now, onLocationUpdate } = {}) {
  const id = requestId ?? newSosRequestId();
  await queue.add({ requestId: id, message, location: noLocation('no_fix'), pressedAt: now() });
  const location = await phoneLocation(Location, { mode: 'quick', now });
  await queue.add({ requestId: id, message, location, pressedAt: now() });
  let event;
  try {
    event = (await client.sos({ requestId: id, message, location })).event;
    await queue.remove(id);
  } catch (error) {
    if (isPermanentRefusal(error?.status)) {
      await queue.remove(id);
      return { rejected: true, error };
    }
    return { queued: true, error };
  }
  if (location.location_status !== 'available' || location.location_source !== 'fresh') {
    // Follows in the background; failures only mean the glasses keep what they already have.
    const follow = (async () => {
      const fresh = await phoneLocation(Location, { mode: 'fresh', now });
      if (fresh.location_status === 'available'
          || (location.location_status !== 'available' && fresh.location_status !== location.location_status)) {
        const updated = await client.sosLocation(event.id, fresh);
        onLocationUpdate?.(updated);
      }
    })().catch(() => {});
    return { event, follow };
  }
  return { event };
}

// Keep asking the glasses about this alert? While it is being sent, and for a while after Telegram
// accepted it, to hear a contact's reply.
export function shouldFollowSos(event, nowMs = Date.now()) {
  if (!event) return false;
  if (ACTIVE.includes(event.status)) return true;
  if (event.status !== 'accepted') return false;
  const accepted = event.accepted_count ?? 0;
  const acknowledged = event.acknowledged_count ?? 0;
  return accepted > acknowledged && nowMs - event.created_at * 1000 < FOLLOW_ACK_MS;
}

const LOCATION_TEXT = {
  permission_denied: 'Location was not sent: permission is off on this phone.',
  no_fix: 'Location was not sent: the phone has no position yet.',
  unavailable: 'Location was not sent: location is not available on this phone.',
  not_requested: 'Location was not sent.',
};

export function describeSosLocation(event) {
  if (!event) return '';
  if (event.latitude != null && event.longitude != null) {
    const accuracy = event.accuracy_m != null ? ` within about ${Math.round(event.accuracy_m)} m` : '';
    return `Location sent${accuracy}.`;
  }
  return LOCATION_TEXT[event.location_status] ?? LOCATION_TEXT.not_requested;
}

// The full sentence for an alert. "Accepted by Telegram" (the provider took it) and "replied"
// (a contact sent ACK with the code) are kept apart: only a reply shows that a person saw it.
export function describeSosEvent(event) {
  if (!event) return '';
  const recipients = event.recipients ?? 0;
  const accepted = event.accepted_count ?? 0;
  const acknowledged = event.acknowledged_count ?? 0;
  let text;
  if (acknowledged > 0) {
    text = `${acknowledged} of ${recipients} contact(s) replied that they saw the alert.`;
  } else if (event.status === 'accepted' && recipients > 1) {
    text = `Accepted by Telegram for ${accepted} of ${recipients} contacts. No one has replied yet. `
      + 'Call someone if you can.';
  } else if (event.status === 'retrying' && accepted > 0) {
    text = `Accepted by Telegram for ${accepted} of ${recipients} contacts. Still trying the others.`;
  } else {
    text = describeSosStatus(event.status);
  }
  const where = describeSosLocation(event);
  return where ? `${text} ${where}` : text;
}

// Contacts: what the app may show. Chat ids arrive masked from the glasses.
export function contactRows(contacts) {
  return (contacts ?? []).map((c) => ({
    id: c.id,
    title: c.name,
    detail: `Telegram ${c.address}${c.verified ? ', test message accepted' : ', not tested yet'}`
      + `${c.enabled ? '' : ', switched off'}`,
    enabled: Boolean(c.enabled),
    verified: Boolean(c.verified),
  }));
}

export function contactFormError({ name, address }) {
  const n = String(name ?? '').trim();
  const a = String(address ?? '').trim();
  if (!n || n.length > 60) return 'Enter a name of 1 to 60 characters.';
  if (!/^-?\d{5,15}$/.test(a)) {
    return 'Enter the Telegram chat id: 5 to 15 digits. The contact gets it by messaging the Basira bot.';
  }
  return null;
}
