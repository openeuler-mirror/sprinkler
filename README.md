# Sprinkler

Sprinkler（洒水车）是一个面向 AI 计算集群的自动化巡检与运维工具框架。项目通过统一的命令行接口，为集群交付验证、日常健康检查、网络与通信测试以及故障定位提供自动化能力。

## 项目简介

AI 计算集群的部署与维护涉及设备上线、网络链路、带宽性能、通信算子、固件版本等多个层面。Sprinkler 将这些检查与测试流程整合为一套可重复执行的工具集：

- 面向操作人员：提供统一的 `sprinkler` 命令，参数风格一致，可快速完成单机或集群级检查。
- 面向运维流程：自动完成目标解析、SSH 连接、并发执行、结果判定与报告生成。
- 面向二次开发：模块化组织任务逻辑与公共组件，便于扩展新的检查项或打流场景。

## 特性

- **多形态集群支持**：覆盖 PoD、Server、PC16、大禹、银河、850E 及 QEMU 仿真平台。
- **统一的目标寻址**：支持通过超节点/机柜配置表、结构化节点描述、直接 IP 等方式选择目标节点。
- **丰富的检查能力**：内置设备上线、网络带宽、通信性能、硬件链路、固件版本等检查与测试命令。
- **自动化结果处理**：按检查维度输出 PASS/FAIL 或参考结果，并在日志目录生成 `json`/`csv`/`xlsx` 报告。
- **可组合的命令行**：参数按功能分组，支持 `argcomplete` 自动补全。

## 支持的平台

PoD、Server、PC16、大禹、银河、850E、QEMU 仿真平台。

## 架构概览

```text
                    ┌──────────────────────────────┐
                    │      CLI (run.py / args)     │
                    └──────────────┬───────────────┘
                                   │
        ┌──────────────┬───────────┼───────────┬──────────────┐
        ▼              ▼           ▼           ▼              ▼
   auto/           checker/    network/      plog/         config/
  自动化任务      巡检与升级    网络操作     日志与故障匹配   集群配置
        │              │           │           │              │
        └──────────────┴───────────┴───────────┴──────────────┘
                                   │
                     connect/（SSH / Telnet / SFTP / SMN）
                     base/、utils/（日志、进度、结果、工具）
```

| 模块 | 说明 |
| --- | --- |
| `sprinkler/auto/` | 自动化任务：带宽打流（URMA/UBOE/HIXL/SVM）、一键通信测试、运行时健康检查、PRBS 测试等 |
| `sprinkler/checker/` | 设备巡检：BIOS、SerDes、版本查询、状态查询、固件升级 |
| `sprinkler/connect/` | 连接层：目标解析与 SSH、Telnet、SFTP、SMN 等接入方式 |
| `sprinkler/plog/` | 日志收集、PLOG 分析与故障模式匹配 |
| `sprinkler/config/` | 超节点与机柜配置管理 |
| `sprinkler/base/`、`sprinkler/utils/` | 日志、进度、结果输出及公共工具 |

## 环境要求

- **控制机**：Linux，Python >= 3.10
- **Python 依赖**：由 `setup.py` 的 `install_requires` 声明，包括 `fabric`、`paramiko`、`telnetlib3`、`pexpect`、`pandas`、`openpyxl`、`prompt_toolkit`、`argcomplete`、`requests` 等
- **目标环境**：根据具体命令，需要目标节点具备 SSH 访问、NPU 驱动与 CANN 环境、Ascend 工具（`npu-smi`、`ascend-dmi`、`urma_perftest` 等）以及对应日志与硬件文件

## 安装

```bash
git clone https://gitcode.com/openeuler/sprinkler.git
cd sprinkler
pip install -e .
sprinkler -h
```

安装后提供 `sprinkler` 命令，并会在首次运行时配置 `argcomplete` 参数自动补全。

## 快速开始

