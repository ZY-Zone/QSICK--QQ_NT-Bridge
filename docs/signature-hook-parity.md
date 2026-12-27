# 签名模式对标 hook/pipe 动作能力审计

日期：2026-12-27

这份记录比较两套执行同一 QSICK 动作目录的传输：

- **hook/pipe**：QQNT 进程内的正常传输。按 `docs/pipe-injection.md`，动作仍由
  `src/qsick/headless_actions.cjs` 执行，pipe 只负责会话、窗口和动作之外的注入层。
- **signature**：不依赖 QQNT 进程和原生 service 的纯协议传输，只分发
  `SIGNATURE_METHODS` 中列出的 op。

## 审计方法

使用 `tools/onebot_action_audit.py` 对 `src/qsick/onebot/actions` 与
`headless_actions.cjs` 做只读静态审计，并将动作的 `transport_ops` 与
`SIGNATURE_METHODS` 求差。headless 侧可直接执行、本地执行和条件执行的动作计为
hook 可用动作；只注册了适配器但没有可用 handler 的动作不计入基线。

本次静态快照：

- 动作目录：269 个条目，含别名共 276 个对外名称。
- headless/hook 可用动作：169 个（core_local 67、headless_verified_contract 95、
  conditional 7）。
- Signature 分发 op：125 个（新增 `fetch_custom_face_detail`、
  `forward_friend_single_msg`、`forward_group_single_msg`、`ocr_image`、
  `modify_custom_face`、`fetch_custom_face`、`fetch_ptt_text`、
  `_upload_group_notice_image`、`_del_group_notice`、`peer.pin` 与
  `set_qq_avatar`）。

2026-12-27 修正：原静态脚本只扫描未加模块前缀的 `call(...)`，漏掉
`base.call(...)` 与 `base.PayloadAction`。修正后重新生成快照，
`upload_group_file`、`upload_private_file`、`set_qq_avatar`、`set_group_portrait`
由 core_local 改归 headless_verified_contract；可用总数仍为 169。其中前两个已有
签名路径，后两个当时是新增的缺口；`set_qq_avatar` 已在 Round 11 补齐，
`set_group_portrait` 仍未解决。

原静态审计按动作源码中的 op 初筛出 17 个差异；逐项检查动作级 fallback 后：

- `get_recent_contact` 和 `get_recent_contact_list` 在签名传输不接受
  `recent.contacts`/`recent.list` 时会调用 `build_recent_contacts`，已有本地
  消息历史 fallback，实机只读调用也已成功，不属于缺口。
- `forward_group_single_msg` 本轮已实现（详见下文）。
- `ocr_image` 本轮实现公开动作的服务端 OCR 路径（详见下文）。
- `modify_custom_face` 本轮实现 OIDB 0x902E_1 路径（详见下文）。
- `fetch_custom_face` 本轮实现 Faceroam.OpReq 列表路径（详见下文）。
- `fetch_ptt_text` 本轮实现 pttTrans 请求与 0x210/61 结果等待（详见下文）。
- `_upload_group_notice_image` / `_del_group_notice` 本轮通过 qun.qq.com Web
  实现（详见下文）。
- `peer.pin` 本轮通过 OIDB `0x5D6_1`/`0x5D6_18` 实现（详见下文）。
- 剩余 8 个动作仍缺签名传输对应的 op。
- 本轮另外补齐事件路径上的群文件上传通知（不属于动作 op）；事件对标见
  [signature-event-parity.md](signature-event-parity.md)。

## 本轮已补齐

### `forward_group_single_msg` / `forward_friend_single_msg`

SnowLuma 的该动作不是发送合并转发展卡，而是读取源消息内容，再作为普通消息发送
到目标会话；群入口与私聊入口现均进入签名分发，共用同一源消息 fallback 与发送
路径。签名侧现在：

- 优先从签名消息缓存按 `message_id` 取源消息；签名缓存未命中但源消息仍在
  QSICK 持久消息库时，动作层用 `find_message` 取源元素并附
  `_source_elements`/`_source_chat_type` 给签名引擎；两边都没有时明确报错，
  不伪造发送；
- 接受 `group_id`（群目标）或 `user_id`（私聊目标）；
- 用 `copy.deepcopy` 取出缓存元素，经现有 `message.send` 重新编码/上传并发送，
  不修改缓存中的源消息；
- 返回目标消息的 `message_id`。

该动作不需要新的签名命令或 QSICK-sign 命令白名单；它复用 `message.send` 与已有
媒体/消息签名。加入群公告 Web op、peer.pin、Faceroam 与 `fetch_ptt_text`
后方法总数为 122，
已在运行中的签名实例通过 `service.methods` 确认暴露。目标实测账号上已用自聊测试
文本转发到测试群：动作返回 `message_id`，`get_msg` 的目标群与内容均匹配；即时
群历史对普通新消息也暂不返回，因此以 `get_msg` 验证目标。测试源消息、转发消息和
历史对照消息均已撤回。

已知边界：源消息若包含合并转发展卡，现会按源会话拉取卡片节点、按目标会话重新
上传并替换 `res_id`（Round28）；`forward.send`/`send_*_forward_msg` 的
content 为嵌套 node 数组时，现按 SnowLuma 的 3 层上限递归上传 innerForward，
并通过 UUID piggyback action 与 LightApp 预览嵌入外层 LongMsgResult（Round30）。
源消息复制时，源卡片树中的 forward 元素现递归展开到 SnowLuma 的 3 层：
节点仅含一个 forward 时转为 innerForward piggyback，混合内容中的 forward
按目标会话重传并换成新预览（Round31）；`forward.send` 输入节点中的 forward
元素按调用方给定的 resId 作为平面卡片构建，不自动按目标重传。
源消息不在签名消息缓存但仍在 QSICK 持久消息库时，动作层会补源元素；
两边都没有时仍会明确报错。

### `ocr_image`

- 使用 OIDB `0xE07_0` 让 QQ 服务端识别图片；请求字段按 SnowLuma 的
  `oidb-actions/ocr` 结构，并与 NapCat/Lagrange.Core 的 proto 字段号一致。
