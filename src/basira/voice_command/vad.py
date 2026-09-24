"""
voice_command/vad.py — Voice activity detection: cut a continuous PCM stream
into single spoken utterances.

-------------------------------------------------------------------------------
ADAPTED from Omi by Based Hardware (https://github.com/BasedHardware/omi,
commit 29b3c32), MIT, Copyright (c) 2024 Based Hardware Contributors
(licenses/OMI-MIT.txt):
  - backend/utils/stt/vad.py       -> _get_session(), make_fresh_state(),
                                      run_vad_window()  (near-verbatim)
  - backend/utils/stt/vad_gate.py  -> UtteranceSegmenter: Omi's VADStreamingGate
                                      SILENCE / SPEECH / HANGOVER state machine,
                                      pre-roll buffer, start/continue thresholds,
                                      cross-chunk window buffering, PCM remainder
                                      handling.
Changed for Basira: instead of gating audio into a live Deepgram socket, the
gate *collects* each utterance and returns it when the hangover expires, so it
can be transcribed and matched to a command. Hangover shortened (4000 -> 700 ms)
for snappy command response; added min/max utterance length. Removed: Redis
caching, hosted-VAD fallback, Prometheus metrics, Deepgram timestamp remapping,
KeepAlive/Finalize handling.

The model is Silero VAD v6 (models/silero_vad.onnx, MIT, (c) Silero Team,
https://github.com/snakers4/silero-vad), the same file Omi ships.
-------------------------------------------------------------------------------
"""

import threading
from collections import deque
from enum import Enum

import numpy as np

from ..config import Config

# Silero VAD v6 at 16 kHz: 512-sample windows (32 ms) plus a 64-sample context
# tail from the previous window prepended to each inference call.  (Omi)
VAD_SAMPLE_RATE     = 16000
VAD_WINDOW_SAMPLES  = 512
VAD_CONTEXT_SAMPLES = 64
_STATE_SHAPE        = (2, 1, 128)
_SAMPLE_WIDTH       = 2   # PCM16

_session      = None
_session_lock = threading.Lock()


def _get_session():
    """Lazy-init the shared ONNX session (singleton, thread-safe).  (Omi)"""
    global _session
    if _session is not None:
        return _session
    with _session_lock:
        if _session is None:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            opts.log_severity_level = 3
            _session = ort.InferenceSession(Config.VAD_MODEL_PATH, sess_options=opts)
    return _session


def make_fresh_state():
    """Zeroed recurrent state + context for a new stream.  (Omi)"""
    return (np.zeros(_STATE_SHAPE, dtype=np.float32),
            np.zeros((1, VAD_CONTEXT_SAMPLES), dtype=np.float32))


def run_vad_window(audio_window, state, context):
    """Speech probability for one 512-sample float32 window.  (Omi)

    Returns (probability, new_state, new_context).
    """
    audio_2d = audio_window.reshape(1, -1).astype(np.float32)
    x = np.concatenate([context, audio_2d], axis=1)   # context is required by Silero
    output, new_state = _get_session().run(
        None, {"input": x, "state": state, "sr": np.array(VAD_SAMPLE_RATE, dtype=np.int64)})
    return float(output[0][0]), new_state, audio_2d[:, -VAD_CONTEXT_SAMPLES:]


class State(str, Enum):
    SILENCE  = "silence"
    SPEECH   = "speech"
    HANGOVER = "hangover"


