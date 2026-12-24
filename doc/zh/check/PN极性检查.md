# PN 极性检查

> **<span style="font-size:20px;">sprinkler -pn-check</span>**
>
> **<span style="font-size:20px;">sprinkler -pn-check -port-mode x4 -ports 0-3,5 -rank 0,2</span>**（指定端口模式、端口与卡）

在本机范围内，在每台 NPU 的 OS 上执行 `serdestool.bin pn`，按“NPU × 端口 × tx/rx”汇总 SerDes PN 极性的 `ctl_en` 值，输出终端矩阵，便于人工对比各卡同端口的极性配置。

本命令只做采集与展示，不判断 PN 极性应该是什么值，也不做跨 NPU 的自动比较；矩阵中同一列各卡是否一致，由现场看表判断。

## 示例

### 1. 默认检查

```bash
sprinkler -pn-check
```

默认 `x2` 模式，检查 20 个端口的 tx/rx，`-rank` 默认 `0-7`，即每张卡 40 条命令。

### 2. 按端口位宽检查

```bash
# x4：10 个端口，每端口 4 条 lane，每卡 20 条命令
sprinkler -pn-check -port-mode x4
```

### 3. 只检查部分端口 / 部分 NPU

```bash
# 只查 P0~P3 和 P5
sprinkler -pn-check -ports 0-3,5

# 只查 0、2 号卡
sprinkler -pn-check -rank 0,2
```

### 4. 选择 udie

```bash
sprinkler -pn-check -udie 1
```

`-udie` 原样作为 `serdestool` 的 `-i` 参数（`-i 0` 对应输出中的 `serdes[0]`）。

### 5. 调整并发

```bash
# 默认 8 张卡并行；卡数多或 NPU OS 响应慢时调小
sprinkler -pn-check -parallel 4
```

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-pn-check` | — | 触发 PN 极性查询 |
| `-udie` | `0` | NPU udie 索引，取值 `0`/`1`，透传给 `serdestool -i` |
| `-port-mode` | `x2` | 端口位宽：`x2` = 20 端口 × 2 lane，`x4` = 10 端口 × 4 lane |
| `-ports` | `all` | 端口列表，支持 `all`、`0-3,5`；x2 有效范围 0-19，x4 0-9 |
| `-rank` | `0-7` | 本机 NPU 编号，支持 `0-7`、`0,2,4` |
| `-parallel` | `8` | NPU 间并发数 |

**运行前提与工具管理**

- 在节点的 CPU OS 上以 root 执行：需要通过 `/proc/asdrv_ub` 解析本机 NPU 的 SSH EID；
- CPU OS 到 NPU OS 已配置 root 免密（未配置时先执行）：

  ```bash
  sprinkler -no-pass
  ```

- NPU OS 上需要 `/home/serdestool.bin`。缺失时自动从 CPU OS 上传：
  - 优先读取配置文件中的 `SERDES_TOOL_PATH`；
  - 未配置或文件不存在时交互式提示输入 CPU OS 上的路径，并保存回配置；
- 只检查本机 NPU；`-node`、`-sp`、`-xlsx` 等集群目标方式不适用于该命令。

## 执行结果样例

**端口矩阵**（`-ports 0-3`、2 张 NPU，`udie=0`、`mode=x2`）

```text
PN polarity matrix (udie=0, mode=x2, lanes/port=2, directions=tx,rx)
+------+-------+-------+-------+-------+
| NPU  |   P0  |   P1  |   P2  |   P3  |
|      | tx rx | tx rx | tx rx | tx rx |
+------+-------+-------+-------+-------+
| NPU0 | 11 01 | 11 01 | 01 11 | 01 11 |
| NPU1 | 11 01 | 11 01 | 01 11 | 01 11 |
+------+-------+-------+-------+-------+
```

- 行：参与检查的 NPU；
- 列：端口 `P0~PN`，每个端口下分 `tx`、`rx` 两列；
- 单元格：该端口对应 lane 的 `ctl_en`，按 lane 顺序拼接：
  - x2 为 2 bit，例如 `11`、`01`；
  - x4 为 4 bit，例如 `0101`；
- `--`：该端口该方向的查询或解析失败（矩阵外会打印具体原因）。

**日志摘要**

```text
port_map P0=m0d0 P1=m0d2 P2=m1d0 P3=m1d2
PASS | serdes_pn | NPU0 ok=8 total=8
pn_summary npu_total=2 port_total=4 command_total=16 pass=16 fail=0
```

## 采集与判定

### 端口模式

| 模式 | 说明 |
| --- | --- |
| `x2`（默认） | 20 个端口 × 2 条 lane，一个 macro 拆成两个端口 |
| `x4` | 10 个端口 × 4 条 lane，一个 macro 对应一个端口 |

**端口与 macro 映射**：

- `x2`：`macro = p // 2`，`lane_start = (p % 2) * 2`；
- `x4`：`macro = p`，`lane_start = 0`。

x2 下端口与 macro 的对应关系：

