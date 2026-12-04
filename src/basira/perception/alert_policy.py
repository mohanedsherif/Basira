"""
perception/alert_policy.py — Event-based alert decisions per tracked object.

Pure logic (no camera, no model, no clock of its own: every call takes `now`, a monotonic
time), so every decision is tested frame by frame with a fake clock.

Why it exists: the earlier rules were timers. A person standing still at the same distance got
"Danger! Person is very close" again every DANGER_COOLDOWN seconds, and "Someone is ahead of
you" again every announcement cooldown, although nothing had changed. A timer cannot tell an
unchanged scene from a new one; this module keeps per-object state and speaks on CHANGE.

State per object (one AlertState, keyed by track id):

    unseen -> confirmed -> announced -> unchanged (silent)
                               |             |
                               |             +-> meaningful change -> re-announce -> unchanged
                               |                 (label settles on a new class, moves into the
                               |                  path ahead, settles on a new side)
                               +-> absent: kept ALERT_REASSOC_SECONDS so a re-created track of the
                                   same object inherits its state; then expired (new event later)

    Close range (box share of the view; NOT a measured distance), with hysteresis:
        outside --(share >= T)--> close, not yet announced --(spoken)--> close, announced
        close, announced --(share stays >= T*EXIT_FACTOR)--> silent
        close, announced --(share grows by ESCALATION_GROWTH for N frames)--> escalation: spoken again
        close --(share < T*EXIT_FACTOR for EXIT_SECONDS)--> outside (re-entering is a new event)

    Approach (box growth -> time to contact) is an episode too: one warning per episode, a new
    episode only after the growth has stopped for APPROACH_CLEAR_SECONDS.

Safety trade-offs (explicit, see docs/alert_policy.md):
  * An unchanged close object is said once. The wearer walking towards it makes its box grow,
    which is an escalation and is spoken again; an unchanged box means unchanged relative
    geometry. An optional reminder (DANGER_REMINDER_SECONDS, off by default) exists for
    deployments that want one.
  * The box share is a proxy for closeness, never a distance in metres.
  * Head movement shifts every box. Lateral updates need DIRECTION_DWELL_SECONDS of stable side
    and are at most one per DIRECTION_UPDATE_GAP per object, which bounds chatter while
    scanning; it does not separate head movement from object movement (a known limitation).
"""

from collections import Counter
from dataclasses import dataclass

from .alerts import PRIORITY_RANK
from .tracking import iou

AHEAD = 1
MAX_STATES = 64          # hard bound on remembered objects


@dataclass
class AlertParams:
    exit_factor: float = 0.8           # leave close range below T * this ...
    exit_seconds: float = 1.0          # ... for this long
    escalation_growth: float = 1.5     # share must grow by this factor over the last spoken one
    escalation_frames: int = 2         # on this many consecutive frames
    reminder_seconds: float = 0.0      # 0 = no timed reminder for an unchanged close object
    direction_dwell: float = 0.6       # a new side must hold this long before it is news
    direction_update_gap: float = 4.0  # at most one lateral update per object per this many s
    label_dwell: float = 0.4           # a new class must hold this long before it is news
    reassoc_seconds: float = 3.0       # a lost object's state is kept this long for re-association
    reassoc_iou: float = 0.2
    approach_clear_seconds: float = 1.0
    approach_min_gap: float = 8.0      # guardrail between two approach warnings of one object
    distance_change_m: float = 1.0     # a spoken distance is news again after changing by at
    distance_change_share: float = 0.25  # least this many metres AND this share of it,
    distance_dwell: float = 0.6        # held this long (single-frame estimates jitter)


@dataclass
class AlertState:
    label: str
    box: tuple
    last_seen: float
    # descriptive announcement
    spoken_at: float = None
    spoken_label: str = None
    spoken_direction: int = None
    label_cand: str = None
    label_since: float = None
    dir_cand: int = None
    dir_since: float = None
    spoken_dist: float = None          # metres in the last description; None = said without
    dist_moved_since: float = None     # when the estimate first differed enough from it
    # close range
    close: bool = False
    close_announced: bool = False
    close_announced_at: float = None
    close_announced_ratio: float = 0.0
    below_since: float = None
    escalate_frames: int = 0
    # approach
    approach_active: bool = False
    approach_clear_since: float = None
    approach_warned_at: float = None


