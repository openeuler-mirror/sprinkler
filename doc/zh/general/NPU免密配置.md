# NPU 免密配置

> **<span style="font-size:20px;">sprinkler -no-pass</span>**
>
> **<span style="font-size:20px;">sprinkler -no-pass -hwpw '<HwHiAiUser密码>' -rtpw '<root密码>'</span>**（指定密码并写入配置）

配置 Host → Device 的 SSH 免密；配置完成后可通过 `ssh root@npu<N>`（`N` 为卡号）登录对应 NPU OS。

## 示例

### 1. 使用默认密码配置

```bash
sprinkler -no-pass
```

读取 `~/.sprinkler/config.conf` 中保存的密码，按默认 8 卡并行配置免密。

### 2. 查看当前密码

```bash
sprinkler -no-pass -showpw
```

显示 `~/.sprinkler/config.conf` 中当前生效的 HwHiAiUser 与 root 密码，并将密文转为明文后打印。

### 3. 明文指定密码并更新配置

```bash
sprinkler -no-pass -hwpw '<HwHiAiUser密码>' -rtpw '<root密码>'
```

传入的密码会写回 `~/.sprinkler/config.conf`。

### 4. 调整并行卡数

```bash
sprinkler -no-pass -jobs 4
```

### 5. 在代码中复用免密配置

```python
from sprinkler.auto.base.no_pass_hook import no_pass

@no_pass
def collect_logs(args):
    ...
```

首次调用时检测 `~/.sprinkler/config.conf` 是否存在、`ssh root@npu<N>` 是否可免密登录；任一不满足则自动执行一次 `no_pass_check`（等价于 `sprinkler -no-pass`），同一进程内配置成功后不再重复执行。被装饰函数带 `args` 参数时直接复用，否则回退到 `sprinkler.arguments.get_args()`，以便继承 `-hwpw`/`-rtpw`/`-jobs`。

## 参数说明

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-no-pass` | — | 配置 Host → NPU OS 的 SSH 免密 |
| `-showpw` | — | 显示 `~/.sprinkler/config.conf` 中的密码明文并退出，需与 `-no-pass` 一起使用 |
| `-hwpw` | — | HwHiAiUser 用户登录 NPU OS 的密码；指定后更新配置文件 |
| `-rtpw` | — | root 用户登录 NPU OS 的密码；指定后更新配置文件 |
| `-jobs` | `8` | 并行执行的卡数 |

## 执行结果样例

**配置文件**（`~/.sprinkler/config.conf`）

```ini
# 密码以密文保存，可通过 sprinkler -no-pass -showpw 查看明文
# 可直接改为明文密码，或通过 -hwpw/-rtpw 传参修改
HwPassword=ENC:zE0yAVCt3aMqzb4=
RootPassword=ENC:zE0yAVCt3qE42w==
```

**默认密码配置**

![默认密码配置](../figures/nopass_1.png)

**查看密码**

![查看密码](../figures/nopass_2.png)

**明文输入密码**

![明文输入密码](../figures/nopass_3.png)

## 采集与判定

1. 读取 `~/.sprinkler/config.conf` 中的 `HwPassword` 与 `RootPassword`；配置文件不存在时写入内置默认密码（密文保存）。
2. 解析 Host-Device 对应关系与 EID 对，获取本机各 NPU 的登录地址。
3. 按 `-jobs` 并发为本机配置到各 NPU OS 的 SSH 公钥免密，配置完成后可用 `ssh root@npu<N>` 登录。
4. 指定 `-hwpw` / `-rtpw` 时先更新配置文件；指定 `-showpw` 时仅打印生效密码并退出，不执行配置。
5. 配置日志输出到终端，可按卡查看成功或失败信息。

## 注意事项

- 密码以密文保存在 `~/.sprinkler/config.conf`（root 用户为 `/root/.sprinkler/config.conf`）；也可直接改为明文密码，或通过 `-hwpw` / `-rtpw` 传参修改。
- 密码含特殊字符时需使用单引号包裹，避免被 Shell 解释。
