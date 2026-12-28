---
name: sprinkler-feature-dev
description: >-
  在 Sprinkler 仓库设计、开发或评审新功能、新命令、子模式和功能参数，或为已有功能补齐本地、远程、MCP 支持时使用。
  根据执行目标和交互要求确定支持范围，接入统一执行链路并验证 CLI 与 MCP 行为。仅编写命令使用文档时使用 sprinkler-doc-guide。
---

# Sprinkler 新功能开发

即使需求只提到 CLI，也要评估本地、远程和 MCP。**本地与远程决定在哪里执行，CLI 与 MCP 决定如何发起请求。** 对适用的组合默认实现并测试，共用同一个业务处理函数。按当前代码核实能力，README 用于记录结果。

## 先确定支持范围

按可独立调用的操作或子模式，写明执行主体、目标类型与数量、输入文件在哪台机器、是否需要交互、会修改什么。给出本地、远程、MCP 三项结论，MCP 注明可用的执行位置。区分“不适用”和“尚未实现”，说明原因和限制。缺少真机时标记为未实机验证，仍要实现适用的路径并用模拟测试覆盖。

| 场景 | 本地 | 远程 | MCP | 参考实现（相对 sprinkler/） |
| --- | --- | --- | --- | --- |
| 每台 CPU OS 独立巡检 | 支持 | 单机和多机逐台执行 | 本地和远程 | auto/base/cpu_perf_query.py |
| 必须连接 BMC 的查询 | 不适用 | 限定 BMC 类型 | 仅远程 | auto/runtime/check/check_version.py |
| 本机与其他主机建立互信 | 不适用 | 要求远程目标 | 仅远程，注明写入范围 | auto/base/cluster_nopass.py |
| 只处理本机交互或文件 | 支持 | 无目标侧工作时拒绝远程 | 能明确传参且允许访问服务端资源时再开放 | 见下文的入口限制 |

- 区分“多台各跑一次”和“多台协同执行”。跨机任务需校验参与节点、角色和拓扑。通过 CPU OS 操作下挂 NPU 时，先确定在哪台 CPU OS 探测设备、执行命令，可参考 `network/execute_npu.py`。
- MCP 的本机是运行 Sprinkler 服务的机器。优先将交互输入改为显式参数。对写配置、停止服务等操作，说明副作用、执行条件和失败处理，有只读检查与实际修改之分时明确区分两者。

## 用一套执行逻辑接入各入口

以下源码路径相对 `sprinkler/`。扩展已有功能时沿用已有 feature 名，检查新选项是否影响已有子模式和默认行为。

```text
CLI  → request_from_args           ┐
                                  ├→ RunRequest → run_feature → handler → RunResult
MCP  → request_from_tool_arguments ┘
```

1. **注册功能。** 在业务模块用 `@register_feature` 注册 `handler(request, run_log=None)`，在 `execution.py` 的 `_FEATURE_MODULES` 增加同名懒加载映射，保证独立启动 MCP 也能发现。显式指定 `target_type`，按需设置 `supports_local`、`connection_type`、`option_names`、`default_timeout`。仅远程设 `supports_local=False`。仅本地或不开放 MCP 时先看下面的入口限制。
2. **接入 CLI。** 在 `arguments.py` 定义参数，在对应分发函数（如 `auto/auto.py:auto_exec`）接入。用 `cli_adapter.request_from_args(args, feature, options=...)` 构造 `RunRequest`，再调 `run_feature`。显式映射业务参数，保留有意义的 `0`、`False` 和未传值的区别。CLI 负责日志、展示与退出码。沿调用链检查到 `run.py:main`，它只对部分开关返回 `auto_rc`，避免丢失失败码或跳过其他任务。
3. **解析目标。** 常规 CLI 走 `TargetContext.get_run_targets`（`connect/targets/_context.py`）。支持本地的 CPU OS 功能在无远程选择器时默认使用本机，有选择器时按支持范围处理 `-ip`、配置表选择器或远程计划。目标解析失败不得回退本机。特殊多类型目标可用 `TargetContext` 选取后组装同一请求。保留每个 `ConnectionTarget` 的端口、身份与元数据，依据 `is_local` 判断本地，避免按 IP 猜测或拼回命令行。
4. **执行与汇总。** 处理函数从请求读取参数，统一校验必填项、范围、互斥条件和目标类型。优先用 `execute_commands` 或 `create_request_runner`，由 `connect/connection_runner.py` 的连接器执行，传递 `parallel`、`timeout` 和 `connect_timeout`。每个目标命令不同时按目标顺序传二维列表。同一 runner 拒绝混合本地与远程。目标侧文件和环境必须在目标上读取。校验并安全引用命令参数。
5. **返回结果。** 返回可序列化的 `RunResult`，按目标保留明细、错误和必要的日志路径，定义部分失败、缺失结果和业务检查不通过时的 `ok`。不要依赖终端输出或全局 CLI 参数完成判定。日志、异常与结果都要脱敏，`ConnectionTarget.to_dict()` 含密码，不能原样返回。

