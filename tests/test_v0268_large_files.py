"""v0.26.8 —— 大文件内存边界（read_file 流式 / edit 拒绝）。

问题:`read_file` 是 `kind="read"`(自动批准、从不确认),却把整个文件
`read_bytes → decode → splitlines`,只为返回最多 2000 行。实测 44MB 日志
会物化 700,000 个字符串对象;数百 MB 足以让进程 OOM——而模型完全可以让
它去读一个大日志,无需任何确认。

`edit_file` / `apply_patch` 需要全量读入做锚点匹配,同样会 OOM。但它们
**无法**流式(匹配必须看到全文),所以正确做法是明确拒绝 + 给出替代方案。

测试设计:把 `FULL_READ_LIMIT` monkeypatch 成一个**很小的值**(几 KB),
于是用 KB 级文件就能确定性地覆盖"阈值内全量 / 超阈值流式"两条路径。
首版我用真实阈值去算文件大小(生成 8MB+ 文件),结果一旦有人调高常量,
fixture 就去生成 1GB 文件、测试跑近一分钟——测试不该依赖被测常量。
"""
from __future__ import annotations

import tracemalloc
from pathlib import Path

import pytest

import minicode.tools.fs as fs_mod
from minicode.config import Config
from minicode.session import Session
from minicode.tools.base import ToolContext, ToolError
from minicode.tools.fs import (EditFileTool, ReadFileTool, _count_and_slice,
                               _read_text)
from minicode.ui import UI

SMALL_LIMIT = 2000      # 测试用阈值(真实值 8MB,此处缩小以便用 KB 文件)


@pytest.fixture(autouse=True)
def _small_limit(monkeypatch):
    monkeypatch.setattr(fs_mod, "FULL_READ_LIMIT", SMALL_LIMIT)


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(cwd=tmp_path, config=Config(), session=Session(), ui=UI())


def _file(tmp_path: Path, lines: int, name: str = "f.txt") -> Path:
    p = tmp_path / name
    body = "".join(f"line {i} padding padding\n" for i in range(lines))
    p.write_text(body, encoding="utf-8")
    return p


def _big(tmp_path: Path, name: str = "big.txt") -> Path:
    """远超测试阈值(约 30KB)。"""
    return _file(tmp_path, 1200, name)


# ---------------------------------------------------------------- read_file

def test_under_threshold_uses_exact_total(tmp_path):
    """阈值内保持原语义:精确总行数 + splitlines 行为。"""
    _file(tmp_path, 10, "small.txt")
    assert (tmp_path / "small.txt").stat().st_size <= SMALL_LIMIT
    out = ReadFileTool().run({"path": "small.txt", "limit": 3}, _ctx(tmp_path))
    assert "of 10" in out, out          # 精确总数
    assert "read streamed" not in out, "小文件不应走流式"


def test_over_threshold_streams(tmp_path):
    """核心回归:超阈值必须走流式,且给出 streamed 标记。"""
    p = _big(tmp_path)
    assert p.stat().st_size > SMALL_LIMIT
    out = ReadFileTool().run({"path": p.name, "limit": 2}, _ctx(tmp_path))
    assert "read streamed" in out, out[:200]
    assert "of 1200" in out, "流式路径的总行数也必须精确"


def test_stream_memory_bounded(tmp_path):
    """流式的峰值内存不得随行数线性增长。

    对比同一文件的全量读取峰值——流式应显著更低。用比值而非绝对数,
    避免依赖机器/解释器差异。
    """
    p = _big(tmp_path)
    ctx = _ctx(tmp_path)

    tracemalloc.start()
    ReadFileTool().run({"path": p.name, "limit": 2}, ctx)
    _c, stream_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    tracemalloc.start()
    _read_text(p).splitlines()
    _c, full_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert stream_peak < full_peak, (
        f"流式峰值 {stream_peak} 未低于全量 {full_peak}——流式未生效")


