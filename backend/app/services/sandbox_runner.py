"""沙箱内的执行器：在子进程里装审计钩子，然后执行用户代码。

为什么不能只靠 AST 黑名单
------------------------
改造前 `codeexec.py` 用正则 + AST 拦 `subprocess/socket/open`，实测五行代码即可
读出宿主文件：

    import os
    fd = os.open("C:/Windows/win.ini", os.O_RDONLY)
    print(os.read(fd, 60))

`open()` 被拦了，但 `os.open()`、`Path.read_text()`、`io.open()` 都是合法调用；
黑名单永远补不完（`os.openat`、`numpy.ctypeslib`、`pandas.read_pickle`……）。
而且这条链对**游客**开放，等于任何人免注册即可读 `.env` 和别人的 PDF。

现在改成两层：
1. **模块白名单**（`codeexec.ALLOWED_MODULES`）：只允许科学计算栈，`os`/`io`/
   `pathlib`/`sys` 根本进不来；
2. **运行时审计钩子**（本文件）：即使绕过了第一层拿到 `os`，每次 `open` /
   `listdir` / `socket.connect` / `subprocess.Popen` 都会被解释器回调拦下。
   钩子装在 `sys.addaudithook`，**无法从 Python 内部卸载**，只能杀进程。

路径策略
--------
- 写：只允许工作目录（matplotlib 存 PNG 需要）；
- 读：工作目录 + Python 安装目录 + site-packages + 字体目录。
  字体是必须放开的——matplotlib 渲染中文要扫 `C:/Windows/Fonts`，
  而那个目录里没有密钥；`C:/Windows/win.ini`、项目 `.env`、`data/users/*`
  都不在允许范围内。
- 所有路径先 `realpath` 再比对前缀，`..` 与符号链接都会被解析掉。
"""
from __future__ import annotations

import os
import sys
import traceback

# 允许「读」的额外根目录（Python 自身与字体）。工作目录由调用方传入。
_READ_EXTRA: list[str] = []


def _collect_read_roots(workdir: str) -> list[str]:
    roots = [workdir]
    for key in ("prefix", "base_prefix", "exec_prefix"):
        p = getattr(sys, key, "")
        if p:
            roots.append(p)
    for p in sys.path:
        if p and ("site-packages" in p or "dist-packages" in p):
            roots.append(p)
    try:                                  # matplotlib 的数据文件（样式、字体表）
        import matplotlib
        roots.append(os.path.dirname(matplotlib.__file__))
    except Exception:                     # noqa: BLE001 - 没装也不该影响执行
        pass
    if os.name == "nt":
        roots.append(os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"),
                                  "Fonts"))
    else:
        roots += ["/usr/share/fonts", "/usr/local/share/fonts", "/etc/fonts"]
    out = []
    for r in roots:
        try:
            out.append(os.path.realpath(r))
        except OSError:
            continue
    return out


def _under(path: str, roots: list[str]) -> bool:
    for root in roots:
        if path == root:
            return True
        if path.startswith(root.rstrip(os.sep) + os.sep):
            return True
    return False


def _real(path) -> str | None:
    """把 open 的第一个参数解析成绝对路径；文件描述符返回 None。"""
    if isinstance(path, int):
        return None
    try:
        p = os.fspath(path)
    except TypeError:
        return None
    if isinstance(p, bytes):
        p = p.decode("utf-8", "replace")
    try:
        return os.path.realpath(p)
    except (OSError, ValueError):
        return None


def _is_write(mode, flags) -> bool:
    if isinstance(mode, str):
        return any(c in mode for c in "wax+")
    if isinstance(flags, int):
        return bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND
                             | os.O_TRUNC))
    return False


# 科学计算栈真正需要的系统 DLL（Windows）。按名字放行，不按路径。
_SYSTEM_DLLS = {
    "kernel32", "user32", "gdi32", "advapi32", "msvcrt", "ucrtbase", "ntdll",
    "ws2_32", "shell32", "ole32", "oleaut32", "comdlg32", "comctl32", "version",
    "psapi", "shlwapi", "imm32", "winmm", "rpcrt4", "secur32", "crypt32",
    "bcrypt", "mpr", "winspool", "gdiplus", "dwmapi", "opengl32", "glu32",
}