- 接受公开动作的 `image` 参数：http(s) URL 直接使用；签名缓存图片的
  `file_id`/md5 会先从消息缓存解析；未命中缓存的裸 MD5 使用 QQ 的 gchatpic URL
  规则。不可解析的输入明确报错。
- 返回 SnowLuma 形状 `{texts: [{text, confidence, coordinates}], language}`。
- 输入为本地文件路径或使用 hook 的 `image_path` 时不支持；签名模式若要做本地
  文件 OCR，需要先把图片经 NTV2 上传再交给服务端 OCR，这是另一项独立设计。
- QSICK-sign 的 general OIDB profile 已覆盖 `OidbSvcTrpcTcp.0xe07_0`；Rust
  `extended_command_profiles_match` 定向测试通过，无需重新部署生产二进制。
- 新增离线测试覆盖请求字段、响应文本/坐标解析、body retCode 错误、引擎调度、
  图片 URL 直通和缓存 file_id/md5 解析。
- 目标实测账号上以 http(s) 测试图片 URL 验证通过：动作 retcode=0，返回 1 个文本
  块、language=en；未记录或输出识别文本。缓存 file_id/md5 路径仍由离线测试覆盖。

### `modify_custom_face`

- 使用 OIDB `0x902E_1`、opType=3，请求体字段按 SnowLuma 的 9.9.26-44343
  抓包结构：`f1=1`、`f2=osVersion`、`f3=3`、`f5={f1:{emojiId,md5}, f2:desc}`、
  `f12=1`；OIDB 信封 reserved=0。
- 按 QSICK 动作的实际 hook 契约接收 `emoji_id:int`、`res_id`、`md5`、`desc`；
  以 `res_id` 作为协议 emojiId，md5 在线上按大写传入，desc 显式为空串时允许清空；
  返回 `{emoji_id, res_id, md5, desc}`，与 headless 一致（md5 返回小写）。
- 请求中的 osVersion 现按 active AppProfile（PC 为空），Faceroam qVersion 使用
  `profile.qq_version`（Round24/B7）。早期修改测试曾在 osVersion=`10.0.26200`
  下实机读回/恢复一致；Round24 后只做只读 fetch_custom_face 实机。
- QSICK-sign 的 general OIDB profile 已覆盖 `OidbSvcTrpcTcp.0x902e_1`；Rust
  `extended_command_profiles_match` 定向测试通过，无需重新部署生产二进制。
- QSICK 的 action JSON 要求 NapCat 形态 `emoji_id/res_id/md5/desc`，而网页文档
  依据 SnowLuma 展示 `{emoji_id:string, desc}`。签名传输按 action JSON 和
  headless handler 的实际契约实现；SnowLuma 形态会在 QSICK action 参数校验阶段
  被拒绝，这是动作层契约不一致，不是签名传输缺口。

### `fetch_custom_face`

- 列表读取走 `Faceroam.OpReq`（trpc 裸命令，不是 OIDB）；WeQ 的 sign-policy
  将 `Faceroam.OpReq` 标为 sign none，因此固定无签名调用，不涉及 QSICK-sign
  命令 profile，也无需部署签名器。
- 请求使用 `inner{field1=1, osVersion, qqVersion}`、当前 UIN、`field3=1`、
  `field6=1`；响应读取 item 中的 `faceIds` 与 `bid`，按 `{count, faces}`
  返回，count 缺省/非正时取 100，与 headless 的请求上限一致。
- face 行按 QSICK hook 形状提供可推导字段：`uin`、`resId`、`url`、`md5`、
  `isMarkFace`、`eId`、`epId`；`emoId` 从资源 ID 末段尽力推导。原生本机
  字段 `emoPath`/`emoOriginalPath`/`thumbPath` 为空，`desc` 为空，`isAPNG`
  默认为 false；这些是签名传输没有本机文件/未调用 0x902E 详情接口的边界，
  不是伪造的本机数据。
- 与 headless 一样忽略 SnowLuma 的 `return_type` 参数；hook 返回对象而不是
  URL 数组，签名侧也返回对象。
- 目标实测账号上动作返回 `{count, faces}`，count=3，3 条 face 均有 `resId` 与
  `url`；本机路径、备注等字段按实现为空，未伪造本机数据。

### `fetch_custom_face_detail`

- 先读 Faceroam 列表，再对每个 `emojiId` 与 MD5 发 OIDB `0x902E_1` opType=2，
  OIDB 信封 `reserved=1`；业务体为 `f1=1`、`f2=osVersion`、`f3=2`、
  `f4=repeated {f1: emojiId, f2: 大写 MD5}`。命令由现有 OIDB profile 覆盖，
  无需修改 QSICK-sign。
- 响应 `f1` 为 retcode、`f4` 为条目；备注取 `f3`，旧版回退 `f2`；缺失条目的
  备注回空串，重复/缺失 emoji id 明确报错。`count` 默认 48，`count=0` 不发
  请求。
- 返回 SnowLuma 动作形状数组 `{emoji_id, resId, url, md5, desc}`。签名传输
  manager 只接受 dict，引擎内部返回 `{count, faces}`，公开动作适配器解包为数组。
- 目标实测账号只读 count=2：返回 2 条，字段齐全，resId/MD5 与
  `fetch_custom_face` 列表一致；最终签名方法数 125。QSICK headless 映射仍无该
  动作，本次为签名侧能力。

### `fetch_ptt_text`

- 使用裸 trpc 命令 `pttTrans.TransC2CPttReq`（私聊）/
  `pttTrans.TransGroupPttReq`（群），按 WeQ 的 sign-policy 固定无签名；不涉及
  QSICK-sign 命令 profile，也无需部署签名器。
