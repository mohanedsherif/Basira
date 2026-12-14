# BASIRA — AI Agent Onboarding Kit

**Purpose:** Give a coding agent enough background, constraints, repo-discovery instructions, and acceptance tests to work safely on BASIRA, an offline-first AI smart-glasses graduation prototype for people with visual impairments.

**Use with:** Codex, Cursor, Claude Code, GitHub Copilot agents, or another coding assistant that can read the actual repository and run commands. These are **instructions and historical notes, not code fixes**. No implementation in this kit has been executed against your repository.

## Files and suggested reading order

1. `AGENTS.md` — mandatory repository working rules. Put in the **repository root** if there is no existing one; if one exists, merge rather than overwrite.
2. `BASIRA_PROJECT_CONTEXT.md` — architecture, evidence from Pi tests, prior failures, open blockers, and code locations. Read this **as historical context**, then verify current reality.
3. `BASIRA_MASTER_AGENT_PROMPT.md` — **copy-paste this entire file** into your coding agent to begin the integrated mission.
4. `BASIRA_TEST_AND_ACCEPTANCE_PLAN.md` — measurable test matrix, negative tests, safety cases, performance checks, and release gates.
5. `BASIRA_SPECIALIST_AGENT_PROMPTS.md` — optional focused prompts for perception, voice, Egyptian currency, lighting, reliability, and integration review.

## Recommended workflow

1. Open the *actual* BASIRA repository in the coding agent; do not work from a blank sample project.
2. Place the context/plan/docs in a docs folder such as `docs/ai_agents/`, or make them available to the agent by attachment. Put `AGENTS.md` at the root only after checking for an existing file.
3. Send the master prompt. Tell the agent whether it is working on a Windows development checkout, Pi checkout, or both.
4. Require a **read-only audit first**: actual git status, branch/commit, README, settings, code paths, tests, and hardware assumptions.
5. Require incremental implementation: one logical issue at a time with tests, diff, measured results, and rollback.
6. Deploy to Pi **only after** tests and with an explicit, verified rollback. Avoid changing hardware configuration, secrets, systemd, or production safety settings without a plan.
7. Ask it to maintain a short implementation log in `audit_reports/` or another existing reports directory, if present.

## Quick start commands

On the Raspberry Pi, the **previously observed** checkout was at `~/basira/app`; verify first:

```bash
cd ~/basira/app
pwd
git status --short 2>/dev/null || true
git rev-parse --short HEAD 2>/dev/null || true
find . -maxdepth 2 \( -iname '*readme*' -o -iname '*agents*' -o -iname '*contributing*' \) -print | head -60
```

**Do not overwrite an existing `AGENTS.md`:** compare and reconcile its rules. **Do not paste API tokens, Telegram credentials, SSH keys, or `.env` contents** into the agent or report.

## Primary product goals

- **No repetitive speech for an unchanged scene.** The same person at the same relative position should not produce repeated “Person very close” or normal “Person ahead” announcements on a timer.
- **Meaningful alerts on change.** New object, sustained relative movement, meaningful proximity increase, direction change, or genuine escalation should create a relevant alert. Head motion / camera jitter must not create a speech storm.
- **Never suppress a real escalating hazard** merely to achieve silence. Prioritize safety-sensitive warnings over descriptive chatter.
- **Reliable JBL microphone-to-speaker voice flow.** Correctly detect recording readiness, transcribe the user, choose the intended action, and play the generated answer through the headset.
- **Offline Egyptian banknote identification**, initially 20 and 100 EGP, later 1/5/10/20/50/100/200 EGP where applicable, recognizing both sides and design variants only when verified training data and model evidence support them.
- **Better low-light camera performance**, safely tested through exposure/illumination, with no unverified night-vision claims or dangerous direct wiring of LEDs to Pi pins.
- **Reproducible Pi deployment, tests, and rollback**, protecting the live camera, audio, and secret configuration.

## Reporting expectations

For each change: `Issue -> evidence -> files touched -> implementation -> tests -> on-device behavior -> performance -> remaining risks -> rollback`.
Use explicit categories: `Implemented`, `Automated-test verified`, `Pi live verified`, `Human-audio verified`, `Unverified`, `Blocked`. Those are different states.

## Important qualification

A previous conversation proposed a large Python text-replacement patch for danger/approach/announcement logic. **The user never demonstrated that it was applied and passed live testing. Treat it as an unverified proposal, not a known-good baseline.** It may have important problems with track-ID resets, threshold chatter, camera movement, and speech semantics. Inspect the current git diff before changing anything.
