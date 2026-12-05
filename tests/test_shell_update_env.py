"""Tests for `minicode.tools.shell.ShellState.update_env` across the three
supported shells (bash / powershell / cmd).

`update_env` diffs a post-command env dump against the captured baseline and
writes `_env_overrides` (changed/added keys) + `_env_unsets` (removed keys).

`ShellState.__init__` calls `_capture_env_baseline()`, which spawns a real
bash / powershell / cmd subprocess to snapshot the environment — that is
non-deterministic and slow, so every test here builds the instance via
`ShellState.__new__(ShellState)` and sets the persistence attributes by hand.
"""
import base64

from minicode.tools.shell import ShellState


def _make_state(shell: str, baseline):
    """Build a ShellState WITHOUT triggering the subprocess baseline capture
    that `__init__` performs. `baseline=None` simulates "persistence off"."""
    s = ShellState.__new__(ShellState)
    s.shell = shell
    s.background = {}
    s._bg_counter = 0
    s._env_baseline = dict(baseline) if baseline is not None else None
    s._env_overrides = {}
    s._env_unsets = set()
    return s


def _bash_dump(pairs):
    """Encode pairs as bash's `env -0 | base64 -w0` produces: NUL-separated
    KEY=VALUE, then base64. `update_env` validates+decodes this for the bash
    path."""
    raw = "".join(f"{k}={v}\x00" for k, v in pairs)
    return base64.b64encode(raw.encode("utf-8")).decode("ascii")


# --------------------------------------------------------------------------- bash
def test_bash_update_env_records_override_and_unset():
    state = _make_state("bash", {"PATH": "/usr/bin", "MY_VAR": "hello",
                                 "TO_REMOVE": "bye"})
    state.update_env(_bash_dump([("PATH", "/usr/bin"), ("MY_VAR", "world")]))
    assert state._env_overrides == {"MY_VAR": "world"}
    assert state._env_unsets == {"TO_REMOVE"}


def test_bash_update_env_empty_dump_is_noop():
    state = _make_state("bash", {"A": "1", "B": "2", "C": "3"})
    state.update_env("")
    assert state._env_overrides == {}
    assert state._env_unsets == set()


def test_bash_update_env_none_baseline_is_noop():
    state = _make_state("bash", None)
    state.update_env(_bash_dump([("X", "1")]))
    assert state._env_overrides == {}
    assert state._env_unsets == set()


def test_bash_update_env_truncated_dump_is_noop():
    # dump carries only 1 key vs a 4-key baseline -> len(current)*2 < len(base)
    # triggers the truncation guard; nothing is persisted.
    state = _make_state("bash", {"K1": "1", "K2": "2", "K3": "3", "K4": "4"})
    state.update_env(_bash_dump([("K1", "1")]))
    assert state._env_overrides == {}
    assert state._env_unsets == set()


def test_bash_update_env_noise_keys_excluded():
    # PWD / SHLVL belong to _ENV_NOISE and must never reach overrides/unsets.
    state = _make_state("bash", {"REAL": "v", "OTHER": "o"})
    state.update_env(_bash_dump([("REAL", "changed"), ("OTHER", "o"),
                                 ("PWD", "/x"), ("SHLVL", "99")]))
    assert state._env_overrides == {"REAL": "changed"}
    assert state._env_unsets == set()
    assert "PWD" not in state._env_overrides
    assert "SHLVL" not in state._env_overrides


def test_bash_update_env_multiline_value_dropped():
    # bash parses NUL-delimited values, so a value may legitimately contain a
    # newline; the diff loop then skips it (line-based replay can't carry it).
    state = _make_state("bash", {"ML": "x"})
    state.update_env(_bash_dump([("ML", "line1\nline2")]))
    assert state._env_overrides == {}   # multiline value not persisted
    assert state._env_unsets == set()


# -------------------------------------------------------------------- powershell
def test_powershell_update_env_records_override_and_unset():
    state = _make_state("powershell", {"APP": "x", "DB": "sqlite", "OLD": "z"})
    state.update_env("APP=x\r\nDB=postgres\r\n")
    assert state._env_overrides == {"DB": "postgres"}
    assert state._env_unsets == {"OLD"}


# --------------------------------------------------------------------------- cmd
def test_cmd_update_env_records_override_and_unset():
    state = _make_state("cmd", {"USERNAME": "alice", "OS": "win",
                                "TEMP": "C:\\Temp"})
    state.update_env("USERNAME=alice\r\nOS=Windows_NT\r\n")
    assert state._env_overrides == {"OS": "Windows_NT"}
    assert state._env_unsets == {"TEMP"}


def test_cmd_update_env_skips_drive_pseudo_var():
    # cmd `set` emits drive-scoped pseudo-vars like `=C:=C:\foo` (empty key);
    # _parse_env_lines drops lines starting with `=` so they never pollute the
    # diff.
    state = _make_state("cmd", {"USERNAME": "alice", "OS": "win"})
    state.update_env("=C:=C:\\foo\r\nUSERNAME=alice\r\nOS=Windows_NT\r\n")
    assert state._env_overrides == {"OS": "Windows_NT"}
    assert state._env_unsets == set()
    assert not any(k.startswith("=") for k in state._env_overrides)
