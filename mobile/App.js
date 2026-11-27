import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { StatusBar } from 'expo-status-bar';
import { AppState, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import * as SecureStore from 'expo-secure-store';

import {
  TERMINAL_SOS_STATES,
  createClient,
  describeSosStatus,
  newRequestId,
  normaliseBaseUrl,
  pairWithCode,
} from './src/api';
import { startPolling } from './src/poller';
import {
  audioStatus,
  canCancelSos,
  cancelErrorMessage,
  connectionErrorMessage,
  connectionState,
  sosHistoryRows,
} from './src/status';
import { markTiming } from './src/devTiming';

const LANGUAGES = ['en', 'ar', 'both'];
const LANGUAGE_NAMES = { en: 'English', ar: 'Arabic', both: 'Both' };
const LEVEL_STYLE = { danger: 'danger', high: 'warning', medium: 'warning', low: 'safe' };

function ControlButton({ label, hint, onPress, disabled = false }) {
  return (
    <TouchableOpacity
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityHint={hint}
      accessibilityState={{ disabled }}
      disabled={disabled}
      onPress={onPress}
      style={[styles.controlButton, disabled && styles.controlButtonOff]}
    >
      <Text style={styles.controlText}>{label}</Text>
    </TouchableOpacity>
  );
}

function ConnectionForm({ address, code, token, onChangeAddress, onChangeCode, onChangeToken, onConnect, error, busy }) {
  return (
    <View style={styles.section}>
      <Text style={styles.sectionTitle}>Connect to the glasses</Text>
      <Text style={styles.detectionDetail}>
        On the glasses run pair_phone.sh, then enter the address and the 6-digit code it shows.
        Use a home network or your phone's hotspot only.
      </Text>
      <TextInput
        accessibilityLabel="Glasses address"
        autoCapitalize="none"
        autoCorrect={false}
        onChangeText={onChangeAddress}
        placeholder="Address, for example 192.168.1.20"
        placeholderTextColor="#9eb2bf"
        style={styles.input}
        value={address}
      />
      <TextInput
        accessibilityLabel="Pairing code"
        keyboardType="number-pad"
        maxLength={7}
        onChangeText={onChangeCode}
        placeholder="Pairing code (6 digits)"
        placeholderTextColor="#9eb2bf"
        style={styles.input}
        value={code}
      />
      <TextInput
        accessibilityLabel="API token, only if you have no pairing code"
        autoCapitalize="none"
        autoCorrect={false}
        onChangeText={onChangeToken}
        placeholder="Or the API token"
        placeholderTextColor="#9eb2bf"
        secureTextEntry
        style={styles.input}
        value={token}
      />
      {error ? <Text accessibilityLiveRegion="polite" style={styles.errorText}>{error}</Text> : null}
      <ControlButton disabled={busy} label={busy ? 'Connecting...' : 'Connect'} onPress={onConnect} />
    </View>
  );
}

function Screen() {
  const [address, setAddress] = useState('');
  const [token, setToken] = useState('');
  const [code, setCode] = useState('');
  const [connection, setConnection] = useState(null);
  const [online, setOnline] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState(null);
  const [boxes, setBoxes] = useState([]);
  const [alerts, setAlerts] = useState([]);
  const [faces, setFaces] = useState([]);
  const [sosEvent, setSosEvent] = useState(null);
  const [sosBusy, setSosBusy] = useState(false);
  const [sosEvents, setSosEvents] = useState([]);
  const [sosNotice, setSosNotice] = useState('');
  const [restoring, setRestoring] = useState(true);   // reading the saved connection
  const [answered, setAnswered] = useState(false);    // the current client has had a reply or a failure
  const [connecting, setConnecting] = useState(false);
  const pendingRequest = useRef(null);
  const connectingRef = useRef(false);

  useEffect(() => { markTiming('first render'); }, []);

  const client = useMemo(
    () => (connection ? createClient(connection) : null),
    [connection],
  );

  useEffect(() => {
    (async () => {
      const [savedAddress, savedToken] = await Promise.all([
        SecureStore.getItemAsync('basira.address'),
        SecureStore.getItemAsync('basira.token'),
      ]);
      if (savedAddress) setAddress(savedAddress);
      if (savedToken) setToken(savedToken);
      if (savedAddress && savedToken) {
        setConnection({ baseUrl: normaliseBaseUrl(savedAddress), token: savedToken });
      }
    })()
      .catch(() => setError('Could not read the saved connection.'))
      .finally(() => {
        setRestoring(false);
        markTiming('saved connection read');
      });
  }, []);

  const connect = useCallback(async () => {
    if (connectingRef.current) return;     // a pairing code works once: never send it twice
    connectingRef.current = true;
    setConnecting(true);
    try {
      let next;
      if (code.trim()) {
        next = await pairWithCode({ address, code });
      } else {
        const baseUrl = normaliseBaseUrl(address);
        if (!baseUrl || !token) {
          setError('Enter the address and the pairing code from the glasses.');
          return;
        }
        next = { baseUrl, token };
      }
      await createClient(next).status();
      await SecureStore.setItemAsync('basira.address', address.trim());
      await SecureStore.setItemAsync('basira.token', next.token);
      setCode('');
      setToken(next.token);
      setError('');
      setConnection(next);
    } catch (e) {
      setError(e.status === 401 ? 'The API token was rejected.' : e.message);
    } finally {
      connectingRef.current = false;
      setConnecting(false);
    }
  }, [address, code, token]);

  useEffect(() => {
    if (!client) return undefined;
    let facesLoaded = false;
    setAnswered(false);
    setOnline(false);
    const started = Date.now();

    const poller = startPolling({
      tick: async () => {
        const [nextStatus, nextDetections, nextSos] = await Promise.all([
          client.status(), client.detections(), client.sosList(),
        ]);
        return { nextStatus, nextDetections, nextSos };
      },
      onSuccess: ({ nextStatus, nextDetections, nextSos }) => {
        if (!facesLoaded) {
          markTiming(`first answer from the glasses (${Date.now() - started} ms after connecting)`);
          facesLoaded = true;            // also retried after the glasses come back
          client.faces().then((body) => setFaces(body.faces)).catch(() => { facesLoaded = false; });
        }
        setStatus(nextStatus);
        setBoxes(nextDetections.boxes);
        setAlerts(nextDetections.alerts);
        setSosEvents(nextSos.events);
        setOnline(true);
        setAnswered(true);
        setError('');
      },
      onFailure: (e) => {
        setOnline(false);
        setAnswered(true);
        setError(connectionErrorMessage(e));
      },
    });

    // iOS suspends the app in the background; check at once on return instead of showing old data.
    const subscription = AppState.addEventListener('change', (state) => {
      if (state === 'active') poller.pollNow();
    });
    return () => {
      poller.stop();
      subscription.remove();
    };
  }, [client]);

  // Follow an alert until its outcome is known.
  const sosId = sosEvent?.id;
  const sosStatus = sosEvent?.status;
  useEffect(() => {
    if (!client || !sosId || TERMINAL_SOS_STATES.includes(sosStatus)) return undefined;
    const poller = startPolling({ tick: () => client.sosEvent(sosId), onSuccess: setSosEvent });
    return () => poller.stop();
  }, [client, sosId, sosStatus]);

  const run = useCallback(
    (action) => action().catch((e) => setError(e.message)),
    [],
  );

  const cancelSos = useCallback(async (id) => {
    if (!client) return;
    try {
      const event = await client.sosCancel(id);
      setSosEvents((current) => current.map((e) => (e.id === id ? event : e)));
      if (sosEvent?.id === id) setSosEvent(event);
      setSosNotice('Alert cancelled. Nothing more will be sent for it.');
    } catch (e) {
      setSosNotice(cancelErrorMessage(e));
      client.sosEvent(id).then((event) => {           // show what really happened
        if (sosEvent?.id === id) setSosEvent(event);
      }).catch(() => {});
    }
  }, [client, sosEvent]);

  const sendSos = useCallback(async () => {
    if (!client) return;
    setSosBusy(true);
    setSosNotice('');
    pendingRequest.current = pendingRequest.current ?? newRequestId();
    try {
      const body = await client.sos({ requestId: pendingRequest.current, message: 'Sent from the mobile app' });
      setSosEvent(body.event);
      pendingRequest.current = null;
    } catch (e) {
      // The id is kept: pressing again after a lost reply joins the same alert.
      setError(`SOS not confirmed: ${e.message}. Press again, or call for help.`);
    } finally {
      setSosBusy(false);
    }
  }, [client]);

  const nextLanguage = status
    ? LANGUAGES[(LANGUAGES.indexOf(status.language) + 1) % LANGUAGES.length]
    : 'en';
  const latest = alerts[alerts.length - 1];
  const cameraOk = status?.camera?.connected;
  const detectionOk = status?.detector?.detection_state === 'ACTIVE';
  const audio = audioStatus(status);
  const history = sosHistoryRows(sosEvents);
  const pill = connectionState({ restoring, client, online, answered });
  const showForm = !restoring && (!client || (!online && answered && error));

  return (
    <SafeAreaView style={styles.screen}>
      <StatusBar style="light" />
      {/* "handled": a tap on Connect (or SOS) while the keyboard is open acts at once. By default
          the first tap only closed the keyboard, so Connect needed two taps (seen on Android). */}
      <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
        <View style={styles.header}>
          <View>
            <Text style={styles.eyebrow}>Basira Mobile</Text>
            <Text style={styles.title}>Smart glasses control</Text>
          </View>
          <View
            accessibilityLabel={pill.label}
            accessibilityLiveRegion="polite"
            style={[styles.statusPill, pill.style === 'off' && styles.statusPillOff, pill.style === 'wait' && styles.statusPillWait]}
          >
            <View style={[styles.statusDot, pill.style === 'off' && styles.statusDotOff, pill.style === 'wait' && styles.statusDotWait]} />
            <Text style={styles.statusText}>{pill.text}</Text>
          </View>
        </View>

        {showForm ? (
          <ConnectionForm
            address={address}
            busy={connecting}
            code={code}
            error={error}
            onChangeAddress={setAddress}
            onChangeCode={setCode}
            onChangeToken={setToken}
            onConnect={connect}
            token={token}
          />
        ) : null}

        <View style={styles.hero}>
          <Text style={styles.heroLabel}>Latest alert</Text>
          <Text accessibilityLiveRegion="polite" style={styles.heroTitle}>
            {latest ? latest.text : 'No alerts yet'}
          </Text>
          {online && !cameraOk ? <Text style={styles.warningText}>Camera lost: obstacle warnings have stopped.</Text> : null}
          {online && !detectionOk ? <Text style={styles.warningText}>Obstacle detection is not working.</Text> : null}
          {online ? (
            <View
              accessibilityLabel={`Voice: ${audio.text}`}
              accessibilityLiveRegion="polite"
              style={[styles.audioBanner, styles[audio.level === 'ok' ? 'safe' : audio.level]]}
            >
              <Text style={styles.audioText}>{audio.text}</Text>
            </View>
          ) : null}
          <TouchableOpacity
            accessibilityHint="Press and hold to send an emergency alert"
            accessibilityLabel="Send SOS alert"
            accessibilityRole="button"
            disabled={!client || sosBusy}
            onLongPress={sendSos}
            style={[styles.sosButton, (!client || sosBusy) && styles.sosButtonOff]}
          >
            <Text style={styles.sosText}>{sosBusy ? 'Sending...' : 'Hold to send SOS'}</Text>
          </TouchableOpacity>
          {status?.sos?.dry_run ? <Text style={styles.heroText}>SOS is in test mode. Nothing will be sent.</Text> : null}
          {sosEvent ? (
            <Text accessibilityLiveRegion="assertive" style={styles.heroText}>
              {describeSosStatus(sosEvent.status)}
            </Text>
          ) : null}
          {canCancelSos(sosEvent) ? (
            <ControlButton
              hint="Withdraws the alert before it is sent. Not possible once sending has started."
              label="Cancel this alert"
              onPress={() => cancelSos(sosEvent.id)}
            />
          ) : null}
          {sosNotice ? <Text accessibilityLiveRegion="assertive" style={styles.heroText}>{sosNotice}</Text> : null}
        </View>

        {history.length ? (
          <View style={styles.section}>
            <Text style={styles.sectionTitle}>SOS history</Text>
            {history.map((row) => (
              <View key={row.id} accessibilityLabel={`${row.when}, from ${row.source}: ${row.text}`} style={styles.historyRow}>
                <Text style={styles.detectionLabel}>{row.when}</Text>
                <Text style={styles.detectionDetail}>From {row.source}. {row.text}</Text>
                {row.cancellable ? (
                  <ControlButton hint="Withdraws this alert before it is sent" label="Cancel" onPress={() => cancelSos(row.id)} />
                ) : null}
              </View>
            ))}
          </View>
        ) : null}

        <View style={styles.section}>
          <Text style={styles.sectionTitle}>Live detections</Text>
          {boxes.length === 0 ? <Text style={styles.detectionDetail}>Nothing detected right now.</Text> : null}
          {boxes.map((item, index) => (
            <View key={`${item.label}-${index}`} style={styles.detectionRow}>
              <View style={[styles.levelBar, styles[LEVEL_STYLE[item.priority] ?? 'safe']]} />
              <View style={styles.detectionText}>
                <Text style={styles.detectionLabel}>{item.name_en ?? item.label}</Text>
                <Text style={styles.detectionDetail}>
                  {item.dist ? `${item.dist} m, ` : ''}{item.direction}
                </Text>
              </View>
            </View>
          ))}
        </View>

        <View style={styles.section}>
          <Text style={styles.sectionTitle}>Quick controls</Text>
          <View style={styles.controls}>
            <ControlButton label="Read text" onPress={() => client && run(() => client.command('read'))} />
            <ControlButton label="Summary" onPress={() => client && run(() => client.command('summary'))} />
          </View>
          <View style={styles.controls}>
            <ControlButton
              label={status?.voice?.muted ? 'Unmute' : 'Mute'}
              onPress={() => client && run(() => client.command('mute'))}
            />
            <ControlButton
              hint={`Switches the voice to ${LANGUAGE_NAMES[nextLanguage]}`}
              label={`Voice: ${LANGUAGE_NAMES[status?.language] ?? '-'}`}
              onPress={() => client && run(() => client.settings({ language: nextLanguage }))}
            />
          </View>
        </View>

        {faces.length ? (
          <View style={styles.section}>
            <Text style={styles.sectionTitle}>Enrolled people</Text>
            {faces.map((face) => (
              <View key={face} style={styles.faceRow}>
                <Text style={styles.detectionLabel}>{face}</Text>
                <ControlButton
                  hint={`Forgets ${face}`}
                  label="Remove"
                  onPress={() => run(async () => {
                    await client.deleteFace(face);
                    setFaces((current) => current.filter((name) => name !== face));
                  })}
                />
              </View>
            ))}
          </View>
        ) : null}
      </ScrollView>
    </SafeAreaView>
  );
}

export default function App() {
  return (
    <SafeAreaProvider>
      <Screen />
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
    backgroundColor: '#101820',
  },
  content: {
    padding: 20,
    paddingBottom: 36,
  },
  header: {
    alignItems: 'center',
    flexDirection: 'row',
    justifyContent: 'space-between',
    marginBottom: 18,
  },
  eyebrow: {
    color: '#64d8cb',
    fontSize: 13,
    fontWeight: '700',
    letterSpacing: 0,
    marginBottom: 4,
  },
  title: {
    color: '#ffffff',
    fontSize: 25,
    fontWeight: '800',
  },
  statusPill: {
    alignItems: 'center',
    backgroundColor: '#173d3a',
    borderRadius: 999,
    flexDirection: 'row',
    gap: 7,
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  statusPillOff: {
    backgroundColor: '#4a2323',
  },
  statusPillWait: {
    backgroundColor: '#3d3a1f',
  },
  statusDotWait: {
    backgroundColor: '#f2b84b',
  },
  statusDot: {
    backgroundColor: '#46f2a7',
    borderRadius: 5,
    height: 10,
    width: 10,
  },
  statusDotOff: {
    backgroundColor: '#f85f5f',
  },
  statusText: {
    color: '#d7fff2',
    fontSize: 13,
    fontWeight: '700',
  },
  hero: {
    backgroundColor: '#f7f2df',
    borderRadius: 8,
    marginBottom: 18,
    padding: 20,
  },
  heroLabel: {
    color: '#6b6044',
    fontSize: 13,
    fontWeight: '700',
    marginBottom: 6,
  },
  heroTitle: {
    color: '#1a1a1a',
    fontSize: 26,
    fontWeight: '900',
    marginBottom: 12,
  },
  heroText: {
    color: '#514b3c',
    fontSize: 16,
    lineHeight: 23,
    marginTop: 12,
  },
  warningText: {
    color: '#a51616',
    fontSize: 16,
    fontWeight: '800',
    marginBottom: 12,
  },
  audioBanner: {
    borderRadius: 8,
    marginBottom: 12,
    paddingHorizontal: 12,
    paddingVertical: 10,
  },
  audioText: {
    color: '#101820',
    fontSize: 16,
    fontWeight: '800',
  },
  historyRow: {
    backgroundColor: '#17242d',
    borderRadius: 8,
    gap: 6,
    marginBottom: 10,
    padding: 14,
  },
  errorText: {
    color: '#f85f5f',
    fontSize: 15,
    marginBottom: 10,
  },
  sosButton: {
    alignItems: 'center',
    backgroundColor: '#c92a2a',
    borderRadius: 8,
    paddingVertical: 18,
  },
  sosButtonOff: {
    backgroundColor: '#8f6a6a',
  },
  sosText: {
    color: '#ffffff',
    fontSize: 18,
    fontWeight: '800',
  },
  section: {
    marginBottom: 18,
  },
  sectionTitle: {
    color: '#ffffff',
    fontSize: 18,
    fontWeight: '800',
    marginBottom: 10,
  },
  input: {
    backgroundColor: '#17242d',
    borderColor: '#3d5667',
    borderRadius: 8,
    borderWidth: 1,
    color: '#ffffff',
    fontSize: 16,
    marginBottom: 10,
    minHeight: 48,
    paddingHorizontal: 12,
  },
  detectionRow: {
    alignItems: 'center',
    backgroundColor: '#17242d',
    borderRadius: 8,
    flexDirection: 'row',
    marginBottom: 10,
    minHeight: 70,
    overflow: 'hidden',
  },
  faceRow: {
    alignItems: 'center',
    flexDirection: 'row',
    gap: 10,
    justifyContent: 'space-between',
    marginBottom: 10,
  },
  levelBar: {
    alignSelf: 'stretch',
    width: 7,
  },
  safe: {
    backgroundColor: '#46f2a7',
  },
  warning: {
    backgroundColor: '#f2b84b',
  },
  danger: {
    backgroundColor: '#f85f5f',
  },
  detectionText: {
    flex: 1,
    paddingHorizontal: 14,
  },
  detectionLabel: {
    color: '#ffffff',
    fontSize: 18,
    fontWeight: '800',
    marginBottom: 3,
  },
  detectionDetail: {
    color: '#9eb2bf',
    fontSize: 14,
  },
  controls: {
    flexDirection: 'row',
    gap: 10,
    marginBottom: 10,
  },
  controlButton: {
    alignItems: 'center',
    backgroundColor: '#263844',
    borderColor: '#3d5667',
    borderRadius: 8,
    borderWidth: 1,
    flex: 1,
    minHeight: 48,
    justifyContent: 'center',
  },
  controlButtonOff: {
    opacity: 0.6,
  },
  controlText: {
    color: '#ffffff',
    fontSize: 14,
    fontWeight: '800',
  },
});
