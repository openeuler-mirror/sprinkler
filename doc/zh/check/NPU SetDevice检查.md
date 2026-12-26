# NPU SetDevice 检查

> **<span style="font-size:20px;">sprinkler -set-device</span>**

逐卡验证 torch.npu.set_device(i) 能否正常设置并返回当前设备，用于排查驱动、CANN 或设备可见性问题。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -set-device | 必填 | — | 触发检查。 |
| -rank | 选填 | 0-7 | 待检查的 NPU 范围/列表，如 0-7、2,3。 |
| -timeout | 选填 | 60 | 单卡 set_device 超时（秒）。 |
| -conda-env | 选填 | 当前环境 | conda 环境名或路径；指定后在该环境执行检查。 |
| -cann-path | 选填 | /usr/local/Ascend/cann/set_env.sh | CANN set_env.sh 路径，检查前 source。 |

## 示例

```bash
# 默认检查 0-7 号卡
sprinkler -set-device

# 在 conda 环境中执行，并 source 指定的 CANN 环境脚本
sprinkler -set-device -conda-env torch_npu -cann-path /usr/local/Ascend/ascend-toolkit/set_env.sh
```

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

## 结果与判定

- 判定：set_device 成功且 current_device() 与目标卡号一致为 PASS；越界、超时、异常或不一致为 FAIL。
- 退出码：全部通过 0；存在失败 1。
- 日志：sprinkler_logs/npu_set_device/&lt;时间戳&gt;/run.log；失败的卡另输出 NPU&lt;id&gt;.log。