def _dll_allowed(target) -> bool:
    """DLL 放行规则：裸名命中系统 DLL 白名单，或路径落在 Python 安装目录内。

    `target` 可能是字符串，也可能是 ctypes 的 CDLL/WinDLL 对象（审计事件的
    实际入参），后者取 `._name`。
    """
    if target is None:
        return False
    if not isinstance(target, (str, bytes, os.PathLike)):
        target = getattr(target, "_name", "") or getattr(target, "name", "")
    target = str(target)
    if not target:
        return False
    name = os.path.basename(target).lower()
    if name.endswith(".dll"):
        name = name[:-4]
    if os.sep not in target and "/" not in target:
        return name in _SYSTEM_DLLS
    real = _real(target)
    if not real:
        return False
    for key in ("prefix", "base_prefix"):
        root = getattr(sys, key, "")
        if root and _under(real, [os.path.realpath(root)]):
            return True
    return any("site-packages" in p or "dist-packages" in p
               for p in sys.path if p and _under(real, [os.path.realpath(p)]))


def install_hook(workdir: str) -> None:
    """装审计钩子。调用后无法卸载，因此必须在读完用户源码之后调用。"""
    write_root = os.path.realpath(workdir)
    read_roots = _collect_read_roots(workdir)
    write_roots = [write_root]

    def hook(event: str, args) -> None:
        if event == "open":
            path = _real(args[0]) if args else None
            if path is None:
                return
            mode = args[1] if len(args) > 1 else "r"
            flags = args[2] if len(args) > 2 else 0
            if _is_write(mode, flags):
                if not _under(path, write_roots):
                    raise PermissionError(f"沙箱禁止写入工作目录之外：{path}")
            elif not _under(path, read_roots):
                raise PermissionError(f"沙箱禁止读取：{path}")
            return

        # 目录遍历同样会泄漏「有哪些用户、有哪些文件」
        if event in ("os.listdir", "os.scandir"):
            path = _real(args[0]) if args and args[0] is not None else None
            if path and not _under(path, read_roots):
                raise PermissionError(f"沙箱禁止列目录：{path}")
            return

        # 进程 / 网络 / 动态库：一律禁止。即使模块白名单被绕过，这里仍然拦住。
        if event in ("os.system", "os.exec", "os.posix_spawn", "os.spawn",
                     "os.fork", "os.forkpty", "subprocess.Popen",
                     "os.startfile", "pty.spawn"):
            raise PermissionError(f"沙箱禁止创建进程：{event}")
        if event.startswith("socket."):
            raise PermissionError(f"沙箱禁止网络：{event}")
        if event == "ctypes.dlopen":
            # 不能一刀切：numpy 在 Windows 上 import 阶段就要 WinDLL("kernel32")，
            # matplotlib 还要加载自带的 freetype DLL。策略是「只放行系统 DLL 名
            # 与 Python 安装目录内的 DLL」，路径形态的一律拒绝——把恶意 DLL 放进
            # 工作目录再 ctypes.WinDLL("evil.dll") 是最典型的绕法。
            #
            # 注意事件参数是**已加载的 CDLL 对象**而不是字符串：
            # `<WinDLL 'kernel32', handle ...>`，所以要从 ._name 取库名。
            if not _dll_allowed(args[0] if args else None):
                raise PermissionError(f"沙箱禁止加载动态库：{args[0]!r}")
        if event in ("os.remove", "os.unlink", "os.rmdir", "os.rename",
                     "os.replace", "os.mkdir", "os.chmod", "os.chown"):
            path = _real(args[0]) if args else None
            if path and not _under(path, write_roots):
                raise PermissionError(f"沙箱禁止修改工作目录之外：{path}")

    sys.addaudithook(hook)


def main() -> int:
    script = sys.argv[1]
    workdir = sys.argv[2]
    with open(script, "r", encoding="utf-8") as fh:   # 读源码必须在装钩子之前
        source = fh.read()
    code = compile(source, script, "exec")

    install_hook(workdir)
    os.chdir(workdir)
    # 用户脚本目录进 sys.path，允许 `import mymodule` 这类同目录导入
    sys.path.insert(0, workdir)
    glb = {"__name__": "__main__", "__file__": script, "__builtins__": __builtins__}
    try:
        exec(code, glb)                                # noqa: S102 - 这就是沙箱本体
    except SystemExit as exc:
        return int(exc.code or 0)
    except PermissionError as exc:
        print(f"PermissionError: {exc}", file=sys.stderr)
        return 3
    except BaseException:                              # noqa: BLE001
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
