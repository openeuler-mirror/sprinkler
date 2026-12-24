# NPU 命令集执行

> **<span style="font-size:20px;">sprinkler -execute-npu /path/to/cmds.txt</span>**
>
> **<span style="font-size:20px;">sprinkler -execute-npu -file /path/to/cmds.txt</span>**（等价的 -file 写法）
>
> **<span style="font-size:20px;">sprinkler -execute-npu -rank 4-7 -file /path/to/cmds.txt</span>**（只执行指定 NPU）

在可达的 NPU OS 上并行执行命令集文件中的命令，按 NPU 汇总每条命令的执行结果并落盘完整日志。

## 示例

### 1. 指定命令集文件执行

```bash
sprinkler -execute-npu /path/to/cmds.txt
```

命令集格式为 UTF-8 文本，一行一条命令，空行和 `#` 开头的行会被忽略，例如：

```text
# 查看设备文件
ls /dev/davinci*
# 查看磁盘空间
df -h
```

### 2. `-file` 方式与限定 rank

```bash
sprinkler -execute-npu -file /path/to/cmds.txt
sprinkler -execute-npu -rank 4-7 -file /path/to/cmds.txt
```

`-file <path>` 和 `-execute-npu <path>` 都能指定命令集文件。两者都没给时会直接报错退出（不再交互询问，
避免自动化环境卡住）。`-rank` 只探测指定的 NPU；不传时仍按原有逻辑探测 npu0..npu7 及设备对中的实际 dev_id。

### 3. 调整单条命令超时

```bash
sprinkler -execute-npu -timeout 60 /path/to/cmds.txt
SPRINKLER_EXECUTE_NPU_TIMEOUT=60 sprinkler -execute-npu /path/to/cmds.txt
```

单条命令超时优先使用 `-timeout`（MCP 的 `timeout`）；未指定时使用
`SPRINKLER_EXECUTE_NPU_TIMEOUT`，默认 30 秒。

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-execute-npu` | — | 触发 NPU 命令集执行；可跟命令集文件路径 |
| `-file` | — | 命令集文件路径（与 `-execute-npu <path>` 等价） |
| `-rank` | — | 只探测/执行这些 NPU；不传时保持原有全量探测逻辑 |
| `-timeout` | `30` | 单条命令超时时间（秒）；优先于环境变量 |
| `SPRINKLER_EXECUTE_NPU_TIMEOUT` | `30` | 未指定 `-timeout` 时的单条命令超时时间（秒） |

## 执行结果样例

**全部成功**

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| NPU 命令执行 | 通过 | 8/8 台 NPU 命令全部成功 | 全部成功 | 按 NPU 统计成功/失败条数 |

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

## 采集与判定

1. 读取命令集文件，过滤空行与 `#` 注释行；文件不存在、为空或只有注释时直接报错退出。
2. 使用 `ssh -o BatchMode=yes` 探测 `npu0..npu7` 及设备对中实际 dev_id 的免密可达性；全部不可达时提示先执行 `sprinkler -no-pass`，部分不可达时仅在可达 NPU 上执行。
3. 每台 NPU 内按命令行顺序串行执行 `bash -lc '<命令>'`，NPU 之间并行执行；单条命令超时按 `-timeout` / `SPRINKLER_EXECUTE_NPU_TIMEOUT` 控制，超时记为失败。
4. 按 NPU 汇总每条命令的退出码、耗时与输出，全部命令成功判定通过，存在失败或超时判定失败。
5. 完整输出落盘到 `sprinkler_logs/execute_npu/<时间戳>/`，包含每台 NPU 一份 `<npuN>.log` 和总览 `summary.txt`。

## 注意事项

- 执行前需先配置 NPU 免密（`sprinkler -no-pass`），否则所有 NPU 均不可达。
- 命令会在 NPU OS 的登录 Shell 中按原样执行，涉及修改设备状态的操作请谨慎确认；命令集内不要放置需要交互输入的命令。
- 仅探测并执行可达 NPU；部分 NPU 不可达时请结合探测输出确认是否覆盖了预期设备。
