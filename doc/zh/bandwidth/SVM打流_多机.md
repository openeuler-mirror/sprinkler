# SVM 打流（多机）

> **<span style="font-size:20px;">sprinkler -svm-bandwidth -svm-path <path> -node "10.1.1.2;root;password" -device-num 8</span>**
>
> **<span style="font-size:20px;">sprinkler -svm-bandwidth -svm-path <path> -xlsx /path/to/superpod_0.xlsx -device-num 8</span>**（按超节点表格选择目标）

多机（跨框）SVM P2P 打流：传入的 CPU OS 两两分组，每组由**源 OS** 执行 `st_svm_p2p_cs_test_server`、**目的 OS** 执行 `st_svm_p2p_cs_test_client`，控制机通过 SSH 编排。多机模式不统计 `St pass`，最终结果以目的侧输出的 `test_success` / `test_fail` 为准。

指定任意目标选择参数时进入多机模式：`-node`（IP 格式 `IP;user;pwd`、结构化 `{s0:[c1:0-7]}` 或节点范围）、`-xlsx`、`-sp`、`-ca`、`-ip` 中任意一个。均未指定时按单机模式执行。

未传 `-xlsx` 时，结构化 `-node` / `-sp` / `-ca` 会读取默认配置目录 `sprinkler_config/superpod_<sp>.xlsx`（如 `s0` 对应 `superpod_0.xlsx`），找不到对应文件会在目标解析阶段报错终止。

## 示例

### 1. 两台机器（只传对端）

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -node "10.1.1.2;root;password" \
  -device-num 8
```

控制机自动作为源 OS 加入（本机 server），`10.1.1.2` 作目的 OS（client），执行 `8×8 = 64` 个卡对。

### 2. 多台机器（本机 + 3 台远端，共 4 个 OS）

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -node "10.1.1.1,10.1.1.2,10.1.1.3;root;pwd1,pwd2,pwd3" \
  -device-num 8
```

本机自动作为第 4 个 OS 插入列表最前面，4 个 OS 共 `C(4,2) = 6` 对，按 3 轮 × 2 对并发执行；方向为列表中靠前的 OS → 靠后的 OS（本机 → 三台远端，以及远端之间如 `10.1.1.1->10.1.1.2`）；每对 64 个卡对，共 `6 × 64 = 384` 个用例。

### 3. 机柜内 8 个 OS

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/.../test/test \
  -node "10.1.1.1,10.1.1.2,10.1.1.3,10.1.1.4,10.1.1.5,10.1.1.6,10.1.1.7;root;pwd1,pwd2,pwd3,pwd4,pwd5,pwd6,pwd7" \
  -device-num 8
```

7 个远端目标 + 自动加入的本机 = 8 个 OS，共 `C(8,2) = 28` 对；8 为偶数，按 7 轮 × 4 对并发；每对内部 8 组 × 8 卡对，共 `28 × 64 = 1792` 个用例。

### 4. 超节点表格

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -node "{s0:[c1:0-7]}" \
  -xlsx /path/to/superpod_0.xlsx \
  -device-num 8
```

表格解析出的远端目标 OS 不含本机，本机始终自动作为源 OS 加入。`-xlsx` 可以省略：只要 `sprinkler_config/superpod_0.xlsx` 存在，`-node "{s0:[c1:0-7]}"` 会自动读取默认配置目录里的表格。

### 5. 指定卡对

同一组卡对会应用到每个 OS 对：

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -node "10.1.1.2;root;password" \
  -device-num 8 \
  -pair "0-1,1-0"
```

### 6. 只打部分卡（`-rank`）

同一组卡号会应用到每个 OS 对的源 OS 和目的 OS：

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -node "10.1.1.2;root;password" \
  -device-num 8 \
  -rank 4-7
```

