"""受限 Python 代码执行沙箱（供 Agent 做数据处理与图表生成）。

隔离手段（纵深四层，任何一层单独失效都还有下一层）：
1. **模块白名单**：只允许科学计算栈（numpy/pandas/matplotlib/scipy 等），
   `os`/`io`/`pathlib`/`sys`/`subprocess`/`socket` 进不来。改造前是黑名单，
   实测 `os.open("C:/Windows/win.ini")` 五行就能读宿主文件——黑名单补不完。
2. **运行时审计钩子**（`sandbox_runner.py`）：即使绕过第 1 层拿到 `os`，
   每次 open/listdir/socket/subprocess 都会被 `sys.addaudithook` 拦下，
   写只允许工作目录、读只允许工作目录 + Python + 字体目录。
3. 独立临时工作目录 + 20 秒超时 kill 进程树 + 环境变量白名单（不透传密钥）
   + `-I` 隔离模式。
4. Linux 下 rlimit 限制 CPU 秒数与地址空间（Windows 靠超时兜底）；
   stdout / stderr 截断，避免撑爆上下文。

图片产物落在按用户分家的 `data/users/{uid}/artifacts/`，通过
`/api/code/artifact/{name}` 访问。阶段 B 前这里是全局 `data/code_artifacts`，
产物名带随机 token 猜不到，但「猜不到」不是隔离——知道名字就能读别人的图，
和 4.9 第 8 条图片接口是同一类问题，因此一并按用户分目录。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from ..settings import user_subdir
TIMEOUT = 20
MAX_OUT = 4000
# 资源上限（仅 POSIX 生效）：CPU 秒数、地址空间。
# 注意 numpy/pandas/matplotlib 的虚拟地址占用轻松超过 1GB，AS 上限过低会在
# import 阶段直接 MemoryError；3GB 既能正常使用科学计算栈，又能拦住内存炸弹
RLIMIT_CPU = 30
RLIMIT_AS_BYTES = 3 << 30  # 3 GB 虚拟地址空间

# 允许导入的模块（白名单）。只放「算数与画图」需要的东西：
# 数据处理、统计、线性代数、绘图、时间处理。文件、网络、进程、动态导入
# 一律不在名单里——这些正是改造前被绕过的入口。
ALLOWED_MODULES = {
    # 标准库：纯计算
    "math", "cmath", "statistics", "random", "decimal", "fractions", "numbers",
    "itertools", "functools", "operator", "collections", "heapq", "bisect",
    "array", "copy", "string", "textwrap", "re", "json", "csv", "datetime",
    "time", "calendar", "unicodedata", "typing", "dataclasses", "enum",
    "abc", "contextlib", "warnings", "pprint", "difflib", "hashlib", "base64",
    "__future__",
    # 科学计算栈
    "numpy", "pandas", "matplotlib", "scipy", "sympy", "seaborn",
}
# 曾经的模块黑名单保留在注释里，作为「为什么改白名单」的记录：
# BLOCKED_MODULES = {subprocess, socket, ctypes, multiprocessing, requests,
#                    urllib, httpx, ftplib, smtplib, importlib, runpy, pty,
#                    signal, webbrowser, shutil}  ← 实测漏了 os / io / pathlib
# AST 层：禁止调用的内建函数（动态代码执行与命名空间自省）
BLOCKED_CALLS = {"eval", "exec", "compile", "__import__", "globals", "locals",
                 "vars", "dir", "breakpoint", "input", "memoryview"}
# 注：`open` 不在这里。open 本身不是越权，越权的是「打开工作目录之外的文件」，
# 由 sandbox_runner 的审计钩子按 realpath 前缀判断，比一刀切禁用更有用。
BLOCKED_ATTR_CALLS = {"system", "popen", "remove", "unlink", "rmtree", "exec"}
# 只拦逃逸链相关的双下划线属性；__version__ / __name__ 等正常用法不受影响
BLOCKED_DUNDERS = {
    "__class__", "__base__", "__bases__", "__mro__", "__subclasses__",
    "__globals__", "__builtins__", "__import__", "__code__", "__closure__",
    "__dict__", "__getattribute__", "__reduce__", "__reduce_ex__",
    "__init_subclass__", "__setattr__", "__delattr__", "__func__",
}


def _static_check(code: str) -> str | None:
    """AST 静态检查，返回 None 表示通过，否则返回人类可读的拦截原因。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"语法错误：{exc.msg}"
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) \
                else [node.module or ""]
            for n in names:
                root = (n or "").split(".")[0]
                if root and root not in ALLOWED_MODULES:
                    return (f"禁止导入模块：{n}"
                            f"（沙箱只允许科学计算相关模块）")
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in BLOCKED_CALLS:
                return f"禁止调用内建函数：{f.id}()"
            if isinstance(f, ast.Attribute) and f.attr in BLOCKED_ATTR_CALLS:
                return f"禁止调用方法：.{f.attr}()"
        elif isinstance(node, ast.Attribute):
            # 拦截逃逸链关键属性：().__class__.__mro__ / f.__globals__ 等
            if node.attr in BLOCKED_DUNDERS:
                return f"禁止访问受限属性：{node.attr}"
    return None


