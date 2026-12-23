# 本地/远程统一执行与 MCP 接入整改方案

> 状态：统一请求/结果契约、本地/SSH 底座、CLI/MCP 适配、功能迁移与测试
> 已落地；连接模式、运行时检查、带宽功能和 URMA 语义整改见第 15 节阶段汇总。
> 尚未迁移的功能按第 13 节剩余清单继续。
> 图形化代码架构总览见 [sprinkler-code-architecture.html](./sprinkler-code-architecture.html)。

## 1. 背景与目标

当前 sprinkler 的许多功能分别实现了“本地执行”和“远端执行”两条路径，目标选择、
命令生成、并发执行和结果解析都有重复。后续还要提供 MCP 服务，CLI 和 MCP 会
成为两个输入层；如果继续按功能拆分入口，重复代码和结果格式会进一步增加。

本次整改的目标：

1. 同一功能用同一套业务逻辑，既能在本机执行，也能在多个远端 IP 上执行。
2. CLI 和 MCP 只在输入解析、结果展示上不同，参数解析完成后走同一个执行入口。
3. 本地执行不需要 `-ip`、`-user`、`-pwd` 等远端目标参数。
4. 功能处理函数只返回结构化结果；CLI 负责打屏和写日志，MCP 负责返回 JSON。
5. 不改变各功能原有的检查项、命令含义和判断标准。

本次不包含：

- 不在第一阶段统一 BMC、交换机、SFTP、Redfish、串口等非命令执行通道。
- 不自动在远端安装 Python、驱动或 CANN。
- 不重写各功能的检查算法。

## 2. 现状与主要问题

已有的可复用基础：

- `sprinkler/connect/targets/_context.py::TargetContext._direct_values` 已支持
  逗号分隔的 `-ip`，以及 `-user`/`-pwd` 单个值广播或按 IP 数量逐个对应。
- `sprinkler/connect/connection_runner.py::ConnectionRunner.run` 已按目标并发，
  默认并发数为 8，并统一收集每条命令的结果。
- `sprinkler/connect/ssh/os.py::SSHOSConnector._run_commands` 已为每个目标建立
  独立 SSH 连接，在该连接上顺序执行命令。

需要整改的问题：

| 问题 | 现状 |
| --- | --- |
| 本地/远端流程重复 | `cpu_perf_query.py` 的 `_local` 与 `_remote_node` 各走一套；`flops.py` 的 `_run_local` 与 `_run_remote` 各有一套执行和解析 |
| 不是所有功能都有远端路径 | 例如 `npu_set_device.py` 直接在本机启动 Python 子进程 |
| “未指定目标”的含义不统一 | 有的功能不传目标时在本机执行；`TargetContext` 不传目标时会尝试扫描 xlsx |
| `-ip` 被个别功能另作他用 | `prbs/runner.py` 中 `-ip` 指定的是 5808 交换机，不是执行命令的目标机器 |
| 并发和超时参数不统一 | 有的功能自己创建线程池，不经过 `ConnectionRunner`，也不完全遵循 `-parallel` |
| CLI 参数散落在功能内部 | 多处通过全局 `get_args()` 或直接扫描 `sys.argv` 读取参数 |
| 结果只存在于日志和返回值中 | 大量功能直接 `print()`、写日志并返回退出码，没有可供 MCP 返回的结构化结果 |
| 存在交互式输入 | `input()`、`getpass.getpass()` 依赖终端，MCP 无人可应答 |

这些现状决定了：不能只给所有功能加一个 `-ip` 参数，必须先把“功能执行”和
“怎么拿到命令结果”拆开。

## 3. 总体设计

核心是增加一个与命令行、MCP 都无关的请求层：

```text
CLI argparse ──解析校验──┐
                        ├──→ RunRequest ──→ run_feature() ──→ RunResult
MCP JSON ───解析校验────┘                              ├──→ CLI 展示/日志
                                                      └──→ MCP 结构化返回

run_feature()
    └── 功能自己的命令生成、并发调度、结果解析（只有一份）
            │
            ▼
       统一执行入口
        ├── LocalExecutor：本机 subprocess
        └── SSHExecutor：现有 paramiko SSH
```

分层约束：

- 输入层只负责把 CLI 参数或 MCP JSON 转成 `RunRequest`；解析后的对象里不再有
  argparse、JSON-RPC、终端等概念。
- 功能层只接收 `RunRequest`，只返回 `RunResult`；不读取 `sys.argv`、全局
  `args`，不直接 `print()`、`input()`。
- 执行层只负责把一组命令送出去并返回统一格式的结果。本地和远端各有一个执行器，
  这是整个系统里唯一需要区分本地/远端的地方。
- 展示层从 `RunResult` 生成 CLI 表格/日志或 MCP JSON，不再重新解析命令输出。

## 4. 统一数据结构

先定义最小的请求、结果对象，不引入新的框架。沿用项目已有 `ConnectionTarget`
和 `ResultProcessor` 的字段含义。

```python
@dataclass(frozen=True)
class RunRequest:
    feature: str                         # 稳定的功能标识，如 "cpu_perf_query"
    options: Mapping[str, Any]           # 该功能自己的、已校验参数
    targets: tuple[ConnectionTarget, ...]  # 本地模式为单个 local target
    parallel: int = 8
```

```python
@dataclass
class RunResult:
    feature: str
    ok: bool
    data: dict                           # 功能级结构化数据
    targets: list[dict]                  # 每目标、每条命令的执行结果
    errors: list[str]
    log_dir: str | None = None
```

具体约定：

- `targets` 在进入 `run_feature` 前解析完成。远端目标带 host/port/user/password；
  本地目标必须是一个明确的“本地目标”，不能用空 host 或 `host == "127.0.0.1"`
  猜测。
- `options` 只放该功能自己的参数，例如 `flops` 的 DMI 类型。通用参数
  `targets`、`parallel` 不放进 `options`。
- 每个目标的结果继续使用现有字段：`target`、`host`、`ok`、`rc`、`error_type`、
  `stdout`、`stderr`、`elapsed`。功能自己的分析结果放在 `data` 或每目标的
  `data` 中，不要要求 MCP 调用方解析 `stdout`。
- 功能失败要转成 `ok=False` 和明确的错误，不把异常直接抛给 MCP 连接层。

## 5. 目标与参数规则

统一规则在输入层确定，功能内部不再判断本地/远端。

1. **没有任何远端目标参数就是本地模式。** 远端目标参数包括
   `-ip`、`-node`、`-sp`、`-ca`、`-xlsx` 和内部的 remote plan。只要出现其中
   任意一种就是远端模式。
