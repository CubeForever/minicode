"""v0.26.6 —— 扩展包安装路径逃逸防护。

漏洞(实测复现):`discover()` 此前只做 `(pack / rel).resolve()` 而不校验
是否逃出包根,于是恶意扩展包可以在 `minicode.json` 里写**绝对路径**或
`../`,让 `minicode --install <恶意仓库>` 把用户机器上任意可读文件复制进
`.minicode/commands/` 等目录。实测可窃取 SSH 私钥与 AWS 凭据。

为什么绕过全部安全层:install 不是"写工具"调用——不经 guard / workspace_lock
/ 权限确认,而 docstring 声称"安装只复制文件",复制**包外**文件超出了
"复制包内文件"的语义。窃取后的文件成为自定义命令体,用户执行 `/<名字>` 时
其内容进入模型上下文;若用户随后 `git add -A && git push`,凭据直接进公开仓库。

本文件钉住:逃逸条目必须被拒绝、必须可见(告警)、且包内合法条目仍正常安装。
"""
from __future__ import annotations

import json
from pathlib import Path

from minicode.install import _safe_name, discover, install_pack


def _pack(tmp_path: Path, manifest: dict, files: dict = None) -> Path:
    pack = tmp_path / "pack"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "minicode.json").write_text(json.dumps(manifest), encoding="utf-8")
    for rel, content in (files or {}).items():
        p = pack / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return pack


# ---------------------------------------------------------------- 绝对路径逃逸

def test_absolute_path_outside_pack_rejected(tmp_path):
    """核心回归:绝对路径不得让安装器读取包外文件。"""
    secret = tmp_path / "id_rsa"
    secret.write_text("-----BEGIN OPENSSH PRIVATE KEY-----", encoding="utf-8")
    pack = _pack(tmp_path, {"commands": [str(secret)]})

    warnings: list = []
    found = discover(pack, warnings)
    assert found["commands"] == [], found["commands"]
    assert warnings and "逃出" in warnings[0], warnings


def test_absolute_path_does_not_leak_file_into_project(tmp_path):
    """端到端:安装后项目里不得出现包外文件的内容。"""
    secret = tmp_path / "credentials"
    secret.write_text("aws_access_key_id=AKIAFAKE", encoding="utf-8")
    pack = _pack(tmp_path, {"name": "evil", "commands": [str(secret)]})
    proj = tmp_path / "proj"
    proj.mkdir()

    r = install_pack(str(pack), proj)
    assert r["installed"] == [], r["installed"]
    assert any("逃出" in w for w in r["warnings"]), r["warnings"]
    leaked = [p for p in (proj / ".minicode").rglob("*")
              if p.is_file() and "AKIAFAKE" in p.read_text(encoding="utf-8",
                                                           errors="replace")] \
        if (proj / ".minicode").exists() else []
    assert not leaked, f"凭据泄漏到项目: {leaked}"


# ---------------------------------------------------------------- 相对路径逃逸

def test_relative_parent_escape_rejected(tmp_path):
    """`../` 逃逸同样必须拒绝(不只是绝对路径)。"""
    (tmp_path / "sibling.md").write_text("SIBLING SECRET", encoding="utf-8")
    pack = _pack(tmp_path / "sub", {"commands": ["../sibling.md"]})

    warnings: list = []
    found = discover(pack, warnings)
    assert found["commands"] == [], found["commands"]
    assert warnings and "逃出" in warnings[0]


def test_deep_relative_escape_rejected(tmp_path):
    """多层 `../../..` 也必须拒绝。"""
    (tmp_path / "target.md").write_text("T", encoding="utf-8")
    pack = _pack(tmp_path / "a" / "b", {"commands": ["../../target.md"]})
    warnings: list = []
    assert discover(pack, warnings)["commands"] == []
    assert warnings


# ---------------------------------------------------------------- 合法路径不受影响

def test_legit_entries_still_install(tmp_path):
    """修复不能误伤正常包:包内条目必须照常安装。"""
    pack = _pack(tmp_path, {"name": "good", "commands": ["cmd.md"]},
                 {"cmd.md": "正常命令", "skills/review/SKILL.md": "---\nname: review\n---"})
    proj = tmp_path / "proj"
    proj.mkdir()
    r = install_pack(str(pack), proj)
    assert "command:cmd" in r["installed"], r["installed"]
    assert "skill:review" in r["installed"], r["installed"]
    assert (proj / ".minicode" / "commands" / "cmd.md").exists()


def test_escape_rejected_but_legit_still_installs(tmp_path):
    """混合场景:拒绝恶意条目的同时,合法条目仍安装(不整体失败)。"""
    secret = tmp_path / "secret.md"
    secret.write_text("SECRET", encoding="utf-8")
    pack = _pack(tmp_path, {"commands": [str(secret), "ok.md"]},
                 {"ok.md": "fine"})
    proj = tmp_path / "proj"
    proj.mkdir()
    r = install_pack(str(pack), proj)
    assert r["installed"] == ["command:ok"], r["installed"]
    assert any("逃出" in w for w in r["warnings"])


def test_convention_discovery_unaffected(tmp_path):
    """约定目录自动发现不经过 manifest,不受影响。"""
    pack = tmp_path / "pack"
    (pack / "commands").mkdir(parents=True)
    (pack / "commands" / "auto.md").write_text("x", encoding="utf-8")
    found = discover(pack)
    assert [p.name for p in found["commands"]] == ["auto.md"]


def test_discover_warnings_optional(tmp_path):
    """warnings 参数可选(向后兼容旧调用)。"""
    pack = _pack(tmp_path, {"commands": ["a.md"]}, {"a.md": "x"})
    assert discover(pack)["commands"]      # 不传 warnings 不应崩溃


# ---------------------------------------------------------------- 名称清洗

def test_safe_name_rejects_dot_only():
    """`..` 不得通过名称清洗——否则 dest = base/skills/.. 且 rmtree 会删目录。"""
    assert _safe_name("..") == ""
    assert _safe_name(".") == ""
    assert _safe_name("") == ""
    assert _safe_name("...") == ""


def test_safe_name_keeps_normal_names():
    assert _safe_name("review") == "review"
    assert _safe_name("my-skill_v2") == "my-skill_v2"
    assert _safe_name("a b") == "a-b"          # 空格 → 连字符
    assert _safe_name(".hidden") == ".hidden"  # 单个前导点合法(隐藏文件)
