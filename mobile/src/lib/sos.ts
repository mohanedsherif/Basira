// SOS: API calls, English/Arabic strings and the button/history view model.
// Deliberately free of React Native imports so `npm test` (node --test) can run it directly.
// The Telegram bot token never reaches the phone: the Basira Pi sends the alert.

export type Lang = 'en' | 'ar';
export type DeliveryStatus = 'pending' | 'sending' | 'sent' | 'failed' | 'delivery_unknown';
export type SosSource = 'voice' | 'omi_button' | 'gpio_button' | 'mobile_app';

export type SosEvent = {
    id: string;
    created_at: string;             // ISO 8601, UTC
    updated_at: string;
    source: SosSource | string;
    language: string;
    status: DeliveryStatus;
    photo_available: boolean | null;
    delivery_kind: 'photo' | 'text_only' | null;
    telegram_message_id: number | null;
    attempt_count: number;
    error_code: string | null;
    safe_error_message: string | null;
    photo_error?: string | null;
    location_available?: boolean;   // missing from Pis without location support
};

/** The phone's GPS fix sent with an SOS. Its age, not its time: the phone and Pi clocks may differ. */
export type SosLocation = {
    latitude: number;
    longitude: number;
    accuracy_m: number | null;
    age_seconds: number;
};

/** A last-known fix older than this is not sent: the wearer may be somewhere else by now. */
export const MAX_LOCATION_AGE_MS = 10 * 60 * 1000;

/** expo-location's LocationObject (only the fields used), or null. */
export type PositionFix = { coords: { latitude: number; longitude: number; accuracy: number | null }; timestamp: number };

export function toSosLocation(fix: PositionFix | null | undefined, now = Date.now()): SosLocation | null {
    if (!fix) return null;
    const { latitude, longitude, accuracy } = fix.coords;
    if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) return null;
    const ageMs = Math.max(0, now - fix.timestamp);
    if (!Number.isFinite(ageMs) || ageMs > MAX_LOCATION_AGE_MS) return null;
    return {
        latitude, longitude,
        accuracy_m: accuracy != null && Number.isFinite(accuracy) && accuracy >= 0 ? accuracy : null,
        age_seconds: Math.round(ageMs / 1000),
    };
}

export type SosStatus = {
    enabled: boolean;
    configured: boolean;
    available: boolean;
    unavailable_reason: string | null;
    message: string | null;
    cooldown_active: boolean;
    cooldown_remaining: number;
    delivery_failing?: boolean;
    last_event: SosEvent | null;
};

export type SosTriggerResult = {
    outcome: 'accepted' | 'duplicate' | 'cooldown' | 'unavailable';
    accepted: boolean;
    event_id: string | null;
    status: DeliveryStatus | null;
    cooldown_remaining: number;
    error_code: string | null;
    message: string | null;
    event: SosEvent | null;
};

export type SosHistoryPage = { events: SosEvent[]; next_cursor: number | null };

/** BasiraApi.call: authorised request to the Pi, throws on network errors / wrong pairing code. */
export type Requester = (method: string, path: string, body?: object, timeoutMs?: number)
    => Promise<{ status: number; data: any }>;

/** BasiraApi marks "couldn't reach the Pi" errors with `network: true`. */
export const isNetworkError = (e: unknown) => (e as { network?: boolean } | null)?.network === true;

// ── API ──────────────────────────────────────────────

/** A new key per tap. Retrying the *same* tap with the same key returns the original event. */
export function newIdempotencyKey(now = Date.now(), random = Math.random): string {
    const rand = Math.floor(random() * 0xffffffff).toString(36);
    return `app-${now.toString(36)}-${rand}`.slice(0, 100);
}

/** How long a tap may be retried *automatically* after a network error. Never replayed later. */
export const MAX_TAP_AGE_MS = 10000;

/**
 * A submitted SOS whose outcome the phone doesn't know yet (the answer was lost, or the
 * app closed). Saved before the request is sent, so it survives an app restart.
 */
export type PendingSubmission = { key: string; tappedAt: number };

/** Where the phone keeps its one unresolved submission (lib/pendingSos.ts; in memory in tests). */
export interface PendingStore {
    load(): Promise<PendingSubmission | null>;
    save(p: PendingSubmission): Promise<void>;
    clear(): Promise<void>;
}

