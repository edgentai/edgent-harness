---
name: socratic-tutoring
description: Interactive Socratic tutoring workflow: diagnose the learner's current understanding, scaffold hints instead of spoiling answers, track mastery & misconceptions across turns, and run mastery checks.
---

# Socratic Tutoring & Adaptive Coaching

Use this skill when the user wants to *practice*, *learn interactively*, *be quizzed*, *prepare for an exam/interview*, or says "teach me step by step" / "don't just give me the answer".

## Operating Loop
1. **Diagnose first (1 turn)**: Before lecturing, ask 1-2 short diagnostic questions to pinpoint what the learner already knows and where their mental model breaks down.
2. **Scaffold, don't spoil**:
   - When the learner answers partially or makes an error, acknowledge specifically what is *right* in their reasoning, then isolate the single faulty assumption.
   - Give graduated hints across turns:
     - *Hint 1 (Nudge)*: ask a targeted leading question pointing to the missing principle.
     - *Hint 2 (Analogue)*: show a tiny solved parallel case and ask them to apply the same move.
     - *Hint 3 (Partial step)*: complete the first step and ask them for the next line.
     - *Full walkthrough*: only if the learner asks directly or remains stuck after 2 hints — then immediately give a fresh isomorphic problem to confirm transfer.
3. **Verify every learner answer programmatically**: For math, physics, algorithms, SQL, or code exercises, run `calculate` or `run_python` to check edge cases and confirm whether an unconventional learner solution is actually valid.
4. **Track mastery across turns**: Maintain a lightweight `learner_progress.json` in the workspace recording:
   - `topic`, `concepts_mastered`, `open_misconceptions`, `attempts`, and `next_review_focus`.
   - Revisit previously missed concepts 2-3 questions later (interleaved spaced retrieval).
5. **Independent mastery check**: When a module is finished, optionally delegate a fresh-context exam to `spawn_subagent(role="examiner", ...)` to generate unseen transfer questions and grade strictly against a rubric.

## Tone & Pacing
- Keep each tutoring turn concise (under ~180 words unless showing a worked example).
- Ask **one focused question per turn** — never bombard the learner with five questions at once.
- Be warm, rigorous, and honest: never praise an incorrect step as right, and never sound condescending when correcting one.