class UtteranceSegmenter:
    """Feed 16 kHz mono PCM16 chunks; get back complete utterances as bytes.

    State machine from Omi's VADStreamingGate:
      SILENCE  --speech-->  SPEECH  --silence-->  HANGOVER
      HANGOVER --speech-->  SPEECH
      HANGOVER --silence longer than hangover_ms--> SILENCE  (utterance emitted)
    A short pre-roll of audio before speech onset is kept so the first syllable
    isn't clipped.
    """

    def __init__(self, sample_rate=16000):
        if sample_rate != VAD_SAMPLE_RATE:
            raise ValueError("UtteranceSegmenter expects 16 kHz audio")
        self.sample_rate  = sample_rate
        self.start_thresh = Config.VAD_SPEECH_THRESHOLD
        # A continue threshold above the start threshold is not hysteresis.  (Omi)
        self.cont_thresh  = min(Config.VAD_SPEECH_THRESHOLD, Config.VAD_CONTINUE_THRESHOLD)
        self.pre_roll_ms  = Config.VAD_PRE_ROLL_MS
        self.hangover_ms  = Config.VAD_HANGOVER_MS
        self.min_speech_ms = Config.VAD_MIN_SPEECH_MS
        self.max_ms       = Config.VAD_MAX_UTTERANCE_S * 1000
        _get_session()    # fail fast if onnxruntime or the model is missing
        self.reset()

    def reset(self):
        self._vad_state, self._vad_context = make_fresh_state()
        self._vad_buffer   = np.array([], dtype=np.float32)
        self._pcm_remainder = b""
        self._state        = State.SILENCE
        self._pre_roll     = deque()
        self._pre_roll_ms  = 0.0
        self._utterance    = bytearray()
        self._cursor_ms    = 0.0
        self._last_speech_ms = 0.0
        self._speech_ms    = 0.0

    @property
    def in_speech(self):
        return self._state != State.SILENCE

    def _ms(self, pcm):
        return len(pcm) / (_SAMPLE_WIDTH * self.sample_rate) * 1000.0

    def _run_vad(self, pcm):
        """True if any complete window in this chunk is speech.  (Omi _run_vad)"""
        # A chunk can end mid-sample; carry the odd byte into the next chunk.
        data = self._pcm_remainder + pcm
        cut = len(data) - len(data) % _SAMPLE_WIDTH
        self._pcm_remainder, data = data[cut:], data[:cut]
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
        self._vad_buffer = np.concatenate([self._vad_buffer, samples])

        threshold = self.start_thresh if self._state == State.SILENCE else self.cont_thresh
        is_speech = False
        while len(self._vad_buffer) >= VAD_WINDOW_SAMPLES:
            window = self._vad_buffer[:VAD_WINDOW_SAMPLES]
            self._vad_buffer = self._vad_buffer[VAD_WINDOW_SAMPLES:]
            prob, self._vad_state, self._vad_context = run_vad_window(
                window, self._vad_state, self._vad_context)
            if prob > threshold:
                is_speech = True
        return is_speech

    def process(self, pcm):
        """Process one chunk. Returns a finished utterance (bytes) or None."""
        if not pcm:
            return None
        is_speech = self._run_vad(pcm)
        chunk_ms = self._ms(pcm)
        self._cursor_ms += chunk_ms
        if is_speech:
            self._last_speech_ms = self._cursor_ms
            self._speech_ms += chunk_ms

        if self._state == State.SILENCE:
            self._pre_roll.append(pcm)
            self._pre_roll_ms += chunk_ms
            while self._pre_roll_ms > self.pre_roll_ms and len(self._pre_roll) > 1:
                self._pre_roll_ms -= self._ms(self._pre_roll.popleft())
            if is_speech:
                self._state = State.SPEECH
                self._utterance = bytearray(b"".join(self._pre_roll))
                self._pre_roll.clear()
                self._pre_roll_ms = 0.0
                self._speech_ms = chunk_ms
            return None

        self._utterance.extend(pcm)
        if self._state == State.SPEECH and not is_speech:
            self._state = State.HANGOVER
        elif self._state == State.HANGOVER and is_speech:
            self._state = State.SPEECH

        ended = (self._state == State.HANGOVER
                 and self._cursor_ms - self._last_speech_ms > self.hangover_ms)
        if ended or self._ms(self._utterance) >= self.max_ms:
            return self._finish()
        return None

    def _finish(self):
        audio, speech_ms = bytes(self._utterance), self._speech_ms
        self._state = State.SILENCE
        self._utterance = bytearray()
        self._speech_ms = 0.0
        if speech_ms < self.min_speech_ms:
            return None   # a click or cough, not a command
        return audio
