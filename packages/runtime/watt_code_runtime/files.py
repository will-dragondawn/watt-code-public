"""read_file / write_file / edit_file: the command center's file functions.

Copied from the target DSH's read, write and edit (packages/fs/tool-fs read.ts
and read-render.ts; packages/fs/fs-local fsio.ts): numbered lines, literal
edits that must match once, CRLF matched as LF and written back in the file's
style, atomic writes that keep permissions. Unlike DSH they are Python
functions: read_file only returns a string (the model sees it only through
show_to_llm), so it has no byte cap and never cuts a line.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
from typing import Callable, ContextManager

from output import ModelVisibleError
from shell import _ArgumentTypeError, _ArgumentValueError

DEFAULT_LIMIT = 2000  # lines, as DSH READ_LIMIT
BOM = b"\xef\xbb\xbf"
# Line-ending style is decided from this many leading characters, as DSH does.
STYLE_SAMPLE_CHARS = 4096

# The docstrings; the system prompt's FUNCTIONS section carries the same lines.
READ_FILE_DOC = """\
read_file(path: str | os.PathLike[str], *, offset: int = 1, limit: int = 2000) -> str
Lines `offset` to `offset + limit - 1` of a UTF-8 text file, each as "N: text", after a first line "<path>: lines a-b of N". Use it instead of cat, sed, head or tail. To see less, lower `limit`, not `size`. If show_to_llm cut the text, continue from the last line number you can see.
    show_to_llm(read_file("src/app.py", offset=120, limit=60), size=4000)"""
WRITE_FILE_DOC = """\
write_file(path: str | os.PathLike[str], content: str) -> None
Create or fully replace a UTF-8 text file, creating parent directories."""
EDIT_FILE_DOC = """\
edit_file(path: str | os.PathLike[str], old: str, new: str, *, replace_all: bool = False) -> None
Replace literal text in a UTF-8 text file. `old` must match exactly once unless replace_all=True. Copy `old` from read_file output without the "N: " prefixes."""
IMAGE_TO_LLM_DOC = """\
image_to_llm(path: str | os.PathLike[str]) -> None
Show one image file (png, jpeg, webp, gif) to yourself. It appears in this cell's result, in call order with show_to_llm output. The file is read when the cell ends, so give each image its own file name; the file name is shown next to the image. An image that cannot be shown becomes one line saying why."""


class _FileNotFoundError(FileNotFoundError, ModelVisibleError):
    pass


class _IsADirectoryError(IsADirectoryError, ModelVisibleError):
    pass


class _NotRegularFileError(OSError, ModelVisibleError):
    pass


_visible_types: dict[type, type] = {}


def _visible(error: OSError, display: str) -> OSError:
    """The same OSError type, model-visible, as `<strerror>: <path>`."""
    kind = type(error)
    visible = _visible_types.get(kind)
    if visible is None:
        visible = type(f"_Visible{kind.__name__}", (kind, ModelVisibleError), {})
        visible.__module__ = kind.__module__
        visible.__qualname__ = kind.__qualname__
        _visible_types[kind] = visible
    return visible(f"{error.strerror or error}: {display}")


def _display(path: object) -> str:
    try:
        display = os.fspath(path)
    except TypeError:
        raise _ArgumentTypeError("path must be a str or an os.PathLike") from None
    if not isinstance(display, str):
        raise _ArgumentTypeError("path must be a str or an os.PathLike")
    if "\0" in display:
        raise _ArgumentValueError(f"path contains an embedded null byte: {display!r}")
    return display


def _check_regular(mode: int, display: str) -> None:
    if stat.S_ISDIR(mode):
        raise _IsADirectoryError(f"{display} is a directory")
    if not stat.S_ISREG(mode):
        raise _ArgumentValueError(f"{display} is not a regular file")


def _open_text(target: str, display: str) -> tuple[str, bool, int]:
    """(text without BOM, had BOM, permission bits) of an existing UTF-8 file."""
    try:
        info = os.stat(target)
    except FileNotFoundError:
        raise _FileNotFoundError(f"{display} does not exist") from None
    except OSError as error:
        raise _visible(error, display) from None
    _check_regular(info.st_mode, display)  # before opening: a FIFO would block
    try:
        with open(target, "rb") as handle:
            data = handle.read()
    except OSError as error:
        raise _visible(error, display) from None
    bom = data.startswith(BOM)
    if bom:
        data = data[len(BOM) :]
    if b"\0" in data:
        raise _ArgumentValueError(f"{display} is not a UTF-8 text file")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _ArgumentValueError(f"{display} is not a UTF-8 text file") from None
    return text, bom, stat.S_IMODE(info.st_mode)


def _create_temporary(directory: str, mode: int) -> tuple[int, str]:
    """Exclusively create a same-directory temp file; the kernel applies the umask to mode."""
    while True:
        name = os.path.join(directory, f".{secrets.token_hex(8)}.tmp")
        try:
            return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), name
        except FileExistsError:
            continue


