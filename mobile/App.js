import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { StatusBar } from 'expo-status-bar';
import { Alert, AppState, Platform, ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import * as SecureStore from 'expo-secure-store';
// Expo's own fetch (no extra native module, works in Expo Go): raw bytes in both directions, used
// for the OCR photographs (glasses -> phone -> reading service).
import { fetch as expoFetch } from 'expo/fetch';
import * as Network from 'expo-network';

import { createCredentialStore } from './src/credentials';
import DiagnosticsPanel from './src/DiagnosticsPanel';
import OcrPanel from './src/OcrPanel';
import SosContactsPanel from './src/SosContactsPanel';
import Location from './src/location';
import { createSosQueue, describeSosEvent, prepareLocation, pressSos, shouldFollowSos } from './src/sos';
import { DEFAULT_OCR_SETTINGS, createOcrWorker } from './src/ocr';
import { createOcrSettingsStore, sanitiseOcrSettings } from './src/ocrSettings';
import { checkService, describeServiceHealth } from './src/cloudOcr';
import { discoverGlasses } from './src/discovery';
import { createReconnector } from './src/reconnect';

import {
  createClient,
  newRequestId,
  normaliseBaseUrl,
  pairWithCode,
} from './src/api';
import { startPolling } from './src/poller';
import {
  audioStatus,
  canCancelSos,
  canMarkFalseAlarm,
  cancelErrorMessage,
  connectionErrorMessage,
  connectionState,
  healthRows,
  sosHistoryRows,
} from './src/status';
import { markTiming } from './src/devTiming';
import {
  isActive,
  microphoneLine,
  runVoiceQuestion,
  startErrorMessage,
  voiceButton,
  voiceErrorMessage,
} from './src/voice';

const LANGUAGES = ['en', 'ar', 'both'];
const LANGUAGE_NAMES = { en: 'English', ar: 'Arabic', both: 'Both' };
const LEVEL_STYLE = { danger: 'danger', high: 'warning', medium: 'warning', low: 'safe' };
// SecureStore on Android/iOS; memory only on web (see src/credentials.js).
const credentials = createCredentialStore({ platform: Platform.OS, secureStore: SecureStore });
const ocrSettingsStore = createOcrSettingsStore({ platform: Platform.OS, secureStore: SecureStore });
// SOS presses that have not reached the glasses yet survive an app restart (SecureStore; memory on web).
const SOS_QUEUE_KEY = 'basira.sos_queue';
const sosQueueMemory = new Map();
const sosQueue = createSosQueue(Platform.OS === 'web'
  ? { get: async () => sosQueueMemory.get(SOS_QUEUE_KEY) ?? null, set: async (v) => { sosQueueMemory.set(SOS_QUEUE_KEY, v); } }
  : { get: () => SecureStore.getItemAsync(SOS_QUEUE_KEY), set: (v) => SecureStore.setItemAsync(SOS_QUEUE_KEY, v) });
const WORKER_ID = `${Platform.OS}-${Math.random().toString(36).slice(2, 10)}`;
// The reading service's address, built into the app (mobile/.env: EXPO_PUBLIC_BASIRA_OCR_ENDPOINT).
// Not a secret: the service refuses every request without this phone's own token, which is never
// built in; it is entered once in Reading settings and kept in SecureStore.
const DEFAULT_OCR_ENDPOINT = process.env.EXPO_PUBLIC_BASIRA_OCR_ENDPOINT ?? '';
const SERVICE_CHECK_MS = 60000;
// The phone's own address tells the glasses search which network to look in. Never fatal.
const phoneIp = async () => {
  if (Platform.OS === 'web') return null;
  const ip = await Network.getIpAddressAsync();
  return ip && ip !== '0.0.0.0' ? ip : null;
};
const HEALTH_STYLE = { ok: 'safe', warning: 'warning', danger: 'danger', off: 'healthOff' };

function HealthPanel({ rows }) {
  return (
    <View accessibilityLabel="System health" style={styles.healthPanel}>
      {rows.map((row) => (
        <View
          accessible
          accessibilityLabel={`${row.label}: ${row.text}`}
          key={row.key}
          style={styles.healthRow}
        >
          <View style={[styles.healthDot, styles[HEALTH_STYLE[row.level] ?? 'healthOff']]} />
          <Text style={styles.healthLabel}>{row.label}</Text>
          <Text style={styles.healthText}>{row.text}</Text>
        </View>
      ))}
    </View>
  );
}
const WEB_SESSION_NOTE = 'In the browser the connection is kept only until this page is reloaded. '
  + 'After a reload, pair again with a new code.';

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
      {credentials.persistent ? null : <Text style={styles.detectionDetail}>{WEB_SESSION_NOTE}</Text>}
      {error ? <Text accessibilityLiveRegion="polite" style={styles.errorText}>{error}</Text> : null}
      <ControlButton disabled={busy} label={busy ? 'Connecting...' : 'Connect'} onPress={onConnect} />
    </View>
  );
}

