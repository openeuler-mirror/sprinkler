"""SVM P2P 打流编排。

- local.py       单机（框内）打流：分组调度与执行
- os_mesh.py     多机打流：传入的 OS 两两分组，源 OS server + 目的 OS client
- multi.py       多机公共原语：本地地址、免密、远程检查、卡对分组、日志拆分
- commands.py    单机/多机 shell 命令构造（统一路径引用）
- schedule.py    轮转分组与互斥卡对打包
- binary.py      测试二进制路径解析与执行权限
- output.py      输出解析、流式展示与失败卡对日志
- runner.py      CLI 入口与单机/多机分发

使用说明见 doc/zh/bandwidth/ 下的 SVM打流_单机.md（单机）和
SVM打流_多机.md（多机）。
"""

from sprinkler.auto.bandwidth.svm.runner import svm_bandwidth

__all__ = ["svm_bandwidth"]
