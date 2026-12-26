# NPU 免密配置

> **<span style="font-size:20px;">sprinkler -no-pass</span>**

配置本机或远程 CPU OS 节点到其 NPU OS 的 SSH 免密（Host → Device），完成后可用 ssh root@npu&lt;N&gt; 登录 NPU OS。

## 参数

| 参数 | 必填/选填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| -no-pass | 必填 | — | 配置 Host → NPU OS 的 SSH 免密（本机或远程目标）。 |
| -showpw | 选填 | — | 显示配置中的密码明文并退出，需配合 -no-pass。 |
| -hwpw | 选填 | — | HwHiAiUser 登录 NPU OS 的密码，会写入配置文件。 |
| -rtpw | 选填 | — | root 登录 NPU OS 的密码，会写入配置文件。 |
| -jobs | 选填 | 8 | 并行执行的卡数。 |
| -ip / -user / -pwd / -node / -sp / -ca / -xlsx | 选填 | — | 支持远程多目标执行，用法见 [远程目标选择指南](远程目标选择指南.md)。 |

## 示例

```bash
# 配置本机
sprinkler -no-pass

# 配置远程 CPU OS 节点
sprinkler -no-pass -ip 10.0.0.2 -user root -pwd password
```

## 执行结果样例

**配置文件**（~/.sprinkler/config.conf）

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

## 结果与判定

- 配置成功后可 ssh root@npu&lt;N&gt; 登录 NPU OS；密码保存在 ~/.sprinkler/config.conf 的 HwPassword / RootPassword。
- -hwpw / -rtpw 会更新配置；-showpw 打印明文并退出；远程模式会重写目标 CPU OS 的 SSH 配置和免密密钥。
- 日志：sprinkler_logs/no_pass/nopass_&lt;时间戳&gt;.log。

## 常见问题

### 密码含特殊字符时配置失败

密码含特殊字符时需使用单引号包裹，避免被 Shell 解释。

### 连接 NPU OS 时提示 Connection refused

说明 Device OS 禁止登录，需要更换 debug 版本的固件与驱动包后才能配置。
