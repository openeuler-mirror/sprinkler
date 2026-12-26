# SVM 打流（单机）

> **<span style="font-size:20px;">sprinkler -svm-bandwidth -svm-path &lt;path&gt;</span>**

单机多卡之间的 SVM P2P 打流自检，在 -device-num 张卡之间执行有向卡对 ubmem 打流。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -svm-bandwidth | 必填 | — | 启用 SVM 打流。 |
| -svm-path | 必填 | — | 测试二进制路径，或包含 lib/host/ 的测试目录。 |
| -cann-path | 选填 | /usr/local/Ascend/cann/set_env.sh | 执行前 source 的 CANN 环境脚本。 |
| -device-num | 选填 | 8 | 设备数，范围 1-16。 |
| -rank | 选填 | 0 ~ device-num-1 | 只打这些 NPU 卡号，如 4-7、4,5,6,7；不指定时打全部 -device-num 张卡。 |
| -svm-mode | 选填 | mode2 | 分组方式，见下文「分组模式」。 |
| -pair | 选填 | — | 自定义**有向**卡对，如 0-1,2-3；指定后忽略 -rank。 |
| -single | 选填 | — | 每个卡对只测一个方向。 |
| -cycles | 选填 | 1 | 用例循环次数。 |
| -dst-open-num | 选填 | 2 | dst 进程 open 的次数。 |
| -ipc-size | 选填 | 2097152 | 地址大小。 |
| -pg-type | 选填 | 1 | 页大小：0 小页、1 大页、2 巨页。 |
| -svm-timeout | 选填 | 0 | 每个用例的超时秒数，0 表示不限制。 |
| -show-output | 选填 | — | 打印完整原始输出。 |

### 分组模式

组间串行、组内并发：组内用例同时启动，该组全部结束后才启动下一组。

| 模式 | 行为 | 8 卡时的执行次数 |
| --- | --- | --- |
| mode2（默认） | 每轮 4 个互不共用卡的卡对并发（如首轮 NPU0->NPU1、NPU2->NPU7、NPU3->NPU6、NPU4->NPU5），轮转赛程 + 反向轮覆盖全部有向卡对 | 14 轮 × 4 并发 |
| mode1 | 按 NPU 分组，一个 NPU 同时向其余 NPU 打流 | 8 组 × 7 并发 |
| mode3 | 所有卡对作为一组一次性并发 | 1 组 × 56 并发 |

加 -single 后每个无序卡对只打一个方向，8 卡时用例数减半：

| 模式 | -single 时 8 卡的执行次数 |
| --- | --- |
| mode2 | 7 轮 × 4 并发（28 个） |
| mode1 | 7 组，每组 7/6/5/4/3/2/1 个并发 |
| mode3 | 1 组 × 28 并发 |

mode3 总耗时最短，但会一次性拉起全部进程（单方向 28 个、双方向 56 个），资源紧张时可能失败，建议先用 mode2 验证。

## 示例

```bash
# 全量卡对（8 卡默认 mode2，共 56 个用例）
sprinkler -svm-bandwidth -svm-path /path/to/hlt_host_devmm_test -device-num 8

# 指定有向卡对
sprinkler -svm-bandwidth -svm-path /path/to/hlt_host_devmm_test -device-num 8 -pair "0-1,0-2,0-3,0-4"
```

## 执行结果样例

**全量卡对结果摘要**（8 卡，mode2）

```text
St pass 应该出现次数为: 56 实际出现次数: 56
test_success 次数: 56, test_fail 次数: 0
```

**控制台输出**（实际每行会带 时间 | 级别 | svm_bandwidth |  前缀，下面省略）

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

## 结果与判定

- 判定：识别到 test_success 才通过；test_success 次数等于预期且无 test_fail / 无结果时 PASS。
- 无结果：进程未输出 test_success / test_fail 时按失败计。
- 退出码：不改变进程退出码，以控制台 PASS/FAIL 为准。
- 日志：sprinkler_logs/svm_bandwidth/&lt;时间戳&gt;/（run.log、svm_summary.json 等）。