- 从签名消息缓存按公开 `message_id` 找语音记录；真正的请求 `msgId` 使用
  QQ ContentHead 的原生 `msgId`（field 4），不是 QSICK 事件 `message_id`
  （newId，field 12）。记录中的 uuid/file token、小写 md5、duration、size、
  NTV2 `FileInfo.type.voiceFormat`（field 5→4；缺失时回退 1）用于构造请求。
  历史拉取经 `remember_history` 的语音也可用于转写。
- 同步应答先检查场景结果与 `errCode`，支持已转写到位时的内联文本；否则注册
  等待器，等待 MsgPush `msgType=528/subType=61`，按 `totalLen`/`offset` 重组
  UTF-8 分片，20 秒超时并清理等待器。转写结果 push 是内部信号，不会转发为
  OneBot 事件。
- 返回 headless 兼容的 `{message_id, text}`；找不到消息、无语音、缺少原生
  msgId/uuid/md5、应答错误或超时均明确报错，不返回空串冒充成功。
- 目标实测账号上，先以公开历史动作加载到 2 条入站好友语音，再调用公开
  `fetch_ptt_text`：status=ok、retcode=0，返回非空文本与 message_id；未记录
  转写文本、消息内容、账号或消息 ID。群语音分支与历史/即时缓存差异暂由离线
  测试覆盖。证据见同级 QSICK-sign 仓库的
  `logs/live-fetch-ptt-text-20261227.txt`。

### 群公告图片上传与删除

- 签名传输新增 `_upload_group_notice_image`：通过 qun.qq.com
  `/cgi-bin/announce/upload_img` multipart 上传本地图片，返回
  `{group_id, pic_id, width, height}`；`src/qsick/onebot/actions/group/send_group_notice.py`
  随后用它完成 qun.qq.com 公告发布。
- 签名传输新增 `_del_group_notice`：通过 qun.qq.com
  `/cgi-bin/announce/del_feed` 删除公告，接受 `fid` 或 `notice_id`，返回
  `{group_id, notice_id, ok}`。
- 两者使用签名账号现有的 `qzone.credentials`（clientKey/keyIndex）换取
  qun.qq.com cookie，不新增任何签名 SSO 命令；QSICK-sign 无需修改或部署。
- hook 仍保留 native `Group.uploadGroupBulletinPic` /
  `Group.deleteGroupBulletin` 路径；新增的是 signature 传输自己的 op，未改动
  QSICK 的 action 契约。
- 目标实测账号上已发布带图测试公告：动作成功，公告列表能找到该公告且包含图片；
  随后删除成功，列表复核已不存在。qun.qq.com cookie 链与 `pic_id` 上传路径均实际
  走通。测试公告已删除，测试图片为临时文件。

### `peer.pin`

- 使用 OIDB `0x5D6`，群置顶为 subcommand 1、好友置顶为 subcommand 18；请求体按
  WeQ 的 `set-peer-preference` 结构：`sequence=0`、目标 `uid` 或 `groupId`、
  `item.type` 为 SNS_FRIEND_PIN 13578 / SNS_GROUP_PIN 13569、`domain` 为
  1/11；置顶时 `item.value` 为 4 字节大端时间戳，取消置顶时按 acidify 参考发送
  显式空 bytes 字段。
- 好友目标先从 Directory 缓存解析 UID；无法解析时明确报错。返回
  `{message_scene, peer_id, is_pinned, ok}`，与 headless 一致。
- WeQ sign-policy 将 `OidbSvcTrpcTcp.0x5d6_1`/`0x5d6_18` 记为 sign none；
  默认不签名。`sign_mode=required` 时会按通用 OIDB profile 签名，QSICK-sign
  已覆盖该 OIDB（Rust profile 测试包含这两条），无需改签名器或重新部署。
- 目标实测账号上仅通过公开动作的 `is_pinned` 参数完成好友 pin→直读→unpin→直读
  与测试群 unpin→直读→恢复 pin→直读；OIDB `0x12B3_0` 直读确认每次状态变化，
  最终恢复执行前状态。默认无签名请求在 Linux 3.2.36 上实际生效。
- 实测中发现 QSICK 动作层 `actions.json` 把兼容别名 `pinned` 的默认值也设为
  true，dispatcher 注入的默认值覆盖了调用方的 `is_pinned=false`，导致公开
  `set_peer_pin` 误复位顶。已将该别名默认值改为 null，并增加 registry 级回归
  测试；修复后签名传输的 unpin 无需再额外传两个别名即可工作。

### 群文件上传通知（事件）

- 签名消息层在发布群消息事件后，按 headless 的 `fileElement` 提取规则，从消息中的
  `file` 元素派生 `notice.group_upload`；私聊不派生，缺少文件名的元素不派生，
  历史加载不回放。
- 目标实测账号上通过公开 `upload_group_file` 上传临时文件：OneBot 同时收到
  `message_sent(group)` 与 `notice.group_upload`，Milky 同时收到
  `message_receive` 与 `group_file_upload`；群号、发送者和文件字段均匹配。测试文
  件已删除、上传消息已撤回。细则见
  [signature-event-parity.md](signature-event-parity.md)。
- 该事件派生不需要新的签名命令，QSICK-sign 不需要改动。

### 群荣誉 Web 接口迁移（共享动作）

2026-12-27 发现腾讯已把 `qun.qq.com/interactive/honorlist` 改为 Vite SPA，响应里不再有
`window.__INITIAL_STATE__`；旧解析在两种模式都会失败。`get_group_honor_info` 现按当前页面
实际调用以下本接口（GET + qun cookie + bkn，cookie 仍由 `qzone.credentials` 链取得）：

- `/cgi-bin/qunapp/honor_talkative`（talkative，`gc`/`num`，返回 `data.talkative_list`、
  `data.current_talkative`）；
- `/cgi-bin/qunapp/honor_continuous`（performer=2、legend=3、strong_newbie=5，
  `gc`/`num`/`continuous_type`，返回 `data.continuous_list`）；
- `/cgi-bin/qunapp/honor_emotion`（emotion=6，`gc`/`num`，返回 `data.emotion_list`）。

