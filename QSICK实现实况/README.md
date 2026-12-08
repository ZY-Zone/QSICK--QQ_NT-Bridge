# QSICK 实现实况

最后更新：2026-12-08（Milky 协议与消息缓存库更新）

本目录保存按动作、事件和实测能力整理的现状表。Markdown 只做汇总，逐项字段仍以 CSV 为准。

## 当前口径

| 项目 | 数值 |
|---|---:|
| 动作注册表 `actions.json` | 253 |
| 兼容别名 | 7 |
| 外层端点表（NapCat + SnowLuma 去重） | 248 |
| 实测支持 / 部分 / 不支持 | 234 / 4 / 10 |

`253` 是 QSICK 内部注册的动作数；`248` 是按两个客户端动作名去重后的端点表，二者分母不同，不能直接相加。

## 2026-12-08 Milky / 缓存库更新

- `get_resource_temp_url`：按 FileId 的 appId 路由到 NTV2 OIDB（record/image/video），不再要求规范外的 `user_id`；已做请求/响应单测，待活体验证。
- `persist_group_file`：接入 OIDB `0x6D9_0`；已做请求体单测，待活体验证。
- `get_forwarded_messages`：新增 `forward_contexts` 持久化上下文；`forward_id` 可从库恢复 `chat_type/chat_id/rootMsgId`。2026-12-08 用 390/3098 与 Milky 3099 实测：新发送卡片只传 `forward_id` 即可取回真实节点；旧 `res_id` 由 QQ 返回 `result=5`。
- `mark_message_as_read`：改用 `SsoReadedReport`，按 `startSequence` 与私聊 `time` 标记，不再整会话 `setMsgRead`；单测覆盖，待活体验证。
- `get_message`：增加历史回退与 `message_refs` 查找，旧消息不再依赖进程内 `messageRefs`。
- `get_history_messages`：`limit` 按规范限制为 1..30。
- `get_group_notifications`：补齐完整 GroupNotification 联合类型。
- `group_join_request` / `group_invited_join_request` / `group_invitation`：在事件发出前关联 pending notification，填入 `notification_seq` / `invitation_seq`；找不到 pending 行时跳过，不伪造。
- `get_user_profile`：`long_nick` 映射为 `bio/personal_note`；宿主没有的 level/country/city/school 仍保持空值。
- `get_impl_info`：补 `qq_protocol_version`（启动版本/固定构建）与平台类型；2026-12-08 实机返回 `9.9.33-52230`。
- `get_friend_list` / `get_friend_info`：改用原生 `friend.categories`，补齐 `category_id/category_name`；2026-12-08 实机验证。
- `recall_private_message` / `recall_group_message`：与 reference 的缓存/历史解析一致，已有 retcode 0 证据，状态改为已实现。
- `accept_group_invitation` / `reject_group_invitation`：通知类型码修正为 Invite=22；待真实邀请复测。
- `mark_message_as_read`：SsoReadedReport 在当前客户端报 `request body decode failed`，已回退 `setMsgRead`；返回 ok 但回退仍会整会话已读，状态保持部分。
- `get_resource_temp_url`：NTV2 `reserved` 改为 0 后实机仍报 `result=145`，未取得 URL，状态保持部分。


Milky 动作状态（65）：

| 支持 | 部分 | 不支持 |
|---:|---:|---:|
| 52 | 13 | 0 |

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
