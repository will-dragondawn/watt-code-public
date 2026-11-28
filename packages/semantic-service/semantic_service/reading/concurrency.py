"""Adaptive concurrency and bounded, 429-tolerant model calls.

Two separate concerns live here:

* ``AdaptiveConcurrency`` — how many calls may be in flight. It starts modestly,
  adds one permit after each success (up to the cap) and halves on a provider
  rate limit, so throughput climbs while the provider grants quota and backs off
  when it does not.
* ``call_with_retry`` — one logical call. A 429 (or transient transport/5xx
  error) is retried with exponential backoff and the provider's ``Retry-After``;
  only after the attempt cap does the call come back abandoned. Abandonment is
  per chunk/batch, never a run failure.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

_T = TypeVar("_T")


class ModelRateLimited(Exception):
    """Provider rate limit (HTTP 429); retry after the given cooldown."""

    def __init__(
        self, message: str = "rate limited", retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ModelCallError(Exception):
    """A failed call. ``retryable`` says whether another attempt could work."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class AdaptiveConcurrency:
    """A permit pool whose size follows provider feedback."""

    def __init__(
        self,
        max_concurrency: int,
        *,
        initial_concurrency: int | None = None,
        on_change: Callable[[int, int], None] | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self.max_concurrency = max_concurrency
        self._limit = max(1, min(max_concurrency, initial_concurrency or 2))
        self._active = 0
        self._max_observed = 0
        self._condition = asyncio.Condition()
        self._on_change = on_change

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        return self._active

    @property
    def max_observed(self) -> int:
        return self._max_observed

    async def acquire(self) -> None:
        async with self._condition:
            while self._active >= self._limit:
                await self._condition.wait()
            self._active += 1
            self._max_observed = max(self._max_observed, self._active)

    async def release(
        self, *, rate_limited: bool = False, success: bool = True
    ) -> None:
        async with self._condition:
            self._active -= 1
            previous = self._limit
            if rate_limited:
                self._limit = max(1, self._limit // 2)
            elif success:
                self._limit = min(self.max_concurrency, self._limit + 1)
            if self._limit != previous and self._on_change is not None:
                self._on_change(previous, self._limit)
            self._condition.notify_all()


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 0.5
    max_delay: float = 8.0
    jitter: float = 0.25


@dataclass(frozen=True)
class CallOutcome(Generic[_T]):
    value: _T | None
    attempts: int
    abandoned: bool = False
    reason: str = ""


async def call_with_retry(
    call: Callable[[], Awaitable[_T]],
    *,
    limiter: AdaptiveConcurrency,
    policy: RetryPolicy | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> CallOutcome[_T]:
    """Run one logical call with adaptive admission and bounded retries."""
    retry = policy or RetryPolicy()
    attempts = 0
    reason = ""
    for attempt in range(1, retry.max_attempts + 1):
        attempts = attempt
        await limiter.acquire()
        rate_limited = False
        retry_after: float | None = None
        succeeded = False
        abandoned = False
        # The permit goes back however the call ends, a cancellation included.
        try:
            value = await call()
            succeeded = True
        except ModelRateLimited as exc:
            rate_limited = True
            retry_after = exc.retry_after
            reason = f"rate limited: {exc}"
        except ModelCallError as exc:
            reason = str(exc)
            abandoned = not exc.retryable
        except Exception as exc:  # unexpected: never strand the permit
            reason = f"{type(exc).__name__}: {exc}"
            abandoned = True
        finally:
            await limiter.release(rate_limited=rate_limited, success=succeeded)
        if succeeded:
            return CallOutcome(value, attempts)
        if abandoned:
            return CallOutcome(None, attempts, True, reason)
        if attempt >= retry.max_attempts:
            return CallOutcome(None, attempts, True, reason)
        delay = (
            _delay_seconds(retry_after, attempt, retry)
            if rate_limited
            else _delay(attempt, retry)
        )
        await sleep(delay)
    return CallOutcome(None, attempts, True, reason)


def _delay(attempt: int, policy: RetryPolicy) -> float:
    base = policy.base_delay * (2 ** max(0, attempt - 1))
    return min(policy.max_delay, base * (1.0 + policy.jitter * random.random()))


def _delay_seconds(
    retry_after: float | None, attempt: int, policy: RetryPolicy
) -> float:
    if retry_after is not None:
        return max(0.0, retry_after)
    return _delay(attempt, policy)


__all__ = [
    "AdaptiveConcurrency",
    "CallOutcome",
    "ModelCallError",
    "ModelRateLimited",
    "RetryPolicy",
    "call_with_retry",
]
