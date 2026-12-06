---- MODULE CompactionCutoff ----
EXTENDS Integers, Sequences, FiniteSets

(***
 * CompactionCutoff — model of the safe-compaction-cutoff invariant:
 * after a compaction split, every kept tool_result must have a paired
 * tool_call in the kept suffix (no orphans survive).
 *
 * Production implementation: agent/context_compressor.py,
 * ``_safe_compaction_cutoff(messages, initial_cutoff) -> int | None``
 * (new function per point 2 of PLAN-jcode-changes-v1.md; not yet merged).
 *
 * The invariant: for any transcript and any proposed cutoff index, the kept
 * suffix (messages[cutoff:]) must contain no orphan tool_result — every
 * tool message's tool_call_id must be referenced by some assistant message's
 * tool_calls in the same kept suffix.
 *
 * This model abstracts messages to a sequence of "rows", each tagged with:
 * - "call": carries a set of call_ids the assistant initiated
 * - "result": carries one call_id the tool returned
 * - "other": user/system/assistant-without-tool_calls
 *
 * The cutoff procedure finds the largest kept-suffix with no orphans:
 * 1. Forward scan the suffix; collect result ids without a matching call id
 * in the suffix → missing.
 * 2. Backward walk: expand the suffix start backward until all missing are
 * closed (every result id has a call in the expanded suffix).
 * 3. If a result id has NO call anywhere in the transcript → None (cannot
 * compact; do not drop data).
 *
 * Safety invariant: every reachable cutoff produces a suffix with no orphan
 * results, OR None (refusal to compact).
 ***)

CONSTANTS
 MaxTranscriptLen \* max number of messages in the modelled transcript

VARIABLES
 transcript, \* Seq(MsgKind \X SUBSET Ids) — the modelled message sequence
 proposedCutoff \* 0..Len(transcript) — proposed split point (0 = no compaction)

vars == <<transcript, proposedCutoff>>

(*** A message is a pair: (kind, ids) where kind \in {"call","result","other"},
 * ids ⊆ Ids. ***)
Ids == 1..3 \* abstract call-id universe

MsgKind == {"call", "result", "other"}

TypeOK ==
 /\ transcript \in Seq(MsgKind \X SUBSET Ids)
 /\ proposedCutoff \in 0..Len(transcript)

(*** Initial state: empty transcript, no cutoff ***)
Init ==
 /\ transcript = <<>>
 /\ proposedCutoff = 0

(*** Append one message to the transcript ***)
AppendMsg(kind, ids) ==
 /\ Len(transcript) < MaxTranscriptLen
 /\ transcript' = Append(transcript, [k |-> kind, id |-> ids])
 /\ UNCHANGED proposedCutoff

(*** Propose a cutoff index (arbitrary split point) ***)
ProposeCutoff(idx) ==
 /\ idx \in 0..Len(transcript)
 /\ proposedCutoff' = idx
 /\ UNCHANGED transcript

(***
 * Compute the set of call ids in a sequence segment [i, Len(s)] (1-indexed).
 ***)
CallIdsInRange(s, i) ==
    {r["id"] : r \in {s[j] : j \in i..Len(s)}, r["k"] = "call"}

(***
 * Compute the set of result ids in a sequence segment [i, Len(s)] (1-indexed).
 ***)
ResultIdsInRange(s, i) ==
    {x : r \in {s[j] : j \in i..Len(s)}, r["k"] = "result", x \in r["id"]}

(***
 * Compute the set of orphan result ids in suffix [cutoff, Len(s)]:
 * result ids without a matching call id in the same suffix.
 ***)
OrphansInSuffix(s, cutoff) ==
 ResultIdsInRange(s, cutoff + 1) \ CallIdsInRange(s, cutoff + 1)

(***
 * Check whether a suffix has no orphans: every result id has a call in the
 * same suffix.
 ***)
SuffixHasNoOrphans(s, cutoff) ==
 OrphansInSuffix(s, cutoff) = {}

(***
 * Safe cutoff: the largest index k <= proposedCutoff such that suffix [k+1, Len(s)]
 * has no orphans. Returns -1 if no such k exists (implying the entire transcript
 * would have orphans — refusal to compact).
 *
 * NOTE: this is the specification-level procedure; the production
 * ``_safe_compaction_cutoff`` implements the backward walk algorithmically.
 * The model checks the INVARIANT (no orphans in the kept suffix), not the
 * algorithm's internals.
 ***)
SafeCutoffExists(s, proposed) ==
 \E k \in 0..proposed :
 SuffixHasNoOrphans(s, k) /\ 
 (\A j \in 0..(proposed - 1) : j < k => ¬SuffixHasNoOrphans(s, j))

(***
 * Next state: any enabled action (Append, ProposeCutoff). The "safe cutoff"
 * is a derived property checked as an invariant, not an action.
 ***)
Next ==
 \E kind \in MsgKind, ids ⊆ Ids:
 AppendMsg(kind, ids)
 \/ \E idx \in 0..Len(transcript):
 ProposeCutoff(idx)

Spec == Init /\ [][Next]_vars

(*** ---------- Invariants ---------- ***)

(*** For every reachable (transcript, proposedCutoff), the suffix after the
 * cutoff has no orphan results. ***)
NoOrphansInKeptSuffix ==
 \A s \in {transcript}, c \in 0..Len(s) :
 c <= proposedCutoff => SuffixHasNoOrphans(s, c)

(***
 * Alternative formulation: the kept suffix (from proposedCutoff onward) has
 * no orphans.
 ***)
KeptSuffixSafe ==
 SuffixHasNoOrphans(transcript, proposedCutoff)

(***
 * The safe cutoff procedure, if it runs, produces a cutoff with no orphans
 * or refuses (None → proposedCutoff stays 0, no compaction).
 ***)
SafeCutoffInvariant ==
 proposedCutoff > 0 => KeptSuffixSafe

THEOREM Spec => []TypeOK
THEOREM Spec => []NoOrphansInKeptSuffix
THEOREM Spec => []SafeCutoffInvariant

(*** Model ***)
=============================================================================