| 端口 | macro / lane | 端口 | macro / lane |
| --- | --- | --- | --- |
| P0 | m0 d0-d1 | P10 | m5 d0-d1 |
| P1 | m0 d2-d3 | P11 | m5 d2-d3 |
| P2 | m1 d0-d1 | P12 | m6 d0-d1 |
| P3 | m1 d2-d3 | P13 | m6 d2-d3 |
| P4 | m2 d0-d1 | P14 | m7 d0-d1 |
| P5 | m2 d2-d3 | P15 | m7 d2-d3 |
| P6 | m3 d0-d1 | P16 | m8 d0-d1 |
| P7 | m3 d2-d3 | P17 | m8 d2-d3 |
| P8 | m4 d0-d1 | P18 | m9 d0-d1 |
| P9 | m4 d2-d3 | P19 | m9 d2-d3 |

x4 下 `P0~P9` 依次对应 `m0~m9` 的 `d0-d3`。

**方向与取值**：

- 每个端口固定查询 `tx`、`rx` 两个方向，不提供单独开关；
- 每条 lane 输出一个 `ctl_en` bit（0/1），同一 macro 内各 lane 可以不同；
- 矩阵单元格按 lane 顺序拼接（x2 为 2 bit、x4 为 4 bit），例如 `0101`；
- PN 极性没有绝对“正确值”，本命令只展示结果。

### 执行流程

1. **规划端口**：按 `-port-mode` 和 `-ports` 展开端口→macro/lane 映射，并校验端口范围（`x2` 0-19、`x4` 0-9）。
2. **准备工具**：逐卡检查 `/home/serdestool.bin`，缺失时自动上传（见“运行前提与工具管理”）。
3. **执行查询**：每张卡对每个端口分别执行 `tx`、`rx` 两条命令（每卡共 `端口数 × 2` 条）：

   ```bash
   /home/serdestool.bin pn -i <udie> -d tx -s m<macro>d<lane_start> -n <lanes>
   /home/serdestool.bin pn -i <udie> -d rx -s m<macro>d<lane_start> -n <lanes>
   ```

   工具输出（每行一条 lane）：

   ```text
   serdes[0] macro[0] lane[0] get pn tx ctl_en is 1.
   serdes[0] macro[0] lane[1] get pn tx ctl_en is 1.
   ```

4. **解析输出**：按 `macro[m]` / `lane[l]` / `ctl_en is <0|1>` 取值；同一 macro 内各 lane 的极性可以不同，按 lane 顺序原样保留。
5. **渲染矩阵**：行是 NPU，列是端口，每个端口下分 `tx`/`rx`；单元格为按 lane 顺序拼接的位串。
6. **结果落盘**：日志目录 `sprinkler_logs/serdes_pn/<时间戳>/`，包含 `results.json`、`results.csv`、`run.log`。

### 结果文件

```text
sprinkler_logs/serdes_pn/<时间戳>/
├── results.json   # 每卡、每端口、每方向一行
├── results.csv    # 同上，可直接进表格
└── run.log        # 命令、矩阵、失败原因、汇总
```

`results.json` 每行的主要字段：

| 字段 | 说明 |
| --- | --- |
| `npu` / `target` | NPU 编号 / 显示名 |
| `udie` | 查询的 udie |
| `port` / `port_mode` | 端口号 / `x2` 或 `x4` |
| `dir` | `tx` 或 `rx` |
| `macro` / `lane_start` / `lanes` | 端口对应的 macro、起始 lane、lane 数 |
| `values` / `bits` | 各 lane 的值（逗号分隔）/ 拼接后的位串 |
| `serdes_index` | 输出中的 `serdes[n]` |
| `ok` / `reason` | 查询是否成功 / 失败原因 |
| `cmd` / `stdout` / `stderr` | 实际命令与原始输出 |

### 异常处理

- 单条命令失败、超时（默认 30s，可用 `-timeout` 调整）或输出缺 lane 时，该单元格记为 `--`，不中断其他端口或其他 NPU；
- 每张卡打印 `ok=<成功数> total=<总数>`：全部成功标 `PASS`，部分成功标 `WARN`，全部失败才标 `FAIL`；
- 部分成功时失败明细按 `WARN` 打印（全部失败时按 `FAIL`），最多在终端打印 50 条，完整内容见 `results.json`；
- 只要有任一端口失败，命令退出码仍为 1（全部成功才为 0）；`WARN` 只表示“有部分可用结果”，不表示整体通过；
- 任何 NPU EID 都取不到、参数非法（如 `-ports` 超出 `x2 0-19` / `x4 0-9`）时直接报错，不进入查询。

## 注意事项

- PN 极性没有绝对“正确值”，本命令不做判定；请横向对比矩阵中同一端口（同一列）在各 NPU 上是否一致。
- 同一 macro 内 lane 值本来就可能不同（例如 m0 rx 为 `0,1,0,1`），按 lane 顺序读单元格即可。
- 默认 x2 全部端口时每卡 40 条 SSH 命令；先用 `-ports` / `-rank` 缩小范围可加快排查。
- 自动上传依赖 CPU OS 上存在 `serdestool.bin`；上传失败时该卡所有单元格为 `--`，`run.log` 会给出原因。
