# SVM 打流（单机）

> **<span style="font-size:20px;">sprinkler -svm-bandwidth -svm-path <path> -device-num 8</span>**
>
> **<span style="font-size:20px;">sprinkler -svm-bandwidth -svm-path <path> -device-num 8 -svm-mode mode1</span>**（指定分组模式）

单机（框内）多卡之间的 SVM P2P 打流自检，调用 `hlt_host_devmm_test` 的 `st_svm_p2p_test_009` 用例，在 `-device-num` 张卡之间执行有向卡对。`St pass` 用于进度统计，最终结果以 `test_success` / `test_fail` 为准。

## 示例

### 1. 全量卡对（默认 mode2）

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -device-num 8
```

也可以只传测试目录，工具会自动去 `lib/host` 下找：

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test \
  -device-num 8
```

两种写法均执行 `8 × 7 = 56` 个有向用例，汇总输出 `St pass 应该出现次数为: 56 实际出现次数: 56`、`test_success 次数: 56, test_fail 次数: 0`。

### 2. 按 NPU 分组（mode1）

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -device-num 8 \
  -svm-mode mode1
```

### 3. 全量并发（mode3）

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -device-num 8 \
  -svm-mode mode3
```

### 4. 指定卡对

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -device-num 8 \
  -pair "0-1,0-2,0-3,0-4"
```

`-pair` 是**有向**卡对，上面只执行 4 个用例；需要双向测试时显式写出两个方向：`-pair "0-1,1-0,0-2,2-0"`。

传了 `-pair` 时仍按 `-svm-mode` 分组：`mode2` 把共用卡的对分到不同轮，`mode1` 按 NPU 聚合，`mode3` 全部一次并发。

### 5. 只打部分卡（`-rank`）

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -device-num 8 \
  -rank 4-7
```

只在 NPU4~NPU7 之间打流：默认 `mode2` 为 12 个有向用例，加 `-single` 为 6 个。`-device-num` 仍需覆盖最大卡号（`-rank 4-7` 要求 `-device-num >= 8`）；与 `-pair` 同用时以 `-pair` 为准。

### 6. 单方向（`-single`）

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -device-num 8 \
  -single
```

每个无序卡对只打一次（`0-1` 打过就不打 `1-0`），8 卡共 28 个用例；与 `-pair` 同用时，反向重复的卡对会自动去掉。

### 7. 查看完整原始输出

```bash
sprinkler -svm-bandwidth \
  -svm-path /mnt/share/test/test/lib/host/hlt_host_devmm_test \
  -device-num 8 -show-output
```

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-svm-bandwidth` | — | 启用 SVM 打流 |
| `-svm-path` | 无（必填） | 测试二进制路径，或包含 `lib/host/` 的测试目录（目录本身是 `lib/host` 也可）。传目录时优先找 `lib/host/hlt_host_devmm_test`，其次使用 `lib/host` 下唯一可执行文件（无可执行文件时为唯一候选文件）；解析后自动 `chmod +x` 并 `cd` 到二进制所在目录 |
| `-cann-path` | `/usr/local/Ascend/cann/set_env.sh` | 执行前 `source` 的 CANN 环境脚本 |
| `-device-num` | `8` | 设备数，范围 `1-16`；决定全量卡对数 `N*(N-1)`，也用于 `-pair` 卡号校验 |
| `-rank` | `0-7` | 复用 urma-bandwidth 的卡号选择：只打这些卡，如 `-rank 4-7` 或 `-rank 4,5,6,7`。未显式传入时使用全部 `-device-num` 张卡；必须落在 `0 ~ device-num-1` 内；与 `-pair` 同用时以 `-pair` 为准 |
| `-svm-mode` | `mode2` | 分组方式，见“分组模式” |
| `-pair` | 空 | 自定义**有向**卡对，如 `0-1,2-3`；源和目的不能是同一张卡 |
| `-single` | 关闭 | 单方向：每个无序卡对只打一次，全量时编号小的 NPU 作为起点，8 卡 = `8×7/2 = 28` 个用例；与 `-pair` 同用时自动去掉反向重复（保留首个方向） |
| `-cycles` | `1` | 用例循环次数，对应命令第 4 个参数 `case_loop_cnt` |
| `-dst-open-num` | `2` | 目的进程打开次数 |
| `-ipc-size` | `2097152` | 共享内存大小 |
| `-pg-type` | `1` | 页大小，可选 `0/1/2` |
| `-svm-timeout` | `0` | 每个用例命令的超时秒数，`0` 表示不限制；设置后命令前会加 `timeout -k 5 Ns` |
| `-show-output` | 关闭 | 打印完整原始输出（仍会写原始日志文件） |

### 分组模式

组间串行、组内并发：组内用例同时启动，该组全部结束后才启动下一组。

| 模式 | 行为 | 8 卡时的执行次数 |
| --- | --- | --- |
| `mode2`（默认） | 每轮 4 个互不共用卡的卡对并发（如首轮 `NPU0->NPU1、NPU2->NPU7、NPU3->NPU6、NPU4->NPU5`），轮转赛程 + 反向轮覆盖全部有向卡对 | 14 轮 × 4 并发 |
| `mode1` | 按 NPU 分组，一个 NPU 同时向其余 NPU 打流 | 8 组 × 7 并发 |
| `mode3` | 所有卡对作为一组一次性并发 | 1 组 × 56 并发 |

