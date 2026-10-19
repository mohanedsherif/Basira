// SOS client logic: API calls, button states, history rows, Arabic + accessibility text.
// Run: npm test   (Node's built-in test runner; no extra test framework)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
    errorText, eventView, fetchSosEvent, fetchSosHistory, fetchSosStatus, formatCountdown, keyForTap,
    lookupSubmission, MAX_LOCATION_AGE_MS, toSosLocation, type PendingStore, type PendingSubmission, reconcilePending, settleSubmission,
    newIdempotencyKey, rtlText, type SosPhase, sosButtonView, sosPhase, type SosEvent,
    type SosStatus, t, triggerSos, triggerSosOnce,
} from '../src/lib/sos.ts';

type Call = { method: string; path: string; body?: any; timeoutMs?: number };

function fakeApi(...answers: Array<{ status: number; data: any } | Error>) {
    const calls: Call[] = [];
    const request = async (method: string, path: string, body?: object, timeoutMs?: number) => {
        calls.push({ method, path, body, timeoutMs });
        const a = answers.shift() ?? { status: 200, data: {} };
        if (a instanceof Error) throw a;
        return a;
    };
    return { calls, request };
}

function networkError() {
    return Object.assign(new Error('Can\'t reach Basira'), { network: true });
}

const NOW = Date.parse('2026-09-24T14:35:20Z');

function event(over: Partial<SosEvent> = {}): SosEvent {
    return {
        id: 'e1', created_at: '2026-09-24T14:35:20Z', updated_at: '2026-09-24T14:35:22Z', source: 'voice',
        language: 'en', status: 'sent', photo_available: true, delivery_kind: 'photo',
        telegram_message_id: 7, attempt_count: 1, error_code: null, safe_error_message: null, ...over,
    };
}

function status(over: Partial<SosStatus> = {}): SosStatus {
    return {
        enabled: true, configured: true, available: true, unavailable_reason: null, message: null,
        cooldown_active: false, cooldown_remaining: 0, last_event: null, ...over,
    };
}

// ── API ──

test('SOS button posts to /api/sos with language and idempotency key', async () => {
    const api = fakeApi({ status: 202, data: { outcome: 'accepted', event_id: 'e1', cooldown_remaining: 60 } });
    const r = await triggerSos(api.request, 'ar', 'app-key-1');
    assert.equal(r.outcome, 'accepted');
    assert.deepEqual(api.calls, [{ method: 'POST', path: '/api/sos', body: { language: 'ar', idempotency_key: 'app-key-1' }, timeoutMs: 15000 }]);
});

test('the phone location goes with the tap, and with its retry', async () => {
    const loc = { latitude: 30.0444, longitude: 31.2357, accuracy_m: 12, age_seconds: 2 };
    const api = fakeApi(networkError(), { status: 200, data: { outcome: 'duplicate', event_id: 'e1' } });
    await triggerSosOnce(api.request, 'en', 'loc-key-1', Date.now, 10000, Date.now(), loc);
    assert.deepEqual(api.calls.map((c) => c.body.location), [loc, loc]);
});

test('a GPS fix becomes an SOS location only when it is usable and recent', () => {
    const fix = (over: object = {}, timestamp = NOW - 4200) =>
        ({ coords: { latitude: 30.0444, longitude: 31.2357, accuracy: 15.5, ...over }, timestamp });
    assert.deepEqual(toSosLocation(fix(), NOW),
        { latitude: 30.0444, longitude: 31.2357, accuracy_m: 15.5, age_seconds: 4 });
    assert.equal(toSosLocation(fix({ accuracy: null }), NOW)?.accuracy_m, null);
    assert.equal(toSosLocation(fix({}, NOW + 5000), NOW)?.age_seconds, 0);              // phone clock ahead
    assert.equal(toSosLocation(fix({}, NOW - MAX_LOCATION_AGE_MS - 1), NOW), null);     // too old
    assert.equal(toSosLocation(fix({ latitude: NaN }), NOW), null);
    assert.equal(toSosLocation(null, NOW), null);
});