2. 多种目标选择参数不能同时使用。目标参数解析结果为空时必须报错，不能退回本地。
3. `-user`/`-pwd` 是目标凭据。本地模式下传入它们应报错，而不是忽略。
4. `-user`/`-pwd` 数量规则沿用现状：给一个值则广播给所有目标，给 N 个值则按
   `-ip` 顺序一一对应，其他数量报错。解析完后立即写进每个 target，避免后续
   处理多个平行列表时再次按索引对应。
5. 每个功能声明自己支持的目标类型（如 `cpu_os`、`cpu_bmc`、`npu_os`）和支持的
   执行模式（本地/远端）。例如 BMC 类功能不支持本地模式，应在校验阶段报错。
6. 一次请求只执行一个功能。若旧 CLI 允许多个功能开关同时出现，由 CLI 适配层
   拆成多个顺序执行的 `RunRequest`，不在功能层再扫描全局开关。
7. `-ip`、`-user`、`-pwd`、`-parallel` 作为通用目标/执行参数保留。功能自己的
   同名参数需要改名，例如 PRBS 的交换机地址不能继续和通用 `-ip` 共用。
8. 功能标识用稳定的名称（如 `cpu_perf_query`），CLI 的 `-cpu-perf-query` 只是
   别名。不要用现有的 `-cmd` 作为功能名，它已经表示远程 shell 命令。

## 6. 执行层

在现有 `ConnectionRunner` 的下面增加可替换的执行器，功能层不感知选择结果。

### 6.1 SSH 执行器

复用现有 `SSHOSConnector`：每个目标一条连接，在该连接上顺序执行该目标的命令；
多个目标仍由 `ConnectionRunner` 的线程池并发。保留现有超时、退出码、错误分类
和结果字段。

### 6.2 本地执行器

在功能所在的同一台机器上用 `subprocess` 执行同一段命令，按相同的规则返回
`ok/rc/stdout/stderr/elapsed`。本地目标也走 `ConnectionRunner` 的
结果收集和日志流程，只是只有一个目标。

本地执行器需要和 SSH 执行器对齐：

- 用同一种 shell 方式执行命令：`bash -c <同一个命令字符串>`，而不是本地用
  列表、远端用 shell 字符串。
- 用同一种方式计算超时、处理非零退出码和超时异常。
- 用同一种字符编码解码输出（UTF-8，非法字节替换），不因本地终端编码不同改变结果。
- 需要环境变量的功能在命令里显式加载，不依赖当前进程碰巧已有的环境。
- 不使用 PTY：需要交互输入的功能单独标记，不能本地能跑、远端挂住。

### 6.3 为什么不默认走 SSH 127.0.0.1

本地走回环 SSH 也能做到只有一份执行实现，但要求本机安装并启动 sshd、配置
允许公钥登录、使用正确的登录用户。这些条件在容器或精简系统上经常不满足，
而且 SSH 登录 shell 的环境、工作目录、无 PTY 等差异仍然存在。

因此基线方案是“本地 subprocess + 远端 SSH，同一接口”。如果后续确实需要用
SSH 路径验证本地场景，可以再增加一个 `ssh_loopback` 执行器：使用当前有效用户，
专用密钥写入该用户的 `authorized_keys`（不覆盖原内容），不改
`PasswordAuthentication`，不保存用户密码。它只是可选的第三种执行器，不改变
上面的请求、功能和结果模型。

## 7. 功能迁移方式

每个功能按相同步骤改造：

1. 在功能注册表中登记：功能标识、CLI 开关、支持的 target 类型、是否支持本地、
   参数校验规则。
2. 把功能处理函数拆成“生成命令”“执行”“解析结果”三部分。命令生成函数对本地
   和远端返回同一组命令；解析函数接收统一结果，返回结构化数据。
3. 功能入口改为 `run_feature(request) -> RunResult`。删除函数内部的
   `if remote`，删除直接 `print()`、`get_args()`、`sys.argv` 读取和交互式输入。
4. 展示代码移到 CLI 适配层；原来打印的表格或提示从 `RunResult.data` 渲染。
5. 为同一功能补本地执行和假 SSH 执行两类测试，确认两者得到相同的结构化结果。

典型的本地/远端分叉应从：

```python
if remote:
    rows = _remote_node(runner, target)
else:
    rows = _parse("localhost", [_local(c) for c in COMMANDS])
```

改为：

```python
results = run_commands(request)          # 本地/远端由执行器决定
rows = parse_rows(results)               # 只此一份
```

`CPU 调频查询` 和 `flops` 适合作为第一批试点：它们已有本地/远端两套实现，目标
比较明确，能直接验证“删除一套分支后结果不变”。全部功能要按类型迁移，不能一次
全部改完：

- 以 shell 命令为主、已使用 `ConnectionRunner` 的功能优先。
- 当前只有本地实现、依赖本地 Python/子进程的功能，需要先把执行内容整理成可在
  远端用同一命令运行的形式。
- BMC、交换机、SFTP、Redfish、串口等功能不能只靠命令执行接口，保留各自连接
  类型，另接同一套请求/结果模型。

## 8. CLI 与 MCP 适配

两个入口都只做同一件事：构造 `RunRequest`，调用 `run_feature`，展示
`RunResult`。

CLI：

```text
sprinkler -cpu-perf-query -ip 10.0.0.1,10.0.0.2 -user root,admin -pwd p1,p2
```

解析后等价于两个目标：

```python
RunRequest(
    feature="cpu_perf_query",
    options={},
    targets=(
        ConnectionTarget(host="10.0.0.1", user="root", password="p1"),
        ConnectionTarget(host="10.0.0.2", user="admin", password="p2"),
    ),
    parallel=8,
)
```

不传 `-ip` 就是另一个请求：`targets` 只包含一个本地目标。

MCP 层接收结构化参数，经同样的校验和 target 解析后调用 `run_feature`，返回
`RunResult` 的 JSON。MCP 的工具组织方式（一个通用执行工具或按功能生成多个工具）
可以后面再定，但不能再写第二套功能执行逻辑。

MCP 接入前必须处理以下问题：

- **stdout 必须干净。** 标准 MCP stdio 用 stdout 传输 JSON-RPC。当前代码中的
  `print()` 和 `RunLog` 默认打屏都会破坏协议。所有输出统一走日志出口：CLI 输出
  到终端，MCP 输出到 stderr 或日志文件，工具返回只包含 `RunResult`。