加 `-single` 后每个无序卡对只打一个方向，8 卡时用例数减半：

| 模式 | `-single` 时 8 卡的执行次数 |
| --- | --- |
| `mode2` | 7 轮 × 4 并发（28 个） |
| `mode1` | 7 组，每组 7/6/5/4/3/2/1 个并发 |
| `mode3` | 1 组 × 28 并发 |

`mode3` 总耗时最短，但会一次性拉起全部进程（单方向 28 个、双方向 56 个），资源紧张时可能失败，建议先用 `mode2` 验证。

## 执行结果样例

**全量卡对结果摘要**（8 卡，`mode2`）

```text
St pass 应该出现次数为: 56 实际出现次数: 56
test_success 次数: 56, test_fail 次数: 0
```

**控制台输出**（实际每行会带 `时间 | 级别 | svm_bandwidth | ` 前缀，下面省略）

```text
===== 前置检查 =====
log_dir=...
svm_path: ...（仅当传入路径被解析为不同路径时显示）
本地模式: device_num=8, 分组模式=mode2(互斥卡对), 14 组, 预期用例数=56
组 1/14: NPU0->NPU1, NPU2->NPU7, NPU3->NPU6, NPU4->NPU5 (4 个并发)
===== 用例执行 =====
PASS | 用例 1/56: NPU0->NPU1 [test_success]
FAIL | 用例 2/56: NPU0->NPU7 [test_fail]
===== 结果汇总 =====
test_success 次数: ...
```

## 采集与判定

1. 解析 `-svm-path`（文件直接用；目录则在 `lib/host` 下查找），自动 `chmod +x`，再校验 `-cann-path` 本机存在；
2. 按 `-pair` 或全量生成有向卡对；`-single` 时每个无序卡对只保留一个方向；
3. 按 `-svm-mode` 拆分并发组；
4. `cd` 到二进制所在目录，`source` CANN 环境脚本；
5. 逐组执行：组内用例后台启动，该组 `wait` 结束后再启动下一组；
6. 统计 `St pass`、`test_success`、`test_fail` 和未产生结果的卡对；只有 `test_success` 次数等于预期（无失败、无无结果）才判定 PASS。

**判定规则**：只有识别到 `test_success` 才算通过。某个卡对进程没有输出 `test_success` / `test_fail`（例如异常退出）时，汇总会按编号补一条 `用例 X/Y: NPUi->NPUj [无结果，判失败]`（最多逐条打印前 20 个，超过时追加 `... 共 N 个卡对未产生结果`）；未产生结果计入失败合计。`svm_summary.json` 的 `missing` 记录无结果数量，`failed` 为 `test_fail + missing`。

**输出与日志**

控制台按 `===== 前置检查 =====`、`===== 用例执行 =====`、`===== 结果汇总 =====` 三段显示，默认只显示分组计划和每个用例的结果。每个执行的卡对（无论成功失败）都会单独写一个 `NPU<i>-NPU<j>.log`，不再生成合并的原始日志；控制台不打印每个卡对的命令和日志路径，完整命令记录在 `run.log` 里。异常行不再打印到控制台，完整内容在对应卡对日志里；加 `-show-output` 可打印全部原始输出。

日志目录：`sprinkler_logs/svm_bandwidth/<时间戳>/`

| 文件 | 说明 |
| --- | --- |
| `run.log` | 结构化过程日志、完整命令 |
| `NPU<i>-NPU<j>.log` | 每个卡对的独立原始输出（成功/失败都有），如 `NPU0-NPU1.log` |
| `svm_summary.json` | 模式、分组方式/组数、各项次数、是否通过 |

## 注意事项

1. **必须在二进制所在目录执行**：`hlt_host_devmm_test` 通过 `./libdrvhltdevmm.so` 相对路径加载依赖库，工具已自动 `cd`，无需手动切换。
2. **`-svm-path` 必填**：可传文件或测试目录；传目录时找不到唯一候选二进制（零个或多个）会报错，多个时提示直接指定文件。
3. **执行权限**：解析后自动 `chmod +x`；只读共享盘无法 chmod 时需提前手动加权限。
4. **`-pair` 规则**：卡号必须在 `0 ~ device-num-1`，源和目的不能是同一张卡，重复卡对自动去重；传 `-pair` 后用例数等于卡对数量。
5. **`-single`**：只影响单机打流，全量时用例数从 `N*(N-1)` 降为 `N*(N-1)/2`；与 `-pair` 同用时只保留每个卡对的第一个方向。
6. **结果判定**：不能只看 `St pass`，要求 `test_success` 次数等于预期（无 `test_fail`、无未产生结果）。当前不修改进程退出码，结果看控制台 PASS/FAIL。
7. **中断清理**：Ctrl-C 时会结束本次单机用例的进程组，避免残留测试进程。
