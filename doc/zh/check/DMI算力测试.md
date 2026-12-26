# DMI 算力测试

> **<span style="font-size:20px;">sprinkler -flops</span>**

在本机或远程 CPU OS 节点上，对每张 NPU 并行执行 ascend-dmi 算力测试，汇总算力、执行次数、耗时和功耗。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -flops / --flops | 必填 | — | 触发 DMI 算力测试。 |
| -cann-path | 选填 | /usr/local/Ascend/ascend-toolkit/latest/set_env.sh | 自定义 CANN set_env.sh。 |
| -dmi-path | 选填 | /usr/local/Ascend/toolbox/set_env.sh | 自定义 toolbox set_env.sh（提供 ascend-dmi）。 |
| -rank | 选填 | 全部探测到的卡 | 待测 NPU 卡号，支持范围、列表及混合写法；不指定时检测全部卡。 |
| -type | 选填 | mxfp4 | 算力类型：hif4、hif8、hf32、mxfp4、fp8、bf16、int8、mxfp8、fp16、fp32。 |
| -target | 选填 | 不启用 | 算力告警阈值，低于该值时标记 WARN。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |
| -parallel | 选填 | 8 | 远程模式下节点间并发数。 |

## 示例

```bash
# 本机全部卡（默认 mxfp4）
sprinkler -flops

# 指定卡、算力类型与告警阈值
sprinkler -flops -rank 0-3,6,7 -type int8 -target 3000
```

## 执行结果样例

```text
2026-12-16 01:00:00 | INFO  | flops | 开始 FLOPS 检测 (ascend-dmi -f -t mxfp4)
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
2026-12-16 01:00:10 | INFO  | flops | | Device | Execute Times | Duration(ms) | TFLOPS@MXFP4 | Power(W) |
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
2026-12-16 01:00:10 | INFO  | flops | | 0      | 1,152,000,000 | 3892.476     | 1234.567     | 812.8    |
2026-12-16 01:00:10 | INFO  | flops | | 1      | 1,152,000,000 | 3893.102     | 1234.361     | 810.2    |
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
```

```text
2026-12-16 01:00:10 | WARN  | flops | | 5      | 1,152,000,000 | 3892.476     | 4200.000     | 6553.5   |
2026-12-16 01:00:10 | FAIL  | flops | NPU Card 5 执行失败 (rc=2): device busy
2026-12-16 01:00:10 | FAIL  | flops | NPU Card 6 执行成功但未解析到有效结果: 未找到 DMI 表头（输出格式可能不符）
```

## 结果与判定

- 结果：每张卡输出执行次数、耗时、算力、功耗；远程模式按目标顺序输出“节点：&lt;名称&gt;”+ 表格。
- 告警（仅日志级别 WARN，不影响退出码）：Power(W) = 6553.5，或显式指定 -target 时算力值严格小于阈值。
- 退出码：全部卡成功 0；任一节点/卡执行或解析失败 1。
- 日志：&lt;代码仓库&gt;/sprinkler_logs/flops/&lt;时间戳&gt;/（run.log、results.json、results.csv）。