- **不能依赖全局参数。** `arguments.arguments`、`get_args()` 和 `sys.argv`
  都是单次 CLI 进程的假设。长驻的 MCP 服务可能同时处理多个请求，需要把本次
  请求的参数通过 `RunRequest` 显式传递，或放入请求级上下文；并发请求不能互相
  覆盖。
- **不能交互。** 缺参数、缺密码时返回结构化参数错误，不能在 MCP 中等待
  `input()`/`getpass()`。密码、令牌等凭据不能写入返回结果或日志。
- **返回结构化数据。** 不能把 CLI 的输出文本包成 JSON。功能必须直接提供
  `data`，并保留每目标的实际退出码和错误。MCP 调用方不应需要解析中文表格。
- **长耗时功能。** 带宽测试等可能运行很久，后续如有需要再接 MCP 的进度通知和
  取消能力；第一阶段先保证请求超时、并发和错误返回清晰。

## 9. 实施计划

### 阶段 0：盘点和契约

- 逐个列出功能：入口开关、目标类型、当前是否支持本地/远端、是否直接读全局参数、
  是否打印、是否交互、是否有同名参数冲突。
- 确定 `RunRequest`、`RunResult`、目标解析规则和错误类型。
- 明确“所有功能”的范围，区分命令类功能和非命令连接类型。
- 产出：功能清单、冲突清单、接口定义。

验收：每个功能都有归类；`-ip` 语义冲突和“无目标=本地”与现状不一致的地方都有
明确处理决定。

### 阶段 1：执行底座

- 增加本地执行器；SSH 执行器复用现有 `SSHOSConnector`。
- 统一目标解析：无远端目标参数生成本地目标；有参数则生成远端目标；解析为空
  报错；凭据按 target 绑定。
- 让并发、超时、结果格式、错误分类在两种执行器下一致。
- 产出：执行器代码和单元测试。

验收：本地和假 SSH 目标得到相同结构的结果；3 个目标在 `parallel=3` 时并发峰值为
3，在 `parallel=1` 时为 1；单个目标失败不影响其他目标。

### 阶段 2：输入/输出边界与试点

- 加入功能注册表和 `run_feature(request)` 入口。
- 试点改造 `cpu_perf_query` 和 `flops`：抽出命令生成和解析，返回 `RunResult`。
- CLI 适配层从 `RunResult` 渲染原来的表格/日志；MCP 演示适配层直接调用同一个
  `run_feature`，返回 JSON。
- 产出：试点功能的统一入口、CLI 展示、MCP 最小适配及测试。

验收：本地和远端执行同一功能的命令生成、解析只有一份；CLI 与 MCP 对同一请求
得到同一份结构化结果；MCP 模式下 stdout 没有普通日志。

### 阶段 3：分批迁移功能

- 第一批：以 shell 命令为主、已有 `ConnectionRunner` 的功能。
- 第二批：当前仅本地执行的 Python/子进程功能，整理为远端可执行的命令。
- 第三批：BMC、交换机、SFTP、Redfish、串口等功能，保留对应执行通道但接入同一
  请求/结果模型。
- 每批迁移删除原来的本地/远端分支，补本地和远端等价测试，更新功能文档。
- 产出：逐批功能迁移及其测试。

验收：每个登记的功能都声明了支持的目标类型和执行模式；已完成迁移的功能中不再
存在“功能代码里判断本地/远端”的分支；原 CLI 用法有兼容说明。

### 阶段 4：MCP 服务接线与收尾

- 完成 MCP 输入校验、执行调用、结构化返回和日志出口。
- 移除或兼容旧参数别名；检查全局参数、`sys.argv`、直接 `print()` 和交互输入。
- 补端到端测试和回归测试。
- 产出：MCP 服务、使用文档、迁移说明。

验收：CLI 和 MCP 两个入口都可以触发同一功能；同一输入得到同一结果；并发请求
互不干扰；MCP 模式下不会卡在终端输入。

## 10. 测试和验收要点

- 目标解析：无目标参数 → 本地；有远端参数 → 远端；参数冲突 → 报错；远端
  解析为空 → 报错；凭据数量不匹配 → 报错；本地模式传凭据 → 报错。
- 执行器：非零退出码、超时、连接失败、stderr、结果顺序、并发数、单目标失败
  隔离。
- 等价性：同一功能在本地和模拟 SSH 下，命令行内容、解析后的结构化数据一致。
- CLI 回归：现有常用命令的表格和退出码不因内部重构而变化。
- MCP：stdout 只包含协议消息；多个请求的参数互不污染；缺少凭据或参数时返回
  明确错误；不出现阻塞等待输入。

## 11. 风险与对策

| 风险 | 影响 | 对策 |
| --- | --- | --- |
| 目标参数语义变化 | 旧命令在新版本中跑错机器或改为本地执行 | 阶段 0 先盘点；只统一输入边界；旧别名给迁移提示；加强解析测试 |
| 本地和 SSH 执行环境不同 | 功能在一个模式成功、另一个失败 | 显式加载环境、使用绝对路径、不依赖 PTY；做本地/远端等价测试 |
| 一次性迁移全部功能 | 回归面太大、定位困难 | 先试点两个功能，再按类型分批，每批有独立验收 |
| 全局参数和直接打印 | MCP 并发请求串参数、污染 stdio | 用请求级上下文；统一日志出口；改造完的入口不允许 `get_args()`/`print()` |
| 交互式功能 | MCP 调用阻塞 | 输入层前置校验；MCP 非交互模式下缺参数直接报错 |
| 本地回环 SSH 的 sshd 依赖 | 没有 sshd 的机器无法本地执行 | 基线不采用回环 SSH；如需要作为可选执行器 |

## 12. 待确认事项

以下事项在阶段 0 结束前确认；未收到不同意见时按建议默认值实施（第 13 节记录了
本次按默认值落地的部分）：

1. 本地默认执行器采用本地 `subprocess`，回环 SSH 仅作为可选方式（本方案建议）。
2. 是否要求所有功能都支持本地；对 BMC、交换机等只能远端执行的功能，按“不支持
   本地”显式声明并报错。
3. 一次 CLI 调用是否只允许一个功能开关；若保留多开关，由 CLI 拆分执行。
4. MCP 第一版采用一个通用执行工具，还是按功能生成多个工具；两者都复用同一
   `RunRequest`/`run_feature`，不改变上述设计。

## 13. 实施进展

### 已完成

- 新增 `sprinkler/execution.py`：`RunRequest`、`RunResult`、`FeatureSpec`、
  功能注册和 `run_feature()`；`create_request_runner()` 根据目标是否为本地选择
  `local_os` 或 `ssh_os` 执行器，混用本地和远端目标会直接报错。
