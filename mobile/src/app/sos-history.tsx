// SOS history: every help request, newest first, with how it was delivered.
import * as React from 'react';
import { FlatList, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { Tabs, useFocusEffect, useRouter } from 'expo-router';
import { RoundButton } from '../components/RoundButton';
import { useSettings } from '../lib/SettingsContext';
import { eventView, fetchSosHistory, isNetworkError, isRTL, rtlText as rtl, SosEvent, t } from '../lib/sos';
import { Theme } from '../lib/theme';

export default function SosHistoryScreen() {
    const { api, settings } = useSettings();
    const lang = settings.language;
    const router = useRouter();
    const [events, setEvents] = React.useState<SosEvent[]>([]);
    const [cursor, setCursor] = React.useState<number | null>(null);
    const [refreshing, setRefreshing] = React.useState(false);
    const [loaded, setLoaded] = React.useState(false);
    const [error, setError] = React.useState<string | null>(null);

    const load = React.useCallback(async (before?: number | null) => {
        if (!api.configured) {
            setError(t(lang, 'notConfigured'));
            return;
        }
        setRefreshing(true);
        try {
            const page = await fetchSosHistory(api.call, before);
            setEvents((prev) => (before ? [...prev, ...page.events] : page.events));
            setCursor(page.next_cursor);
            setError(null);
            setLoaded(true);
        } catch (e: any) {
            setError(isNetworkError(e) ? t(lang, 'historyOffline') : e.message);
        } finally {
            setRefreshing(false);
        }
    }, [api, lang]);

    useFocusEffect(React.useCallback(() => { load(); }, [load]));

    const formatTime = React.useCallback((d: Date) => d.toLocaleString(lang === 'ar' ? 'ar-EG' : undefined, {
        dateStyle: 'medium', timeStyle: 'short',
    }), [lang]);

    return (
        <View style={{ flex: 1 }}>
            <Tabs.Screen options={{ title: t(lang, 'history') }} />
            <FlatList
                data={events}
                keyExtractor={(e) => e.id}
                contentContainerStyle={[{ padding: 16 }, isRTL(lang) && { direction: 'rtl' }]}
                refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => load()} tintColor={Theme.text} />}
                ListHeaderComponent={
                    <View>
                        <RoundButton title={t(lang, 'back')} size="normal" display="inverted"
                                     onPress={() => router.push('/sos')} />
                        <Text style={[styles.note, rtl(lang)]}>{t(lang, 'notAcknowledged')}</Text>
                        {error && <Text style={[styles.error, rtl(lang)]} accessibilityLiveRegion="polite">{error}</Text>}
                    </View>
                }
                ListEmptyComponent={error ? null
                    : <Text style={[styles.note, rtl(lang)]}>
                        {loaded && !refreshing ? t(lang, 'historyEmpty') : t(lang, 'historyLoading')}
                    </Text>}
                renderItem={({ item }) => {
                    const v = eventView(item, lang, formatTime);
                    return (
                        <View style={styles.row} accessible accessibilityLabel={v.a11yLabel}>
                            <Text style={[styles.time, rtl(lang)]}>{v.icon}  {v.time}</Text>
                            <Text style={[styles.line, rtl(lang)]}>{v.status} · {v.source}</Text>
                            <Text style={[styles.sub, rtl(lang)]}>{v.photo}</Text>
                            {v.location && <Text style={[styles.sub, rtl(lang)]}>{v.location}</Text>}
                            {v.error && <Text style={[styles.sub, { color: Theme.warning }, rtl(lang)]}>{v.error}</Text>}
                        </View>
                    );
                }}
                ListFooterComponent={cursor
                    ? <RoundButton title={t(lang, 'loadMore')} size="normal" display="inverted"
                                   onPress={() => load(cursor)} style={{ marginTop: 12 }} />
                    : null}
            />
        </View>
    );
}

const styles = StyleSheet.create({
    note: { color: Theme.textSecondary, fontSize: 14, lineHeight: 20, marginTop: 12 },
    error: { color: Theme.warning, fontSize: 15, marginTop: 10 },
    row: { paddingVertical: 12, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: Theme.divider },
    time: { color: Theme.text, fontSize: 17, fontWeight: '600' },
    line: { color: Theme.text, fontSize: 15, marginTop: 4 },
    sub: { color: Theme.textSecondary, fontSize: 14, marginTop: 2 },
});
