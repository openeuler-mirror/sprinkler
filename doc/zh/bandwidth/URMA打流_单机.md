# URMA 打流（单机）

> **<span style="font-size:20px;">sprinkler -urma-bandwidth</span>**

在本机或远程 CPU OS 节点上，通过 urma_perftest 测试 CPU↔NPU、NPU↔NPU 的 URMA 带宽/时延。

相关模式：[URMA 打流（UBOE）](URMA打流_UBOE.md)（-mode uboe）、[URMA 打流（单端口）](URMA打流_单端口.md)（-machine-type）。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -urma-bandwidth | 必填 | — | 启用 URMA 打流入口。 |
| -mode | 选填 | h2d,d2h,d2d | 可选 h2d、d2h、d2d、xd2d（CLOS 口）、ubg（UBG 口）；仅 h2d/d2h/d2d 可逗号组合，xd2d、ubg 需单独使用。 |
| -rank | 选填 | 0-7 | NPU rank 范围，支持 0-7、0,2,4、0-3,6。 |
| -pair | 选填 | — | 自定义 D2D 卡对，如 0-1,2-3。 |
| -d2d-mode | 选填 | many-to-one | 配对方式：many-to-one（多打一）、one-to-many（一打多）、alltoall（全互打）。 |
| -d2d-main | 选填 | -rank 0-7 时为 NPU0 | D2D 模式的中心卡。 |
| -udie | 选填 | udie0、udie1 都测 | NPU udie 编号，取值 0 或 1；不传时 udie0、udie1 全选。 |
| -single | 选填 | — | 单向打流，只有 client 侧打印带宽结果。 |
| -urma-mode | 选填 | write_bw | 打流模式，支持 write_bw、read_bw、write_lat、read_lat、send_bw、send_lat。 |
| -urma-opts | 选填 | — | 自定义 perftest 参数，指定后整体替换默认值，需加引号。 |
| -duration | 选填 | 30 | 打流持续时长（秒）。 |
| -port-offset | 选填 | 0 | 打流端口偏移量，多任务并行时用于错开端口。 |
| -numactl-m | 选填 | — | device 侧绑核 NUMA 节点，如 32-39。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

默认带宽参数：

```text
-R 4096 -T 4096 -C 16384 -p 0 -y -s 16777216 -L -l 256 -Q 256 --tp_aware --ctp -B --hugepage_size 2MB --enable_ipv6
```

默认时延参数：

```text
-n 10 -s 8 -I 128 --tp_aware --priority 0 --enable_ipv6
```

## 示例

```bash
# 本机常规打流：h2d / d2h / d2d
sprinkler -urma-bandwidth

# xd2d 跨板打流，只测 U1（udie 1）
sprinkler -urma-bandwidth -mode xd2d -rank 0-7 -udie 1

# D2D 全互打
sprinkler -urma-bandwidth -mode d2d -d2d-mode alltoall

# 多对一组对：client 5/6/7 → server 4
sprinkler -urma-bandwidth -mode d2d -rank 4-7 -d2d-main 4
```

## 执行结果样例

**单条结果行示例**

```text
[X轴D2D NPU0->NPU1] ping=PASS flow=PASS client(mean/min/max)=110499.8/109288.8/112579.3[MB/s] server(mean/min/max)=112588.0/110225.1/114366.6[MB/s]
```

- [X轴D2D NPU0->NPU1]：打流场景与卡对（client NPU0 → server NPU1）
- client / server(mean/min/max)：两侧带宽的均值 / 最小值 / 最大值（MB/s）；时延模式显示 avg/min/median/max

**结果文件**

```text
sprinkler_logs/urma_bandwidth/<时间戳>/
├── results.json
├── results.csv
├── results.xlsx
└── streams/        # 每个 pair 的原始输出
```

## 结果与判定

- 判定：ping 与 flow 分别 PASS/FAIL；无法映射拓扑的 pair 跳过，ping 不通计失败。
- 退出码：全部通过 0；存在失败 1；参数或执行异常 2。