def bind_files(
    session_root: str, defer_interrupts: Callable[[], ContextManager[None]]
) -> tuple[Callable[..., str], Callable[..., None], Callable[..., None]]:
    """Bind the three file functions to the fixed session root and the interrupt guard."""

    def write_back(real: str, data: bytes, mode: int | None, display: str) -> None:
        # Same-directory temp file, then one rename: the file is either the old
        # or the complete new content. An interrupt waits until it is done.
        # mode None is a new file: created 0666 so the kernel applies the
        # process umask, which is never read or changed here.
        with defer_interrupts():
            try:
                fd, temporary = _create_temporary(
                    os.path.dirname(real), 0o666 if mode is None else 0o600
                )
            except OSError as error:
                raise _visible(error, display) from None
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                if mode is not None:
                    os.chmod(temporary, mode)
                os.replace(temporary, real)
            except BaseException as error:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
                if isinstance(error, OSError) and not isinstance(
                    error, ModelVisibleError
                ):
                    raise _visible(error, display) from None
                raise

    def read_file(
        path: str | os.PathLike[str], *, offset: int = 1, limit: int = DEFAULT_LIMIT
    ) -> str:
        display = _display(path)
        for value in (offset, limit):
            if isinstance(value, bool) or not isinstance(value, int):
                raise _ArgumentTypeError("offset and limit must be integers")
        if offset < 1 or limit < 1:
            raise _ArgumentValueError("offset and limit must be at least 1")
        text, _, _ = _open_text(os.path.join(session_root, display), display)
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()  # a final newline ends the last line, it adds none
        lines = [line[:-1] if line.endswith("\r") else line for line in lines]
        total = len(lines)
        if total == 0 and offset == 1:
            return f"{display}: lines 0-0 of 0 (end of file)"
        if offset > total:
            raise _ArgumentValueError(
                f"offset {offset} is out of range for {display} ({total} lines)"
            )
        last = min(offset + limit - 1, total)
        header = f"{display}: lines {offset}-{last} of {total}"
        if last == total:
            header += " (end of file)"
        body = [f"{number}: {lines[number - 1]}" for number in range(offset, last + 1)]
        return "\n".join([header, *body])

    def write_file(path: str | os.PathLike[str], content: str) -> None:
        display = _display(path)
        if not isinstance(content, str):
            raise _ArgumentTypeError("content must be a str")
        target = os.path.join(session_root, display)
        try:
            linked = stat.S_ISLNK(os.lstat(target).st_mode)
        except FileNotFoundError:
            linked = False
        except OSError as error:
            raise _visible(error, display) from None
        real = os.path.realpath(target) if linked else target
        try:
            info = os.stat(real)
        except FileNotFoundError:
            info = None
        except OSError as error:
            raise _visible(error, display) from None
        if info is not None:
            _check_regular(info.st_mode, display)
            mode = stat.S_IMODE(info.st_mode)
        else:
            try:
                os.makedirs(os.path.dirname(real), exist_ok=True)
            except OSError as error:
                raise _visible(error, display) from None
            mode = None
        write_back(real, content.encode("utf-8"), mode, display)

    def edit_file(
        path: str | os.PathLike[str], old: str, new: str, *, replace_all: bool = False
    ) -> None:
        display = _display(path)
        if (
            not isinstance(old, str)
            or not isinstance(new, str)
            or not isinstance(replace_all, bool)
        ):
            raise _ArgumentTypeError(
                "old and new must be str and replace_all must be a bool"
            )
        target = os.path.join(session_root, display)
        text, bom, mode = _open_text(target, display)
        sample = text[:STYLE_SAMPLE_CHARS]
        crlf = sample.count("\r\n")
        crlf_style = crlf > sample.count("\n") - crlf
        content = text.replace("\r\n", "\n")
        old = old.replace("\r\n", "\n")
        new = new.replace("\r\n", "\n")
        if old == "":
            raise _ArgumentValueError("old must be a non-empty string")
        if old == new:
            raise _ArgumentValueError("old and new must differ")
        count = content.count(old)
        if count == 0:
            raise _ArgumentValueError(f"old was not found in {display}")
        if count > 1 and not replace_all:
            raise _ArgumentValueError(
                f"old matched {count} times in {display}; "
                "provide a more specific old or pass replace_all=True"
            )
        edited = content.replace(old, new)
        if crlf_style:
            edited = edited.replace("\n", "\r\n")
        data = (BOM if bom else b"") + edited.encode("utf-8")
        write_back(os.path.realpath(target), data, mode, display)

    read_file.__doc__ = READ_FILE_DOC
    write_file.__doc__ = WRITE_FILE_DOC
    edit_file.__doc__ = EDIT_FILE_DOC
    return read_file, write_file, edit_file


def bind_image_to_llm(
    session_root: str, deliver: Callable[[str], None]
) -> Callable[[object], None]:
    """Bind image_to_llm to the fixed session root and the cell's output list.

    Only the path is checked and recorded: the host reads the file after the
    cell ends. deliver receives the absolute path.
    """

    def image_to_llm(path: str | os.PathLike[str]) -> None:
        display = _display(path)
        # Not abspath: folding ".." before the file system follows links could
        # name a different file than read_file opens for the same path.
        target = os.path.join(session_root, display)
        try:
            info = os.stat(target)
        except FileNotFoundError:
            raise _FileNotFoundError(f"{display} does not exist") from None
        except OSError as error:
            raise _visible(error, display) from None
        if stat.S_ISDIR(info.st_mode):
            raise _IsADirectoryError(f"{display} is a directory")
        if not stat.S_ISREG(info.st_mode):
            raise _NotRegularFileError(f"{display} is not a regular file")
        deliver(target)

    image_to_llm.__doc__ = IMAGE_TO_LLM_DOC
    return image_to_llm
