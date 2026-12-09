"""环境检查公共数据结构"""

from dataclasses import dataclass


@dataclass
class CheckResult:
    """单节点单项检查结果"""
    name: str
    status: bool
    message: str
