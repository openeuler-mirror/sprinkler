# CPU 大页内存配置

> **<span style="font-size:20px;">sprinkler -cpu-hugepage</span>**

在本机或远程 CPU OS 节点上配置 CPU HugePages 大页内存，URMA 的 h2d / d2h 打流前也会自动检查并配置大页。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -cpu-hugepage | 必填 | — | 触发 CPU 大页内存配置（本机或远程目标）。 |
| HUGEPAGES_COUNT | 选填 | 8192 | 目标大页数，通过环境变量设置。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

## 示例

```bash
# 本机配置大页（默认 8192 页）
sprinkler -cpu-hugepage

# 在远程 CPU OS 节点执行
sprinkler -cpu-hugepage -ip 10.0.0.2,10.0.0.3 -user root -pwd password
```

## 执行结果样例

**已满足目标值（跳过配置）**

```text
大页内存已配置: nr_hugepages = 8192 (>= 8192)，跳过配置
========================================
```

**配置成功**

```text
配置前内存信息:
  MemTotal: ...
  HugePages_Total: 0
设置大页数量: 8192
大页内存配置成功: 8192 页
配置后内存信息:
  HugePages_Total: 8192
验证通过: nr_hugepages = 8192
========================================
CPU大页内存配置完成
```

**配置失败**

```text
大页内存配置失败: ...
========================================
CPU大页内存配置失败
```

## 结果与判定

- 判定：当前页数 &gt;= 目标值时跳过并判通过；写入后 /proc/meminfo 中 nr_hugepages 等于目标值判通过，否则失败。
- 日志：sprinkler_logs/config_hugepage/&lt;时间戳&gt;/run.log。
