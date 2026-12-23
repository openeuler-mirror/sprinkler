# URMA 打流（跨机）

> 注意：当前 MCP 整改分支已将 `-urma-bandwidth` 改为默认单机语义；带 `-ip` 等
> 目标参数时表示控制机向每台 target 下发各自的单机打流，不再把本机当 server、
> 对端当 client。跨机打流请使用 `-cluster-bw`；`-mode uboe-xboard` 在
> `-urma-bandwidth` 下已下线，`-cluster-bw -mode uboe-xboard` 当前先提示暂不支持。
> 下文关于 `-urma-bandwidth -mode xd2d/ubg ... -ip` 的跨机示例属于旧语义。
>
> **<span style="font-size:20px;">sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2</span>**
>
> **<span style="font-size:20px;">sprinkler -cluster-bw 0-7 -mode xd2d -ip 10.0.0.2</span>**（集群入口）

跨机测试 NPU→NPU 打流：`-mode xd2d` 走出框口 U0/U1，`-mode ubg` 走 UBG L2，`-mode uboe-xboard` 走以太参数面。本机作为 **server**，`-ip` / `-node` / `-xlsx` / `-sp` / `-ca` 指定的对端作为 **client**；先启动 server，再启动 client。默认 `-B` 双向，两侧都会打印带宽结果。

## 示例

### 1. 跨机 xd2d / ubg

```bash
# 本机 0-7 作 server，10.0.0.2 上的卡作 client，测出框口 U0/U1 带宽
sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2

# 每个对端 client 卡同时打本机所有选中的 server 卡（全互联）
sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2 -d2d-mode alltoall

# 只测 U0 芯片（udie0）
sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2 -link-mode u0

# 只让本机 0-3 号卡作 server（该入口下 -rank 选择 server 侧）
sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2 -rank 0-3

# 测 UBG L2 链路
sprinkler -urma-bandwidth -mode ubg -ip 10.0.0.2

# 两台对端同时作 client，全互联到本机 server
sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2,10.0.0.3 -d2d-mode alltoall

# 只跑指定的 client-server rank 对
sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2 -xboard-pair 0-1,2-3
```

默认是“多对一”：对端所有 client 卡打到同一张本机 server 卡（`-rank 0-7` 时为 NPU0）；需要覆盖本机全部 server 卡时加 `-d2d-mode alltoall`。

对端登录信息可用 `-user` / `-pwd`，或使用 `-node 'IP;user;pwd'`：

```bash
# 使用指定用户名/密码登录对端
sprinkler -urma-bandwidth -mode xd2d -ip 10.0.0.2 -user root -pwd 'xxxxxx'

# 通过 -node 一次指定多个对端及登录信息
sprinkler -urma-bandwidth -mode xd2d -node '10.0.0.2,10.0.0.3;root;xxxxxx'
```

### 2. cluster-bw

`-cluster-bw` 必须显式指定 `-mode xd2d` 或 `-mode ubg`。第一个值是本机 server rank；第二个值可选，是对端节点选择器，也可以改用 `-ip`/`-node` 指定对端：

```bash
# 本机 0-7 作 server，10.0.0.2 作 client，跑 xd2d 出框口带宽
sprinkler -cluster-bw 0-7 -mode xd2d -ip 10.0.0.2

# 全互联，只测 U0 芯片（udie0）
sprinkler -cluster-bw 0-7 -mode xd2d -ip 10.0.0.2 -d2d-mode alltoall -link-mode u0

# 测 UBG L2 链路
sprinkler -cluster-bw 0-7 -mode ubg -ip 10.0.0.2

# 用 -server-rank 指定 server rank（代替写在 -cluster-bw 后面的值）；-node 指定对端登录信息
sprinkler -cluster-bw -server-rank 0-7 -mode xd2d -node '10.0.0.2;root;xxxxxx'

# -server-rank 指定本机 server 卡；-rank 只让对端 0-3 号卡作 client
sprinkler -cluster-bw -server-rank 0-7 -mode xd2d -ip 10.0.0.2 -rank 0-3

# 通过集群配置选择 client 节点（s0 超节点、c8 机柜）
sprinkler -cluster-bw 0-7 -mode xd2d "{s0:[c8:0]}"
```

`-rank` 用于选择对端 client 卡参与打流（默认 `0-7`）。

### 3. uboe-xboard

