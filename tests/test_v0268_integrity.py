"""v0.26.8 —— hook 事件清单唯一来源 + 内置技能/前端资产完整性。

三组"声明与事实"钉住:

1. **HOOK_EVENTS 是唯一来源**。此前事件名清单在 cli.py(/hooks)、
   webui.py(Web /hooks)与实际 `_run_hook(...)` 调用点三处各自维护,
   新增事件时极易只改一处。现在:展示端引用常量,并有测试扫描源码,
   断言"实际触发的事件全部在常量内"——新事件漏登记即失败。

2. **内置技能可解析**。builtin_skills/ 下的 SKILL.md 若 frontmatter
   写坏,模型加载时会静默拿到空 body——这类内容错误没有任何运行时
   报错,只能靠测试。

3. **前端 DOM id 与 JS 引用一致**。index.html 删掉一个 id 而 app.js
   仍在 `$("#id")` 时,前端静默失效(不报错、不崩溃,只是某个功能
   不响应)。静态比对是唯一低成本发现方式。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- hook 事件

def test_hook_events_is_the_documented_eight():
    """README 声明 8 个事件——常量必须一致(防止误增/误删)。"""
    from minicode.agent import HOOK_EVENTS
    assert len(HOOK_EVENTS) == 8, HOOK_EVENTS
    assert len(set(HOOK_EVENTS)) == 8, "HOOK_EVENTS 有重复项"


def test_every_triggered_event_is_registered():
    """核心回归:扫描源码里所有 `_run_hook("<event>"` 调用,
    断言事件名都在 HOOK_EVENTS 内。新事件漏登记 → 本测试失败。"""
    from minicode.agent import HOOK_EVENTS
    triggered = set()
    for p in list((ROOT / "minicode").rglob("*.py")):
        text = p.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r'_run_hook\(\s*"([a-z_]+)"', text):
            triggered.add(m.group(1))
    assert triggered, "未扫描到任何 _run_hook 调用——正则失效?"
    unknown = triggered - set(HOOK_EVENTS)
    assert not unknown, \
        f"这些事件被实际触发但不在 HOOK_EVENTS 内: {sorted(unknown)}"


def test_display_sites_use_constant_not_literals():
    """展示端不得再硬编码事件名列表(否则又会分叉)。

    判定用**出现次数**而非正则匹配 `("session_start",`:后者会误命中
    真正的 `_run_hook("session_start", {...})` 调用(首版测试就踩了这个坑)。
    每个文件里事件名只应出现一次——即那次真实调用;若有人再写一份
    字面量清单,次数立刻变成 2+,本断言即失败。
    """
    for rel in ("minicode/cli.py", "minicode/webui.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        hits = text.count('"session_start"')
        assert hits == 1, (
            f"{rel} 出现 {hits} 次 \"session_start\"——应为 1 次(真实 "
            f"_run_hook 调用);多出来的意味着又硬编码了一份事件清单")
        assert "HOOK_EVENTS" in text, f"{rel} 应引用 HOOK_EVENTS 常量"


# ---------------------------------------------------------------- 内置技能

@pytest.mark.parametrize("skill_md", sorted(
    (ROOT / "minicode" / "builtin_skills").glob("*/SKILL.md")),
    ids=lambda p: p.parent.name)
def test_builtin_skill_parses(skill_md):
    """每个内置技能都能解析出非空 name 与 description。"""
    from minicode.tools.skills import _parse
    name, desc, body = _parse(skill_md)
    assert name and name != skill_md.parent.name or name, f"name 为空: {skill_md}"
    assert desc, f"description 为空: {skill_md}"
    assert len(body.strip()) >= 30, f"正文过短: {skill_md}"


def test_builtin_skills_discoverable(tmp_path):
    """内置技能出现在 catalog 中(发现路径未断)。"""
    from minicode.tools.skills import skills_catalog
    cat = skills_catalog(tmp_path)
    builtin = [n for n, (d, src) in cat.items() if src == "内置"]
    assert len(builtin) >= 4, f"内置技能发现数异常: {cat}"


def test_builtin_skill_frontmatter_names_match_dirs():
    """frontmatter name 必须与目录名一致——catalog 键 / load_skill 目录
    定位 / .hits.json 遥测键四处同源(v0.22.1 修过的同类缺陷)。"""
    from minicode.tools.skills import _parse
    for skill_md in sorted((ROOT / "minicode" / "builtin_skills").glob("*/SKILL.md")):
        name, _desc, _body = _parse(skill_md)
        assert name == skill_md.parent.name, \
            f"{skill_md}: frontmatter name={name!r} != 目录名 {skill_md.parent.name!r}"


# ---------------------------------------------------------------- 前端 DOM id

def test_frontend_dom_ids_exist_in_html():
    """app.js 里 `$("#id")` 引用的每个 id,都必须在 index.html 中存在。

    静态比对:删掉 HTML 里的一个 id 而 JS 仍在引用时,前端静默失效
    ——不报错、不崩溃,只是某个功能不响应。这是唯一低成本的发现方式。
    """
    html = (ROOT / "minicode" / "web" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "minicode" / "web" / "app.js").read_text(encoding="utf-8")

    html_ids = set(re.findall(r'\bid="([\w-]+)"', html))
    # 只取 $("#...") 形式(selectors 里还有 class 形式,不在此列)
    js_ids = set(re.findall(r'\$\("#([\w-]+)"\)', js))
    # 动态拼接的 id(keyModal 之类)排除:只校验静态引用
    missing = sorted(js_ids - html_ids)
    assert not missing, f"app.js 引用但 index.html 缺失的 id: {missing}"


def test_frontend_css_classes_referenced_by_html_exist():
    """HTML 用到的关键新类必须在 CSS 里有定义(避免无样式裸元素)。"""
    html = (ROOT / "minicode" / "web" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "minicode" / "web" / "app.css").read_text(encoding="utf-8")
    # 只校验本项目自有的、语义明确的类(避免误报 tailwind 式工具类)
    for cls in ("sess-search", "keys-body", "modal-narrow"):
        if cls in html:
            assert f".{cls}" in css, f"HTML 用到 .{cls} 但 CSS 未定义"


# ---------------------------------------------------------------- 语法健全

def test_all_js_files_are_syntactically_valid():
    """前端 JS 必须能被真正解析——用 `node --check`。

    首版我用"括号计数配对"做零依赖兜底,结果被字符串里的括号与中文
    全角标点（等）干扰,对合法文件误报失败。幼稚的计数法不可用:
    要么真解析,要么明确跳过。CI 里装了 Node,本地没有则跳过。
    """
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("未安装 node,无法做 JS 语法校验(CI 覆盖)")
    for rel in ("minicode/web/app.js",):
        p = ROOT / rel
        r = subprocess.run([node, "--check", str(p)],
                           capture_output=True, text=True)
        assert r.returncode == 0, f"{rel} 语法错误:\n{r.stderr[:500]}"


def test_no_debugger_statements():
    """残留 debugger 会让浏览器在此处断住——切发布版前必须清掉。"""
    js = (ROOT / "minicode" / "web" / "app.js").read_text(encoding="utf-8")
    assert "debugger;" not in js, "app.js 残留 debugger 语句"
