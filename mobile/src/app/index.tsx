import * as React from 'react';
import {
    Alert, FlatList, Image, KeyboardAvoidingView, Platform, RefreshControl,
    StyleSheet, Text, TextInput, View,
} from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { RoundButton } from '../components/RoundButton';
import { Person } from '../lib/api';
import { getPhoto, PhotoSource } from '../lib/photo';
import { useSettings } from '../lib/SettingsContext';
import { Theme } from '../lib/theme';

type Notice = { ok: boolean; text: string } | null;

function confirm(title: string, message: string): Promise<boolean> {
    if (Platform.OS === 'web') return Promise.resolve(globalThis.confirm?.(`${title}\n${message}`) ?? false);
    return new Promise((resolve) => Alert.alert(title, message, [
        { text: 'Cancel', style: 'cancel', onPress: () => resolve(false) },
        { text: 'Delete', style: 'destructive', onPress: () => resolve(true) },
    ]));
}

export default function FacesScreen() {
    const { api, loaded } = useSettings();
    const router = useRouter();
    const [people, setPeople] = React.useState<Person[]>([]);
    const [refreshing, setRefreshing] = React.useState(false);
    const [name, setName] = React.useState('');
    const [busy, setBusy] = React.useState(false);
    const [notice, setNotice] = React.useState<Notice>(null);
    const [photoVersion, setPhotoVersion] = React.useState(0);   // bust image cache after changes
    const latestApi = React.useRef(api);                          // ignore answers from an old address
    React.useEffect(() => { latestApi.current = api; }, [api]);

    const refresh = React.useCallback(async () => {
        if (!api.configured) return;
        setRefreshing(true);
        try {
            const list = await api.people();
            if (latestApi.current === api) setPeople(list);
        } catch (e: any) {
            if (latestApi.current === api) setNotice({ ok: false, text: e.message });
        } finally {
            setRefreshing(false);
        }
    }, [api]);

    useFocusEffect(React.useCallback(() => {
        refresh();
    }, [refresh]));

    const save = React.useCallback(async (how: PhotoSource | 'glasses') => {
        const trimmed = name.trim();
        if (!trimmed) {
            setNotice({ ok: false, text: 'Type the person\'s name first.' });
            return;
        }
        setBusy(true);
        setNotice(null);
        try {
            let result;
            if (how === 'glasses') {
                result = await api.captureFace(trimmed);
            } else {
                const photo = await getPhoto(how);
                if (!photo) return;                         // cancelled
                result = await api.addFace(trimmed, photo);
            }
            setNotice({ ok: result.ok, text: result.ok ? `Saved ${trimmed}.` : result.message });
            if (result.ok) {
                setName('');
                setPhotoVersion((v) => v + 1);
                refresh();
            }
        } catch (e: any) {
            setNotice({ ok: false, text: e.message });
        } finally {
            setBusy(false);
        }
    }, [api, name, refresh]);

    const remove = React.useCallback(async (person: Person) => {
        if (!await confirm(`Delete ${person.name}?`, 'Basira will no longer recognise this person.')) return;
        try {
            await api.removeFace(person.name);
            setNotice({ ok: true, text: `Deleted ${person.name}.` });
            refresh();
        } catch (e: any) {
            setNotice({ ok: false, text: e.message });
        }
    }, [api, refresh]);

    if (loaded && !api.configured) {
        return (
            <View style={styles.center}>
                <Text style={styles.title}>Connect to Basira</Text>
                <Text style={styles.help}>Enter the address and pairing code of your Basira glasses.</Text>
                <RoundButton title="Open settings" onPress={() => router.push('/settings')} style={{ marginTop: 20 }} />
            </View>
        );
    }

    const header = (
        <View style={styles.card}>
            <Text style={styles.title}>Add a person</Text>
            <Text style={styles.help}>
                Use a clear, front-facing photo with only this person. Add 2–3 photos of each
                person for better recognition.
            </Text>
            <TextInput
                style={styles.input}
                value={name}
                onChangeText={setName}
                placeholder="Name (e.g. Ahmed or أحمد)"
                placeholderTextColor={Theme.textSecondary}
                maxLength={40}
                accessibilityLabel="Person's name"
            />
            <View style={styles.row}>
                <RoundButton title="Take photo" size="normal" disabled={busy} onPress={() => save('camera')} style={styles.flex} />
                <RoundButton title="Choose photo" size="normal" disabled={busy} onPress={() => save('library')} style={styles.flex} />
            </View>
            <RoundButton title="Use what the glasses see now" size="normal" display="inverted"
                         loading={busy} onPress={() => save('glasses')} style={{ marginTop: 10 }} />
            {notice && (
                <Text style={[styles.notice, { color: notice.ok ? Theme.success : Theme.warning }]}
                      accessibilityLiveRegion="polite">
                    {notice.text}
                </Text>
            )}
            <Text style={[styles.title, { marginTop: 24 }]}>
                People Basira knows ({people.length})
            </Text>
        </View>
    );

    return (
        <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
            <FlatList
                data={people}
                keyExtractor={(p) => p.name}
                ListHeaderComponent={header}
                keyboardShouldPersistTaps="handled"
                refreshControl={<RefreshControl refreshing={refreshing} onRefresh={refresh} tintColor={Theme.text} />}
                ListEmptyComponent={<Text style={[styles.help, { paddingHorizontal: 20 }]}>No one saved yet.</Text>}
                renderItem={({ item }) => (
                    <View style={styles.person} accessible accessibilityLabel={`${item.name}, ${item.samples} photos`}>
                        <Image
                            source={api.photoSource(item.name, photoVersion)}
                            style={styles.thumb}
                            accessibilityIgnoresInvertColors
                        />
                        <View style={styles.flex}>
                            <Text style={styles.personName}>{item.name}</Text>
                            <Text style={styles.help}>{item.samples} photo{item.samples === 1 ? '' : 's'}</Text>
                        </View>
                        <RoundButton title="Add photo" size="small" display="inverted" onPress={() => setName(item.name)} />
                        <RoundButton title="Delete" size="small" display="danger" onPress={() => remove(item)} style={{ marginLeft: 8 }} />
                    </View>
                )}
            />
        </KeyboardAvoidingView>
    );
}

const styles = StyleSheet.create({
    center: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: 24 },
    card: { padding: 20 },
    title: { color: Theme.text, fontSize: 20, fontWeight: '700' },
    help: { color: Theme.textSecondary, fontSize: 14, lineHeight: 20, marginTop: 6 },
    input: {
        backgroundColor: Theme.surface, color: Theme.text, fontSize: 18, borderRadius: 10,
        paddingHorizontal: 14, paddingVertical: 12, marginTop: 14,
    },
    row: { flexDirection: 'row', gap: 10, marginTop: 14 },
    flex: { flex: 1 },
    notice: { fontSize: 16, marginTop: 14 },
    person: {
        flexDirection: 'row', alignItems: 'center', gap: 12,
        paddingHorizontal: 20, paddingVertical: 10,
        borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: Theme.divider,
    },
    thumb: { width: 56, height: 56, borderRadius: 28, backgroundColor: Theme.surface },
    personName: { color: Theme.text, fontSize: 18, fontWeight: '600' },
});