- 新增 `sprinkler/connect/local_os.py`：本地执行器用 `bash -c` 执行命令，返回与
  SSH 执行器相同的 `ok/rc/stdout/stderr/error_type/elapsed` 字段，拒绝非本地目标。
- 目标解析：新增 `has_remote_target_selection()`、`local_target()` 和
  `TargetContext.get_run_targets()`；没有远端目标参数时返回一个本地目标，本地
  目标用 `meta.source == "local_host"` 显式标记，不从 host 是否为 127.0.0.1 猜测。
- 第一个试点 `cpu_perf_query`：删除了 `_local` / `_remote_node` 两条执行流程，
  本地和远端都走 `RunRequest -> run_feature -> execute_commands`；返回
  `RunResult.data["rows"]`、`data["counts"]` 和每条命令的 `targets` 结果，
  CLI 仍按原格式打屏。
- 第二个迁移功能 `check_board_id`：删除 `check_local` / `check_remote` 双路径，
  两种模式都按 rank 生成同一组 `npu-smi ... board` 命令；`ranks` 放入请求
  `options`，结果、失败和 CLI 展示来自同一个 `RunResult`。
- 第三个迁移功能 `flops`：删除本地 Python 探测/执行和远端 SSH 两套流程，本地
  和远端都执行由 `_build_remote_script` 生成的同一段脚本；`dmi_type`、`rank`、
  `target`、环境脚本路径放入请求 `options`，节点/卡结果、消息和错误全部进入
  `RunResult`，CLI 只负责展示。删除了 `_load_env`、`_run_card`、`_run_local`、
  `_run_remote` 等旧本地/远端分支。
- 迁移原仅支持本地的 `npu_resource_check`：通过 `execute_commands` 在本地或
  远端执行 `npu-smi info`，设备用量解析结果和失败信息写入 `RunResult`，CLI
  从结构化结果打印原有用量格式。
- 迁移原仅支持本地的 `npu_resource_kill`：同样通过 `RunRequest` 在本地或
  远端执行 `npu-smi info` 并按 PID 发送 `kill -9`，发现/终止/失败进程及数量
  写入 `RunResult`；不再直接调用本机 `subprocess`。
- 迁移原仅支持本地的 `device_online`：`EXPECTED_COUNT`/
  `NAMESPACE_NODE_PATH` 两个环境输入进入请求 `options`，通过统一执行链路读取
  `/dev/davinci*` 和 namespace 文件；上线数量、上线顺序和错误信息写入
  `RunResult`，CLI 从结果回放日志。
- MCP 功能发现已覆盖所有已迁移的 MCP 功能：所有登记功能的模块路径都加入懒加载
  注册表，`list_features()` / `tools/list` 在冷启动时也能发现它们。
- 迁移 `cluster_eth`：删除本机/远端两套 `ConnectionRunner` 调用，统一通过
  `execute_commands` 读取默认路由网卡；`mpirun_cluster` 继续传入已解析的主机
  列表，不改变它原来的目标选择行为。
- 迁移通用 CPU OS 命令执行入口 `-cpu-os`（原 MCP 工具名 `cpu_os_connect`，现仅保留 CLI 路径）：
  本地和远端通过 `RunRequest` 执行 `-cmd`/`-file` 命令；其它连接模式仍沿用旧路径。
- 将 11 个通用连接模式接入统一链路：`cpu_bmc`、
  `cpu_1213`、`npu_bmc`、`npu_1213`、`sfu_bmc`、`sfu_com`、`roce_bmc`、
  `roce_com`、`smn_os`、`smn_bmc`、`5808_front`；`RunRequest` 新增
  `connection_type`，`FeatureSpec` 记录对应连接器。其中 `cpu_os` 和 `npu_os`
  保留本地模式，其余模式仅支持远端。
- 迁移 `npu_os_connect`：复用 NPU OS 本机别名和 `-ip` 跳板两种路径；
  `get_run_targets()` 对 `npu_os` 返回按 `-rank` 解析的本机目标。
- 迁移剩余 6 个 `*_smn` 串口连接模式（`cpu_1213_smn`、`npu_1213_smn`、
  `sfu_com_smn`、`cpu_bmc_smn`、`npu_bmc_smn`、`sfu_bmc_smn`）：`targets` 是
  PodManager SSH 目标，`options.command` 和 `options.indexes` 描述串口命令和槽位，
  复用 `SmnRunSession` 执行。至此 `CONNECTION_MODES` 中所有连接模式都经过
  `RunRequest` 并拥有 MCP 工具。
- 迁移 `check_version`：把 CPU/NPU/SFU/RoCE 四类 BMC 目标合并到一个
  `RunRequest`，统一用 `ssh_bmc` 连接器执行版本查询；不再逐类型创建
  `ConnectionRunner`。
- 迁移 `ssh_check`：目标解析由 CLI 适配层完成，检查执行通过
  `RunRequest -> run_feature`；MCP 的目标对象新增可选 `kind` 字段，可按目标选择
  `cpu_os`/`cpu_bmc`/`npu_bmc` 等连接器。
- 完整迁移 `ping_check`：请求化的 `EidPairPlanContext` 直接接收
  `request.targets`/`options`；无远端目标时恢复原 master 的本地规划与执行路径，
  远端 CPU OS 目标走 inventory 规划。`PingCheckRunner` 现在可注入由
  `create_request_runner(request)` 创建的 SSH runner，不再从临时 args 建执行器。
- 迁移 `npu_ip` 和 `pairs` 并把 `EidPairPlanContext` 请求化：请求路径直接使用
  `request.targets`/`options`，不再把目标拼回 `ip/user/pwd` 字符串；旧的
  `plan_eid_pairs(args)` 调用方式仍保留给尚在迁移中的 URMA 流程。`npu_ip`
  固定 `mode=h2d`。
- 迁移 `execute_npu`：`command_file` 进入请求 `options`，本地目标可用，返回
  旧入口的退出码和捕获输出；远端目标目前直接拒绝。
- 迁移 `pn_check`：`rank`、`udie`、`port_mode`、`pn_ports` 进入请求 `options`，
  CLI 入口改为 `RunRequest`，结果返回旧入口退出码；当前仅支持本地目标。
- 迁移 `no_pass`：`hwpw`、`rtpw`、`showpw`、`jobs` 进入请求 `options`，仅本地目标。
- 迁移 `cluster_nopass`：目标来自 `request.targets`，`all_p2p`、`fix_pub` 等进入
  `options`，CLI 入口改为 `RunRequest`；目标仍会被转换成旧入口的 `ip/user/pwd` 参数。
