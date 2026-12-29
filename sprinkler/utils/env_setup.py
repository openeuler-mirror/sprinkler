"""公共 shell 环境准备：CANN set_env.sh 路径解析、conda 环境激活与脚本片段。"""

import os
import shlex
import sys
from typing import Optional

DEFAULT_CANN_PATH = "/usr/local/Ascend/cann/set_env.sh"


def resolve_cann_path(raw_path: str = "", *, default_path: str = DEFAULT_CANN_PATH,
                      fallback=None) -> str:
    """解析 CANN set_env.sh 路径。

    显式指定且存在时返回展开后的路径；显式指定非默认路径但不存在时抛出 ValueError；
    未指定或默认路径不存在时尝试 fallback（路径字符串或返回路径的无参函数），
    仍不存在则返回空字符串。
    """
    raw = str(raw_path or "").strip()
    if raw:
        path = os.path.expanduser(raw)
        if os.path.isfile(path):
            return path
        if path != os.path.expanduser(default_path):
            raise ValueError(f"CANN set_env 文件不存在: {path}")
    if callable(fallback):
        fallback = fallback()
    if fallback:
        fallback = os.path.expanduser(str(fallback))
        if os.path.isfile(fallback):
            return fallback
    return ""


def conda_activate_lines(conda_env: str) -> list[str]:
    """激活 conda 环境（环境名或路径）并设置 python_exe 的 shell 片段。"""
    return [
        f"CONDA_ENV={shlex.quote(conda_env)}",
        'case "$CONDA_ENV" in "~/"*) CONDA_ENV="$HOME/${CONDA_ENV#\\~/}";; esac',
        'if command -v conda >/dev/null 2>&1; then',
        '  eval "$(conda shell.bash hook)" >/dev/null 2>&1 || true',
        'else',
        '  for f in "$HOME/miniconda3/etc/profile.d/conda.sh" "$HOME/anaconda3/etc/profile.d/conda.sh" '
        '"/home/pckg/miniconda3/etc/profile.d/conda.sh" "/opt/conda/etc/profile.d/conda.sh"; do',
        '    if [ -f "$f" ]; then . "$f"; break; fi',
        '  done',
        'fi',
        'if command -v conda >/dev/null 2>&1 && conda activate "$CONDA_ENV" >/dev/null 2>&1; then',
        '  python_exe=python',
        'elif [ -d "$CONDA_ENV" ] && [ -x "$CONDA_ENV/bin/python" ]; then',
        '  export CONDA_PREFIX="$CONDA_ENV"',
        '  export PATH="$CONDA_ENV/bin:$PATH"',
        '  python_exe="$CONDA_ENV/bin/python"',
        'else',
        '  echo "ERROR: conda 环境不存在或激活失败: $CONDA_ENV" >&2; exit 2',
        'fi',
    ]


def env_setup_lines(conda_env: str = "", cann_path: str = "",
                    python_exe: Optional[str] = None) -> list[str]:
    lines = ["set -e"]
    if conda_env:
        lines += conda_activate_lines(conda_env)
    else:
        lines.append(f"python_exe={shlex.quote(python_exe or sys.executable)}")
    if cann_path:
        # set_env.sh 内非关键命令可能返回非零，不能让 set -e 提前中断
        lines += ["set +e", f". {shlex.quote(cann_path)} >/dev/null 2>&1 || true", "set -e"]
    return lines


def build_env_script(conda_env: str = "", cann_path: str = "",
                     python_exe: Optional[str] = None, body=()) -> str:
    lines = env_setup_lines(conda_env, cann_path, python_exe)
    lines.extend(body)
    return "\n".join(lines) + "\n"
