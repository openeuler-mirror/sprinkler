# URMA 打流（跨机）

> **<span style="font-size:20px;">sprinkler -cluster-bw 0-7 -mode xd2d -ip 10.0.0.2 -user root -pwd password</span>**

跨机测试 NPU→NPU 打流：-mode xd2d 走出框口 U0/U1，-mode ubg 走 UBG L2。本机为 server，远程 CPU OS 为 client，默认双向打流。单机用 -urma-bandwidth，跨机用 -cluster-bw。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -cluster-bw | 必填 | — | 跨机打流入口，如 -cluster-bw 0-7。 |
| -server-rank | 必填 | — | 本机 server 侧 rank，也可直接写在 -cluster-bw 后。 |
| -mode | 必填 | — | xd2d（CLOS 口）或 ubg（UBG 口）。 |
| -rank | 选填 | 0-7 | 对端 client 卡范围，支持 0-7、0,2,4、0-3,6。 |
| -xboard-pair | 选填 | — | 显式 client-server rank 对，如 0-1,2-3。 |
| -same-plane | 选填 | — | 按相同 rank 配对（client rank = server rank）。 |
| -d2d-mode | 选填 | many-to-one | 配对方式，默认 many-to-one；全互打用 alltoall。 |
| -udie | 选填 | udie0、udie1 都测 | NPU udie 编号，取值 0 或 1，仅 xd2d 使用；不传时 udie0、udie1 全选。 |
| -urma-mode | 选填 | write_bw | 打流模式，支持 write_bw、read_bw、write_lat、read_lat、send_bw、send_lat。 |
| -urma-opts | 选填 | — | 自定义 perftest 参数，指定后整体替换默认值，需加引号。 |
| -duration | 选填 | 30 | 打流持续时长（秒）。 |
| -port-offset | 选填 | 0 | 打流端口偏移量，多任务并行时用于错开端口。 |
| -numactl-m | 选填 | — | device 侧绑核 NUMA 节点，如 32-39。 |
| -single | 选填 | — | 单向打流，只有 client 侧打印带宽结果。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 必填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

## 示例

```bash
# 本机 0-7 作 server，10.0.0.2 作 client，测出框口 U0/U1 带宽
sprinkler -cluster-bw 0-7 -mode xd2d -ip 10.0.0.2

# 通过配置表选择对端：读取 ~/.sprinkler/superpod_0.xlsx（超节点 0、第 2 个页签、节点 0-7）
sprinkler -cluster-bw 0-7 -mode xd2d -node "{s0:[c1:0-7]}"
```

## 执行结果样例

**结果文件**

```text
sprinkler_logs/cluster_bw/<时间戳>/
├── results.json
├── results.csv
├── results.xlsx
└── streams/        # 每个 pair 的原始输出
```

## 结果与判定

- 判定：比较 client/server 两侧带宽均值（或时延），ping 与 flow 分别判定；缺少 EID 或拓扑映射的 pair 跳过，ping 不通计失败。
- 默认多对一：对端 client 卡 → 本机同一张 server 卡；alltoall / same-plane / xboard-pair 用于调整组对。
- 退出码：全部通过 0；存在失败 1；参数或执行异常 2。
