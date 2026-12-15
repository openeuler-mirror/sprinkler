"""SVM 测试二进制路径解析与执行权限处理。"""

import os

SVM_BINARY_NAME = "hlt_host_devmm_test"
_NON_BINARY_SUFFIXES = (".so", ".a", ".o", ".ko")


def _binary_dir(svm_path, remote=False):
    """Directory of the svm binary; it dlopen()s ./libdrvhltdevmm.so from cwd."""
    path = str(svm_path or "")
    if not remote:
        path = os.path.abspath(path)
    return os.path.dirname(path) or "."


def _candidate_binaries(host_dir):
    executable, plain = [], []
    for name in sorted(os.listdir(host_dir)):
        path = os.path.join(host_dir, name)
        if not os.path.isfile(path):
            continue
        if name.endswith(_NON_BINARY_SUFFIXES) or ".so." in name:
            continue
        (executable if os.access(path, os.X_OK) else plain).append(path)
    return executable or plain


def _ensure_executable(path):
    """chmod +x when needed. Returns (changed, error_text)."""
    if os.access(path, os.X_OK):
        return False, ""
    try:
        os.chmod(path, os.stat(path).st_mode | 0o111)
    except OSError as exc:
        return False, f"svm_path 不可执行且 chmod +x 失败: {exc}"
    if not os.access(path, os.X_OK):
        return False, "svm_path 不可执行且 chmod +x 未生效"
    return True, ""


def _resolve_svm_path(svm_path):
    """Resolve -svm-path to a concrete binary file.

    A file path is used as-is. A directory is treated as the test directory:
    prefer lib/host/hlt_host_devmm_test, otherwise accept the only executable
    in lib/host (or in the directory itself when it is already lib/host).
    Returns (resolved_path, error_text).
    """
    raw = str(svm_path or "").strip()
    if not raw:
        return None, "未指定 -svm-path"
    path = os.path.abspath(os.path.expanduser(raw))
    if os.path.isfile(path):
        return path, ""
    if not os.path.isdir(path):
        return None, f"svm_path 文件不存在 -> {path}"

    host_dir = os.path.join(path, "lib", "host")
    if not os.path.isdir(host_dir):
        host_dir = path
    preferred = os.path.join(host_dir, SVM_BINARY_NAME)
    if os.path.isfile(preferred):
        return preferred, ""
    try:
        candidates = _candidate_binaries(host_dir)
    except OSError as exc:
        return None, f"{host_dir} 无法读取: {exc}"
    if len(candidates) == 1:
        return candidates[0], ""
    if not candidates:
        return None, f"{host_dir} 下未找到 {SVM_BINARY_NAME} 或其他可执行文件"
    names = ", ".join(os.path.basename(item) for item in candidates[:5])
    return None, f"{host_dir} 下存在多个可执行文件（{names}），请直接指定 -svm-path"
