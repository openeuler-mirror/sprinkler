# BIOS 高性能配置检查

> **<span style="font-size:20px;">sprinkler -bios-inspect -ip 10.0.0.2 -user Administrator -pwd password</span>**

只读巡检 CPU BMC 上的 BIOS 高性能相关配置：通过 BMC Redfish 接口读取 BIOS 当前属性值和 BMC 菜单路径，以表格展示。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -bios-inspect | 必填 | — | 触发 BIOS 只读巡检。 |
| -bios-whitelist KEYS | 选填 | 白名单启用项 | 按名称或别名精确筛选（不区分大小写，多个用 \| 分隔），需加引号。 |
| -bios-system-id | 选填 | 1 | Redfish System ID。 |
| -bios-timeout | 选填 | 20 | 单次 Redfish 请求超时（秒）。 |
| -parallel | 选填 | 8 | 集群巡检并发数。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 必填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

## 示例

```bash
# 单台 BMC
sprinkler -bios-inspect -ip 10.0.0.2 -user Administrator -pwd password

# 批量巡检：读取 ~/.sprinkler/superpod_0.xlsx（s0 超节点的 c0/c1 机柜，凭据来自该表）
sprinkler -bios-inspect -node '{s0:[c0:0-7,c1:0-6]}'
```

## 执行结果样例

以下为示意数据，实际属性值和路径取决于设备与固件：

| 属性名 | 配置项 | 当前值 | 配置项路径 |
| --- | --- | --- | --- |
| 电源策略 | PowerPolicy | Performance | AdvancedMenu->PowerAndPerformanceConfiguration->Power Policy |

## 结果与判定

- 只展示当前值，不做期望值比对；注册表读取失败时菜单路径可能缺失（仅告警）。
- 退出码：全部节点查询成功 0；存在节点查询失败 1。
- 日志：sprinkler_logs/bios_inspect/&lt;时间戳&gt;/run.log。
