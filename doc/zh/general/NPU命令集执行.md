# NPU 命令集执行

> **<span style="font-size:20px;">sprinkler -execute-npu</span>**

在本机或远程 CPU OS 节点上，对可达的 NPU OS 并行执行命令集文件中的命令，按 NPU 汇总每条命令的执行结果并落盘完整日志。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -execute-npu | 必填 | — | 触发 NPU 命令集执行；可跟文件路径，不传时交互输入。 |
| -rank | 选填 | — | 只执行这些 NPU；不传时探测全部。 |
| -timeout | 选填 | 30 | 单条命令超时时间（秒）；优先于环境变量。 |
| SPRINKLER_EXECUTE_NPU_TIMEOUT | 选填 | 30 | 未指定 -timeout 时的单条命令超时时间（秒）。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](远程目标选择指南.md)。 |

## 示例

```bash
# 在可达 NPU OS 上执行命令集文件（一行一条命令，空行和 # 开头行忽略）
sprinkler -execute-npu /path/to/cmds.txt

# 在远程 CPU OS 节点执行，并限定 NPU 4-7、单条超时 60 秒
sprinkler -execute-npu /path/to/cmds.txt -rank 4-7 -timeout 60 -ip 10.0.0.2 -user root -pwd password
```

## 执行结果样例

**全部成功**

```text
[1/3] 免密探测（ssh -o BatchMode=yes npu0..npu7）
  ✔ 可达 8 台: npu0 npu1 npu2 npu3 npu4 npu5 npu6 npu7

[2/3] 并行执行（每台 NPU 按行执行，单条超时 30s）
  完成。
[3/3] 汇总
  合计: 8 台 NPU / 16 次执行 / 成功 16 / 失败 0
完整日志: .../sprinkler_logs/execute_npu/20261219_120000
```

**部分命令失败**

```text
  [1] ✘ 0.12s  ls /dev/davinci*  (rc=1)
        <stderr 前若干行>
```

## 结果与判定

- 判定：按命令行顺序在每台 NPU 上串行执行，全部成功通过；存在失败或超时判失败。
- 仅探测并执行可达 NPU；全部不可达时提示先执行 sprinkler -no-pass。
- 日志：sprinkler_logs/execute_npu/&lt;时间戳&gt;/（&lt;npuN&gt;.log、summary.txt）。
