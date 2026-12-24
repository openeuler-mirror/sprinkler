# URMA 打流（单机）

> 注意：当前 MCP 整改分支中，不带 `-ip/-node/-sp/-ca/-xlsx` 或 MCP `targets`
> 时就是本机单机打流；带远端 targets 时是控制机模式，每台 target 各自执行自己的
> 单机打流（每台单独返回结果）。`xd2d`/`ubg` 的单机跨板用法保留；`uboe-xboard`
> 请改用 `-cluster-bw`，当前暂不支持。
>
> **<span style="font-size:20px;">sprinkler -urma-bandwidth -mode all -rank 0-7</span>**
>
> **<span style="font-size:20px;">sprinkler -urma-bandwidth -mode d2d -rank 0-7 -d2d-mode alltoall</span>**（指定场景与组对方式）

在本机范围内，通过 `urma_perftest` 测试 CPU↔NPU、NPU↔NPU 的 URMA 带宽/时延。工具自动完成 EID 对规划、ping 预检、并发打流、结果统计与报表生成。

## 示例

### 1. 默认全量检查

```bash
sprinkler -urma-bandwidth -mode all -rank 0-7
```

在本机 0-7 号卡上依次执行 h2d、d2h、d2d 三个阶段，适合例行健康检查。

### 2. 只测指定场景与卡

```bash
# 只测 NPU→NPU（d2d）带宽：client 为 NPU1-7，server 为 NPU0
sprinkler -urma-bandwidth -mode d2d -rank 0-7

# 只测 CPU→NPU 和 NPU→CPU：h2d 由 CPU 作 client，d2h 由 NPU 作 client
sprinkler -urma-bandwidth -mode h2d,d2h -rank 4-7
```

### 3. 选择 NPU→NPU 的芯片

```bash
# 走本机出框口 U0/U1（默认 all）；默认多对一，client 为 NPU1-7，server 为 NPU0
sprinkler -urma-bandwidth -mode xd2d -rank 0-7

# 只选 U1 芯片（udie1），选中的卡两两互打；每张卡在不同流里既作 client 也作 server
sprinkler -urma-bandwidth -mode xd2d -rank 0-7 -link-mode u1 -d2d-mode alltoall

# 走 UBG L2；组对规则同 xd2d
sprinkler -urma-bandwidth -mode ubg -rank 0-7
```

### 4. 指定 D2D 组对方式

```bash
# 多对一：client 5/6/7 → server 4
sprinkler -urma-bandwidth -mode d2d -rank 4-7 -d2d-main 4

# 一对多：client 0 → server 1-7
sprinkler -urma-bandwidth -mode d2d -rank 0-7 -d2d-main 0 -d2d-mode one-to-many

# 全互联：每张卡与其余所有卡之间各有一条流，每张卡既作 client 也作 server
sprinkler -urma-bandwidth -mode d2d -rank 0-7 -d2d-mode alltoall

# 显式指定每条流：client 0/2/4 → server 1/3/5
sprinkler -urma-bandwidth -mode d2d -pair 0-1,2-3,4-5
```

默认 `many-to-one`；不指定 `-d2d-main` 时，主卡取 `-rank` 列表第一个（`-rank 0-7` 时为 NPU0）。

### 5. 单向、时延与自定义 perftest 参数

```bash
# 单向打流：去掉默认的 -B（双向）；只有 client 侧打印带宽结果
sprinkler -urma-bandwidth -mode d2d -rank 0-7 -single

# 时延测试：write_lat 会自动切换时延默认参数并解析时延结果
sprinkler -urma-bandwidth -mode d2d -rank 0-7 -urma-mode write_lat -duration 10

# 整体替换 perftest 参数（示例：减小消息大小和队列深度）
sprinkler -urma-bandwidth -mode d2d -rank 0-7 -urma-mode write_bw \
  -urma-opts "-R 1024 -T 1024 -C 8192 -p 0 -y -s 8388608 -L -l 128 -Q 128 --tp_aware --ctp -B --hugepage_size 2MB --enable_ipv6"
```

`-urma-opts` 是整体替换默认值（不是追加），需要加引号。

### 6. 并行或多轮测试

```bash
# 每阶段测 60s，端口整体后移 1000，避免与其它打流冲突
sprinkler -urma-bandwidth -mode d2d -rank 0-7 -duration 60 -port-offset 1000
```

