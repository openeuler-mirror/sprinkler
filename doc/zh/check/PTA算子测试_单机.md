# PTA 算子测试（单机）

> **<span style="font-size:20px;">sprinkler -pta-test -op-type gpt</span>**
>
> **<span style="font-size:20px;">sprinkler -pta-test -op-type gpt -rank 0,2,4,5</span>**（指定 NPU 设备）

单机模式下运行 GPT-3 风格模型分布式训练测试，验证 NPU 算力、通信与设备状态。

## 示例

### 1. 使用全部 NPU 设备测试

```bash
sprinkler -pta-test -op-type gpt
```

自动检测本机 NPU 设备数量，使用所有设备运行测试。

### 2. 指定 NPU 设备测试

```bash
# 逗号分隔指定设备ID
sprinkler -pta-test -op-type gpt -rank 0,2,4,5

# range格式
sprinkler -pta-test -op-type gpt -rank 0-3

# 混合格式
sprinkler -pta-test -op-type gpt -rank 0-3,6,7
```

`-rank` 指定后，`nproc_per_node` 自动按设备数量推导（如 `-rank 0,2,4,5` → `nproc_per_node=4`）。

### 3. 手动指定进程数（不使用 -rank）

```bash
sprinkler -pta-test -op-type gpt -nproc-per-node 4
```

### 4. 自定义超时与端口

```bash
sprinkler -pta-test -op-type gpt -rank 0,2,4,5 -timeout 120 -master-port 29500
```

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-op-type gpt` | — | 指定测试类型为 GPT |
| `-rank` | 不指定 | NPU 设备 ID 列表，支持逗号分隔（`0,2,4,5`）和 range 格式（`0-3`） |
| `-nproc-per-node` | `0`（自动检测） | 每节点进程数，`-rank` 优先级高于此参数 |
| `-timeout` | `60` | 测试超时时间（秒） |
| `-master-port` | `20022` | torchrun master 端口 |

**参数优先级**：`-rank` > `-nproc-per-node` > 自动检测 NPU 数量。

## 执行结果样例

```text
======================================
PTA集群测试配置
======================================
测试类型:   gpt
节点数量:   1
总进程数:   4
主节点:     192.168.1.100:20022
超时时间:   60s
--------------------------------------
  节点0: local -> 192.168.1.100 进程数4 (本机)
======================================
执行命令: python -m torch.distributed.run --master_addr=192.168.1.100 --master_port=20022 --nnodes=1 --node_rank=0 --nproc_per_node=4 test_gpt.py --rank 0,2,4,5
  ✓ Device 0 设置成功
  ✓ Device 2 设置成功
  ✓ Device 4 设置成功
  ✓ Device 5 设置成功
======================================
GPT测试结果 (按设备ID排序)
+--------+------------+------------+------------+------------+------------+----------+----------+
| 设备ID | 总耗时(s)  | 传输耗时   | 计算耗时   | 核心频率   | 当前频率   | 温度(℃)  | 功率(W)  |
+--------+------------+------------+------------+------------+------------+----------+----------+
|      0 |     8.1234 |     0.2345 |     7.8000 |       1650 |       1650 |       62 |    198.5 |
|      2 |     8.2345 |     0.2456 |     7.9000 |       1650 |       1600 |       64 |    205.3 |
|      4 |     8.1567 |     0.2234 |     7.8500 |       1650 |       1650 |       66 |    222.2 |
|      5 |     8.3456 |     0.2567 |     7.9500 |       1650 |       1620 |       63 |    201.1 |
+--------+------------+------------+------------+------------+------------+----------+----------+
======================================
验证通过
```

## 采集与判定

**模型**：GPT-3 风格 Transformer 解码器（16 层，768 维，12 头），使用随机数据进行前向 + 反向传播训练。

**torchrun 分布式启动**：

```bash
python -m torch.distributed.run \
  --master_addr=<本机IP> --master_port=20022 \
  --nnodes=1 --node_rank=0 --nproc_per_node=<设备数> \
  test_gpt.py [--rank 0,2,4,5]
```

**设备信息采集**：训练过程中，在总步数的半程执行一次 `npu-smi info -t common -i <deviceId>`，采集以下运行时指标：

```bash
npu-smi info -t common -i <deviceId>
# 采集字段：
#   Aicore Freq(MHZ)          → 核心频率
#   Aicore curFreq(MHZ)       → 当前频率
#   Temperature(C)            → 温度
#   NPU Real-time Power(W)    → 功率
```

**结果输出**：每个设备上报 `Device: <id>, 总耗时, 传输耗时, 计算耗时, 核心频率, 当前频率, 温度, 功率`，由 executor 汇总后按设备 ID 排序，以表格形式展示。