test('cooldown and unavailable answers are results, not errors', async () => {
    const api = fakeApi(
        { status: 429, data: { outcome: 'cooldown', cooldown_remaining: 42, error_code: 'cooldown_active' } },
        { status: 503, data: { outcome: 'unavailable', error_code: 'sos_unconfigured' } },
        { status: 500, data: { error: 'Internal error' } },
    );
    assert.equal((await triggerSos(api.request, 'en', 'k1')).cooldown_remaining, 42);
    assert.equal((await triggerSos(api.request, 'en', 'k2')).error_code, 'sos_unconfigured');
    await assert.rejects(triggerSos(api.request, 'en', 'k3'), /Internal error/);
});

test('a fresh tap is retried once with the same key after a network error', async () => {
    const api = fakeApi(networkError(), { status: 200, data: { outcome: 'duplicate', event_id: 'e1' } });
    const r = await triggerSosOnce(api.request, 'en', 'same-key-1');
    assert.equal(r.outcome, 'duplicate');
    assert.deepEqual(api.calls.map((c) => c.body.idempotency_key), ['same-key-1', 'same-key-1']);
});

test('a stale tap is never replayed after a long offline period', async () => {
    let clock = 0;
    const api = fakeApi(networkError(), { status: 202, data: { outcome: 'accepted' } });
    const request = async (m: string, p: string, b?: object, ms?: number) => {
        clock += 30000;                               // the request hung for 30 s
        return api.request(m, p, b, ms);
    };
    await assert.rejects(triggerSosOnce(request, 'en', 'k', () => clock), (e: any) => e.network === true);
    assert.equal(api.calls.length, 1);
});

test('status, paginated history and event detail use the right endpoints', async () => {
    const api = fakeApi({ status: 200, data: status() }, { status: 200, data: { events: [], next_cursor: null } },
                        { status: 200, data: { event: event() } }, { status: 404, data: { error: 'No such SOS event' } });
    await fetchSosStatus(api.request);
    await fetchSosHistory(api.request, 17, 20);
    assert.equal((await fetchSosEvent(api.request, 'e1'))?.id, 'e1');
    assert.equal(await fetchSosEvent(api.request, 'gone'), null);
    assert.deepEqual(api.calls.map((c) => `${c.method} ${c.path}`),
        ['GET /api/sos/status', 'GET /api/sos/history?limit=20&before=17', 'GET /api/sos/events/e1',
         'GET /api/sos/events/gone']);
});

/** Phone storage stand-in; a second instance over the same backing map is an app restart. */
function memoryStore(backing = new Map<string, PendingSubmission>()): PendingStore & { backing: typeof backing } {
    return {
        backing,
        async load() { return backing.get('p') ?? null; },
        async save(p) { backing.set('p', p); },
        async clear() { backing.delete('p'); },
    };
}

/** A fake Pi: stores requests by key like the real one, and can drop answers or be unreachable. */
function fakePi() {
    const events = new Map<string, SosEvent>();
    const pi = { reachable: true, dropAnswers: false, cooldownUntil: 0, now: NOW, posts: 0, calls: [] as string[] };
    const request = async (method: string, path: string, body?: any) => {
        pi.calls.push(`${method} ${path}`);
        if (!pi.reachable) throw networkError();
        if (method === 'GET' && path.startsWith('/api/sos/requests/')) {
            const ev = events.get(decodeURIComponent(path.split('/').pop()!));
            return ev ? { status: 200, data: { event: ev } } : { status: 404, data: {} };
        }
        if (method === 'POST' && path === '/api/sos') {
            pi.posts++;
            let answer;
            const known = events.get(body.idempotency_key);
            if (known) answer = { status: 200, data: { outcome: 'duplicate', event_id: known.id, cooldown_remaining: 0 } };
            else if (pi.now < pi.cooldownUntil) answer = { status: 429, data: { outcome: 'cooldown', cooldown_remaining: 30 } };
            else {
                const ev = event({ id: `ev-${events.size + 1}`, status: 'pending' });
                events.set(body.idempotency_key, ev);
                pi.cooldownUntil = pi.now + 60000;
                answer = { status: 202, data: { outcome: 'accepted', event_id: ev.id, cooldown_remaining: 60 } };
            }
            if (pi.dropAnswers) throw networkError();          // stored on the Pi, answer lost
            return answer;
        }
        return { status: 404, data: {} };
    };
    return { pi, events, request };
}

