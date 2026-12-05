"""诊断数据采集（终端 / Web / serve 共用）。

v0.26.5 抽取:此前 `/doctor` 与 `/stats` 在 cli.py 与 webui.py 各有一份实现,
且已经漂移——Web 版 `/doctor` 缺少 `provider` 与 `sessions 目录可写` 两项检查
(旧审查报告 P1-1 记录过,当时未修)。双实现必然漂移:改一边的人不知道另一边
存在,也没有任何测试能发现差异。

这里只**采集**结构化数据,不渲染:终端要 ANSI 着色、Web 要纯文本,渲染差异
留在各自调用方。采集逻辑唯一,保证两端检查项永远一致。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import List, Tuple

# (label, value, ok)
Row = Tuple[str, str, bool]


def doctor_rows(agent) -> List[Row]:
    """环境自检项。终端与 Web 渲染同一份数据。

    注意 cwd 取 `cfg.cwd` 而非 `Path.cwd()`:Web/serve 模式的 agent 工作目录
    与进程 cwd 可能不同(工作区切换),用 Path.cwd() 会检查错目录。
    """
    cfg = agent.config
    cwd = Path(getattr(cfg, "cwd", None) or Path.cwd())
    rows: List[Row] = []
    rows.append(("python", f"{sys.version_info.major}.{sys.version_info.minor}."
                           f"{sys.version_info.micro}", True))
    shell = cfg.shell_name
    found = bool(shutil.which(shell) if shell != "cmd" else shutil.which("cmd"))
    rows.append(("shell", shell, found))
    rows.append(("api_key", "已配置" if cfg.api_key else "未配置", bool(cfg.api_key)))
    rows.append(("base_url", cfg.base_url or "（默认）", True))
    rows.append(("model", cfg.model, True))
    rows.append(("provider", cfg.provider, True))

    from .session import SESSIONS_DIR
    try:
        SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        rows.append(("sessions 目录", f"{SESSIONS_DIR} 可写", True))
    except OSError as e:
        rows.append(("sessions 目录", f"不可写：{e}", False))

    ctx_file = next((n for n in ("MINICODE.md", "AGENTS.md", "CLAUDE.md")
                     if (cwd / n).exists()), None)
    rows.append(("项目记忆", ctx_file or "未找到（/init 可生成）", bool(ctx_file)))

    from .lineinput import HAS_READLINE
    rows.append(("tab 补全", "可用" if HAS_READLINE
                 else "不可用（Windows 可 pip install pyreadline3）", HAS_READLINE))

    if getattr(agent, "mcp", None) is not None:
        for name, c in agent.mcp.clients.items():
            ok = c.status == "connected"
            rows.append((f"mcp:{name}",
                         c.status + (f" ({len(c.tools)} tools)" if ok else "")
                         + (f" — {c.error}" if c.error else ""), ok))
    return rows


def stats_summary(sessions_dir: Path) -> dict:
    """历史会话统计。返回结构化数据,由调用方渲染。"""
    files = list(Path(sessions_dir).glob("*.json"))
    total_msgs = total_tools = errors = 0
    tool_counts: dict = {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for m in d.get("messages", []):
            total_msgs += 1
            if m.get("role") == "tool":
                total_tools += 1
                n = m.get("name") or "?"
                tool_counts[n] = tool_counts.get(n, 0) + 1
                if m.get("is_error"):
                    errors += 1
    return {
        "sessions": len(files),
        "messages": total_msgs,
        "tool_calls": total_tools,
        "tool_errors": errors,
        "error_rate": (errors / total_tools * 100) if total_tools else 0.0,
        "top_tools": sorted(tool_counts.items(), key=lambda kv: -kv[1])[:5],
    }


def format_stats(s: dict) -> str:
    """stats_summary → 单行文本（终端与 Web 共用同一格式）。"""
    lines = [f"会话 {s['sessions']} · 消息 {s['messages']} · "
             f"工具调用 {s['tool_calls']} · 工具错误 {s['tool_errors']}"
             f"（错误率 {s['error_rate']:.1f}%）"]
    if s["top_tools"]:
        lines.append("最常用工具："
                     + "、".join(f"{n}×{c}" for n, c in s["top_tools"]))
    return "\n".join(lines)
