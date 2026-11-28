"""runtime-quick-bind AC-1/AC-2 unit: the recovery list's data and its groups.

The host offers exactly the sessions a Watt Code runtime serves: visible, using
a registered preset, neither archived nor a subagent. A group is the Git
repository a session's directory belongs to - checkout root, subdirectory and
linked worktree together, an independent clone apart - and the DSH workspace
when there is no repository. Listing creates and selects nothing.
"""

import json
import subprocess
import unittest
from pathlib import Path

PARALLEL = True

ROOT = Path(__file__).resolve().parents[3]
DIST = ROOT / "packages" / "dsh-plugin" / "dist"
LIST = DIST / "session-list.js"
GROUP = DIST / "session-group.js"
PROTOCOL = DIST / "runtime-protocol.js"
RUNTIME = "rt1_12345678-1234-4123-8123-123456789abc"

SCRIPT = r"""
const [listUri, groupUri, protocolUri, runtimeId] = process.argv.slice(1)
const { execFileSync } = await import('node:child_process')
const { mkdtempSync, mkdirSync, rmSync, writeFileSync } = await import('node:fs')
const { tmpdir } = await import('node:os')
const { join } = await import('node:path')
const list = await import(listUri)
const group = await import(groupUri)
const protocol = await import(protocolUri)

const rows = [
  { sessionId: 's1', cwd: '/repo/a', updatedAt: 300, running: true, projections: { values: { title: 'Fix the parser' } } },
  { sessionId: 's2', cwd: '/repo/b', updatedAt: 200, running: false, projections: { values: { title: null } } },
  { sessionId: 's3', cwd: '/elsewhere', updatedAt: 100, running: false },
  { sessionId: 's4', cwd: '/repo/a', updatedAt: 400, running: false },
  { sessionId: 's6', cwd: '/repo/a', updatedAt: 600, running: false, origin: 'subagent' },
  { sessionId: 's8', cwd: '/repo/a', updatedAt: 800, running: false, blank: true },
]
const now = 1000000000000
const recent = now - 3600000
const old = now - 25 * 3600000
const ordered = list.orderSessions([
  { sessionId: 'a', title: null, cwd: '/repo/a', group: { kind: 'git', commonDir: '/repo/.git' }, groupTitle: 'repo', lastActivityAt: recent, running: false, current: null, preselected: false },
  { sessionId: 'b', title: null, cwd: '/repo/a', group: { kind: 'git', commonDir: '/repo/.git' }, groupTitle: 'repo', lastActivityAt: old, running: false, current: null, preselected: false },
  { sessionId: 'c', title: null, cwd: '/repo/b', group: { kind: 'git', commonDir: '/repo/.git' }, groupTitle: 'repo', lastActivityAt: now - 600000, running: true, current: runtimeId, preselected: false },
  { sessionId: 'd', title: null, cwd: '/other', group: { kind: 'workspace', workspaceId: 'w1' }, groupTitle: 'other', lastActivityAt: recent, running: false, current: null, preselected: false },
], 'a', now)
const orderedWithoutCurrent = list.orderSessions([
  { sessionId: 'a', title: null, cwd: '/repo/a', group: { kind: 'git', commonDir: '/repo/.git' }, groupTitle: 'repo', lastActivityAt: recent, running: false, current: null, preselected: false },
], 'missing', now)

const entries = await list.buildSessionEntries({
  rows,
  archived: ['s4'],
  workspaces: [
    { id: 'w0', title: 'watt-code', path: '/work/watt-code', sessionIds: ['s1'] },
    { id: 'w1', sessionIds: ['s3'] },
  ],
  selectionOf: id => (id === 's2' ? runtimeId : null),
  groupOf: async (cwd, workspaceId, sessionId) => (cwd === '/repo/a' || cwd === '/repo/b'
    ? { kind: 'git', commonDir: '/repo/.git' }
    : { kind: 'workspace', workspaceId: workspaceId ?? 'session:' + sessionId }),
})

const root = mkdtempSync(join(tmpdir(), 'rqb-git-'))
const repo = join(root, 'repo')
mkdirSync(repo)
const git = (cwd, ...args) => execFileSync('git', args, {
  cwd,
  encoding: 'utf8',
  env: {
    ...process.env,
    GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.com',
    GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.com',
  },
})
git(repo, 'init', '-q', '-b', 'main')
writeFileSync(join(repo, 'a.txt'), 'a')
git(repo, 'add', '.')
git(repo, 'commit', '-q', '-m', 'x')
mkdirSync(join(repo, 'sub'))
const worktree = join(root, 'worktree')
git(repo, 'worktree', 'add', '-q', '--detach', worktree)
const clone = join(root, 'clone')
git(root, 'clone', '-q', repo, clone)
const keys = {}
for (const [name, dir] of Object.entries({ repo, sub: join(repo, 'sub'), worktree, clone, bare: root })) {
  keys[name] = await group.gitCommonDir(dir)
}
let queries = 0
const grouped = group.createGrouper(async cwd => {
  if (cwd === '/one') queries += 1
  return cwd === '/one' ? '/repo/.git/' : null
})
const first = await grouped('/one', null, 's1')
const second = await grouped('/one', null, 's2')
const noRepository = await grouped('/two', 'w9', 's3')
const noRepositoryNoWorkspace = await grouped('/three', null, 's4')

rmSync(root, { recursive: true, force: true })
const attempt = fn => { try { return { ok: fn() } } catch (error) { return { error: error.message } } }
console.log(JSON.stringify({
  entries,
  keys,
  queries,
  groupedFirst: first,
  groupedSame: JSON.stringify(first) === JSON.stringify(second),
  noRepository,
  noRepositoryNoWorkspace,
  ordered,
  orderedWithoutCurrent,
  titles: {
    workspaceTitle: list.groupTitleOf({ kind: 'workspace', workspaceId: 'w0' }, null, 'watt-code', '/work/watt-code'),
    workspacePath: list.groupTitleOf({ kind: 'workspace', workspaceId: 'w0' }, null, undefined, '/work/watt-code'),
    gitFromCommonDir: list.groupTitleOf({ kind: 'git', commonDir: '/work/watt-code/.git' }, null, 'ignored', '/work/elsewhere'),
  },
  parseOk: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'sessions.list', sessionId: 's1' })),
  parseExtra: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'sessions.list', sessionId: 's1', extra: 1 })),
  parseMissingSession: attempt(() => protocol.parseManagementRequest({ v: 2, method: 'sessions.list' })),
}))
"""


