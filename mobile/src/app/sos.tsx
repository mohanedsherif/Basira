// SOS: one deliberate tap asks the Basira Pi to send a photo + time to the caregiver on Telegram.
// No confirmation dialog; the server's 60 s cooldown and idempotency keys prevent duplicates.
// "Accepted" (the Pi stored the request) is never shown as "sent": that needs Telegram's answer.
import * as React from 'react';
import { ActivityIndicator, Pressable, ScrollView, StyleSheet, Text, Vibration, View } from 'react-native';
import { Tabs, useFocusEffect, useRouter } from 'expo-router';
import { RoundButton } from '../components/RoundButton';
import { useSettings } from '../lib/SettingsContext';
import {
    fetchSosStatus, isNetworkError, keyForTap, MAX_TAP_AGE_MS, reconcilePending, rtlText as rtl,
    settleSubmission, sosButtonView, sosPhase, SosStatus, t, Tone, triggerSosOnce,
} from '../lib/sos';
import { locationForSos, prepareLocation } from '../lib/location';
import { pendingSosStore } from '../lib/pendingSos';
import { Theme } from '../lib/theme';

const TONE_COLORS: Record<Tone, { bg: string; fg: string }> = {
    danger:   { bg: Theme.warning, fg: '#fff' },
    progress: { bg: Theme.surface, fg: Theme.text },
    success:  { bg: Theme.surface, fg: Theme.success },
    warning:  { bg: Theme.surface, fg: Theme.warning },
    muted:    { bg: Theme.surface, fg: Theme.textSecondary },
};

