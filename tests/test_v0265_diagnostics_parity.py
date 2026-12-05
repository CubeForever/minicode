"""v0.26.5 —— 终端 / Web 命令双实现漂移防护。

背景:`/doctor` 与 `/stats` 曾在 cli.py 与 webui.py 各有一份实现,并且已经
漂移——Web 版 `/doctor` 缺少 `provider` 与 `sessions 目录可写` 两项检查
(旧审查报告 P1-1 记录过,当时未修)。

双实现必然漂移:改一边的人不知道另一边存在,也没有任何测试能发现差异。
修法不是"把缺的两项补上"(下次还会漂),而是**消除双实现**——采集逻辑收
敛到 minicode/diagnostics.py,两端只做渲染。

本文件钉住"两端检查项一致",让漂移在推送前就失败。
"""
from __future__ import annotations


from minicode.agent import Agent
from minicode.checkpoints import CheckpointManager
from minicode.config import Config
from minicode.diagnostics import doctor_rows, format_stats, stats_summary
from minicode.fake import FakeProvider
from minicode.session import Session
from minicode.tools import build_registry
from minicode.tools.shell import ShellState
from minicode.ui import UI


def _agent(tmp_path) -> Agent:
    cfg = Config(provider="fake", api_key="k", model="fake", mode="default")
    cfg.cwd = tmp_path
    cfg.save_sessions = False
    return Agent(FakeProvider([{"text": "ok"}]), Session(), UI(), cfg,
                 build_registry(ShellState(tmp_path, "bash")),
                 checkpoints=CheckpointManager(tmp_path / "ck"))


# ---------------------------------------------------------------- 采集唯一性

def test_doctor_rows_include_previously_missing_checks(tmp_path):
    """Web 版曾缺 provider 与 sessions 目录可写——现在由共享采集保证。"""
    rows = doctor_rows(_agent(tmp_path))
    labels = [k for k, _v, _ok in rows]
    assert "provider" in labels, labels
    assert "sessions 目录" in labels, labels
    assert "api_key" in labels and "model" in labels and "shell" in labels


def test_doctor_rows_cover_expected_core_set(tmp_path):
    """核心检查项集合固定——防止有人误删某项而无人察觉。"""
    labels = {k for k, _v, _ok in doctor_rows(_agent(tmp_path))}
    for must in ("python", "shell", "api_key", "base_url", "model",
                 "provider", "sessions 目录", "项目记忆", "tab 补全"):
        assert must in labels, f"缺少检查项 {must}: {sorted(labels)}"


def test_doctor_uses_cfg_cwd_not_process_cwd(tmp_path, monkeypatch):
    """项目记忆检查必须看 agent 的工作目录,而非进程 cwd。

    Web/serve 模式切换工作区后两者不同——用 Path.cwd() 会检查错目录,
    报出"未找到项目记忆"误导用户(CLI 旧实现就是这个 bug)。
    """
    work = tmp_path / "workspace"
    work.mkdir()
    (work / "MINICODE.md").write_text("# ctx\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)          # 进程 cwd 里没有上下文文件

    agent = _agent(work)
    rows = dict((k, v) for k, v, _ok in doctor_rows(agent))
    assert rows["项目记忆"] == "MINICODE.md", \
        f"应按 cfg.cwd 检查,实际: {rows['项目记忆']!r}"


# ---------------------------------------------------------------- stats

def test_stats_summary_counts_sessions(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    Session(messages=[
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "name": "read_file", "args": "{}"}]},
        {"role": "tool", "name": "read_file", "content": "x"},
        {"role": "tool", "name": "bash", "content": "boom", "is_error": True},
    ]).save(d / "a.json")

    s = stats_summary(d)
    assert s["sessions"] == 1
    assert s["messages"] == 4
    assert s["tool_calls"] == 2
    assert s["tool_errors"] == 1
    assert s["error_rate"] == 50.0
    assert ("read_file", 1) in s["top_tools"]


def test_stats_summary_empty_dir_no_zero_division(tmp_path):
    """空目录不能除零——旧实现用内联三元,抽取后必须保持这个语义。"""
    s = stats_summary(tmp_path)
    assert s["sessions"] == 0 and s["error_rate"] == 0.0
    assert "错误率 0.0%" in format_stats(s)


def test_stats_skips_corrupt_session_files(tmp_path):
    """损坏的会话文件不能让 /stats 崩掉(旧实现靠 try/except 跳过)。"""
    d = tmp_path / "sessions"
    d.mkdir()
    (d / "broken.json").write_text("{not json", encoding="utf-8")
    Session(messages=[{"role": "user", "content": "hi"}]).save(d / "ok.json")
    s = stats_summary(d)
    assert s["sessions"] == 2          # 文件数照算
    assert s["messages"] == 1          # 损坏的不计入


# ---------------------------------------------------------------- 两端一致性

def test_cli_and_web_doctor_render_same_checks(tmp_path):
    """核心回归:终端与 Web 的 /doctor 必须输出同一组检查项。

    只要有人再把某一端改成独立实现并漏项,本测试立刻失败。
    """
    from minicode.cli import _doctor

    agent = _agent(tmp_path)

    class Cap:
        def __init__(self):
            self.out = []

        def plain(self, msg=""):
            self.out.append(msg)

    cap = Cap()
    _doctor(agent, cap)
    cli_text = "\n".join(cap.out)

    from minicode.webui import WebUIServer
    web = WebUIServer.__new__(WebUIServer)
    web.agent, web.cfg = agent, agent.config
    res = web._dispatch_command("/doctor")
    web_text = res["output"]

    def labels(text):
        out = set()
        for ln in text.splitlines():
            ln = ln.strip().lstrip("✓✗").strip()
            if ln:
                out.add(ln.split()[0])
        return out

    assert labels(cli_text) == labels(web_text), (
        f"两端 /doctor 检查项漂移\n终端: {sorted(labels(cli_text))}\n"
        f"Web : {sorted(labels(web_text))}")


def test_cli_and_web_stats_agree(tmp_path, monkeypatch):
    """两端 /stats 数字必须一致。"""
    from minicode import session as sess_mod
    d = tmp_path / "sessions"
    d.mkdir()
    monkeypatch.setattr(sess_mod, "SESSIONS_DIR", d)
    Session(messages=[
        {"role": "user", "content": "hi"},
        {"role": "tool", "name": "bash", "content": "boom", "is_error": True},
    ]).save(d / "a.json")

    from minicode.cli import _stats

    class Cap:
        def __init__(self):
            self.out = []

        def plain(self, msg=""):
            self.out.append(msg)

    cap = Cap()
    _stats(cap)
    cli_text = "\n".join(cap.out).replace("  ", "")

    from minicode.webui import WebUIServer
    agent = _agent(tmp_path)
    web = WebUIServer.__new__(WebUIServer)
    web.agent, web.cfg = agent, agent.config
    web_text = web._dispatch_command("/stats")["output"]

    assert "会话 1" in cli_text and "会话 1" in web_text
    assert "错误率 100.0%" in cli_text and "错误率 100.0%" in web_text