let keyN = 0;
const makeKey = () => `key-${++keyN}-abcdef`;

async function tap(request: any, store: PendingStore, now: number) {
    const sub = await keyForTap(request, store, now, makeKey);
    try {
        const r = await triggerSos(request, 'en', sub.key);
        await settleSubmission(store, sub.key);
        return { key: sub.key, result: r };
    } catch (e) {
        return { key: sub.key, error: e };
    }
}

test('a lost response is retried with the same key even after more than 10 seconds', async () => {
    const { pi, events, request } = fakePi();
    const store = memoryStore();
    pi.dropAnswers = true;
    const first = await tap(request, store, NOW);
    assert.ok(first.error && events.size === 1);                    // arrived, but the phone doesn't know
    pi.reachable = false;                                           // and now the Pi is unreachable
    const second = await tap(request, store, NOW + 45000);          // 45 s later: still the same submission
    assert.equal(second.key, first.key);
    pi.reachable = true;
    pi.dropAnswers = false;
    const third = await tap(request, store, NOW + 50000);
    // Lookup finds the first request → resolved; this tap is new and the Pi's cooldown decides
    assert.notEqual(third.key, first.key);
    assert.equal(third.result?.outcome, 'cooldown');
    assert.equal(events.size, 1);                                   // still exactly one SOS
});

test('after an app restart the saved submission is looked up, never resent', async () => {
    const { pi, events, request } = fakePi();
    const backing = new Map<string, PendingSubmission>();
    pi.dropAnswers = true;
    await tap(request, memoryStore(backing), NOW);                  // answer lost, then the app is closed
    pi.dropAnswers = false;
    const reopened = memoryStore(backing);                          // app restarted
    assert.ok(await reopened.load());
    const settled = await reconcilePending(request, reopened);
    assert.equal(settled?.state, 'arrived');
    assert.equal(await reopened.load(), null);
    assert.equal(pi.posts, 1);                                      // reconciling posted nothing
    assert.equal(events.size, 1);
});

test('a tap that never reached the Pi is reported, not replayed on reconnect', async () => {
    const { pi, events, request } = fakePi();
    const store = memoryStore();
    pi.reachable = false;
    const first = await tap(request, store, NOW);                   // offline: nothing arrived
    assert.ok(first.error);
    pi.reachable = true;                                            // reconnect hours later
    pi.now = NOW + 3 * 3600_000;
    const settled = await reconcilePending(request, store);
    assert.equal(settled?.state, 'never_arrived');
    assert.equal(pi.posts, 0);                                      // not replayed
    assert.equal(events.size, 0);
    assert.equal(await store.load(), null);
});

test('a deliberate new request after the cooldown gets a new key and a new SOS', async () => {
    const { pi, events, request } = fakePi();
    const store = memoryStore();
    const first = await tap(request, store, NOW);
    assert.equal(first.result?.outcome, 'accepted');
    assert.equal(await store.load(), null);                         // answered: resolved
    pi.now = NOW + 61000;
    const second = await tap(request, store, NOW + 61000);
    assert.notEqual(second.key, first.key);
    assert.equal(second.result?.outcome, 'accepted');
    assert.equal(events.size, 2);
});

test('lookup is read-only and reports an unreachable Pi', async () => {
    const { pi, request } = fakePi();
    assert.deepEqual(await lookupSubmission(request, 'nope-1234'), { state: 'never_arrived' });
    pi.reachable = false;
    assert.deepEqual(await lookupSubmission(request, 'nope-1234'), { state: 'unreachable' });
    assert.deepEqual(pi.calls, ['GET /api/sos/requests/nope-1234', 'GET /api/sos/requests/nope-1234']);
});