### 7. UBOE（本机参数面）

```bash
# 测 0-7 号卡之间的 UBOE 带宽（bond ip 自动发现）
sprinkler -urma-bandwidth -mode uboe -rank 0-7

# 只测 NPU0 与 NPU1 之间的一条流（client 0、server 1）
sprinkler -urma-bandwidth -mode uboe -pair 0-1

# 自动发现失败时手工指定卡的 bond ip
sprinkler -urma-bandwidth -mode uboe -rank 0-7 -bond-ip 0=10.10.25.2,1=10.10.32.2

# 只做 UBOE 环境预检，不打流
sprinkler -uboe-env-check -rank 0-7
```

### 8. 物理端口打流

按 NPU 的物理出框口逐端口测试带宽，而非使用 PG（Port Group）聚合端口。每个物理端口（macro）独立一条流，同一 NPU pair 内逐端口串行执行，不同 pair 并行。需要 `-machine-type`；`-pair`、`-macros`、`-udie` 均可选。

物理端口从 `/etc/hccl_rootinfo.json` 自动发现，参数组合行为：

| `-udie` | `-macros` | 行为 |
|---------|-----------|------|
| 未传 | 未传 | 自动发现所有 udie 和 macro，全量测试 |
| 已传 | 未传 | 使用指定 udie，macro 从 rootinfo 自动填充 |
| 未传 | 已传 | 所有发现的 udie 均使用指定 macro（但不超出 rootinfo 范围） |
| 已传 | 已传 | 强制使用用户指定的值（即使超出 rootinfo 范围，但会 warning 提示） |

省略 `-pair` 时自动发现所有 NPU 并两两顺序配对（奇数张卡忽略最后一张）。

```bash
# A5 机型：全自动——从 rootinfo 发现所有端口，自动配对所有 NPU
sprinkler -urma-bandwidth -mode xd2d -machine-type a5_server

# A5：手动指定 pair 和 macro
sprinkler -urma-bandwidth -mode xd2d -pair 1-2 -macros 1-8 -machine-type a5_server

# A5：只测 macro 1-4
sprinkler -urma-bandwidth -mode xd2d -pair 1-2 -macros 1-4 -machine-type a5_server

# A5：只测 udie 1（macro 自动从 rootinfo 填充）
sprinkler -urma-bandwidth -mode xd2d -pair 1-2 -udie 1 -machine-type a5_server

# A6 机型：全自动
sprinkler -urma-bandwidth -mode d2d -machine-type a6_server

# A6：手动指定 macro
sprinkler -urma-bandwidth -mode d2d -pair 1-2 -macros 0-7 -machine-type a6_server

# 命令预览（不执行）
sprinkler -urma-cmd -mode xd2d -machine-type a5_server
sprinkler -urma-cmd -mode xd2d -pair 1-2 -macros 1-8 -machine-type a5_server
```

`-macros` 支持范围（`1-8`）和枚举（`1,3,5`）。转换公式：`eid_3rd = udie × 0x40 + macro × stride`（A5 stride=1，A6 stride=2）。

### 9. 预检与命令预览

```bash
# 打印当前参数会规划出的 EID 对，不执行打流
sprinkler -pairs -mode d2d -rank 0-7

# 只做 ping 预检，不拉起 urma_perftest（本机执行）
sprinkler -ping-check -mode d2d -rank 0-7

# 指定远端 CPU OS target，由每台目标各自在本机做 ping 预检
sprinkler -ping-check -mode h2d,d2h,d2d -ip 10.0.0.1 -rank 0-7

# 只打印 server/client 命令，不执行
sprinkler -urma-cmd -mode d2d -rank 0-7
```

`-ping-check` 不指定 `-ip` / `-node` / `-sp` / `-ca` / `-xlsx`（或 MCP `targets`）
时在本机执行；指定后每台目标 CPU OS 各自做本机检查，`-rank` 选择该目标上的 NPU rank。
`-mode` 支持 `h2d`、`d2h`、`d2d`、`xd2d`、`ubg`、`all` 及合法组合。不指定 `-mode` 时：
只有一个 rank 测 `h2d,d2h`，多个 rank 测 `h2d,d2h,d2d`。目标上不存在的 rank 会直接以
参数错误失败。