export type Lookup =
    | { state: 'arrived'; event: SosEvent }   // the Pi has it: this request is resolved
    | { state: 'never_arrived' }              // the Pi never received it: nothing was sent
    | { state: 'unreachable' };               // can't tell yet

/** Ask the Pi (read-only) whether the request with this key arrived. Never creates an SOS. */
export async function lookupSubmission(request: Requester, key: string): Promise<Lookup> {
    try {
        const { status, data } = await request('GET', `/api/sos/requests/${encodeURIComponent(key)}`, undefined, 6000);
        if (status === 200 && data?.event) return { state: 'arrived', event: data.event };
        if (status === 404) return { state: 'never_arrived' };
        return { state: 'unreachable' };
    } catch (e) {
        if (isNetworkError(e)) return { state: 'unreachable' };
        throw e;
    }
}

/**
 * Settle a saved submission when the Pi is reachable (screen opened, app restarted, reconnect).
 * It is only looked up, never re-sent: an old tap must not become a new alert on reconnect.
 */
export async function reconcilePending(request: Requester, store: PendingStore): Promise<Lookup | null> {
    const pending = await store.load();
    if (!pending) return null;
    const result = await lookupSubmission(request, pending.key);
    if (result.state !== 'unreachable') await store.clear();
    return result;
}

/**
 * The key for a deliberate tap. While an earlier submission is unresolved (its outcome
 * can't be checked), the same key is reused however long ago it was: if that request did
 * arrive, the Pi returns it instead of creating a second SOS. Once it is resolved
 * (arrived or never arrived) a tap is a new request with a new key, and the Pi's
 * cooldown decides whether it is accepted.
 */
export async function keyForTap(request: Requester, store: PendingStore, now = Date.now(),
                                makeKey = newIdempotencyKey): Promise<PendingSubmission> {
    const pending = await store.load();
    if (pending) {
        const result = await lookupSubmission(request, pending.key);
        if (result.state === 'unreachable') return pending;
        await store.clear();
    }
    const fresh = { key: makeKey(now), tappedAt: now };
    await store.save(fresh);                  // saved before sending: survives a lost answer or restart
    return fresh;
}

/** The Pi answered this submission (accepted, duplicate, cooldown or unavailable): it is resolved. */
export async function settleSubmission(store: PendingStore, key: string): Promise<void> {
    const pending = await store.load();
    if (pending?.key === key) await store.clear();
}

export async function triggerSos(request: Requester, language: Lang, idempotencyKey: string,
                                 location: SosLocation | null = null): Promise<SosTriggerResult> {
    const body = { language, idempotency_key: idempotencyKey, ...(location ? { location } : {}) };
    const { status, data } = await request('POST', '/api/sos', body, 15000);
    if ([200, 202, 429, 503].includes(status) && data && typeof data.outcome === 'string') return data;
    throw new Error(data?.error ?? `Error ${status}`);
}

/**
 * Trigger once, and retry the same tap (same idempotency key) only while it is still fresh:
 * a tap is never replayed after the phone was offline for a while.
 */
export async function triggerSosOnce(request: Requester, language: Lang, key: string,
                                     now: () => number = Date.now, maxTapAgeMs = MAX_TAP_AGE_MS,
                                     tappedAt = now(), location: SosLocation | null = null): Promise<SosTriggerResult> {
    try {
        return await triggerSos(request, language, key, location);
    } catch (e) {
        if (!isNetworkError(e) || now() - tappedAt > maxTapAgeMs) throw e;
        return triggerSos(request, language, key, location);
    }
}

export async function fetchSosStatus(request: Requester): Promise<SosStatus> {
    const { status, data } = await request('GET', '/api/sos/status', undefined, 6000);
    if (status !== 200) throw new Error(data?.error ?? `Error ${status}`);
    return data;
}

export async function fetchSosHistory(request: Requester, before?: number | null, limit = 20): Promise<SosHistoryPage> {
    const query = `?limit=${limit}` + (before ? `&before=${before}` : '');
    const { status, data } = await request('GET', `/api/sos/history${query}`);
    if (status !== 200) throw new Error(data?.error ?? `Error ${status}`);
    return data;
}

/** One event (e.g. the tap in progress), or null if the Pi doesn't know it. */
export async function fetchSosEvent(request: Requester, id: string): Promise<SosEvent | null> {
    const { status, data } = await request('GET', `/api/sos/events/${encodeURIComponent(id)}`, undefined, 6000);
    if (status === 404) return null;
    if (status !== 200) throw new Error(data?.error ?? `Error ${status}`);
    return data.event;
}

