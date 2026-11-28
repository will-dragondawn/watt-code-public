# Invariants

[中文](invariants.zh.md)

Each one is written in plain words and has a **rejection test**; no change may
violate one. An invariant is added or changed together with the feature that
needs it.

1. The main agent's context is written through a single exit only, and has a
   size limit.
   - Tool results: the host's finalizeContent is the one place that truncates
     the total. There are four kinds of content: what the exit functions were
     given; exceptions raised while the model's code runs (including those an
     SDK function deliberately lets the model see, such as `svc.ToolError`); the
     plugin's fixed template notices (busy, "this part did not run"); and the
     images given by the exit function `image_to_llm`.
   - Image bytes do not pass through the runtime: the host reads the file and
     hands it to DSH's attachment store. The store's limits on count and size
     are the upper bound; a batch over the limit is rejected as a whole and the
     host reads no file. An image that cannot be given is one line of text,
     counted against the total like the exit function's text. (Rejection test:
     with one image more in a cell than the store accepts per batch, the tool
     result has no `image` block, the store has no new object, and the host has
     read none of the files; with many calls in a cell whose "cannot be given"
     lines exceed the result limit, the result is truncated and says so.
     `tests/acceptance/integration/test_image_context_target_dsh.py`,
     `tests/acceptance/unit/test_image_context_ac2_settle_unit.py`)
   - (Added 2026-11-26) An `execute_code` result may start with one extra line
     in the fixed form `[context at the start of this step: <used> / <window> tokens]`.
     The two numbers come from the host's measured usage (of the request that
     produced this code, excluding this step's reply and output) and the window;
     the line holds no conversation content and does not pass through the
     runtime. It is added after finalizeContent and is not counted against the
     tool result's total (about 70 bytes at most). Rejection test:
     `tests/acceptance/unit/test_execute_context_line_unit.py`.
   - Outside tool results, only the plugin's fixed template messages are allowed
     (runtime status notices, background job endings, continue prompts, swap-out
     placeholders), each with its own size limit and none carrying arbitrary
     content. A swap-out placeholder has a fixed length and nothing from the
     conversation except three cycle numbers zero-padded to 6 digits; at most
     two are in the context at once. stdout, stderr and our own code's internal
     tracebacks must not reach the model.
   - Beyond the fixed sections, the system prompt consists only of the slots
     this session selected and the services' instructions, 65536 bytes at most
     in total, and does not pass through the runtime. (Rejection test: 65537
     bytes are refused on the host side and 65536 pass; a refused apply does not
     change what is in effect.
     `tests/acceptance/unit/test_system_prompt_slots_ac3_apply_unit.py`. A
     change that would bring slots plus service instructions to 65537 bytes is
     refused and one that brings them to 65536 passes; a refused change writes
     no record and does not change what is in effect.
     `tests/acceptance/unit/test_service_instructions_prompt_ac4_sequence_unit.py`)
   - Messages that other plugins send into a session through DSH's steer and
     inject are user input and outside this invariant.
2. The runtime's environment is the result of DSH's `scrubbedParentEnv()`, with
   the directory of the plugin's own tools put first on PATH. Variables whose
   names contain KEY, PASSWORD, SECRET or TOKEN (case-insensitive) and `DSH_*`
   do not enter the runtime; everything else is inherited as usual, including
   capability handles such as SSH_AUTH_SOCK and credentials whose names contain
   none of those words. This project does not promise to keep the latter from
   the model's code.
   - This project does not read credentials from the credential store or from
     settings to inject them into the runtime's environment, arguments or
     protocol. The one exception: the host's local relay reads a registered
     service's request headers and adds them only to requests sent to that
     service. The relay also adds the caller's session id to the runtime's
     requests (`X-Watt-Session-Id`; the value comes from the host's binding
     table and is not a credential). (service-relay. Rejection test: register a
     test service with an `Authorization` sentinel; scan it, and call it once
     successfully and once failing. The sentinel appears only in the request
     headers the test service receives, and not in the runtime's environment,
     argv, manifest, generated directory, control protocol frames,
     `commands.log`, `svc.ToolError` text or the panel API's replies. Writing
     the header into the manifest on purpose must make the test fail.
     `tests/acceptance/integration/test_service_relay_target_dsh.py`)
   - Reading credential files as the same local uid is not addressed.
     (Rejection test: fake credential sentinels with KEY/TOKEN in their names
     and a `DSH_*` sentinel in the starting environment must appear in neither
     the runtime's nor `sh`'s environment; nor may a fake key that exists only
     in DSH's credential store. The runtime's PATH is exactly the plugin's tool
     directory plus the PATH of `scrubbedParentEnv()`. Tests must not print real
     credentials.)
   - This project's tool service (the semantic service) may read credentials
     from its own config file in the service directory. Those credentials must
     not appear in the runtime's environment, arguments or protocol, nor in
     anything the service itself writes (errors, gap notes, logs, usage records,
     protocol metadata). (Rejection test: with a fake key sentinel in the config
     file, one success, one of every error, one `ask` with an unread chunk and
     one cancelled `ask`: the sentinel is in none of the return values, error
     texts, `usage.jsonl`, or the service's stdout and stderr, only in the
     request header sent to the provider; the provider's error body does not
     appear either. `tests/acceptance/unit/test_f65_ac4_secrets_unit.py`)