```bash
# 本机卡作 server，对端 CPU OS 上的卡作 client，测 UBOE 参数面
sprinkler -urma-bandwidth -mode uboe-xboard -ip 10.0.0.2

# 只让本机 0-7 号卡作 server（该入口下 -rank 选择 server 侧）
sprinkler -urma-bandwidth -mode uboe-xboard -ip 10.0.0.2 -rank 0-7

# bond ip 自动发现失败时手工覆盖
sprinkler -urma-bandwidth -mode uboe-xboard -ip 10.0.0.2 -bond-ip 0=10.10.25.2,1=10.10.32.2
```

### 4. 预检与命令预览

```bash
# 打印当前参数会规划出的 EID 对，不执行打流
sprinkler -pairs -mode xd2d -ip 10.0.0.2

# 只打印 xd2d 的 server/client 命令，不执行
sprinkler -urma-cmd -mode xd2d -ip 10.0.0.2 -rank 0-7

# 只打印 ubg 的 server/client 命令，不执行
sprinkler -urma-cmd -mode ubg -ip 10.0.0.2
```

## 参数说明

### 测试场景与入口

| 场景 | 链路 | 说明 |
| --- | --- | --- |
| `xd2d` | 出框口 U0/U1（net_layer=1） | 指定走哪个出框口；单机/跨机场景都可用 |
| `ubg` | UBG L2（net_layer=2） | 指定走 UBG 端口；固定 L2，不支持 `-link-mode u0/u1` |
| `uboe-xboard` | 以太参数面 | 本机 server，对端 CPU OS 上的卡作为 client |

| 入口 | 适用场景 |
| --- | --- |
| `-urma-bandwidth -mode xd2d/ubg` | 通过 `-ip`/`-node`/`-xlsx`/`-sp`/`-ca` 指定对端，自动收集双方 inventory |
| `-cluster-bw` | 显式指定本机 server rank 与对端 client 节点，适合多机集群 |

### 入口与组对

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-urma-bandwidth -mode xd2d/ubg` | — | 跨机入口；通过 `-ip`/`-node`/`-xlsx`/`-sp`/`-ca` 指定对端 |
| `-cluster-bw <server-rank> [client-selector]` | — | 集群入口；其后的第一个值为本机 server rank，第二个为对端节点选择器（可省略） |
| `-server-rank` | — | 指定 server 侧 rank：`-cluster-bw`（代替写在 `-cluster-bw` 后面的值）、`uboe-xboard` |
| `-mode` | `all` | 跨机时必须显式指定 `xd2d`、`ubg` 或 `uboe-xboard`；三者不能与其它场景组合 |
| `-rank` | 自动（`-urma-bandwidth`）/ `0-7`（`-cluster-bw`） | 跨机 `-urma-bandwidth`：本机 server 卡；`-cluster-bw`：对端 client 卡 |
| `-xboard-pair` | 空 | 显式 client-server rank 对，如 `0-1,2-3`；按远端/本机 inventory 解析 EID |
| `-same-plane` | 关 | 按相同 rank 配对（client rank = server rank） |
| `-d2d-mode` | `many-to-one` | 跨机全互联用 `alltoall`；其它取值仅本机 d2d/uboe 生效 |
| `-link-mode` | `all` | 芯片选择：`all`/`both`（U0+U1）、`u0`、`u1`；U0/U1 分别对应 udie0/udie1；仅 `xd2d` 使用，`ubg` 固定 L2 |

### 目标选择

| 参数 | 说明 |
| --- | --- |
| `-ip` | 对端 CPU OS 管理 IP，逗号分隔；支持 `IP:端口`、`IP user password` 形式 |
| `-node` | 结构化节点选择器 `{s0:[c1:0-7]}`，或 `IP;user;pwd` 形式 |
| `-xlsx` / `-sp` / `-ca` | 通过集群配置文件 / 超节点 / 机柜选择对端节点 |
| `-user` / `-pwd` | 对端 CPU OS 的 SSH 用户/密码；省略时使用免密或交互输入 |

### 打流参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-urma-mode` | `write_bw` | 打流模式，透传给 `urma_perftest`，支持 `write_bw`、`read_bw`、`write_lat`、`read_lat`、`send_bw`、`send_lat`；`*_lat` 结尾切换时延默认参数 |
| `-urma-opts` | — | 整体替换默认 perftest 参数；`ubg` 默认会去掉 `--ctp` |
| `-duration` | `30` | 每个阶段的测量时长（秒） |
| `-port-offset` | `0` | URMA 端口偏移；端口 = `52000 + kind 偏移 + pair 序号 + 偏移`，xboard kind 偏移为 `256` |
| `-numactl-m` | 空 | 给 **device 侧**打流进程加 `numactl -m` 绑核，host 侧不绑 |
| `-single` | 关 | 去掉默认 `-B`，改为单向；只有 client（对端）侧打印带宽结果 |
| `-bond-ip` / `-uboe-port` / `-uboe-opts` | — | `uboe-xboard` 的 UBOE IP 覆盖、端口（默认 `62600`）与 perftest 参数 |