- 迁移 `urma_bandwidth` 和 `urma_cmd` 的入口和 MCP 工具：规划/流量参数进入请求
  `options`，目标从 `request.targets` 转换；`urma_cmd` 现在会返回命令计划的退出码。
- 将 `urma_cmd` 和 `urma_bandwidth` 请求化：共享
  `URMA_REQUEST_DEFAULTS`/`_urma_settings(request)` 提供显式默认值，不再调用
  `get_args_parser()`；`UrmaCommandAction` 和 `UrmaBandwidthRequest` 直接消费
  `RunRequest`，各阶段通过 `EidPairPlanContext.from_request()` 规划，也不再生成
  `ip/user/pwd` 字符串。`PingPrecheck` 支持注入 request targets 和统一
  `create_request_runner`。
- 按确认后的语义整改 URMA：`-urma-bandwidth` 无远端 targets 时本地单机打流；
  有远端 targets（`-ip/-node/-sp/-ca/-xlsx` 或 MCP `targets`）时，每台 target
  独立读取自己的 inventory，本地由控制机拼接命令，经 target CPU OS → NPU OS
  执行并回传结果；每台 target 的成败进入 `data.target_results`。`xd2d`/`ubg` 仍是
  每台 target 内部的单机跨板打流，`uboe` 也按每台 target 的单机 UBOE 规划。
  `urma_cmd`、`pairs` 同步为每台 target 各出一份本机结果；`ping_check` 维持
  h2d/d2h/d2d，只沿用每台 target 各自本机检查的语义。`-mode uboe-xboard` 在
  `urma-bandwidth`/`urma-cmd`/`pairs` 下报“已迁移至 `-cluster-bw`，暂不支持”，
  `-cluster-bw -mode uboe-xboard` 也先报暂不支持。
- 新增 `PairPlanSnapshot`/`collect_target_snapshot` 和
  `EidPairPlanContext.from_snapshot()`：快照保存远端 target 的 topology、
  host_device_pairs 和 inventory；snapshot 规划为 intra pair 写入
  `execution_host`。`UrmaShowResolver` 对非 xboard 的远端 pair 也按
  `execution_host` 走 SSH，`UrmaCommandExecutor` 从 request targets 取回用户/密码/
  端口，使 MCP targets 的凭据可用于远端执行。
- 补全 MCP 工具元数据：`mcp_schemas.py` 为 20 个 MCP feature 提供中文专用描述，
  47 个 options 提供类型、枚举/默认值和说明；`tools/list` 的 targets 字段也有
  host/port/user/password/name/kind 说明。
- 迁移 `config_hugepage`：删除本地 `Path` 读写的 `HugePageManager`，本地和
  远端都通过 `execute_commands` 读取、写入和验证大页数量；`HUGEPAGES_COUNT`
  进入请求 `options`，`ensure_hugepages()` 也改为构造本地请求。
- 迁移 `stop_firewall`：删除本机 `subprocess` 状态检查和停止命令，检查、停止、
  复查均走 `execute_commands`；`stop` 放入请求 `options`。CLI 保留原交互确认，
  MCP 可通过 `options.stop=true` 直接执行检查和关闭。
- 新增 `sprinkler/cli_adapter.py`：CLI 参数转 `RunRequest` 的公共入口。
- 新增 `sprinkler/mcp_adapter.py` 和 `sprinkler/mcp_server.py`：MCP 用结构化的
  `targets` 数组（缺省或空数组表示本地），`request_from_tool_arguments()` 转成
  同一个 `RunRequest`；`tools/call` 返回 `structuredContent` 和 JSON 文本。
  stdio 服务实现 `initialize`、`ping`、`tools/list`、`tools/call`，并在工具调用
  期间把普通 `print()` 重定向到 stderr，避免污染 JSON-RPC 的 stdout。
- 测试：新增 `test_unified_execution.py`、`test_mcp_adapter.py`、
  `test_mcp_server.py`、`test_check_board_id.py`、`test_flops.py`、
  `test_npu_resource_check.py`、`test_npu_resource_kill.py`，并更新
  `test_device_online.py`、`test_cluster_eth.py`、`test_config_hugepage.py`、
  `test_stop_firewall.py`、`test_cpu_os_connect.py`、`test_cpu_perf_query.py`。
  覆盖目标规则、本地执行、超时、并发、远端目标拒绝、请求校验、MCP 参数转换和
  服务协议；新增连接模式均验证 connection_type 和目标类型的映射。

### 尚未完成

- 其他仍有本地/远端双分支或只有本地实现的 `ConnectionRunner` 功能尚未迁移。
  主要剩余类别：
  - 带宽/打流：`-cluster-bw`、`-svm-bandwidth`、
    `-cluster-mpi`、`-mpirun-bw`、`-pta-*`、`-hixl-bandwidth`。
  - PRBS/SerDes：`-prbs` 等直接驱动本机 NPU/工具的流程。
  - BMC/交换机/升级：`-bios-inspect`、`-version-query`、`-status-query`、
    `-upgrade-*`、`-power-control`、`-npu-sol*`、`-podmanager-check` 等
    非 OS 命令或混合协议。
  - 日志和其他 OS 功能：`-collect-logs`、`-fault-match`、`npu_set_device`、
    `rtc_sync` 等。
- `-check-version`、`-ssh-check` 和全部 `CONNECTION_MODES`（含 npu_os、SMN）
  已在本轮迁移清单中完成。
- PRBS 等功能对 `-ip`/`-user`/`-pwd` 的非目标语义（例如交换机地址）尚未改名。
- 其余功能的直接 `print()`、`get_args()`、`sys.argv` 读取和交互式输入尚未清理；
  全功能本地/远端等价测试和真实 SSH 端到端验证仍待补。

## 14. 下一批指定功能（整改记录）

以下 6 组功能已由用户确认进入下一批整改，并已完成入口迁移。它们不像命令类
功能那样可以直接替换为 `execute_commands`，需要先拆开“目标解析 / 计划生成 /
执行”；下表保留了各组当前的完成状态与后续限制。

