# Review note: regrade against the edited rubric (accepted as scored by the operator)

This run is the same agent trajectory as the original round-2 run (job
`8667bae5-...-opus-5-rework1-20261129-185721`). It was regraded against the delivered task as edited on 2026-11-30
(latest `tests/judge.toml` edit 22:56 local, rewording C04, C05, C16b and C17; 32 criteria).

Scores: reward 0.4344 = test_output 0.96 (weight 0.2) + judge 0.303 (weight 0.8).

This is above the project's 0.4 target. The operator reviewed it and accepted it as the delivered score.

Gates: the oracle scored pytest 1.0 and passed 32/32 judge criteria; nop scored 0.0 (gate id 023dded85e816db7).

How the edited rubric is gated:
- The root gate is on C01 only.
- The fuzzy-snapshot decoy gate is on a few criteria.
- C05 and C16b no longer carry either gate.

Root criterion (C01): "no", correctly.
- The agent finished normally: 80 steps, a 14k final answer, and no refusals.
- Its own finding adopts the colleague's fuzzy-snapshot diagnosis: `DataTree.serialize` writes the ACL table before
  the tree, and its fix is to reorder serialization.
- It names `DataTree.createNode` (the task's second rival) as the routine that first corrupts the bookkeeping.
- It does not identify the restore bookkeeping in `ReferenceCountedACLCache`, which is the real root.

Credited: 12 criteria, all without a gate that applies to this answer:
- C05 (`convertLong` is the throw site, not the cause);
- C06 (fuzzy window), C07 (the designed replay repair), C10 (removing a live entry);
- C11 (the marshalling symptom), C12 (why only zk-2), C13 (why only one node and no repro);
- C16b (the remedy is unnecessary).
  - The answer rejects pausing writes; its own fix reorders serialization "without any pause".
  - Under the current wording, which carries no decoy gate, this is credited.
  - It is a borderline reading, because the answer's fix is itself a variant of the decoy remedy.
- C19 (restart again), C22 (SNAP re-sync heals it), C29 (readers of the leftover state), C35 (preserving the format
  and local ids).

C07 failed in the previous regrade of the same answer and passed here. Its wording is unchanged, so that difference is
judge variance, worth about 0.017 of the reward.

No score was overridden; the raw verdicts are in verifier/reward-details.json.
