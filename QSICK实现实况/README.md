# QSICK 实现实况

最后更新：2026-12-07（OneBot v11 / NapCat + SnowLuma 兼容）

本目录保存按动作、事件和实测能力整理的现状表。Markdown 只做汇总，逐项字段仍以 CSV 为准。

## 当前口径

| 项目 | 数值 |
|---|---:|
| 动作注册表 `actions.json` | 251 |
| 兼容别名 | 7 |
| 外层端点表（NapCat + SnowLuma 去重） | 244 |
| 实测支持 / 部分 / 不支持 | 229 / 4 / 11 |

`251` 是 QSICK 内部注册的动作数；`244` 是按两个客户端动作名去重后的端点表，二者分母不同，不能直接相加。

## 2026-12-07 实机验证

测试端口与账号：

- `3098`：3905548034（OneBot v11 HTTP + SSE）
- `3096`：2208948865（OneBot v11 HTTP + SSE）

结果：

| 项目 | 结果 |
|---|---|
| `get_group_detail_info` | 通过；返回群名、人数、描述、问题、置顶、建群时间、群主 |
| `send_msg` / `get_msg` | `message_seq` 一致（实测 1711 / 1711） |
| NapCat 合并转发 `message` | 通过；返回非零 `message_id` |
| SnowLuma 合并转发 `messages` | 通过；返回非零 `message_id` |
| `ArkShareGroup` | 通过；返回群 Ark JSON |
| `send_group_ark_share` | 通过；查询不发送 |
| `ArkSharePeer(user_id)` | 通过；返回 `arkMsg` |
| `send_ark_share(user_id)` | 通过；返回 `arkMsg` |
| `group_msg_emoji_like` | 通过；补齐 `message_id`，双通道去重为一条 |
| `essence` | 通过；补齐 `message_id`、`sender_id`、`operator_id` |
| 入站群/私 poke | 通过；`raw_info` 为列表 |
| 主动 `group_poke` / `friend_poke` / `send_poke` | QQ 拒绝 `OIDB 0xED3_1 result=145` |

poke 说明：NapCat 的 `SendPoke` 构造 `ext:0`、`groupUin/friendUin`、`isReserved=1`，但 `sendOidbPacket(req)` 默认 `rsp=false`，不等待也不解析响应；QSICK 等待响应，所以显示 145。群/私 poke 的入站事件形状正常，主动发送需 QQ 侧支持或改为 fire-and-forget。

## 相关文件

- `动作类-NapCat-SnowLuma.csv`
- `事件类-NapCat-SnowLuma.csv`
- `动作类-milky.csv`
- `事件类-milky.csv`
- `实测-能力矩阵.csv`
