import * as React from 'react';
import { Platform } from 'react-native';
import { Tabs } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { SettingsProvider } from '../lib/SettingsContext';
import { Theme } from '../lib/theme';

// Direct Omi Glass connection uses Web Bluetooth (from omiGlass), so it only exists on web.
const hasWebBluetooth = Platform.OS === 'web' && typeof navigator !== 'undefined' && 'bluetooth' in navigator;

// The app opens on SOS so help is always one tap away
export const unstable_settings = { initialRouteName: 'sos' };

export default function Layout() {
    return (
        <SettingsProvider>
            <StatusBar style="light" />
            <Tabs
                screenOptions={{
                    headerStyle: { backgroundColor: Theme.background },
                    headerTintColor: Theme.text,
                    tabBarStyle: { backgroundColor: Theme.background, borderTopColor: Theme.divider },
                    tabBarActiveTintColor: Theme.accent,
                    tabBarInactiveTintColor: Theme.textSecondary,
                    tabBarIcon: () => null,
                    tabBarIconStyle: { display: 'none' },
                    tabBarLabelStyle: { fontSize: 15, fontWeight: '600' },
                    sceneStyle: { backgroundColor: Theme.background },
                }}
            >
                <Tabs.Screen name="sos" options={{ title: 'SOS', tabBarAccessibilityLabel: 'SOS, طلب مساعدة' }} />
                <Tabs.Screen name="index" options={{ title: 'Faces' }} />
                <Tabs.Screen name="glasses" options={{ title: 'Glasses', href: hasWebBluetooth ? undefined : null }} />
                <Tabs.Screen name="settings" options={{ title: 'Settings' }} />
                <Tabs.Screen name="sos-history" options={{ title: 'SOS history', href: null }} />
            </Tabs>
        </SettingsProvider>
    );
}