目标机不需要安装 sprinkler：控制机通过 SSH 在目标 CPU OS 上读取
rootinfo 和 host/device EID；`d2h` / `d2d` 再由该 CPU OS SSH 到 NPU OS
执行 ping。

## 参数说明

### 打流场景与角色

| 场景 | 说明 |
| --- | --- |
| `h2d` | CPU → NPU，使用 host/device EID |
| `d2h` | NPU → CPU，使用 host/device EID |
| `d2d` | NPU → NPU，本机拓扑组对 |
| `xd2d` | NPU → NPU，走本机出框口 U0/U1（分别对应 udie0/udie1） |
| `ubg` | NPU → NPU，走 UBG L2 |
| `all` | h2d + d2h + d2d（默认），不含 `xd2d`/`ubg` |
| `uboe` | NPU → NPU，走本机以太参数面（UBOE） |

**角色与结果**：

- 打流有两个角色：`server` 和 `client`；运行时先启动 server，再启动 client。
- 默认 `-B` 双向，两侧都打印带宽结果；`-single` 单向，只有 client 侧打印。
- `h2d`：CPU 为 client、NPU 为 server；`d2h` 相反。
- `d2d`：默认多对一，`-rank 0-7` 时 NPU1-7 为 client、NPU0 为 server。

### 场景与选卡

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-mode` | `all` | `h2d`、`d2h`、`d2d`、`xd2d`、`ubg`、`all`、`uboe`，也可逗号组合（如 `h2d,d2d`）；`xd2d`/`ubg`/`uboe` 不能与其它场景组合 |
| `-rank` | `0-7`（`xd2d`/`ubg` 默认自动发现） | NPU rank 范围，支持 `0-7`、`0,2,4`、`0-3,6` |
| `-pair` | 空 | 自定义 D2D 对，格式 `client-server,client-server`，如 `0-1,2-3` |
| `-d2d-mode` | `many-to-one` | `many-to-one`（多对一）、`one-to-many`（一对多）用于本机 `d2d`/`uboe`；`alltoall`（全互联）本机与跨机通用 |
| `-d2d-main` | rank 列表第一个（0-7 时为 NPU0） | D2D 中心卡；`many-to-one` 的汇集点 / `one-to-many` 的发送点 |
| `-link-mode` | `all` | `xd2d`/`d2d` 芯片选择：`all`/`both`（U0+U1）、`u0`、`u1`；U0/U1 分别对应 udie0/udie1；`ubg` 固定 L2；d2d 的芯片对应 rootinfo 的 plane_0/plane_1 |
| `-same-plane` | 关 | 同平面位置配对（按 rootinfo 分组的相同 local_id） |
| `-xboard-pair` | 空 | 显式跨板 client-server rank 对，如 `0-1,2-3` |
| `-single` | 关 | 去掉默认的 `-B`，改为单向打流 |
| `-machine-type` | 空 | 机型：`a5_server`（xd2d）、`a6_server`（d2d）；启用物理端口打流，端口从 rootinfo 自动发现；`-pair`/`-macros`/`-udie` 均可选 |

### urma_perftest 参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-urma-mode` | `write_bw` | 打流模式，透传给 `urma_perftest`，支持 `write_bw`、`read_bw`、`write_lat`、`read_lat`、`send_bw`、`send_lat`；以 `_lat` 结尾时使用时延默认参数 |
| `-urma-opts` | 见下 | 自定义 perftest 参数。**指定后整体替换默认值**（不是追加），请用引号包住 |
| `-duration` | `30` | 每个阶段的测量时长（秒） |
| `-port-offset` | `0` | 端口偏移；实际端口 = `52000 + kind 偏移 + pair 序号 + 偏移`。kind 偏移：h2d `0`、d2h `64`、d2d `128`、xboard `256` |
| `-numactl-m` | 空 | 给 **device 侧**打流进程加 `numactl -m` 绑核，如 `32-39`，host 侧不绑 |

默认带宽参数：

```text
-R 4096 -T 4096 -C 16384 -p 0 -y -s 16777216 -L -l 256 -Q 256 --tp_aware --ctp -B --hugepage_size 2MB --enable_ipv6
```

默认时延参数（`*_lat` 打流模式）：

```text
-n 10 -s 8 -I 128 --tp_aware --priority 0 --enable_ipv6
```