头像按页面规则由 `avatar` 追加 `avatar_size`（缺省 140），描述由 `day_count` 字段生成；
`current_talkative` 优先取接口字段，接口给出 null 时保留旧 OneBot 行为回退到
`talkative_list` 首项。输出字段保持 `user_id`/`nickname`/`avatar`/`description`，并补上
`strong_newbie` 类型（旧实现该类型未暴露、该列表恒为空）。该动作没有 native headless
handler，静态审计上次将其归为 adapter_only；实际 QSICK 在 headless/pipe 与 signature 都执行
同一 Python Web 实现，仅依赖 `qzone.credentials`，因此本次按当前页面修复，不新增签名
SSO 命令。

目标账号实测（只读；未记录账号、群号、成员昵称/头像或 token）：4 个群的公开动作
`get_group_honor_info(type=all)` 全部成功，聚合 `talkative_list` 52 条、`performer_list`
3 条、`legend_list` 4 条、`emotion_list` 0 条、`strong_newbie_list` 0 条；返回键、四字段
结构、取样头像可访问与描述非空均核对通过。测试群单独请求 talkative/performer/legend/
strong_newbie/emotion 均成功；目标账号当前没有 strong_newbie/emotion 数据，非空条目映射
由离线测试覆盖。证据见同级 QSICK-sign 仓库的
`logs/live-group-honor-20261227.txt`。

### `set_qq_avatar`

OneBot `set_qq_avatar` / Milky `set_avatar` 现在有签名传输 op。`SelfAvatarUploader`
先用现有 `HttpConn.0x6ff_501` 调用取得 Highway 会话，再通过 Highway HTTP 上传
本地图片：命令号 90、空 `extend`、文件全长 MD5；不使用群头像的
`GroupAvatarExtra`。动作返回与 headless 同形：`{ok, file_path, result}`。会话
获取沿用非 Linux 签名策略；目标 Linux 不签名，Highway POST 本身不是 SSO 包。
没有新增签名命令，QSICK-sign 签名器未改动，其 pure 对 `HttpConn.0x6ff_501` 的现有覆盖
继续适用。

2026-12-27 目标实测账号（Linux 3.2.36-55723）验证：QSICK WebUI 重启后签名实例
`service.methods` 从 122 增至 123 并暴露 `set_qq_avatar`；以空文件调用公开动作时在
新 op 的读取阶段报 `set_qq_avatar: image is empty`，证明公开动作已路由到新 op 且没有
上传。随后用备份原头像加一个 32×32 角落高对比棋盘格的临时测试图，经公开动作上传：

- 上传动作 `status=ok/retcode=0`；带新 cache-busting query 的公共 640 头像读回出现
  标记（与测试图 patch 差值 0.00，与原图 85.89）。另一个公共头像入口当次仍返回
  缓存旧图（与原图差值 9.82），因此没有把单一入口的旧结果当作未生效。
- 立即用同一动作恢复原图；恢复动作 `status=ok/retcode=0`。恢复后两个公共入口和
  5 秒后的独立复核均与原图一致。
- 上传动作后的首次轮询（约 0.3 秒）读回标记并随即恢复；临时原图备份、测试图、脚本
  与中间文件已删除，当前头像为测试前原图。未记录账号、头像 URL、头像字节或图片名。

测试：新增 `tests/test_signature_protocol_avatar.py` 3 项；签名协议子套件 323 项、
全部签名相关测试 344 项通过。证据见同级 QSICK-sign 仓库的
`logs/live-self-avatar-20261227.txt`。

## 剩余 8 个动作缺口

| 动作 | 缺失 op | hook 侧来源 / 已知协议 | 处理方向 |
| --- | --- | --- | --- |
| `clean_cache` | `cache.clean` | headless 使用 `StorageClean.clearCacheDataByKeys`；handler 要求显式 keys，而 OneBot 动作本身不传参数 | 需要先明确动作公开契约与 keys 来源，再决定签名侧本地缓存清理或协议实现 |
| `get_online_file_msg` | `online_file.list` | headless 使用 `Msg.getOnlineFileMsgs`；未在 SnowLuma 检出中找到公开协议 | 协议调研；与在线文件整体一起处理 |
| `send_online_file` | `online_file.send` | headless 使用 `Msg.sendMsg` + `getOnlineFileMsgs`；headless 注释记录该动作曾使注入会话崩溃 | 高风险，需先有协议与隔离测试；没有用户批准不做真实发送 |
| `receive_online_file` | `online_file.receive` | headless 使用 `Msg.getRichMediaElement` | 协议调研；依赖在线文件消息结构 |
| `refuse_online_file` | `online_file.refuse` | headless 使用 `Msg.refuseGetRichMediaElement` | 协议调研；依赖在线文件消息结构 |
| `cancel_online_file` | `online_file.cancel` | headless 使用 `Msg.cancelSendMsg` | 协议调研；依赖在线文件消息结构 |
| `set_group_portrait` | `set_group_portrait` | headless 使用 `Group.setHeader`；旧实现与 yogurt 当前实现使用 Highway cmdId 3000 + `GroupAvatarExtra` | 2026-12-27 旧协议、旧 Web 与 yogurt 当前协议实机均无群资料变化；保持未暴露，见下方调研 |
| `service_call` | `service.call` | headless 直接调用任意 QQNT 原生 service/method，属于调试逃生口 | 纯协议无法复刻任意原生 service；需设计明确例外，或只支持 Signature 服务/已知方法映射 |

### 已跳过：私聊 C2C 表情回应

按用户确认，QQ 客户端对私聊消息没有 like/表情回应的入口与展示，服务端即使返回成功也
不是可观察能力。签名侧继续显式拒绝私聊回应；QSICK headless 的 C2C 分支不再作为可补齐的
签名能力缺口，不计入剩余项。该决定只针对私聊 C2C，群聊 `message.emoji_like` 仍支持。

### 群头像调研（纯协议与旧 Web 路径，未作为能力暴露）

