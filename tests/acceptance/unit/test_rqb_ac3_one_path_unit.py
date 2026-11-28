"""runtime-quick-bind AC-3 unit: the panel and the host share one binding path.

The browser reaches the host through `RuntimeRemote.manage`; the host's own
callers use `RuntimeService`. A behaviour added to one of them (the session
directory of a session nobody has opened, in this case) must never be bypassed
by the other, so the remote delegates create and select to the service facade
and the manager resolves the directory for both.
"""

import re
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
SERVICE = ROOT / "packages" / "dsh-plugin" / "src" / "runtime-service.ts"
MANAGER = ROOT / "packages" / "dsh-plugin" / "src" / "runtime-manager.ts"


def region(source: str, start: str, span: int = 4000) -> str:
    """The text from the marker onward, so a match elsewhere cannot satisfy the check."""
    begin = source.index(start)
    return source[begin:begin + span]


@unittest.skipUnless(SERVICE.is_file() and MANAGER.is_file(), "plugin sources are missing")
class RuntimeQuickBindOnePathUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = SERVICE.read_text(encoding="utf-8")
        cls.manager = MANAGER.read_text(encoding="utf-8")

    def test_the_remote_creates_and_selects_through_the_service(self):
        """AC-3/AC-4: a click in the panel runs the service's create and select."""
        manage = region(self.service, "  async manage(request: ManagementRequest)", 6000)
        self.assertIn("this.facade.create(parsed.sessionId)", manage)
        self.assertIn("await this.facade.select(parsed.sessionId", manage)
        self.assertNotIn("this.runtime.create(", manage)
        self.assertNotIn("this.runtime.select(", manage)

    def test_the_remote_is_built_with_the_service(self):
        """AC-3: the endpoint is wired to the facade, so no path can bypass it."""
        self.assertIn("const service = new RuntimeService(", self.service)
        # Built from that very instance: a manager here would bypass the facade.
        self.assertRegex(
            self.service,
            re.compile(r"new RuntimeRemote\(ctx, manager, sessions, limits, swap, slots, sections, service\)"),
        )
        self.assertNotRegex(
            self.service,
            re.compile(r"new RuntimeRemote\(ctx, manager, sessions, limits, swap, slots\)"),
        )

    def test_an_unavailable_session_list_is_a_failure_not_an_empty_list(self):
        """AC-2/AC-3: "cannot ask" must reach the panel as an error so it can retry."""
        entries = region(self.service, "  private async sessionEntries(", 1200)
        self.assertIn("throw new ManagerError('BAD_REQUEST'", entries)
        self.assertNotIn("return []", entries)

    def test_the_manager_resolves_a_cold_sessions_directory_itself(self):
        """AC-2/AC-3: both callers reach the same resolution, once per session."""
        create = region(self.manager, "  create(sessionId: string): Promise<RuntimeSummary> {", 1400)
        select = region(self.manager, "  select(sessionId: string, runtimeId: RuntimeId", 600)
        for body in (create, select):
            self.assertIn("await this.prepareCwd(sessionId)", body)
        prepare = region(self.manager, "  private async prepareCwd(", 700)
        self.assertIn("sessionCwdResolve", prepare)
        self.assertIn("this.sessionCwds.set(sessionId", prepare)


if __name__ == "__main__":
    import sys

    sys.exit(unittest.main())
