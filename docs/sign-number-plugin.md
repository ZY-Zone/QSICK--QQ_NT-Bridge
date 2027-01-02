# `#test` 签名插件

## 用法

在签名实例收到消息时，仅精确匹配 `#test`（忽略首尾空白与引用标记）：

| 消息 | 行为 |
| --- | --- |
| `#test` | 触发签名 |

- 签名内容由 QSICK-sign 服务端固定为 `龚雨心`；服务端无法签中文时回退 `gyx`，
  仍失败则回退 `754`。旧的 `#sign`、`#sign<数字>` 和 `#test<额外内容>` 均不触发。
- QSICK action `sign_number` 仍要求数字字段，插件固定传 `75411`；该值被服务端忽略。
- 只有收到消息的账号是签名实例（`kind=signature`）时才处理。
- 成功时引用触发指令的消息，发送：

  ```text
  --------------BY 55723--------------
  {签名服务器接口返回的签名}
  ```

- 发送后调用 `set_msg_emoji_like` 给触发消息回应表情 `12951`（`set=true`）。
  签名传输目前只支持群消息表情回应；私聊会尝试调用并由宿主记录失败。
- 失败时引用回复 `签名失败`，错误写入日志，不发送表情回应。
- 自身发出的消息不处理。插件没有发送者白名单。

## 实现链路

1. `plugins/sign_number` 精确匹配 `#test`；
2. 通过 QSICK action `sign_number` 调用签名协议操作 `sign.number`；
3. 签名实例的 `SignerClient.sign_number()` 调用 QSICK-sign 的 `/sign/number`；
4. QSICK-sign 只使用纯 Rust 签名器，用固定内容候选 `龚雨心 → gyx → 754`
   依次尝试，返回第一个成功结果的 `value.sec_sign`。调用方不再需要提供数字。

QSICK-sign 的 `/sign/number` 接口在 `--mode pure` 和 `--mode hybrid` 下使用纯
签名器；`--mode wrapper` 会返回 HTTP 400。当前签名实例指向的 QSICK-sign
服务需要升级到包含固定签名内容的版本，否则插件会回复 `签名失败`。

## 相关文件

- `plugins/sign_number/basic.json`、`plugins/sign_number/plugin.py`
- `src/qsick/onebot/actions/system/sign_number.py`
- `src/qsick/signature/protocol/signer.py`
- `src/qsick/signature/protocol/engine.py`
