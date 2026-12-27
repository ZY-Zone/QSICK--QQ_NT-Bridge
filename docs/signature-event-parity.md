# 签名模式事件 / Milky / Web 能力对标审计

日期：2026-12-27

范围：比较 hook/pipe 与签名模式实际产生的可观察事件，以及同一事件在
OneBot v11 / Milky 下的转换。目录中存在但 QSICK 代码没有生产方的名字不记作
签名差异；原生 hook 有生产、签名没有的才算缺口。

## 本轮补齐

### 群文件上传通知 `notice.group_upload`

headless/pipe 的 `headless_notices.cjs` 把群消息中的 `fileElement` 转成
`notice.group_upload`；QQ 不单独发群文件通知。签名模式没有原生 `fileElement`，
此前只有带 `file` 段的消息事件。

`MessageLayer` 现在在发布 `message.group` / `message.sent` 后，按相同条件从规范
消息元素派生 `notice.group_upload`：

- 仅群聊；仅 `type=file` 且 `file_name` 非空（与 headless 跳过无名字文件一致）；
- 每个文件元素一条通知；消息事件与通知共存，通知在消息事件之后；
- 历史加载不走 `_emit_message`，不会回放通知；
- payload 与 headless 一致：`group_id`、`user_id`、`file:{id,name,size,busid}`；
  `id` 取 `file_id` 或 `md5`，`busid` 取文件元素的 `bus_id`/`busid`，签名 SSO
  元素没有原生 `fileBizId` 时才使用 QSICK 群文件默认值 102；
- 不新增签名命令，QSICK-sign 无改动。

目标实测账号（测试群、临时文本文件）：

- OneBot：收到 1 条 `message_sent(group)`（带 file 段）和 1 条
  `notice.group_upload`；群号、发送者与 file id/name/size/busid 均与上传结果
  匹配；
- Milky：收到 1 条 `message_receive` 和 1 条 `group_file_upload`；字段同样匹配；
- 测试群文件已删除，`get_group_root_files` 复核不存在；上传消息已撤回成功；
  之前探测产生的 test 文件前缀文件/消息未发现残留；
- 事件流控制：一次好友 pin→unpin 产生 2 条 `notice.peer_pin`，好友 pin 已恢复。
- 本轮实机路径是本号上传触发的消息推送；入站群文件消息走同一 `_emit_message`
  路径，由离线测试覆盖。
- 证据：`../../QSICK-sign/logs/live-group-upload-event-20261227.txt`。

### 私聊文件上传事件 `friend_file_upload`（实机复核）

`friend_file_upload` 的派生规则早已在 Milky 适配器中实现（离线单测见
`tests/test_milky_friend_file_upload.py`）。2026-12-27 在目标账号自聊中用公开
`upload_private_file` 发送临时文本文件，同时订阅 OneBot v11 与 Milky 的
`/api/debug/events` 调试事件流：

- `upload_private_file` 返回 status=ok/retcode=0，`message_id`、`file_id` 均存在；
- Milky 事件流收到 1 条 `message_receive`（friend 场景，带 1 个 file 段）与 1 条
  `friend_file_upload`；后者 `user_id`、`file_id`、`file_name`、`file_size`、
  `file_hash`、`is_self` 六个字段均存在，`is_self=true`，`user_id` 为本账号，
  `file_id`/`file_name`/`file_size` 与上传结果一致；
- OneBot 事件流收到 1 条 `message_sent`（private/friend，带 file 段）；OneBot 侧没有
  独立的朋友文件通知，符合协议设计；
- 实测 `file_hash` 为存在但为空的字符串，遵循“拿不到 TriSHA1 时留空、不用 MD5
  冒充”的规则；
- 随后 `delete_msg` 返回 status=ok/retcode=0；自身会话的
  `get_friend_msg_history`（请求 20 条、返回 7 条）不再包含该测试文件；本机临时文件
  已删除；
- 本轮无代码改动，不新增签名命令，QSICK-sign 无改动；
- 限制：本轮实机的是自发路径（`is_self=true`）；来自他人的私聊文件与自发消息共用
  内部消息/派生路径，但本轮没有第二个账号可做入站实机复核。

