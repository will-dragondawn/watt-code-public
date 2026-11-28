"""Host-controlled process identity lookup (macOS libproc).

The host runs this helper outside the model's Cell. It returns the process's
PID, UID and the kernel's raw start time so a recorded identity can be matched
before any signal is sent; a bare PID is never trusted.

Exit codes: 0 = identity found, 3 = process does not exist, 4 = query failed.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import sys

PROC_PIDTBSDINFO = 3
MAXCOMLEN = 16


class ProcBsdInfo(ctypes.Structure):
    """struct proc_bsdinfo from <sys/proc_info.h> on macOS."""

    _fields_ = [
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * MAXCOMLEN),
        ("pbi_name", ctypes.c_char * (2 * MAXCOMLEN)),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    ]


def _libproc() -> ctypes.CDLL:
    name = ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib"
    library = ctypes.CDLL(name, use_errno=True)
    library.proc_pidinfo.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    library.proc_pidinfo.restype = ctypes.c_int
    return library


def query(pid: int) -> dict | None:
    """Return the identity, None when the process does not exist; raises OSError on query failure."""
    library = _libproc()
    info = ProcBsdInfo()
    size = ctypes.sizeof(info)
    written = library.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, ctypes.byref(info), size)
    if written == 0:
        # proc_pidinfo returns 0 for an absent process; errno distinguishes it
        # from a permission or argument failure.
        error = ctypes.get_errno()
        if error in (0, 3):  # 0 observed on absent pids, ESRCH = 3
            return None
        raise OSError(error, "proc_pidinfo failed")
    if written != size:
        raise OSError(0, f"proc_pidinfo returned {written}, expected {size}")
    if info.pbi_pid != pid:
        return None
    return {
        "pid": int(info.pbi_pid),
        "uid": int(info.pbi_uid),
        "startSec": str(int(info.pbi_start_tvsec)),
        "startUsec": int(info.pbi_start_tvusec),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Query one process identity through libproc."
    )
    parser.add_argument("--pid", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        identity = query(args.pid)
    except OSError as error:
        print(json.dumps({"error": str(error)}))
        return 4
    if identity is None:
        print(json.dumps({"error": "not-found"}))
        return 3
    print(json.dumps(identity, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
