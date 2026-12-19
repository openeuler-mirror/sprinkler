# Sprinkler MCP 服务配置指南

本文说明如何把 sprinkler 的 MCP 服务接入 DeepSeek Harness（DSH），以及在 DSH 中调用 sprinkler 工具。

> 当前 MCP 服务只暴露已经迁移到 `RunRequest` 执行链路的 39 个功能，见第 7 节。
> 尚未迁移的功能不会出现在 `tools/list` 中。

## 1. 实现组成

| 文件 | 作用 |
| --- | --- |
| `sprinkler/mcp_server.py` | MCP stdio 服务，处理 `initialize`、`ping`、`tools/list`、`tools/call` |
| `sprinkler/mcp_adapter.py` | MCP 参数转 `RunRequest`，生成工具定义，返回 JSON 结果 |
| `sprinkler/execution.py` | CLI 和 MCP 共用的 `RunRequest`、`RunResult`、`run_feature()` 和功能注册表 |
| `setup.py` | 安装后生成 `sprinkler-mcp` 命令入口 |

服务通过 stdio 运行，不监听端口，不需要 HTTP 地址。DSH 作为 MCP 客户端启动这个进程，然后按
`mcp__<serverName>__<toolName>` 的名字调用工具。

## 2. 准备 Python 环境

在仓库根目录创建虚拟环境并安装项目依赖：

```bash
cd /ABS/PATH/TO/sprinkler
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -c "import sprinkler.mcp_server"
```

`setup.py` 的 `install_requires` 已包含 `paramiko` 和 `telnetlib3`，正常执行
`pip install -e .` 会自动安装，不需要单独执行 `pip install paramiko telnetlib3`。

要求：

- Python 版本 >= 3.10，使用能访问 pip 源的环境。安装失败通常是网络问题，不是缺依赖声明。
- 必须使用**绝对路径**的解释器，例如 `/ABS/PATH/TO/sprinkler/.venv/bin/python`；
  DSH 的 `command` 不会展开 `~` 或 `$PWD`。
- 也可以使用已安装项目依赖的 conda 环境或系统 Python，只要它能
  `import sprinkler.mcp_server`。

## 3. 修改 DSH profile

DSH 的 Web/Desktop profile 已经通过 `@deepseek-ai/dsh-web-app` bundle 挂载了一个公共
`mcp-manager` 行（`@deepseek-ai/dsh-mcp-manager`）。不需要新增 manager，也不需要修改
`package.json` 或 `cordis.yml`，只需要在 profile 的 `cordis.patch.yml` 中给它添加一个
`servers.sprinkler` 配置。

先确认 profile 目录：

```bash
printf '%s\n' "$DSH_PROFILE" "$DSH_PROFILE_DIR"
```

当前这台机器是 `desktop` profile，文件为
`/Users/pengzy1008/.dsh/profiles/desktop/cordis.patch.yml`。

在 `cordis.patch.yml` 的顶层数组末尾追加（替换所有 `/ABS/...` 为真实绝对路径）：

```yaml
- id: mcp-manager
  config:
    servers:
      sprinkler:
        transport: stdio
        command: /ABS/PATH/TO/sprinkler/.venv/bin/python
        args: ["-m", "sprinkler.mcp_server"]
        cwd: /ABS/PATH/TO/sprinkler
        enabled: true
        startupTimeoutMs: 30000
        toolCallTimeoutMs: 900000
```

字段含义：

| 字段 | 说明 |
| --- | --- |
| `id: mcp-manager` | DSH 内置的公共 MCP 管理器行的 id，不是 sprinkler 的组件名 |
| `servers.sprinkler` | 该 MCP server 的唯一名字，即 `serverName`；最终工具名为 `mcp__sprinkler__<tool>` |
| `transport: stdio` | 通过标准输入/输出通信，不监听端口 |
| `command` / `args` | 启动 `python -m sprinkler.mcp_server`；`command` 必须是绝对路径 |
| `cwd` | 服务的工作目录，指向 sprinkler 仓库根目录 |
| `startupTimeoutMs` | 连接和初次 `tools/list` 的超时 |
| `toolCallTimeoutMs` | 单次工具调用超时；DSH 默认 60000，测试/带宽类功能通常需要更大 |

注意事项：

