"""科研小助手后端包。

这里只做一件事：在 numpy / OpenBLAS 被任何模块导入之前，把 BLAS 的线程数钉成 1。

为什么必须在包初始化里做（而不是在 settings 或 main 里）：`os.environ` 必须在
numpy 第一次 import 之前设好，OpenBLAS 在 import 时就按当时的核数建线程池。
`app/__init__.py` 是唯一保证先于所有子模块执行的位置。

阶段 4 压测（50 并发、10% 流量上传 1–20MB PDF）暴露的问题：解析子进程
（ProcessPoolExecutor spawn）在父进程已有 12 核 × 2 worker 的线程规模下再建
OpenBLAS 线程池，直接报

    OpenBLAS error: Memory allocation still failed after 10 retries, giving up.

随后子进程被回收，`BrokenProcessPool` 让整轮 472 个上传任务全部 failed。
把 BLAS 线程钉成 1 之后，子进程不再申请线程缓冲；代价是父进程里的
`matrix @ query`（8527×384 的小矩阵乘）从多线程变单线程，实测多花约 5ms，
相对检索 40ms 的整体耗时可以忽略。
"""
import os

for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
             "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_var, "1")