```bash
# 1. 配置 Host -> NPU OS 的 SSH 免密与登录密码
sprinkler -no-pass -hwpw '<HwHiAiUser密码>' -rtpw '<root密码>'

# 2. 检查本机 NPU 设备是否正常上线
sprinkler -device-online

# 3. 执行本机 URMA 带宽检查（h2d / d2h / d2d）
sprinkler -urma-bandwidth -mode all -rank 0-7

# 4. 执行集群通信测试
sprinkler -cluster-mpi -test-type alltoall_test

# 5. 收集日志，便于后续故障定位
sprinkler -collect-logs -log-type cpu_os,npu_os,plog
```

## 使用指南

### 常用命令

| 分类 | 命令 | 说明 | 本地 | 远程 | MCP |
| --- | --- | --- | --- | --- | --- |
| 集群配置与连接 | `-no-pass` | 配置 Host → NPU OS SSH 免密 | ✅ | ✅ | ✅ |
| | `-cluster-nopass` | 配置控制机与目标 CPU OS 节点间 SSH 免密 | | ✅ | ✅ |
| | `-cluster-eth` | 汇总集群 CPU OS 默认路由网卡，生成 `HCCL_SOCKET_IFNAME` 设置建议 | ✅ | ✅ | ✅ |
| | `-npu-ip` | 展示 NPU IP | ✅ | ✅ | ✅ |
| | `-npu-bash` | 配置 NPU root 登录 | | ✅ | |
| | `-execute-npu` | 在可达 NPU OS 上批量执行命令集 | ✅ | ✅ | ✅ |
| | `-sync-time` | 通过代理获取网络时间并同步本机系统时间 | ✅ | | |
| | `-cmd` / `-file` | 批量执行命令 | ✅ | | |
| | `-ssh-check` | 检查连接连通性 | | ✅ | ✅ |
| 健康检查 | `-device-online` | 检查 NPU 上线数量与设备号连续性 | ✅ | ✅ | ✅ |
| | `-set-device` | 逐卡验证 `torch.npu.set_device` | ✅ | | |
| | `-npu-bin-check` | 检查节点内各卡 Board ID 一致性 | ✅ | ✅ | ✅ |
| | `-cpu-perf-query` | 查询 CPU 高性能调频配置 | ✅ | ✅ | ✅ |
| | `-cpu-hugepage` | 配置本机 CPU 大页内存（HugePages） | ✅ | ✅ | ✅ |
| | `--flops` / `-flops` | 调用 `ascend-dmi` 进行算力测试 | ✅ | ✅ | ✅ |
| | `-npu-check-resource` / `-check-firewall` | 检查 NPU 资源与防火墙状态 | ✅ | ✅ | ✅ |
| 带宽与通信 | `-urma-bandwidth` | 本机 URMA 带宽/时延测试 | ✅ | ✅ | ✅ |
| | `-cluster-bw` | 跨机 URMA 打流测试 | | ✅ | |
| | `-svm-bandwidth` | SVM P2P 打流（单机/多机） | ✅ | ✅ | |
| | `-hixl-bandwidth` | HIXL 通信基准测试 | ✅ | | |
| | `-cluster-mpi` | 集群 HCCL / MPI 通信测试 | | ✅ | |
| | `-pta-test` | PTA 单机测试 | ✅ | | |
| | `-pta-cluster` | PTA 集群测试 | | ✅ | |
| 硬件与链路 | `-pn-check` | SerDes PN 极性检查 | ✅ | ✅ | ✅ |
| | `-prbs` | PRBS 链路误码测试 | ✅ | | |
| | `-bios-inspect` | BIOS 高性能配置巡检 | | ✅ | |
| | `-L1-check` / `-L2-check` | L1/L2 交换机状态检查 | | ✅ | |
| | `-npu-check` / `-cpu-check` / `-sfu-check` | 1213/1260 设备运行时检查 | | ✅ | |
| 日志与排障 | `-collect-logs` | 收集 CPU OS / NPU OS / PLOG / BMC 日志 | ✅ | | |
| | `-plog` / `-error` / `-PA` | PLOG 检索与分析 | ✅ | | |
| | `-fault-match` | 按故障模式库匹配日志 | ✅ | | |
| 版本与升级 | `-version-query` / `-status-query` | 批量查询版本与设备状态 | | ✅ | |
| | `-upgrade-run` / `-upgrade-batch` | 固件升级 | | ✅ | |
| | `-power-control` | 批量控制设备电源 | | ✅ | |
| 配置管理 | `-superpod-conf` / `-sp-info` / `-modify-pwd` | 超节点配置表生成与维护 | ✅ | | |