## MCP 工具与入口限制

- `mcp/adapter.py` 的 `request_from_tool_arguments` 将 `targets`、`options`、`parallel`、`timeout`、`connect_timeout` 转为同一请求。省略 `targets` 或传 `[]` 时，允许本地的工具在服务端执行，仅远程工具应报错。远程使用结构化对象，如 `{"targets":[{"host":"192.0.2.1","port":2222}]}`。调用方可指定 `kind`，功能限定设备种类时须校验。
- 在 `mcp/schemas.py` 补齐 `FEATURE_DESCRIPTIONS`，将工具加入恰好一个 `FEATURE_GROUPS` 分组。每个 `option_names` 项在 `OPTION_SCHEMAS` 中声明类型、约束与语义。该表按参数名全局共享，复用前检查其他工具。默认值和跨字段校验由共享逻辑落实，不能只写在描述里。
- `call_feature_tool` 在 `noninteractive()` 中运行。缺少必要输入时返回明确错误，禁止等待终端输入。保持 stdio 协议输出干净。
- **仅本地**时，当前 `FeatureSpec` 没有 `supports_remote`。显式拒绝远程选择器和远程请求，若开放 MCP，同步限制工具声明和实际调用。不能静默忽略目标。
- **不开放 MCP** 时，默认未分组服务会枚举注册功能，也能直接按名称调用。`mcp/server.py` 仅在指定 `--group` 时按组过滤，省略描述或分组无法禁用工具。可将纯 CLI 操作留在注册表外并复用底层执行组件，或为注册功能显式增加暴露控制，同时限制 `tools/list` 与 `tools/call`，同步调整注册表一致性测试。

## 验收与交付

在 `sprinkler/test/` 为新功能添加专项测试。用 mock 替代真实设备、连接和写操作，保留参数解析、请求构造与业务判定。对支持的组合验证成功和失败，对不支持的组合验证在执行前拒绝。

- CLI 本地验证默认目标和退出码。远程验证目标绑定、多目标部分失败、无效选择器不回退。对同一输入比较 CLI 和 MCP 的有效选项、目标、并发、默认及显式超时，确认参数传到实际执行层。测试显式 `-timeout` 时同步模拟 `sys.argv`，`cli_adapter.option_passed` 从中判断参数是否出现。
- MCP 验证默认服务与指定分组的 `tools/list`、`tools/call`，覆盖省略目标、空数组、显式目标、无效选项和非交互失败。核对 `structuredContent.ok` 与 `isError` 相反。新增工具时更新 `test_unified_execution.py` 的预期集合和受影响的分组断言，保留一致性检查。
- 在仓库根目录运行相关专项测试及以下公共回归。

```bash
python -m unittest sprinkler.test.test_unified_execution sprinkler.test.test_request_wiring \
  sprinkler.test.test_mcp_adapter sprinkler.test.test_mcp_server
```

按 [sprinkler-doc-guide](../sprinkler-doc-guide/SKILL.md) 更新 `doc/zh/` 和 README「常用命令」三列。交付时列出实际支持范围、限制、已运行测试和未验证的设备场景。
