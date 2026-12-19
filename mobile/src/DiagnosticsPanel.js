// Demonstration view: what the glasses' AI is doing right now, from GET /diagnostics.
// By default no video reaches the phone; the boxes are drawn from the coordinates of the last
// processed frame. The optional live preview (off until switched on, never remembered) shows the
// camera picture of that frame with its boxes, from GET /preview (LivePreview.js).
// Nothing is animated, estimated or simulated here, and old data is labelled as old.
// Uses only core React Native components (no Expo APIs).

import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Switch, Text, View } from 'react-native';

import LivePreview from './LivePreview';
import { startPolling } from './poller';
import { DEFAULT_PREVIEW_FPS, PREVIEW_DEFAULT_ENABLED, PREVIEW_FPS_OPTIONS, previewAvailability } from './preview';
import {
  DIAGNOSTICS_POLL_MS,
  alertRows,
  boxLayout,
  detectorRows,
  frameState,
  modeBadge,
  objectRows,
  performanceRows,
  voiceRows,
} from './diagnostics';

const PRIORITY_COLOR = { danger: '#ef4444', high: '#f97316', medium: '#facc15', low: '#22c55e' };

function Rows({ rows }) {
  return rows.map(([name, value]) => (
    <View key={name + value} style={styles.kv}>
      <Text style={styles.k}>{name}</Text>
      <Text style={styles.v}>{String(value)}</Text>
    </View>
  ));
}

export default function DiagnosticsPanel({ client }) {
  const [diag, setDiag] = useState(null);
  const [error, setError] = useState('');
  const [failures, setFailures] = useState(0);      // diagnostics answers lost in a row
  const [width, setWidth] = useState(0);
  // Off by default and kept only while this view is open: privacy, Wi-Fi and battery.
  const [previewOn, setPreviewOn] = useState(PREVIEW_DEFAULT_ENABLED);
  const [previewFps, setPreviewFps] = useState(DEFAULT_PREVIEW_FPS);

  // A new connection (other glasses, new pairing) starts with the preview off again.
  useEffect(() => {
    setPreviewOn(PREVIEW_DEFAULT_ENABLED);
    setDiag(null);
    setError('');
    setFailures(0);
  }, [client]);

  useEffect(() => {
    if (!client) return undefined;
    const poller = startPolling({
      tick: () => client.diagnostics(),
      onSuccess: (body) => { setDiag(body); setError(''); setFailures(0); },
      onFailure: (e, inARow) => {
        setFailures(inARow);
        setError(e.status === 404
          ? 'These glasses run an older BASIRA without the diagnostics view.'
          : `No answer from the glasses: ${e.message}. Values below are NOT current.`);
      },
      intervalMs: DIAGNOSTICS_POLL_MS,
    });
    return () => poller.stop();
  }, [client]);

  if (!diag) {
    return <Text style={styles.muted}>{error || 'Waiting for the first diagnostics answer…'}</Text>;
  }

  const badge = modeBadge(diag);
  const frame = frameState(diag);
  const layout = boxLayout(diag, width);
  // available | disabled (glasses opt-out) | unsupported (older glasses) | disconnected.
  const preview = previewAvailability({ client, diag, error, failures });
  const previewAllowed = preview.kind === 'available';
  // Mounted only while switched on AND the glasses answer: a disconnection unmounts LivePreview,
  // which stops its requests, so no old picture stays on screen as if it were live.
  const previewShown = previewOn && previewAllowed;

  return (
    <View>
      <View accessibilityLabel={`Source: ${badge.mode}. ${badge.detail}`} style={[styles.badge, styles[badge.style]]}>
        <Text style={styles.badgeMode}>{badge.mode}</Text>
        <Text style={styles.badgeDetail}>{badge.detail}</Text>
      </View>
      {error ? <Text style={styles.error}>{error}</Text> : null}
      <Text style={[styles.muted, frame.stale && styles.error]}>{frame.text}</Text>

      <View style={styles.previewRow}>
        <Text style={styles.previewLabel}>Live camera preview</Text>
        <Switch
          accessibilityLabel="Live camera preview"
          accessibilityHint="Sends camera pictures from the glasses to this phone while on"
          testID="preview-switch"
          disabled={!previewAllowed}
          onValueChange={setPreviewOn}
          value={previewShown}
        />
      </View>
      {!previewAllowed ? (
        <Text style={styles.muted} testID="preview-availability">{preview.message}</Text>
      ) : null}
      {previewShown ? (
        <View style={styles.fpsRow}>
          {PREVIEW_FPS_OPTIONS.map((fps) => (
            <Pressable
              key={fps}
              accessibilityRole="button"
              accessibilityState={{ selected: previewFps === fps }}
              testID={`preview-fps-${fps}`}
              onPress={() => setPreviewFps(fps)}
              style={[styles.fpsChip, previewFps === fps && styles.fpsChipOn]}
            >
              <Text style={styles.fpsText}>{fps} FPS</Text>
            </Pressable>
          ))}
        </View>
      ) : null}

      {/* Both views measure the same container width, so the boxes use the same scale. */}
      <View onLayout={(e) => setWidth(e.nativeEvent.layout.width)}>
        {previewShown
          ? <LivePreview client={client} fps={previewFps} width={width} />
          : null}
      </View>
      {previewShown ? (
        <Text style={styles.muted}>
          Live preview ON: camera pictures are sent from the glasses to this phone over the Wi-Fi, shown, and not
          saved. It pauses while the photographs for a reading are taken and sent, and when the app is in the background. Turn it off when not needed.
        </Text>
      ) : null}

      {previewShown ? null : (
      <View
        style={[styles.frame, { height: layout.height || 120 }, frame.stale && styles.frameStale]}
      >
        {layout.boxes.map((b) => (
          <View
            key={b.key}
            style={[styles.box, {
              left: b.left, top: b.top, width: b.width, height: b.height,
              borderColor: PRIORITY_COLOR[b.priority] ?? '#94a3b8',
              borderStyle: b.experimental ? 'dashed' : 'solid',
            }]}
          />
        ))}
        {/* Labels are siblings of the boxes, so a narrow box never wraps its label. They sit just
            above the box, or inside its top edge when the box touches the top of the frame. */}
        {layout.boxes.map((b) => (
          <Text
            key={`${b.key}-label`}
            numberOfLines={1}
            style={[styles.boxLabel, { left: b.left, top: b.top >= 16 ? b.top - 16 : b.top + 2 }]}
          >
            {b.experimental ? `? ${b.label}` : b.label}
          </Text>
        ))}
      </View>
      )}
      {previewShown ? (
        <Text style={styles.muted}>Dashed = experimental model.</Text>
      ) : (
        <Text style={styles.muted}>Box positions only: preview off, no video is sent to the phone. Dashed = experimental model.</Text>
      )}

      <Text style={styles.heading}>Objects in the last frame</Text>
      {objectRows(diag).length === 0 ? (
        <Text style={styles.muted}>No object detected in this frame. This does not mean the path is clear.</Text>
      ) : objectRows(diag).map((o) => (
        <View key={o.key} style={styles.row}>
          <Text style={styles.rowTitle}>{o.title} · {o.track}</Text>
          <Text style={[styles.tag, o.experimental && styles.tagExperimental]}>{o.tag}</Text>
          <Text style={styles.muted}>{o.detail}</Text>
        </View>
      ))}

      <Text style={styles.heading}>Warnings and why they fired</Text>
      {alertRows(diag).length === 0 ? <Text style={styles.muted}>No warning spoken yet.</Text> : alertRows(diag).map((a) => (
        <View key={a.key} style={styles.row}>
          <Text style={styles.rowTitle}>{a.risk} · {a.text}</Text>
          <Text style={styles.muted}>{[a.when, a.track, a.experimental ? 'EXPERIMENTAL' : null].filter(Boolean).join(' · ')}</Text>
          <Text style={styles.reason}>Reason: {a.reason}</Text>
        </View>
      ))}

      <Text style={styles.heading}>Models</Text>
      <Rows rows={detectorRows(diag)} />
      <Text style={styles.heading}>Measured performance</Text>
      <Rows rows={performanceRows(diag)} />
      <Text style={styles.heading}>Voice assistant (English)</Text>
      <Rows rows={voiceRows(diag)} />
    </View>
  );
}

