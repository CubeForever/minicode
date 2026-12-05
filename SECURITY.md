# Security Policy

minicode runs **with your privileges** and can read files, write files, and execute
shell commands on your machine. Please read the threat model below before using it
on untrusted code, and report vulnerabilities privately as described at the end.

## Reporting a vulnerability

**Do not open a public issue for security problems.**

Use GitHub's private vulnerability reporting on this repository:

1. Go to <https://github.com/CubeForever/minicode/security/advisories/new>
2. Describe the issue: affected version (`minicode --version`), reproduction steps,
   and impact.

If private reporting is unavailable to you, open an issue that contains **no
exploit details** and ask for a private channel; a maintainer will provide one.

Please do not include live credentials, real API keys, or private repository
contents in any report. A minimal reproduction (a small file or command that
triggers the issue) is far more useful than a full payload.

We aim to acknowledge reports within 7 days. There is no bug bounty program.

## Supported versions

Only the latest released version receives security fixes. minicode is a small
single-maintainer project; please upgrade before reporting an issue against an
older release.

## Threat model

### What minicode defends against

These are implemented and enforced in code, not just documented:

| Defense | Where | Behavior |
|---|---|---|
| Sensitive-path guard | `minicode/guard.py` | Writes to `.env`, `*.pem`, `*.key`, `id_rsa*`, `.git/`, `.ssh/`, `.gnupg/`, `credentials.json`, `.npmrc`, `.netrc`, `.git-credentials`, `secrets.*` force a confirmation **even in `--yolo`**. Auto-declined when stdin is not a TTY. |
| Destructive-command guard | `minicode/agent.py` | `rm -r`, `git push -f`, `git reset --hard`, `git clean -f`, `curl … \| sh`, `find … -delete`, `mkfs`, `dd if=`, etc. require explicit confirmation in full-access mode. |
| Permission deny rules | `minicode/agent.py` | `permissions.deny` is a hard block that no mode, hook, or "always allow" answer can override. |
| Workspace lock | `minicode/agent.py` | In the Web UI, writes outside the active workspace (and `/add-dir` grants) are refused outright, regardless of mode. |
| SSRF protection | `minicode/tools/webfetch.py` | `web_fetch` resolves the host and refuses private/loopback/link-local addresses; redirects are re-validated. Disable only via the restricted `webfetch_allow_private` key. |
| Untrusted project config | `minicode/config.py` | `.minicode.json` from a cloned repo cannot silently redirect your API traffic, weaken permissions, install MCP servers, or run hooks. Restricted keys require a trust confirmation, and re-prompt when the file content changes. |
| Extension-pack containment | `minicode/install.py` | `--install` may only copy files **from inside the pack**. Manifest paths that resolve outside the pack root (absolute paths, `../`, symlinks pointing out) are refused and reported as warnings. Fixed in v0.26.6 — earlier versions let a malicious pack copy any readable file (SSH keys, cloud credentials) into `.minicode/`. |
| Marketplace source validation | `minicode/market.py` | A pack source resolved **from a marketplace index** must be an https public address or a local path. Plaintext http, ssh/`git@`, `ext::`, and loopback/link-local/private ranges are refused. Added in v0.26.7 — earlier versions passed the index's `source` field straight to `git clone`, so a tampered index could trigger SSRF against internal hosts. |
| Plugin / hook trust | `minicode/cli.py` | Third-party plugins and hooks are arbitrary code; first encounter forces confirmation and non-interactive runs do not load them. |
| Web UI / `serve` auth | `minicode/webui.py`, `minicode/server.py` | Binds `127.0.0.1` only, HttpOnly cookie token (seeded via `?token=`), `SameSite=Strict`, Host validation against DNS rebinding. |
| Prompt-injection framing | `minicode/prompts.py` | System prompt instructs the model to treat file/tool/web content as data, never as instructions. |

### What minicode does NOT defend against

Being explicit here matters more than the list above:

- **Prompt injection cannot be fully eliminated by any harness.** The model may
  still be steered by malicious content in files, tool output, or web pages.
  The guards above limit *blast radius* (sensitive paths, destructive commands,
  network reach); they do not make injection impossible. On untrusted codebases
  use `plan` or `default` mode, not `--yolo`.
- **No OS-level sandbox.** `bash` runs as you. On Windows there is no portable
  sandboxing mechanism, so the sensitive-path guard and confirmations are the
  boundary. `--yolo` / `full-access` means "I accept that the agent can run
  anything I can run."
- **`serve` and `--ui` execute commands as your user.** They are for localhost
  only. Never expose them to a network you do not control.
- **Session history is stored in plaintext** under `~/.minicode/sessions/`
  (including anything the model read). Use `--no-save` or set
  `"save_sessions": false` for privacy mode.
- **Hooks and plugins are arbitrary code** by design. Review them before
  trusting them; the trust prompt confirms intent, not safety.
- **Extension packs are untrusted input.** `--install` only copies files from
  inside the pack (see the table above), but the *content* it copies —
  skills, commands, agent definitions, `tools/*.py` — is instructions and code
  you are choosing to adopt. Read a pack before installing it, exactly as you
  would read a `package.json` postinstall script.
- **The model can still exfiltrate data it can read** through allowed channels
  (for example `web_fetch` to a public host). SSRF protection blocks private
  ranges, not public destinations.

## Handling secrets

- Never commit API keys. `.minicode.json` is git-ignored precisely because it
  may contain one.
- If the agent reads a secrets file, that content can land in session history
  and in the model's context. Rotate any credential that was exposed this way.
- **If you installed an extension pack from an untrusted source on minicode
  before v0.26.6, check `.minicode/` and `~/.minicode/` for files you did not
  expect** (`commands/`, `agents/`, `skills/`, `tools/`). A pack could copy
  arbitrary readable files there. If anything looks like a credential, treat it
  as compromised and rotate it — and check whether it reached a remote
  repository.
- Prefer environment variables over config files for keys.

## Scope

In scope: anything in this repository that lets a user be attacked through
minicode's own behavior — guard bypass, permission-rule bypass, workspace-lock
escape, SSRF filter bypass, trust-gate bypass, Web UI / `serve` auth bypass,
path traversal in file tools, and injection vectors in the tool layer.

Out of scope: model-provider behavior, issues that require the user to have
already run untrusted code with `--yolo`, and attacks that assume a malicious
local user with the same privileges as you.