def test_stream_result_matches_full_read(tmp_path):
    p = _big(tmp_path)
    ref = _read_text(p).splitlines()
    ctx = _ctx(tmp_path)
    for off, lim in ((1, 3), (len(ref) // 2, 4), (len(ref) - 1, 2)):
        out = ReadFileTool().run({"path": p.name, "offset": off, "limit": lim}, ctx)
        got = [ln.split("\t", 1)[1] for ln in out.splitlines() if "\t" in ln]
        assert got == ref[off - 1: off - 1 + lim], f"offset={off} 内容不一致"


def test_stream_beyond_eof(tmp_path):
    p = _big(tmp_path)
    out = ReadFileTool().run({"path": p.name, "offset": 99_999_999, "limit": 5},
                             _ctx(tmp_path))
    assert "beyond end of file" in out
    assert "total" in out


def test_count_and_slice_total_matches(tmp_path):
    p = _big(tmp_path)
    sel, total = _count_and_slice(p, 1, 2)
    ref = _read_text(p).splitlines()
    assert total == len(ref), "流式总行数与全量不一致"
    assert sel == ref[:2]


def test_binary_detection_consistent(tmp_path):
    """同一个小文件走哪条路径都拒绝二进制——不能因阈值切换改变结论。"""
    p = tmp_path / "bin.dat"
    p.write_bytes(b"\x00\x01\x02" * 10)
    with pytest.raises(ToolError):
        _read_text(p)
    with pytest.raises(ToolError):
        _count_and_slice(p, 1, 5)


# ---------------------------------------------------------------- edit_file

def test_edit_large_refused_with_actionable_message(tmp_path):
    """edit 无法流式(匹配要看全文),必须拒绝并给替代方案。"""
    p = _big(tmp_path)
    ctx = _ctx(tmp_path)
    ReadFileTool().run({"path": p.name, "limit": 2}, ctx)   # 满足 read-before-edit

    with pytest.raises(ToolError) as ei:
        EditFileTool().run({"path": p.name, "old_string": "line 5 ",
                            "new_string": "X"}, ctx)
    msg = str(ei.value)
    assert "超过编辑上限" in msg, msg
    assert "read_file" in msg and "offset" in msg, "应给出可行替代路径"


def test_edit_small_still_works(tmp_path):
    p = tmp_path / "ok.txt"
    p.write_text("hello world\n", encoding="utf-8")
    ctx = _ctx(tmp_path)
    ReadFileTool().run({"path": "ok.txt"}, ctx)
    EditFileTool().run({"path": "ok.txt", "old_string": "world",
                        "new_string": "there"}, ctx)
    assert p.read_text(encoding="utf-8") == "hello there\n"


def test_require_editable_boundary(tmp_path):
    """边界:恰好等于上限放行,超过 1 字节即拒绝(用 > 不是 >=)。"""
    exact = tmp_path / "exact.txt"
    exact.write_bytes(b"x" * SMALL_LIMIT)
    fs_mod._require_editable(exact)          # 不抛

    over = tmp_path / "over.txt"
    over.write_bytes(b"x" * (SMALL_LIMIT + 1))
    with pytest.raises(ToolError):
        fs_mod._require_editable(over)


def test_apply_patch_large_refused(tmp_path):
    """apply_patch 与 edit_file 同源守卫。"""
    from minicode.tools.patch import ApplyPatchTool
    p = _big(tmp_path)
    ctx = _ctx(tmp_path)
    ReadFileTool().run({"path": p.name, "limit": 2}, ctx)
    patch = (f"*** Begin Patch\n*** Update File: {p.name}\n"
             "@@\n-line 5 padding padding\n+CHANGED\n*** End Patch\n")
    with pytest.raises(ToolError) as ei:
        ApplyPatchTool().run({"patch": patch}, ctx)
    assert "超过编辑上限" in str(ei.value), str(ei.value)
