"""在独立进程中加载缓存的生成器，保留调用者的工作目录和参数。"""

import os
import runpy
import sys
from functools import partial
from pathlib import Path


def protect_config(target, event, args):
    # 生成器使用 open(..., "w+")，必须在文件被截断前拒绝写入。
    if event != "open" or not isinstance(args[0], str) or not (args[2] & (os.O_WRONLY | os.O_RDWR)):
        return
    path = Path(args[0])
    if path.resolve() == target or (path.exists() and target.exists() and path.samefile(target)):
        sys.exit(f"生成器不能直接写入系统配置 {target}")


if __name__ == "__main__":
    sys.path.insert(0, sys.argv.pop(1))
    target = Path(sys.argv.pop(1)).resolve()
    sys.addaudithook(partial(protect_config, target))
    runpy.run_module("unofficial_ascend_tools.rankinfo.main", run_name="__main__")
