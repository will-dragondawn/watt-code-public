"""Lets the tests moved from Watt v2 keep their bodies as they were written.

They were pytest functions; the project's entry runs unittest. ``suite`` turns a
module's ``test_*`` functions into one ``TestCase`` (a ``tmp_path`` parameter
gets a fresh directory, a coroutine function is run to completion), and
``raises`` is the part of ``pytest.raises`` those tests use.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import tempfile
import unittest
from pathlib import Path


class raises:
    def __init__(self, expected: type[BaseException], match: str | None = None) -> None:
        self.expected = expected
        self.match = match
        self.value: BaseException | None = None

    def __enter__(self) -> "raises":
        return self

    def __exit__(self, kind, value, traceback) -> bool:
        if kind is None:
            raise AssertionError(f"{self.expected.__name__} was not raised")
        if not issubclass(kind, self.expected):
            return False
        if self.match is not None and not re.search(self.match, str(value)):
            raise AssertionError(f"{self.match!r} does not match {str(value)!r}")
        self.value = value
        return True


def _method(function):
    def run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            arguments = {}
            if "tmp_path" in inspect.signature(function).parameters:
                arguments["tmp_path"] = Path(directory)
            result = function(**arguments)
            if inspect.iscoroutine(result):
                asyncio.run(result)

    return run


def suite(namespace: dict) -> type[unittest.TestCase]:
    methods = {
        name: _method(function)
        for name, function in namespace.items()
        if name.startswith("test_") and inspect.isfunction(function)
    }
    return type("MovedTests", (unittest.TestCase,), methods)
