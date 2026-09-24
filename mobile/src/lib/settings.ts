// Pi address + pairing code + app language. SecureStore on phones; localStorage on web (SecureStore has no web support).
import { Platform } from 'react-native';
import * as SecureStore from 'expo-secure-store';
import type { Lang } from './sos';

export type Settings = { address: string; code: string; language: Lang };

const KEY = 'basira.settings';
export const DEFAULT_SETTINGS: Settings = { address: '', code: '', language: 'en' };
const DEFAULTS = DEFAULT_SETTINGS;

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

/** "192.168.1.20" or "basira.local:8080/" → "http://192.168.1.20:8080" (any path is dropped) */
export function normalizeAddress(address: string): string {
    // No URL(): React Native's URL doesn't implement .port
    const m = address.trim().match(/^(https?:\/\/)?([^/?#]*)/i);
    const host = m?.[2] ?? '';
    if (!host) return '';
    const scheme = (m?.[1] ?? 'http://').toLowerCase();
    return scheme + host + (/:\d+$/.test(host) ? '' : ':8080');
}
