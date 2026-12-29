# PTA 算子测试（单机）

> **<span style="font-size:20px;">sprinkler -pta-test</span>**

在本机或远程 CPU OS 节点运行单机 PTA 算子测试，验证 NPU 算力、通信与设备状态。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -pta-test | 必填 | — | 触发单机 PTA 测试。 |
| -op-type | 选填 | alltoall | 测试类型，可选 allreduce / alltoall / gpt。 |
| -rank | 选填 | — | NPU 设备列表，如 0-3,6,7。 |
| -nproc-per-node | 选填 | 0（自动） | 每节点进程数，-rank 优先。 |
| -timeout | 选填 | 60 | 测试超时时间（秒）。 |
| -master-port | 选填 | 20022 | torchrun master 端口。 |
| -conda-env | 选填 | — | 已安装 torch、torch_npu 的 conda 环境名或路径，在该环境中检测 NPU 并执行 torchrun。 |
| -cann-path | 选填 | /usr/local/Ascend/cann/set_env.sh | 执行前 source 的 CANN set_env.sh 路径。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |
| -parallel | 选填 | 8 | 远程模式下节点间并发数。 |

**参数优先级**：-rank > -nproc-per-node > 自动检测 NPU 数量。

## 示例

```bash
# 使用全部 NPU 设备运行 GPT 测试
sprinkler -pta-test -op-type gpt

# 指定设备、超时与端口
sprinkler -pta-test -op-type gpt -rank 0-3,6,7 -timeout 120 -master-port 29500

# 指定 conda 环境与 CANN 环境脚本
sprinkler -pta-test -op-type gpt -conda-env torch_npu -cann-path /usr/local/Ascend/cann/set_env.sh

# 远程节点执行
sprinkler -pta-test -op-type gpt -ip 10.0.0.2 -user root -pwd password
```

## 执行结果样例

```text
======================================
PTA测试配置
======================================
测试类型:   gpt
节点数量:   1
总进程数:   4
主节点:     192.168.1.100:20022
超时时间:   60s
--------------------------------------
  [主节点] (进程数4):
    ENV: (无)
    CMD: python3 -m torch.distributed.run --master_addr=192.168.1.100 --master_port=20022 --nnodes=1 --node_rank=0 --nproc_per_node=4 test_gpt.py --rank 0,2,4,5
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
```

## 结果与判定

- 每个设备输出一行结果（耗时、频率、温度、功率），按设备 ID 排序展示。
- 日志：sprinkler_logs/pta_test/&lt;时间戳&gt;/run.log。

## 常见问题

### 提示 torch_npu 缺失或 libhccl.so 加载失败

系统 Python 未配置 CANN 环境时会出现该错误，请先 source CANN set_env.sh，并通过 -conda-env 指定已安装 torch、torch_npu 的环境。