1. **`servers` 是整张 map 的覆盖。** 当前 profile 还没有其他 MCP server。以后如果有其他
   server，要把它们都写在这个 `servers` 下面，不能只追加一个导致其它项被覆盖。
2. 不要改 `cordis.yml`（它是空根）和 `package.json`；profile 的修改放在
   `cordis.patch.yml`，或者通过 DSH 的 Settings / 配置型 bundle 安装。
3. 保存后如果没有自动生效，重启 DSH 或新开一个会话。工具列表在会话请求时刷新。
4. 如果 DSH 中本来就配置了其他 MCP server，优先使用 DSH Settings 的增量编辑，避免
   覆盖整个 `servers` map。

## 4. 验证 MCP 服务

先不经过 DSH，直接启动 stdio 服务并发送一条 JSON-RPC：

```bash
cd /ABS/PATH/TO/sprinkler
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
  | .venv/bin/python -m sprinkler.mcp_server
```

应看到一行 JSON 结果，包含 `cpu_perf_query`、`check_board_id`、`flops` 等原始工具名。

接入 DSH 后，在新会话中确认工具列表出现：

```text
mcp__sprinkler__cpu_perf_query
mcp__sprinkler__check_board_id
mcp__sprinkler__flops
mcp__sprinkler__npu_resource_check
mcp__sprinkler__npu_resource_kill
mcp__sprinkler__device_online
mcp__sprinkler__cluster_eth
mcp__sprinkler__config_hugepage
mcp__sprinkler__stop_firewall
mcp__sprinkler__cpu_os_connect
mcp__sprinkler__cpu_bmc_connect
mcp__sprinkler__cpu_1213_connect
mcp__sprinkler__npu_bmc_connect
mcp__sprinkler__npu_1213_connect
mcp__sprinkler__sfu_bmc_connect
mcp__sprinkler__sfu_com_connect
mcp__sprinkler__roce_bmc_connect
mcp__sprinkler__roce_com_connect
mcp__sprinkler__smn_os_connect
mcp__sprinkler__smn_bmc_connect
mcp__sprinkler__5808_front_connect
mcp__sprinkler__npu_os_connect
mcp__sprinkler__cpu_1213_smn_connect
mcp__sprinkler__npu_1213_smn_connect
mcp__sprinkler__sfu_com_smn_connect
mcp__sprinkler__cpu_bmc_smn_connect
mcp__sprinkler__npu_bmc_smn_connect
mcp__sprinkler__sfu_bmc_smn_connect
mcp__sprinkler__check_version
mcp__sprinkler__ssh_check
mcp__sprinkler__ping_check
mcp__sprinkler__npu_ip
mcp__sprinkler__pairs
mcp__sprinkler__execute_npu
mcp__sprinkler__pn_check
mcp__sprinkler__no_pass
mcp__sprinkler__cluster_nopass
mcp__sprinkler__urma_bandwidth
mcp__sprinkler__urma_cmd
```

注意：直接给 `sprinkler.mcp_server` 发 JSON-RPC 时，`tools/call` 的 `params.name` 是
原始名（例如 `flops`）；在 DSH 中看到的工具名多了前缀，例如
`mcp__sprinkler__flops`。DSH 会自动去掉前缀再发给 MCP server。

## 5. 工具参数结构

所有工具使用同一个参数外壳：

```json
{
  "targets": [
    {"host": "10.0.0.1", "port": 22, "user": "root", "password": "***"}
  ],
  "options": {},
  "parallel": 8,
  "timeout": 60,
  "connect_timeout": 4
}
```

- 不传 `targets` 或传 `[]` 表示**本地执行**，走本机 `subprocess` 执行器。
- `targets` 是对象数组，不是逗号分隔字符串。`host` 必填；`port` 默认 22；
  `user` 默认 `root`；`password` 可省略（此时尝试 SSH agent / 本机密钥）；
  `name` 可选，仅作为显示名；`kind` 可选，可指定 `cpu_os`、`cpu_bmc`、`npu_bmc`、
  `roce_bmc` 等目标类型，缺省用工具默认类型（`ssh_check` 支持按目标指定 kind）。
- 同一次调用中的 targets 要么全是本地，要么全是远端，不能混用。
- `options` 是功能自己的参数，见第 7 节；不认识的顶层字段和 options 字段会返回错误。
- `parallel` 默认 8；`timeout` 默认 60 秒；`connect_timeout` 默认 4 秒。

