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

Delivery: queued is not heard. begin() marks an alert as said when it is queued, so nothing is
queued twice; settle() is told what became of it. Heard to the end: it stays said. Interrupted,
expired or discarded: the object goes back to what the wearer really heard about it last, and the
rules above decide again on a later frame. So a retry is never a replay: it needs a frame that shows
the object now, is worded from that frame, and does not happen when the reason has gone. Pauses
between attempts and a cap on sentences cut off midway keep it from chattering.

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
from dataclasses import dataclass, field

from .alerts import PRIORITY_RANK
from .tracking import iou

AHEAD = 1
MAX_STATES = 64          # hard bound on remembered objects

DESCRIBE, CLOSE, APPROACH, IDENTITY = "describe", "close", "approach", "identity"
WARNINGS = (CLOSE, APPROACH)
LOST_SECONDS = 15.0      # an announcement with no outcome after this long no longer holds others back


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
    retry_seconds: float = 1.0         # pause after an alert that was not heard to the end ...
    retry_max: float = 4.0             # ... doubling to this for ordinary announcements
    max_interrupted: int = 2           # an ordinary sentence cut off more often than this counts as said


@dataclass(eq=False)                   # compared by identity
class Announcement:
    """One alert on its way to the wearer. The facts are those of the sentence, not of now."""
    kind: str                          # DESCRIBE, CLOSE, APPROACH or IDENTITY
    state: object                      # AlertState, or None (legacy timer rules, depth obstacle)
    label: str
    direction: int = None
    dist: float = None
    ratio: float = 0.0
    attempt: int = 1
    text: str = None
    entry: dict = None                 # its line in the detector's alert list
    lead: object = None                # an announcement of the same sentence already on its way
    followers: list = field(default_factory=list)
    follow_ups: list = field(default_factory=list)   # (en, ar) details said once this was heard
    valid: object = None
    on_settled: object = None
    settled: bool = False
    seq: int = 0                       # order of queueing
    begun: float = None


@dataclass
class Slot:
    """The delivery of one kind of alert about one object."""
    current: object = None             # the latest Announcement, until it is settled
    failed: object = None              # the last one that was not heard, while still to be said
    failures: int = 0
    interrupted: int = 0
    retry_at: float = float("-inf")

    def waiting(self, label, direction, now):
        """The same thing was just tried in vain. Anything different may be said at once."""
        return (now < self.retry_at and self.failed is not None
                and (self.failed.label, self.failed.direction) == (label, direction))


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
    approach_due: bool = False         # this episode's warning was not heard yet
    # delivery
    seen_at: float = None              # capture time of the last frame that showed the object
    heard: tuple = None                # (at, label, direction, dist) of the last description heard
    heard_close: tuple = None          # (at, ratio) of the last close-range alert heard
    describe_slot: Slot = field(default_factory=Slot)
    close_slot: Slot = field(default_factory=Slot)
    approach_slot: Slot = field(default_factory=Slot)


