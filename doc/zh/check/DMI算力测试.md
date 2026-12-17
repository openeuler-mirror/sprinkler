# DMI 算力测试

> **<span style="font-size:20px;">sprinkler --flops</span>**
>
> **<span style="font-size:20px;">sprinkler -flops</span>**（单横线别名，等价）

在本机或远端节点（NPU 所在 CPU OS）加载 Ascend 环境后，对每张 NPU 并行执行
`ascend-dmi -f -t <type> -d <cardID> -q`，解析并汇总算力、执行次数、耗时和
功耗，以统一表格打印。算力类型默认 `mxfp4`，可用 `-dmi-type` / `-type` 指定；
表格中的算力列标题从 DMI 输出表头自动提取（如 `TFLOPS@FP32`、`TOPS@INT8`）。

不指定目标参数时在本机执行；指定 `-node` / `-ip` / `-xlsx` / `-sp` / `-ca` 时
通过 SSH 在远端节点执行，并按目标输入顺序逐节点打印结果。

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

### 3. 自定义 Ascend 环境脚本路径

如果驱动、CANN 或 toolbox 不在默认目录，可以分别指定：

```bash
sprinkler --flops \
  -driver-path /home/rpy/driver/setenv.bash \
  -cann-path /home/rpy/cann/set_env.sh \
  -dmi-path /home/rpy/toolbox/set_env.sh
```

也支持下划线别名和 `=` 形式：

```bash
sprinkler --flops -cann-path=/home/rpy/cann/set_env.sh
sprinkler --flops -dmi_path /home/rpy/toolbox/set_env.sh
```

### 4. 只检查部分卡

```bash
sprinkler --flops -rank 2,3
sprinkler --flops -rank 0-3
sprinkler --flops -rank 0-3,6,7
```

`-rank` 支持范围（`0-3`）、列表（`2,3`）和混合写法（`0-3,6,7`）。不指定时
使用 `/dev/davinci*` 探测到的全部卡；指定的卡不存在时会被跳过并提示，全部
不存在或格式非法时报错。

### 5. 指定算力类型

```bash
sprinkler --flops -type int8
sprinkler --flops -dmi-type fp16
```

支持类型：`hif4`、`hif8`、`hf32`、`mxfp4`、`fp8`、`bf16`、`int8`、`mxfp8`、
`fp16`、`fp32`，默认 `mxfp4`。不在列表中的类型会报错“不支持的 DMI 算力类型”。
算力列标题从 DMI 输出表头提取，例如 int8 为 `TOPS@INT8`。

### 6. 指定算力告警阈值

```bash
sprinkler --flops -target 3000
```

指定后，算力列数值严格小于 `3000` 的行用 `WARN` 打印，`>= 3000` 的行仍为
`INFO`。不指定 `-target` 时不做算力告警。

### 7. 在远端节点执行

```bash
# -node IP格式：IP[,IP...];user[,user...];pwd[,pwd...]
sprinkler --flops -node '10.0.0.1,10.0.0.2;root,root;pwd1,pwd2'

# 集群 xlsx / 结构化 node
sprinkler --flops -xlsx /path/to/superpod_0.xlsx
sprinkler --flops -sp 0 -ca 1 -node 0-7
sprinkler --flops -node "{s0:[c0:0-7,c1:0-6]}"

# 远端同样支持 -type / -target / -rank
sprinkler --flops -node '10.0.0.1,10.0.0.2;root,root;pwd1,pwd2' \
  -type int8 -rank 0-3 -target 3000
```

- 传了任一目标参数后只跑远端目标，**不自动包含本机**；
- `-rank` 在每个节点上分别生效；
- 节点间并发度由 `-parallel` 控制（默认 8），节点内各卡并发；
- 每个节点单独打印一段（`节点：<IP/名称>` + 表格），顺序与 `-node` 输入一致；
- 某节点失败不影响其它节点，最终退出码为 `1`。

## 参数说明