def _preexec_limits():  # pragma: no cover - 仅在 POSIX 子进程中执行
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (RLIMIT_CPU, RLIMIT_CPU + 5))
    resource.setrlimit(resource.RLIMIT_AS, (RLIMIT_AS_BYTES, RLIMIT_AS_BYTES))

# 注意：matplotlib 只在「需要画图」时才是硬依赖。改造前 PRELUDE 无条件 import，
# 导致没装 matplotlib 的环境里连 `print(1+1)` 都跑不起来（requirements.txt
# 一直没写 matplotlib，只有 Dockerfile 装了）。现在降级为可选：装了就配好中文
# 字体，没装就跳过，纯计算代码照常执行。
PRELUDE = """# -*- coding: utf-8 -*-
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    matplotlib.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
except ImportError:
    plt = None
"""


def artifact_dir(user_id: str) -> Path:
    """当前用户的产物目录（`data/users/{uid}/artifacts`）。"""
    return user_subdir(user_id, "artifacts")


def run_code(user_id: str, code: str, timeout: int = TIMEOUT,
             datasets: dict | None = None) -> dict:
    """执行代码。datasets 会以 JSON 文件写入工作目录，
    便于 model 用 pandas.read_json('papers.json') 读取库内数据。"""
    code = (code or "").strip()
    if not code:
        return {"ok": False, "error": "代码为空"}
    # 正则那一层已经删掉：它挡的是「出现 os.system 这个词」，而真正的越界是
    # os.open / Path.read_text —— 词面上都不含被拦的子串。现在靠白名单 +
    # 运行时钩子，静态检查只负责给出「禁止导入 os」这种可读的错误。
    err = _static_check(code)
    if err:
        return {"ok": False, "error": f"出于安全考虑，{err}"}

    out_dir = artifact_dir(user_id)
    token = uuid.uuid4().hex[:10]
    workdir = Path(tempfile.mkdtemp(prefix="rcpy_"))
    script = workdir / "main.py"
    for fname, rows in (datasets or {}).items():
        try:
            (workdir / fname).write_text(
                json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        except (OSError, TypeError):
            pass
    # 若用户代码自己 import matplotlib，则不加 prelude，避免重复；否则注入绘图环境
    body = code if "matplotlib" in code else PRELUDE + code
    script.write_text(body, encoding="utf-8")

    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(workdir),
        "TMPDIR": str(workdir),
        "LANG": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "MPLBACKEND": "Agg",
    }
    # -I 会忽略 PYTHONIOENCODING，所以编码靠命令行 -X utf8 保证；
    # 下面这些变量是 Windows 解释器启动本身需要的，不是给用户代码用的。
    # Windows 上解释器启动依赖这些系统变量（缺 SYSTEMROOT 会直接初始化失败），
    # 但只透传系统级路径，绝不传递任何 API Key
    if os.name == "nt":
        for k in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATHEXT", "COMSPEC",
                  "TEMP", "TMP", "NUMBER_OF_PROCESSORS"):
            if k in os.environ:
                env[k] = os.environ[k]
        # Windows 下 Path.home() 读 USERPROFILE，指向沙箱临时目录
        env["USERPROFILE"] = str(workdir)
    # matplotlib 配置/缓存也落在沙箱目录，避免污染真实用户目录
    env["MPLCONFIGDIR"] = str(workdir / ".mpl")
    # POSIX（容器）下附加 rlimit：CPU 秒数与地址空间双上限；Windows 无 resource 模块，靠超时兜底
    preexec = None
    if os.name == "posix":
        def preexec():
            os.setsid()
            _preexec_limits()
    runner = Path(__file__).with_name("sandbox_runner.py")
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-u", "-X", "utf8", str(runner),
             str(script), str(workdir)],
            cwd=str(workdir), env=env, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=(preexec is None), preexec_fn=preexec,
        )
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        rc = proc.returncode
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(workdir, ignore_errors=True)
        return {"ok": False, "error": f"执行超时（>{timeout}s），已终止"}
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(workdir, ignore_errors=True)
        return {"ok": False, "error": f"执行失败：{exc}"}

    # 收集图片产物
    images: list[dict] = []
    for img in sorted(workdir.glob("*.png")) + sorted(workdir.glob("*.svg")):
        name = f"{token}_{img.name}"
        try:
            shutil.copy2(img, out_dir / name)
        except OSError:
            continue
        images.append({"name": img.name, "url": f"/api/code/artifact/{name}"})

    files = [p.name for p in workdir.iterdir() if p.name != "main.py"
             and p.suffix.lower() not in (".png", ".svg", ".pyc")]
    shutil.rmtree(workdir, ignore_errors=True)

    return {
        "ok": rc == 0,
        "returncode": rc,
        "stdout": stdout[:MAX_OUT],
        "stderr": stderr[-MAX_OUT:] if rc != 0 else "",
        "images": images,
        "files": files[:10],
    }


def artifact_path(user_id: str, name: str) -> Path | None:
    """校验并返回**该用户**的产物路径，防止路径穿越与跨用户读取。"""
    if not re.fullmatch(r"[0-9a-f]{10}_[\w.\-]{1,80}", name or ""):
        return None
    p = artifact_dir(user_id) / name
    return p if p.is_file() else None
