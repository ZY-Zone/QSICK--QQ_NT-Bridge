# `#sign` 数字签名插件

## 用法

在签名实例收到消息时：

| 消息 | 签名输入 |
| --- | --- |
| `#sign` | `75411`（默认值） |
| `#sign75411` | `75411` |
| `#sign 75411` | `75411` |

- 数字按 ASCII 字符串保存，前导零也会保留（例如 `#sign0007` 签 `0007`）。
- 数字只接受 ASCII 0-9。
- 只有收到消息的账号是签名实例（账户管理中 `kind=signature`）时才处理。
- 成功时在原会话回复纯签名结果的十六进制字符串；失败时回复 `签名失败`，详细错误写入日志。
- 自身发出的消息不处理。插件没有发送者白名单，能被发消息到签名实例的会话都能触发。

## 实现链路

1. `plugins/sign_number` 匹配 `#sign`；
2. 通过 QSICK action `sign_number` 调用签名协议操作 `sign.number`；
3. 签名实例的 `SignerClient.sign_number()` 调用 QSICK-sign 的 `/sign/number`；
4. QSICK-sign 只使用纯 Rust 签名器，默认以 `wtlogin.login`、`seq=1`、数字
   ASCII 字节作为输入，不会回退到 `wrapper.node`。

QSICK-sign 的 `/sign/number` 接口在 `--mode pure` 和 `--mode hybrid` 下使用纯
签名器；`--mode wrapper` 会返回 HTTP 400。当前签名实例指向的 QSICK-sign
服务需要升级到包含这个接口的版本，否则插件会回复 `签名失败`。

## 相关文件

- `plugins/sign_number/basic.json`、`plugins/sign_number/plugin.py`
- `src/qsick/onebot/actions/system/sign_number.py`
- `src/qsick/signature/protocol/signer.py`
- `src/qsick/signature/protocol/engine.py`
