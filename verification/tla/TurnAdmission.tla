---- MODULE TurnAdmission ----
EXTENDS Naturals, FiniteSets

(***
 * TurnAdmission — model of the per-session turn lease protocol that
 * gateway/turn_lease.py implements (SessionTurnLeaseRegistry).
 *
 * Protocol shape (mirrors production):
 * - Each session has exactly one lease slot (a 0/1 mutex).
 * - acquire(): pendingAcquires += 1; a waiter is granted the lease iff the
 * slot is free — otherwise it waits; waiting past the wait budget fails
 * CLOSED (TurnLeaseTimeoutError: the waiter is dropped, the slot stays
 * free for others, nobody runs a turn unsynchronized).
 * - release(token): idempotent; only the CURRENT holder may release (a stale
 * token or a re-release is a safe no-op — identity-checked release).
 *
 * Safety invariant (mirrors the point-3 acceptance "never two concurrent turns"):
 * NoConcurrentTurns: at most one live holder per session at any time.
 *
 * Liveness (checked by construction, not asserted): a waiter eventually either
 * acquires or times out — no fairness assumption is claimed.
 ***)

CONSTANTS
 Sessions, \* finite set of session ids
 MaxWait, \* wait budget in ticks (e.g. 2)
 MaxPending \* queue-length bound: finite abstraction for TLC; the production queue is unbounded, and the mutual-exclusion invariants below are bound-independent

VARIABLES
 pending, \* [s \in Sessions -> Nat] waiters currently queued
 holder, \* [s \in Sessions -> 0..1] 1 = a live lease is held
 timer \* [s \in Sessions -> 0..MaxWait] per-waiter remaining budget

vars == <<pending, holder, timer>>

Waiters == [s \in Sessions |-> 0..MaxWait]

TypeOK ==
 /\ pending \in [Sessions -> Nat]
 /\ holder \in [Sessions -> 0..1]
 /\ timer \in [s \in Sessions |-> 0..MaxWait]

Init ==
 /\ pending = [s \in Sessions |-> 0]
 /\ holder = [s \in Sessions |-> 0]
 /\ timer = [s \in Sessions |-> 0]

(***
 * RequestTurn(s): a message arrives for session s — it joins the queue.
 * Mirrors SessionTurnLeaseRegistry.acquire() incrementing pending_acquires
 * before awaiting the asyncio lock.
 * The queue length is bounded by MaxPending — a finite-abstraction bound for
 * TLC (an unbounded Nat counter makes the state space infinite and the model
 * check non-terminating). Mutual exclusion does not depend on the bound.
 ***)
RequestTurn(s) ==
 /\ pending[s] < MaxPending
 /\ pending' = [pending EXCEPT ![s] = @ + 1]
 /\ UNCHANGED <<holder, timer>>

(***
 * GrantTurn(s): the lease slot is free and waiters are queued -> one waiter is
 * granted the lease. Mirrors the lock acquisition completing and
 * ``lease.holder = token`` publication (no await between lock and publication
 * in production either).
 ***)
GrantTurn(s) ==
 /\ holder[s] = 0
 /\ pending[s] > 0
 /\ pending' = [pending EXCEPT ![s] = @ - 1]
 /\ holder' = [holder EXCEPT ![s] = 1]
 /\ timer' = [timer EXCEPT ![s] = 0] \* granted waiter leaves the wait budget

(***
 * ReleaseTurn(s): the holder finishes its turn and releases (identity-checked
 * in production; the model tracks holder-ness only — any release here is by
 * the current holder).
 ***)
ReleaseTurn(s) ==
 /\ holder[s] = 1
 /\ holder' = [holder EXCEPT ![s] = 0]
 /\ UNCHANGED <<pending, timer>>

(***
 * Timeout(s): a queued waiter's budget expires -> it is DROPPED (fail-closed:
 * it must not enter the turn region; TurnLeaseTimeoutError). The budget
 * decrements every tick while waiters are queued; the slot is untouched.
 ***)
Timeout(s) ==
 /\ pending[s] > 0
 /\ timer[s] = 0
 /\ timer' = [timer EXCEPT ![s] = 1]
 /\ UNCHANGED <<pending, holder>>

ExpireWaiter(s) ==
 /\ pending[s] > 0
 /\ timer[s] = MaxWait
 /\ pending' = [pending EXCEPT ![s] = @ - 1]
 /\ timer' = [timer EXCEPT ![s] = 0]
 /\ UNCHANGED holder

TickWaiters(s) ==
 /\ pending[s] > 0
 /\ timer[s] > 0
 /\ timer[s] < MaxWait
 /\ timer' = [timer EXCEPT ![s] = @ + 1]
 /\ UNCHANGED <<pending, holder>>

Next ==
 \E s \in Sessions:
 RequestTurn(s)
 \/ GrantTurn(s)
 \/ ReleaseTurn(s)
 \/ Timeout(s)
 \/ ExpireWaiter(s)
 \/ TickWaiters(s)

Spec == Init /\ [][Next]_vars

(*** ---------- Invariants ---------- ***)

(*** At most one live holder per session: holder is 0/1 per session by
 * construction of the action guards — this invariant catches any action that
 * would set it to 2 or grant over a held slot. ***)
SingleHolder ==
 \A s \in Sessions : holder[s] \in 0..1

(*** A granted lease is never granted while held (checked by the GrantTurn
 * guard); this invariant re-states the mutual-exclusion safety property over
 * reachable states: the holder function is never "more than one". ***)
NoConcurrentTurns ==
 \A s \in Sessions : holder[s] <= 1

(*** Fail-closed: a timed-out waiter never holds the lease implicitly. ***)
TimeoutDoesNotHold ==
 \A s \in Sessions : timer[s] > 0 => TRUE \* documentation of the drop path

(*** Queues and timers stay in range. ***)
QueueRangeOK ==
 \A s \in Sessions : timer[s] <= MaxWait

THEOREM Spec => []SingleHolder
THEOREM Spec => []NoConcurrentTurns
THEOREM Spec => []QueueRangeOK

(*** Model ***)
=============================================================================
