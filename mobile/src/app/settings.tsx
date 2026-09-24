import * as React from 'react';
import { KeyboardAvoidingView, Platform, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { RoundButton } from '../components/RoundButton';
import { BasiraApi } from '../lib/api';
import { useSettings } from '../lib/SettingsContext';
import type { Lang } from '../lib/sos';
import { Theme } from '../lib/theme';

export default function SettingsScreen() {
    const { loaded } = useSettings();
    // Build the form only once saved settings are loaded, so it starts with them
    return loaded ? <SettingsForm /> : null;
}

function SettingsForm() {
    const { settings, update } = useSettings();
    const [address, setAddress] = React.useState(settings.address);
    const [code, setCode] = React.useState(settings.code);
    const [status, setStatus] = React.useState<{ ok: boolean; text: string } | null>(null);

    const saveAndTest = React.useCallback(async () => {
        const next = { ...settings, address: address.trim(), code: code.trim().toUpperCase() };
        await update(next);
        try {
            const info = await new BasiraApi(next).info();
            setStatus({
                ok: true,
                text: `Connected to Basira. ${info.faces} people saved. ` +
                      (info.camera ? 'Glasses camera is on.' : 'Glasses camera is off.'),
            });
        } catch (e: any) {
            setStatus({ ok: false, text: e.message });
        }
    }, [address, code, settings, update]);

    const setLanguage = React.useCallback((language: Lang) => update({ ...settings, language }), [settings, update]);

    return (
        <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
            <ScrollView contentContainerStyle={styles.container} keyboardShouldPersistTaps="handled">
                <Text style={styles.help}>
                    Connect this phone to the Basira glasses (Raspberry Pi or laptop) on the same WiFi.
                    On the Pi, run{'\n'}
                    <Text style={styles.mono}>python -m basira.api.mobile</Text>{'\n'}
                    to see its address and pairing code. They are also printed when Basira starts.
                </Text>

                <Text style={styles.label}>Address</Text>
                <TextInput
                    style={styles.input}
                    value={address}
                    onChangeText={setAddress}
                    placeholder="192.168.1.20:8080"
                    placeholderTextColor={Theme.textSecondary}
                    autoCapitalize="none"
                    autoCorrect={false}
                    keyboardType="url"
                    accessibilityLabel="Basira address"
                />

                <Text style={styles.label}>Pairing code</Text>
                <TextInput
                    style={styles.input}
                    value={code}
                    onChangeText={setCode}
                    placeholder="ABCD2345"
                    placeholderTextColor={Theme.textSecondary}
                    autoCapitalize="characters"
                    autoCorrect={false}
                    accessibilityLabel="Pairing code"
                />

                <RoundButton title="Save and test" action={saveAndTest} style={{ marginTop: 24 }} />

                <Text style={styles.label}>SOS language · لغة طلب المساعدة</Text>
                <View style={styles.row} accessibilityRole="radiogroup">
                    {(['en', 'ar'] as const).map((lang) => (
                        <RoundButton key={lang} size="normal" style={{ flex: 1 }}
                                     title={(settings.language === lang ? '✓ ' : '') + (lang === 'en' ? 'English' : 'العربية')}
                                     display={settings.language === lang ? 'default' : 'inverted'}
                                     onPress={() => setLanguage(lang)} />
                    ))}
                </View>

                {status && (
                    <View style={[styles.status, { borderColor: status.ok ? Theme.success : Theme.warning }]}
                          accessibilityLiveRegion="polite">
                        <Text style={{ color: status.ok ? Theme.success : Theme.warning, fontSize: 16 }}>
                            {status.text}
                        </Text>
                    </View>
                )}
            </ScrollView>
        </KeyboardAvoidingView>
    );
}

const styles = StyleSheet.create({
    container: { padding: 20 },
    help: { color: Theme.textSecondary, fontSize: 15, lineHeight: 22, marginBottom: 12 },
    mono: { color: Theme.text, fontFamily: Platform.select({ ios: 'Menlo', default: 'monospace' }) },
    label: { color: Theme.text, fontSize: 16, fontWeight: '600', marginTop: 16, marginBottom: 6 },
    input: {
        backgroundColor: Theme.surface, color: Theme.text, fontSize: 18,
        borderRadius: 10, paddingHorizontal: 14, paddingVertical: 12,
    },
    status: { marginTop: 20, borderWidth: 1, borderRadius: 10, padding: 14 },
    row: { flexDirection: 'row', gap: 10 },
});