2026-12-27 在目标账号的测试群对 `set_group_portrait` 做了多组实验：以
SnowLuma/Lagrange 旧实现为基础，通过 Highway HTTP 上传并使用 `GroupAvatarExtra`；
尝试 cmdId 3000 与 90、是否在 HttpConn/Highway 头携带 A2/Tgt、以及固定 appId 与
账号 profile appId/subAppId 的组合。部分组合公开动作返回 ok/0，另一些直接返回
Highway error 67。用 OIDB `0x88D_110` 读回群资料时，`headPortraitSeq`
（`portraitSequence`）与 `portrait` 字节在约 40 秒轮询内均未变化，`portrait`
子消息也没有字段 4/5（待审核头像计数/信息）。静态群头像 CDN 带 30 天缓存，因此
没有拿它作为唯一证据。结论：这些纯协议路径在当前目标账号上没有形成可观察的群头像
变更；该 op 已撤回，不对外暴露。过程日志见同级 QSICK-sign 仓库的
`logs/avatar-protocol-probe-20261227.txt`。

2026-12-27（Round 10）又按 oicq/icqq 的旧 Web 实现复测 `set_group_portrait`：旧接口为
`htdata3.qq.com/cgi-bin/httpconn?htcmd=0x6ff0072`，不是上一轮的 Highway
`GroupAvatarExtra` 路径。目标账号是测试群群主，qun 全局 skey（与 qzone/h5.qzone 等域
一致）有效；分别以 URL 编码与原始 skey、原始字节上传测试图，均收到 HTTP 200 空体，
但 OIDB 0x88D_110 的 `portraitSequence`/picture 结构保持不变、无待审核字段；即使重传
原图，profile 仍无变化。测试图、原图备份和临时文件均已删除，群头像未发生可观察变化。
该旧 Web 路径同样未形成能力，`set_group_portrait` 仍未暴露。证据见
`logs/group-avatar-web-probe-20261227.txt`。

2026-12-27（Round 12）再按 acidify/yogurt 的当前实现复测 `set_group_portrait`：其
`FetchHighwayInfo` 使用更新后的 `HttpConn.0x6ff_501` 请求（字段 1=uin、字段 5=A2、
字段 8/9/10 为 bid/counters），Highway 头与 `msgLoginSigHead` 使用账号 profile
appId（Linux 1600001615，而非旧的固定 Windows 1600001604），首包
`msgBaseHead.seq=1`；上传仍为 cmdId 3000 + `GroupAvatarExtra`。临时暴露并逐项对齐后，
公开动作在 seq=0 与 seq=1 两种情况下均返回 status=ok/retcode=0，但 OIDB
0x88D_110 的 `portraitSequence=3`、单图及无字段 4/5 在约 60 秒轮询及延后复核中保持
不变，公开群头像也仍为原图；随后上传原图备份的恢复动作同样返回成功且不改变状态。
测试群主角色、`freezeState=0` 和会话 A2 均已确认存在。代码与 2 项群头像测试已撤回，
签名实例仍 123 方法，动作缺口仍 8；全部签名测试 344 项通过。没有修改或重新部署
签名器，没有新增签名命令。证据见 `logs/group-avatar-yogurt-probe-20261227.txt`。

## 证据边界

`tools/onebot_action_audit.py` 审计的是“动作适配器 + headless handler”的静态
契约，**不是**每个动作在 hook 模式下的参数兼容性实机证明。例如：

- `ocr_image` 公开动作参数是 `image`，而 headless 的 `system.ocr` 读取
  `image_path`；
- `clean_cache` 的 OneBot 动作不传 keys，而 headless 的 `cache.clean` 拒绝空
  keys；
- `forward_group_single_msg` 在 headless 中映射到 `forward.send`，但 QSICK
  动作发送的是 `message_id`/`group_id`，与 `forward.send` 的节点/内部 shape
  并不相同。

这些不一致说明静态可用的动作名不等于 hook 当前都能成功执行。后续实现签名模式时
以**公开动作契约**为目标（确保签名模式下这些公开动作真正可用），而不是复制上述
参数错配；实现后优先补离线测试，并对新增能力做可清理的实机验证。

## 后续工作

1. 处理在线文件、`set_group_portrait`、`clean_cache`、`service_call`
   等依赖原生 service 或尚未公开协议的部分。
2. 动作对齐之外继续审计非动作可观察能力：Milky 专用接口、各类 OneBot/Milky
   事件的覆盖、媒体类型和 Web/频道能力；已建立事件对标文档
   [signature-event-parity.md](signature-event-parity.md)，事件和协议目录仍以实际
   分发路径为准。

本文件只记录已核对的事实与计划；动作总数和测试计数在每次实现后更新。

2026-12-27 目标实测账号验证后：签名协议测试 313 项（含本轮新增 6 项群文件上传
事件测试）、定向 directory/capability 测试 97 项、动作/注册表/元数据回归 85 项
通过。实机证据见同级 QSICK-sign 仓库的
`logs/live-actions-round0-5-20261227.txt`、
`logs/live-fetch-ptt-text-20261227.txt` 与
`logs/live-group-upload-event-20261227.txt`，其中不记录账号、群号、聊天内容、
转写文本、OCR 文本或测试文件名。

2026-12-27 二次审计修正后：动作缺口登记为 9 项；私聊 C2C 表情回应按上述决定跳过；
签名实例方法数保持 122。群头像调研（未形成能力）见
`logs/avatar-protocol-probe-20261227.txt`。静态审计脚本现已支持
`base.call`/`base.PayloadAction` 扫描。

2026-12-27 群荣誉 Web 迁移修复后：`test_qun_web` 12 项、动作合约/接线 45 项通过，
签名协议测试 313 项通过；签名实例方法数仍为 122，未新增签名命令，QSICK-sign 未改动。
群荣誉与群聊表情回应的实测证据见 `logs/live-group-honor-20261227.txt`。