| 功能组 | 现有入口 | 主要耦合点 | 建议改法 |
| --- | --- | --- | --- |
| `-urma-bandwidth` | 已完整请求化：直接使用 `request.targets`/`options`，规划走 `EidPairPlanContext.from_request` | 流量/命令执行器仍接受显式设置对象（`_urma_settings`）；真实流量验证缺失 | 真实硬件上的 URMA 流量解析验证尚未做 |
| `-urma-cmd` | 已完整请求化：直接使用 `request.targets`/`options` | 命令构造/执行器内部仍接受设置对象（`URMA_CMD_DEFAULTS` 显式默认值），commands 生成不改 | 真实硬件上的 URMA show 解析验证尚未做 |
| `-ping-check` | 已完整迁移：本地和远端 CPU OS 均可，请求化 planner + 可注入统一 SSH runner | 本地 host ping 仍走本机 subprocess，NPU 本地 ping 仍用 `npu_os_command` 生成的 system ssh | 真实硬件上的本地/远端等价验证尚未做 |
| `-npu-ip`、`-pairs` | 已完整请求化：`EidPairPlanContext.from_request` 直接使用 request targets/options | 旧的 `plan_eid_pairs(args)` 路径保留给兼容调用；URMA 已改走 request 路径 | 旧的 args 入口可按需删除 |
| `-pn-check` | 已迁移本地入口（`RunRequest`/MCP）；内部仍用 `get_host_and_device_pairs()` 和 system ssh | 当前仅支持本地目标，远端设备发现和 NPU OS 命令尚未接入统一执行器 | 后续补远端目标设计和设备发现桥接 |
| `-execute-npu` | 已迁移本地入口（`RunRequest`/MCP）；内部仍用 system ssh 访问 `npu0..npu7` | 命令集路径通过 `command_file` 传入；远端目标暂不支持 | 后续把 NPU 别名发现和命令下发改为远端执行器 |
| `-no-pass`、`-cluster-nopass` | 已迁移入口（`RunRequest`/MCP）；内部仍读写本机 `~/.ssh` 和远端 `authorized_keys` | `no_pass` 只支持本地目标，`cluster_nopass` 使用远端目标并转成 `ip/user/pwd`；仍含本机文件操作 | 后续把密钥和文件分发从命令执行层拆出 |

建议实施顺序：`npu-ip`/`pairs` → `ping-check` → `urma-cmd` → `urma-bandwidth`
→ `pn-check` → `execute-npu` → `no-pass`/`cluster-nopass`。

开始标准：每个功能先注册 `<feature>`、补 `request_from_args` 和
`run_request`，再在 MCP `tools/list` 中可见；所有迁移过的功能共用
`RunRequest -> RunFeature -> RunResult`，不得重新引入 CLI 专属分支。

## 15. 阶段性汇总

### 一、统一执行与 MCP 基础框架

- 统一请求/结果模型 `RunRequest -> run_feature -> RunResult`。
- 本地 `local_os` 执行器，解决本机与远端执行不一致的问题。
- MCP adapter、stdio JSON-RPC MCP server 和 `sprinkler-mcp` console script。
- CLI 和 MCP 的 target/options 统一转换到同一套请求模型。
- `FeatureSpec` 记录 `target_type`、`supports_local`、`option_names`、
  `connection_type`；MCP 功能注册表 `_FEATURE_MODULES` 当前有 20 个 feature；
  `*_connect` 保留给 CLI 使用，不注册到 MCP。

### 二、已接入 MCP 和统一执行链路的功能

- 第一批基础功能：`cpu_perf_query`、`check_board_id`、`flops`、
  `npu_resource_check`、`npu_resource_kill`、`device_online`、`cluster_eth`、
  `config_hugepage`、`stop_firewall`。
- 全部连接模式（19 个）：CPU OS、CPU BMC、CPU 1213、NPU BMC、NPU 1213、
  NPU OS、SFU BMC、SFU COM、RoCE BMC、RoCE COM、SMN OS、SMN BMC、
  5808 前插面，以及 6 个 `*_smn` 串口模式。
- 运行时检查、带宽和其他功能：`check_version`、`ssh_check`、`ping_check`、
  `npu_ip`、`pairs`、`execute_npu`、`pn_check`、`no_pass`、`cluster_nopass`、
  `urma_bandwidth`、`urma_cmd`。

### 三、请求化与语义整改

- `ping_check`：`EidPairPlanContext` 请求化，恢复本地/远端两条路径；
  `PingCheckRunner` 可注入 `create_request_runner()` 创建的 SSH runner。
  远端按 target 捕获规划错误（例如本机缺少请求的 rank），单台失败只写入该
  target 的 `data.target_results`，其他 target 继续执行。
- `urma_cmd` / `urma_bandwidth`：删除临时 args 适配，共享
  `URMA_REQUEST_DEFAULTS`/`_urma_settings`，直接消费 `RunRequest`；
  各阶段走 `EidPairPlanContext.from_request()`。
- 新增 `PairPlanSnapshot`、`collect_target_snapshot()`、
  `EidPairPlanContext.from_snapshot()`；远端 UBOE 和物理口模式也支持
  snapshot 规划。
- `PingPrecheck` 可注入 request targets 和统一 SSH runner；
  `UrmaShowResolver` 支持非 xboard 远端 pair 走 SSH；`UrmaCommandExecutor`
  从 request targets 取回 user/password/port。
- URMA 语义：不带远端 targets 时为本地单机打流；带 `-ip/-node/-sp/-ca/-xlsx`
  或 MCP `targets` 时为控制机模式，每台 target 各自执行自己的单机打流（含
  `xd2d`/`ubg`、`uboe` 和物理口模式）。`urma_cmd`、`pairs` 同步为每台
  target 各自规划；`ping_check` 保持 h2d/d2h/d2d。每台 target 的结果单独写入
  `data.target_results`，全部成功才 `ok=true`。
- 远程多 target 并发：命令类功能统一通过 `ConnectionRunner` 按
  `request.parallel`（默认 8）并发；`ssh_check`、`cluster_nopass`、
  SMN 串口以及 URMA 的 `urma_bandwidth`、`urma_cmd`、`pairs`、`ping_check`
  也都按 target 并发。`npu_resource_kill` 的 kill 阶段、`config_hugepage`
  的写入/复查阶段、`stop_firewall` 的停止/复查阶段会并发取得每个 target 的
  结果再汇总，不再逐台串行；`ping_check` 的 ping lane 并发数也遵循
  `request.parallel`。
- 并发入口统一：新增 `sprinkler/concurrency.py`，`run_parallel()` 是生产代码中
  唯一创建 `ThreadPoolExecutor` 的地方；`run_feature()` 通过
  `parallel_scope(request.parallel)` 绑定请求级上限，显式 `workers` 只能进一步
  收紧。已把原 28 个直接创建点全部迁移，`test_concurrency.py` 验证结果顺序、
  scope 传播/复位、并发上限和“唯一入口”约束。当前 scope 约束的是单次
  `run_parallel` 调用的 worker 数，嵌套调用合计仍可能超过 `parallel`；
  per-request 共享 executor/总预算留待后续。
