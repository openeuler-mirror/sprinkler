# SVM 打流（多机）

> **<span style="font-size:20px;">sprinkler -svm-bandwidth -svm-path &lt;path&gt; -ip 10.0.0.2 -user root -pwd password</span>**

多机 SVM P2P 打流：参与打流的 CPU OS（本机自动加入，加上传入的目标）两两配对，执行跨机有向卡对 ubmem 打流。每对 OS 中源 OS 跑 server、目的 OS 跑 client，本机通过 SSH 编排；以 client 侧输出的 test_success / test_fail 判定结果。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -svm-bandwidth | 必填 | — | 启用 SVM 打流。 |
| -svm-path | 必填 | — | 测试二进制路径，或包含 lib/host/ 的测试目录；参与打流的所有 OS 上都必须存在且一致。 |
| -cann-path | 选填 | /usr/local/Ascend/cann/set_env.sh | 参与打流的所有 OS 上都必须存在且一致。 |
| -device-num | 选填 | 8 | 设备数，范围 1-16；每对 OS 的卡对数为 N×N。 |
| -rank | 选填 | 0 ~ device-num-1 | 每对 OS 只打这些卡，如 4-7；不指定时打全部 -device-num 张卡。 |
| -port | 选填 | 88888 | 多机打流基础端口/ID，非 TCP 端口，可大于 65535。 |
| -cycles | 选填 | 1 | 源 OS 上 server 的循环次数。 |
| -ipc-size | 选填 | 2097152 | 地址大小。 |
| -incrememt-size | 选填 | 2097152 | offset 大小。 |
| -op-size | 选填 | 2097152 | 操作大小。 |
| -svm-timeout | 选填 | 0 | 每个 client 命令的超时秒数，0 表示不限制。 |
| -pair | 选填 | — | 自定义**有向**卡对，如 0-1,1-0，允许 0-0；指定后忽略 -rank。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 必填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |
| -show-output | 选填 | — | 打印完整原始输出。 |

## 示例

```bash
# 本机作源 OS，10.0.0.2 作目的 OS
sprinkler -svm-bandwidth -svm-path /path/to/hlt_host_devmm_test -ip 10.0.0.2 -user root -pwd password -device-num 8

# 多台远程（本机 + 3 台远程，共 4 个 OS）
sprinkler -svm-bandwidth -svm-path /path/to/hlt_host_devmm_test -ip 10.0.0.2,10.0.0.3,10.0.0.4 -user root -pwd pwd1,pwd2,pwd3 -device-num 8
```

## 执行结果样例

**控制台摘要**（两台机器，8 卡）

```text
OS mesh: 本机 10.0.0.1 作为源 OS 加入
OS mesh: 2 个 OS, 1 对, 每对 64 个卡对, 共 64 个用例
[P1] 启动 10.0.0.1 上的 server（本地）
[P1] 用例 1/64: 10.0.0.2:NPU0->10.0.0.1:NPU0 [test_success]
...
[P1] 结束 10.0.0.1 上的 server
OS mesh 结果矩阵: .../svm_os_mesh_summary.xlsx
```

**OS 对结果矩阵**（svm_os_mesh_summary.xlsx）：只填实际执行方向的单元格，内容为 test_success 数/卡对总数（如 64/64），全部通过为绿色，否则为红色。

## 结果与判定

- 判定：目的侧每个卡对都识别到 test_success 才通过；无结果 / test_fail 计入失败。
- 无结果：未输出 test_success / test_fail 的卡对标“无结果，判失败”。
- 退出码：不改变进程退出码，以控制台 PASS/FAIL 为准。
- 日志：sprinkler_logs/svm_bandwidth/&lt;时间戳&gt;/（run.log、os-源IP-to-目的IP/、svm_summary.json、svm_os_mesh_summary.xlsx）。
