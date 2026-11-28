"""Run the runtime process against a test-owned socket root.

Production ``main()`` always validates the fixed ``/opt/wc`` root; these unit
tests own a temporary root instead, so this runner replaces the module constant
before calling ``main()``. It is a test seam, not a configuration surface: the
runtime accepts no root argument and never falls back to another path.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RUNTIME = os.path.abspath(
    os.path.join(HERE, "..", "..", "..", "..", "watt_code_runtime")
)
sys.path.insert(0, RUNTIME)

import server  # noqa: E402, I001  (needs the sys.path entry above)


if __name__ == "__main__":
    server.SOCKET_ROOT = sys.argv[1]
    raise SystemExit(server.main(sys.argv[2:]))
