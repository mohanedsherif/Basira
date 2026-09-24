import * as React from 'react';
import { BasiraApi } from './api';
import { DEFAULT_SETTINGS, loadSettings, saveSettings, Settings } from './settings';

type Ctx = {
    settings: Settings;
    api: BasiraApi;
    loaded: boolean;
    update: (s: Settings) => Promise<void>;
};

const SettingsContext = React.createContext<Ctx | null>(null);

export function SettingsProvider(props: { children: React.ReactNode }) {
    const [settings, setSettings] = React.useState<Settings>(DEFAULT_SETTINGS);
    const [loaded, setLoaded] = React.useState(false);

    React.useEffect(() => {
        loadSettings().then((s) => {
            setSettings(s);
            setLoaded(true);
        });
    }, []);

    const update = React.useCallback(async (s: Settings) => {
        await saveSettings(s);
        setSettings(s);
    }, []);

    const api = React.useMemo(() => new BasiraApi(settings), [settings]);

    return (
        <SettingsContext.Provider value={{ settings, api, loaded, update }}>
            {props.children}
        </SettingsContext.Provider>
    );
}

export function useSettings(): Ctx {
    const ctx = React.useContext(SettingsContext);
    if (!ctx) throw new Error('useSettings outside SettingsProvider');
    return ctx;
}
