# QSICK 实现实况

最后更新：2026-12-15（Milky 状态复核、OneBot poke/已读/频道 cookie 更新）

本目录保存按动作、事件和实测能力整理的现状表。Markdown 只做汇总，逐项字段仍以 CSV 为准。

## 当前口径

| 项目 | 数值 |
|---|---:|
| 动作注册表 `actions.json` | 269 |
| 兼容别名 | 7 |
| 外层端点表（NapCat + SnowLuma 去重） | 264 |
| 新增频道 HTTP 动作 | 16 |

`269` 是 QSICK 内部注册的 actions.json 动作数（不含 `action_list`/`event_list` 两个元动作）；`264` 是按两个客户端动作名去重后的端点表，二者分母不同，不能直接相加。

## 2026-12-15 状态复核

- **Milky**：`get_user_profile`、`get_group_list`、`get_group_info`、`get_resource_temp_url`、`mark_message_as_read`、`get_private_file_download_url`、`persist_group_file` 已恢复；当前 **64 支持 / 1 部分 / 0 不支持**，仅 `get_forwarded_messages` 的旧 `res_id`/无上下文 LongMsg 仍部分。
- **OneBot**：rkey/allocator 修复后 `friend_poke` / `group_poke` / `send_poke` 恢复；`mark_msg_as_read` / `mark_private_msg_as_read` 的 `SsoReadedReport` 实测可用；`get_guild_cookies` 在 2026-12-15 390 实机返回 `p_uin/p_skey/bkn`。
- **QZone**：`set_qzone_msg_right` 仍为部分；2026-12-15 390 实测 `ugc_right=1` 成功，`4/64/16/128` 均返回 `-10083`。新建说说时直接带 64 可显示仅自己，但不等同于 set 动作成功。

## 2026-12-11 频道 HTTP / 事件更新

新增以下动作（实现见 `src/qsick/onebot/actions/guild/channel_http_actions.py`）：

```text
get_guild_cookies
get_guild_and_channel
get_guild_feeds
get_guild_feed_detail
get_guild_feed_comments
get_guild_notices
get_guild_share_url
get_guild_admin_feeds
send_guild_feed
send_guild_feed_comment
send_guild_feed_reply
prefer_guild_feed
like_guild_comment
delete_guild_feed
watch_guild_feed
unwatch_guild_feed
```

对应新增事件：

```text
notice.guild_feed_comment
notice.guild_feed_reply
notice.guild_feed_like
notice.guild_feed_comment_like
```

这些事件由 `watch_guild_feed` 轮询 HTTP 端点产生；第一次轮询只建立基线，不补发历史事件。点赞事件带 `like_count` / `delta`，不保证提供具体点赞用户列表。

动作/事件的逐项状态、参数和实测证据以 CSV 为准；2026-12-15 已在 390 上验证 `get_guild_cookies` 返回 `pd.qq.com` 的 `p_uin/p_skey/bkn`，其余频道 HTTP 动作和事件冒烟仍待补。


## 2026-12-08 Milky / 缓存库更新

