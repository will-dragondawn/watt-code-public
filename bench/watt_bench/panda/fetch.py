"""Stripped fields of the chosen problems of one source at one dataset revision (bench-library-tasks R5).

Prints one JSON line: {source, instances, unknown}; unknown lists the ids this source does not have.

usage: python -m watt_bench.panda.fetch --kind commit0 --revision <rev> --work <clone cache> <id>...
"""

from __future__ import annotations

import json
import sys

from watt_bench.panda import catalog


def main(argv: list[str] | None = None) -> int:
    parser = catalog.arguments(__doc__.splitlines()[0])
    parser.add_argument("--revision", required=True)
    parser.add_argument("ids", nargs="+")
    args = parser.parse_args(argv)
    source, instances, _ = catalog.problems(
        args.kind, args.revision, args.tasks, args.work
    )
    sys.stdout.write(
        json.dumps(
            {
                "source": source,
                "instances": [instances[i] for i in args.ids if i in instances],
                "unknown": [i for i in args.ids if i not in instances],
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
