# Sprinkler

Sprinkler（洒水车）是一个面向 AI 计算集群的自动化巡检与运维工具框架，支持 PoD、Server、PC16、大禹、银河、850E、QEMU 仿真平台。项目通过统一的命令行接口，为集群交付验证、日常健康检查、网络与通信测试以及故障定位提供自动化能力。

## 安装

```bash
git clone https://gitcode.com/openeuler/sprinkler.git
cd sprinkler
pip install -e .
```

安装后提供 sprinkler 命令，并会在首次运行时配置 argcomplete 参数自动补全。

## 快速开始

```bash
# 1. 检查本机 NPU 设备是否正常上线
sprinkler -device-online

# 2. 配置 Host -> NPU OS 的 SSH 免密
sprinkler -no-pass

# 3. 执行 ping 预检
sprinkler -ping-check -mode all -rank 0-7

# 4. 执行本机 URMA 带宽检查（h2d / d2h / d2d）
sprinkler -urma-bandwidth -mode all -rank 0-7
```

## 使用指南

### 常用命令

| 特性 | 命令 | 本地 | [远程](doc/zh/general/远程目标选择指南.md) | [MCP](doc/zh/mcp/MCP服务使用示例.md) |
| --- | --- | --- | --- | --- |
| [NPU 免密配置](doc/zh/general/NPU免密配置.md) | -no-pass | ✅ | ✅ | ✅ |
| [OS 间免密配置](doc/zh/general/OS间免密配置.md) | -cluster-nopass | — | ✅ | ✅ |
| [集群网卡查询](doc/zh/general/集群网卡查询.md) | -cluster-eth | ✅ | ✅ | ✅ |
| [NPU 命令集执行](doc/zh/general/NPU命令集执行.md) | -execute-npu | ✅ | ✅ | ✅ |
| [系统时间同步](doc/zh/general/系统时间同步.md) | -sync-time | ✅ | — | — |
| [设备上线检测](doc/zh/check/设备上线检测.md) | -device-online | ✅ | ✅ | ✅ |
| [NPU SetDevice 检查](doc/zh/check/NPU%20SetDevice检查.md) | -set-device | ✅ | — | — |
| [NPU 分 bin 检查](doc/zh/check/NPU分bin检查.md) | -npu-bin-check | ✅ | ✅ | ✅ |
| [CPU 高性能配置检查](doc/zh/check/CPU高性能配置检查.md) | -cpu-perf-query | ✅ | ✅ | ✅ |
| [CPU 大页内存配置](doc/zh/check/CPU大页内存配置.md) | -cpu-hugepage | ✅ | ✅ | ✅ |
| [DMI 算力测试](doc/zh/check/DMI算力测试.md) | -flops | ✅ | ✅ | ✅ |
| [HCCL rootinfo 生成与校验](doc/zh/bandwidth/HCCL%20rootinfo%20生成与校验.md) | -rootinfo-generate / -rootinfo-check | ✅ | — | — |
| [URMA 打流（单机）](doc/zh/bandwidth/URMA打流_单机.md) | -urma-bandwidth | ✅ | ✅ | ✅ |
| [URMA 打流（跨机）](doc/zh/bandwidth/URMA打流_跨机.md) | -cluster-bw | — | ✅ | — |
| [URMA 打流（UBOE）](doc/zh/bandwidth/URMA打流_UBOE.md) | -urma-bandwidth -mode uboe | ✅ | ✅ | ✅ |
| [URMA 打流（单端口）](doc/zh/bandwidth/URMA打流_单端口.md) | -urma-bandwidth -machine-type a5_server | ✅ | ✅ | ✅ |
| [Ping 预检](doc/zh/bandwidth/Ping预检.md) | -ping-check | ✅ | ✅ | ✅ |
| [SVM 打流（单机）](doc/zh/bandwidth/SVM打流_单机.md) | -svm-bandwidth | ✅ | — | — |
| [SVM 打流（多机）](doc/zh/bandwidth/SVM打流_多机.md) | -svm-bandwidth | — | ✅ | — |
| [PTA 算子测试（单机）](doc/zh/check/PTA算子测试_单机.md) | -pta-test | ✅ | ✅ | ✅ |
| [PN 极性检查](doc/zh/check/PN极性检查.md) | -pn-check | ✅ | ✅ | ✅ |
| [BIOS 高性能配置检查](doc/zh/check/BIOS高性能配置检查.md) | -bios-inspect | — | ✅ | — |
| [交换机检查](doc/zh/check/交换机检查.md) | -L1-check / -L2-check | — | ✅ | — |
| [日志收集](doc/zh/general/日志收集.md) | -collect-logs | ✅ | — | — |

### 配置与日志

| 路径 | 说明 |
| --- | --- |
| ~/.sprinkler/（root 用户为 /root/.sprinkler/） | 默认配置目录，存放 superpod_&lt;sp&gt;.xlsx、config.conf（NPU 登录密码、工具路径、代理等配置）、plog_fault_library.csv 等 |
| sprinkler_logs/&lt;类型&gt;/&lt;时间戳&gt;/ | 运行日志与结果文件，通常包含 run.log、results.json、results.csv、results.xlsx |

## MCP 服务

sprinkler 提供 MCP stdio 服务，可将已迁移到统一执行链路的功能暴露为 MCP 工具。

接入 DSH / Claude / Codeagent 的配置步骤见 [MCP 服务配置指南](doc/zh/general/MCP服务配置指南.md)。

使用指南可参考[MCP 服务使用示例](doc/zh/mcp/MCP服务使用示例.md)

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

以可编辑模式安装后，修改源码可直接通过 sprinkler 命令生效：

```bash
pip install -e .
sprinkler -h
```

### 运行测试

单元测试位于 sprinkler/test/，可安装 pytest 后运行，例如：

```bash
pip install pytest
python -m pytest sprinkler/test/test_svm_bandwidth.py -q
```

## 贡献指南

欢迎通过 Issue 和 Pull Request 参与项目改进：

1. 提交 Issue 反馈问题或提出需求，请附上运行环境、执行的命令以及相关日志。
2. Fork 仓库并基于 master 创建特性分支进行开发。
3. 保持提交信息清晰规范，建议使用中文 conventional commit 风格，例如 feat(bandwidth): 支持 xxx。
4. 新增或修改功能时，请同步更新 doc/zh/ 下的对应文档与测试用例。
5. 提交 Pull Request 并说明变更内容、影响范围及验证方式。

> 新增命令或扩展功能时，请参考 [Sprinkler 新功能开发指南](.agents/skills/sprinkler-feature-dev/SKILL.md)，根据执行目标和交互要求确定本地、远程和 MCP 的支持范围，并验证各入口的行为。
>
> 新增或修改功能时，请同时参考 [Sprinkler 使用文档开发指南](.agents/skills/sprinkler-doc-guide/SKILL.md)，编写或更新对应的使用文档。