test('idempotency keys are unique and accepted by the server format', () => {
    const a = newIdempotencyKey(NOW, () => 0.1), b = newIdempotencyKey(NOW, () => 0.2);
    assert.notEqual(a, b);
    for (const k of [a, b]) assert.match(k, /^[A-Za-z0-9_-]{8,100}$/);
});

// ── Button states ──

test('phase follows the backend and the tap in flight', () => {
    const opts = { inFlight: false, offline: false, now: NOW + 5000 };
    assert.equal(sosPhase(null, opts), 'loading');
    assert.equal(sosPhase(status(), opts), 'ready');
    assert.equal(sosPhase(status(), { ...opts, inFlight: true }), 'submitting');
    assert.equal(sosPhase(status(), { ...opts, offline: true }), 'offline');
    assert.equal(sosPhase(status({ available: false }), opts), 'unavailable');
    // Accepted by the Pi is not "sent": only Telegram's answer makes it "sent"
    for (const [s, phase] of [['pending', 'accepted'], ['sending', 'sending'], ['sent', 'sent'],
                              ['failed', 'failed'], ['delivery_unknown', 'delivery_unknown']] as const) {
        assert.equal(sosPhase(status({ last_event: event({ status: s }) }), opts), phase);
    }
    // After reopening the app much later, an old outcome no longer hides the ready state
    assert.equal(sosPhase(status({ last_event: event() }), { ...opts, now: NOW + 3600_000 }), 'ready');
});

test('each delivery state renders distinct text and icon, not only colour', () => {
    const seen = new Set<string>();
    const phases: SosPhase[] = ['loading', 'ready', 'submitting', 'accepted', 'sending', 'sent', 'failed',
                                'delivery_unknown', 'offline', 'unavailable'];
    for (const phase of phases) {
        const v = sosButtonView(phase, 0, 'en');
        assert.ok(v.title && v.icon, phase);
        seen.add(v.title + v.icon);
    }
    assert.equal(seen.size, phases.length);
    assert.match(sosButtonView('sent', 0, 'en').detail!, /does not confirm your caregiver has seen it/);
    assert.match(sosButtonView('delivery_unknown', 0, 'en').title, /could not be confirmed/);
    assert.doesNotMatch(sosButtonView('accepted', 0, 'en').title, /sent|Telegram/i);
    assert.match(sosButtonView('offline', 0, 'en').detail!, /No help request was confirmed/);
});

test('cooldown shows remaining time and disables the button', () => {
    const v = sosButtonView('sent', 45, 'en');
    assert.equal(v.cooldown, 'Wait 0:45 before sending another.');
    assert.equal(v.disabled, true);
    assert.match(v.a11yLabel, /available again in 45 seconds/);
    assert.equal(sosButtonView('ready', 0, 'en').disabled, false);
    for (const busy of ['submitting', 'accepted', 'sending'] as const) {
        assert.equal(sosButtonView(busy, 0, 'en').disabled, true);
        assert.equal(sosButtonView(busy, 0, 'en').busy, true);
    }
    assert.equal(sosButtonView('unavailable', 0, 'en').disabled, true);
    assert.equal(sosButtonView('offline', 30, 'en').disabled, false);     // let the user try again
    assert.equal(formatCountdown(61), '1:01');
    // The live region must not change every second (screen readers would announce each one)
    assert.equal(sosButtonView('sent', 45, 'en').liveText, sosButtonView('sent', 44, 'en').liveText);
    assert.match(sosButtonView('sent', 45, 'en').liveText, /already started/);
    assert.doesNotMatch(sosButtonView('failed', 45, 'en').liveText, /\d/);
    assert.equal(formatCountdown(-3), '0:00');
});

