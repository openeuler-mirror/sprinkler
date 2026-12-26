# Ping 预检

> **<span style="font-size:20px;">sprinkler -ping-check</span>**

检查 CPU 与 NPU、NPU 与 NPU 之间的 ping 连通性。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -ping-check | 必填 | — | 触发 ping 预检。 |
| -mode | 选填 | — | 可选 h2d、d2h、d2d、xd2d、ubg；不指定时按 -rank 卡数自动选择：单卡测 h2d,d2h，多卡测 h2d,d2h,d2d。 |
| -rank | 选填 | 0-7 | 参与检查的 NPU 卡号，支持 0-7、0,2,4、0-3,6。 |
| -pair | 选填 | — | 自定义 D2D 卡对，如 0-1,2-3。 |
| -xboard-pair | 选填 | — | 自定义跨板卡对，如 0-1,2-3。 |
| -same-plane | 选填 | — | 按相同 rank 配对（client rank = server rank）。 |
| -udie | 选填 | udie0、udie1 都测 | NPU udie 编号，取值 0 或 1，仅 xd2d 使用；不传时 udie0、udie1 全选。 |
| -d2d-mode | 选填 | many-to-one | 配对方式：many-to-one（多打一）、one-to-many（一打多）、alltoall（全互打）。 |
| -d2d-main | 选填 | rank 列表第一个 | D2D 模式的中心卡。 |
| -server-rank | 选填 | — | server 端 rank 范围，仅跨板模式使用。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](../general/远程目标选择指南.md)。 |

## 示例

```bash
# 本机全部卡执行 ping 预检
sprinkler -ping-check

# 指定模式与卡号
sprinkler -ping-check -mode h2d,d2d -rank 0-7

# 指定远程 CPU OS，各自执行本机检查
sprinkler -ping-check -ip 10.0.0.2 -user root -pwd password
```

## 执行结果样例

```text
ping_check=started total=14
target=intra_h2d host=127.0.0.1
PASS | CPU->NPU0 cmd=ping6 -c 3 -W 2 -w 6 <eid> -I <eid>
FAIL | NPU0->NPU1 reason=ping failed cmd=ping6 -c 3 -W 2 -w 6 <eid> -I <eid>
ping_check=failed failed=1 failed_targets=NPU0->NPU1
```

## 结果与判定

- 判定：每个 pair ping 成功（丢包率小于 100%）且无失败时通过；存在丢包时标记 WARN。
- 退出码：全部通过 0；存在失败 1；参数或执行异常 2。
- 日志：sprinkler_logs/ping_check/&lt;时间戳&gt;/（run.log、results.json）。