每个 OS 对只执行 `4×4 = 16` 个卡对；`-device-num` 仍需覆盖最大卡号。与 `-pair` 同用时以 `-pair` 为准。

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-svm-bandwidth` | — | 启用 SVM 打流 |
| `-svm-path` | 无（必填） | 测试二进制路径，或包含 `lib/host/` 的测试目录；解析为绝对路径后用于各 OS |
| `-cann-path` | `/usr/local/Ascend/cann/set_env.sh` | 控制机、源 OS 和目的 OS 都必须存在 |
| `-device-num` | `8` | 设备数，范围 `1-16`；决定每对 OS 的卡对数 `N*N`，并作为源 OS 上 server 的设备数参数 |
| `-rank` | `0-7` | 复用 urma-bandwidth 的卡号选择：每对 OS 只打这些源/目的卡，如 `-rank 4-7`；未显式传入时使用全部 `-device-num` 张卡；`-device-num` 仍需覆盖最大卡号；与 `-pair` 同用时以 `-pair` 为准 |
| `-port` | `88888` | 多机打流基础端口/ID；源 OS 的 devid=i 使用 `port+i`，client 用 `src` 计算同一值。不是标准 TCP 端口，可大于 65535 |
| `-cycles` | `1` | 源 OS 上 server 的循环次数 |
| `-ipc-size` | `2097152` | 共享内存大小 |
| `-incrememt-size` | `2097152` | offset 大小（参数名拼写保持原样） |
| `-op-size` | `2097152` | 操作大小 |
| `-svm-timeout` | `0` | 每个 client 卡对命令的超时秒数，`0` 表示不限制；设置后命令前会加 `timeout -k 5 Ns` |
| `-pair` | 空 | 自定义**有向**卡对，如 `0-1,1-0`；允许同编号 `0-0`（本机 dev0 → 对端 dev0） |
| `-node` | 空 | OS 列表：`IP[:port][,IP...];[user];[pwd...]`；或结构化节点选择 |
| `-xlsx` | 空 | 超节点表格路径或目录；不传时使用默认目录 `sprinkler_config/superpod_<sp>.xlsx` |
| `-user` | `root` | 默认用户名或共享用户名 |
| `-pwd` | 空 | `-node` IP 格式的默认密码（未写 `-node` 第三段时使用）；按 IP 区分的密码写在 `-node` 第三段，如 `IP1,IP2;root;pwd1,pwd2`；`-xlsx` 目标密码取自表格，不使用此参数 |
| `-show-output` | 关闭 | 打印完整原始输出 |

## 执行结果样例

**控制台摘要**（两台机器，8 卡）

```text
OS mesh: 本机 10.1.1.1 作为源 OS 加入
OS mesh: 2 个 OS, 1 对, 每对 64 个卡对, 共 64 个用例
[P1] 启动 10.1.1.1 上的 server（本地）
[P1] 用例 1/64: 10.1.1.2:NPU0->10.1.1.1:NPU0 [test_success]
...
[P1] 结束 10.1.1.1 上的 server
OS mesh 结果矩阵: .../svm_os_mesh_summary.xlsx
```

**OS 对结果矩阵**（`svm_os_mesh_summary.xlsx`）：行和列都是参与打流的 CPU OS IP，**只填实际执行方向**（源 OS 行 → 目的 OS 列）的单元格，内容为 `test_success 数/卡对总数`（如 `64/64`）；该 OS 对全部通过为绿色，否则为红色。

## 采集与判定

### 分组规则

目标 OS 按 `-node` / `-xlsx` / `-sp` / `-ca` / `-ip` 解析并按 host 去重后，得到的是**远端目标 OS（不含本机）**：

- 本机始终作为源 OS 自动插入列表最前面参与打流；
- 处理后有 N 个 OS（远端目标数 + 1，含本机），两两配对共 `C(N,2)` 对；
- 每个无序 OS 对只跑一个方向，**列表中靠前的 OS 作源**；
- 若未解析到任何远端目标 OS，会报错终止。

例如 `-node` 只传 3 台远端 OS 时，本机插入最前，实际是 4 个 OS：本机分别作源 → 3 台远端 OS，远端 3 台之间再两两配对，共 6 对。

OS 对按轮转赛程分组：偶数 N 分成 N-1 轮、每轮 N/2 对互不重复的 OS 并发；奇数 N 补一个轮空位，分成 N 轮、每轮 (N-1)/2 对并发（4 个 OS = 3 轮 × 2 对，共 6 对；8 个 OS = 7 轮 × 4 对，共 28 对；3 个 OS = 3 轮 × 1 对）。

每个 OS 对内部执行 `R × R` 个有向卡对（`R` 为参与打流的卡数，默认 `device_num`；8 卡 = 64 个），按互斥卡对分 R 组、每组 R 个并发，组间串行。可用 `-rank` 只选部分卡，如 `-rank 4-7` 时每对 OS 为 `4×4 = 16` 个。

| `-node` 远端目标 OS 数 | 参与 OS 数（含本机） | OS 对数 | OS 级调度 | 卡对/OS 对 | 总用例（8 卡） |
| --- | --- | --- | --- | --- | --- |
| 1 | 2 | 1 | 1 轮 × 1 对 | 64 | 64 |
| 2 | 3 | 3 | 3 轮 × 1 对 | 64 | 192 |
| 3 | 4 | 6 | 3 轮 × 2 对 | 64 | 384 |
| 7 | 8 | 28 | 7 轮 × 4 对 | 64 | 1792 |

### 执行流程

1. 从 `-node` / `-xlsx` / `-sp` / `-ca` / `-ip` 解析远端目标 CPU OS 并按 host 去重；未传 `-xlsx` 时 TargetSelector 会使用默认目录 `sprinkler_config/` 下的 `superpod_<sp>.xlsx`；本机始终作为源 OS 插入列表最前面；未解析到目标时报错终止；
2. 检查控制机到每台非本机 OS 的 **OS 免密**：已配置则跳过；未配置时使用 `-node` / 表格里的密码（或交互输入）自动写入公钥并复查，失败则终止；
3. 在每台 OS（含本机）执行 `npu-smi info -t spod-info -i 0`，解析并打印各自的 `Server Index`；任一 OS 查询失败，或任意两台 OS 的 `Server Index` 相同，都会终止执行；
4. SSH 到每台远端 OS：校验 `svm_path` 存在并 `chmod +x`、`test -x`，校验 `cann_path` 存在；任一失败即终止；
5. 按轮转赛程逐轮执行 OS 对，每轮内各 OS 对并发：
   - 源 OS 上启动常驻 server：

     ```text
     {svm_path} 9999 9 0 {cycles} st_svm_p2p_cs_test_server \
         {port} {device_num} {ipc_size} {incrememt_size} {op_size}
     ```

     源 OS 是本机时在本地后台启动；否则通过 SSH 在远端启动。等待各设备进入 `等待客户端连接`（或启动失败）状态，最多等 30 秒；
   - 目的 OS 上按互斥卡对分组执行，组内全部 `&` 后台启动，该组 `wait` 结束后立即输出本组各卡对的标记日志（`@@@SVM_LOG`），再启动下一组：

     ```text
     {svm_path} 9999 3 {dst} 1 st_svm_p2p_cs_test_client \
         {port} {src} {ipc_size} {incrememt_size} {op_size} <<< {源OS IP}
     ```

     控制机通过 SSH 流式读取目的侧输出，每收到一个卡对日志块就打印结果，不必等全部卡对结束；
   - 目的侧 client 全部结束后结束源 OS 上的 server（已自然退出则跳过）；控制台会打印 server 的启动和结束，均带源 OS IP；
6. 汇总该 OS 对目的侧的 `test_success`、`test_fail`、无结果；全部 OS 对结束后输出总结果。

### 输出与日志

控制台默认按三段分组：

- `===== 前置检查 =====`：路径校验、目标解析、OS 免密、Server Index 校验、远程文件检查；目标解析后打印 `OS mesh: 本机 <IP> 作为源 OS 加入`，随后打印 `OS mesh: N 个 OS, M 对, 每对 X 个卡对, 共 Y 个用例`；
- `===== 用例执行 =====`：
  - OS 级分组计划（每个 OS 对带 `[P1]`、`[P2]` 短标签，按 `client <目的OS>->server <源OS>` 展示）；
  - 每个 OS 对打印 server 启动和结束，均带源 OS IP，如 `[P1] 启动 141.61.50.28 上的 server（本地）`、`[P1] 结束 141.61.50.28 上的 server`；
  - 逐用例按 client 视角打印 `[Pn] 用例 i/N: <目的IP>:NPU<d>-><源IP>:NPU<s> [test_success|test_fail|无结果，判失败]`，client 端在前、server 端在后；远程目的 OS 通过 SSH 流式输出，每完成一组卡对（默认 8 个）立即打印该组结果，不必等整个 OS 对结束；目的 OS 是控制机时 client 在本地执行，脚本整体结束后再打印；
- `===== 结果汇总 =====`：每个 OS 对的 `test_success` / `test_fail` / 无结果统计和耗时，以及总体结果；随后生成 Excel 结果矩阵并打印 `OS mesh 结果矩阵: <路径>`；
- 每个卡对的命令和日志路径只写入 `run.log`，不在控制台打印（控制台仅打印日志目录 `log_dir=...` 与结尾的 `详细过程信息请看 ...`）；
- 判定规则：目的侧每个卡对都必须识别到 `test_success`，否则算失败；未输出 `test_success` / `test_fail` 的卡对（进程异常退出）在逐用例行中标为“无结果，判失败”，计入失败合计；`svm_summary.json` 顶层的 `total.missing` 记录无结果数量、`total.failed` 为 `total.test_fail + total.missing`（每个 OS 对明细里对应 `fail` / `missing`）；
- 异常行不打印到控制台，完整内容在对应 OS 对的 `server.log` 和卡对日志里（目的侧脚本在输出 `@@@SVM_LOG` 标记前异常退出时，可能没有对应卡对日志文件）；
- 加 `-show-output` 时打印全部源侧 server 与目的侧原始输出和卡对结果。

日志目录：`sprinkler_logs/svm_bandwidth/<时间戳>/`

| 文件 | 说明 |
| --- | --- |
| `run.log` | 结构化过程日志、完整命令、每个卡对的结果明细 |
| `os-<源IP>-to-<目的IP>/server.log` | 每个 OS 对的源 OS server 原始输出 |
| `os-<源IP>-to-<目的IP>/<源IP>-npu<i>-<目的IP>-npu<j>.log` | 每个 OS 对的卡对独立原始输出（成功/失败都有） |
| `svm_summary.json` | OS 数量（`os_count`）、每个 OS 对明细（`os_pairs`）、总用例数和是否通过（`total` / `pass`） |
| `svm_os_mesh_summary.xlsx` | OS 对结果矩阵：行为源 OS IP、列为目的 OS IP，仅实际执行方向有值（`成功数/卡对总数`），全通过绿色，否则红色 |

## 注意事项

1. **路径与权限**：本机解析后的 `-svm-path` 和 `-cann-path` 需在各 OS 上一致存在；远端会自动 `chmod +x` 并校验可执行，只读共享盘需提前加权限。
2. **OS 免密**：控制机需能免密登录每台非本机 OS（使用 `~/.ssh/id_rsa`）；未配置时用 `-node` / 表格中的密码（或交互输入）自动写入公钥并复查，失败则终止。非交互终端且没有密码时无法自动配置。
3. **目标选择**：指定 `-node` / `-xlsx` / `-sp` / `-ca` / `-ip` 任一参数即走多机；未指定任何目标选择参数时按单机执行。未传 `-xlsx` 时结构化 `-node` / `-sp` / `-ca` 会使用默认目录 `sprinkler_config/superpod_<sp>.xlsx`，找不到文件会报错终止。
4. **账号与设备参数**：目标为 CPU OS，账号来自 `-node` / 表格，缺少密码时会交互提示；`-device-num` 需与实际设备数一致。`-port` 只是测试程序的基础端口/ID（每张卡实际用 `port + devid`），不是标准 TCP 端口。
5. **方向与控制机**：每个 OS 对只执行列表中靠前 OS → 靠后 OS 的一个方向；`-node` / 表格指定的是远端目标 OS（不含本机），本机始终自动插入列表最前作为源 OS 参与打流。控制机自身也需要能解析 `-svm-path` / `-cann-path`。
6. **server 生命周期**：server 启动并等待各设备就绪后再执行 client，client 结束后自动结束 server；server 提前退出或 30 秒内未就绪则该 OS 对判失败。个别设备启动失败（如 `Open device app fail`）会记录后继续，相关卡对按失败计入。
7. **结果判定**：目的侧每个卡对都必须识别到 `test_success`，出现 `test_fail` 或无结果卡对即 FAIL；当前不修改进程退出码，结果看控制台 PASS/FAIL。
8. **源侧 IP 与 Server Index**：源 OS 为本机时按目标 OS 做 UDP connect 取出口 IP（失败回退 hostname 解析），多网卡环境建议确认出口地址；目的 OS 为本机时 client 直接在本地执行。每台 OS（含本机）都会查询 `Server Index`，任意两台相同或查询失败即终止。
9. **中断清理**：Ctrl-C 时会结束本次启动的 server/client 进程组并清理临时目录；目标 OS 完全 SSH 不可达时清理可能失败，需要人工确认残留进程。