2026-12-27 私聊文件事件与旧 Web 群头像复查（Round 10）：签名模式自聊临时文件实机
验证 Milky `friend_file_upload` 派生（OneBot v11/Milky 调试事件流；验证通过、消息撤回、
历史无残留），相关 15 项事件测试通过；群头像旧 Web 路径无效果，动作缺口仍 9 项，签名
实例方法数仍 122。频道凭据 `pd.qq.com` 的只读链路可用，但 headless 侧
`get_guild_list`/`get_guild_service_profile` 为 stub，无法枚举 guild_id，频道 action/watch
仍未实机验证。证据见
`logs/live-friend-file-upload-event-20261227.txt`、
`logs/group-avatar-web-probe-20261227.txt`。

2026-12-27 个人头像补齐与 Web 只读重审（Round 11）：`set_qq_avatar` 通过 Highway
cmdId 90 补齐并完成实机验证，签名实例方法数 123；动作缺口由 9 减为 8，剩余在线文件
5 项、`set_group_portrait`、`clean_cache`、`service_call`。Web 只读重审中，
`_get_group_notice`（测试群当前 0 条）、`get_essence_msg_list`（10 条）、
`get_qzone_profile`、`get_qzone_home_feeds`、`get_qzone_feeds` 均 `status=ok`，未发现
新回归；Web 重审未做写操作。腾讯官方帮助仍将群头像修改指向 PC 客户端群资料
（[来源](https://kf.qq.com/faq/161223miqYva161223m2UJRr.html)），qun.qq.com 没有
对应设置页。证据见 `logs/live-self-avatar-20261227.txt`。

2026-12-27 群头像 yogurt 当前实现复测（Round 12）：按 acidify/yogurt 的当前 0x501、
profile appId、cmdId 3000/`GroupAvatarExtra`、seq=1 对齐并临时验证；上传/恢复动作均
ok/0，但 OIDB 0x88D_110 群资料约 60 秒及延后复核均不变、无待审核字段，公开群头像仍为
原图。已撤回实现，签名实例仍 123 方法，动作缺口仍 8；全部签名相关测试 344 项通过。
没有修改或重新部署签名器。证据见 `logs/group-avatar-yogurt-probe-20261227.txt`。

2026-12-27 yogurt 纯协议审计（Round 13）：按用户选择，在剩余动作缺口阻塞的情况下
完成 QSICK 签名纯协议与 acidify/yogurt 的只读静态审计，并用 Lagrange.Core、SnowLuma
2.4.2、NapCatQQ 4.18.42 交叉核对。审计发现消息/引用/合并转发/群发送者元数据的
高优先级字段问题及 SSO/Highway 参考偏差；详情、证据和修复优先级见
[yogurt-protocol-audit.md](yogurt-protocol-audit.md)。审计本身未修改协议源码，签名
实例仍为 123 方法；未改签名器。

2026-12-27 审计修复（Round 14）：修复 A1（C2C 撤回/已读序列字段）、A2 部分
（回复 SourceMsgResvAttr/senderUin；quoted elements 仍未内嵌）、A3（私聊合并转发
peerUid 改为目标 UID）、A4 部分（Elem.extraInfo 提供群发送者昵称/角色，尚未接
成员缓存兜底）。A5/A6 与传输层发现待处理。定向消息/转发测试 48 项、全部签名相关
测试 344 项通过；自聊发送/引用回复/已读/撤回及目标群只读历史元数据抽查通过，
清理前后历史标记数 2→0，测试写入已回收；签名实例仍 123 方法，未改签名器。
证据见 `logs/live-audit-message-fixes-20261227.txt`。

2026-12-27 审计修复（Round 15）：A5 群转发节点删除误写的 CommonGroup.field2
senderName，保留 field4 群名片/field5=2；私聊 LongMsg type=9 与 Lagrange/acidify
的 166 属于参考冲突，按 NapCatQQ 4.18.42/SnowLuma 保留 9，fromUid/pkgNum 等差异
也不再单方面修改。A6 修复私聊/群语音 ExtBizInfo 的 f11/f12/f13 与 general flags。
定向消息/富媒体测试 49 项、全部签名相关测试 344 项通过；自聊两次临时语音发送
ok/0，第二次撤回前 `get_msg` 查到 record 元素，撤回 ok/0，签名实例仍 online/
123 方法。A5 未完全关闭；未改签名器。证据见
`logs/live-audit-a5-a6-20261227.txt`。

2026-12-27 审计修复（Round 16）：A2 回复现在把缓存的原始 Elem 过滤后写入
SourceMsg.field5（剥离嵌套引用/群伴随@/空格/反应元数据；无 raw Elem 的特殊
上传仍由 Flag=0 回取）。A4 成员事实缓存新增 nickname/role，EventMapper 在
群 sender 缺失或昵称只是名片回退时补全；OneBot/Milky 共用内部 sender。
签名测试 345 项、EventMapper/Milky 相关 105 项、定向 54 项通过。自聊链式
发送/引用回复均 ok/0；测试消息最终用历史 message ID 清理，Q16/Q17 标记清零。
实机发现 `send_private_msg` 回执 ID 与历史 message ID 不一致，按回执 ID 的
delete_msg 返回 ok/0 但消息仍在；已作为新的高优先级待处理项记录。签名实例
仍 online/123 方法，未改签名器。证据见
`logs/live-audit-a2-a4-20261227.txt`。

2026-12-27 审计修复（Round 17）：自聊回显不再只丢弃——按 random/client_sequence
预约找到本地签名发送记录，回填服务器的 server_sequence/client_sequence/
nt_sequence/random/time/native msg id；回显先于发送响应时挂起延后合并。发送
回执 ID 保持不变。消息测试 45 项、签名相关测试 347 项通过；实机等待 2 秒和
发送后立即用发送回执 ID 的 `delete_msg` 均能移除历史消息，Q16–Q19 残留为 0。
签名实例仍 online/123 方法。发送回执与历史 message_id 的数值仍不同，完整的
ID 命名空间统一/其他动作验证待后续处理；未改签名器。证据见
`logs/live-audit-send-id-20261227.txt`。

2026-12-27 传输修复（Round 18）：B2 的 HttpConn.0x6ff_501 会话请求对齐
acidify 当前字段（uin/A2/bid/f9/f10，省略默认 f2/f11）；B3 的 Highway
baseHead/loginSigHead appId 改为 client.profile.appId，覆盖图片/语音/视频/
缩略图/self-avatar 上传；base seq 仍留待 B4。全部签名相关测试 348 项、
富媒体+头像定向 11 项通过。自聊 64×64 PNG + 文本标记发送 ok/0，get_msg 含
image，经新 HttpConn/profile appId 路径上传并成功撤回，历史标记 1→0，
Q16–Q20 残留全为 0。签名实例仍 online/123 方法；未改签名器。证据见
`logs/live-audit-highway-20261227.txt`。

2026-12-27 传输修复（Round 19）：B1 的 SSO reserved msg_type 改为 profile
驱动：Linux/Windows PC profile 默认不写 msg_type/nt_core_version，Android
profile 映射为32/100，QqSsoClient.call 支持显式覆盖。密码学/客户端级测试
64 项、全部签名相关测试 351 项通过。实机重启后在线/123 方法，等待 3 秒后
仍在线；只读群列表动作 ok/0，自聊发送/按发送回执 ID 撤回 ok/0，Q21 标记
最终为 0，服务在线。未执行新 QR 登录，只验证现有会话的恢复/请求；未改签名器。
证据见 `logs/live-audit-msg-type-20261227.txt`。

2026-12-27 传输/服务修复（Round 20）：B5 增加未匹配 push 的 2048 项有界
sequence 去重缓存并在新连接清空；群文件上传 Ext field400 改为前 10,002,432
字节的 head MD5，field200 保留全文 MD5。新增去重/容量与 >10MB 哈希测试；
transport+file 定向 13 项、全部签名相关测试 354 项通过。实机上传 10,002,433
字节临时文件到测试群，upload_group_file ok/0、文件清单可见，delete_group_file
并撤回本地捕获的上传事件均 ok/0；服务端群历史与文件清单最终为 0，本地临时
文件已删。QSICK 本地消息缓存仍保留已撤回测试事件行（与既有 Q16–Q21 一样）。
B5 无法在实机人为触发重复 push，只有单测证据；未改签名器。证据见
`logs/live-audit-b5-groupfile-20261227.txt`。

2026-12-27 服务修复（Round 21）：`group.notices` 读取 nextStartSeq/isEnd，
在每个 doubt 桶内按 count 上限翻页，重复游标/isEnd/无后续时终止；群文件
列表按 item.type（1=文件、2=文件夹）分发，缺失才回退子消息存在性。新增
分页、剩余 count、重复游标与类型优先级测试；目录定向 84 项、全部签名相关
测试 357 项通过。实机重启后 online/123，只读 get_group_notices 与
get_group_root_files 均 ok/0，服务保持在线；本轮无写操作、无需回收。多页
与 type=2 路径仅单测；未改签名器。证据见
`logs/live-audit-groupnotices-filetype-20261227.txt`。

2026-12-27 服务修复（Round 22）：群成员解析/列表保留带 UID 的 uin=0 行，
去重键改为 (uin, uid)；好友 SNS 请求补 13580，isMsgDisturb 改为偏移 4 起
任意 0xff，缺失的 SNS 三标志返回 false（isBlock/isBlocked 仍 None）。新增
缺失/非标准字节形状与 UID-only 成员测试；目录定向 90 项、全部签名相关测试
363 项通过。实机重启后 online/123；只读 get_friend_relation_list ok/0，15
行 SNS 标志均为 bool（无 None）；只读测试群成员列表 ok/0（4 行，UID-only
0 行）；本轮无写操作、无需回收。UID-only 与非标准 SNS 形状仅单测；未改
签名器。证据见 `logs/live-audit-sns-uidonly-20261227.txt`。

2026-12-27 传输修复（Round 23）：B3 Highway baseHead seq 改为首包1并随
DataUp/QueryOffset 请求递增，群/私聊文件 baseHead 也使用 profile appId；
B4 抽出共享 Highway 状态机，补齐响应 seq/ack、allowRetry/超窗/delayTime、
isReset、range、SegHead.flag、cache、服务器轮换/指数退避、QueryOffset
hole 重传与重置上限。新增 Highway 测试12项；媒体/文件定向28项、全部签名
相关测试375项通过。实机 1.5MB 临时文件群上传 ok/0、published、清单可见，
删除文件并撤回本地上传事件后服务端历史/清单 Q23=0；本地缓存仍保留已撤回
测试行，临时文件已删，服务 online/123。保持顺序上传，未引入并发窗口；
QueryOffset/hole 路径仅单测；未改签名器。证据见
`logs/live-audit-highway-b4-20261227.txt`。

2026-12-27 上下文修复（Round 24）：B7 将 `QqSsoClient.call` 默认加密类型
改为 d2；Highway 无 type=1 服务列表改为抛错，不再回退 htdata3；custom-face
osVersion 为空、qVersion 取 profile 版本并移除旧常量。B6 Linux 0x902e_1
签名策略保留为参考分歧。新增默认 d2 回归；avatar/files/video 假 HttpConn
补 type1 服务器；全部签名相关测试 376 项通过。实机只读 fetch_custom_face
ok/0（2 个收藏表情），自聊图片发送 ok/0、按发送回执 ID 撤回 ok/0，服务端
Q24 残留 0；本地缓存保留已撤回行（Q24=1），服务 online/123。默认 d2 与
modify 字段仅单测；未改签名器。证据见
`logs/live-audit-b7-context-20261227.txt`。

2026-12-27 消息 ID 修复（Round 25）：历史中的自发消息按 chat +
clientSequence/random/serverSequence 匹配本地发送记录并复用本地
message_id，删除同消息的服务器 ID 旧行；发送回执/事件/会话内历史统一。
新增历史映射测试；消息协议 46 项、全部签名相关测试 377 项通过。实机重启后
online/123：自聊发送 ID == 历史 ID，用发送 ID 调 get_msg /
mark_msg_as_read / delete_msg 均 ok/0；群消息用回执 sequence 查历史时 ID
相等，get_msg/撤回 ok/0；Q25/Q27 服务端残留为 0。未传 message_seq 的群历史
10 秒内未见 Q26（可能使用缓存 group.info latest_seq），记为后续项。本地缓存
仍保留 Q25–Q27 已撤回行；未改签名器。证据见
`logs/live-audit-message-id-unify-20261227.txt`。

2026-12-27 群历史修复（Round 26）：history.group 无 message_seq 时强制
刷新 group.info，并与本地 latest_group_seq 取 max；新增“缓存较旧、本地
较新”回归。历史定向 5 项、全部签名相关测试 378 项通过。实机预热群缓存后
发送 Q28，立即不带 message_seq 的群历史可见，发送 ID == 历史 ID，get_msg/
撤回 ok/0，最终 Q28 群历史残留 0；本地缓存仍保留已撤回行（Q28=1），服务
online/123。未改签名器。证据见
`logs/live-audit-group-history-anchor-20261227.txt`。

2026-12-27 A2 改进（Round 27）：自聊回显合并时若本地 raw_elements 为空则
从回显填充，历史加载继续用完整行覆盖；特殊上传路径在回显/历史后可内嵌引用
元素，之前仍走 Flag=0。回显测试新增断言；消息协议 46 项、全部签名相关测试
378 项通过。服务重启 online/123；未注入私有文件特殊路径以免留下不可删除的
服务器文件对象，故仅单测。同步修正 custom-face osVersion 文档。未改签名器。
证据见 `logs/live-audit-a2-echo-20261227.txt`。

2026-12-27 转发修复（Round 28）：`forward_group_single_msg` 复制源消息时，
顶层 forward 元素不再复用源会话 res_id，而是按源会话取节点、按目标会话重新
上传并构造新 res_id 的转发预览。新增 fake fetch/upload 回归；forward 定向
7 项、全部签名相关测试 379 项通过。为避免留下不可删除的 LongMsg 资源，
未做实机注入；服务重启后 online/123。forward 节点内部再嵌套 forward、
`forward.send` 的 nested forward 输入仍明确拒绝；源消息不在缓存仍需先拉取。
未改签名器。证据见 `logs/live-audit-forward-nested-20261227.txt`。

2026-12-27 持久库 fallback（Round 29）：`forward_group_single_msg` 在签名账户
下先查 QSICK 持久消息库；签名缓存未命中时把源元素与源会话类型作为内部字段交给
签名引擎，缓存命中仍优先缓存，两边都无才保留缓存缺失报错。新增引擎 fallback、
签名/混合模式动作识别、headless 不变性 4 项回归；forward+action 定向 11 项、
全部签名相关测试 383 项通过。实机自聊源消息→重启清签名缓存→转发成功→目标
内容确认→历史 2 条标记→删除后 0 条；最终 online/123。测试仅文本消息，服务器端
已清空；本地 QSICK 库可能保留已撤回行。未改签名器。证据见
`logs/live-audit-forward-store-fallback-20261227.txt`。

2026-12-27 嵌套节点 piggyback（Round 30）：`forward.send`/`send_*_forward_msg`
的节点 content 为 node 数组时，递归解析 innerForward（SnowLuma 3 层上限）；
每层先上传并用 UUID piggyback action 把内层 msgBody 放入外层 LongMsgResult，
外层节点以 LightApp JSON 预览内层 resId/uniseq；支持节点级
source/summary/prompt/news。新增 nested wire 与深度限制回归；forward 定向
10 项、全部签名相关测试 385 项通过。该路径产生不可删除的 LongMsg 资源，
未做实机注入；服务重启后 online/123。节点 content 直接含 forward 元素仍拒绝。
未改签名器。证据见 `logs/live-audit-forward-nested-input-20261227.txt`。

2026-12-27 源卡片树递归展开（Round 31）：`forward_group_single_msg` 的源消息
顶层 forward 卡片按源会话取节点，节点内再含 forward 时递归展开到 SnowLuma 的
3 层；单 forward 节点转 innerForward piggyback，混合内容中的 forward 按目标
会话重传并换新预览。`forward.send` 输入节点的 direct forward 元素按给定 resId
构建平面卡片，不自动重传。新增 4 项回归；forward 定向 14 项、全部签名相关测试
389 项通过。该路径产生不可删除的 LongMsg 资源，未做实机注入；服务重启后
online/123。未改签名器。证据见 `logs/live-audit-forward-card-tree-20261227.txt`。

2026-12-28 私聊转发入口（Round 32）：`forward_friend_single_msg` 加入签名
FORWARD_OPS/capabilities（方法数 123→124），复用群入口的 `_copy_single` 与
共享 `signature_source_params` 持久库 fallback。新增 friend 引擎/动作回归与
capability 断言；定向 35 项、全部签名相关测试 391 项通过。实机重启后 124 方法；
自聊源消息→friend 转发→目标内容确认→历史 2 条标记→删除后 0 条；final online/124。
测试仅文本消息，服务器端已清空；本地 QSICK 库可能保留已撤回行。QSICK headless
映射仍无 friend 入口。未改签名器。证据见
`logs/live-audit-forward-friend-20261228.txt`。

2026-12-28 收藏表情详情（Round 33）：新增 `fetch_custom_face_detail`，先读
Faceroam 列表，再以 OIDB 0x902E_1 opType=2（reserved=1）批量补备注；count
默认48、count=0 不发请求、缺失备注回空串、重复/缺失 emoji id 报错。公开动作
按 SnowLuma 返回数组，引擎内部以 `{count,faces}` 满足 transport dict 契约后由
动作解包。新增 5 项回归；定向 30 项、全部签名相关测试 396 项通过。目标账号
只读实测：方法数 125，列表/详情均 ok，2 条详情字段齐全且 resId/MD5 与列表一致；
未写入账号。QSICK headless 映射仍无该动作。未改签名器。证据见
`logs/live-audit-face-detail-20261228.txt`。