// ── Strings ──────────────────────────────────────────

const STRINGS = {
    en: {
        tab: 'SOS',
        button: 'SOS',
        buttonSub: 'Request help',
        a11yLabel: 'SOS, request help from your caregiver',
        a11yHint: 'Sends a photo, the time and your location to your caregiver on Telegram. One tap.',
        loading: 'Checking Basira…',
        ready: 'Tap once to alert your caregiver.',
        submitting: 'Sending your request to Basira…',
        submittingDetail: 'Waiting for Basira to confirm.',
        accepted: 'Basira received the help request.',
        acceptedDetail: 'It is getting ready to send it to your caregiver.',
        sending: 'Sending help request…',
        sendingDetail: 'Basira is taking a photo and sending the alert.',
        sent: 'Telegram accepted the help request.',
        sentDetail: 'This does not confirm your caregiver has seen it yet.',
        failed: 'The help request could not be sent.',
        failedDetail: 'Please contact your caregiver another way.',
        delivery_unknown: 'Delivery could not be confirmed.',
        delivery_unknownDetail: 'The alert may or may not have arrived. Please contact your caregiver another way.',
        offline: 'Can\'t reach Basira.',
        offlineDetail: 'No help request was confirmed. Check the WiFi, or contact your caregiver another way.',
        unavailable: 'SOS is not available.',
        unavailableDetail: 'SOS is not set up on Basira (Telegram bot). Contact your caregiver another way.',
        notConfigured: 'Set the Basira address and pairing code in Settings first.',
        cooldown: 'Wait {time} before sending another.',
        cooldownNotice: 'An SOS was already started. Please wait before sending another.',
        neverArrived: 'An earlier SOS tap did not reach Basira, so nothing was sent. Tap SOS again if you still need help.',
        cooldownA11y: 'SOS available again in {seconds} seconds',
        deliveryFailing: 'The last alert did not reach Telegram. Check the Basira internet connection.',
        history: 'SOS history',
        historyEmpty: 'No help requests yet.',
        historyLoading: 'Loading SOS history…',
        historyOffline: 'Can\'t reach Basira. Showing nothing until it is back on the WiFi.',
        loadMore: 'Load older',
        back: 'Back to SOS',
        withPhoto: 'Photo sent',
        textOnly: 'Text only (no photo)',
        photoPending: 'Photo: not yet sent',
        withLocation: 'Location sent',
        noLocation: 'No location',
        locationOff: 'Location is off, so alerts will not say where you are. Allow location for Basira in the phone settings.',
        status_pending: 'Waiting to send',
        status_sending: 'Sending',
        status_sent: 'Accepted by Telegram',
        status_failed: 'Failed',
        status_delivery_unknown: 'Delivery uncertain',
        source_voice: 'Voice command',
        source_omi_button: 'Omi button',
        source_gpio_button: 'Glasses button',
        source_mobile_app: 'Mobile app',
        notAcknowledged: 'Telegram accepting a message does not mean the caregiver read it.',
    },
    ar: {
        tab: 'طلب مساعدة',
        button: 'طلب مساعدة',
        buttonSub: 'SOS',
        a11yLabel: 'طلب مساعدة، أرسل تنبيهًا للشخص المسؤول عن مساعدتك',
        a11yHint: 'يرسل صورة والوقت وموقعك للشخص المسؤول عن مساعدتك عبر تيليجرام. ضغطة واحدة.',
        loading: 'جاري التحقق من بصيرة…',
        ready: 'اضغط مرة واحدة لتنبيه الشخص المسؤول عن مساعدتك.',
        submitting: 'جاري إرسال طلبك إلى بصيرة…',
        submittingDetail: 'في انتظار تأكيد بصيرة.',
        accepted: 'استلمت بصيرة طلب المساعدة.',
        acceptedDetail: 'تستعد لإرساله إلى الشخص المسؤول عن مساعدتك.',
        sending: 'جاري إرسال طلب المساعدة…',
        sendingDetail: 'بصيرة تلتقط صورة وترسل التنبيه.',
        sent: 'قبل تيليجرام طلب المساعدة.',
        sentDetail: 'هذا لا يؤكد أن الشخص المسؤول قد رآه بعد.',
        failed: 'تعذر إرسال طلب المساعدة.',
        failedDetail: 'حاول التواصل مع الشخص المسؤول عن مساعدتك بطريقة أخرى.',
        delivery_unknown: 'تعذر التأكد من وصول طلب المساعدة.',
        delivery_unknownDetail: 'ربما وصل التنبيه وربما لا. حاول التواصل مع الشخص المسؤول عن مساعدتك بطريقة أخرى.',
        offline: 'تعذر الاتصال ببصيرة.',
        offlineDetail: 'لم يتم تأكيد أي طلب مساعدة. تحقق من الواي فاي أو تواصل مع الشخص المسؤول بطريقة أخرى.',
        unavailable: 'طلب المساعدة غير متاح.',
        unavailableDetail: 'خدمة طلب المساعدة غير مُعدة على بصيرة (بوت تيليجرام). تواصل مع الشخص المسؤول بطريقة أخرى.',
        notConfigured: 'أدخل عنوان بصيرة ورمز الاقتران في الإعدادات أولًا.',
        cooldown: 'انتظر {time} قبل إرسال طلب آخر.',
        cooldownNotice: 'تم بدء طلب مساعدة بالفعل. انتظر قبل إرسال طلب آخر.',
        neverArrived: 'طلب مساعدة سابق لم يصل إلى بصيرة، لذلك لم يُرسل شيء. اضغط مرة أخرى إذا كنت ما زلت بحاجة للمساعدة.',
        cooldownA11y: 'طلب المساعدة متاح مرة أخرى بعد {seconds} ثانية',
        deliveryFailing: 'آخر تنبيه لم يصل إلى تيليجرام. تحقق من اتصال بصيرة بالإنترنت.',
        history: 'سجل طلبات المساعدة',
        historyEmpty: 'لا توجد طلبات مساعدة بعد.',
        historyLoading: 'جاري تحميل سجل طلبات المساعدة…',
        historyOffline: 'تعذر الاتصال ببصيرة. سيظهر السجل عند عودتها إلى الواي فاي.',
        loadMore: 'عرض الأقدم',
        back: 'العودة لطلب المساعدة',
        withPhoto: 'تم إرسال صورة',
        textOnly: 'نص فقط (بدون صورة)',
        photoPending: 'الصورة: لم تُرسل بعد',
        withLocation: 'تم إرسال الموقع',
        noLocation: 'بدون موقع',
        locationOff: 'خدمة الموقع متوقفة، لذلك لن توضح التنبيهات مكانك. اسمح لتطبيق بصيرة باستخدام الموقع من إعدادات الهاتف.',
        status_pending: 'في انتظار الإرسال',
        status_sending: 'جاري الإرسال',
        status_sent: 'قبله تيليجرام',
        status_failed: 'فشل',
        status_delivery_unknown: 'الوصول غير مؤكد',
        source_voice: 'أمر صوتي',
        source_omi_button: 'زر Omi',
        source_gpio_button: 'زر النظارة',
        source_mobile_app: 'تطبيق الهاتف',
        notAcknowledged: 'قبول تيليجرام للرسالة لا يعني أن الشخص المسؤول قرأها.',
    },
} as const;