export default function SosScreen() {
    const { api, loaded, settings } = useSettings();
    const lang = settings.language;
    const router = useRouter();
    const [status, setStatus] = React.useState<SosStatus | null>(null);
    const [offline, setOffline] = React.useState(false);
    const [inFlight, setInFlight] = React.useState(false);
    const [error, setError] = React.useState<string | null>(null);
    const [cooldown, setCooldown] = React.useState(0);
    const [now, setNow] = React.useState(() => Date.now());
    const [locationOn, setLocationOn] = React.useState(true);
    const latestApi = React.useRef(api);
    React.useEffect(() => { latestApi.current = api; }, [api]);

    // Ask for location now, not on the tap: no permission dialog in the middle of an emergency
    useFocusEffect(React.useCallback(() => { prepareLocation().then(setLocationOn); }, []));

    const refresh = React.useCallback(async () => {
        if (!api.configured) return;
        try {
            const s = await fetchSosStatus(api.call);
            if (latestApi.current !== api) return;
            setStatus(s);
            setCooldown(s.cooldown_remaining);
            setOffline(false);
            // A submission whose answer was lost (or the app was closed): look it up, never resend it
            const settled = await reconcilePending(api.call, pendingSosStore);
            if (settled?.state === 'never_arrived') setError(t(lang, 'neverArrived'));
        } catch (e: any) {
            if (latestApi.current !== api) return;
            if (isNetworkError(e)) setOffline(true);
            else setError(e.message);
        }
    }, [api, lang]);

    const pending = status?.last_event?.status === 'pending' || status?.last_event?.status === 'sending';
    // Polling: every 3 s while an alert is being delivered or in cooldown, else every 15 s
    const fastPoll = pending || cooldown > 0;

    // Poll the Pi while this screen is open: fast while an alert is being delivered or in cooldown
    useFocusEffect(React.useCallback(() => {
        refresh();
        const id = setInterval(refresh, fastPoll ? 3000 : 15000);
        return () => clearInterval(id);
    }, [refresh, fastPoll]));

    // Local 1 s countdown between polls
    React.useEffect(() => {
        const id = setInterval(() => {
            setNow(Date.now());
            setCooldown((c) => Math.max(0, c - 1));
        }, 1000);
        return () => clearInterval(id);
    }, []);

    const trigger = React.useCallback(async () => {
        if (inFlight) return;                        // one tap = one request
        setInFlight(true);
        setError(null);
        Vibration.vibrate(60);                       // haptic confirmation of the tap (no-op on web)
        try {
            // The location (at most a few seconds) is looked up while the key is prepared
            const located = locationForSos();
            // Same key as an earlier submission whose outcome is still unknown, else a new one
            const tap = await keyForTap(api.call, pendingSosStore);
            const location = await located;
            const result = await triggerSosOnce(api.call, lang, tap.key, Date.now, MAX_TAP_AGE_MS, tap.tappedAt,
                                                location);
            await settleSubmission(pendingSosStore, tap.key);
            setOffline(false);
            setCooldown(result.cooldown_remaining);
            if (result.outcome === 'unavailable') setError(t(lang, 'unavailableDetail'));
        } catch (e: any) {
            // Never queued for later: an old tap must not fire after a long time offline. The
            // submission stays saved; the next tap reuses its key until its outcome is known.
            if (isNetworkError(e)) setOffline(true);
            else setError(e.message);
        } finally {
            setInFlight(false);
            refresh();
        }
    }, [api, inFlight, lang, refresh]);

    const title = <Tabs.Screen options={{ title: t(lang, 'tab') }} />;

    if (loaded && !api.configured) {
        return (
            <View style={styles.center}>
                {title}
                <Text style={[styles.help, rtl(lang)]}>{t(lang, 'notConfigured')}</Text>
                <RoundButton title="Open settings" onPress={() => router.push('/settings')} style={{ marginTop: 20 }} />
            </View>
        );
    }

    const phase = sosPhase(status, { inFlight, offline, now });
    const view = sosButtonView(phase, cooldown, lang);
    const colors = TONE_COLORS[view.tone];

    return (
        <ScrollView contentContainerStyle={[styles.container, view.rtl && { direction: 'rtl' }]}>
            {title}
            <Pressable
                onPress={trigger}
                disabled={view.disabled}
                accessibilityRole="button"
                accessibilityLabel={view.a11yLabel}
                accessibilityHint={view.a11yHint}
                accessibilityState={{ disabled: view.disabled, busy: view.busy }}
                style={({ pressed }) => [
                    styles.sos,
                    { backgroundColor: view.disabled ? Theme.surface : Theme.warning, opacity: pressed ? 0.8 : 1 },
                ]}
            >
                {view.busy
                    ? <ActivityIndicator color={Theme.text} size="large" />
                    : <Text style={styles.sosIcon} importantForAccessibility="no">{view.icon}</Text>}
                <Text style={styles.sosLabel}>{view.label}</Text>
                <Text style={styles.sosSub}>{view.sublabel}</Text>
            </Pressable>

            <View style={[styles.status, { backgroundColor: colors.bg }]}>
                {/* Live region: announced when the state changes, never on each countdown second */}
                <View accessible accessibilityLiveRegion="polite" accessibilityLabel={view.liveText}>
                    <Text style={[styles.statusTitle, { color: colors.fg }, rtl(lang)]}>
                        {view.icon}  {view.title}
                    </Text>
                    {view.detail && <Text style={[styles.statusDetail, rtl(lang)]}>{view.detail}</Text>}
                </View>
                {view.cooldown && <Text style={[styles.cooldown, rtl(lang)]}>⏱ {view.cooldown}</Text>}
                {status?.delivery_failing && phase === 'ready' && (
                    <Text style={[styles.statusDetail, { color: Theme.warning }, rtl(lang)]}>
                        ⚠️ {t(lang, 'deliveryFailing')}
                    </Text>
                )}
                {error && <Text style={[styles.statusDetail, { color: Theme.warning }, rtl(lang)]}>{error}</Text>}
                {!locationOn && (
                    <Text style={[styles.statusDetail, { color: Theme.warning }, rtl(lang)]}>
                        📍 {t(lang, 'locationOff')}
                    </Text>
                )}
            </View>

            <RoundButton title={t(lang, 'history')} size="normal" display="inverted"
                         onPress={() => router.push('/sos-history')} style={{ marginTop: 24 }} />
        </ScrollView>
    );
}

const styles = StyleSheet.create({
    center: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: 24 },
    container: { padding: 20, alignItems: 'stretch' },
    help: { color: Theme.textSecondary, fontSize: 16, lineHeight: 22, textAlign: 'center' },
    sos: {
        alignSelf: 'center', width: 240, height: 240, borderRadius: 120, marginTop: 12,
        alignItems: 'center', justifyContent: 'center', borderWidth: 4, borderColor: '#fff',
    },
    sosIcon: { fontSize: 48 },
    sosLabel: { color: '#fff', fontSize: 34, fontWeight: '800', marginTop: 4 },
    sosSub: { color: '#fff', fontSize: 18, fontWeight: '600', marginTop: 2 },
    status: { marginTop: 24, borderRadius: 12, padding: 16 },
    statusTitle: { fontSize: 20, fontWeight: '700' },
    statusDetail: { color: Theme.text, fontSize: 16, lineHeight: 22, marginTop: 6 },
    cooldown: { color: Theme.text, fontSize: 18, fontWeight: '600', marginTop: 10 },
});