test('Arabic labels, RTL and screen-reader text', () => {
    const v = sosButtonView('ready', 0, 'ar');
    assert.equal(v.label, 'طلب مساعدة');
    assert.equal(v.sublabel, 'SOS');
    assert.equal(v.rtl, true);
    assert.match(v.a11yLabel, /^طلب مساعدة/);
    assert.match(v.a11yHint, /تيليجرام/);
    assert.equal(sosButtonView('sent', 0, 'ar').title, 'قبل تيليجرام طلب المساعدة.');
    assert.match(sosButtonView('failed', 20, 'ar').cooldown!, /^انتظر 0:20/);
    assert.deepEqual(rtlText('ar'), { writingDirection: 'rtl', textAlign: 'right' });
    assert.equal(rtlText('en'), null);
    const en = sosButtonView('ready', 0, 'en');
    assert.equal(en.label, 'SOS');
    assert.match(en.a11yLabel, /^SOS, request help/);
    assert.equal(en.sublabel, 'Request help');
});

test('every English string has an Arabic translation', () => {
    for (const key of ['tab', 'ready', 'submitting', 'accepted', 'sent', 'failed', 'delivery_unknown', 'offline',
                       'history', 'historyEmpty', 'historyLoading', 'historyOffline', 'cooldownNotice',
                       'deliveryFailing', 'neverArrived', 'textOnly', 'withPhoto', 'status_delivery_unknown',
                       'source_mobile_app', 'withLocation', 'noLocation', 'locationOff'] as const) {
        assert.notEqual(t('ar', key), t('en', key), key);
        assert.match(t('ar', key), /[؀-ۿ]/, key);
    }
});

// ── History rows ──

const fmt = (d: Date) => d.toISOString().slice(0, 16).replace('T', ' ');

test('history rows show time, source, status and photo/text delivery', () => {
    const row = eventView(event(), 'en', fmt);
    assert.equal(row.time, '2026-09-24 14:35');
    assert.equal(row.source, 'Voice command');
    assert.equal(row.status, 'Accepted by Telegram');
    assert.equal(row.photo, 'Photo sent');
    assert.equal(row.error, null);
    assert.match(row.a11yLabel, /Voice command\. Accepted by Telegram\. Photo sent/);

    const text = eventView(event({ source: 'gpio_button', delivery_kind: 'text_only', photo_available: false }), 'en', fmt);
    assert.equal(text.photo, 'Text only (no photo)');
    assert.equal(text.source, 'Glasses button');

    assert.equal(row.location, null);                                   // older Pi: nothing claimed
    assert.equal(eventView(event({ location_available: true }), 'en', fmt).location, 'Location sent');
    assert.equal(eventView(event({ location_available: false }), 'ar', fmt).location, 'بدون موقع');
});

test('failed and uncertain rows explain safely, in the right language', () => {
    const failed = event({ status: 'failed', delivery_kind: null, error_code: 'chat_forbidden',
                           safe_error_message: 'The caregiver must start the bot first.' });
    assert.equal(eventView(failed, 'en', fmt).error, errorText('chat_forbidden', 'en'));
    assert.match(eventView(failed, 'ar', fmt).error!, /يجب أن يبدأ المحادثة مع البوت/);
    assert.equal(eventView(failed, 'ar', fmt).status, 'فشل');
    const unknown = event({ status: 'delivery_unknown', delivery_kind: null, safe_error_message: null });
    assert.equal(eventView(unknown, 'en', fmt).status, 'Delivery uncertain');
    assert.equal(eventView(unknown, 'en', fmt).error, t('en', 'delivery_unknownDetail'));
    const oddCode = event({ status: 'failed', error_code: 'new_code', safe_error_message: 'Server text.' });
    assert.equal(eventView(oddCode, 'en', fmt).error, 'Server text.');           // unknown code: server text
    assert.equal(eventView(oddCode, 'ar', fmt).error, t('ar', 'failedDetail'));  // never English in Arabic
    assert.equal(eventView(event({ status: 'sending', delivery_kind: null, photo_available: null }), 'en', fmt).photo,
        'Photo: not yet sent');
});
