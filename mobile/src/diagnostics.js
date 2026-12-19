// Formatting for the demonstration (diagnostics) view. Plain JS, no React Native imports, so it is
// tested under Node (tests/diagnostics.test.mjs).
//
// Rules: every value shown comes from GET /diagnostics on the glasses. A missing measurement is
// shown as "not measured", never as 0 or a placeholder. Old data is labelled old. The source mode
// (LIVE / RECORDED / SIMULATED / UNVERIFIED) is decided on the glasses from the camera adapter in
// use, never chosen in the app.

export const DIAGNOSTICS_POLL_MS = 1000;
export const STALE_AFTER_S = 2;
// Candidate gates from docs/detection_audit.md §8. Evaluation targets, not proof of safety.
export const LATENCY_GATES = { median: 100, p95: 130 };

const MODE_TEXT = {
  LIVE: 'Live camera',
  RECORDED: 'Recorded footage replayed: not a live view',
  SIMULATED: 'Generated test frames: not a camera',
  UNVERIFIED: 'Network stream: live or replayed cannot be verified',
  UNKNOWN: 'Frame source unknown',
};

export function modeBadge(diag) {
  const source = diag?.source ?? {};
  const mode = MODE_TEXT[source.mode] ? source.mode : 'UNKNOWN';
  const detail = [MODE_TEXT[mode], source.source].filter(Boolean).join(' · ');
  return { mode, detail, style: mode === 'LIVE' ? 'live' : 'notLive' };
}

const STATUS_TAG = {
  supported: 'SUPPORTED',
  experimental: 'EXPERIMENTAL',
  unreliable: 'NOT RELIABLE (not spoken)',
  unvalidated: 'NOT VALIDATED (not spoken)',
};

export function statusTag(status) {
  return STATUS_TAG[status] ?? String(status ?? 'unknown').toUpperCase();
}

export function frameState(diag) {
  const frame = diag?.frame;
  if (!frame) return { stale: true, text: 'No frame processed yet.' };
  const age = Number(frame.age_s);
  if (!Number.isFinite(age) || age > STALE_AFTER_S) {
    return { stale: true, text: `Last frame ${Number.isFinite(age) ? age.toFixed(1) : '?'} s old: the boxes below are NOT current.` };
  }
  const hazard = frame.hazard_ran ? `, hazard model ${fmtMs(frame.hazard_ms)}` : '';
  return {
    stale: false,
    text: `Frame #${frame.frame_id} · ${frame.width}×${frame.height} · detector ${fmtMs(frame.inference_ms)}${hazard}`
      + (frame.alerts_allowed ? '' : ' · too old to speak'),
  };
}

export function objectRows(diag) {
  return (diag?.objects ?? []).map((o, index) => ({
    key: `${o.track_id ?? 'x'}-${index}`,
    title: `${o.label} ${Math.round((o.confidence ?? 0) * 100)}%`,
    track: o.track_id == null ? 'no track' : `track ${o.track_id}`,
    tag: statusTag(o.status),
    experimental: o.source === 'hazard',
    confirmed: Boolean(o.confirmed),
    detail: `${o.confirmed ? 'confirmed' : 'not yet confirmed'} · ${o.direction ?? '?'} · box [${(o.bbox ?? []).join(', ')}]`,
    priority: o.priority,
  }));
}

// Boxes scaled into a view `viewWidth` wide that keeps the frame's aspect ratio.
export function boxLayout(diag, viewWidth) {
  const frame = diag?.frame;
  if (!frame?.width || !frame?.height || !viewWidth) return { height: 0, boxes: [] };
  const scale = viewWidth / frame.width;
  const boxes = (diag.objects ?? []).map((o, index) => {
    const [x1, y1, x2, y2] = o.bbox ?? [0, 0, 0, 0];
    return {
      key: `${o.track_id ?? 'x'}-${index}`,
      left: x1 * scale,
      top: y1 * scale,
      width: Math.max(1, (x2 - x1) * scale),
      height: Math.max(1, (y2 - y1) * scale),
      label: `${o.label} ${Math.round((o.confidence ?? 0) * 100)}%${o.track_id == null ? '' : ` #${o.track_id}`}`,
      experimental: o.source === 'hazard',
      priority: o.priority,
    };
  });
  return { height: frame.height * scale, boxes };
}

