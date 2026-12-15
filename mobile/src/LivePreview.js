// Live camera preview with the detector's boxes drawn over the picture. Mounted only while the user
// has switched the preview on and the glasses answer (DiagnosticsPanel); unmounting stops the loop
// and cancels the request in flight. Core React Native components only, so it runs in Expo Go
// (Android, iOS) and in Expo Web. The session logic (what is shown, what is live) is in preview.js.
//
// No flicker: a new frame is first decoded in a hidden <Image> on top of the visible one, and only
// when it has loaded does it become the visible frame. The element is keyed by the phone's own
// sequence number, so the element that decoded the picture is the one that becomes visible (never
// decoded twice), and a frame id reused by restarted glasses is still a new element. The boxes are
// switched at the same moment, so the boxes on screen always belong to the picture on screen.
//
// Images are data: URIs from memory. They are not written to the app's files; the operating
// system's image decoder may keep decoded pictures in its in-memory cache while the app runs.

import { useEffect, useRef, useState } from 'react';
import { AppState, Image, StyleSheet, Text, View } from 'react-native';

import { createPreviewSession, imageUri, previewCaption, previewLayout } from './preview';

const PRIORITY_COLOR = { danger: '#ef4444', high: '#f97316', medium: '#facc15', low: '#22c55e' };
const BADGE = {
  live: ['LIVE', '#15803d'],
  paused: ['PAUSED', '#b45309'],
  not_live: ['NOT LIVE', '#b91c1c'],
  waiting: ['NOT LIVE', '#475569'],
  off: ['OFF', '#475569'],
  background: ['PAUSED', '#475569'],
};
export const LABEL_REFRESH_MS = 500;    // re-check "live" even when no answer arrives

export default function LivePreview({ client, fps, width }) {
  // Only an app in the foreground ('active') asks for pictures; 'inactive' and 'background' do not.
  const [appState, setAppState] = useState(AppState.currentState);
  const [, setVersion] = useState(0);
  const sessionRef = useRef(null);
  const appActive = appState === 'active';

  useEffect(() => {
    const subscription = AppState.addEventListener('change', setAppState);
    return () => subscription.remove();
  }, []);

  useEffect(() => {
    if (!client || !appActive) return undefined;
    const bump = () => setVersion((v) => v + 1);
    const session = createPreviewSession({
      fetchFrame: (query, signal) => client.preview({ ...query, signal }),
      fps,
      onChange: bump,
    });
    sessionRef.current = session;
    session.start();
    const ticker = setInterval(bump, LABEL_REFRESH_MS);
    bump();
    return () => {
      clearInterval(ticker);
      session.stop();
      if (sessionRef.current === session) sessionRef.current = null;
    };
  }, [client, fps, appActive]);

  const session = sessionRef.current;
  const view = session && appActive
    ? session.view()
    : { shown: null, pending: null, status: appActive ? 'waiting' : 'background', live: false, ageS: null,
      message: appActive ? null : 'Preview paused while the app is not in the foreground.' };
  const { shown, pending } = view;
  const layout = previewLayout(shown ?? pending, width);
  const boxes = shown ? layout.boxes : [];
  const height = layout.height || (width ? (width * 3) / 4 : 180);
  const [badgeText, badgeColor] = BADGE[view.status] ?? BADGE.not_live;

  return (
    <View>
      <View
        accessibilityLabel={shown
          ? `Camera preview, ${badgeText.toLowerCase()}, ${shown.objects?.length ?? 0} objects`
          : 'Camera preview, no picture'}
        style={[styles.frame, { height }, shown && !view.live && styles.dimmed]}
        testID="live-preview-frame"
      >
        {[shown, pending].filter(Boolean).map((r) => (
          <Image
            key={`frame-${r.seq}`}
            testID={r === shown ? 'preview-image-shown' : 'preview-image-pending'}
            fadeDuration={0}
            resizeMode="stretch"
            source={{ uri: imageUri(r) }}
            style={[StyleSheet.absoluteFill, r === shown ? null : styles.hidden]}
            onLoad={r === shown ? undefined : () => session?.loaded(r.seq)}
            onError={r === shown ? undefined : () => session?.decodeFailed(r.seq)}
          />
        ))}
        {boxes.map((b) => (
          <View
            key={b.key}
            testID="preview-box"
            style={[styles.box, {
              left: b.left, top: b.top, width: b.width, height: b.height,
              borderColor: PRIORITY_COLOR[b.priority] ?? '#94a3b8',
              borderStyle: b.experimental ? 'dashed' : 'solid',
            }]}
          />
        ))}
        {boxes.map((b) => (
          <Text
            key={`${b.key}-label`}
            numberOfLines={1}
            style={[styles.boxLabel, { left: b.left, top: b.top >= 16 ? b.top - 16 : b.top + 2 }]}
          >
            {b.experimental ? `? ${b.label}` : b.label}
          </Text>
        ))}
        {!shown ? <Text style={styles.placeholder}>{view.message ?? 'Waiting for the first camera frame…'}</Text> : null}
        <Text testID="preview-badge" style={[styles.badge, { backgroundColor: badgeColor }]}>{badgeText}</Text>
      </View>
      {shown ? <Text style={styles.muted}>{previewCaption(shown, fps, view.ageS)}</Text> : null}
      {view.message && shown ? <Text style={styles.warning}>{view.message}</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  frame: { backgroundColor: '#020617', borderRadius: 6, marginVertical: 8, overflow: 'hidden', justifyContent: 'center' },
  dimmed: { opacity: 0.45 },
  hidden: { opacity: 0 },
  box: { position: 'absolute', borderWidth: 2 },
  boxLabel: { position: 'absolute', color: '#fff', fontSize: 10, backgroundColor: 'rgba(0,0,0,0.7)', paddingHorizontal: 2 },
  badge: { position: 'absolute', right: 6, top: 6, color: '#fff', fontSize: 11, fontWeight: '800', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 4 },
  placeholder: { color: '#94a3b8', fontSize: 12, textAlign: 'center', padding: 12 },
  muted: { color: '#94a3b8', fontSize: 12 },
  warning: { color: '#fbbf24', fontSize: 12, fontWeight: '600' },
});
