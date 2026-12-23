# BIOS 高性能配置检查

> **<span style="font-size:20px;">sprinkler -bios-inspect -ip BMC_IP -user Administrator</span>**

只读巡检 CPU BMC 上的 BIOS 高性能相关配置：通过 BMC Redfish 接口读取 BIOS 当前属性值和 BMC 菜单路径，以表格展示。本命令不修改 BIOS，也不判断当前值是否符合预期。

## 示例

### 1. 单台 BMC

```bash
sprinkler -bios-inspect -ip BMC_IP -user Administrator -pwd '密码'
```

将 `BMC_IP` 和密码替换为实际值。单台且不传 `-pwd` 时，交互终端会隐藏式提示输入一次密码。命令行密码可能出现在进程信息或 shell 历史中，建议优先使用交互式输入。

### 2. 批量：按超节点和柜号

凭据来自 xlsx 集群信息表：

```bash
sprinkler -bios-inspect -sp 0 -ca 1
```

### 3. 批量：显式节点列表

```bash
# IP 规格：分号分隔 IP、用户名和密码，支持逐台或共享凭据
sprinkler -bios-inspect -node 'ip1,ip2;user1,user2;pwd1,pwd2'

# 结构化字典格式：凭据来自 xlsx 集群信息表
sprinkler -bios-inspect -node '{s0:[c0:0-7,c1:0-6,c2:01245]}'
```

使用 `-sp`、`-ca`、`-xlsx` 或结构化 `-node` 时，BMC 账号密码来自配置表格；不应再传 `-user` 或 `-pwd`。代码会拒绝非默认用户名或非空密码，以防凭据被静默忽略。

### 4. 筛选巡检项

巡检项可通过[白名单](../../../sprinkler/config/bios_whitelist.json)配置。不指定筛选条件时，默认巡检 `enabled=true` 的条目；当前默认仅启用 `PowerPolicy`。

```bash
# 默认巡检项
sprinkler -bios-inspect -ip BMC_IP -user Administrator

# 按逻辑名或别名精确筛选，多个名称用 | 分隔
sprinkler -bios-inspect -node 'ip1,ip2;user1,user2;pwd1,pwd2' -bios-whitelist 'PowerPolicy|ConfigTDP'

# 查询以下列出的全部白名单项
sprinkler -bios-inspect -node 'ip1,ip2;user1,user2;pwd1,pwd2' -bios-whitelist 'PowerPolicy|ConfigTDP|SMT2En|TurboMode|CStateEn|UncoreBoostEn|CPUPrefetchConfig|AdaptivePrefetch|HiBoostEn|HiBoostProfile|HiBoostFreqSelect|DemtMode|DemtProfile|LPIEn|IoBypassLlcEn|UFSEn|BenchMarkSelection|StaticTurbo|FreqSelect|VTdSupport|ATS|AcsEnable|InterruptRemap|PassThroughDMA|DDRFreqLimit|MemoryFrequency|MemoryInterleave|DdrRefreshRate|DdrRefreshSupport|PatrolScrub|NumaNodePerSocket|SupportSmmu|PCIeSRIOVSupport|PCIeARISupport|PCIeASPM'
```

筛选不区分大小写，按名称或别名精确匹配，不支持子串和分类名。上面的全量示例仅覆盖列出的白名单项，并非 BMC 返回的所有 BIOS 属性。

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-bios-inspect` | — | 触发 BIOS 只读巡检 |
| `-bios-whitelist KEYS` | 白名单中启用的条目 | 按名称或别名筛选，多个用 `|` 分隔，需对整个参数值加引号 |
| `-bios-system-id` | `1` | Redfish System ID |
| `-bios-timeout` | `20` 秒 | 单次 Redfish 请求超时 |
| `-parallel` | `8` | 集群巡检并发数 |
| `-ip` / `-node` / `-sp` / `-ca` / `-xlsx` | — | 选择巡检目标；`-ip` 和 `-node` 优先 |

## 执行结果样例

以下为示意数据，实际属性值和路径取决于设备与固件：

| 属性名 | 配置项 | 当前值 | 配置项路径 |
| --- | --- | --- | --- |
| 电源策略 | PowerPolicy | Performance | AdvancedMenu->PowerAndPerformanceConfiguration->Power Policy |
