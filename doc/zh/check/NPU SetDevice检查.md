# NPU SetDevice 检查

> **<span style="font-size:20px;">sprinkler -set-device</span>**
>
> **<span style="font-size:20px;">sprinkler -set-device -conda-env torch_npu -rank 2,3</span>**（指定 conda 环境与卡号）

逐卡验证 `torch.npu.set_device(i)` 能否正常设置并返回当前设备，用于排查驱动、CANN 或设备可见性问题。

## 示例

### 1. 使用当前环境检查

```bash
# 使用当前 Python/CANN 环境，检查默认 0-7 号卡
sprinkler -set-device

# 只检查 2、3 号卡，单卡超时 30 秒
sprinkler -set-device -rank 2,3 -timeout 30
```

### 2. 指定 conda 环境

```bash
# 指定 conda 环境名
sprinkler -set-device -conda-env torch_npu

# 指定 conda 环境路径
sprinkler -set-device -conda-env /opt/conda/envs/torch_npu
```

### 3. 指定 CANN 环境脚本

```bash
# 执行前自动 source 指定的 set_env.sh
sprinkler -set-device -cann-path /usr/local/Ascend/ascend-toolkit/set_env.sh
```

### 4. 同时指定 conda 与 CANN

```bash
# 在 conda 环境中执行，并 source CANN 环境脚本
sprinkler -set-device -conda-env torch_npu \
  -cann-path /usr/local/Ascend/ascend-toolkit/set_env.sh
```

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-set-device` | — | 触发检查 |
| `-rank` | `0-7` | 待检查的 NPU 范围/列表，如 `0-7`、`2,3` |
| `-timeout` | `60` | 单卡 `set_device` 超时（秒） |
| `-conda-env` | 使用当前 Python 环境 | conda 环境名或路径；指定后在该环境子进程中重跑检查 |
| `-cann-path` | `/usr/local/Ascend/cann/set_env.sh` | CANN `set_env.sh` 路径，检查前 source |

## 执行结果样例

**全部通过**

```text
2026-12-12 16:30:00 | INFO  | npu_set_device | 开始测试 torch.npu.set_device()
2026-12-12 16:30:00 | INFO  | npu_set_device | NPU可用，设备数量: 8
2026-12-12 16:30:00 | INFO  | npu_set_device | rank=0-7 devices=0,1,2,3,4,5,6,7 timeout=60s
2026-12-12 16:30:01 | PASS  | npu_set_device | npu 0 set device设置成功
...
2026-12-12 16:30:03 | INFO  | npu_set_device | 设备测试完成，总用时: 2.3秒
2026-12-12 16:30:03 | PASS  | npu_set_device | SetDevice PASS
2026-12-12 16:30:03 | INFO  | npu_set_device | 结果日志: .../sprinkler_logs/npu_set_device/20261212_163000/run.log
```

**存在失败**

```text
2026-12-12 16:30:02 | FAIL  | npu_set_device | npu 3 set device失败: ...
2026-12-12 16:30:03 | FAIL  | npu_set_device | SetDevice: 7/8
2026-12-12 16:30:03 | INFO  | npu_set_device | 结果日志: .../sprinkler_logs/npu_set_device/20261212_163000/run.log
```

## 采集与判定

1. 需要时激活 `-conda-env` 环境并 source `-cann-path`，在子进程中重新执行检查；
2. 导入 `torch` / `torch_npu`，检查 `torch.npu.is_available()`；
3. 对 `-rank` 指定的每张卡启动子进程，执行 `torch.npu.set_device(id)`，并校验 `current_device() == id`（单卡超时由 `-timeout` 控制）；
4. 日志和每张卡的运行结果写入 `sprinkler_logs/npu_set_device/<时间戳>/run.log`，失败的卡另将该卡子进程的完整输出（含 stdout/stderr）写入同目录的 `NPU<id>.log`，成功的卡不生成卡日志；
5. `set_device` 成功且设备号一致为 `PASS`；设备号越界、超时、异常或设备不一致为 `FAIL`；全部通过返回 `0`，存在失败返回 `1`。

## 注意事项

- 在 NPU 宿主机（CPU OS）本机执行；需已安装 `torch` / `torch_npu`、驱动正常（可用 `npu-smi info` 确认），并已加载 CANN 环境（或用 `-cann-path` 指定）。
- 默认检查 `0-7` 号卡，4 卡机器请用 `-rank 0-3`。
