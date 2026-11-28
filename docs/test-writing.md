# Test Writing Guide

[中文](test-writing.zh.md)

## Wait for real readiness, not a side effect

For a Unix socket, `bind()` creates the socket file before `listen()` makes it
accept connections. Parallel scheduling can widen that gap: a test that starts
as soon as the file exists can fail with `ConnectionRefusedError`. If the next
step needs a connection, wait for a real connection to succeed. If it needs a
working protocol, wait for the handshake. Bound the wait, retry only expected
startup errors, and report stderr if the child exits early. Close the probe and
clean up the child on either outcome. A fixed sleep does not fix the wrong
readiness condition.

Example: `_wait_ready()` in
[`test_server_protocol.py`](../packages/runtime/tests/development/unit/test_server_protocol.py).

## Observe the behavior without triggering it

To prove that a host detects a runtime crash without a request, establish the
connection, kill the runtime, and wait for the host's cached selection to clear
without making any runtime requests. Do not call `list()`, `status()`, or
reconnect while waiting: those actions can trigger detection themselves or
interfere with the disconnect handler. On timeout, report that the selection
did not clear. Do not proceed to rebind and let a later `SELECTION_CHANGED`
error obscure what failed first.

In this case, the bug was not a short timeout. The process `exit` and socket
`close` events can arrive in either order. When `exit` arrived first, the host
closed the socket locally, suppressing `onLost`. Fix the race without changing
the test from “detects automatically” to “detects after a request.”

Example: `ac3-crash` in
[`f15-target-dsh.mts`](../tests/acceptance/integration/helpers/f15-target-dsh.mts).

Before writing the assertion, ask: **Am I waiting for the state the next step
actually needs? Would this test still pass if the product did not implement the
behavior?** Run the test in isolation to diagnose it, then use the project's
parallel runner to verify timing-sensitive fixes.