- 共享执行器接口统一：`ConnectionRunner.run(targets, commands)` 与
  `execute_commands(request, commands)` 的 `commands` 支持两种形式：
  `list[str]` 表示同一命令列表广播到所有 target；`list[list[str]]` 表示与
  `targets` 一一对应的每 target 命令列表。两种形式仍返回扁平的按 target 顺序
  结果、使用同一个线程池和 `request.parallel`。`npu_resource_kill`、
  `config_hugepage`、`stop_firewall` 也使用这一统一接口，不再自己创建线程池。
- `-mode uboe-xboard` 在 `urma_bandwidth`/`urma_cmd`/`pairs` 下报“已迁移到
  `-cluster-bw`，当前暂不支持”；`-cluster-bw -mode uboe-xboard` 也先报暂不支持。
- MCP 元数据：新增 `mcp_schemas.py`，为 20 个 MCP feature 提供中文专用描述，为
  47 个 options 补充类型、枚举、默认值和说明；targets 字段也有完整说明。

### 四、验证与当前环境

- 使用的环境：`/Users/pengzy1008/miniconda3/envs/sprinkler/bin/python`，
  Python 3.12.16；`setup.py` 的 `install_requires` 已安装（openpyxl、paramiko、
  telnetlib3、pandas 等），仓库没有 `requirements.txt`。
- 全量测试：276 条，0 失败，3 个 PTA 脚本导入错误（`test_all2all.py`、
  `test_allreduce.py`、`test_gpt.py` 依赖 `torch`/`torch_npu`，不是普通单元测试）。
- 尚未做真实 SSH / 真实 NPU 端到端验证。

### 五、尚未迁移的主要功能

- 带宽/打流：`-cluster-bw`、`-svm-bandwidth`、`-cluster-mpi`、`-mpirun-bw`、
  `-pta-*`、`-hixl-bandwidth`、`-uboe-env-check`。
- PRBS/SerDes：`-prbs`。
- 运行时检查：`-cpu-check`/`-npu-check`/`-sfu-check`/`-L1-check`/`-L2-check`、
  `-bios-inspect`。
- BMC/交换机/升级：`-version-query`、`-status-query`、`-upgrade-*`、
  `-npu-sol*`、`-power-control`、`-podmanager-check`。
- 日志及其他 OS 功能：`-plog*`、`-check-log`、`-collect-logs`、`-fault-match`、
  `npu_set_device`、`rtc_sync`。
- 配置类：`-superpod-conf`、`-sp-info`、`-modify-pwd`；`-query-path` 原本未实现。
- 部分已迁移功能的限制仍在：`pn_check`、`execute_npu`、`no_pass` 仅本地；
  `cluster_nopass` 仍把 targets 转成 `ip/user/pwd`；URMA 远端 snapshot 路径暂未
  自动检查远端 hugepage。

### 六、迁移功能的本地/远端执行逻辑

以下包括 20 个 MCP 功能和 19 个仅供 CLI 使用的 `*_connect` 功能。

通用前提：MCP 不传 `targets` 或传 `[]` 时走本地；传 `targets` 时走远端
（host/port/user/password）。`supports_local=false` 的工具在本地目标下会被拒绝。
以下按 MCP 功能顺序及 CLI connect 功能列出；MCP 原始名在 DSH 中会加
`mcp__sprinkler__` 前缀。

1. **`cpu_perf_query`** — 本地：通过 `local_os` 执行 `lshw -c cpu`、
   `cpupower frequency-info`，并读取
   `/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor`，汇总 CPU 频率/调频
   策略；远端：同样的命令通过 SSH 发到每个 CPU OS target 执行。
2. **`check_board_id`** — 本地：按 `ranks` 对每个 NPU 执行
   `npu-smi info -t board` 读取 Board ID，做一致性/分 bin 检查；远端：同样的
   `npu-smi` 命令经 SSH 在远端 CPU OS 执行。
3. **`flops`** — 本地：生成 FLOPS 检测脚本，加载 driver/CANN/toolbox 环境，
   按 `rank` 调用 `ascend-dmi`，解析算力并与阈值比较；远端：同一个 bash 脚本
   通过 SSH 在远端 CPU OS 逐 target 执行。
4. **`npu_resource_check`** — 本地：执行 `npu-smi info` 并解析 NPU 资源占用；
   远端：通过 SSH 在远端 CPU OS 执行 `npu-smi info`。
5. **`npu_resource_kill`** — 本地：先执行 `npu-smi info` 找进程 PID，再执行
   `kill -9`；远端：查询和 `kill -9` 都通过 SSH 发到对应 CPU OS 执行。
6. **`device_online`** — 本地：读取 `/dev/davinci*` 设备列表和
   `namespace_node_path` 指定的节点文件，检查在线设备数与顺序；远端：通过 SSH
   在远端 CPU OS 执行同样的读取/检查命令。
7. **`cluster_eth`** — 本地：执行 `ip route show default ...`，解析默认路由对应
   的网卡名；远端：通过 SSH 在远端 CPU OS 执行同样的命令。
8. **`config_hugepage`** — 本地：读取 `/proc/meminfo` 和 `nr_hugepages` 路径，
   按目标值写入大页数量并复查，必要时使用 `sudo -n`；远端：同样的读取、写入、
   复查命令通过 SSH 在远端 CPU OS 执行。
9. **`stop_firewall`** — 本地：检查 `firewalld`/`iptables.service` 状态；
   `stop=true` 时执行停止/禁用命令并复查；远端：状态检查、停止/禁用和复查都
   通过 SSH 在远端 CPU OS 执行。
10. **`cpu_os_connect`** — 本地：通过 `local_os` 按顺序执行
    `options.commands`；远端：通过 SSH 登录 CPU OS，按顺序执行 `commands`。
11. **`cpu_bmc_connect`** — 本地：不支持；远端：通过 SSH 登录 CPU BMC 执行
    `commands`。
12. **`cpu_1213_connect`** — 本地：不支持；远端：先 SSH 到 BMC 并执行 SOL 初始化
    序列，进入 CPU 1213 串口后执行 `commands`。
13. **`npu_bmc_connect`** — 本地：不支持；远端：通过 SSH 登录 NPU BMC 执行
    `commands`。
