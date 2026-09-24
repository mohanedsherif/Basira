// The one SOS submission whose outcome is still unknown, kept across app restarts.
// SecureStore on phones; localStorage on web (like lib/settings.ts).
import { Platform } from 'react-native';
import * as SecureStore from 'expo-secure-store';
import type { PendingStore, PendingSubmission } from './sos';

const KEY = 'basira.sos.pending';

async function read(): Promise<string | null> {
    return Platform.OS === 'web' ? globalThis.localStorage?.getItem(KEY) ?? null : SecureStore.getItemAsync(KEY);
}

export const pendingSosStore: PendingStore = {
    async load() {
        try {
            const raw = await read();
            const p = raw ? JSON.parse(raw) as PendingSubmission : null;
            return p && typeof p.key === 'string' && typeof p.tappedAt === 'number' ? p : null;
        } catch {
            return null;
        }
    },
    async save(p) {
        const raw = JSON.stringify(p);
        if (Platform.OS === 'web') globalThis.localStorage?.setItem(KEY, raw);
        else await SecureStore.setItemAsync(KEY, raw);
    },
    async clear() {
        if (Platform.OS === 'web') globalThis.localStorage?.removeItem(KEY);
        else await SecureStore.deleteItemAsync(KEY);
    },
};
