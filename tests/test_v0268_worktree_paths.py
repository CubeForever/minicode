"""v0.26.8 —— worktree lane 路径解析（中文 / 空格 / 重命名）。

v0.26.4 曾把这条记为"已知局限":`git status --porcelain`(人类可读格式)
会对含中文/特殊字符的路径做 C 风格转义(`\\344\\270\\255` 形式),
`strip('"')` 只去引号不解转义,于是拿到的是字面量而非真实文件名。

危害不只是"跳过":Windows 上反斜杠是路径分隔符,应用/零污染校验会拿
这个伪路径去拼路径与比对,直接错乱。本文件钉住根治后的行为。

修法:`--porcelain -z`(NUL 分隔、不做转义),并正确处理重命名条目的
两个字段。
"""
from __future__ import annotations

import subprocess
from pathlib import Path


from minicode.tools.worktree import _apply_lane, _lane_paths


def _git_init(p: Path) -> None:
    for c in (["git", "init", "-q"],
              ["git", "config", "user.email", "t@t"],
              ["git", "config", "user.name", "t"]):
        subprocess.run(c, cwd=str(p), check=True)


def _repo(tmp_path: Path, files: dict) -> Path:
    r = tmp_path / "repo"
    r.mkdir(parents=True, exist_ok=True)
    _git_init(r)
    for name, content in files.items():
        (r / name).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(r), check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=str(r), check=True)
    return r


# ---------------------------------------------------------------- 中文 / 空格

def test_chinese_filename_not_escaped(tmp_path):
    """核心回归:中文文件名必须是真实名字,不能是 C 风格转义字面量。"""
    r = _repo(tmp_path, {"a.py": "x = 1\n"})
    (r / "中文文件.py").write_text("y = 2\n", encoding="utf-8")

    paths = _lane_paths(r)
    assert "中文文件.py" in paths, f"中文名被转义/丢失: {paths}"
    assert not any("\\" in p for p in paths), f"出现反斜杠转义字面量: {paths}"


def test_filename_with_space(tmp_path):
    r = _repo(tmp_path, {"a.py": "x = 1\n"})
    (r / "with space.py").write_text("s = 2\n", encoding="utf-8")
    assert "with space.py" in _lane_paths(r)


def test_mixed_ascii_and_cjk(tmp_path):
    r = _repo(tmp_path, {"a.py": "x = 1\n"})
    (r / "中文.py").write_text("1\n", encoding="utf-8")
    (r / "ascii.py").write_text("1\n", encoding="utf-8")
    (r / "a.py").write_text("x = 99\n", encoding="utf-8")
    paths = _lane_paths(r)
    assert {"中文.py", "ascii.py", "a.py"} <= set(paths), paths


# ---------------------------------------------------------------- 重命名

def test_rename_includes_old_path(tmp_path):
    """重命名的旧路径必须收进结果,否则主仓会残留旧文件(只传播一半)。"""
    r = _repo(tmp_path, {"旧名字.py": "o = 1\n"})
    subprocess.run(["git", "mv", "旧名字.py", "新名字.py"], cwd=str(r), check=True)

    paths = _lane_paths(r)
    assert "新名字.py" in paths, paths
    assert "旧名字.py" in paths, f"重命名旧路径未收: {paths}"


def test_rename_applied_end_to_end(tmp_path):
    """端到端:重命名必须在新仓生效且旧文件被删除。"""
    src = _repo(tmp_path / "src", {"旧名字.py": "o = 1\n", "keep.py": "k = 1\n"})
    subprocess.run(["git", "mv", "旧名字.py", "新名字.py"], cwd=str(src), check=True)

    dst = _repo(tmp_path / "dst", {"旧名字.py": "o = 1\n", "keep.py": "k = 1\n"})
    applied = _apply_lane(src, dst)

    assert (dst / "新名字.py").exists(), applied
    assert not (dst / "旧名字.py").exists(), "旧文件未删除(重命名只传播一半)"
    assert (dst / "keep.py").exists(), "无关文件被误删"


# ---------------------------------------------------------------- 端到端:中文

def test_cjk_file_applied_end_to_end(tmp_path):
    src = _repo(tmp_path / "src", {"a.py": "x = 1\n"})
    (src / "中文.py").write_text("y = 2\n", encoding="utf-8")
    dst = _repo(tmp_path / "dst", {"a.py": "x = 1\n"})

    applied = _apply_lane(src, dst)
    assert (dst / "中文.py").exists(), applied
    assert (dst / "中文.py").read_text(encoding="utf-8") == "y = 2\n"


def test_zero_pollution_path_sets_match_for_cjk(tmp_path):
    """零污染校验依赖路径集相等——转义字面量会让它永远不相等。"""
    src = _repo(tmp_path / "src", {"a.py": "x = 1\n"})
    (src / "中文.py").write_text("y = 2\n", encoding="utf-8")
    dst = _repo(tmp_path / "dst", {"a.py": "x = 1\n"})

    before = _lane_paths(src)
    _apply_lane(src, dst)
    after = _lane_paths(dst)
    assert sorted(before) == sorted(after), f"路径集不等: {before} vs {after}"


# ---------------------------------------------------------------- 副产品过滤

def test_artifacts_filtered(tmp_path):
    r = _repo(tmp_path, {"a.py": "x = 1\n"})
    for d in ("__pycache__", ".pytest_cache", ".minicode"):
        (r / d).mkdir(exist_ok=True)
        (r / d / "junk.txt").write_text("j", encoding="utf-8")
    paths = _lane_paths(r)
    assert not any("__pycache__" in p or ".pytest_cache" in p or ".minicode" in p
                   for p in paths), paths


def test_clean_repo_returns_empty(tmp_path):
    r = _repo(tmp_path, {"a.py": "x = 1\n"})
    assert _lane_paths(r) == []


def test_non_repo_returns_empty(tmp_path):
    """非 git 目录不得抛异常(调用方按空处理)。"""
    d = tmp_path / "plain"
    d.mkdir()
    assert _lane_paths(d) == []