| 参数 | 说明 | 默认 |
| --- | --- | --- |
| `--flops` / `-flops` | 触发 DMI 算力测试 | — |
| `-driver-path` / `-driver_path` | 自定义 driver `setenv.bash` | `/usr/local/Ascend/driver/bin/setenv.bash` |
| `-cann-path` / `-cann_path` | 自定义 CANN `set_env.sh` | 未指定时使用 `/usr/local/Ascend/ascend-toolkit/latest/set_env.sh` |
| `-dmi-path` / `-dmi_path` | 自定义 toolbox `set_env.sh`（提供 `ascend-dmi`） | `/usr/local/Ascend/toolbox/set_env.sh` |
| `-rank` | 指定待测 NPU 卡号，如 `0-3`、`2,3`、`0-3,6,7` | 全部探测到的卡 |
| `-dmi-type` / `-type` | 算力类型，传递给 `ascend-dmi -t` | `mxfp4` |
| `-target` | 算力告警阈值：算力列数值严格小于该值时该行用 `WARN` | 未指定时不启用 |
| `-node` / `-ip` / `-xlsx` / `-sp` / `-ca` | 远端目标选择（复用全局目标解析）；指定任一即进入远端模式 | 不传时在本机执行 |
| `-parallel` | 远端模式下节点间并发数 | `8` |

卡数量由 `/dev/davinci*` 自动探测；不指定 `-rank` 时检测全部卡，指定后只检测
选中的卡。

远端模式下，`-driver-path` / `-cann-path` / `-dmi-path` 表示**远端主机上**的
脚本路径，对所有远端节点生效，不在控制机做本地存在性检查。`-node` 的 IP 格式可
直接带 `;user;pwd`，也可通过 `-user` / `-pwd` 指定；`-xlsx` 模式下从 Excel 的
账号/密码列读取。

`-target` 是复用参数：在 `-prbs` 下表示 BER 目标值，在 `--flops` 下表示算力告警
阈值。`--flops` 只有在显式指定 `-target` 时才启用算力告警。

**路径优先级**：命令行显式指定 > 默认路径。显式指定的文件不存在时直接报错，
不会回退到默认路径。注意 `-cann-path` 未显式指定时，`--flops` 使用的是
`/usr/local/Ascend/ascend-toolkit/latest/set_env.sh`，而不是该参数在其它命令中的
全局默认值。

## 前置条件与注意事项

- 本机模式：在 NPU 宿主机（CPU OS）本机执行，需要能够访问 `/dev/davinci*`。
- 远端模式：控制机需能 SSH 登录目标 CPU OS（`-node` IP 格式需提供账号/密码或
  已配置免密），目标需能访问 `/dev/davinci*`；节点间并发由 `-parallel` 控制
  （默认 8），节点内各卡并发，SSH 命令超时已按单卡 600 秒放宽。
- 需要以下 Ascend 环境脚本存在（本机或远端对应主机上）：
  - `/usr/local/Ascend/driver/bin/setenv.bash`
  - `/usr/local/Ascend/ascend-toolkit/latest/set_env.sh`
  - `/usr/local/Ascend/toolbox/set_env.sh`
- 以上脚本都可以通过 `-driver-path` / `-cann-path` / `-dmi-path` 指向自定义安装
  目录；显式指定的路径不存在时直接报错。
- toolbox 的 `set_env.sh`（默认 `/usr/local/Ascend/toolbox/set_env.sh`）不存在时
  直接报错“请先安装 ascend-dmi”。
- 在加载后的环境中执行 `which ascend-dmi`，并校验二进制存在且可执行；不满足时
  同样提示“请先安装 ascend-dmi”。
- 并发执行会同时占用多张卡，建议在设备空闲或维护窗口运行；部分环境下读取设备
  和驱动需要 root 权限。

## 执行逻辑与判定

入口先解析 `-dmi-type` / `-target`，然后按是否指定目标参数分支：

- 未指定 `-node` / `-ip` / `-xlsx` / `-sp` / `-ca`：本机模式，下面步骤在本机执行；
- 指定任一目标参数：远端模式，`TargetContext` 解析 `cpu_os` 目标，按 `-parallel`
  并发通过 SSH 执行远端脚本，按节点收集结果。

1. 解析 `-driver-path` / `-cann-path` / `-dmi-path`（未指定则用默认），校验 toolbox
   的 `set_env.sh` 存在，source 三个 Ascend 环境脚本并捕获环境变量；
2. 在加载后的环境中执行 `which ascend-dmi`，校验二进制存在且可执行；
3. 扫描 `/dev/davinci<数字>` 得到全部卡；未显式指定 `-rank` 时全部参与，显式
   指定时按 `-rank` 选卡（`-rank` 在远端模式下对每个节点分别生效；不存在的卡
   跳过并提示，全部不存在或格式非法则报错）；
4. 每张卡并发执行 `ascend-dmi -f -t <type> -d <cardID> -q`，单卡超时 600 秒；
5. 解析 DMI 表格：先定位表头（Device / Duration / Power），从表头提取算力列
   标题（如 `TFLOPS@FP32`、`TOPS@INT8`），再按空白分词并校验 5 个字段，
   不依赖列宽和分隔线长度；