const styles = StyleSheet.create({
  badge: { borderRadius: 10, padding: 10, marginBottom: 8 },
  live: { backgroundColor: '#14532d' },
  notLive: { backgroundColor: '#7c2d12' },
  badgeMode: { color: '#fff', fontSize: 22, fontWeight: '800', letterSpacing: 2 },
  badgeDetail: { color: '#f8fafc', fontSize: 13 },
  frame: { backgroundColor: '#020617', borderRadius: 6, marginVertical: 8, overflow: 'hidden' },
  frameStale: { opacity: 0.4 },
  box: { position: 'absolute', borderWidth: 2 },
  boxLabel: { position: 'absolute', color: '#fff', fontSize: 10, backgroundColor: 'rgba(0,0,0,0.7)', paddingHorizontal: 2 },
  heading: { color: '#e2e8f0', fontWeight: '700', fontSize: 15, marginTop: 14, marginBottom: 4 },
  row: { borderBottomColor: '#1e293b', borderBottomWidth: 1, paddingVertical: 6 },
  rowTitle: { color: '#f8fafc', fontWeight: '600' },
  tag: { color: '#86efac', fontSize: 11, fontWeight: '700' },
  tagExperimental: { color: '#fbbf24' },
  reason: { color: '#cbd5e1', fontSize: 12 },
  muted: { color: '#94a3b8', fontSize: 12 },
  previewRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginTop: 8 },
  previewLabel: { color: '#e2e8f0', fontWeight: '700', fontSize: 14 },
  fpsRow: { flexDirection: 'row', gap: 8, marginTop: 6 },
  fpsChip: { borderColor: '#334155', borderRadius: 14, borderWidth: 1, paddingHorizontal: 12, paddingVertical: 4 },
  fpsChipOn: { backgroundColor: '#1d4ed8', borderColor: '#1d4ed8' },
  fpsText: { color: '#f8fafc', fontSize: 12, fontWeight: '600' },
  error: { color: '#fca5a5', fontSize: 12, fontWeight: '600' },
  kv: { flexDirection: 'row', justifyContent: 'space-between', paddingVertical: 3, gap: 8 },
  k: { color: '#94a3b8', fontSize: 12, flexShrink: 0, maxWidth: '45%' },
  v: { color: '#f8fafc', fontSize: 12, flexShrink: 1, textAlign: 'right' },
});