### UBOE 参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-bond-ip` | 自动发现 | 覆盖卡的 UBOE IP，格式 `rank=ip,rank=ip`，如 `0=10.10.25.2,1=10.10.32.2` |
| `-uboe-port` | `62600` | UBOE perftest 监听端口 |
| `-uboe-opts` | 见下 | 同 `-urma-opts`，指定后整体替换默认值 |
| `-uboe-env-check` | — | 独立命令：逐卡检查 `ethc0d1e3/e4` 网卡与 bond ip |

默认 UBOE 带宽参数：`-s 67108864 --tp_aware --hugepage_size 2MB --dscp 33 -y`

默认 UBOE 时延参数：`-n 10 -s 8 -I 128 --tp_aware --priority 0`

### 输出与预检

| 参数 | 说明 |
| --- | --- |
| `-pairs` | 打印规划出的 EID 对（D2D 按全互联展开并去重） |
| `-ping-check` | 只执行 ping 预检，不拉起打流进程（默认本机，也可指定远端 CPU OS target） |
| `-urma-cmd` | 只打印 server/client 命令，不执行 |

## 执行结果样例

**单条结果行示例**

```text
[X轴D2D NPU0->NPU1] ping=PASS flow=PASS client(mean/min/max)=110499.8/109288.8/112579.3[MB/s] server(mean/min/max)=112588.0/110225.1/114366.6[MB/s]
```

**结果文件**

```text
sprinkler_logs/urma_bandwidth/<时间戳>/
├── results.json
├── results.csv
├── results.xlsx
└── streams/        # 每个 pair 的原始输出
```

## 采集与判定

1. **规划 EID 对**：h2d/d2h 从 `/proc/asdrv_ub/pair_info` 读取 host/device EID；d2d/xd2d/ubg 从 `/etc/hccl_rootinfo.json` 与拓扑生成卡对。无法映射的 pair 标记 `no_topo_mapping` 并跳过。
2. **ping 预检**：本机 intra 场景先做 CPU→NPU ping；`xd2d`/`ubg` 对每条跨板对做 ping。不通的 pair 跳过，并计为失败结果。
3. **大页检查**：h2d/d2h 阶段自动检测并配置大页。
4. **并发打流**：每个阶段同时拉起所有 pair 的 server/client，测量 `-duration` 秒后停止。
5. **结果统计**：解析 `urma_perftest` 的 `BW average`（或时延 `t_*`）采样，取尾部样本计算 mean/min/max；`ping` 与 `flow` 分别判定 PASS/FAIL。
6. **报表输出**：日志目录 `sprinkler_logs/urma_bandwidth/<时间戳>/`，包含 `results.json`、`results.csv`、`results.xlsx` 以及 `streams/` 下每个 pair 的原始输出。

退出码：全部通过 `0`；存在失败 `1`；参数或执行异常 `2`。

## 注意事项

- 依赖各 NPU OS 上的 `urma_perftest`、`urma_admin`，并需配置 Host→Device 免密（`sprinkler -no-pass`）。
- h2d/d2h 需要 root 权限读取 `/proc/asdrv_ub/pair_info`；无 `/proc/asdrv_ub` 的环境会退回内置静态映射（仅覆盖部分机型的 0-3 号卡）。
- d2d/xd2d/ubg 依赖 `/etc/hccl_rootinfo.json`；rootinfo 缺失或拓扑不直接相连时，对应 pair 不会打流。
- 默认 `-B` 为双向，全互联时流量和进程数为 O(N²)，卡数较多时可先缩小 `-rank` 或用 `-single`。
- `-urma-opts` / `-uboe-opts` 是**替换**默认参数，不是追加；自定义时需自行保留 `--hugepage_size`、`--enable_ipv6` 等关键选项。
- 端口从 52000 起（UBOE 默认 62600），多任务并行时用 `-port-offset`（UBOE 用 `-uboe-port`）错开。
- `-numactl-m` 只对 device 侧进程绑核（`numactl -m`），host 侧不绑定。
- 测量窗口结束后工具主动停止进程；停止命令之后产生的收尾日志仍保留在完整输出与 `streams/` 中用于排查，但不参与带宽统计与 PASS/FAIL 判定。
- UBOE 打流在 device 侧执行，依赖卡上 `ethc0d1e[34]` 网卡与 bond ip；自动发现失败时用 `-bond-ip` 覆盖，或先执行 `-uboe-env-check` 定位。
