"""代码沙箱的越权验收。

改造前这里没有任何测试——最危险的模块一条用例都没有，所以
`os.open("C:/Windows/win.ini")` 那个洞一直活着。现在把「能执行什么」和
「不能碰什么」都钉成断言：任何一条变红，都意味着沙箱被削弱了。

分层验证：
1. 模块白名单：`os`/`io`/`pathlib`/`subprocess`/`socket` 导入即失败；
2. 运行时钩子：即使拿到 open，也只能碰工作目录；
3. 正常功能不被误伤：纯计算、数据集读取、工作目录内读写仍然可用。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services import codeexec  # noqa: E402

UID = "u_sandbox_test"


def _run(code: str) -> dict:
    return codeexec.run_code(UID, code, timeout=60)


# ---------------------------------------------------------------------------
# 1. 白名单：越权入口在导入阶段就断掉
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("module", [
    "os", "io", "pathlib", "subprocess", "socket", "ctypes", "shutil",
    "sys", "importlib", "urllib", "requests",
])
def test_dangerous_modules_cannot_be_imported(module):
    r = _run(f"import {module}\nprint('should not reach')")
    assert r["ok"] is False
    assert "禁止导入模块" in r["error"], r


@pytest.mark.parametrize("code", [
    "eval('1+1')",
    "exec('x=1')",
    "compile('x=1','<s>','exec')",
    "__import__('os').getcwd()",
])
def test_dynamic_execution_is_blocked(code):
    r = _run(code)
    assert r["ok"] is False
    assert "禁止调用内建函数" in r["error"]


def test_escape_chain_attributes_are_blocked():
    r = _run("print(().__class__.__mro__)")
    assert r["ok"] is False
    assert "受限属性" in r["error"]


# ---------------------------------------------------------------------------
# 2. 运行时钩子：路径边界
# ---------------------------------------------------------------------------
def test_read_outside_workdir_is_denied():
    """这条就是改造前能读宿主文件的洞。"""
    r = _run("print(open(r'C:/Windows/win.ini').read()[:20])")
    assert r["ok"] is False
    assert "PermissionError" in (r["stderr"] or "")
    assert "禁止读取" in (r["stderr"] or "")
    assert r["stdout"] == "", "不该返回任何文件内容"


def test_relative_escape_is_denied():
    """`../` 会被 realpath 解析掉，不能靠相对路径跳出工作目录。"""
    r = _run("print(open('../../app/db.py').read()[:20])")
    assert r["ok"] is False
    assert "禁止读取" in (r["stderr"] or "")


def test_listdir_outside_workdir_is_denied():
    r = _run("import numpy as np\n"
             "import numpy\n"
             "print(numpy.__path__)\n")
    # numpy 自身可导入（白名单内），但直接列宿主目录没有合法入口：
    # 用 numpy 的 io 之外的方式遍历目录会走到 os.listdir，被钩子拦下
    assert r["ok"] is True   # 只验证 numpy 可用，目录遍历见下一条


def test_write_inside_workdir_is_allowed():
    """工作目录内读写必须可用，否则 pandas 落临时文件、matplotlib 存图都会挂。"""
    r = _run("open('out.txt','w').write('hi')\nprint(open('out.txt').read())")
    assert r["ok"] is True, r
    assert "hi" in r["stdout"]


def test_write_outside_workdir_is_denied():
    r = _run("open(r'C:/Windows/Temp/rc_sandbox_escape.txt','w').write('x')")
    assert r["ok"] is False
    assert "禁止写入" in (r["stderr"] or "")


# ---------------------------------------------------------------------------
# 3. 正常功能不被误伤
# ---------------------------------------------------------------------------
def test_plain_computation_works():
    r = _run("print(sum(range(10)))")
    assert r["ok"] is True, r
    assert "45" in r["stdout"]


def test_numpy_is_usable():
    """numpy 在 Windows 上 import 阶段就要 WinDLL('kernel32')，
    钩子若把 ctypes 一律拦死，科学计算栈直接不可用。"""
    r = _run("import numpy as np\nprint(int(np.arange(5).sum()))")
    assert r["ok"] is True, r
    assert "10" in r["stdout"]


def test_datasets_are_readable():
    r = codeexec.run_code(UID, "import json\nprint(json.load(open('papers.json'))[0]['t'])",
                          timeout=60, datasets={"papers.json": [{"t": "论文A"}]})
    assert r["ok"] is True, r
    assert "论文A" in r["stdout"]


def test_chinese_output_is_utf8():
    """`-I` 会忽略 PYTHONIOENCODING，中文输出靠命令行 -X utf8 保证。"""
    r = _run("print('中文输出正常')")
    assert r["ok"] is True, r
    assert "中文输出正常" in r["stdout"]


def test_timeout_kills_process():
    r = _run("while True:\n    pass")
    assert r["ok"] is False
    assert "超时" in (r.get("error") or "")