## 执行结果样例

**结果文件**

```text
sprinkler_logs/urma_bandwidth/<时间戳>/   # -urma-bandwidth 入口
sprinkler_logs/cluster_bw/<时间戳>/       # -cluster-bw 入口
├── results.json
├── results.csv
├── results.xlsx
└── streams/        # 每个 pair 的原始输出
```

## 采集与判定

### 组对与映射规则

跨机默认采用 **多对一**：

- `-urma-bandwidth -mode xd2d/ubg` + 目标参数：对端所有 client 卡 → 同一张本机 server 卡（`-rank 0-7` 时为 NPU0）。
- `-cluster-bw`：对端 client 卡（`-rank` 选择，默认 0-7）→ 同一张本机 server 卡（`-cluster-bw 0-7` 时为 NPU0）。

需要覆盖全部 server 卡时使用 `-d2d-mode alltoall`；需要按相同 rank 对接时使用 `-same-plane`；需要精确指定时使用 `-xboard-pair`。

`-d2d-mode alltoall -same-plane` 同时使用时（跨机/集群场景），按 client 机器顺序与 server rank 顺序一一对应。

### 执行流程

1. **收集 inventory**：本机读取 `/etc/hccl_rootinfo.json`、`/proc/asdrv_ub/pair_info`；带目标参数时通过 SSH 到对端 CPU OS 读取同样的文件。
2. **组对**：按场景、rank、映射规则生成 `xboard_d2d` 对；缺少 EID/拓扑映射的 pair 会被跳过并记录原因。
3. **ping 预检**：对每对执行 ping 检查；不通的 pair 不参与后续打流，并以失败结果计入汇总。
4. **并发打流**：本机拉起 server，对端通过 SSH 拉起 client（再进入 device 执行 `urma_perftest`），测量 `-duration` 秒后停止。
5. **结果统计**：解析 client/server 两侧的 `BW average`（或时延）采样，取尾部样本计算 mean/min/max；`ping` 与 `flow` 分别判定。
6. **报表输出**：`-urma-bandwidth` 输出到 `sprinkler_logs/urma_bandwidth/<时间戳>/`，`-cluster-bw` 输出到 `sprinkler_logs/cluster_bw/<时间戳>/`，包含 `results.json`、`results.csv`、`results.xlsx` 和 `streams/`。

退出码：全部通过 `0`；存在失败 `1`；参数或执行异常 `2`。

## 注意事项

- **`-cluster-bw` 必须显式指定 `-mode xd2d` 或 `-mode ubg`**，否则会按参数错误退出。
- 两端都需要可读的 `/etc/hccl_rootinfo.json`（以及 rootinfo 中引用的 topo 文件）；对端文件通过 SSH 读取，缺失会导致 inventory 收集失败或 pair 被跳过。
- 需要配置当前机器 → 对端 CPU OS 的 SSH 访问（免密或 `-user`/`-pwd`），以及当前机器/对端 CPU OS 各自 → 其 NPU OS 的免密（`ssh root@npuN`，可在对应机器上执行 `sprinkler -no-pass` 配置）。
- 两端 NPU OS 都需要安装并可使用 `urma_perftest`、`urma_admin`；打流与 `urma_admin show` 需 root 权限。
- 默认多对一会把对端所有卡压到同一张 server 卡，容易成为带宽瓶颈；检查全量链路时请显式使用 `-d2d-mode alltoall` 或 `-xboard-pair`。
- `ubg` 使用固定 L2 链路，不能指定 `-link-mode u0/u1`；`xd2d` 的 `-link-mode all` 会按 EID 可用性自动选择芯片，指定 `u0`/`u1` 可做单芯片测试。
- 跨机打流不会像 h2d/d2h 那样自动检查大页；默认 perftest 参数使用 `--hugepage_size 2MB`，如环境未配置大页，请按需调整 `-urma-opts` 或提前配置。
- 端口在两端需保持一致且未被占用；并行多轮测试用 `-port-offset` 错开，UBOE 用 `-uboe-port`。
- `uboe-xboard` 依赖对端 CPU OS 上能发现卡的 `ethc0d1e[34]` 网卡与 bond ip；发现失败时用 `-bond-ip` 覆盖。
- 测量窗口结束后工具主动停止进程；停止命令之后产生的收尾日志仍保留在完整输出与 `streams/` 中用于排查，但不参与带宽统计和 PASS/FAIL 判定。