14. **`npu_1213_connect`** — 本地：不支持；远端：先 SSH 到 BMC 并执行 SOL 初始化
    序列，进入 NPU 1213 串口后执行 `commands`。
15. **`sfu_bmc_connect`** — 本地：不支持；远端：通过 SSH 登录 SFU BMC 执行
    `commands`。
16. **`sfu_com_connect`** — 本地：不支持；远端：通过 Telnet 连接 SFU COM 串口
    执行 `commands`。
17. **`roce_bmc_connect`** — 本地：不支持；远端：通过 SSH 登录 RoCE BMC 执行
    `commands`。
18. **`roce_com_connect`** — 本地：不支持；远端：通过 Telnet 连接 RoCE COM 串口
    执行 `commands`。
19. **`smn_os_connect`** — 本地：不支持；远端：通过 SSH 登录 SMN OS 执行
    `commands`。
20. **`smn_bmc_connect`** — 本地：不支持；远端：通过 SSH 登录 SMN BMC 执行
    `commands`。
21. **`5808_front_connect`** — 本地：不支持；远端：通过 SSH 交互式 shell 登录
    5808 前插面交换机执行 `commands`。
22. **`npu_os_connect`** — 本地：通过本机 system ssh 登录 `npu<rank>` 别名的 NPU
    OS 执行 `commands`；远端：先 SSH 到 CPU OS，再由 CPU OS 内
    `ssh root@npu<rank>` 进入 NPU OS 执行 `commands`。
23. **`cpu_1213_smn_connect`** — 本地：不支持；远端：SSH 到 PodManager，通过 SMN
    串口 loginUBM 进入 CPU 1213 UBM 槽位，按 `indexes` 执行 `command`（0-7）。
24. **`npu_1213_smn_connect`** — 本地：不支持；远端：SSH 到 PodManager，通过 SMN
    串口 loginUBM 进入 NPU 1213 UBM 槽位并执行 `command`（0-7）。
25. **`sfu_com_smn_connect`** — 本地：不支持；远端：SSH 到 PodManager，通过 SMN
    串口 loginUBM 进入 SFU COM UBM 槽位并执行 `command`（0-3）。
26. **`cpu_bmc_smn_connect`** — 本地：不支持；远端：SSH 到 PodManager，通过 SMN
    串口 loginBMC 进入 CPU BMC 槽位并执行 `command`（0-7）。
27. **`npu_bmc_smn_connect`** — 本地：不支持；远端：SSH 到 PodManager，通过 SMN
    串口 loginBMC 进入 NPU BMC 槽位并执行 `command`（0-7）。
28. **`sfu_bmc_smn_connect`** — 本地：不支持；远端：SSH 到 PodManager，通过 SMN
    串口 loginBMC 进入 SFU BMC 槽位并执行 `command`（0-3）。
29. **`check_version`** — 本地：不支持；远端：通过 `ssh_bmc` 连接 BMC 目标，执行
    BMC 版本查询命令并解析版本。
30. **`ssh_check`** — 本地：不支持；远端：按 target 的 `kind` 选择连接器
    （`cpu_os` 走 SSH OS、各类 BMC 走 SSH BMC、COM 走 Telnet COM），执行连通性
    标记命令并检查登录/命令是否成功。
31. **`pairs`** — 本地：读取本机 `host_device_pairs`、rootinfo 等，规划并输出
    EID pairs，不执行打流；远端：对每个 CPU OS target 通过 SSH 读取其 topology/
    host_device_pairs/inventory，在控制机为每个 target 分别生成本机 pairs，汇总
    到 `data.pairs` 和 `data.target_results`，不执行打流。
32. **`npu_ip`** — 本地：等价于 `pairs` 但强制 `h2d` 模式，输出 NPU EID/IP 信息；
    远端：每个 CPU OS target 各自读取本机 inventory，按 `h2d` 模式生成该 target
    本机的 NPU EID/IP 结果。
33. **`ping_check`** — 本地：按本机数据规划 h2d/d2h/d2d pair，host 侧用本机
    `subprocess` ping，NPU 侧用本机 `npu_os_command`（system ssh）ping；远端：
    每个 CPU OS target 通过 SSH 读取自己的 inventory，分别规划并执行该 target
    本机的 h2d/d2h/d2d ping，host ping 走 SSH 到目标 CPU OS，NPU ping 经目标
    CPU OS 再 SSH 到 NPU OS；缺少 rank 等规划错误只写入对应 target 的
    `data.target_results`，其他 target 继续。
34. **`execute_npu`** — 本地：读取 `command_file`，探测本机 `npu0..npu7` SSH
    别名，按行在可达 NPU 上执行命令并汇总结果；远端：不支持。
35. **`pn_check`** — 本地：读取本机 host/device 对，按 `rank`、`udie`、
    `port_mode`、`pn_ports` 调 `serdestool` 查询 SerDes PN polarity 并输出矩阵；
    远端：不支持。
36. **`cluster_nopass`** — 本地：不支持；远端：从控制机 SSH 登录 CPU OS targets，
    准备本机密钥并向远端 `authorized_keys` 分发，验证双向免密；可开启目标间
    `all_p2p` 互信，`fix_pub` 修复本地公钥。
37. **`no_pass`** — 本地：读取/更新 `~/.sprinkler/config.conf` 密码，生成本机 SSH
    key，配置本机到本地 NPU（`npu<rank>`）的免密登录并验证；会修改 `~/.ssh` 和
    配置文件；远端：不支持。
38. **`urma_bandwidth`** — 本地：本机单机打流，读取本机 inventory/rootinfo，规划
    h2d/d2h/d2d/xd2d/ubg/uboe 或物理口 pair，ping 预检后由本机
    `UrmaTrafficRunner` 执行并解析带宽结果；远端：控制机对每个 CPU OS target
    通过 SSH 读取它自己的 inventory，为每台 target 独立规划并执行同样的单机打流，
    命令经 target CPU OS → NPU OS 下发；每台 target 的成功/失败写入
    `data.target_results`；不再做“本机 server + 远端 client”的跨机 pair。
    `uboe-xboard` 不再支持，提示改用 `-cluster-bw`。
39. **`urma_cmd`** — 本地：与 `urma_bandwidth` 使用同一套本机单机规划，但只补齐
    EID/UDMA 信息并生成/返回命令计划，不实际打流；远端：控制机对每个 CPU OS
    target 读取该 target 自己的 inventory，逐 target 生成单机命令计划，
    `urma_admin show` 等信息采集也通过该 target 执行，不实际打流；
    `uboe-xboard` 同样报暂不支持。