export function alertRows(diag, serverNow) {
  const now = serverNow ?? diag?.server_time;
  return [...(diag?.alerts ?? [])].reverse().map((a, index) => ({
    key: `${a.time}-${index}`,
    when: Number.isFinite(now) && Number.isFinite(a.time) ? `${Math.max(0, now - a.time).toFixed(1)} s ago` : '',
    text: a.text,
    risk: (a.priority ?? '').toUpperCase(),
    reason: a.reason ?? 'reason not recorded',
    track: a.track_id == null ? null : `track ${a.track_id}`,
    experimental: Boolean(a.experimental),
  }));
}

export function fmtMs(value) {
  return Number.isFinite(value) ? `${Math.round(value)} ms` : 'not measured';
}

function fmt(value, unit, digits = 1) {
  return Number.isFinite(value) ? `${value.toFixed(digits)}${unit}` : 'not measured';
}

function gate(value, limit) {
  if (!Number.isFinite(value)) return '';
  return value <= limit ? ` (≤ ${limit} ms gate: met)` : ` (≤ ${limit} ms gate: NOT met)`;
}

export function performanceRows(diag) {
  const p = diag?.performance ?? {};
  return [
    ['Detector rate', fmt(p.inference_fps, ' FPS')],
    ['Camera rate', fmt(p.capture_fps, ' FPS')],
    ['Inference latency, median', fmtMs(p.latency_median_ms) + gate(p.latency_median_ms, LATENCY_GATES.median)],
    ['Inference latency, p95', fmtMs(p.latency_p95_ms) + gate(p.latency_p95_ms, LATENCY_GATES.p95)],
    ['Frame to result, median', fmtMs(p.e2e_median_ms)],
    ['Frame to result, p95', fmtMs(p.e2e_p95_ms)],
    ['CPU (whole system)', fmt(p.cpu_system_percent, ' %', 0)],
    ['Memory (BASIRA process)', fmt(p.rss_mb, ' MB', 0)],
    ['CPU temperature', fmt(p.temperature_c, ' °C')],
    ['Measured on', p.environment ?? 'unknown'],
  ];
}

export function voiceRows(diag) {
  const v = diag?.voice_assistant;
  if (!v) return [['Voice assistant', 'not running on the glasses']];
  const t = v.timings ?? {};
  const rows = [
    ['State', v.state],
    ['Question heard', v.question ?? '—'],
    ['Understood as', v.action ?? '—'],
    ['Answer', v.response ?? '—'],
  ];
  if (Number.isFinite(t.transcription_s)) rows.push(['Speech recognition took', `${t.transcription_s.toFixed(1)} s`]);
  if (Number.isFinite(t.answer_s)) rows.push(['Answer took', `${t.answer_s.toFixed(1)} s`]);
  if (v.error) rows.push(['Error', v.error]);
  for (const note of v.notes ?? []) rows.push(['Note', note]);
  return rows;
}

export function detectorRows(diag) {
  const d = diag?.detector ?? {};
  const h = diag?.hazard_model ?? {};
  const rows = [
    ['Camera', diag?.camera_state?.state
      ? `${diag.camera ?? 'unknown'} (${diag.camera_state.state})` : diag?.camera ?? 'unknown'],
    ['Detector', d.model ? `${d.model} (${d.format}, ${d.input_size} px)${d.fallback_active ? ' FALLBACK' : ''}` : 'not loaded'],
    ['Detector state', d.state ?? 'unknown'],
    ['Confidence threshold', Number.isFinite(d.confidence_threshold) ? d.confidence_threshold.toFixed(2) : '—'],
    ['Confirmation rule', d.confirmation ?? '—'],
  ];
  if (h.loaded) {
    rows.push(['Hazard model (EXPERIMENTAL)', `${h.model} (${h.input_size} px, every ${h.every_n_frames} frames)`]);
    const spoken = Object.entries(h.classes ?? {}).filter(([, c]) => c.status === 'experimental').map(([name]) => name);
    rows.push(['Hazard classes spoken', spoken.length ? spoken.join(', ') : 'none (no class passed the held-out gate)']);
  } else {
    rows.push(['Hazard model (EXPERIMENTAL)', h.enabled ? `failed to load: ${h.error ?? 'unknown error'}` : 'off']);
  }
  return rows;
}
