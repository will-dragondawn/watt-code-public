# Methodology

[中文](methodology.zh.md)

Why this exists: the way Watt v2 was written started to bite. The first request
that really changed a handle ran into a PATCH endpoint nothing had ever called,
and into "copying the state did not copy the permissions".

## Principles
- **Only what can name its reason may exist in the system.** Whatever cannot is
  deleted by default. Exceptions: what real use has triggered (understand it and
  write the reason into the sketch), and what security or an invariant needs
  (it goes through the invariant list; "nothing uses it" is not evidence for
  deleting it). When a deleted feature is needed again, whoever needs it also
  says why they should exist.
- **No code without a caller.** An empty shell is a guess at an interface's shape.
- **One-way doors are designed carefully; two-way doors get the smallest implementation.**
- **A personal project can be as robust as an enterprise one, but not by
  enterprise means.** Robustness comes from being small, readable and tested hard.

## Process
- Work with a clear direction: sketch → challenge (only what would go wrong now,
  marked one-way or two-way door) → the owner settles the sketch → implement it
  as written → mechanical checks.
- Work without a clear direction: explore freely on a branch that cannot be
  merged → distil a sketch → rewrite from the sketch, or cut out the smallest version.
- Both modes enter the main branch through the same door: there is a sketch,
  and the checks pass.

## Sketch
- Code at the boundaries, plain words inside. It can be a skeleton file: exact
  signatures and data structures, bodies that are a comment and `...`.
- It must state: the data, the call path, and **what is deliberately not done**.
- The implementation only fills the `...`; it does not change signatures. The
  skeleton is scaffolding within the same change and is filled before merging.
- Every feature gets one, whatever its size, even three lines. "Too simple to
  think about" is where most surprises are.

## Mechanical guards (built by the feature that needs them, not ahead)
- Freeze the outward surface: public signatures, settings, dependencies,
  compared with the sketch.
- Limit what may change: only the files the sketch lists.
- Inside function bodies: coverage of changed lines (diff-cover); deletion
  checks (if the tests still pass with it deleted, it is superfluous or untested).

## Porting old code
Move it as it is and get it running in the target as a baseline → instrument
and observe before deleting → delete what is never triggered → if everything
still passes, the deletion stands. Only parts already chosen for redesign go
through a sketch and a rewrite.

## Implementation quality
The owner judges results, not mechanisms. Boilerplate follows the library's
official way, and a deviation is explained. Properties are proven with fault
tests (a dropped connection recovers, calls have timeouts, shutdown loses no
data), and only for the few that really bite.
