"""固件包仓库管理 —— 纯文件系统管理。

固件包物理文件存储在 sprinkler/checker/upgrade/firmware/<component>/ 目录下，
不再有数据库登记表；组件的可用包直接按目录扫描得到。

仓库根目录由 FIRMWARE_DIR 常量定义，默认为 sprinkler/checker/upgrade/firmware/。
"""

import hashlib
from pathlib import Path


#: 支持升级的组件类型
COMPONENT_TYPES = (
    "ibmc", "bios", "cpld", "csr", "npu_firmware",
    "cc", "cfg", "telnet_crack",
)


FIRMWARE_DIR = Path(__file__).resolve().parent / "firmware"


def ensure_firmware_dirs():
    """确保固件包仓库目录结构存在（幂等）。"""
    FIRMWARE_DIR.mkdir(parents=True, exist_ok=True)
    for component in COMPONENT_TYPES:
        (FIRMWARE_DIR / component).mkdir(exist_ok=True)


def compute_md5(file_path, chunk_size: int = 65536) -> str:
    """计算文件 MD5。

    :param file_path: 文件路径（str 或 Path）
    :param chunk_size: 分块读取大小
    :return: 32 位十六进制 MD5 摘要
    """
    md5 = hashlib.md5()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            md5.update(chunk)
    return md5.hexdigest()


def _first_file(directory: Path):
    """返回目录下第一个可读的普通文件（按文件名排序，保证结果稳定）。"""
    if not directory.is_dir():
        return None
    for path in sorted(directory.iterdir()):
        if path.is_file():
            try:
                with open(path, "rb"):
                    pass
            except OSError:
                continue
            return path
    return None


def find_package(root, component: str):
    """在固件包根目录下查找指定组件的固件包文件。

    查找顺序：
    1. ``<root>/<component>/`` 下的第一个可读文件；
    2. ``<root>/`` 根目录下文件名包含组件名（不区分大小写）的第一个可读文件。

    :param root: 固件包根目录（str 或 Path）
    :param component: 组件类型
    :return: 固件包路径字符串；未找到返回 ``None``
    """
    if not component:
        return None
    base = Path(root).expanduser()
    if not base.is_dir():
        return None

    hit = _first_file(base / component)
    if hit is not None:
        return str(hit)

    marker = component.lower()
    if base.is_dir():
        for path in sorted(base.iterdir()):
            if path.is_file() and marker in path.name.lower():
                return str(path)
    return None


def resolve_packages(root, components) -> dict:
    """解析 ``{component: firmware_path}`` 映射。

    未找到对应组件的包时跳过该组件（保持原有行为）。

    :param root: 固件包根目录
    :param components: 组件类型列表
    :return: {component: 固件包路径}
    """
    packages = {}
    for component in components:
        path = find_package(root, component)
        if path:
            packages[component] = path
    return packages
