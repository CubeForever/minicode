"""v0.26.5 —— serve 模式回合链路完整性（旧审查报告 P0-1,当时漏修）。

背景:server.py 此前直接调 `agent.run_turn()`,绕过 `cli._run_turn`,导致
serve 模式静默丢失整条回合链路:

  - user_prompt_submit hook（可拦截提示词的安全钩子）
  - stop / turn_end hook
  - _after_turn:会话落盘、microcompaction、自动压缩、token 统计
  - _postmortem:失败教训写入项目大脑
  - _self_verify:自检门禁（项目三项独创之一）
  - _maybe_autoskill:经验引擎

即 API 调用方拿到的智能体比 REPL 用户弱一档,且毫无提示。同类缺陷在
`-p` 模式已修过(cli.py 注释「-p 此前跳过回合收尾」),serve 是最后一个
漏网点。

这些测试用**真实 Agent**（非 stub）——旧 `CrashingAgent` stub 缺少
`_run_hook` 等方法,换成 _run_turn 后会在无关位置抛 AttributeError,
让 500 断言"因为错误的原因而通过"。真实 Agent 才能钉住真实语义。
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request


from minicode.agent import Agent
from minicode.checkpoints import CheckpointManager
from minicode.config import Config
from minicode.fake import FakeProvider
from minicode.server import MinicodeServer
from minicode.session import Session
from minicode.tools import build_registry
from minicode.tools.shell import ShellState


def make_agent(tmp_path, provider, mode="yolo") -> Agent:
    cfg = Config(provider="fake", api_key="", model="fake", mode=mode)
    cfg.cwd = tmp_path
    cfg.save_sessions = False   # 不落盘,避免测试写用户目录
    # serve 模式用 SilentUI(cli.main 里就是这么构造的);这里用 UI() 亦可,
    # 但 pytest 捕获输出时两者等价——保持与生产路径一致用 SilentUI。
    from minicode.cli import SilentUI
    return Agent(provider, Session(), SilentUI(), cfg,
                 build_registry(ShellState(tmp_path, "bash")),
                 checkpoints=CheckpointManager(tmp_path / "ck"))


def serve(srv):
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", srv.port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.02)
    return t


def post(srv, path, body, tries=3):
    """POST 到 serve;连接层抖动重试(Windows 全量跑时偶发连接重置)。"""
    import http.client
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{srv.port}{path}",
                data=json.dumps(body).encode("utf-8"), method="POST",
                headers={"X-Minicode-Token": srv.token,
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except (http.client.RemoteDisconnected, ConnectionResetError,
                ConnectionAbortedError) as e:
            last = e
            time.sleep(0.1)
    raise AssertionError(f"连接重试耗尽: {last}")


# ---------------------------------------------------------------- 链路完整性

def test_serve_turn_runs_stop_and_turn_end_hooks(tmp_path):
    """stop / turn_end hook 必须触发——它们只在 cli._run_turn 里跑。"""
    agent = make_agent(tmp_path, FakeProvider([{"text": "ok"}]))
    fired = []
    agent._run_hook = lambda ev, payload, tool_name="": (
        fired.append(ev) or (None, "", False))

    srv = MinicodeServer(agent, host="127.0.0.1", port=0)
    serve(srv)
    try:
        code, body = post(srv, "/api/turn", {"prompt": "hi"})
        assert code == 200, body
        # user_prompt_submit(入口) + stop(成功回合) + turn_end(收尾)
        assert "user_prompt_submit" in fired, fired
        assert "stop" in fired, fired
        assert "turn_end" in fired, fired
    finally:
        srv.shutdown()


def test_serve_turn_blocked_by_user_prompt_submit_hook(tmp_path):
    """user_prompt_submit hook 是安全钩子(可拦截提示词)。
    serve 模式此前完全绕过它——拦截能力静默失效。"""
    agent = make_agent(tmp_path, FakeProvider([{"text": "ok"}]))
    agent._run_hook = lambda ev, payload, tool_name="": (
        ("blocked by policy", "", False) if ev == "user_prompt_submit"
        else (None, "", False))

    srv = MinicodeServer(agent, host="127.0.0.1", port=0)
    serve(srv)
    try:
        code, body = post(srv, "/api/turn", {"prompt": "hi"})
        assert code == 403, body           # 拦截 → 403,不是 500 也不是 200
        assert "拦截" in body.get("error", ""), body
        # 被拦截的提示词不应进入会话
        assert agent.session.messages == []
    finally:
        srv.shutdown()


def test_serve_turn_uses_cli_run_turn_not_agent_run_turn(tmp_path):
    """直接钉住根因:server 必须走 cli._run_turn,而不是 agent.run_turn。

    这是本缺陷的最小充分回归——只要有人再把它改回直接调 agent.run_turn,
    本测试立刻失败。
    """
    agent = make_agent(tmp_path, FakeProvider([{"text": "ok"}]))
    srv = MinicodeServer(agent, host="127.0.0.1", port=0)

    import minicode.cli as cli_mod
    seen = []
    real = cli_mod._run_turn

    def spy(ag, text, _in_verify=False):
        seen.append(text)
        return real(ag, text, _in_verify)

    cli_mod._run_turn = spy
    try:
        out = srv._run_turn("hi", False)
    finally:
        cli_mod._run_turn = real
    assert seen == ["hi"], "server 未走 cli._run_turn(回合链路不完整)"
    assert out["status"] == "ok", out
    assert out["result"] == "ok", out


def test_serve_turn_maps_error_status_to_500(tmp_path):
    """_run_turn 会吞掉异常并返回 status='error'(为保持 REPL 存活)。
    HTTP 语义不能被这个兜底吞掉——调用方必须能区分成功与失败。"""
    agent = make_agent(tmp_path, FakeProvider([{"text": "x"}]))

    def boom(text):
        raise RuntimeError("boom")

    agent.run_turn = boom
    srv = MinicodeServer(agent, host="127.0.0.1", port=0)
    serve(srv)
    try:
        code, body = post(srv, "/api/turn", {"prompt": "hi"})
        assert code == 500, body
    finally:
        srv.shutdown()


def test_serve_turn_runs_verify_gate_on_file_change(tmp_path):
    """自检门禁是项目三项独创之一,serve 模式此前静默跳过。

    用**真实文件改动**触发门(门的前置条件是 mutated=True),并断言
    agent.last_verify_ok 被置位——该字段只有 _self_verify 会写,
    是"门确实跑过"的可靠信号。
    """
    agent = make_agent(tmp_path, FakeProvider([
        {"text": "写文件",
         "tool_calls": [{"id": "c1", "name": "write_file",
                         "args": json.dumps({"path": "out.txt",
                                             "content": "hi\n"})}]},
        {"text": "完成"},
    ]))
    agent.config.verify_command = f'"{__import__("sys").executable}" -c "print(1)"'
    srv = MinicodeServer(agent, host="127.0.0.1", port=0)
    serve(srv)
    try:
        code, _ = post(srv, "/api/turn", {"prompt": "写一个文件"})
        assert code == 200
    finally:
        srv.shutdown()
    assert (tmp_path / "out.txt").exists(), "工具未执行"
    # last_verify_ok 只有 _self_verify 会写;None = 门从未跑过
    assert agent.last_verify_ok is True, \
        f"自检门禁未运行(last_verify_ok={agent.last_verify_ok!r})"


def test_serve_yolo_flag_restores_mode(tmp_path):
    """yolo=True 临时提权,回合结束必须恢复原模式——否则后续请求
    全部继承 full-access,等于静默降级权限。"""
    agent = make_agent(tmp_path, FakeProvider([{"text": "ok"}]), mode="default")
    srv = MinicodeServer(agent, host="127.0.0.1", port=0)
    serve(srv)
    try:
        code, _ = post(srv, "/api/turn", {"prompt": "hi", "yolo": True})
        assert code == 200
        assert agent.config.mode == "default", agent.config.mode
    finally:
        srv.shutdown()


def test_serve_yolo_mode_restored_even_on_error(tmp_path):
    """异常路径也必须恢复模式(finally 覆盖)。"""
    agent = make_agent(tmp_path, FakeProvider([{"text": "x"}]), mode="plan")

    def boom(text):
        raise RuntimeError("boom")

    agent.run_turn = boom
    srv = MinicodeServer(agent, host="127.0.0.1", port=0)
    serve(srv)
    try:
        post(srv, "/api/turn", {"prompt": "hi", "yolo": True})
        assert agent.config.mode == "plan", agent.config.mode
    finally:
        srv.shutdown()


def test_serve_turn_persists_session_when_enabled(tmp_path, monkeypatch):
    """_after_turn 负责会话落盘——serve 模式此前完全不落盘,
    即通过 API 跑的会话无法用 -c / --resume 恢复。"""
    from minicode import session as sess_mod
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(sess_mod, "SESSIONS_DIR", sessions)

    agent = make_agent(tmp_path, FakeProvider([{"text": "ok"}]))
    agent.config.save_sessions = True
    srv = MinicodeServer(agent, host="127.0.0.1", port=0)
    serve(srv)
    try:
        code, _ = post(srv, "/api/turn", {"prompt": "hi"})
        assert code == 200
    finally:
        srv.shutdown()
    assert sessions.is_dir() and list(sessions.glob("*.json")), \
        "serve 回合未落盘会话——无法 -c / --resume 恢复"