6. 按卡号排序，用统一日志格式逐行打印表格：本机模式打印一张表；远端模式按目标
   输入顺序逐节点打印 `节点：<名称>` + 该节点表格。满足告警条件的行以 `WARN`
   级别打印，其余为 `INFO`，随后打印 `log_dir`；
7. 全部卡执行并解析成功返回 `0`；任一节点/卡执行失败或解析失败返回 `1`。

**告警判定**（仅影响该行的日志级别，不影响退出码）：

- `Power(W)` 数值等于 `6553.5`；
- 显式指定 `-target` 时，算力列数值严格小于该阈值。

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

**指定 `-type int8` 时（算力列标题取自 DMI 表头）**

```text
2026-12-16 01:00:00 | INFO  | flops | 开始 FLOPS 检测 (ascend-dmi -f -t int8)
2026-12-16 01:00:10 | INFO  | flops | | Device | Execute Times | Duration(ms) | TOPS@INT8 | Power(W) |
2026-12-16 01:00:10 | INFO  | flops | | 0      | 1,152,000,000 | 3892.476     | 3100.000  | 812.8    |
```

**远端多节点（`-node '10.0.0.1,10.0.0.2;root,root;pwd1,pwd2'`）**

```text
2026-12-16 01:00:00 | INFO  | flops | 开始 FLOPS 检测 (ascend-dmi -f -t mxfp4)
2026-12-16 01:00:02 | INFO  | flops | [10.0.0.1] ascend-dmi 路径: /usr/local/Ascend/.../ascend-dmi
2026-12-16 01:00:02 | INFO  | flops | [10.0.0.1] 检测到 8 张卡: [0, 1, 2, 3, 4, 5, 6, 7]
2026-12-16 01:00:02 | INFO  | flops | [10.0.0.2] ascend-dmi 路径: /usr/local/Ascend/.../ascend-dmi
2026-12-16 01:00:02 | INFO  | flops | [10.0.0.2] 检测到 8 张卡: [0, 1, 2, 3, 4, 5, 6, 7]
2026-12-16 01:00:12 | INFO  | flops | 节点：10.0.0.1
2026-12-16 01:00:12 | INFO  | flops | | Device | Execute Times | Duration(ms) | TFLOPS@MXFP4 | Power(W) |
2026-12-16 01:00:12 | INFO  | flops | | 0      | 1,152,000,000 | 3892.476     | 1234.567     | 812.8    |
2026-12-16 01:00:12 | INFO  | flops | 节点：10.0.0.2
2026-12-16 01:00:12 | INFO  | flops | | Device | Execute Times | Duration(ms) | TFLOPS@MXFP4 | Power(W) |
2026-12-16 01:00:12 | INFO  | flops | | 0      | 1,152,000,000 | 3892.476     | 1234.567     | 812.8    |
2026-12-16 01:00:12 | INFO  | flops | log_dir=/path/to/sprinkler_logs/flops/20261216_010000
```

**存在告警（仍返回 0）**

```text
2026-12-16 01:00:10 | INFO  | flops | | 4      | 1,152,000,000 | 3892.476     | 4200.000     | 812.8    |
2026-12-16 01:00:10 | WARN  | flops | | 5      | 1,152,000,000 | 3892.476     | 4200.000     | 6553.5   |
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
```

**指定 `-target 3000` 时**

```text
2026-12-16 01:00:10 | INFO  | flops | | 4      | 1,152,000,000 | 3892.476     | 3100.000     | 812.8    |
2026-12-16 01:00:10 | WARN  | flops | | 5      | 1,152,000,000 | 3892.476     | 2900.000     | 812.8    |
2026-12-16 01:00:10 | INFO  | flops | | 6      | 1,152,000,000 | 3892.476     | 3000.000     | 812.8    |
2026-12-16 01:00:10 | INFO  | flops | +--------+---------------+--------------+--------------+----------+
```

**存在异常**

```text
2026-12-16 01:00:10 | FAIL  | flops | NPU Card 5 执行失败 (rc=2): device busy
2026-12-16 01:00:10 | FAIL  | flops | NPU Card 6 执行成功但未解析到有效结果: 未找到 DMI 表头（输出格式可能不符）
```

## 日志与结果

- 运行日志：`<代码仓库>/sprinkler_logs/flops/<时间戳>/run.log`
- 结果文件：同目录下的 `results.json`、`results.csv`

## 说明

本命令只做算力采集与展示，不修改设备配置；PN 极性、分 bin 等硬件检查请使用
`-pn-check`、`-npu-bin-check` 等对应命令。
