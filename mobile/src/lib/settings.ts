// Pi address + pairing code. SecureStore on phones; localStorage on web (SecureStore has no web support).
import { Platform } from 'react-native';
import * as SecureStore from 'expo-secure-store';

export type Settings = { address: string; code: string };

const KEY = 'basira.settings';
const DEFAULTS: Settings = { address: '', code: '' };

export async function loadSettings(): Promise<Settings> {
    try {
        const raw = Platform.OS === 'web'
            ? globalThis.localStorage?.getItem(KEY) ?? null
            : await SecureStore.getItemAsync(KEY);
        return raw ? { ...DEFAULTS, ...JSON.parse(raw) } : DEFAULTS;
    } catch {
        return DEFAULTS;
    }
}

export async function saveSettings(settings: Settings): Promise<void> {
    const raw = JSON.stringify(settings);
    if (Platform.OS === 'web') {
        globalThis.localStorage?.setItem(KEY, raw);
    } else {
        await SecureStore.setItemAsync(KEY, raw);
    }
}

/** "192.168.1.20" or "basira.local:8080" → "http://192.168.1.20:8080" */
export function normalizeAddress(address: string): string {
    let a = address.trim().replace(/\/+$/, '');
    if (!a) return '';
    if (!/^https?:\/\//i.test(a)) a = 'http://' + a;
    if (!/:\d+$/.test(a.replace(/^https?:\/\//i, ''))) a += ':8080';
    return a;
}