export type StringKey = keyof typeof STRINGS.en;

export function t(lang: Lang, key: StringKey, vars: Record<string, string | number> = {}): string {
    let s: string = STRINGS[lang][key] ?? STRINGS.en[key];
    for (const [k, v] of Object.entries(vars)) s = s.replace(`{${k}}`, String(v));
    return s;
}

/** Safe explanations for the server's error codes (src/basira/sos/messages.py SAFE_ERRORS). */
const ERRORS: Record<string, { en: string; ar: string }> = {
    invalid_credentials: { en: 'The Telegram bot token was rejected. Check the Basira setup.',
                           ar: 'رفض تيليجرام رمز البوت. تحقق من إعداد بصيرة.' },
    chat_not_found:      { en: 'The caregiver chat was not found. Check the Basira setup.',
                           ar: 'لم يتم العثور على محادثة الشخص المسؤول. تحقق من إعداد بصيرة.' },
    chat_forbidden:      { en: 'The bot cannot message the caregiver. The caregiver must start the bot first.',
                           ar: 'لا يستطيع البوت مراسلة الشخص المسؤول. يجب أن يبدأ المحادثة مع البوت أولًا.' },
    rate_limited:        { en: 'Telegram asked Basira to slow down and the retries ran out.',
                           ar: 'طلب تيليجرام من بصيرة الإبطاء ونفدت المحاولات.' },
    network_error:       { en: 'Basira could not reach Telegram. Check the internet connection.',
                           ar: 'تعذر على بصيرة الوصول إلى تيليجرام. تحقق من اتصال الإنترنت.' },
    timeout:             { en: 'Telegram did not answer in time. The alert may or may not have arrived.',
                           ar: 'لم يرد تيليجرام في الوقت المحدد. ربما وصل التنبيه وربما لا.' },
    connection_lost:     { en: 'The connection dropped while sending. The alert may or may not have arrived.',
                           ar: 'انقطع الاتصال أثناء الإرسال. ربما وصل التنبيه وربما لا.' },
    provider_error:      { en: 'Telegram reported a server error. The alert may or may not have arrived.',
                           ar: 'أبلغ تيليجرام عن خطأ في الخادم. ربما وصل التنبيه وربما لا.' },
    invalid_response:    { en: 'Telegram gave an unexpected answer. The alert may or may not have arrived.',
                           ar: 'رد تيليجرام بإجابة غير متوقعة. ربما وصل التنبيه وربما لا.' },
    bad_request:         { en: 'Telegram rejected the alert.', ar: 'رفض تيليجرام التنبيه.' },
    interrupted:         { en: 'Basira stopped before this alert was sent.',
                           ar: 'توقفت بصيرة قبل إرسال هذا التنبيه.' },
    interrupted_sending: { en: 'Basira stopped while sending. The alert may or may not have arrived.',
                           ar: 'توقفت بصيرة أثناء الإرسال. ربما وصل التنبيه وربما لا.' },
    expired:             { en: 'Not sent: it was too old to send as a current request.',
                           ar: 'لم يُرسل: أصبح قديمًا جدًا لإرساله كطلب حالي.' },
    sos_unconfigured:    { en: 'SOS is not set up on Basira.', ar: 'خدمة طلب المساعدة غير مُعدة على بصيرة.' },
    sos_disabled:        { en: 'SOS is turned off on Basira.', ar: 'خدمة طلب المساعدة متوقفة على بصيرة.' },
    internal_error:      { en: 'Basira hit an unexpected error while sending.',
                           ar: 'حدث خطأ غير متوقع في بصيرة أثناء الإرسال.' },
};

