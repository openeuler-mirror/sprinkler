# CPU 大页内存配置

> **<span style="font-size:20px;">sprinkler -cpu-hugepage</span>**
>
> **<span style="font-size:20px;">HUGEPAGES_COUNT=4096 sprinkler -cpu-hugepage</span>**（指定目标大页数）

在本机配置 CPU HugePages 大页内存，通过读写 `/proc/sys/vm/nr_hugepages` 设置并校验目标大页数量，不涉及寄存器修改。

## 示例

### 1. 使用默认目标值配置

```bash
sprinkler -cpu-hugepage
```

默认目标为 8192 页；若当前页数已大于等于目标值，则跳过配置并判定通过。

### 2. 指定目标大页数

```bash
HUGEPAGES_COUNT=4096 sprinkler -cpu-hugepage
```

通过环境变量 `HUGEPAGES_COUNT` 覆盖默认目标页数。

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-cpu-hugepage` | — | 触发本机 CPU 大页内存配置 |
| `HUGEPAGES_COUNT` | `8192` | 目标大页数，通过环境变量设置 |

## 执行结果样例

**已满足目标值（跳过配置）**

节点：localhost

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| 大页内存配置 | 通过 | 8192 | >= 8192 | 当前页数已满足目标值，跳过写入 |

```text
开始配置CPU大页内存
大页内存已配置: nr_hugepages = 8192 (>= 8192)，跳过配置
```

**配置成功**

节点：localhost

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| 大页内存配置 | 通过 | 8192 | 8192 | 写入后校验一致 |

```text
开始配置CPU大页内存
配置前内存信息:
  MemTotal: ...
  HugePages_Total: 0
设置大页数量: 8192
大页内存配置成功: 8192 页
配置后内存信息:
  HugePages_Total: 8192
验证通过: nr_hugepages = 8192
CPU大页内存配置完成
```

**配置失败**

```text
写入nr_hugepages失败: ...
sudo写入失败: ...
大页内存配置失败
```

## 采集与判定

1. 读取 `/proc/sys/vm/nr_hugepages` 当前页数；已大于等于目标值时跳过配置并判定通过。
2. 未达到目标值时输出 `/proc/meminfo` 中大页与内存相关项，并将目标值写入 `/proc/sys/vm/nr_hugepages`。
3. 直接写入失败时尝试通过 `sudo bash -c "echo ... > /proc/sys/vm/nr_hugepages"` 重试。
4. 写入成功后再次读取 `/proc/meminfo` 并校验 `nr_hugepages` 是否等于目标值；一致判定通过，否则判定失败。
5. 日志位于 `sprinkler_logs/config_hugepage/<时间戳>/run.log`。

## 注意事项

- 仅操作本机，不支持 `-node` / `-ip` 等远程目标选择。
- 修改 `/proc/sys/vm/nr_hugepages` 需要 root 权限或无密码 sudo，权限不足时会配置失败。
- 大页配置会占用宿主内存，请确认目标页数与可用内存匹配；写入仅当前运行期生效，重启后如需保持请另行配置持久化。
- URMA 的 `h2d` / `d2h` 打流前也会自动执行大页检查与配置逻辑。