class AlertPolicy:
    def __init__(self, params=None, priority_of=None):
        self.p = params or AlertParams()
        self._priority_of = priority_of or (lambda label: "low")
        self._states = {}            # track id -> AlertState
        self._live = set()           # ids seen in the current frame
        self.suppressed = Counter()  # reason -> count, for diagnostics
        self.events = Counter()      # event kind -> count

    # ── State bookkeeping ───────────────────────────────
    def begin_frame(self, now, tracker_ids=()):
        """Forget objects absent longer than reassoc_seconds; bound the memory.
        `tracker_ids`: ids the tracker still holds. Their states are never handed to a new
        track: the tracker may still match them, and that object must keep its own state."""
        self._live = set(tracker_ids)
        stale = [k for k, s in self._states.items() if now - s.last_seen > self.p.reassoc_seconds]
        for k in stale:
            del self._states[k]
        if len(self._states) > MAX_STATES:
            for k, _ in sorted(self._states.items(), key=lambda kv: kv[1].last_seen)[:len(self._states) - MAX_STATES]:
                del self._states[k]

    def observe(self, track, now):
        """The state of this track, created (or inherited from a just-lost track of the same
        object) on first sight. Call once per track per frame, before any decision."""
        state = self._states.get(track.id)
        if state is None:
            state = self._inherit(track) or AlertState(track.label, track.box, now)
            self._states[track.id] = state
        self._live.add(track.id)
        state.box, state.last_seen = track.box, now
        if track.label != state.label_cand:
            state.label_cand, state.label_since = track.label, now
        if track.direction != state.dir_cand:
            state.dir_cand, state.dir_since = track.direction, now
        return state

    def _inherit(self, track):
        """A new track id overlapping a recently lost object of the same class is the same
        object re-detected (the tracker forgets after a short miss). Live tracks are never
        candidates, so a second real object next to the first is not merged into it."""
        best, best_overlap = None, self.p.reassoc_iou
        for key, s in self._states.items():
            if key in self._live or s.label != track.label:
                continue
            overlap = iou(track.box, s.box)
            if overlap >= best_overlap:
                best, best_overlap = key, overlap
        if best is None:
            return None
        self.events["reassociated"] += 1
        return self._states.pop(best)

    @property
    def size(self):
        return len(self._states)

    def _rank(self, label):
        return PRIORITY_RANK.get(self._priority_of(label), 3)

    # ── Close range ─────────────────────────────────────
    def close_update(self, state, ratio, threshold, now):
        """Returns "new", "escalation" or "reminder" when a close-range alert is due, else None.
        Nothing is marked as said here: call close_announced() once it was actually queued."""
        if ratio >= threshold:
            state.close = True
        if not state.close:
            return None
        if ratio < threshold * self.p.exit_factor:
            if state.below_since is None:
                state.below_since = now
            if now - state.below_since >= self.p.exit_seconds:
                state.close = state.close_announced = False
                state.below_since, state.escalate_frames = None, 0
                self.events["close_exit"] += 1
            return None
        state.below_since = None
        if not state.close_announced:
            return "new"
        if ratio >= state.close_announced_ratio * self.p.escalation_growth:
            state.escalate_frames += 1
            if state.escalate_frames >= self.p.escalation_frames:
                return "escalation"
        else:
            state.escalate_frames = 0
        if self.p.reminder_seconds > 0 and now - state.close_announced_at >= self.p.reminder_seconds:
            return "reminder"
        self.suppressed["close: unchanged, already said"] += 1
        return None

    def close_announced(self, state, ratio, now, kind):
        state.close_announced, state.close_announced_at = True, now
        state.close_announced_ratio, state.escalate_frames = ratio, 0
        self.events[f"close_{kind}"] += 1

    # ── Approach ────────────────────────────────────────
    def approach_update(self, state, approaching, now):
        """`approaching`: the time-to-contact rule holds on this frame. True when a warning is
        due: the first frame of a new approach episode, outside close range, and not within the
        guardrail gap of the previous warning for this object."""
        if not approaching:
            if state.approach_active:
                if state.approach_clear_since is None:
                    state.approach_clear_since = now
                if now - state.approach_clear_since >= self.p.approach_clear_seconds:
                    state.approach_active, state.approach_clear_since = False, None
            return False
        state.approach_clear_since = None
        if state.approach_active:
            self.suppressed["approach: same episode"] += 1
            return False
        state.approach_active = True
        if state.close:
            self.suppressed["approach: already in close range"] += 1
            return False
        if state.approach_warned_at is not None and now - state.approach_warned_at < self.p.approach_min_gap:
            self.suppressed["approach: guardrail gap"] += 1
            return False
        return True

    def approach_announced(self, state, now):
        state.approach_warned_at = now
        self.events["approach"] += 1

    # ── Descriptive announcement ────────────────────────
    def describe_reason(self, state, track, now, dist=None):
        """Why this object should be (re)announced now, or None. Never a timer. `dist` is this
        frame's distance estimate in metres (None without a validated calibration)."""
        if state.spoken_at is None:
            return "new"
        moved = self._distance_moved(state, dist, now)
        if track.label != state.spoken_label:
            if self._rank(track.label) < self._rank(state.spoken_label):
                return "relabel_urgent"
            if now - state.label_since >= self.p.label_dwell:
                return "relabel"
        if track.direction != state.spoken_direction:
            if track.direction == AHEAD:
                return "moved_ahead"
            if now - state.dir_since >= self.p.direction_dwell \
                    and now - state.spoken_at >= self.p.direction_update_gap:
                return "moved_side"
        if moved and now - state.spoken_at >= self.p.direction_update_gap:
            return "distance"
        self.suppressed["describe: unchanged, already said"] += 1
        return None

    def _distance_moved(self, state, dist, now):
        """True once the estimate has differed from the spoken distance by the change threshold
        for distance_dwell seconds. An object first said without metres gets them once known."""
        if dist is None:
            state.dist_moved_since = None
            return False
        if state.spoken_dist is not None:
            change = abs(dist - state.spoken_dist)
            far = (change >= self.p.distance_change_m
                   and change >= self.p.distance_change_share * state.spoken_dist)
        else:
            far = True
        if not far:
            state.dist_moved_since = None
            return False
        if state.dist_moved_since is None:
            state.dist_moved_since = now
        return now - state.dist_moved_since >= self.p.distance_dwell

    def described(self, state, track, now, kind=None, dist=None):
        state.spoken_at, state.spoken_label, state.spoken_direction = now, track.label, track.direction
        state.spoken_dist, state.dist_moved_since = dist, None
        if kind:
            self.events[f"describe_{kind}"] += 1

    def snapshot(self):
        return {"tracked_objects": self.size, "events": dict(self.events),
                "suppressed": dict(self.suppressed)}
