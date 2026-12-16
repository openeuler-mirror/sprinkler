# DMI 算力测试

> **<span style="font-size:20px;">sprinkler --flops</span>**
>
> **<span style="font-size:20px;">sprinkler -flops</span>**（单横线别名，等价）

在本机（NPU 所在 CPU OS）加载 Ascend 环境后，对每张 NPU 并行执行
`ascend-dmi -f -t mxfp4 -d <cardID> -q`，解析并汇总 MXFP4 算力、执行次数、
耗时和功耗，以统一表格打印。

## 示例

### 1. 默认检查全部卡

```bash
sprinkler --flops
```

自动通过 `/dev/davinci*` 探测卡数量。例如检测到 8 张卡，则并发执行 0-7 号卡。

### 2. 使用单横线别名

```bash
sprinkler -flops
```

## 参数说明

| 参数 | 说明 | 默认 |
| --- | --- | --- |
| `--flops` / `-flops` | 触发 DMI 算力测试 | — |

卡数量和卡号都由 `/dev/davinci*` 自动探测，无需手动指定。

## 前置条件与注意事项

- 在 NPU 宿主机（CPU OS）本机执行，需要能够访问 `/dev/davinci*`。
- 需要以下 Ascend 环境脚本存在：
  - `/usr/local/Ascend/driver/bin/setenv.bash`
  - `/usr/local/Ascend/ascend-toolkit/latest/set_env.sh`
  - `/usr/local/Ascend/toolbox/set_env.sh`
- `/usr/local/Ascend/toolbox/set_env.sh` 不存在时直接报错“请先安装 ascend-dmi”。
- 在加载后的环境中执行 `which ascend-dmi`，并校验二进制存在且可执行；不满足时
  同样提示“请先安装 ascend-dmi”。
- 并发执行会同时占用多张卡，建议在设备空闲或维护窗口运行；部分环境下读取设备
  和驱动需要 root 权限。

## 执行逻辑与判定

1. 校验 toolbox 的 `set_env.sh`，source 三个 Ascend 环境脚本并捕获环境变量；
2. 在加载后的环境中执行 `which ascend-dmi`，校验二进制存在且可执行；
3. 扫描 `/dev/davinci<数字>`，得到本次检测的卡号和卡数量；
4. 每张卡一个线程并发执行 `ascend-dmi -f -t mxfp4 -d <cardID> -q`，单卡超时 600 秒；
5. 解析 DMI 表格：先定位表头，再按空白分词并校验 5 个字段
   （Device / Execute Times / Duration(ms) / TFLOPS@MXFP4 / Power(W)），
   不依赖列宽和分隔线长度；
6. 按卡号排序，用统一日志格式逐行打印表格，随后打印 `log_dir`；
7. 全部卡执行并解析成功返回 `0`；任一卡执行失败或解析失败返回 `1`。

失败时会区分具体原因：无输出、未找到 DMI 表头、已找到表头但无数据行、
数据行列数异常或字段非法；单卡原始 stdout/stderr 写入同目录的 `run.log`，
便于定位。

## 执行结果样例

**全部通过**

```text
2026-12-16 01:00:00 | INFO  | flops | 开始 FLOPS 检测 (ascend-dmi -f -t mxfp4)
2026-12-16 01:00:00 | PASS  | flops | 环境变量加载完成
2026-12-16 01:00:00 | PASS  | flops | ascend-dmi 路径: /usr/local/Ascend/.../ascend-dmi
2026-12-16 01:00:00 | INFO  | flops | 检测到 8 张卡: [0, 1, 2, 3, 4, 5, 6, 7]
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
2026-12-16 01:00:10 | INFO  | flops | | Device | Execute Times | Duration(ms) | TFLOPS@MXFP4 | Power(W) |
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
2026-12-16 01:00:10 | INFO  | flops | | 0      | 1,152,000,000 | 3892.476     | 1234.567     | 812.8    |
2026-12-16 01:00:10 | INFO  | flops | | 1      | 1,152,000,000 | 3893.102     | 1234.361     | 810.2    |
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
2026-12-16 01:00:10 | INFO  | flops | log_dir=/path/to/sprinkler_logs/flops/20261216_010000
```

**存在异常**

```text
2026-12-16 01:00:10 | FAIL  | flops | NPU Card 5 执行失败 (rc=2): device busy
2026-12-16 01:00:10 | FAIL  | flops | NPU Card 6 执行成功但未解析到有效结果: 未找到 DMI 表头（输出可能不是 mxfp4 表格）
```

## 日志与结果

- 运行日志：`<代码仓库>/sprinkler_logs/flops/<时间戳>/run.log`
- 结果文件：同目录下的 `results.json`、`results.csv`

## 说明

本命令只做算力采集与展示，不修改设备配置；PN 极性、分 bin 等硬件检查请使用
`-pn-check`、`-npu-bin-check` 等对应命令。
