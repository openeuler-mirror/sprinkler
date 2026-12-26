# CPU 高性能配置检查

> **<span style="font-size:20px;">sprinkler -cpu-perf-query</span>**

只读查询本机或远程 CPU OS 节点的 CPU 高性能调频配置。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -cpu-perf-query | 必填 | — | 触发查询。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |
| -parallel | 选填 | 8 | 节点并发查询数。 |

## 示例

```bash
# 查询本机
sprinkler -cpu-perf-query

# 查询远程 CPU OS 节点
sprinkler -cpu-perf-query -ip 10.0.0.2,10.0.0.3 -user root -pwd password
```

## 执行结果样例

**本机检查**

节点：node1

高性能调频配置：已开启

| 检查维度 | 结果 | 当前值 | 预期值 | 详情 |
| --- | --- | --- | --- | --- |
| CPU 硬件频率 | 参考 | CPU0：2299MHz<br>CPU1：2299MHz | CPU0：2300MHz<br>CPU1：2300MHz | CPU0：低于标称频率 1 MHz<br>CPU1：低于标称频率 1 MHz |
| CPU 当前调频策略 | 通过 | performance | performance | 当前频率：2.30 GHz |
| 在线 CPU 调频策略 | 通过 | 2/2 符合 | 全部为 performance | 已读取的在线 CPU 均符合 |

## 结果与判定

- 判定：当前 governor 及全部在线 CPU 均为 performance 时通过；CPU 频率仅作参考，不影响判定。
- 日志：sprinkler_logs/CPU-perf-query/&lt;时间戳&gt;/run.log。