证据：`../../QSICK-sign/logs/live-friend-file-upload-event-20261227.txt`。

## 其他已有覆盖

- **群名片变更 `notice.group_card`**：由 QSICK Runtime 对所有传输的消息名片缓存
  进行比较后产生；签名消息带 `sender_card`，走同一路径。
- **已知灰条等价事件**：签名没有原生灰条通道，但 Runtime 把非消息 MsgPush 交给
  共享 `olpush.PushEventMapper`，并传 `gray_tip_channel=False`。有 OLPush 来源的
  群禁言/改名/头衔/撤回/精华、戳一戳、群表情回应、好友添加/撤回、请求和资料
  点赞等仍由共享解码器产生。未找到 OLPush 来源的灰条形态仍需按来源逐个确认，
  不能仅凭事件名已有转换器宣称覆盖。
- **其它 OLPush 事件**：群成员进退、管理员任免、邀请等非消息帧经同一桥接路径
  进入共享解码器。
- **Milky**：转换层与 OneBot 共用同一批内部事件；`notice.group_upload` 已实测转为
  `group_file_upload`。`friend_file_upload` 由 Milky 适配器从带文件的私聊消息派生，
  本轮已在自聊路径实机复核（见上）。
- **频道 / Web**：频道 HTTP actions 与 `GuildEventWatcher` 通过
  `domain_cookies(ctx, "pd.qq.com")` → `qzone.credentials` 使用 pd.qq.com 的
  p_skey；签名引擎的 `qzone.credentials` 已返回 `pd_qq_com`，所以签名侧具备同一
  入口，不需要额外签名 op。`get_guild_list` / `get_guild_service_profile` 在
  headless 侧只有空 stub，没有可核对的 service payload 契约，不计入基线。
  2026-12-27 只读复核：签名模式 `get_cookies(domain="pd.qq.com")` 可取到
  uin/p_uin/p_skey，凭证链可用；但上述两个频道动作在 headless 侧没有真实实现
  （不计入基线），签名侧返回 1502，无法枚举 guild_id，因此频道 action/watch 仍未
  实机验证。

## 当前限制与缺口

1. **在线文件元素**：headless codec 识别 elementType 23/30 并输出 `onlinefile`
   段；签名消息解析尚未覆盖，且 `get_online_file_msg`、`send_online_file`、
   `receive_online_file`、`refuse_online_file`、`cancel_online_file` 五个动作都
   仍缺协议 op。在线文件已被 QQNT 弃用，群聊发送还会被客户端判为发送异常。
2. **未知/伪造灰条**：headless 提取器会对形状未知且发送者是真实用户的 JSON 灰条
   发 `notice.notify.gray_tip`；签名 SSO 消息不含原生灰条元素，无法用纯协议重建
   这类事件。已知事件可由 OLPush 重建，但未知形态是独立限制。
3. **目录中存在但 QSICK 未见生产方的名字**：`message.temp`（headless codec 明确
   跳过临时会话）、`notice.online_file_receive`、`notice.online_file_send`、
   `notice.offline_file`、`notice.client_status`、`notice.notify.lucky_king`、
   `notice.notify.honor` 以及输入状态通知。它们目前不是签名与 hook 之间的实际
   差异；若 hook 以后接上这些来源，需要同步补签名来源。

## 回归与证据

- 签名协议套件：313 passed，2268 deselected（Round9 最近一次全量回归；本轮未改
  签名协议代码）。
- 新增事件单测：`tests/test_signature_protocol_events.py`。
- 定向目录/能力测试：97 passed。
- 相关动作/注册表/元数据回归：85 passed（上轮验证；本轮未改这些路径）。
- 2026-12-27 私聊文件事件复核：`tests/test_milky_friend_file_upload.py` 与
  `tests/test_signature_protocol_events.py` 15 passed；本轮未改签名协议/事件代码。
- 实机日志：`../../QSICK-sign/logs/live-group-upload-event-20261227.txt`、
  `../../QSICK-sign/logs/live-friend-file-upload-event-20261227.txt`。
- 动作缺口和动作级证据仍见
  [signature-hook-parity.md](signature-hook-parity.md)。