class AlertPolicy:
    def __init__(self, params=None, priority_of=None):
        self.p = params or AlertParams()
        self._priority_of = priority_of or (lambda label: "low")
        self._states = {}            # track id -> AlertState
        self._live = set()           # ids seen in the current frame
        self.suppressed = Counter()  # reason -> count, for diagnostics
        self.events = Counter()      # event kind -> count
        self.delivery = Counter()    # queued, started, completed, interrupted, expired, discarded, retries
        self.discarded = Counter()   # why the discarded ones were
        self._seq = 0
        self._repeating = None       # the repeated description on its way: only one at a time
        self._close_waiting = ()     # close-range warnings not audible yet; replaced, never changed,
                                     # because the voice thread reads it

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

    def observe(self, track, now, seen_at=None):
        """The state of this track, created (or inherited from a just-lost track of the same
        object) on first sight. Call once per track per frame, before any decision. `seen_at`: when
        the frame was captured, which on a slow or stalled stream is well before `now`."""
        state = self._states.get(track.id)
        if state is None:
            state = self._inherit(track) or AlertState(track.label, track.box, now)
            self._states[track.id] = state
        self._live.add(track.id)
        state.box, state.last_seen = track.box, now
        state.seen_at = now if seen_at is None else seen_at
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

    # ── Delivery ────────────────────────────────────────
    def begin(self, kind, state, track, now, reason=None, dist=None, ratio=0.0):
        """An alert about this object is about to be queued: mark it as said, until settle() knows
        better. A warning names the object, so it covers the description too."""
        slot = {CLOSE: state.close_slot, APPROACH: state.approach_slot}.get(kind, state.describe_slot)
        ann = Announcement(kind, state, track.label, track.direction, dist, ratio)
        again = slot.failed is not None and slot.failed.kind == kind
        if again and (slot.failed.label, slot.failed.direction) != (track.label, track.direction) \
                and kind not in WARNINGS:
            slot.failures = slot.interrupted = 0                  # another sentence: count afresh
        if again:
            ann.attempt, ann.entry = slot.failed.attempt + 1, slot.failed.entry
        self._seq += 1
        ann.seq, ann.begun = self._seq, now
        if kind == DESCRIBE and again:
            self._repeating = ann
        elif kind == CLOSE:
            self._close_waiting += (ann,)
        slot.current = state.describe_slot.current = ann
        if kind == CLOSE:
            state.close_announced, state.close_announced_at = True, now
            state.close_announced_ratio, state.escalate_frames = ratio, 0
        elif kind == APPROACH:
            state.approach_due, state.approach_warned_at = False, now
        self._describe(state, now, track.label, track.direction, dist)
        self.delivery["queued"] += 1
        if again:
            self.delivery["retries"] += 1
        elif kind != IDENTITY:
            self.events[kind if reason is None else f"{kind}_{reason}"] += 1
        return ann

    @staticmethod
    def _describe(state, at, label, direction, dist):
        state.spoken_at, state.spoken_label, state.spoken_direction = at, label, direction
        state.spoken_dist, state.dist_moved_since = dist, None

    def started(self, ann):
        """Its audio began, or it is over."""
        if ann in self._close_waiting:
            self._close_waiting = tuple(a for a in self._close_waiting if a is not ann)

    def relevant(self, ann, now, max_age):
        """May this queued sentence still be said? Asked by the voice thread right before playback.

        A description must match the object as it is now, on a fresh frame. A first warning is
        dropped only on evidence that it no longer applies, never because the object was missed:
        something that fills the view is easily lost by the detector. A repeated one needs a fresh
        sighting too."""
        state = ann.state
        fresh = state.seen_at is not None and now - state.seen_at <= max_age
        if ann.kind in WARNINGS and ann.attempt > 1 and not fresh:
            return False
        if ann.kind == CLOSE:
            return state.close
        if ann.kind == APPROACH:
            return state.approach_active and not state.close_announced
        # "Warning, car, ahead" has the voice priority of a danger warning, so it would be played first
        # if it was queued first. "Stop immediately" does not wait behind descriptions.
        if any(close.seq > ann.seq and now - close.begun < LOST_SECONDS for close in self._close_waiting):
            return False
        return fresh and (state.label_cand, state.dir_cand) == (ann.label, ann.direction)

    def settle(self, ann, status, outcome, now):
        """What became of an announcement (`status`: completed, interrupted, expired, discarded;
        `outcome`: the voice engine's own word for it). Called on the detector thread."""
        self.delivery[status] += 1
        if status == "discarded":
            self.discarded[outcome] += 1
        self.started(ann)
        if self._repeating is ann:
            self._repeating = None
        state = ann.state
        if state is None:
            return
        slots = [state.describe_slot]
        if ann.kind in WARNINGS:
            slots.append(state.close_slot if ann.kind == CLOSE else state.approach_slot)
        heard = status == "completed"
        if status == "interrupted" and ann.kind not in WARNINGS \
                and state.describe_slot.interrupted >= self.p.max_interrupted:
            heard = True
            self.events["gave_up_interrupted"] += 1
        if heard:
            state.heard = (now, ann.label, ann.direction, ann.dist)
            if ann.kind == CLOSE and state.close:
                state.heard_close = (now, ann.ratio)
        for slot in slots:
            if slot.current is not ann:
                continue                  # something newer was said, or the episode is over
            if heard:
                slot.current = slot.failed = None
                slot.failures, slot.interrupted, slot.retry_at = 0, 0, float("-inf")
            else:
                self._undo(ann, state, slot, status, outcome, now)

    def _undo(self, ann, state, slot, status, outcome, now):
        """Not heard: back to what was heard last. The rules decide whether it is still due."""
        slot.current, slot.failed = None, ann
        if outcome == "invalid":
            slot.retry_at = now           # nothing was wrong but the facts: say the new ones at once
        else:
            pause = self.p.retry_seconds if ann.kind in WARNINGS else min(
                self.p.retry_max, self.p.retry_seconds * 2 ** min(slot.failures, 8))
            slot.failures += 1
            slot.interrupted += status == "interrupted"
            slot.retry_at = now + pause
        if slot is state.describe_slot:
            self._describe(state, *(state.heard or (None, None, None, None)))
        elif ann.kind == CLOSE:
            at, ratio = state.heard_close or (None, 0.0)
            state.close_announced, state.close_announced_at = at is not None, at
            state.close_announced_ratio = ratio
        else:
            state.approach_warned_at = None
            state.approach_due = state.approach_active

    # ── Close range ─────────────────────────────────────
    def close_update(self, state, ratio, threshold, now):
        """Returns "new", "escalation" or "reminder" when a close-range alert is due, else None.
        Nothing is marked as said here: call begin(CLOSE, ...) when it is queued."""
        if ratio >= threshold:
            state.close = True
        if not state.close:
            return None
        if ratio < threshold * self.p.exit_factor:
            if state.below_since is None:
                state.below_since = now
            if now - state.below_since >= self.p.exit_seconds:
                state.close = state.close_announced = False
                state.heard_close, state.close_slot = None, Slot()
                state.below_since, state.escalate_frames = None, 0
                self.events["close_exit"] += 1
            return None
        state.below_since = None
        if now < state.close_slot.retry_at:
            self.suppressed["close: pause before a retry"] += 1
            return None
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

    # ── Approach ────────────────────────────────────────
    def approach_update(self, state, approaching, now):
        """`approaching`: the time-to-contact rule holds on this frame. True when a warning is
        due: the first frame of a new approach episode, outside close range, and not within the
        guardrail gap of the previous warning for this object; or later in the episode, while it is
        still approaching, when the warning was not heard."""
        if not approaching:
            if state.approach_active:
                if state.approach_clear_since is None:
                    state.approach_clear_since = now
                if now - state.approach_clear_since >= self.p.approach_clear_seconds:
                    state.approach_active, state.approach_clear_since = False, None
                    state.approach_due, state.approach_slot = False, Slot()
            return False
        state.approach_clear_since = None
        if state.approach_active:
            if state.approach_due and not state.close:
                if now >= state.approach_slot.retry_at:
                    return True
                self.suppressed["approach: pause before a retry"] += 1
                return False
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

    # ── Descriptive announcement ────────────────────────
    def describe_reason(self, state, track, now, dist=None):
        """Why this object should be (re)announced now, or None. Never a timer. `dist` is this
        frame's distance estimate in metres (None without a validated calibration)."""
        if state.describe_slot.waiting(track.label, track.direction, now):
            self.suppressed["describe: pause before a retry"] += 1
            return None
        repeating, failed = self._repeating, state.describe_slot.failed
        if failed is not None and (failed.label, failed.direction) == (track.label, track.direction) \
                and repeating is not None and now - repeating.begun < LOST_SECONDS:
            self.suppressed["describe: another retry is on its way"] += 1
            return None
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

    def snapshot(self):
        return {"tracked_objects": self.size, "events": dict(self.events),
                "suppressed": dict(self.suppressed), "delivery": dict(self.delivery),
                "discarded": dict(self.discarded)}
