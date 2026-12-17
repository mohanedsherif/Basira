// Text reading: the Read Text button, the reading's progress and result, and the reading settings.
// English or Arabic (following the glasses' language setting), right-to-left for Arabic.
// Every state shown comes from the glasses (GET /ocr/jobs/<id>) or from this phone's own worker
// (collecting / sending the photographs); nothing is simulated. Core React Native components only.

import { useCallback, useEffect, useRef, useState } from 'react';
import { StyleSheet, Switch, Text, TextInput, TouchableOpacity, View } from 'react-native';

import { cloudConfigured } from './cloudOcr';
import { describeJob, isRtl, isTerminal, jobLanguage, ocrText, readText } from './ocr';

function Button({ label, hint, onPress, disabled = false, primary = false }) {
  return (
    <TouchableOpacity
      accessibilityHint={hint}
      accessibilityLabel={label}
      accessibilityRole="button"
      accessibilityState={{ disabled }}
      disabled={disabled}
      onPress={onPress}
      style={[styles.button, primary && styles.primary, disabled && styles.off]}
    >
      <Text style={[styles.buttonText, primary && styles.primaryText]}>{label}</Text>
    </TouchableOpacity>
  );
}

function SettingSwitch({ label, detail, value, onValueChange, disabled = false, rtl }) {
  return (
    <View style={[styles.settingRow, rtl && styles.rowRtl]}>
      <View style={styles.settingText}>
        <Text style={[styles.settingLabel, rtl && styles.textRtl]}>{label}</Text>
        {detail ? <Text style={[styles.muted, rtl && styles.textRtl]}>{detail}</Text> : null}
      </View>
      <Switch
        accessibilityHint={detail}
        accessibilityLabel={label}
        disabled={disabled}
        onValueChange={onValueChange}
        value={value}
      />
    </View>
  );
}

const PROVIDER_NAMES = {
  cloud_openai: 'BASIRA cloud reader (OpenAI)',
  pi_easyocr: 'EasyOCR on the glasses (experimental)',
  none: '-',
};

const seconds = (ms) => `${(ms / 1000).toFixed(1)} s`;

const HEALTH_COLOUR = { ok: '#46f2a7', warning: '#ffd27a', danger: '#ff9b9b', off: '#9eb2bf' };

