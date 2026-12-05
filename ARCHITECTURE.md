# Architecture

minicode is a terminal coding agent in pure Python standard library. This document
explains **how it is put together and why** — the choices that are not obvious from
reading a single file. For the file-by-file map see the architecture tree in
[README.md](README.md); for the module-by-module contributor map see
[CONTRIBUTING.md](CONTRIBUTING.md).

## Layering

```text
  ┌──────────────────────────────────────────────────────────────┐
  │  Entry layer        cli.py · server.py · webui.py            │
  │  (three front ends over one loop)                            │
  ├──────────────────────────────────────────────────────────────┤
  │  Assembly layer     config.py · prompts.py · plugins.py ·    │
  │                     mcp.py · install.py · market.py          │
  ├──────────────────────────────────────────────────────────────┤
  │  Loop layer         agent.py  (model ⇄ tools, one turn)      │
  ├──────────────────────────────────────────────────────────────┤
  │  Adapter layer      llm.py  (protocols, retries, failover)   │
  ├──────────────────────────────────────────────────────────────┤
  │  Tool layer         tools/  (24 tools, one class each)       │
  ├──────────────────────────────────────────────────────────────┤
  │  Support layer      session.py · checkpoints.py · guard.py · │
  │                     diagnostics.py · lint.py · specs.py ·    │
  │                     redteam.py · blueteam.py · plans.py ·    │
  │                     fake.py (offline scripted provider)      │
  ├──────────────────────────────────────────────────────────────┤
  │  Rendering layer    ui.py · lineinput.py · winedit.py ·      │
  │                     watcher.py · web/                        │
  └──────────────────────────────────────────────────────────────┘
```

The dependency direction is strictly downward. `agent.py` never imports a front
end; front ends import `agent.py`. `diagnostics.py` and `lint.py` are leaves that
both front ends may use — this is deliberate (see *Decision 3*).

## The one turn

Every front end funnels into a single function, `cli._run_turn(agent, text)`.
That is the **lifecycle contract**:

```text
user_prompt_submit hook ──► agent.run_turn()
                              │
                              ├─ model call (llm.py, with failover)
                              ├─ tool calls → permission gate → guard → hooks
                              │                                  → checkpoints
                              └─ repeat until no tool calls or limits hit
                            │
        stop hook ◄─────────┤
        _after_turn  ◄──────┤  save session · microcompaction · auto-compact
        _postmortem  ◄──────┤  failures → project brain
        _verify gate ◄──────┤  run verify_command, auto-fix (max 2 rounds)
        _autoskill   ◄──────┘  distill a reusable skill
```

**Anything that bypasses `_run_turn` gets a weaker agent.** This is not a style
preference — it is the bug that shipped for months in `server.py` (serve mode
silently lost hooks, session persistence, the verify gate, and the postmortem)
until v0.26.5 routed it through the same function. If you add a front end, call
`_run_turn`; do not call `agent.run_turn()` directly.

## Design decisions worth knowing

### 1. Zero runtime dependencies

`dependencies = []` in `pyproject.toml` is a hard rule, not an aspiration. The
trade-off: some things are re-implemented (terminal markdown, SSE parsing, HTTP
client, readline for Windows). The payoff: anyone can read the whole agent, and
installing it is `pip install` with no transitive tree to audit.

Consequence to respect: **no new runtime dependency**, ever. Dev dependencies
(pytest, ruff) are fine.

### 2. Safety boundaries are layered, and each layer fails independently

Order matters — this is the actual evaluation order in `agent._authorized`:

```text
permissions.deny  →  workspace lock  →  sensitive-path guard
      ↓ hard block        ↓ hard block        ↓ forced confirm (even in yolo)
      →  full-access auto-approve (except destructive commands)
      →  plan-mode read-only block
      →  pre-approved rules  →  session "always"  →  accept-edits
      →  pre_tool_use hook approve  →  interactive confirm
```

Two invariants that must not be broken:

- A **deny rule is absolute**. No mode, hook, or "always allow" answer overrides it.
- A **hook can never widen a boundary**. `pre_tool_use` may return
  `{"decision": "approve"}` to skip the *standard* confirmation, but deny rules,
  the workspace lock, the sensitive-path guard, and plan-mode read-only are all
  evaluated **before** that point.

The sensitive-path guard deliberately fires even under `--yolo`, and auto-declines
when stdin is not a TTY (a non-interactive session must not silently approve a
write to `.ssh/`).

### 3. Shared collection, separate rendering

Early versions had `/doctor` and `/stats` implemented twice — once in `cli.py`,
once in `webui.py`. They drifted: the Web copy silently lost two checks. Both
now call `diagnostics.py`, which **collects structured data only**; the terminal
renders with ANSI, the browser renders plain text.

