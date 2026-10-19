// The phone's location for an SOS (the Basira Pi has no GPS). Getting it must never stop
// or noticeably delay the alert: every failure returns null and the SOS goes without it.
import * as Location from 'expo-location';
import { MAX_LOCATION_AGE_MS, SosLocation, toSosLocation } from './sos';

/** Use a last-known fix at once when it is this recent; otherwise try for a fresh one. */
const RECENT_FIX_MS = 60 * 1000;
/** Longest the SOS waits for a fresh fix before sending with the last-known one (or none). */
export const LOCATION_WAIT_MS = 3000;

/**
 * Ask for location access ahead of time (when the SOS screen opens), so no permission
 * dialog appears in the middle of an emergency. Returns whether access is granted.
 */
export async function prepareLocation(): Promise<boolean> {
    try {
        let perm = await Location.getForegroundPermissionsAsync();
        if (perm.status === 'undetermined' && perm.canAskAgain) {
            perm = await Location.requestForegroundPermissionsAsync();
        }
        return perm.status === 'granted';
    } catch {
        return false;
    }
}

const lastKnown = (maxAge: number) =>
    Location.getLastKnownPositionAsync({ maxAge }).catch(() => null);

/** The location to send with an SOS tap, or null. Never prompts for permission. */
export async function locationForSos(waitMs = LOCATION_WAIT_MS): Promise<SosLocation | null> {
    try {
        if ((await Location.getForegroundPermissionsAsync()).status !== 'granted') return null;
        const recent = toSosLocation(await lastKnown(RECENT_FIX_MS));
        if (recent) return recent;
        let timer: ReturnType<typeof setTimeout> | undefined;
        const fresh = await Promise.race([
            Location.getCurrentPositionAsync({ accuracy: Location.Accuracy.High }).catch(() => null),
            new Promise<null>((resolve) => { timer = setTimeout(() => resolve(null), waitMs); }),
        ]);
        clearTimeout(timer);
        return toSosLocation(fresh) ?? toSosLocation(await lastKnown(MAX_LOCATION_AGE_MS));
    } catch {
        return null;
    }
}