直接给 MCP server 发调用示例（DSH 中的 `params.name` 要加 `mcp__sprinkler__` 前缀）：

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "cpu_perf_query",
    "arguments": {
      "targets": [{"host": "10.0.0.1", "user": "root", "password": "***"}],
      "parallel": 2
    }
  }
}
```

返回结果包含 `structuredContent` 和文本版 JSON。`structuredContent` 就是
`RunResult.to_dict()`，主要字段：

```json
{
  "feature": "cpu_perf_query",
  "ok": true,
  "data": {},
  "targets": [],
  "errors": [],
  "log_dir": null
}
```

`targets` 是每条命令的执行结果，含 `ok`、`rc`、`stdout`、`stderr`、`error_type`、
`elapsed` 等；功能自己的分析结果放在 `data`。`isError` 在 `ok=false` 时为 true。

## 6. 超时与安全

- **flops 的超时**：CLI 的 `flops` 默认请求超时是 660 秒，但当前 MCP adapter 不传
  `timeout` 时默认 60 秒。通过 MCP 调用 `flops` 时要传
  `"timeout": 660`，并确保 profile 的 `toolCallTimeoutMs` 大于它（示例配置给了
  900000 毫秒）。这是当前实现的已知限制。
- `stop_firewall` 传入 `options.stop=true` 会实际执行停止/禁用防火墙命令；
  `npu_resource_kill` 会实际发送 `kill -9`。调用前确认目标。
- MCP 工具调用参数会进入会话历史。不要在不信任的会话中填写明文 SSH 密码；优先使用
  本机 SSH key / agent，或限制 profile 与日志的访问。
- `config_hugepage` 需要写 `/proc/sys/vm/nr_hugepages` 的权限；写失败会尝试
  `sudo -n`，不会等待交互密码。

## 7. 当前暴露的 39 个功能及 options

`tools/list` 中的每个工具现在都有针对该功能的中文 `description`；
`options` 下的字段也带 `type`/`enum`/`default` 和说明，`targets` 字段有
host/port/user/password/name/kind 的语义说明。Agent 可以直接按返回的 schema 构造调用。

| 功能 | options |
| --- | --- |
| `cpu_perf_query` | 无 |
| `check_board_id` | `ranks`: 编号数组（如 `[0,1]`）或范围字符串（如 `"0-1"`） |
| `flops` | `dmi_type`：`mxfp4`/`fp8` 等；`rank`：范围字符串；`target`：算力告警阈值；`driver_path`、`cann_path`、`dmi_path`：环境脚本路径 |
| `npu_resource_check` | 无 |
| `npu_resource_kill` | 无 |
| `device_online` | `expected_count`：期望卡数；`namespace_node_path`：namespace 文件路径 |
| `cluster_eth` | 无 |
| `config_hugepage` | `hugepages_count`：目标页数；`nr_hugepages_path`、`meminfo_path`：文件路径 |
| `stop_firewall` | `stop`：布尔值，`true` 表示检查后执行关闭命令 |
| `cpu_os_connect` | `commands`：字符串数组，按顺序在目标 CPU OS 上执行 |
| `cpu_bmc_connect` 等其余 11 个 connect 工具 | `commands`：字符串数组；目标连接类型由工具名决定（BMC、1213、SFU COM、RoCE、SMN、5808 等），**仅支持远端目标** |
| `npu_os_connect` | `commands`：字符串数组；按 `-rank`（默认 0-7）登录本机或远端 NPU OS 执行 |
| `*_smn_connect`（6 个） | `command`：串口命令字符串；`indexes`：槽位编号数组或范围；`targets` 必须是远端 PodManager |
| `check_version` | 无；对 `-ip`/xlsx 中的 CPU/NPU/SFU/RoCE BMC 目标执行版本查询，仅支持远端 BMC |
| `ssh_check` | 无；按每个 target 的 `kind` 选择 SSH/Telnet/BMC 连接器做连通性验证，仅支持远端 |
| `ping_check` | `rank`、`mode`（可省略）、`same_plane`、`pair_spec`、`xboard_pair_spec`、`link_mode`、`d2d_mode`、`d2d_main`、`server_rank`、`remote_plan`；`targets` 缺省表示本地，远端目标必须是 CPU OS |
| `npu_ip` | 同 `pairs` 的规划 options；固定使用 h2d 模式，可用本地或远端 CPU OS 目标 |
| `pairs` | `mode`、`rank`、`pair_spec`、`xboard_pair_spec`、`link_mode`、`same_plane`、`d2d_mode`、`d2d_main`、`server_rank`、`remote_plan` |
| `execute_npu` | `command_file`：命令集路径；缺省时非交互环境会直接失败。当前仅支持本地 CPU OS 目标 |
| `pn_check` | `rank`、`udie`（0/1）、`port_mode`（x2/x4）、`pn_ports`；当前仅支持本地 CPU OS 目标 |
| `no_pass` | `hwpw`、`rtpw`、`showpw`、`jobs`；配置本机到本地 NPU 的 SSH 免密，仅支持本地目标 |
| `cluster_nopass` | `all_p2p`、`fix_pub`、`node`；在请求 targets 上配置 SSH 免密及验证，仅支持远端 CPU OS 目标 |
| `urma_bandwidth` | `urma_bandwidth` 位置参数数组，以及 `mode`、`rank`、`pair_spec`、`xboard_pair_spec`、`link_mode`、`d2d_mode`、`d2d_main`、`server_rank`、`urma_mode`、`urma_opts`、`duration`、`port_offset`、`numactl_m`、`single`、`machine_type`、`macros`、`bond_ip_map`、`uboe_port`、`uboe_opts`、`remote_plan` 等；targets 可为本地或远端 CPU OS |
| `urma_cmd` | 使用与 `urma_bandwidth` 相同的规划 options（不含 `urma_bandwidth` 位置参数）；生成并返回 URMA 命令计划，targets 可为本地或远端 CPU OS |

`urma_bandwidth` / `urma_cmd` / `pairs` / `ping_check` 的 targets 语义：
省略或为空为本地单机模式；提供远端 CPU OS targets 时为控制机模式，每台 target
各自用自己的 inventory 做本机单机规划/执行，不再把控制机当 server、对端当 client。
`-mode uboe-xboard` 已从这些 URMA 工具移除，提示使用 `-cluster-bw`（当前暂不支持）。

未迁移的功能目前没有 MCP 工具；不要通过修改 `mcp_adapter.py` 之外的方式伪造入口。
后续每迁移一个功能，要先注册到 `sprinkler/execution.py` 的 `_FEATURE_MODULES`，再确认
`tools/list` 出现对应名称。

## 8. 排障

| 现象 | 排查 |
| --- | --- |
| `ModuleNotFoundError: telnetlib3/paramiko` | 用运行 MCP 的那个绝对 Python 执行 `pip install -e .`；确认 `python -c "import sprinkler.mcp_server"` |
| DSH 里没有 `mcp__sprinkler__*` 工具 | 检查 profile 的 `cordis.patch.yml`、绝对路径、`cwd`；直接跑第 4 节的 JSON-RPC；查看 DSH 日志；重启或新开会话 |
| 有工具但工具调用报错 | 确认 `params.name` 用的是原始名（直接 JSON-RPC）或带 `mcp__sprinkler__` 前缀（DSH）；检查 targets/options 字段 |
| 工具在 60 秒左右超时 | 在调用参数里传 `timeout`，并增大 profile 的 `toolCallTimeoutMs` |
| 配置后其他 MCP server 消失 | `servers` map 被覆盖了；把所有已有 server 一起写回，或改用 DSH Settings 增量编辑 |
| 本机模式连接失败 | 省略 `targets` 才是本地；本地模式不要传 user/password。传了远端参数但 IP 不可用会按 SSH 处理 |

## 9. 给 Agent 的配置步骤

1. 确认 `$DSH_PROFILE_DIR` 和其中的 `cordis.patch.yml`；不要改 `cordis.yml`。
2. 确认该 profile 已有 `id: mcp-manager` 的 bundle 行（来自
   `@deepseek-ai/dsh-web-app`），不要在 patch 中写错成别的 id。
3. 确认 `command` 指向的解释器能 `import sprinkler.mcp_server`，路径为绝对路径。
4. 只在 `mcp-manager.config.servers` 下增加/更新 `sprinkler`，保留同 map 下其它 server。
5. 不要复制或打印用户密码；不在非交互场景触发 CLI 的 `input()`/`getpass`。
6. 修改后验证 `tools/list` 有 39 个原始工具名，或在 DSH 新会话确认 39 个
   `mcp__sprinkler__*` 名称。
