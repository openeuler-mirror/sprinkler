# URMA 打流（UBOE）

> **<span style="font-size:20px;">sprinkler -urma-bandwidth -mode uboe</span>**

-urma-bandwidth 的 UBOE 模式：在本机或远程 CPU OS 节点上，在 NPU 之间通过 UBOE 打流并统计带宽/时延。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -urma-bandwidth | 必填 | — | 启用 URMA 打流入口。 |
| -mode | 必填 | — | 必须为 uboe，不能与其它场景组合。 |
| -rank | 选填 | 0-7 | 参与打流的 NPU 编号，支持 0-7、0,2,4。 |
| -pair | 选填 | — | 自定义**有向**卡对，如 0-1；指定后忽略 -rank、-d2d-mode、-d2d-main。 |
| -d2d-mode | 选填 | many-to-one | 配对方式：many-to-one（多对一）、one-to-many（一对多）、alltoall（全互打）。 |
| -d2d-main | 选填 | rank 列表第一个，0-7 时为 NPU0 | 中心卡；many-to-one 的汇集点 / one-to-many 的发送点。 |
| -single | 选填 | — | 从 -uboe-opts 中去掉 -B，改为单向打流。 |
| -urma-mode | 选填 | write_bw | 打流模式，支持 write_bw、read_bw、write_lat、read_lat、send_bw、send_lat。 |
| -duration | 选填 | 30 | 每个阶段的测量时长（秒）。 |
| -bond-ip | 选填 | 自动发现 | 覆盖卡的 UBOE IP，格式 rank=ip，如 0=10.10.25.2。 |
| -uboe-port | 选填 | 62600 | perftest 起始端口，按 pair 递增，范围 1-65535。 |
| -uboe-opts | 选填 | — | 自定义 perftest 参数，指定后整体替换默认值，需整体加引号。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

默认 UBOE 带宽参数：-s 67108864 --tp_aware --hugepage_size 2MB --dscp 33 -y

默认 UBOE 时延参数：-n 10 -s 8 -I 128 --tp_aware --priority 0

## 示例

```bash
# 本机 0-7 号卡之间 UBOE 打流
sprinkler -urma-bandwidth -mode uboe -rank 0-7

# 只做环境预检，不打流
sprinkler -uboe-env-check -rank 0-7
```

## 执行结果样例

**单条结果行**

```text
[UBOE打流 NPU0->NPU1] ping=PASS flow=PASS client(mean/min/max)=110499.8/109288.8/112579.3[MB/s] server(mean/min/max)=112588.0/110225.1/114366.6[MB/s]
```

**环境预检输出**（-uboe-env-check）

```text
npu0 iface=ethc0d1e3 bond_ip=10.10.25.2
npu1 iface=ethc0d1e4 bond_ip=10.10.32.2
```

## 结果与判定

- 预检：网卡或 bond ip 缺失、ping 不通的 pair 判失败（ping=FAIL），不进入打流。
- 判定：ping 与 flow 分别 PASS/FAIL；命令成功且获取到有效带宽/时延采样时 flow=PASS。
- 日志：sprinkler_logs/urma_bandwidth/&lt;时间戳&gt;/；预检：sprinkler_logs/uboe_env/&lt;时间戳&gt;/。
- 退出码：全部通过 0；存在失败 1；参数或执行异常 2。
