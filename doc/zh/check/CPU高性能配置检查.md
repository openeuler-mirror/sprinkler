# CPU 高性能配置检查

> **<span style="font-size:20px;">sprinkler -cpu-perf-query</span>**
>
> **<span style="font-size:20px;">sprinkler -cpu-perf-query -node 'IP1,IP2;root,root;pwd1,pwd2'</span>**（查询远程 CPU OS 节点）

只读查询本机或远程 CPU OS 节点的 CPU 高性能调频配置。

## 示例

### 1. 查询本机

```bash
sprinkler -cpu-perf-query
```

### 2. 查询远程 CPU OS 节点

```bash
sprinkler -cpu-perf-query -node 'IP1,IP2;root,root;pwd1,pwd2'
```

### 3. 按集群配置选择节点

```bash
# 集群信息表
sprinkler -cpu-perf-query -xlsx /path/to/superpod_0.xlsx

# 超节点/柜号、结构化 node
sprinkler -cpu-perf-query -sp 0 -ca 1
sprinkler -cpu-perf-query -node "{s0:[c0:0-7,c1:0-6]}"
```

省略目标参数时查询本机。远程批量查询最多 16 线程并发。

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-cpu-perf-query` | — | 触发查询，不指定目标时查询本机 localhost |
| `-node` | 本机 | 节点登录信息 `IP;user;pwd`，或结构化节点选择器 |
| `-xlsx` | — | 集群信息表 `superpod_<sp>.xlsx` 路径或目录 |
| `-sp` / `-ca` | — | 按超节点编号、机柜编号选择节点 |

## 执行结果样例

**本机检查**

节点：node1

高性能调频配置：已开启

| 检查维度 | 结果 | 当前值 | 预期值 | 说明 |
| --- | --- | --- | --- | --- |
| CPU 硬件频率 | 参考 | CPU0：2299MHz<br>CPU1：2299MHz | CPU0：2300MHz<br>CPU1：2300MHz | CPU0：低于标称频率 1 MHz<br>CPU1：低于标称频率 1 MHz |
| CPU 当前调频策略 | 通过 | performance | performance | 当前频率：2.30 GHz |
| 在线 CPU 调频策略 | 通过 | 2/2 符合 | 全部为 performance | 已读取的在线 CPU 均符合 |

## 采集与判定

在目标 CPU OS 上执行以下命令采集配置，并按“检查维度”逐项判定是否为高性能配置：

```bash
lshw -c cpu                      # CPU 型号 / 当前频率 size / 标称频率 capacity
cpupower frequency-info          # 当前策略 governor、当前频率、硬件频率范围
cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor   # 逐核 governor（仅在线 CPU）
```

- **CPU 硬件频率**：对比当前频率与标称频率，低于标称频率时给出差值说明，标记为“参考”。
- **CPU 当前调频策略**：读取当前 `governor`，为 `performance` 时判定“通过”。
- **在线 CPU 调频策略**：逐核读取在线 CPU 的 `scaling_governor`，全部为 `performance` 时判定“通过”，否则列出不符合项。

## 注意事项

- 本命令只做只读查询，不修改任何调频配置。