The lesson generalises: **when two front ends need the same logic, share the
computation, not the output.** A test pins that both `/doctor` renderings expose
the identical set of check names.

### 4. Layered compaction, not a single summary

When context fills, `session.compact()` does three things at once:

1. The most recent `COMPACT_KEEP_TURNS` turns are kept **verbatim**, including
   thinking blocks and `tool_use`/`tool_result` pairing — reasoning models break
   (or degrade sharply) if that structure is cut.
2. Older turns go to an LLM summary (dialogue intent, decisions, what failed).
3. A **mechanical digest** of every tool call in the older turns is preserved
   alongside the summary, plus structured carry-over (files touched, todos,
   commands run). Machines remember what the LLM summary forgets.

Before full compaction, `elide_old_tool_results()` does microcompaction at 60% of
the window: big old tool outputs are replaced with short markers, with a
tool-aware budget (write/edit results keep more than read-only listings). This is
cheaper than a summary call and usually enough.

### 5. Progressive disclosure for large tool sets

Dumping every MCP tool schema into the system prompt costs O(all tools) on every
call. Past `MCP_INLINE_LIMIT` tools, minicode registers only an `mcp_search`
meta-tool; the model looks tools up by keyword and they are loaded on demand —
O(used). The same idea appears in the project brain: a bounded excerpt is
injected into the system prompt (cache-friendly), and `brain_search` retrieves the
rest by keyword.

The principle: **the system prompt must stay stable and small** (it is the prompt
cache prefix); anything unbounded is fetched on demand instead.

### 6. Untrusted input has explicit gates

There are three distinct trust boundaries, and they are not interchangeable:

| Input | Gate | Behaviour |
|---|---|---|
| Cloned project `.minicode.json`, project plugins, hooks | content fingerprint + confirmation in `cli._project_trust_gate` | Restricted keys (`api_key`, `base_url`, `mcpServers`, `hooks`, `permissions`, …) do not apply until confirmed; the fingerprint makes any later edit re-prompt. Non-interactive runs do not load them at all. |
| Extension pack (`--install`) | path containment in `install.py` | Only files **inside** the pack may be copied. Manifest paths that resolve outside are refused and reported. |
| Marketplace index `source` field | `market.assert_safe_pack_source` | Must be https-public or a local path. Plaintext http, ssh, `ext::`, loopback/private ranges refused. A user-typed `--install <git-url>` is *not* restricted — that is the user's own explicit choice. |

Trust boundaries are evaluated **before** any network request or subprocess
launch.

### 7. The verify gate is a closed loop, not a suggestion

`_self_verify` runs the configured `verify_command` after any turn that mutated
files, feeds failures back to the model, and retries up to twice. Two details
that are easy to get wrong:

- The repair turn is marked `_in_verify=True`, which **disables** the gate for
  that turn. Otherwise "verify fails → repair mutates files → verify again" can
  recurse without bound.
- If the gate still fails after two rounds, the failure is written to the project
  brain as a `failed` entry — so a later session knows this command does not pass.

### 8. Failures are loud, never silent

Three rules, learned from real incidents:

- A gate that cannot fail is worse than no gate — it emits a false "checked" signal.
  Every consistency check and every new test is **reverse-verified** (reintroduce
  the defect; the check must go red).
- Untrusted content that is skipped must be *reported* (e.g. a rejected manifest
  path produces a warning naming what was attempted), because a silent skip makes
  an attack invisible.
- Data-quality problems are surfaced as measurements (`scripts/data_audit.py`),
  not left to be noticed.

## Where to change what

| You want to… | Go to |
|---|---|
| Add a tool | `tools/` (one class), register in `tools/__init__.py` |
| Support a new model endpoint | `llm.py` — every provider quirk is normalised here |
| Change what the agent is told | `prompts.py` (single assembly point: `assemble_system_prompt`) |
| Change a permission rule | `agent._authorized` — read the ordering above first |
| Add a slash command | `cli._command` + `webui._dispatch_command`, then update `HELP_SECTIONS` and `app.js` `COMMANDS` (CI enforces parity) |
| Add a hook event | `agent.HOOK_EVENTS` (single source), then fire it via `_run_hook` |
| Add an eval task | `eval/tasks/*.json` (+ optional `eval/checks/<id>.py`, which lives **outside** the sandbox) |

## Enforcement

`scripts/check_consistency.py` runs in CI on every push. It compares documentation
claims against code facts (version, test count, tool count, command lists,
architecture coverage, tracked artifacts, promised files) and fails on any drift.
The intent is that **the README cannot lie** — including about itself.
