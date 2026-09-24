// Web only (Chrome): connect straight to Omi Glass like the omiGlass app, take a photo,
// and save the face in it to Basira. On phones the glasses connect to the Pi instead.
import * as React from 'react';
import { FlatList, Image, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { RoundButton } from '../components/RoundButton';
import { GlassPhoto, toBase64, useGlassPhotos, useOmiGlass } from '../lib/omiGlass';
import { useSettings } from '../lib/SettingsContext';
import { Theme } from '../lib/theme';

export default function GlassesScreen() {
    const { api } = useSettings();
    const { device, connect, error } = useOmiGlass();
    const { photos, takePhoto, error: cameraError } = useGlassPhotos(device);
    const [selected, setSelected] = React.useState<GlassPhoto | null>(null);
    const [name, setName] = React.useState('');
    const [notice, setNotice] = React.useState<{ ok: boolean; text: string } | null>(null);

    const save = React.useCallback(async () => {
        if (!selected) return;
        if (!name.trim()) {
            setNotice({ ok: false, text: 'Type the person\'s name first.' });
            return;
        }
        try {
            const result = await api.addFace(name.trim(), toBase64(selected.data));
            setNotice({ ok: result.ok, text: result.ok ? `Saved ${name.trim()}.` : result.message });
            if (result.ok) {
                setName('');
                setSelected(null);
            }
        } catch (e: any) {
            setNotice({ ok: false, text: e.message });
        }
    }, [api, name, selected]);

    if (!device) {
        return (
            <View style={styles.center}>
                <Text style={styles.help}>
                    Connect this browser directly to Omi Glass (Chrome with Bluetooth).
                    Disconnect the glasses from the Pi first — Bluetooth allows one connection.
                </Text>
                <RoundButton title="Connect to Omi Glass" action={connect} style={{ marginTop: 20 }} />
                {error && <Text style={[styles.notice, { color: Theme.warning }]}>{error}</Text>}
            </View>
        );
    }

    return (
        <View style={{ flex: 1, padding: 12 }}>
            <RoundButton title="Take photo with glasses" action={takePhoto} />
            {cameraError && <Text style={[styles.notice, { color: Theme.warning }]}>{cameraError}</Text>}
            {selected && (
                <View style={styles.card}>
                    <Text style={styles.help}>Save the face in the selected photo as:</Text>
                    <TextInput style={styles.input} value={name} onChangeText={setName}
                               placeholder="Name" placeholderTextColor={Theme.textSecondary} />
                    <RoundButton title="Save face to Basira" size="normal" action={save} style={{ marginTop: 10 }} />
                </View>
            )}
            {notice && <Text style={[styles.notice, { color: notice.ok ? Theme.success : Theme.warning }]}>{notice.text}</Text>}
            <FlatList
                data={photos}
                numColumns={3}
                keyExtractor={(p) => String(p.timestamp)}
                renderItem={({ item }) => (
                    <Pressable onPress={() => setSelected(item)} style={styles.cell}
                               accessibilityLabel={`Photo from ${new Date(item.timestamp).toLocaleTimeString()}`}>
                        <Image source={{ uri: 'data:image/jpeg;base64,' + toBase64(item.data) }}
                               style={[styles.photo, selected === item && styles.selected]} />
                    </Pressable>
                )}
            />
        </View>
    );
}

const styles = StyleSheet.create({
    center: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: 24 },
    help: { color: Theme.textSecondary, fontSize: 15, lineHeight: 21, textAlign: 'center' },
    card: { marginTop: 12, padding: 12, borderRadius: 10, backgroundColor: Theme.surface },
    input: { backgroundColor: Theme.background, color: Theme.text, fontSize: 17, borderRadius: 8, padding: 10, marginTop: 8 },
    notice: { fontSize: 15, marginTop: 10 },
    cell: { width: '33.33%', aspectRatio: 1, padding: 2, marginTop: 8 },
    photo: { width: '100%', height: '100%', borderRadius: 5 },
    selected: { borderWidth: 3, borderColor: Theme.success },
});
