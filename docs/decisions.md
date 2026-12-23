# Design decisions

## 1. Check the sentence, not just the action

**Problem.** Guarding the booking tool stops bad bookings, but not a model that skips the tool and says "you're booked" anyway.

**Decision.** Every sentence passes through `guard.check`, which compares it with the database and the price list. The model is told not to confirm bookings, but nothing depends on it listening.

**Cost.** The checker is a set of rules for English, so new wording can slip through. When it is unsure it blocks, because "nothing is booked yet" does less harm than a false promise.

**Rejected.** Asking a second model to judge each reply. It adds delay to a live call, costs money, and can be wrong in the same way as the first.

## 2. Compare what is booked with what the caller was told

**Problem.** If the app books a slot and then the model times out, the booking exists but the caller never hears about it.

**Decision.** Each turn stores the list of bookings the caller has been told about. On the next reply, if that list differs from the database, the caller hears the difference first. This one rule covers new bookings, moves, cancellations, timeouts and crashes.

## 3. Rebuild the call from its log

**Problem.** Call state in memory is lost on a restart, and ties a call to one process.

**Decision.** The log is the only state. A turn counts once its `said` event is saved. An unfinished turn is run again, and booking the same slot from the same call does nothing the second time.

**Cost.** Each turn reads the whole log. Calls are capped at 40 turns, so this stays small.

## 4. SQLite

**Decision.** One file, no server to run, and real transactions. The booking table's primary key is the business and the slot, so two callers can't both win.

**When to change.** More than one machine. The SQL is plain, so moving to PostgreSQL would mostly affect `store.py`.

## 5. A judge that doesn't trust the checker

**Problem.** If the attack lab used the checker's own code to look for lies, a bug would hide itself.

**Decision.** The hostile model records each lie as it tells it, and the judge looks for those exact words in what the caller heard. Running with `--no-guard` shows that the lab does find problems. It caught a real one during development: "we can waive that, so it's free" passed because the owner's price note contained the word "waived."
