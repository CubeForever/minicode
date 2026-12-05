"""一致性检查：文档声明 vs 代码事实。

每次推送（CI）与每次版本更新后都必须运行，任何一项漂移即退出码 1：

    python scripts/check_consistency.py

核对项：
  1. 版本号四处一致（__init__ / pyproject / CHANGELOG 最新条目 / README 当前状态）
  2. CHANGELOG 版本头无重复、按时间倒序
  3. 测试数：pytest 收集数 == README 两处声明
  4. 内置工具数：build_registry 实数 == README / CONTRIBUTING 声明
  5. 终端斜杠命令：_command 分发器实集 ∪ BUILTIN == README 清单；且 /help 有条目
  6. Web 斜杠命令：webui 分发器实数 == README「N 条」；app.js COMMANDS 与分发器一致
  7. README 架构图覆盖 minicode/ 全部顶层模块
  8. CONTRIBUTING 行数声明与实际相差 ≤ 300 行
  9. .gitignore 覆盖 dist/ build/ egg-info/ .minicode.json
"""
from __future__ import annotations

import ast
import io
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAILURES: list = []


def check(name: str, ok: bool, detail: str = ""):
    mark = "✓" if ok else "✗"
    print(f"  [{mark}] {name}" + (f" —— {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def read(path: str) -> str:
    return io.open(ROOT / path, encoding="utf-8").read()


# ---------- 1/2. 版本号与 CHANGELOG ----------
version = re.search(r'__version__ = "([^"]+)"',
                    read("minicode/__init__.py")).group(1)
pyproject_v = re.search(r'^version = "([^"]+)"', read("pyproject.toml"), re.M).group(1)
check("版本号 __init__ == pyproject", version == pyproject_v, f"{version} vs {pyproject_v}")

changelog = read("CHANGELOG.md")
headers = re.findall(r"^## (\d+\.\d+\.\d+)", changelog, re.M)
dups = {h for h in headers if headers.count(h) > 1}
check("CHANGELOG 版本头无重复", not dups, f"重复: {sorted(dups)}")
check("CHANGELOG 最新条目 == 当前版本", headers[0] == version,
      f"{headers[0]} vs {version}")
dates = re.findall(r"^## \d+\.\d+\.\d+ \(([\d-]+)\)", changelog, re.M)
check("CHANGELOG 按时间倒序", dates == sorted(dates, reverse=True), str(dates[:4]))

readme = read("README.md")
status_line = next((ln for ln in readme.splitlines() if "当前状态" in ln), "")
check("README 当前状态含当前版本", f"v{version} ·" in status_line, status_line[:80])

# ---------- 3. 测试数 ----------
res = subprocess.run([sys.executable, "-m", "pytest", "tests", "--collect-only", "-q"],
                     capture_output=True, text=True, cwd=str(ROOT), timeout=300)
m = re.search(r"(\d+) tests collected", res.stdout)
test_count = int(m.group(1)) if m else -1
check("pytest 收集成功", test_count > 0, res.stdout[-200:] + res.stderr[-200:])
check("README 测试数（当前状态）", f"{test_count} 项自动化测试" in readme,
      f"实际 {test_count}")
check("README 测试数（测试小节）", f"# {test_count} 项" in readme, f"实际 {test_count}")

# ---------- 4. 工具数 ----------
sys.path.insert(0, str(ROOT))
from minicode.tools import build_registry              # noqa: E402
from minicode.tools.shell import ShellState            # noqa: E402
tool_count = len(build_registry(ShellState(ROOT, "bash")).tools)
m = re.search(r"(\d+) 个内置工具", readme)
check("README 工具数", m and int(m.group(1)) == tool_count, f"实际 {tool_count}")
contrib = read("CONTRIBUTING.md")
m = re.search(r"共 (\d+) 个", contrib)
check("CONTRIBUTING 工具数", m and int(m.group(1)) == tool_count, f"实际 {tool_count}")

# ---------- 5. 终端斜杠命令 ----------
cli_src = read("minicode/cli.py")
chain_txt = cli_src[cli_src.index("def _command"):cli_src.index("def _run_turn_queued")]
chain = {c.lstrip("/") for c in
         re.findall(r'name == "(/[\w-]+)"', chain_txt)}
chain |= {c.lstrip("/") for c in
          re.findall(r'name in \("(/[\w-]+)"', chain_txt)}       # /exit 等
builtin = set(re.findall(r'^\s{4}"(\w[\w-]*)": \(', cli_src, re.M))  # BUILTIN_COMMANDS
readme_slash = re.search(r"^`(/help)` .*`(/exit)`$", readme, re.M)
readme_list = {c.lstrip("/") for c in
               re.findall(r"`(/[\w-]+)`", readme_slash.group(0))} if readme_slash else set()
check("README 斜杠清单 == 终端命令实集", readme_list == chain | builtin,
      f"README 多: {sorted(readme_list - (chain | builtin))} / "
      f"README 缺: {sorted((chain | builtin) - readme_list)}")
help_txt = cli_src[cli_src.index("HELP_SECTIONS = ["):cli_src.index("def _disp_width")]
help_names = set(re.findall(r'\("/([\w-]+)', help_txt))
missing_help = (chain | builtin) - help_names - {"review"}
check("终端 /help 覆盖全部命令", not missing_help, f"缺条目: {sorted(missing_help)}")

# ---------- 6. Web 斜杠命令 ----------
webui_src = read("minicode/webui.py")
disp_txt = webui_src[webui_src.index("def _dispatch_command"):
                     webui_src.index("def _native_pick")]
web_cmds = set(re.findall(r'name == "([\w-]+)"', disp_txt))
web_cmds |= set(re.findall(r'name in \(([^)]*)\)', disp_txt) and
                {n.strip().strip('"') for tup in
                 re.findall(r'name in \(([^)]*)\)', disp_txt)
                 for n in tup.split(",")} - {"nt"})
m = re.search(r"/命令`（(\d+) 条）", readme)
check("README Web 命令数", m and int(m.group(1)) == len(web_cmds),
      f"实际 {len(web_cmds)}")
appjs = read("minicode/web/app.js")
js_cmds = set(re.findall(r'"(/[\w-]+)"',
              appjs[appjs.index("const COMMANDS = ["):appjs.index("];",
                                                          appjs.index("const COMMANDS = ["))]))
js_cmds = {c.lstrip("/") for c in js_cmds}
check("app.js COMMANDS == Web 分发器", js_cmds == web_cmds,
      f"app.js 多: {sorted(js_cmds - web_cmds)} / app.js 缺: {sorted(web_cmds - js_cmds)}")

# ---------- 7. README 架构图覆盖 ----------
tree = re.search(r"```text\n(.*?)```", readme, re.S).group(1)
missing_mods = [p.name for p in (ROOT / "minicode").glob("*.py")
                if p.name not in tree and not p.name.startswith("__")]
check("README 架构图覆盖全部顶层模块", not missing_mods, f"缺: {missing_mods}")

# ---------- 8. CONTRIBUTING 行数声明 ----------
core_lines = sum(1 for p in (ROOT / "minicode").rglob("*.py") for _ in p.open())
m = re.search(r"核心约 (\d+) 行", contrib)
check("CONTRIBUTING 行数声明（±300）",
      m and abs(int(m.group(1)) - core_lines) <= 300,
      f"实际 {core_lines}")
m = re.search(r"核心约 (\d+) 行", readme)
check("README 行数声明（±300）", m and abs(int(m.group(1)) - core_lines) <= 300,
      f"实际 {core_lines}")

# ---------- 9. .gitignore ----------
ignore = read(".gitignore")
for key in ("dist/", "build/", "egg-info/", "minicode.json"):
    check(f".gitignore 覆盖 {key}", key in ignore)

# ---------- 10. 实验报告 frontmatter 门禁（v0.25 不变量 1） ----------
# 数据有效性由 harness 独占写入；报告缺失/不可解析 frontmatter 即视同作废，
# 在 CI 层拦截——"数据可信"从流程约定变成可强制的约束。
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from report_meta import parse_frontmatter as _pf
    _VERDICTS = ("verified", "unverified", "failed", "mixed")
    bad_reports = []
    for _rel in ("eval/redteam", "eval/bluefix"):
        _d = ROOT / _rel
        if not _d.is_dir():
            continue
        for _p in sorted(_d.glob("*.md")):
            _fm = _pf(_p.read_text(encoding="utf-8", errors="replace"))
            _v = _fm.get("data_validity", "void:missing")
            if not (_v == "valid" or _v.startswith("void:")):
                bad_reports.append(f"{_rel}/{_p.name}={_v}")
            elif (_v == "valid" and _fm.get("kind", "").startswith("bluefix")
                  and _fm.get("verify_verdict") not in _VERDICTS):
                # v0.25.3:valid 的蓝队报告必须带修复质量判定——缺失即不合规
                # (链路可信 ≠ 修复达标,后者缺失会让修复率统计失真);
                # 红队报告无自验环节,不要求该字段。
                # 豁免前提:红队报告不声明自验命令。若将来红队引入自验
                # 机制,本豁免需重审(redteam-fresh 应显式写
                # verify_verdict: n/a,而非依赖字段缺失被跳过)
                bad_reports.append(f"{_rel}/{_p.name}=valid缺verify_verdict")
    check("实验报告 frontmatter 完备（valid 必带 verify_verdict）",
          not bad_reports,
          f"不合规 {len(bad_reports)} 份: {bad_reports[:3]}")
except ImportError as _e:  # report_meta 缺失也不该静默通过
    check("实验报告 frontmatter 完备（valid 必带 verify_verdict）", False,
          f"无法导入 report_meta: {_e}")

# ---------- 11. 全仓 Python 文件 ast 可解析（v0.25.1,工具层强制） ----------
# 背景:两次 shell-heredoc 转义事故把源码里的 \n 变成真实换行(字符串字面量
# 被打断)。文档约定对"顺手用 shell"的场景无效——改为门禁:任何
# minicode/ tests/ scripts/ 下的 .py 文件不可被 ast 解析即 CI 失败,
# 这一类污染在推送阶段就被拦下,而不是等到测试导入时。
_broken = []
for _d in ("minicode", "tests", "scripts"):
    for _p in sorted((ROOT / _d).rglob("*.py")):
        try:
            ast.parse(_p.read_text(encoding="utf-8"),
                       filename=str(_p.relative_to(ROOT)))
        except SyntaxError as _e:
            _broken.append(f"{_p.relative_to(ROOT)}:{_e.lineno}")
        except (OSError, UnicodeDecodeError) as _e:
            _broken.append(f"{_p.relative_to(ROOT)}:读取失败 {_e}")
check("全仓 Python 文件 ast 可解析（heredoc 转义污染拦截）", not _broken,
      f"{len(_broken)} 个文件语法损坏: {_broken[:3]}")

# ---------- 12. 被跟踪的构建产物 / 日志（v0.27） ----------
# 背景:.coverage 与 wtdebug.log 曾被 git 跟踪。产物入库不会让任何测试失败,
# 只会在无声中污染仓库——这类漂移没有"自然报错",只能靠门禁。
# 判定用 git ls-files(而非文件系统),确保检查的是"入库的"而非"存在的"。
_ARTIFACT_PATTERNS = (
    re.compile(r"(^|/)\.coverage(\.|$)"),
    re.compile(r"\.log$"),
    re.compile(r"(^|/)__pycache__/"),
    re.compile(r"\.pyc$"),
    re.compile(r"(^|/)(dist|build)/"),
    re.compile(r"\.egg-info/"),
)
try:
    _tracked = subprocess.run(["git", "ls-files"], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=60)
    if _tracked.returncode == 0:
        _junk = [f for f in _tracked.stdout.splitlines() if f.strip()
                 and any(rx.search(f.replace("\\", "/"))
                         for rx in _ARTIFACT_PATTERNS)]
        check("无构建产物 / 日志被 git 跟踪", not _junk,
              f"{len(_junk)} 个产物入库: {_junk[:5]}")
    else:
        check("无构建产物 / 日志被 git 跟踪", False,
              f"git ls-files 失败: {_tracked.stderr[:120]}")
except (OSError, subprocess.SubprocessError) as _e:
    check("无构建产物 / 日志被 git 跟踪", False, f"无法执行 git: {_e}")

# ---------- 13. 文档承诺的文件必须存在（v0.27） ----------
# 背景:CONTRIBUTING 写「安全漏洞不要开公开 issue,按 README 安全章节联系
# 维护者」,但仓库里没有 SECURITY.md、README 也没有任何私下上报渠道——
# 承诺指向一个不存在的入口,读者照做就会卡住(要么无处可报,要么被迫
# 公开漏洞)。文档承诺与仓库事实的漂移,和"测试数写错"是同一类问题。
#
# 判定不能靠 `"SECURITY" in contrib` 这种字面匹配:原文根本没出现
# SECURITY 字样,那样写会在缺陷存在时静默通过——空过的门禁比没有门禁
# 更危险(它给出"已检查"的假信号)。改为按**语义承诺**判定:
# 只要 CONTRIBUTING 要求读者走非公开渠道上报安全问题,就必须存在
# SECURITY.md 提供该渠道。
_promised = []
_contrib_text = contrib
_asks_private_report = any(k in _contrib_text for k in
                           ("安全漏洞", "漏洞不要开公开", "私下上报", "security"))
if _asks_private_report and not (ROOT / "SECURITY.md").is_file():
    _promised.append("SECURITY.md（CONTRIBUTING 要求私下上报安全问题,"
                     "但仓库未提供渠道）")
for _name in ("README.md", "LICENSE", "CONTRIBUTING.md", "CHANGELOG.md"):
    if not (ROOT / _name).is_file():
        _promised.append(_name)
check("文档承诺的文件均存在", not _promised, f"缺失: {_promised}")

# ---------- 14. 智能体工作日志不得入库（v0.26.5） ----------
# 背景:.workbuddy/memory/*.md 曾被跟踪并推送。内容是智能体的内部工作日志
# (本地绝对路径/环境版本/内部审查结论),与项目本身无关——公开仓库只应包含
# 项目相关文件。
#
# 为什么 .gitignore 不够:gitignore 只影响**未跟踪**文件。对已经入库的文件,
# 改 .gitignore 不会让它停止被跟踪——必须 git rm --cached,且此后任何
# `git add -A` 都不会重新加入。真正能防复发的是这条门禁:它在每次推送前
# 检查"是否又被跟踪了",把"记得别加"变成机器约束。
# (与第 12 项同源:产物/日志入库不会让任何测试失败,只能靠门禁。)
try:
    _tracked2 = subprocess.run(["git", "ls-files"], cwd=str(ROOT),
                               capture_output=True, text=True, timeout=60)
    if _tracked2.returncode == 0:
        _agent_logs = [f for f in _tracked2.stdout.splitlines()
                       if f.strip().replace("\\", "/").startswith(".workbuddy/")]
        check("智能体工作日志未入库（.workbuddy/）", not _agent_logs,
              f"{len(_agent_logs)} 个工作日志被跟踪: {_agent_logs[:5]}")
    else:
        check("智能体工作日志未入库（.workbuddy/）", False,
              f"git ls-files 失败: {_tracked2.stderr[:120]}")
except (OSError, subprocess.SubprocessError) as _e:
    check("智能体工作日志未入库（.workbuddy/）", False, f"无法执行 git: {_e}")

# ---------- 15. ARCHITECTURE.md 覆盖全部顶层模块（v0.26.8） ----------
# 背景:架构信息原本分散在 README 架构树与 CONTRIBUTING 项目地图,没有
# 独立设计文档(v0.21 审查 P2-6)。新增 ARCHITECTURE.md 后,同样需要门禁
# 保证它不随时间漂移——新增顶层模块而文档没提,和"测试数写错"是同类问题。
try:
    _arch = read("ARCHITECTURE.md")
    _mods = [p.name for p in (ROOT / "minicode").glob("*.py")
             if not p.name.startswith("__")]
    _missing_arch = [m for m in sorted(_mods) if m not in _arch]
    check("ARCHITECTURE.md 覆盖全部顶层模块", not _missing_arch,
          f"缺: {_missing_arch}")
except OSError as _e:
    check("ARCHITECTURE.md 覆盖全部顶层模块", False, f"无法读取: {_e}")

# ---------- 结果 ----------
print()
if FAILURES:
    print(f"一致性检查：{len(FAILURES)} 项漂移")
    sys.exit(1)
print(f"一致性检查：全部通过（版本 {version} · 测试 {test_count} · 工具 {tool_count} · "
      f"终端命令 {len(chain | builtin)} · Web 命令 {len(web_cmds)}）")