@unittest.skipUnless(
    LIST.is_file() and GROUP.is_file() and PROTOCOL.is_file(),
    "plugin artifacts are missing; run scripts/build.py",
)
class RuntimeQuickBindSessionListUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                SCRIPT,
                LIST.as_uri(),
                GROUP.as_uri(),
                PROTOCOL.as_uri(),
                RUNTIME,
            ],
            capture_output=True,
            text=True,
            cwd=DIST,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr or completed.stdout)
        cls.reply = json.loads(completed.stdout)

    def test_blank_archived_and_subagent_sessions_are_left_out(self):
        """AC-1 (R1): only sessions with a conversation are offered: not blank, archived or a subagent's."""
        self.assertEqual([one["sessionId"] for one in self.reply["entries"]], ["s1", "s2", "s3"])

    def test_an_entry_carries_its_group_activity_running_and_selection(self):
        """AC-1/AC-2: the row states the facts the panel sorts and preselects by."""
        first, second, third = self.reply["entries"]
        self.assertEqual(first, {
            "sessionId": "s1",
            "title": "Fix the parser",
            "cwd": "/repo/a",
            "group": {"kind": "git", "commonDir": "/repo/.git"},
            "groupTitle": "repo",
            "lastActivityAt": 300,
            "running": True,
            "current": None,
            "preselected": False,
        })
        self.assertEqual(second["current"], RUNTIME)
        self.assertEqual(third["group"], {"kind": "workspace", "workspaceId": "w1"})
        # DSH's order is kept: the panel sorts, the host reports.
        self.assertEqual([one["lastActivityAt"] for one in self.reply["entries"]], [300, 200, 100])

    def test_a_repository_group_covers_root_subdirectory_and_linked_worktree_only(self):
        """AC-1 (R2): root, subdirectory and linked worktree share one key; a clone does not."""
        keys = self.reply["keys"]
        self.assertTrue(keys["repo"].endswith("/.git"))
        self.assertEqual(keys["sub"], keys["repo"])
        self.assertEqual(keys["worktree"], keys["repo"])
        self.assertNotEqual(keys["clone"], keys["repo"])
        self.assertIsNone(keys["bare"])

    def test_a_directory_is_asked_about_once_and_falls_back_to_the_workspace(self):
        """AC-1/AC-2 (R2): one query per directory; no repository means the workspace, then the session."""
        self.assertEqual(self.reply["queries"], 1)
        self.assertEqual(self.reply["groupedFirst"], {"kind": "git", "commonDir": "/repo/.git"})
        self.assertTrue(self.reply["groupedSame"])
        self.assertEqual(self.reply["noRepository"], {"kind": "workspace", "workspaceId": "w9"})
        self.assertEqual(self.reply["noRepositoryNoWorkspace"], {"kind": "workspace", "workspaceId": "session:s4"})

    def test_the_current_group_comes_first_and_only_its_recent_unbound_sessions_are_checked(self):
        """AC-2 (R3): current group first, newest first inside it, one row checked."""
        ordered = self.reply["ordered"]
        self.assertEqual([one["sessionId"] for one in ordered], ["c", "a", "b", "d"])
        # c is newest but bound; a is unbound and inside 24 hours; b is 25 hours old.
        self.assertEqual([one["sessionId"] for one in ordered if one["preselected"]], ["a"])

    def test_an_entry_carries_the_sessions_own_name(self):
        """AC-2: the row shows the session's title, null when DSH has none yet."""
        self.assertEqual([one["title"] for one in self.reply["entries"]], ["Fix the parser", None, None])

    def test_a_entry_names_its_group_as_a_person_reads_it(self):
        """AC-2: the section has a name (workspace title, else the directory's name) above its path."""
        entries = self.reply["entries"]
        # Two Git groups named after the repository; the workspace without a
        # title falls back to the directory its session lives in.
        self.assertEqual([one["groupTitle"] for one in entries], ["repo", "repo", "elsewhere"])
        titles = self.reply["titles"]
        self.assertEqual(titles["workspaceTitle"], "watt-code")
        self.assertEqual(titles["workspacePath"], "watt-code")
        self.assertEqual(titles["gitFromCommonDir"], "watt-code")

    def test_without_an_entry_for_the_current_session_nothing_is_checked(self):
        """AC-2: an unknown current session must not preselect another group's rows."""
        self.assertEqual([one["preselected"] for one in self.reply["orderedWithoutCurrent"]], [False])

    def test_the_listing_request_is_parsed_strictly(self):
        """AC-1/AC-2: the request names the current session; unknown or missing fields are refused."""
        self.assertEqual(
            self.reply["parseOk"],
            {"ok": {"v": 2, "method": "sessions.list", "sessionId": "s1"}},
        )
        self.assertIn("error", self.reply["parseExtra"])
        self.assertIn("error", self.reply["parseMissingSession"])