> 本地：不传远端目标参数，在本机执行；远程：通过 `-ip` / `-node` / `-sp` / `-ca` / `-xlsx` 等指定远端目标执行；MCP：已注册为 MCP 工具。同一行内多条命令支持情况不同时分行列出。

完整参数通过 `sprinkler -h` 查看，各命令的详细说明见 [文档](#文档)。

### 目标节点选择

多数集群类命令支持以下目标选择方式：

| 参数 | 说明 |
| --- | --- |
| `-sp <0-f>` | 超节点编号 |
| `-ca <0-f>` | 机柜编号，支持范围与列表（如 `0-3`、`0,1,2`） |
| `-node <spec>` | 节点描述，如 `{s0:[c1:0-7]}` 或 `IP;user;pwd` |
| `-xlsx <path>` | 指定 `superpod_<sp>.xlsx` 配置表或其所在目录 |
| `-ip <ip,...>` | 直接指定目标 IP |
| `-rank <range>` | NPU rank 范围，默认 `0-7` |
| `-target-type <type>` | 目标类型，如 `cpu-os`、`cpu-bmc`、`npu-bmc`、`npu-1213`、`sfu-bmc` 等 |
| `-user` / `-pwd` | 目标登录凭证；`-pwd` 支持按 `-ip` 顺序逗号分隔指定 |

### 配置与输出

| 路径 | 说明 |
| --- | --- |
| `sprinkler_config/` | 默认配置目录（仓库同级目录），存放 `superpod_<sp>.xlsx`、`config.conf` 等 |
| `~/.sprinkler/config.conf` | NPU 登录密码配置（root 用户为 `/root/.sprinkler/config.conf`） |
| `sprinkler_logs/<类型>/<时间戳>/` | 运行日志与结果文件，通常包含 `run.log`、`results.json`、`results.csv`、`results.xlsx` |

## 文档

| 主题 | 文档 |
| --- | --- |
| URMA 打流（单机） | [doc/zh/bandwidth/URMA打流_单机.md](doc/zh/bandwidth/URMA打流_单机.md) |
| URMA 打流（跨机） | [doc/zh/bandwidth/URMA打流_跨机.md](doc/zh/bandwidth/URMA打流_跨机.md) |
| SVM 打流（单机） | [doc/zh/bandwidth/SVM打流_单机.md](doc/zh/bandwidth/SVM打流_单机.md) |
| SVM 打流（多机） | [doc/zh/bandwidth/SVM打流_多机.md](doc/zh/bandwidth/SVM打流_多机.md) |
| 设备上线检测 | [doc/zh/check/设备上线检测.md](doc/zh/check/设备上线检测.md) |
| NPU SetDevice 检查 | [doc/zh/check/NPU SetDevice检查.md](doc/zh/check/NPU%20SetDevice检查.md) |
| NPU 分 bin 检查 | [doc/zh/check/NPU分bin检查.md](doc/zh/check/NPU分bin检查.md) |
| CPU 高性能配置检查 | [doc/zh/check/CPU高性能配置检查.md](doc/zh/check/CPU高性能配置检查.md) |
| CPU 大页内存配置 | [doc/zh/check/CPU大页内存配置.md](doc/zh/check/CPU大页内存配置.md) |
| DMI 算力测试 | [doc/zh/check/DMI算力测试.md](doc/zh/check/DMI算力测试.md) |
| PN 极性检查 | [doc/zh/check/PN极性检查.md](doc/zh/check/PN极性检查.md) |
| PTA 算子测试（单机） | [doc/zh/check/PTA算子测试_单机.md](doc/zh/check/PTA算子测试_单机.md) |
| 交换机检查 | [doc/zh/check/交换机检查.md](doc/zh/check/交换机检查.md) |
| NPU 免密配置 | [doc/zh/general/NPU免密配置.md](doc/zh/general/NPU免密配置.md) |
| OS 间免密配置 | [doc/zh/general/OS间免密配置.md](doc/zh/general/OS间免密配置.md) |
| 日志收集 | [doc/zh/general/日志收集.md](doc/zh/general/日志收集.md) |
| 集群网卡查询 | [doc/zh/general/集群网卡查询.md](doc/zh/general/集群网卡查询.md) |
| NPU 命令集执行 | [doc/zh/general/NPU命令集执行.md](doc/zh/general/NPU命令集执行.md) |
| 系统时间同步 | [doc/zh/general/系统时间同步.md](doc/zh/general/系统时间同步.md) |
| MCP 服务 | [doc/zh/general/MCP服务配置指南.md](doc/zh/general/MCP服务配置指南.md) |

## MCP 服务

sprinkler 提供 MCP stdio 服务，可将已迁移到统一执行链路的功能暴露为 MCP 工具。
接入 DSH / Claude / Codeagent 的配置步骤见 [MCP 服务配置指南](doc/zh/general/MCP服务配置指南.md)。

## 项目结构

```text
sprinkler/
├── arguments.py        # 命令行参数定义与分组
├── run.py              # 程序入口
├── auto/               # 自动化任务
│   ├── bandwidth/      # URMA / UBOE / HIXL / SVM 打流与拓扑规划
│   ├── health/         # 运行时健康检查
│   ├── oneclick/       # 集群 HCCL / PTA / mpirun 一键测试
│   ├── podm/           # PodManager 检查
│   ├── prbs/           # PRBS 链路误码测试
│   └── runtime/        # 设备与交换机运行时检查
├── base/               # 日志、进度、结果等公共基础组件
├── checker/            # BIOS、SerDes、版本、升级、状态检查
├── connect/            # SSH / Telnet / SFTP / SMN 连接层
├── config/             # 超节点与机柜配置管理
├── network/            # 网络操作
├── plog/               # 日志采集、解析与故障匹配
├── utils/              # 公共工具
└── test/               # 测试用例
doc/zh/                 # 中文使用文档
```

## 开发指南

### 本地开发

以可编辑模式安装后，修改源码可直接通过 `sprinkler` 命令生效：

```bash
pip install -e .
sprinkler -h
```

### 运行测试

单元测试位于 `sprinkler/test/`，可安装 `pytest` 后运行，例如：

```bash
pip install pytest
python -m pytest sprinkler/test/test_svm_bandwidth.py -q
```

`test_allreduce.py`、`test_all2all.py`、`test_gpt.py` 等通信与算力测试脚本已集成到 `sprinkler -pta-test`（单机）和 `sprinkler -pta-cluster`（多机）命令中。

## 贡献指南

欢迎通过 Issue 和 Pull Request 参与项目改进：

1. 提交 Issue 反馈问题或提出需求，请附上运行环境、执行的命令以及相关日志。
2. Fork 仓库并基于 `master` 创建特性分支进行开发。
3. 保持提交信息清晰规范，建议使用中文 conventional commit 风格，例如 `feat(bandwidth): 支持 xxx`。
4. 新增或修改功能时，请同步更新 `doc/zh/` 下的对应文档与测试用例。
5. 提交 Pull Request 并说明变更内容、影响范围及验证方式。