// One-tap spoken question: the glasses record from the headset microphone, recognise the speech
// offline and answer through the headset. Everything shown here is the state the glasses report.
function VoicePanel({ client, online }) {
  const [info, setInfo] = useState(null);           // GET /voice: availability and problems
  const [infoError, setInfoError] = useState('');
  const [session, setSession] = useState(null);
  const [starting, setStarting] = useState(false);
  const [notice, setNotice] = useState('');
  const run = useRef(null);

  useEffect(() => {
    if (!client || !online) return undefined;
    let cancelled = false;
    client.voiceStatus()
      .then((body) => {
        if (cancelled) return;
        setInfo(body);
        setInfoError('');
        if (body.session) setSession((current) => current ?? body.session);
      })
      .catch((e) => {
        if (!cancelled) setInfoError(e.status === 404 ? startErrorMessage(e) : '');
      });
    return () => { cancelled = true; };
  }, [client, online]);

  useEffect(() => () => run.current?.stop(), [client]);

  const start = useCallback(() => {
    if (!client || starting || isActive(session)) return;   // never two at once
    setStarting(true);
    setNotice('');
    setSession(null);                     // the last question's answer is not this one's
    run.current?.stop();
    const current = runVoiceQuestion({
      client,
      onSession: (next) => { setSession(next); setStarting(false); },
      onLost: (message) => { setNotice(message); setSession(null); setStarting(false); },
    });
    run.current = current;
    current.started.catch((e) => {
      setNotice(startErrorMessage(e));
      setStarting(false);
      if (e.status === 503) client.voiceStatus().then(setInfo).catch(() => {});
    });
  }, [client, starting, session]);

  const cancel = useCallback(() => {
    client?.voiceCancel().then((body) => body.session && setSession(body.session)).catch((e) => setNotice(e.message));
  }, [client]);

  const available = info ? info.available : !infoError;
  const button = voiceButton({ session, starting, online: Boolean(client && online), available });
  const failure = voiceErrorMessage(session);
  const showResult = session && !isActive(session) && session.state !== 'failed';

  return (
    <View style={styles.section}>
      <Text style={styles.sectionTitle}>Ask Basira</Text>
      <TouchableOpacity
        accessibilityHint="The glasses record your question for a few seconds through the headset microphone, then answer in the headset"
        accessibilityLabel={button.label}
        accessibilityRole="button"
        accessibilityState={{ disabled: button.disabled, busy: button.active }}
        disabled={button.disabled}
        onPress={start}
        style={[styles.voiceButton, button.active && styles.voiceButtonActive, button.disabled && !button.active && styles.controlButtonOff]}
      >
        <Text style={styles.voiceButtonText}>{button.active ? button.label : `\u{1F3A4} ${button.label}`}</Text>
      </TouchableOpacity>
      <Text accessibilityLiveRegion="polite" style={[styles.detectionDetail, styles.voiceLine]}>
        {microphoneLine(session, starting)}
      </Text>
      {isActive(session) && ['starting', 'recording', 'transcribing'].includes(session.state) ? (
        <ControlButton hint="Stops the recording on the glasses" label="Cancel question" onPress={cancel} />
      ) : null}
      {info && !info.available ? (
        <Text style={styles.noticeText}>Voice questions are not available: {info.problems.join('; ')}.</Text>
      ) : null}
      {infoError ? <Text style={styles.noticeText}>{infoError}</Text> : null}
      {notice ? <Text accessibilityLiveRegion="assertive" style={styles.errorText}>{notice}</Text> : null}
      {failure ? <Text accessibilityLiveRegion="assertive" style={styles.errorText}>{failure}</Text> : null}
      {session?.transcript ? (
        <View style={styles.historyRow}>
          <Text style={styles.detectionDetail}>You said</Text>
          <Text style={styles.detectionLabel}>"{session.transcript}"</Text>
          {session.action_label ? <Text style={styles.detectionDetail}>Action: {session.action_label}</Text> : null}
        </View>
      ) : null}
      {showResult ? (
        <View accessibilityLiveRegion="polite" style={styles.historyRow}>
          <Text style={styles.detectionDetail}>{session.state === 'cancelled' ? 'Cancelled' : 'Basira answered'}</Text>
          {session.response ? <Text style={styles.detectionLabel}>{session.response}</Text> : null}
          {(session.notes ?? []).map((note) => <Text key={note} style={styles.detectionDetail}>{note}</Text>)}
        </View>
      ) : null}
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
  const [showSosContacts, setShowSosContacts] = useState(false);
  const [restoring, setRestoring] = useState(true);   // reading the saved connection
  const [answered, setAnswered] = useState(false);    // the current client has had a reply or a failure
  // Failed rounds in a row, and whether the last one was a refused token (401).
  const [pollFailures, setPollFailures] = useState({ count: 0, refused: false });
  const [connecting, setConnecting] = useState(false);
  // Storage problems are shown apart from network errors, so they never read as "Offline".
  const [storageNotice, setStorageNotice] = useState('');
  const [showDiagnostics, setShowDiagnostics] = useState(false);   // demo view, polls only while open
  const [searching, setSearching] = useState(false);   // looking for the glasses at a new address
  const [connectionNotice, setConnectionNotice] = useState('');
  const hostnameRef = useRef(null);                     // the glasses' name from /status, for <name>.local
  const [serviceHealth, setServiceHealth] = useState({ state: 'not_set_up' });
  const [serviceCheck, setServiceCheck] = useState(0); // bump to check the reading service now
  const pendingRequest = useRef(null);
  const connectingRef = useRef(false);
  // Cloud text reading: preferences, the reading-service token, and the worker's state.
  const [ocrSettings, setOcrSettings] = useState(DEFAULT_OCR_SETTINGS);
  const [cloudToken, setCloudToken] = useState('');
  const [ocrWorker, setOcrWorker] = useState({ state: 'idle' });
  const [appActive, setAppActive] = useState(AppState.currentState !== 'background');
  const ocrSettingsRef = useRef(DEFAULT_OCR_SETTINGS);
  const cloudTokenRef = useRef('');
  const cleanOcrSettings = useMemo(() => sanitiseOcrSettings(ocrSettings), [ocrSettings]);
  ocrSettingsRef.current = cleanOcrSettings;
  cloudTokenRef.current = cloudToken;

  useEffect(() => { markTiming('first render'); }, []);

  const client = useMemo(
    // Photographs from the glasses: expo/fetch on iOS (tested on an iPhone); React Native's own fetch
    // on Android, where expo/fetch's arrayBuffer() never resolved in the emulator test (2026-12-18).
    () => (connection ? createClient({ ...connection, binaryFetchImpl: Platform.OS === 'ios' ? expoFetch : fetch }) : null),
    [connection],
  );

  useEffect(() => {
    credentials.load()
      .then(async ({ address: savedAddress, token: savedToken }) => {
        hostnameRef.current = await credentials.loadHostname().catch(() => null);
        if (savedAddress) setAddress(savedAddress);
        if (savedToken) setToken(savedToken);
        if (savedAddress && savedToken) {
          setConnection({ baseUrl: normaliseBaseUrl(savedAddress), token: savedToken });
        }
      })
      .catch((e) => setStorageNotice(`${e.message} Pair again with a new code.`))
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
      // The pairing code is now used up, so a storage failure must not undo the connection:
      // stay connected for this session and say it will not survive a restart.
      try {
        await credentials.save({ address: address.trim(), token: next.token });
        setStorageNotice('');
      } catch (e) {
        setStorageNotice(`${e.message} Connected for now; after restarting the app, pair again.`);
      }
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
    setSearching(false);
    const started = Date.now();
    // The glasses may come back at another address (new DHCP lease, another network): after a few
    // failed rounds, look for them with a token proof (src/discovery.js) and move there.
    const reconnector = createReconnector({
      discover: (args) => discoverGlasses(args),
      getPhoneIp: phoneIp,
      onSearching: setSearching,
      onFound: (baseUrl) => {
        credentials.saveAddress(baseUrl).catch(() => {});
        setAddress(baseUrl);
        setConnectionNotice(`Found the glasses at a new address (${baseUrl.replace(/^https?:\/\//, '')}).`);
        setConnection((current) => (current ? { ...current, baseUrl } : current));
      },
    });

    const poller = startPolling({
      tick: async () => {
        const [nextStatus, nextDetections, nextSos] = await Promise.all([
          client.status(), client.detections(), client.sosList(),
        ]);
        // A reply of the wrong shape is a failed round (shown as offline), never a crash.
        if (!Array.isArray(nextDetections?.boxes) || !Array.isArray(nextDetections?.alerts)
            || !Array.isArray(nextSos?.events)) {
          console.warn('[basira] unexpected reply shape', Object.keys(nextDetections ?? {}), Object.keys(nextSos ?? {}));
          throw new Error('The glasses sent an unexpected answer');
        }
        return { nextStatus, nextDetections, nextSos };
      },
      onSuccess: ({ nextStatus, nextDetections, nextSos }) => {
        if (!facesLoaded) {
          markTiming(`first answer from the glasses (${Date.now() - started} ms after connecting)`);
          facesLoaded = true;            // also retried after the glasses come back
          client.faces().then((body) => setFaces(body.faces)).catch(() => { facesLoaded = false; });
        }
        reconnector.success();
        const name = nextStatus?.network?.hostname;
        if (typeof name === 'string' && name && name !== hostnameRef.current) {
          hostnameRef.current = name;
          credentials.saveHostname(name).catch(() => {});
        }
        setStatus(nextStatus);
        setBoxes(nextDetections.boxes);
        setAlerts(nextDetections.alerts);
        setSosEvents(nextSos.events);
        setOnline(true);
        setAnswered(true);
        setError('');
        setPollFailures({ count: 0, refused: false });
      },
      onFailure: (e, failures) => {
        setOnline(false);
        setAnswered(true);
        setError(connectionErrorMessage(e));
        setPollFailures({ count: failures, refused: e?.status === 401 });
        reconnector.failure(failures, e, { ...connection, hostname: hostnameRef.current });
      },
    });

    // iOS suspends the app in the background; check at once on return instead of showing old data.
    const subscription = AppState.addEventListener('change', (state) => {
      if (state === 'active') poller.pollNow();
    });
    return () => {
      poller.stop();
      reconnector.stop();
      subscription.remove();
    };
  }, [client]);   // eslint-disable-line react-hooks/exhaustive-deps -- connection changes only with client

  useEffect(() => {
    ocrSettingsStore.load().then(({ settings, cloudToken: token }) => {
      // First start: the built-in service address (switched off until the user turns it on).
      setOcrSettings(!settings.cloudEndpoint && DEFAULT_OCR_ENDPOINT
        ? sanitiseOcrSettings({ ...settings, cloudEndpoint: DEFAULT_OCR_ENDPOINT, cloudEnabled: false })
        : settings);
      setCloudToken(token);
    });
    const subscription = AppState.addEventListener('change', (state) => setAppActive(state === 'active'));
    return () => subscription.remove();
  }, []);

  const changeOcrSettings = useCallback((next) => {
    setOcrSettings(next);
    ocrSettingsStore.save(next).catch(() => setStorageNotice('Could not save the reading settings on this device.'));
  }, []);

  const changeCloudToken = useCallback((token) => {
    setCloudToken(token);
    ocrSettingsStore.saveCloudToken(token).catch(() => setStorageNotice('Could not save the cloud token on this device.'));
  }, []);

  // Reading service indicator: GET /api/v1/status (free) when the settings change, every minute
  // while the app is in the foreground, and on request. Typing is debounced.
  useEffect(() => {
    if (!appActive) return undefined;
    let cancelled = false;
    let timer = null;
    const check = async () => {
      const result = await checkService({
        endpoint: cleanOcrSettings.cloudEndpoint, token: cloudToken, enabled: cleanOcrSettings.cloudEnabled,
        fetchImpl: Platform.OS === 'web' ? fetch : expoFetch,
      });
      if (cancelled) return;
      setServiceHealth(result);
      if (!['not_set_up', 'off'].includes(result.state)) timer = setTimeout(check, SERVICE_CHECK_MS);
    };
    setServiceHealth((current) => (['not_set_up', 'off'].includes(current.state) ? current : { ...current, state: 'checking' }));
    timer = setTimeout(check, 800);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [appActive, cleanOcrSettings.cloudEndpoint, cleanOcrSettings.cloudEnabled, cloudToken, serviceCheck]);

  // The reading worker runs only while the app is in the foreground and connected. It is stopped
  // in the background: a suspended JavaScript worker would only make the glasses wait. It polls
  // even with cloud reading off, so the glasses can say why they cannot read.
  useEffect(() => {
    if (!client || !appActive) {
      setOcrWorker({ state: 'idle' });
      return undefined;
    }
    const worker = createOcrWorker({
      client,
      getSettings: () => ocrSettingsRef.current,
      getToken: () => cloudTokenRef.current,
      workerId: WORKER_ID,
      platform: Platform.OS,
      appVersion: '1.1.0',
      cloudFetch: Platform.OS === 'web' ? fetch : expoFetch,
      onEvent: (event) => {
        if (['online', 'offline', 'idle'].includes(event.type)) setOcrWorker({ state: event.type });
        else if (['claimed', 'downloading', 'sending'].includes(event.type)) {
          setOcrWorker({ state: 'online', stage: event.type === 'claimed' ? 'downloading' : event.type, jobId: event.job?.id });
        } else if (['submitted', 'skipped'].includes(event.type)) setOcrWorker({ state: 'online' });
      },
    });
    worker.start();
    return () => worker.stop();
  }, [client, appActive]);

  // Follow an alert until its outcome is known, and after Telegram accepted it, for a while longer
  // to hear a contact's reply (src/sos.js shouldFollowSos).
  const sosId = sosEvent?.id;
  const following = shouldFollowSos(sosEvent);
  useEffect(() => {
    if (!client || !sosId || !following) return undefined;
    const poller = startPolling({
      tick: () => client.sosEvent(sosId),
      onSuccess: (event) => {
        setSosEvent(event);
        if (!shouldFollowSos(event)) poller.stop();
      },
    });
    return () => poller.stop();
  }, [client, sosId, following]);

  // Location permission is asked once the glasses are paired, never for the first time during an
  // emergency. Refusing it only means alerts go without a position.
  useEffect(() => {
    if (client) prepareLocation(Location);
  }, [client]);

  // Presses that could not reach the glasses are sent as soon as the glasses answer again, with
  // the same request id, so they can never become a second alert.
  useEffect(() => {
    if (!client || !online) return;
    sosQueue.flush(client).then(({ sent, expired, rejected }) => {
      if (sent.length) {
        setSosEvent(sent[sent.length - 1]);
        pendingRequest.current = null;
        setSosNotice('The glasses received your earlier SOS press.');
      }
      if (expired.length || rejected.length) {
        setSosNotice('An earlier SOS press never reached the glasses and was not sent. Press again if you still need help.');
      }
    }).catch(() => {});
  }, [client, online]);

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

  const markFalseAlarm = useCallback((id) => {
    if (!client) return;
    Alert.alert(
      'Send a false alarm message?',
      'Every contact the alert may have reached is told to ignore it. The alert itself cannot be withdrawn.',
      [{ text: 'Do not send', style: 'cancel' },
        { text: 'Send false alarm', style: 'destructive', onPress: () => {
          client.sosFalseAlarm(id).then((body) => {
            let notice;
            if (body.queued === 0) notice = 'No new message: every contact who may have received the alert was already told.';
            else if (body.dry_run) notice = 'Test mode: the false alarm message was recorded but not sent.';
            else notice = `False alarm message queued for ${body.queued} contact(s).`;
            setSosNotice(notice);
          }).catch((e) => setSosNotice(`Could not send the false alarm message: ${e.message}`));
        } }],
    );
  }, [client]);

  const sendSos = useCallback(async () => {
    if (!client) return;
    setSosBusy(true);
    setSosNotice('');
    // The id is kept until the glasses confirm: pressing again after a lost reply joins the same alert.
    pendingRequest.current = pendingRequest.current ?? newRequestId();
    try {
      const result = await pressSos({
        client, queue: sosQueue, Location, requestId: pendingRequest.current,
        onLocationUpdate: (event) => setSosEvent((current) => (current?.id === event.id ? event : current)),
      });
      if (result.event) {
        setSosEvent(result.event);
        pendingRequest.current = null;
      } else if (result.rejected) {
        pendingRequest.current = null;
        setError(`SOS refused by the glasses: ${result.error.message}. Call for help another way.`);
      } else {
        setError(`SOS not confirmed: ${result.error?.message}. It is saved and will be sent when the glasses answer. `
          + 'Call for help another way if you can.');
      }
    } catch (e) {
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
  const pill = connectionState({ restoring, client, online, answered, searching });
  // The pairing form only when pairing is what is needed: no saved connection, a refused token,
  // or the glasses away for several rounds. One slow round must not push the whole screen down.
  const showForm = !restoring && !searching && (!client
    || (!online && answered && error && (pollFailures.refused || pollFailures.count >= 3)));
  const reading = describeServiceHealth(serviceHealth.state);
  const health = healthRows({ online, searching, status, reading: client || serviceHealth.state !== 'not_set_up' ? reading : null });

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

        {client ? <HealthPanel rows={health} /> : null}
        {connectionNotice && online ? (
          <Text accessibilityLiveRegion="polite" style={styles.noticeText}>{connectionNotice}</Text>
        ) : null}

        {storageNotice ? (
          <Text accessibilityLiveRegion="polite" style={styles.noticeText}>{storageNotice}</Text>
        ) : null}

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
              {describeSosEvent(sosEvent)}
            </Text>
          ) : null}
          {canMarkFalseAlarm(sosEvent) ? (
            <ControlButton
              hint="Tells your contacts to ignore this alert. Asks for confirmation first."
              label="It was a false alarm"
              onPress={() => markFalseAlarm(sosEvent.id)}
            />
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

        <VoicePanel client={client} online={online} />

        <OcrPanel
          client={client}
          cloudToken={cloudToken}
          onChangeCloudToken={changeCloudToken}
          onChangeSettings={changeOcrSettings}
          onCheckService={() => setServiceCheck((n) => n + 1)}
          online={online}
          serviceHealth={reading}
          settings={cleanOcrSettings}
          uiLanguage={status?.language === 'ar' ? 'ar' : 'en'}
          worker={ocrWorker}
        />

        <View style={styles.section}>
          <Text style={styles.sectionTitle}>Emergency contacts</Text>
          <ControlButton
            hint="Who receives SOS alerts from the glasses"
            label={showSosContacts ? 'Hide emergency contacts' : 'Show emergency contacts'}
            onPress={() => setShowSosContacts((v) => !v)}
          />
          {showSosContacts && client ? <SosContactsPanel client={client} online={online} /> : null}
        </View>

        <View style={styles.section}>
          <Text style={styles.sectionTitle}>Demonstration view</Text>
          <ControlButton
            hint="Shows what the glasses detect, why each warning fired, and measured performance"
            label={showDiagnostics ? 'Hide diagnostics' : 'Show diagnostics'}
            onPress={() => setShowDiagnostics((v) => !v)}
          />
          {showDiagnostics && client ? <DiagnosticsPanel client={client} /> : null}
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
                {row.falseAlarm ? (
                  <ControlButton hint="Tells your contacts to ignore this alert" label="False alarm" onPress={() => markFalseAlarm(row.id)} />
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
  healthPanel: {
    backgroundColor: '#172630',
    borderRadius: 8,
    marginBottom: 16,
    paddingHorizontal: 14,
    paddingVertical: 8,
  },
  healthRow: {
    alignItems: 'center',
    flexDirection: 'row',
    gap: 10,
    minHeight: 32,
  },
  healthDot: {
    borderRadius: 6,
    height: 12,
    width: 12,
  },
  healthOff: {
    backgroundColor: '#5b6b75',
  },
  healthLabel: {
    color: '#ffffff',
    fontSize: 15,
    fontWeight: '700',
    width: 150,
  },
  healthText: {
    color: '#c9d6de',
    flex: 1,
    fontSize: 14,
  },
  noticeText: {
    color: '#f2b84b',
    fontSize: 15,
    marginBottom: 14,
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
  voiceButton: {
    alignItems: 'center',
    backgroundColor: '#64d8cb',
    borderRadius: 8,
    justifyContent: 'center',
    minHeight: 64,
    paddingHorizontal: 16,
  },
  voiceButtonActive: {
    backgroundColor: '#f2b84b',
  },
  voiceButtonText: {
    color: '#101820',
    fontSize: 20,
    fontWeight: '900',
  },
  voiceLine: {
    marginBottom: 10,
    marginTop: 8,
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