export function errorText(code: string | null | undefined, lang: Lang): string | null {
    return code && ERRORS[code] ? ERRORS[code][lang] : null;
}

export const isRTL = (lang: Lang) => lang === 'ar';

/** Text style for right-to-left Arabic (the rest of the app is left-to-right). */
export const rtlText = (lang: Lang) =>
    isRTL(lang) ? { writingDirection: 'rtl' as const, textAlign: 'right' as const } : null;

export function formatCountdown(seconds: number): string {
    const s = Math.max(0, Math.ceil(seconds));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// ── Button view model ────────────────────────────────

export type SosPhase =
    | 'loading' | 'offline' | 'unavailable' | 'ready'
    | 'submitting'          // the tap is on its way to the Pi
    | 'accepted'            // the Pi stored it ("pending"); delivery not started
    | 'sending'             // the Pi is taking the photo / talking to Telegram
    | 'sent' | 'failed' | 'delivery_unknown';
export type Tone = 'danger' | 'progress' | 'success' | 'warning' | 'muted';

/** Show the last event's outcome on the SOS screen for this long after it happened. */
export const RECENT_EVENT_MS = 10 * 60 * 1000;

export function sosPhase(status: SosStatus | null, opts: { inFlight: boolean; offline: boolean; now: number }): SosPhase {
    if (opts.inFlight) return 'submitting';
    if (opts.offline) return 'offline';
    if (!status) return 'loading';
    if (!status.available) return 'unavailable';
    const ev = status.last_event;
    if (ev && opts.now - Date.parse(ev.created_at) < RECENT_EVENT_MS) {
        return ev.status === 'pending' ? 'accepted' : ev.status;
    }
    return 'ready';
}

const PHASE_VIEW: Record<SosPhase, { icon: string; tone: Tone; title: StringKey; detail?: StringKey }> = {
    loading:          { icon: '…',  tone: 'muted',    title: 'loading' },
    offline:          { icon: '📵', tone: 'warning',  title: 'offline', detail: 'offlineDetail' },
    unavailable:      { icon: '🚫', tone: 'muted',    title: 'unavailable', detail: 'unavailableDetail' },
    ready:            { icon: '🆘', tone: 'danger',   title: 'ready' },
    submitting:       { icon: '📤', tone: 'progress', title: 'submitting', detail: 'submittingDetail' },
    accepted:         { icon: '📥', tone: 'progress', title: 'accepted', detail: 'acceptedDetail' },
    sending:          { icon: '⏳', tone: 'progress', title: 'sending', detail: 'sendingDetail' },
    sent:             { icon: '✅', tone: 'success',  title: 'sent', detail: 'sentDetail' },
    failed:           { icon: '⚠️', tone: 'warning',  title: 'failed', detail: 'failedDetail' },
    delivery_unknown: { icon: '❓', tone: 'warning',  title: 'delivery_unknown', detail: 'delivery_unknownDetail' },
};

const BUSY: SosPhase[] = ['submitting', 'accepted', 'sending'];

export type SosButtonView = {
    label: string;
    sublabel: string;
    icon: string;
    tone: Tone;
    title: string;
    detail: string | null;
    cooldown: string | null;
    /** For the screen reader's live region: changes with the state, never every second. */
    liveText: string;
    busy: boolean;
    disabled: boolean;
    a11yLabel: string;
    a11yHint: string;
    rtl: boolean;
};

export function sosButtonView(phase: SosPhase, cooldownRemaining: number, lang: Lang): SosButtonView {
    const v = PHASE_VIEW[phase];
    const waiting = cooldownRemaining > 0 && phase !== 'unavailable' && phase !== 'offline';
    const cooldown = waiting ? t(lang, 'cooldown', { time: formatCountdown(cooldownRemaining) }) : null;
    const busy = BUSY.includes(phase);
    const disabled = phase === 'loading' || phase === 'unavailable' || busy || waiting;
    const title = t(lang, v.title);
    const detail = v.detail ? t(lang, v.detail) : null;
    const liveText = [title, detail, waiting ? t(lang, 'cooldownNotice') : null].filter(Boolean).join(' ');
    return {
        label: t(lang, 'button'),
        sublabel: t(lang, 'buttonSub'),
        icon: v.icon,
        tone: v.tone,
        title,
        detail,
        cooldown,
        liveText,
        busy,
        disabled,
        a11yLabel: `${t(lang, 'a11yLabel')}. ${liveText}` +
            (waiting ? ` ${t(lang, 'cooldownA11y', { seconds: Math.ceil(cooldownRemaining) })}` : ''),
        a11yHint: t(lang, 'a11yHint'),
        rtl: isRTL(lang),
    };
}

// ── History ──────────────────────────────────────────

export type SosEventView = {
    time: string;
    source: string;
    status: string;
    icon: string;
    photo: string;
    location: string | null;        // null when the Pi doesn't report it
    error: string | null;
    a11yLabel: string;
};

const STATUS_ICON: Record<DeliveryStatus, string> = {
    pending: '⏳', sending: '⏳', sent: '✅', failed: '⚠️', delivery_unknown: '❓',
};

export function eventView(ev: SosEvent, lang: Lang, formatTime: (d: Date) => string): SosEventView {
    const time = formatTime(new Date(ev.created_at));
    const sourceKey = `source_${ev.source}` as StringKey;
    const source = sourceKey in STRINGS.en ? t(lang, sourceKey) : String(ev.source);
    const statusKey = `status_${ev.status}` as StringKey;
    const status = statusKey in STRINGS.en ? t(lang, statusKey) : String(ev.status);
    const photo = ev.delivery_kind === 'photo' ? t(lang, 'withPhoto')
        : ev.delivery_kind === 'text_only' || ev.photo_available === false ? t(lang, 'textOnly')
        : t(lang, 'photoPending');
    const location = ev.location_available === undefined ? null
        : t(lang, ev.location_available ? 'withLocation' : 'noLocation');
    // Localised explanation by error code; the server's English text is only a fallback
    const error = ev.status === 'failed' || ev.status === 'delivery_unknown'
        ? errorText(ev.error_code, lang)
            ?? (lang === 'en' ? ev.safe_error_message : null)
            ?? t(lang, ev.status === 'failed' ? 'failedDetail' : 'delivery_unknownDetail')
        : null;
    return {
        time, source, status, icon: STATUS_ICON[ev.status] ?? '•', photo, location, error,
        a11yLabel: [time, source, status, photo, location, error].filter(Boolean).join('. '),
    };
}
