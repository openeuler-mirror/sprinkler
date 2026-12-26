# URMA 打流（单端口）

> **<span style="font-size:20px;">sprinkler -urma-bandwidth -machine-type a5_server</span>**

-urma-bandwidth 的单端口模式：逐个 NPU 出框口（macro）单独测 URMA 带宽，端口自动从 /etc/hccl_rootinfo.json 发现。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -urma-bandwidth | 必填 | — | 启用 URMA 打流入口。 |
| -machine-type | 必填 | — | 机型：a5_server 或 a6_server；启用单端口打流。 |
| -mode | 选填 | 按 -machine-type 自动匹配 | 手动指定时需与机型匹配（a5_server 对应 xd2d，a6_server 对应 d2d）。 |
| -pair | 选填 | 自动配对 | 自定义**有向**卡对，如 1-2；不传时自动配对全部 NPU。 |
| -udie | 选填 | 自动发现 | NPU udie 编号，取值 0 或 1。 |
| -macros | 选填 | 自动发现 | macro 范围或枚举，如 1-8、1,3,5。 |
| -target | 选填 | 不检查 | 带宽阈值（MB/s），低于该值判失败；<= 0 不检查。 |
| -urma-mode | 选填 | write_bw | 打流模式，支持 write_bw、read_bw、write_lat、read_lat、send_bw、send_lat。 |
| -urma-opts | 选填 | — | 自定义 perftest 参数，指定后整体替换默认值，需加引号。 |
| -duration | 选填 | 30 | 每个阶段的测量时长（秒）。 |
| -port-offset | 选填 | 0 | 端口偏移，多任务并行时用于错开端口。 |
| -numactl-m | 选填 | — | device 侧绑核 NUMA 节点，如 32-39。 |
| -single | 选填 | — | 单向打流，只有 client 侧打印带宽结果。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

**-udie 与 -macros 参数组合**：

| -udie | -macros | 行为 |
|---------|-----------|------|
| 未传 | 未传 | 自动发现所有 udie 和 macro，全量测试 |
| 已传 | 未传 | 使用指定 udie，macro 从 rootinfo 自动填充 |
| 未传 | 已传 | 所有发现的 udie 均使用指定 macro（但不超出 rootinfo 范围） |
| 已传 | 已传 | 强制使用用户指定的值（即使超出 rootinfo 范围，但会 warning 提示） |

默认带宽参数：-R 4096 -T 4096 -C 16384 -p 0 -y -s 16777216 -L -l 256 -Q 256 --tp_aware --ctp -B --hugepage_size 2MB --enable_ipv6

默认时延参数：-n 10 -s 8 -I 128 --tp_aware --priority 0 --enable_ipv6

## 示例

```bash
# A5：从 rootinfo 发现端口并自动配对 NPU（A6 改用 -machine-type a6_server）
sprinkler -urma-bandwidth -machine-type a5_server

# 手动指定卡对与端口：只测 NPU1->NPU2 的 udie 1、macro 1-8
sprinkler -urma-bandwidth -machine-type a5_server -pair 1-2 -udie 1 -macros 1-8
```

## 执行结果样例

**单条结果行**

```text
[X轴D2D NPU1->NPU2] udie=d0 macro=1 ping=PASS flow=PASS client(mean/min/max)=110499.8/109288.8/112579.3[MB/s] server(mean/min/max)=112588.0/110225.1/114366.6[MB/s]
```

## 结果与判定

- 判定：ping 与 flow 分别 PASS/FAIL；指定 -target 时有采样的 client/server 平均带宽都不小于阈值才通过。
- 日志：sprinkler_logs/urma_bandwidth/&lt;时间戳&gt;/；每条结果带 udie、macro 字段。
- 退出码：全部通过 0；存在失败 1；参数或执行异常 2。
