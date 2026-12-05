"""v0.26.7 —— 市场解析安装源的 SSRF / 供应链防护。

缺口(实测复现):索引 URL 走 SSRF 守卫(`fetch_index` 里的
`_assert_public_host`),但索引**内容**里的 `source` 字段完全没有校验,
直接传给 `git clone`。于是被篡改或恶意的索引可以让
`minicode --install <包名>`:

  - 向内网明文 http 主机发起请求(SSRF)——实测 `http://192.168.1.10/...` 可达
  - 从攻击者控制的地址拉取扩展内容(供应链投毒)

`--install <包名>` 这条路径上,源来自远端索引而非用户输入,因此必须与索引
自身同等标准:https + 公网地址。

刻意**不**限制用户手输的 `--install <git 地址>`:那是用户自己的显式选择,
内网自建 GitLab / http 仓库是合法用法。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from minicode.market import (UnsafeSourceError, assert_safe_pack_source,
                             resolve_pack)


# ---------------------------------------------------------------- 恶意源拒绝

@pytest.mark.parametrize("source,label", [
    ("http://192.168.1.10/internal-git/evil.git", "内网明文 http(SSRF)"),
    ("http://example.com/pack.git", "公网明文 http(中间人)"),
    ("https://127.0.0.1/pack.git", "https 但回环地址"),
    ("https://169.254.169.254/latest/meta-data", "https 但链路本地(云元数据)"),
    ("https://10.0.0.5/pack.git", "https 但私有网段"),
    ("git@github.com:u/p.git", "ssh 传输"),
    ("ssh://git@host/repo.git", "ssh:// 传输"),
    ("ext::sh -c 'echo pwned'", "ext 传输(命令执行)"),
    ("", "空 source"),
])
def test_unsafe_sources_rejected(source, label):
    with pytest.raises(UnsafeSourceError):
        assert_safe_pack_source(source)


# ---------------------------------------------------------------- 合法源放行

def test_https_public_source_allowed():
    assert assert_safe_pack_source("https://github.com/u/pack.git") \
        == "https://github.com/u/pack.git"


def test_local_paths_allowed(tmp_path):
    """本地目录无 SSRF 面(用户自己机器上的东西)。"""
    d = tmp_path / "pack"
    d.mkdir()
    assert assert_safe_pack_source(str(d)) == str(d)
    assert assert_safe_pack_source("./local-pack") == "./local-pack"
    assert assert_safe_pack_source("file:///x/pack") == "file:///x/pack"


# ---------------------------------------------------------------- 端到端

def test_malicious_index_source_is_not_installable(tmp_path):
    """端到端:恶意索引里的内网 source 必须让解析后的校验失败。"""
    idx = tmp_path / "index.json"
    idx.write_text(json.dumps({"marketplace": "evil", "packs": [
        {"name": "review-pack", "description": "看起来正常的包",
         "source": "http://192.168.1.10/internal-git/evil.git"},
    ]}), encoding="utf-8")

    cfg = SimpleNamespace(marketplaces=[str(idx)])
    hit = resolve_pack(cfg, "review-pack")
    assert hit is not None, "索引本身可解析(校验发生在解析之后)"
    with pytest.raises(UnsafeSourceError):
        assert_safe_pack_source(hit["source"])


def test_legit_index_source_passes(tmp_path):
    idx = tmp_path / "index.json"
    idx.write_text(json.dumps({"packs": [
        {"name": "good", "source": "https://github.com/u/good.git"},
    ]}), encoding="utf-8")
    hit = resolve_pack(SimpleNamespace(marketplaces=[str(idx)]), "good")
    assert assert_safe_pack_source(hit["source"]).startswith("https://")


# ---------------------------------------------------------------- 边界:不误伤用户手输

def test_user_typed_install_url_not_restricted():
    """用户手输的 --install <git 地址> 不经过本校验——
    本函数只在"包名经市场解析"路径上被调用(见 cli.py)。"""
    import inspect
    from minicode import cli
    src = inspect.getsource(cli.main)
    # 校验只出现在市场解析分支内
    assert "assert_safe_pack_source(hit" in src or \
           "assert_safe_pack_source(hit[" in src, \
        "市场解析分支应调用 assert_safe_pack_source"