export default function OcrPanel({ client, online, uiLanguage, worker, settings, cloudToken,
  onChangeSettings, onChangeCloudToken, serviceHealth = null, onCheckService = null }) {
  const t = ocrText(uiLanguage);
  const rtl = uiLanguage === 'ar';
  const [job, setJob] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [showSettings, setShowSettings] = useState(false);
  const run = useRef(0);

  useEffect(() => () => { run.current += 1; }, [client]);

  const read = useCallback(async () => {
    if (!client || busy) return;
    const mine = run.current + 1;
    run.current = mine;
    setBusy(true);
    setNotice('');
    setJob(null);
    try {
      const language = settings.preferredLanguage === 'auto' ? null : settings.preferredLanguage;
      const outcome = await readText({ client, language, onUpdate: (next) => { if (run.current === mine) setJob(next); } });
      if (run.current === mine && outcome.refused) setNotice(outcome.refused);
    } catch (e) {
      if (run.current === mine) setNotice(e.message);
    } finally {
      if (run.current === mine) setBusy(false);
    }
  }, [client, busy, settings.preferredLanguage]);

  const cancel = useCallback(() => {
    client?.ocrCancel().catch((e) => setNotice(e.message));
  }, [client]);

  const speak = useCallback(() => {
    if (job) client?.ocrSpeak(job.id).catch((e) => setNotice(e.message));
  }, [client, job]);

  const clear = useCallback(() => {
    run.current += 1;
    setJob(null);
    setNotice('');
    setBusy(false);
  }, []);

  const active = busy && !isTerminal(job);
  const lines = job?.lines ?? [];
  const failed = job && ['failed', 'expired', 'cancelled'].includes(job.state);
  const configured = cloudConfigured(settings.cloudEndpoint, cloudToken);
  let workerLine = t.workerReady;
  if (!configured) workerLine = t.workerNotSetUp;
  else if (!settings.cloudEnabled) workerLine = t.workerOff;
  else if (worker.state === 'offline') workerLine = t.workerOffline;
  // This phone's own progress on this job is more precise than the glasses' state.
  const stage = active && job && worker.jobId === job.id && t.stages[worker.stage] ? t.stages[worker.stage] : null;
  const languages = jobLanguage(job).map((l) => t.languages[l] ?? l).join(', ');
  const timings = job?.timings_ms ?? {};

  return (
    // Right-to-left is set on each Text (textRtl) and each row (rowRtl), not on this container:
    // `direction` is rejected by react-native-web, and on Android/iOS it would also flip the rows
    // that rowRtl already reverses, putting them back in left-to-right order.
    <View style={styles.section}>
      <Text accessibilityRole="header" style={[styles.title, rtl && styles.textRtl]}>{t.title}</Text>
      <Text style={[styles.muted, rtl && styles.textRtl]}>{workerLine}</Text>
      {serviceHealth ? (
        <Text
          accessibilityLabel={`Reading service: ${serviceHealth.text}`}
          accessibilityLiveRegion="polite"
          style={[styles.health, { color: HEALTH_COLOUR[serviceHealth.level] ?? HEALTH_COLOUR.off }]}
        >
          {serviceHealth.text}
        </Text>
      ) : null}
      {configured && settings.cloudEnabled ? <Text style={[styles.muted, rtl && styles.textRtl]}>{t.background}</Text> : null}

      <Button
        disabled={!client || !online || active}
        hint={uiLanguage === 'ar' ? 'تلتقط النظارة ثلاث صور ويرسلها الهاتف للقراءة ثم تنطق النظارة النص'
          : 'The glasses take three photographs, this phone has them read, and the glasses speak the text'}
        label={active ? t.reading : t.read}
        onPress={read}
        primary
      />
      {active ? <Button label={t.cancel} onPress={cancel} /> : null}

      {job ? (
        <Text accessibilityLiveRegion="polite" style={[styles.state, failed && styles.error, rtl && styles.textRtl]}>
          {stage ?? describeJob(job, uiLanguage)}
        </Text>
      ) : null}
      {notice ? <Text accessibilityLiveRegion="assertive" style={[styles.error, rtl && styles.textRtl]}>{notice}</Text> : null}

      {lines.length ? (
        <View accessible accessibilityLabel={lines.map((l) => l.text).join('. ')} style={styles.result}>
          {lines.map((line, index) => (
            <Text
              key={`${index}-${line.text}`}
              selectable
              style={[styles.line, isRtl(line.text) ? styles.textRtl : styles.textLtr]}
            >
              {line.text}
            </Text>
          ))}
        </View>
      ) : null}
      {job?.uncertain ? <Text style={[styles.warning, rtl && styles.textRtl]}>{t.uncertain}</Text> : null}

      {job && isTerminal(job) ? (
        <View style={styles.meta}>
          <Text style={[styles.muted, rtl && styles.textRtl]}>
            {t.provider}: {PROVIDER_NAMES[job.provider] ?? job.provider}
            {languages ? `  ·  ${t.language}: ${languages}` : ''}
          </Text>
          <Text style={[styles.muted, rtl && styles.textRtl]}>
            {timings.total != null ? `${t.duration}: ${seconds(timings.total)}` : ''}
            {timings.model != null ? `  ·  ${t.aiTime}: ${seconds(timings.model)}` : ''}
          </Text>
        </View>
      ) : null}

      {job && isTerminal(job) ? (
        <View style={[styles.actions, rtl && styles.rowRtl]}>
          {job.state === 'completed' ? <Button label={t.readAloud} onPress={speak} /> : null}
          <Button label={t.retry} onPress={read} disabled={!online} />
          <Button label={t.clear} onPress={clear} />
        </View>
      ) : null}

      <Button
        label={uiLanguage === 'ar' ? (showSettings ? 'إخفاء إعدادات القراءة' : 'إعدادات القراءة')
          : (showSettings ? 'Hide reading settings' : 'Reading settings')}
        onPress={() => setShowSettings((v) => !v)}
      />
      {showSettings ? (
        <View style={styles.settings}>
          <Text style={[styles.muted, rtl && styles.textRtl]}>{t.privacy}</Text>
          <SettingSwitch
            detail={configured
              ? (uiLanguage === 'ar' ? 'تُرسل الصور فقط عندما تطلب قراءة نص' : 'Photographs are sent only when you ask to read text')
              : (uiLanguage === 'ar' ? 'أدخل عنوان الخدمة والرمز أولاً' : 'Enter the service address and token first')}
            disabled={!configured}
            label={uiLanguage === 'ar' ? 'القراءة السحابية' : 'Cloud reading'}
            onValueChange={(v) => onChangeSettings({ ...settings, cloudEnabled: v })}
            rtl={rtl}
            value={settings.cloudEnabled && configured}
          />
          <Button
            hint={uiLanguage === 'ar' ? 'تلميح يرسل مع كل طلب قراءة' : 'A hint sent with each reading request'}
            label={`${t.language}: ${t.languages[settings.preferredLanguage]}`}
            onPress={() => {
              const order = ['auto', 'en', 'ar'];
              onChangeSettings({ ...settings, preferredLanguage: order[(order.indexOf(settings.preferredLanguage) + 1) % 3] });
            }}
          />
          <Text style={[styles.muted, rtl && styles.textRtl]}>
            {uiLanguage === 'ar' ? 'عنوان خدمة القراءة (HTTPS)' : 'Reading service address (HTTPS)'}
          </Text>
          <TextInput
            accessibilityLabel="Reading service address"
            autoCapitalize="none"
            autoCorrect={false}
            onChangeText={(v) => onChangeSettings({ ...settings, cloudEndpoint: v, cloudEnabled: false })}
            placeholder="https://..."
            placeholderTextColor="#9eb2bf"
            style={styles.input}
            value={settings.cloudEndpoint}
          />
          <TextInput
            accessibilityLabel="Reading service token"
            autoCapitalize="none"
            autoCorrect={false}
            onChangeText={onChangeCloudToken}
            placeholder={uiLanguage === 'ar' ? 'رمز الخدمة' : 'Service token'}
            placeholderTextColor="#9eb2bf"
            secureTextEntry
            style={styles.input}
            value={cloudToken}
          />
          {onCheckService ? (
            <Button
              hint="Asks the reading service whether it is ready. Free: nothing is read and OpenAI is not billed."
              label={uiLanguage === 'ar' ? 'فحص خدمة القراءة' : 'Check reading service'}
              onPress={onCheckService}
            />
          ) : null}
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  section: { backgroundColor: '#172630', borderRadius: 8, marginBottom: 16, padding: 16 },
  title: { color: '#ffffff', fontSize: 18, fontWeight: '800', marginBottom: 6 },
  muted: { color: '#9eb2bf', fontSize: 13, lineHeight: 18, marginBottom: 4 },
  state: { color: '#e8f1f5', fontSize: 16, fontWeight: '700', marginTop: 10 },
  error: { color: '#ff9b9b', fontSize: 15, fontWeight: '700', marginTop: 8 },
  health: { fontSize: 14, fontWeight: '700', marginBottom: 4 },
  warning: { color: '#ffd27a', fontSize: 14, fontWeight: '600', marginTop: 8 },
  button: { alignItems: 'center', backgroundColor: '#24404d', borderRadius: 8, justifyContent: 'center',
    marginTop: 10, minHeight: 52, paddingHorizontal: 14, paddingVertical: 12 },
  primary: { backgroundColor: '#64d8cb', minHeight: 64 },
  off: { opacity: 0.45 },
  buttonText: { color: '#ffffff', fontSize: 16, fontWeight: '700', textAlign: 'center' },
  primaryText: { color: '#0b1a20', fontSize: 19, fontWeight: '800' },
  result: { backgroundColor: '#0d1a20', borderRadius: 8, marginTop: 10, padding: 12 },
  line: { color: '#ffffff', fontSize: 20, lineHeight: 30 },
  textRtl: { textAlign: 'right', writingDirection: 'rtl' },
  textLtr: { textAlign: 'left', writingDirection: 'ltr' },
  meta: { marginTop: 8 },
  actions: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  rowRtl: { flexDirection: 'row-reverse' },
  settings: { marginTop: 8 },
  settingRow: { alignItems: 'center', flexDirection: 'row', gap: 12, justifyContent: 'space-between', minHeight: 56, paddingVertical: 6 },
  settingText: { flex: 1 },
  settingLabel: { color: '#ffffff', fontSize: 16, fontWeight: '600' },
  input: { backgroundColor: '#0d1a20', borderColor: '#2f4b57', borderRadius: 8, borderWidth: 1, color: '#ffffff',
    fontSize: 16, marginTop: 6, minHeight: 48, paddingHorizontal: 12 },
});