- `get_resource_temp_url`：按 FileId 的 appId 路由到 NTV2 OIDB（record/image/video）；2026-12-15 实机缓存 URL 与 NTV2 `0x11C4_200` 均可返回真实地址。
- `persist_group_file`：接入 OIDB `0x6D9_0`；2026-12-15 实机返回 `ok`。
- `get_forwarded_messages`：新增 `forward_contexts` 持久化上下文；`forward_id` 可从库恢复 `chat_type/chat_id/rootMsgId`。2026-12-08 用 390/3098 与 Milky 3099 实测：新发送卡片只传 `forward_id` 即可取回真实节点；旧 `res_id` 由 QQ 返回 `result=5`。2026-12-15 补充 NapCat 形态的 `SsoRecvLongMsg` 请求变体后，强制无上下文 LongMsg 仍未解析出消息，状态仍为部分。
- `mark_message_as_read`：2026-12-15 实机确认 `SsoReadedReport` 成功（`via=SsoReadedReport`），按 `startSequence` 与私聊 `time` 标记；仅失败时保留 `setMsgRead` 回退。
- `get_message`：增加历史回退与 `message_refs` 查找，旧消息不再依赖进程内 `messageRefs`。
- `get_history_messages`：`limit` 按规范限制为 1..30。
- `get_group_notifications`：补齐完整 GroupNotification 联合类型。
- `group_join_request` / `group_invited_join_request` / `group_invitation`：在事件发出前关联 pending notification，填入 `notification_seq` / `invitation_seq`；找不到 pending 行时跳过，不伪造。
- `get_user_profile`：`long_nick` 映射为 `bio/personal_note`；2026-12-15 实机 OIDB 0xFE1_2 已能回填 level/sex/age/country/city/school。
- `get_impl_info`：补 `qq_protocol_version`（启动版本/固定构建）与平台类型；2026-12-08 实机返回 `9.9.33-52230`。
- `get_friend_list` / `get_friend_info`：改用原生 `friend.categories`，补齐 `category_id/category_name`；2026-12-08 实机验证。
- `recall_private_message` / `recall_group_message`：与 reference 的缓存/历史解析一致，已有 retcode 0 证据，状态改为已实现。
- `accept_group_invitation` / `reject_group_invitation`：通知类型码修正为 Invite=22；待真实邀请复测。
- `mark_message_as_read`：2026-12-15 修复后 `SsoReadedReport` 实机返回 `via=SsoReadedReport`；不再只依赖整会话 `setMsgRead`。
- `get_resource_temp_url`：2026-12-15 缓存元素仍返回真实 `gchat.qpic.cn` URL；无缓存路径的 NTV2 OIDB `0x11C4_200` 已返回 `domain/urlPath/rkey`。
- `upload_private_file`：2026-12-08 实机以 base64 文件上传到 2208948865 成功，返回真实 `file_id` 与非零 `msg_id`；接收方缓存里有 `file_10m_md5`。
- `accept_group_invitation` / `reject_group_invitation`：按 NapCat 从 `qun.invite` 卡片合成 `type=1`、`doubt=false` 的通知；2026-12-08 实机同意成功（重试返回 `already agree`），群管理员仍需在群侧通过。

- `get_group_info`：2026-12-15 代码已透传 `remark/create_time/question/announcement/owner`；实机 test 群返回 `description/question/create_time/owner`，宿主未提供 `remark/announcement` 时保持缺省。
- `get_user_profile`：2026-12-15 实机 OIDB 0xFE1_2 已回填 level/sex/age/country/city（如 1410675509：male/18/中国/江苏/level 44）。
- `get_private_file_download_url`：2026-12-15 修复为 `0xE37_1200` + `reserved=0`；实测返回真实下载地址 `via=oidb-0xE37_1200`。
- `persist_group_file`：2026-12-15 实机 `0x6D9_0` 返回 ok，状态改为支持。
- `get_history_messages`：`next_message_seq` 已按最旧消息 seq-1 计算并实机返回。
- `get_message` / `get_history_messages`：friend/group 已实机；temp 在 Lagrange 中同样是 NotSupported，按 reference 口径改为支持。
- `get_group_list`：2026-12-15 实机已对缺字段的群补查 `group.info`，`description/question/create_time/owner` 已返回；`remark/announcement` 仅在宿主提供时出现。




Milky 动作状态（65）：

| 支持 | 部分 | 不支持 |
|---:|---:|---:|
| 64 | 1 | 0 |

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
| 主动 `group_poke` / `friend_poke` / `send_poke` | 2026-12-15 rkey/allocator 修复后已恢复；390 自身测试及 `group_poke` 390→220 生效 |

poke 说明：2026-12-07 当时主动发送失败于 `OIDB 0xED3_1 result=145`；后续定位到 rkey/allocator 发送链问题，修复后主动 poke 已实际生效。此前关于 NapCat `rsp=false` 的推断不是最终根因。

## 相关文件

- `动作类-NapCat-SnowLuma.csv`
- `事件类-NapCat-SnowLuma.csv`
- `动作类-milky.csv`
- `事件类-milky.csv`
- `实测-能力矩阵.csv`
