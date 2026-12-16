// Emergency contacts kept on the glasses (GET/POST/DELETE /sos/contacts). The glasses send every
// alert to each enabled contact; with no contacts they use the chat set in their .env. Chat ids
// come back masked (last 4 digits), so the full id is only ever typed here, never shown again.
// Core React Native components only.

import { useCallback, useEffect, useState } from 'react';
import { Alert, StyleSheet, Switch, Text, TextInput, TouchableOpacity, View } from 'react-native';

import { contactFormError, contactRows } from './sos';

function Button({ label, hint, onPress, disabled = false }) {
  return (
    <TouchableOpacity
      accessibilityHint={hint}
      accessibilityLabel={label}
      accessibilityRole="button"
      accessibilityState={{ disabled }}
      disabled={disabled}
      onPress={onPress}
      style={[styles.button, disabled && styles.off]}
    >
      <Text style={styles.buttonText}>{label}</Text>
    </TouchableOpacity>
  );
}

export default function SosContactsPanel({ client, online }) {
  const [dryRun, setDryRun] = useState(false);
  const [contacts, setContacts] = useState(null);
  const [usesEnvChat, setUsesEnvChat] = useState(false);
  const [name, setName] = useState('');
  const [address, setAddress] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!client) return;
    try {
      const body = await client.sosContacts();
      setContacts(body.contacts);
      setUsesEnvChat(Boolean(body.fallback_configured));
      setDryRun(Boolean(body.dry_run));
    } catch (e) {
      setNotice(`Could not load contacts: ${e.message}`);
    }
  }, [client]);

  useEffect(() => { if (online) load(); }, [online, load]);

  const act = useCallback(async (action, done) => {
    setBusy(true);
    setNotice('');
    try {
      await action();
      if (done) setNotice(done);
      await load();
    } catch (e) {
      setNotice(e.message);
    } finally {
      setBusy(false);
    }
  }, [load]);

  const add = () => {
    const problem = contactFormError({ name, address });
    if (problem) { setNotice(problem); return; }
    act(async () => {
      await client.addSosContact({ name: name.trim(), address: address.trim() });
      setName('');
      setAddress('');
    }, 'Contact saved. Send a test message to check it.');
  };

  const remove = (row) => Alert.alert(
    'Remove contact?',
    `${row.title} will no longer receive emergency alerts.`,
    [{ text: 'Keep', style: 'cancel' },
      { text: 'Remove', style: 'destructive', onPress: () => act(() => client.deleteSosContact(row.id), 'Contact removed.') }],
  );

  const test = (row) => act(async () => {
    await client.testSosContact(row.id);
  }, dryRun
    ? 'Test mode: the test message was recorded on the glasses but not sent.'
    : `Test message queued for ${row.title}. Ask them whether it arrived, then mark it as tested.`);

  const rows = contactRows(contacts);
  return (
    <View>
      {rows.length === 0 && contacts ? (
        <Text style={styles.muted}>
          {usesEnvChat
            ? 'No contacts saved here. Alerts go to the Telegram chat set on the glasses.'
            : 'No contacts saved and no Telegram chat set on the glasses: alerts cannot reach anyone.'}
        </Text>
      ) : null}
      {rows.map((row) => (
        <View key={row.id} accessibilityLabel={`${row.title}. ${row.detail}`} style={styles.row}>
          <View style={styles.rowText}>
            <Text style={styles.title}>{row.title}</Text>
            <Text style={styles.muted}>{row.detail}</Text>
          </View>
          <Switch
            accessibilityLabel={`Send alerts to ${row.title}`}
            disabled={busy || !online}
            onValueChange={(enabled) => act(() => client.updateSosContact(row.id, { enabled }))}
            value={row.enabled}
          />
          <View style={styles.rowButtons}>
            <Button disabled={busy || !online} hint="Sends a test message to this contact" label="Test" onPress={() => test(row)} />
            {!row.verified ? (
              <Button
                disabled={busy || !online}
                hint="Only after the contact confirmed the test message arrived"
                label="Mark tested"
                onPress={() => act(() => client.updateSosContact(row.id, { verified: true }), 'Marked as tested.')}
              />
            ) : null}
            <Button disabled={busy || !online} hint="Stops alerts to this contact" label="Remove" onPress={() => remove(row)} />
          </View>
        </View>
      ))}
      <Text style={styles.label}>Add a contact</Text>
      <TextInput
        accessibilityLabel="Contact name"
        onChangeText={setName}
        placeholder="Name"
        placeholderTextColor="#94a3b8"
        style={styles.input}
        value={name}
      />
      <TextInput
        accessibilityHint="The contact messages the Basira Telegram bot and sends you the number it shows"
        accessibilityLabel="Telegram chat id"
        keyboardType="numbers-and-punctuation"
        onChangeText={setAddress}
        placeholder="Telegram chat id (digits)"
        placeholderTextColor="#94a3b8"
        style={styles.input}
        value={address}
      />
      <Button disabled={busy || !online} hint="Saves this contact on the glasses" label="Add contact" onPress={add} />
      {notice ? <Text accessibilityLiveRegion="polite" style={styles.notice}>{notice}</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  button: { backgroundColor: '#1e293b', borderRadius: 8, marginTop: 6, marginRight: 6, minHeight: 44, justifyContent: 'center', paddingHorizontal: 12 },
  buttonText: { color: '#f8fafc', fontSize: 16, fontWeight: '600' },
  off: { opacity: 0.5 },
  row: { borderBottomColor: '#334155', borderBottomWidth: 1, paddingVertical: 8 },
  rowText: { marginBottom: 4 },
  rowButtons: { flexDirection: 'row', flexWrap: 'wrap' },
  title: { color: '#f8fafc', fontSize: 17, fontWeight: '600' },
  muted: { color: '#cbd5e1', fontSize: 15 },
  label: { color: '#f8fafc', fontSize: 16, marginTop: 12 },
  input: { backgroundColor: '#0f172a', borderColor: '#475569', borderRadius: 8, borderWidth: 1, color: '#f8fafc', fontSize: 16, marginTop: 6, minHeight: 44, paddingHorizontal: 10 },
  notice: { color: '#fde68a', fontSize: 15, marginTop: 8 },
});