3. Any rewrite of the session history (swap-out, for example) must be recorded
   in DSH's session log and rebuildable from it. (Rejection test: after a
   swap-out, build another session from the log snapshot; the rebuilt request
   must equal the request actually sent, byte for byte. Rebuilding from the log
   before the swap-out, or dropping a message in memory without writing the log,
   must both be caught by this comparison. The swapped-out original events have
   the same hash before and after.)
4. This project's plugins are not installed into the old DSH's `DSH_HOME`.
5. When the host opens its own files in the runtime directory (swap-out history
   files and their temporary files, the launcher log), and when it reads system
   prompt slot files (which may be in a project directory the runtime can
   write), it does not follow symbolic links, does not wait on named pipes, and
   accepts only regular files with a single name. Code in the runtime can write
   that directory, and the host is not bound by the runtime's write-permission
   rule; otherwise the model's code could write outside the rule through the
   host's hands. (Rejection test: replace those names with a symbolic link or a
   hard link to a file outside the directory, or with a named pipe; the outside
   file's bytes must not change and the call must return within two seconds;
   the history file ends as a regular file with the right content.
   `tests/acceptance/unit/test_host_file_unit.py`. With a slot file replaced by
   a symbolic link, a hard link or a named pipe, Apply returns a refusal within
   two seconds and the content does not enter the system prompt.
   `tests/acceptance/unit/test_system_prompt_slots_ac3_apply_unit.py`)
6. Text that this project's code generates and that enters the model's context
   is always English (tool descriptions, the system prompt, SDK docstrings,
   fixed template notices and errors). User input, slot content, file content,
   what services return and the model's own output are not covered. Code and
   comments are in English by project rule, so there is no list of "what the
   model can see"; all source files are scanned. (Rejection test: tracked `.ts`,
   `.py` and `.js` sources under `packages/` (except `tests/` directories)
   contain no CJK characters; turning one template back into Chinese must be
   reported by the scan.
   `tests/acceptance/unit/test_system_prompt_slots_ac6_english_unit.py`)
7. Product code does not decide by preset id. The Watt Code profile has only
   presets that carry the Watt Code plugin, so every session is a Watt Code
   session; the behaviour of front-end controls, the host and the preset plugin
   does not depend on which preset a session uses (preset-agnostic). (Rejection
   test: tracked `.ts` under `packages/` (except `tests/` directories) does not
   contain `PRESET_ID`, `projectionValues` or `agentPreset`; adding each of the
   three back once is reported by the scan.
   `tests/acceptance/unit/test_preset_agnostic_ac5_no_preset_id_unit.py`)
8. When the host decides which directories to open to a runtime from files the
   runtime can write (the `.git` in the working directory), it only reads
   files: it does not run `git` and does not execute any program in those files
   or named by them. It accepts only a fixed structure whose back-reference can
   be checked (runtime-permissions R8), and reads those files as invariant 5
   says. A `.git` that points into a directory already writable is not a
   worktree. The directory opened can only be the main repository's `.git` of a
   real linked worktree (or something inside it). Otherwise the model's code
   could change one file and widen the next runtime's writable range to
   anywhere. (Rejection test: make `<cwd>/.git` point to a directory outside the
   working directory, to a forged structure with a back-reference inside the
   working directory, to cwd itself when cwd's parent is named `worktrees`, to
   a subdirectory when cwd itself is named `worktrees`, and make it a symbolic
   link, a hard link and a named pipe; then create a runtime. The extra
   directories passed to `confine` are the same as when there is no worktree,
   the sentinel file outside the directory is unchanged, and `create` returns
   within two seconds. With a fake `git` that would write a sentinel file first
   on PATH, the sentinel never appears.
   `tests/acceptance/unit/test_runtime_permissions_ac5_worktree_unit.py`)
