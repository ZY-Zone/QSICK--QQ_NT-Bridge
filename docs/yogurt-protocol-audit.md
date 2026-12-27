# QSICK 纯协议对照 yogurt/acidify 审计

审计日期：2026-12-27（Asia/Shanghai）。

主参考：`D:\projects\acidify`，提交
`bcf6dc2f513d1dabf17d1cf76a18e5e20cc502f3`。

交叉参考（均为本机只读副本）：Lagrange.Core、SnowLuma 2.4.2、
NapCatQQ 4.18.42、WeQ。

本轮是只读静态审计，没有为审计执行新的在线调用、写操作或测试账号状态修改。
已确认的字段差异不等于服务端一定会拒绝；报告分别标注“代码级确认”和
“线上影响待验证”。报告不记录账号、群号、消息内容、文件名、URL 或凭据。

## 范围与方法

检查了 QSICK `src/qsick/signature/protocol` 下的 PC SSO/WTLogin、Highway HTTP、
OIDB 封装、群/好友/资料、消息收发与解析、历史/撤回/已读、合并转发、富媒体
NTV2、群/私聊文件、自定义表情、PTT/OCR 等纯协议路径。对照方式为：

- 同一请求/响应的 protobuf 字段号、类型、默认值、命令号和 OIDB 子命令；
- SSO reserved 字段、加密/请求类型、签名/请求策略和 `HttpConn`/Highway 帧；
- 对高影响差异再查 Lagrange.Core、SnowLuma、NapCatQQ，避免把 yogurt
  的旧实现或不同实现当成唯一真值；
- 不包含 Web/QZone HTTP 接口、guild/channel（acidify 没有对应 pure API）、
  Android 登录和 QQNT 原生界面桥。

## 结论摘要

1. 群、好友、资料、文件和大部分 OIDB 命令号/外层结构与 acidify 一致；
   这些领域没有发现已确认的 High 级问题。
2. 消息协议不是同一结论：C2C 撤回/已读序列、回复引用、私聊合并转发、
   转发节点、群发送者元数据、语音 NTV2 附加字段存在已确认的字段语义问题。
   其中前四项在 QSICK 与至少两个独立参考实现之间均不一致。
3. SSO/Highway 层存在数个明确的参考偏差：PC 协议固定发送 Android 的
   reserved `msg_type=32`、`0x6ff_501` 使用旧请求布局、Highway 写死 Windows
   `appId`、上传响应确认/续传逻辑较弱。这些偏差尚未被证明是当前线上失败的直接
   原因，不能与第 2 项混为一谈。
4. acidify 自身在若干地方与 Lagrange/SnowLuma/NapCat/当前 QQNT 不一致；
   这些“差异”不能直接当成 QSICK bug。需要由原生抓包或受控实机 A/B 决定，
   本报告单列为参考分歧。

## 一、已确认的高优先级问题

### A1. C2C 撤回和已读使用了颠倒的序列字段（高）

- QSICK：`messaging.py:906-912` 把 ContentHead 字段 5 存入
  `sequence/server_sequence`，字段 11 存入 `client_sequence`；
  `messaging.py:2417-2431` 构造 C2C 撤回时把字段 11 放进 Info 字段 1、字段 5
  放进字段 6；`messaging.py:2472` 的私聊已读也直接使用字段 5。
- acidify：`MessageParsingExt.kt:104-109` 对 C2C 使用
  `sequence=字段11`、`clientSequence=字段5`；
  `RecallFriendMessage.kt:18-35` 把 client sequence 放 Info 字段 1、message
  sequence 放字段 6；`MessageApi.kt:273-289` 的已读使用同一 C2C 会话序列。
- Lagrange 交叉核对：`MessagePacker.cs:27-28` 把字段 5 读为 Sequence、字段 11
  读为 ClientSequence；`MessagingLogic.cs:85-91` 与
  `SsoC2CRecallMsg.cs:22-34` 的撤回传参和字段顺序也证明 QSICK 的取值相反。
- 影响：私聊撤回可能定位到错误消息或直接失败；已读回执上报错误序列。
  QSICK 自己的历史/回复缓存附近已经有把两套序列分开处理的代码，但撤回和已读
  没有采用一致语义。代码级确认；需要抓包/实机验证服务端后果。

### A2. 回复引用的 SourceMsg 布局与参考不一致（高）

- QSICK 发送：`messaging.py:2727-2739` 的 `pbReserve` 写字段 2=2、
  字段 3=目标数值 ID、字段 6=sender UID；SourceMsg 只发 origSeqs、time 和
  pbReserve，没有 senderUin、引用元素列表。
- acidify：`MessageBuildingContext.kt:463-479` 使用
  `SourceMsgResvAttr` 字段 1=2、字段 2=源消息 UID、字段 3=发送者 UID；
  SourceMsg 同时带 senderUin、quoted elements、flag=0 和改后的 time。
  Lagrange `ReplyEntity.cs:45-60` 也使用同一 SourceMsgResvAttr 结构。
- QSICK 接收：`messaging.py:1653-1680` 把 Quote/PbReserve 的字段 3 读成源消息
  数值 ID、字段 6 读成 sender UID；这与 SourceMsgResvAttr 的字段语义不一致，
  会落入“按 origSeq 找历史缓存”的兜底，元数据不可靠。
- 影响：引用目标解析、引用者 UID、原消息内容、部分新客户端渲染可能不正确。
  `messaging.py:1653-1680` 的注释说明当前代码已知道 newer QQNT 的 reserve
  形状可能变化，但仍使用旧字段号。代码级确认；需要实机确认客户端渲染。
- Round16 修复：回复发送时从 CachedMessage 缓存的原始 Elem 写入
  SourceMsg.field5；入站与出站消息都缓存 raw elements。引用预览会剥离嵌套
  SourceMsg、群场景下其伴随 @/空格，以及 CommonElem serviceType=38 的反应
  元数据（对齐 acidify）。无 raw Elem 的特殊上传路径仍由 Flag=0 回取兜底。
- Round27 改进：自聊回显合并时若本地 `raw_elements` 为空则从回显填充；
  历史加载本来会用带回显字段的历史行覆盖本地记录。特殊上传路径在回显或
  历史到达后即可获得 raw Elem。回显/历史到达前发送回复仍由 Flag=0 兜底。
  新增回显填充断言；没有对私有文件特殊路径做实机注入，以免留下不可删除的
  服务器文件对象。

### A3. 私聊合并转发用了自己的 UID 作为 peerUid（高）

- QSICK：`forward_send.py:736-745` 私聊分支 `LongMsgPeerInfo.peerUid` 写
  `self_uid`；目标好友 UID 在 `forward_send.py:841-855` 已解析成
  `target_uid`，但没有传入 `_build_send_long_msg_request`。
- acidify：`SendLongMsg.kt:40-45` 使用调用方传入的 `peerUid`；
  `MessageBuildingContext.kt:812-820` 的私聊上下文传 friend UID。
- Lagrange：`LongMsgSendService.cs:40-44` 明确使用
  `PeerInfo.PeerUid = input.Receiver.Uid`，群聊则填 groupUin。
- 影响：私聊合并转发上传指向自己而不是接收方；可能失败或挂到错误会话。
  这是发送目标级别的错误，代码级确认，优先级高于普通字段偏差。

### A4. 群消息发送者元数据字段读错，角色/昵称没有补全（高/中）

- QSICK：`messaging.py:873-882` 把 `RoutingHead.CommonGroup.field2` 当文本
  `history_name` 并作为群发送者昵称。该字段不是昵称：Lagrange
  `NTMessageCommon.cs:82-96` 与 acidify `RoutingHead.kt:28-38` 都定义
  field2=groupType(int)，field4=groupCard，field7=groupName。
- QSICK 也没有读取元素 `extraInfo`/`generalFlags` 或做群成员缓存补全；
  `messaging.py:872/930` 的 `sender_role` 固定为 `"member"`。OneBot 事件层
  `onebot/events.py:180-205` 只补 sex/age/level/title，不补昵称和角色。
- acidify 在 `MessageParsingExt.kt:169-184` 从 `extraInfo` 取 nick、名片、
  flags 和头衔；SnowLuma `group-message.ts:21-43` 和 NapCatQQ
  `napcat-onebot/api/msg.ts:1168-1173` 则从群成员信息补 sender nickname/role。
- 影响：签名模式的群消息事件中普通成员的昵称可能为空，owner/admin 会被报成
  member；与 headless 的 sender nickname 以及现行 OneBot/Milky 行为不等价。
  代码级确认。
- Round16 修复：协议层继续从 ExtraInfo 取 nickname/groupCard/role；成员事实
  缓存同时保存 nickname/card/role（由群成员列表/详情查询写入），EventMapper
  在群 sender 昵称缺失或只是名片回退、角色仍为 member 时用缓存补全。Milky
  事件编码复用同一内部 sender，因此 OneBot 与 Milky 一并生效。没有成员缓存
  时仍不编造字段。

### A5. 合并转发节点信封：群 field2 已修，LongMsg 类型等为参考冲突（高/中）

- QSICK 原实现把 `node.sender_name` 写进 CommonGroup.field2。groupCard 的正确
  槽位是 field4，field5=2；Lagrange/acidify 的 field2 是 int groupType，
  NapCatQQ 4.18.42/SnowLuma 的转发节点也不把发送者名写进 field2。QSICK 已
  删除 field2 写入，保留 fromUin 与 field4/field5。
- 已核实的参考冲突（未改）：NapCatQQ 4.18.42 `buildFakeMsg` 和 SnowLuma
  `core/src/bridge/apis/forward.ts` 的私聊 LongMsg 节点同样使用 ContentHead
  type=9/subType=4；Lagrange BuildFake 与 acidify 使用 type=166。QSICK 与当前
  QQNT 参考一致，保留 9，等待原生抓包/A-B，不能仅据 yogurt 改动。
- 其他差异：fromUid、pkgNum、clientSequence、msgUid、forwardExt/avatar 在
  Lagrange/acidify 与 NapCat/SnowLuma 之间并不一致，例如 NapCat/SnowLuma
  不填 fromUid，Lagrange 不填 pkgNum，acidify 填 pkgNum=1。审计原来的
  “多参考一致”表述过强；这些字段留待原生抓包决定，不作为已确认错误。
- 影响：群节点 field2 的 wire 类型错误已消除；私聊类型及未决字段的线上容忍度
  仍需实机或原生抓包验证。

### A6. 语音 NTV2 的 ExtBizInfo 字段不完整/位置不符合参考（中）

- QSICK `rich_media.py:1031-1048`：私聊 PTT 只写字段 11 的 legacy reserve，
  不写字段 13 的 general flags；群聊把 legacy reserve 放在字段 11，字段 12
  为空，字段 13 写 general flags。
- Lagrange `NTV2RichMediaUploadService.cs:130-169`：私聊字段 11=legacy
  reserve、字段 13=general flags；群聊字段 11 为空、字段 12=legacy reserve、
  字段 13=群 general flags。acidify `RichMediaUpload.kt:162-208` 与之相同。
- 影响：语音 / PTT 的兼容或展示元数据不完整；私聊尤其缺少
  bytesGeneralFlags。是否影响服务端保存/客户端播放需实机验证。
- Round15 已修复：私聊 f11=legacy、f12 空、f13=私有 general flags
  (`9a010baa03040808120400000000`)；群 f11 空、f12=legacy、f13=群
  general flags (`9a0107aa030408081200`)。测试通过；自聊语音上传/发送/
  缓存读取/撤回实机均 ok/0。

## 二、SSO / Highway / 传输层

### B1. PC profile 固定发送 Android 的 reserved msg_type=32（中）

- QSICK：`transport.py:367-382` 对所有 SSO 请求固定 `msg_type=32`，
  `sso.py` 没有按命令/平台覆盖；`signer.py` 不传该字段。
- acidify：`PcProtocolDriver.kt:25-26` 默认 0；`AndroidProtocolDriver.kt:25-26`
  才是 32，并且 Android 同时带 `ntCoreVersion=100`。`AcidifyClient.kt:249-267`
  支持服务级 `ssoReservedMsgTypeOverride`；`FetchUserInfo.kt:67-73/89-99` 对
  0xfe1_2 的 UIN 形态显式覆盖为 0。
- QSICK README 明确声明实现的是 QQNT **PC** 协议。QSICK 的
  `test_signature_protocol_crypto.py:352-365` 只证明了 builder 可以写 32，
  不能证明生产 PC 请求应当写 32。
- 影响：如果签名/路由依赖 reserved msgType，0xfe1_2 UIN 形态和签名类命令可能
  受影响；目前许多动作仍被服务端接受，说明影响可能是接受范围而非硬拒绝。列为
  最优先的 A/B 验证项。
- Round19 已修复：AppProfile 新增 profile 驱动的 reserved 默认值：Linux/
  Windows PC profile 不写 msg_type 与 nt_core_version；Android（当前不存在于
  QSICK 支持列表）使用 msg_type=32 与 nt_core_version=100。
  QqSsoClient.call 可按 profile 派生并允许服务级显式覆盖。新增 Linux/Windows
  不发送 Android 字段、Android 映射及覆盖的客户端级测试。

### B2. `HttpConn.0x6ff_501` 请求仍是旧布局（中）

- QSICK `rich_media.py:1148-1167`：字段 1 和 2 为 0，字段 3=16，字段 4=1、
  无字段 5(A2)，字段 6=3、字段 7=packed service types，字段 9=2/10=9/11=8，
  版本在字段 15。
- acidify `FetchHighwayInfo.kt:17-32`：字段 1=uin、字段 2 省略、字段 3=16、
  字段 4=1、字段 5=A2、字段 6=3、字段 7=packed service types、字段 8=2、
  字段 9=9、字段 10=8、字段 11 省略、版本字段 15。
- 影响：旧布局在当前服务端仍能换来可用 session，但与当前 PC 参考不同，可能
  使部分账号/服务得到权限不同的 session，或在未来版本失效。QSICK 账号当前
  A2 非空；临时对齐后群头像上传仍未生效，说明它不是已证实的群头像根因。
- Round18 已修复：`build_http_conn_request` 按 acidify 当前
  `FetchHighwayInfoReq` 输出 uin=f1、A2=f5、bid=f8=2、f9=9、f10=8，省略
  f2/f11，版本 f15；`fetch_highway_session` 传入 client.uin/A2。新增字段级
  测试；自聊图片实机经新会话请求上传并发送成功。群头像根因仍未确定。

### B3. Highway 头写死 Windows appId 与 base seq（中）

- QSICK `rich_media.py:69/1543/1545/1567`：baseHead 和 loginSigHead 都固定
  `HIGHWAY_APP_ID=1600001604`，`msgBaseHead.seq` 永远为 0。
- acidify `HighwayContext.kt:138-139` 的默认 appId 是
  `client.appInfo.appId`；Linux profile 为 1600001615。其上传器首包 seq=1
  (`allocateSeq`，见 600-602)。
- 影响：Linux profile 上的所有 Highway 上传携带 Windows appId，且 HTTP
  session 与 appId 的客户端身份不一致；部分命令可能被宽容接受，但不能保证
  长期有效。属于明确参考偏差，尚未确认线上失败。
- Round18 部分修复：Highway baseHead.appId 与 loginSigHead.appId 改为
  `client.profile.app_id`（无 profile 时保留旧常量兜底），覆盖 image、
  record、video、thumbnail 与 self-avatar 上传。baseHead.seq 仍为 0，
  随 B4 的确认/续传逻辑一起处理。
- Round23 已修复：Highway 上传的首包 seq=1 并按每次请求递增；群文件和
  私聊文件上传也改用 profile appId；seq 同时覆盖 DataUp 与 QueryOffset。

### B4. Highway 上传确认、续传和多片逻辑弱于参考（中/可靠性）

- QSICK `rich_media.py:1594-1682` 只检查顶层 error code 和 segment result，
  不检查响应 seq/ack、range、seg flag；每个分片都用 seq=0，失败只重试同一
  host，不跟随服务器续传/重置/空洞查询。
- acidify `HighwayContext.kt:605-640/684-725` 会同步服务器 range、处理
  `SegHead.flag==1`、按 seq 递增、切换服务器并做 QueryOffset。
- 影响：小文件和个人头像路径可工作；大文件或网络抖动时，QSICK 可能在服务端
  未完整确认时停止，缺少参考实现的恢复能力。未做 live 大文件验证。
- Round23 已修复：抽出共享 Highway 状态机，解析响应 base/segment 确认，
  处理响应 seq 不匹配重试、error/allowRetry/over-window/delayTime、
  isReset、range、SegHead.flag、cache 地址；传输/ack 失败在多个服务器间
  轮换并指数退避；多分片结束后发 `PicUp.QueryOffset`，解析 hole 并只重传
  受影响分片，限制 3 次空洞查询与 5 次重置。图片、语音、视频、缩略图、
  群/私聊文件与 self-avatar 全部复用该状态机。实现保持顺序上传，未引入
  参考实现的窗口并发。

### B5. 未做未请求 push 的序列去重（低/中）

- QSICK `transport.py:167-185` 将每个未匹配 pending 的响应直接放入事件队列。
- acidify `PacketTransport.kt:297-304` 用最近 push sequence 缓存去重，
  避免重传造成重复事件。
- 影响：重连/重传时可能产生重复消息/通知事件；QSICK 高层的去重只覆盖部分
  派生事件，未覆盖所有协议 push。代码级差异，复现条件有限。
- Round20 已修复：QqTransport 对未匹配 pending 的响应维护 2048 项有界
  `recent push sequence` 缓存，重复 sequence 不再进入事件队列；新连接清空
  缓存。新增去重/容量测试；重复服务端 push 无法在实机中人为触发，本轮只有
  单元测试证据。

### B6. 签名策略存在参考偏差（低/中）

- QSICK `custom_face.py:64-69` 的 `modify_custom_face` 走全部平台默认签名；
  acidify 的 Linux 签名白名单不包含 `OidbSvcTrpcTcp.0x902e_1`
  （该命令在 Mac/Windows 名单中），而 QSICK-sign 的 general OIDB profile
  又已覆盖它，因此 Linux QSICK 会附带该 OIDB 的 SecSign。
- 影响：此前目标账号实测可修改/恢复自定义表情备注，服务端容忍；但这与
  yogurt PC 的签名策略不同。其他“all/none/non-linux”策略应按命令级抓包再
  对表，不宜只凭本报告批量调整。
- Round24 决策：暂保留现有 Linux 签名策略，不按 acidify 白名单移除
  `0x902e_1` 的签名；该项是参考分歧而非已证实的线上失败，后续需命令级
  抓包做 A/B。

### B7. 编码/上下文的低风险偏差

- `QqSsoClient.call` 默认 `encrypt_type="empty"`，而 acidify Service 默认
  WithD2Key；QSICK 业务调用点几乎都显式传 `d2`，登录/转票才用 empty，因此
  当前不构成实际错误，但默认值容易误用。
- `fetch_highway_session` 在没有 type=1 服务列表时回退到
  `htdata3.qq.com`，acidify 在会话中无该服务时是不足/报错；回退会掩盖
  会话列表解析问题。
- `custom_face.py:18-21/148-158` 的 osVersion/qVersion 仍是旧的
  `10.0.26200`/`9.9.28-46928`，而 acidify 用当前 appInfo（PC 的
  osVersion 为空）；目标账号此前实测可用，只是客户端身份元数据偏差。
- Round24 已修复：`QqSsoClient.call` 默认 `encrypt_type` 改为 `d2`；
  `fetch_highway_session` 在无 type=1 服务列表时抛错，不再回退
  `htdata3.qq.com`；custom-face 的 osVersion 改用空值、qVersion 改用
  `client.profile.qq_version`，旧版本常量移除。

## 三、服务/OIDB 层的其余中低风险

- 群文件上传 Ext 的 field 400 在 QSICK 使用全文 MD5，而 acidify/Lagrange
  要求前 10,002,432 字节的 MD5（Lagrange
  `OperationLogic.cs:266/355`，`FileUploadExt.cs:48-56`）；仅在大于约 10MB
  的文件上会触发，建议用 10MB+ 测试文件验证，再决定补齐 head MD5 或省略。
- Round20 已修复：`_hash_file` 同时计算前 10,002,432 字节的 head MD5，
  群文件 Ext field 400 改用 head MD5（file field 200 仍保留全文 MD5）。
  新增 >10MB 哈希测试；实机用 10,002,433 字节文件上传、删除并复核清单为空。
- 群通知只读响应字段 1 的当前页，不读 nextStartSeq/isEnd（QSICK
  `directory.py:1586-1646`；acidify `FetchGroupNotifications.kt:38-42`）；
  通知超过一页时，旧申请/通知可能不可见，也会影响依赖通知序号审批的路径。
- Round21 已修复：读取响应 f2 nextStartSeq 与 f4 isEnd，在每个 doubt 桶内
  按 count 上限翻页，并在重复游标、isEnd、nextStartSeq=0 时终止；新增两页
  合并/剩余 count/重复游标测试。headless 仍只做单次查询，签名实现现在能覆盖
  更旧的通知；多页路径仅单测，实机只读 `get_group_notices` 为 ok/0。
- 群文件列表按子消息存在性优先分类，忽略 item.type（QSICK
  `files.py:601-644`；acidify `GetGroupFileList.kt:49-68` 按 type 1/2 分发）；
  当服务端同时带空 folder 子消息时可能错误归类。
- Round21 已修复：按 item.type=1/2 分发，type 缺失时才回退到子消息存在性；
  新增类型优先、空对象与缺失回退测试；实机只读群文件根列表为 ok/0。
- 群成员列表丢弃 uin=0 的成员（`directory.py:290-298`），而 acidify 保留；
  对只有 UID 的成员会丢数据。
- Round22 已修复：`_parse_members` 与 `_member_list` 仅在 uin 与 uid 都为空
  时丢弃；列表去重键改为 (uin, uid)，UID-only 成员保留为 user_id=0、
  uid=<值>。新增解析与 Directory 列表端到端测试。
- 好友关系 SNS 解析的请求 key 与 isMsgDisturb 判定比 acidify 窄
  （`directory.py:174-176/330-337`）；可能把部分账号的提醒状态判为未知。
- Round22 已修复：请求 key 补 13580；`isMsgDisturb` 按偏移 4 起任意 0xff
  判定；isMsgDisturb/isSpecialCareOpen/isSpecialCareZone 在 key 缺失时均
  返回 false，不再返回 None。isBlock/isBlocked 仍无 wire 来源保持 None。
  新增缺失/非标准字节形状测试；实机 15 行 SNS 标志均为 bool。
- `oidb.py:36-48` 无条件写出 field 12；acidify 在 reserved=false 时通常省略。
  两家实现与现行参考各有取舍，不能仅据 acidify 判定谁对。

## 四、参考分歧，不应直接按 yogurt 改 QSICK

以下项目在 QSICK 与 acidify 之间不同，但 QSICK 至少与 Lagrange/SnowLuma/
NapCat 或现行 QQNT 抓包之一一致。先确认参考本身是否过期，再做 A/B：

- 群发送响应序号：QSICK 优先 PbSendMsgResp field 14，acidify 的群服务用
  field 11，但 Lagrange `SendMessageService.cs:37-38` 也优先 field 14。
- NTV2 私聊上传的 C2CUserInfo.targetUid：QSICK 用接收方 UID；Lagrange
  `NTV2RichMedia.cs:92` 和 SnowLuma `ntv2-upload-request.ts` 也用接收方，
  acidify 用自身 UID。
- 群文件上传/移动/删除/重命名及 `0x6D9_0` 的 appId/字段细节：QSICK 与
  SnowLuma/NapCat 的当前 QQNT 形状一致，部分 acidify service 使用旧值
  （如 appId=7 或额外的 field2）。另见上文 10MB MD5 是独立于 appId 的实际
  语义问题。
- 群名 `0x89A_15`、群简介 `0xFE5_2`、成员头衔 `0x8FC_2`、好友备注
  `0x912E_0/0x912F_0`、删除好友 field4、群申请 field7、好友请求响应 field4
  等：QSICK 与 Lagrange/SnowLuma/NapCat 有交叉支持，acidify 的部分字段布局
  可能较旧。
- `0x10C8`/`0x6D9_0` 的 OIDB reserved 值：QSICK 与 SnowLuma 一致，
  acidify 相反；需要原生抓包决定。
- LongMsgAttr 平台：QSICK `forward_send.py:34-37` 固定 Mac 三元组
  {4,1,7,0}，acidify/Lagrange 当前按 profile 选 Linux=6/Windows=3/Mac=7；
  WeQ/SnowLuma 的历史代码也使用 Mac 值。服务端是否校验未确定，不能直接改成
  Linux=6。
- 私聊 LongMsg 节点类型：QSICK、NapCatQQ 4.18.42、SnowLuma 使用
  ContentHead type=9/subType=4，Lagrange/acidify 使用 type=166；fromUid、
  pkgNum、clientSequence、msgUid、forwardExt 也在各家之间不一致。QSICK 保留
  type9 与当前 QQNT 形态，需原生抓包/A-B 后再决定。

## 五、覆盖与未发现具体问题

- 群/好友/资料/成员/文件的操作命令号、OIDB 外壳和大部分请求字段与
  acidify 一致；`0xFE7_3`、`0xFD4_1`、`0x5CF_11`、`0x6D6/0x6D8/0x6D9`、
  `0xE37` 等大量字段已核对。
- 消息层已核对：PbSendMsg 的外壳/字段号、群/私和临时场景、大部分响应字段、
  NTV2 上传/下载 OIDB 服务号和 scene/body 字段、私聊文件 trans0x211 与
  NotOnlineFile 字段、群文件发布字段、部分长消息/PTT/OCR 命令。
- 自定义表情、群精华、好友分类、点赞、用户状态、好友申请/群申请、pin、
  群文件文件夹等路径未发现新的 High 级字段差异。
- 本审计没有把“能返回成功”当作协议正确性的证明；反过来，字段偏差也不
  自动说明当前服务端会拒绝。

## 六、建议修复顺序与验证

1. 先修消息目标字段（A1/A2/A3/A5）并加 wire 级回归测试：
   - C2C 撤回/已读使用 f5/f11 的参考语义；
   - 回复 SourceMsg/Reserve 采用当前 SourceMsgResvAttr 结构，双向解析；
   - 私聊合并转发 peerUid 用目标好友 UID；
   - 群转发节点删除误写的 CommonGroup.field2；私聊 LongMsg 类型（9 vs 166）
     及 fromUid/pkgNum 等属于参考冲突，先做原生抓包/A-B，不直接按 yogurt 改。
   这些改动会改变现有请求字节，必须用原有消息、自聊和可清理的测试会话逐项
   验证，不能只靠单元测试。
2. 群发送者元数据（A4）：优先参考当前 QQNT 的成员信息/ExtraInfo 来源，
   避免每个事件额外发起高成本查询；先补解析和缓存衔接，再测试 Owner/Admin
   与普通成员的昵称、名片、角色。
3. 语音 NTV2（A6）、群文件 10MB MD5 等中等风险项：先加字段级测试，
   用短语音/大文件做可回滚验证。
4. 传输层（B1-B5）分步 A/B：
   - 为 SSO 增加按 profile/服务的 msgType 覆盖，先只对测试路径切 PC=0；
   - 对齐 HttpConn 请求和 profile appId；
   - 增强 Highway ack/range/flag 校验，再迁移上传器。
   登录/注册/签名链路影响面大，不能在没有可恢复会话的情况下直接批量切换。
5. 对第四节所有参考分歧，先采集当前目标客户端的原生包或进行隔离 A/B；
   不要把 acidify 的旧字段/旧 appId 直接套到 QSICK。

## 七、当前计划状态与证据

- 审计轮次没有修改 QSICK 协议源代码；群头像临时实现已在审计前按验证失败
  撤回（`logs/group-avatar-yogurt-probe-20261227.txt`）。当前签名实例仍为
  123 个方法，`set_group_portrait` 未暴露；群头像 OIDB 仍为原始
  portraitSequence=3/单图/无 pending；全部签名相关测试 344 项通过。
- 未修改或重新部署 QSICK-sign 签名器，也没有新增签名命令。
- 其余动作缺口（在线文件 5 项、`set_group_portrait`、`clean_cache`、
  `service_call`）仍未解决；其中在线文件/缓存/服务调用在 acidify 中也没有
  可用 pure 实现，需后续明确公开契约或用户决定。
- 本审计没有写入任何账号、群号、昵称、图片/URL、消息内容或凭据。

## 八、审计后修复进展（2026-12-27，Round 14）

- **A1 已修复**：C2C 撤回 Info 的字段 1 使用 ContentHead 字段 5、字段 6
  使用字段 11；C2C `message.read` 使用字段 11 的会话序列。公开事件的序列
  标签未改；修复的是请求构造的 wire 映射。回归测试与自聊 smoke 通过。
- **A2 部分修复**：发送回复改用 SourceMsgResvAttr 的 f1=oriMsgType、
  f2=sourceMsgId、f3=senderUid，并补 SourceMsg.senderUin；入站解析支持新
  布局并保留旧布局兼容。尚未在 SourceMsg 内嵌 quoted elements；当前依赖
  Flag=0 由客户端回补原消息。WIRE 测试与自聊回复 smoke 通过。
- **A3 已修复**：私聊合并转发 `LongMsgPeerInfo.peerUid` 使用已解析的目标
  好友 UID，不再使用自身 UID；新增 wire 回归断言。尚未用非自身测试好友
  做 live 验证（自聊无法区分新旧行为）。
- **A4 部分修复**：群发送者信息改为解析 Elem.extraInfo 的 nick/groupCard/
  flags（owner/admin/member），不再把整数 CommonGroup.field2 当昵称。
  只读目标群历史抽查：50 条消息中 23 条来自其他发送者，其中 12 条有昵称，
  角色计数 admin=12、member=11。尚无 ExtraInfo 时仍未接入成员缓存兜底。
- A5/A6（转发节点、语音 ExtBizInfo）、B1-B6 传输层发现和服务层中低项在
  Round14 时尚未修复；Round15 进展见第九节。
- 验证：定向消息/转发测试 48 项、全部签名相关测试 344 项通过；QSICK 重启后
  在线且 Signature 方法数保持 123。自聊测试消息已全部撤回，清理前后历史
  标记数为 2→0，删除动作均 ok/0；未改 QSICK-sign 签名器。证据见
  `logs/live-audit-message-fixes-20261227.txt`。

## 九、Round 15 审计修复进展（2026-12-27）

- **A5 部分修复/参考更正**：群转发节点删除 CommonGroup.field2 的 senderName
  写入，保留 field4 群名片和 field5=2；私聊节点继续使用 ContentHead
  type=9/subType=4，因为 NapCatQQ 4.18.42 与 SnowLuma 当前实现同样使用该
  类型（Lagrange/acidify 使用 166）。fromUid/pkgNum/clientSequence/msgUid/
  forwardExt 等字段存在参考冲突，已在第四节与 A5 更正，不再作为确定错误。
- **A6 已修复**：私聊语音 ExtBizInfo 增加字段 13 的私有 general flags；
  群语音 legacy reserve 移到字段 12、字段 11 置空、字段 13 保持群 general
  flags。定向消息/富媒体测试 49 项、全部签名相关测试 344 项通过。
- **实机验证**：QSICK 重启后在线，Signature 方法数仍 123。自聊两次临时语音
  发送均返回 status=ok/retcode=0；第二次在撤回前用 `get_msg` 实际查到该消息
  带 record 元素。临时消息均已用 `delete_msg` 撤回（ok/0），服务保持在线；
  历史分页接口本次未返回这些自聊 record（已作为观察限制记录），基线中没有
  既有语音记录被影响。未改 QSICK-sign 签名器，没有新增签名命令。证据见
`logs/live-audit-a5-a6-20261227.txt`。

## 十、Round 16 审计修复进展（2026-12-27）

- **A2 引用元素已补**：CachedMessage 增加 raw_elements；入站从 RichText 缓存，
  出站保存本次构造的 Elem。回复时把过滤后的原始 Elem 写入 SourceMsg.field5，
  并保留嵌套 SourceMsg/伴随 @/空格/serviceType=38 的过滤；没有 raw Elem 的
  特殊上传路径（如 upload_private_file）仍依赖 Flag=0 由客户端回取。
- **A4 成员缓存兜底已补**：成员事实缓存新增 nickname/role（card 原有）；
  EventMapper 只填充缺失字段，或在昵称只是 card 回退时换成缓存昵称，并仅在
  role 为空/member 时用缓存升为 owner/admin。OneBot/Milky 共用内部 sender。
  未查过成员列表/详情、缓存没有记录时不会编造。
- **测试**：签名相关测试 345 项通过；EventMapper/Milky 相关 105 项通过；
  消息+成员事实定向 54 项通过。服务方法数仍 123；未改 QSICK-sign 签名器。
- **实机验证**：重启后在线。自聊链式发送 A→B(引用 A)→C(引用 B) 均 ok/0，
  C 的 `get_msg` 返回 reply 元素；历史在清理前有 3 条测试标记消息。用 action
  回执 ID 撤回的尝试未移除历史消息；改用历史中的真实 message_id 后全部撤回，
  Q16/Q17 标记最终均为 0，服务在线。该现象暴露出下一节的新问题。
- 证据见 `logs/live-audit-a2-a4-20261227.txt`。

## 十一、实机发现（Round17 已修复删除失效，ID 数值仍不同）：发送回执 ID 与历史消息 ID 不一致

- 现场：`send_private_msg` 返回的 `message_id` 与随后
  `get_friend_msg_history` 中同一消息的 `message_id` 不同。
  `delete_msg` 使用发送回执 ID 时返回 ok/0，但消息在历史中仍存在（2 秒与
  5 秒复核均存在）；改用历史 message_id 撤回后立即消失。
- 代码线索：签名 `MessageLayer._send` 使用本地合成
  `message_id=(0x10000000<<32)|random`；自聊回显在 `handle_push` 经
  `_is_echo` 被整体丢弃，未把服务器消息 ID/回显字段回填到本地发送记录。
  QSICK 消息存储/事件与服务器历史因此可能使用两套 ID。
- 影响：OneBot/Milky 客户端使用发送动作返回的 message_id 做撤回等操作可能
  静默无效；发送事件的 message_id 与历史查询的 message_id 不一致。
  本轮诊断的测试消息已用历史 ID 全部撤回，Q16/Q17 标记清零。
- Round17 修复：`_reconcile_echo` 匹配发送预约后，把自聊回显的
  server_sequence/client_sequence/nt_sequence/random/time/native_msg_id
  合并到本地发送记录；回显早于发送响应的竞态用 `_pending_echoes` 延后合并，
  本地对外 message_id 保持不变。实机验证两种时序（等待 2 秒、发送后立即）下
  `delete_msg` 均可仅凭发送回执 ID 从历史移除消息，最终 Q18/Q19 标记清零。
- 仍未改变：发送回执/发送事件与历史返回的 message_id 数值不同，仍是本地与
  服务器两套 ID 命名空间；删除动作已通过回执 ID 生效，其他跨命名空间动作或
  缓存失效场景是否统一，需后续评估。
- 下一步：评估是否统一两套 ID 命名空间，并为 mark_msg_as_read/get_msg 等使用
  发送 ID 的动作补实际回归。
- Round25 会话内统一：`remember_history` 对 self_sent 历史按 chat +
  clientSequence/random/serverSequence 匹配本地发送记录，复用本地
  message_id，并清理同消息的服务器 ID 旧缓存行。发送回执、message.sent
  事件和会话内自聊/群历史的 message_id 现在一致。
- Round25 实机：自聊发送回执 ID == 历史 ID，按发送 ID 调 get_msg 与
  mark_msg_as_read 均 ok/0，按发送 ID 撤回后 Q25=0；群消息用发送回执中的
  conversation sequence 作为 message_seq 查询历史，发送 ID == 历史 ID，
  get_msg/撤回 ok/0，Q27 清零。限制：跨进程或其它设备发送的旧历史没有本地
  发送记录，仍使用服务器 msg_uid，因此不是跨进程全局单命名空间。
- Round25 新观察：`get_group_msg_history` 未传 message_seq 时可能使用缓存的
  group.info latest_seq；刚发送的 Q26 在 10 秒窗口内未出现，传发送回执的
  message_seq 后 Q27 立即可见。是否为 group.info 缓存导致需后续确认。
- Round26 已修复：`history.group` 无 message_seq 时对 group.info 强制
  `no_cache=True`，并与本地已知最新群序列 `latest_group_seq` 取 max；新增
  “缓存较旧、本地较新”回归。实机先预热群列表缓存后发送 Q28，立即不带
  message_seq 的群历史即可见新消息，发送 ID == 历史 ID，get_msg/撤回 ok/0。

## 十二、Round 17 修复进展（2026-12-27）

- **发送回执 ID 对账**：签名发送的本地合成 message_id 保留；自聊回显不再只做
  去重丢弃，而是按 random/client_sequence 预约找到本地发送记录，回填服务器
  序列、随机数与时间；并处理回显先于发送响应的 pending 路径。
- **测试**：消息协议测试 45 项通过；全部签名相关测试 347 项通过。成员事实/
  EventMapper 相关 105 项测试沿用 Round16 结果。服务方法数仍 123。
- **实机**：QSICK 重启后在线。发送后等待 2 秒，仅按发送回执 ID 撤回，
  历史标记 1→0；发送后立即按发送回执 ID 撤回，历史标记同样为 0。发送 ID 与
  历史 ID 数值仍不同，但删除动作已生效；Q16/Q17/Q18/Q19 最终残留均为 0，
  服务在线。未改 QSICK-sign 签名器，无新增签名命令。
- 证据见 `logs/live-audit-send-id-20261227.txt`。

## 十三、Round 18 传输修复进展（2026-12-27）

- **B2 已修复**：HttpConn.0x6ff_501 会话请求对齐 acidify 当前布局，携带
  uin、A2、bid=2、f9=9、f10=8，省略默认字段 2/11；新增字段级测试。
- **B3 部分修复**：Highway baseHead 与 loginSigHead 的 appId 改为 profile
  appId，覆盖所有 RichMediaUploader 上传路径与 self-avatar；base seq 仍待
  B4。测试使用的 Linux profile 断言 appId=1600001615；Windows 使用同一
  profile 字段取值但未单独新增测试。
- **测试**：全部签名相关测试 348 项通过；富媒体+头像定向测试 11 项通过。
- **实机**：重启后在线、Signature 方法数仍 123。自聊发送一张 64×64 内存生成
  PNG + 文本标记：send_private_msg ok/0，get_msg 含 image 元素；图片经
  NTV2 预检、HttpConn 新会话、profile appId 的 Highway 上传成功；随后按发送
  回执 ID 撤回 ok/0，历史标记 1→0，Q16–Q20 最终残留均为 0。未改 QSICK-sign
  签名器，无新增签名命令；服务端图片上传对象无删除接口，将由服务端回收。
- B1、B4–B7 与其余服务层项仍待处理。证据见
  `logs/live-audit-highway-20261227.txt`。

## 十四、Round 19 传输修复进展（2026-12-27）

- **B1 已修复**：QqSsoClient 的 SSO reserved 字段不再固定为 Android 的
  msg_type=32；PC profile（Linux/Windows）默认不写 msg_type/nt_core_version，
  Android profile 映射为32/100；调用方可以显式覆盖。密码学/客户端级测试
  64 项、全部签名相关测试 351 项通过。
- **实机**：重启后在线，Signature 方法数仍 123；等待 3 秒后在线；群列表动作
  返回 ok/0；自聊发送返回 ok/0，按发送回执 ID 撤回 ok/0，测试标记 1→0，
  Q21 最终残留为 0；动作完成后实例仍在线。未执行新的 QR 登录，因此只验证了
  会话恢复/现有会话上的动作请求，未重新走完整扫码登录链路。未改 QSICK-sign
  签名器，无新增签名命令。
- B3 base seq、B4–B7、发送/历史 ID 命名空间统一与其余服务层项仍待处理。
  证据见 `logs/live-audit-msg-type-20261227.txt`。

## 十五、Round 20 传输/服务修复进展（2026-12-27）

- **B5 已修复**：未匹配 pending 的 push 响应按 sequence 做 2048 项有界去重，
  新连接重置；新增两项去重/容量测试。无法在本轮服务端人为制造重复 push，
  因此没有对应实机证据。
- **群文件 head MD5 已修复**：群文件上传 Ext 的 field 400 不再写全文 MD5；
  `_hash_file` 同时产生前 10,002,432 字节 head MD5，新增 >10MB 哈希测试。
- **测试**：transport + file 定向 13 项、全部签名相关测试 354 项通过。
- **实机**：重启后 online/123 方法；上传 10,002,433 字节临时文件到账号测试
  群，`upload_group_file` 返回 ok/0、file_id 存在、published=true、size 正确，
  文件清单出现该文件；`delete_group_file` 返回 ok/0，最终群文件清单 Q22 残留
  为 0；最终服务端群历史 Q22 残留也为 0。上传事件在 QSICK 本地消息库中被找到
  并通过 `delete_msg` 撤回（ok/0）；QSICK 本地消息缓存仍保留该已撤回事件行
  （与此前 Q16–Q21 测试消息一样，属于缓存保留行为，不是服务端残留）。
  本地临时文件已删除，服务保持在线。未改 QSICK-sign 签名器。
- B3 base seq、B4 Highway 确认/续传、B6/B7、发送/历史 ID 命名空间统一与其余
  服务层项仍待处理。证据见 `logs/live-audit-b5-groupfile-20261227.txt`。

## 十六、Round 21 服务层修复进展（2026-12-27）

- **群通知分页已修复**：`group.notices` 现在读取 nextStartSeq/isEnd，在每个
  doubt 桶内翻页，按 count 上限收集，重复游标立即终止；单页响应保持兼容。
  新增两页合并、剩余 count 和重复游标测试。
- **群文件列表类型分发已修复**：解析优先使用 item.type（1=文件、2=文件夹），
  type 缺失才保留旧的子消息存在性回退；新增类型优先级测试。
- **测试**：目录定向 84 项、全部签名相关测试 357 项通过。
- **实机**：重启后 online/123 方法；只读 `get_group_notices` 返回 ok/0 且含
  通知列表；账号测试群唯一；只读 `get_group_root_files` 返回 ok/0，文件条目
  `is_folder=false`，没有 folder 条目；动作后实例仍在线。本轮没有写操作或
  测试文件，无需回收。
- 限制：没有强制分页的现有通知数据，也没有可区分的 folder 条目，因此多页
  合并和 type=2 路径由单测覆盖；headless 的 `group.notices` 仍是单次查询。
- B3 base seq、B4 Highway 确认/续传、B6/B7、发送/历史 ID 命名空间、A5/A2/A3
  与其余服务层/动作项仍待处理。证据见
  `logs/live-audit-groupnotices-filetype-20261227.txt`。

## 十七、Round 22 服务层修复进展（2026-12-27）

- **UID-only 群成员已修复**：解析与会员列表两处不再因 uin=0 丢弃带 UID 的
  成员；去重使用 (uin, uid)。新增解析与 Directory 列表端到端测试。
- **好友 SNS 已修复**：请求补 13580；isMsgDisturb 采用偏移 4 起任意 0xff
  的判定；SNS 三标志缺失时返回 false，对齐 headless/acidify 的布尔契约。
  isBlock/isBlocked 仍无 wire 来源保持 None，relation_flags_partial 保持 true。
- **测试**：目录定向 90 项、全部签名相关测试 363 项通过。
- **实机**：重启后 online/123 方法；只读 `get_friend_relation_list` 返回
  ok/0，15 行均有 relation_flags，isMsgDisturb/isSpecialCareOpen/
  isSpecialCareZone 均为 bool（无 None），isBlock/isBlocked 仍为 None；
  只读测试群成员列表返回 ok/0（4 行，UID-only 0 行）；动作后实例仍在线。
  本轮无写操作或测试文件，无需回收。
- 限制：现网测试群没有 UID-only 成员，该路径仅单测；非标准 SNS 字节形状
  也由单测覆盖；headless 的 isBlock/isBlocked 可能来自原生缓存，签名侧仍
  保持 None。未改 QSICK-sign。
- B3 base seq、B4 Highway 确认/续传、B6/B7、发送/历史 ID 命名空间、A5/A2/A3
  与其余动作项仍待处理。证据见
  `logs/live-audit-sns-uidonly-20261227.txt`。

## 十八、Round 23 传输修复进展（2026-12-27）

- **B3 已完成**：Highway baseHead 首包 seq=1、随每次 DataUp/QueryOffset
  请求递增；群/私聊文件上传的 baseHead appId 也改为 profile appId。
- **B4 已修复**：共享 `_upload_highway_blocks` 状态机实现响应 seq 校验、
  error/allowRetry/over-window/delayTime、isReset、range、SegHead.flag、
  cache 字段、服务器轮换与指数退避、QueryOffset/hole 重传（最多 3 次）、
  重置上限 5。保持顺序上传，不引入并发窗口。
- **测试**：新增 Highway 状态机测试 12 项；媒体/文件定向 28 项、全部签名
  相关测试 375 项通过。
- **实机**：重启后 online/123 方法；向唯一测试群上传 1.5MB 临时文件，
  `upload_group_file` 返回 ok/0、file_id 存在、published=true、size 正确，
  根目录清单可见；随后删除文件并撤回本地捕获的上传事件（ok/0），最终
  服务端群历史与文件清单 Q23 残留为 0。上传事件在 QSICK 本地消息缓存中
  仍保留已撤回行（同前几轮测试），本地临时文件已删，服务保持在线。
- 限制：QueryOffset/hole 路径由单测覆盖；实机多分片上传成功，但未直接
  观测本次是否进入 hole 查询分支。未改 QSICK-sign，无新增签名命令。
- B6/B7、发送/历史 ID 命名空间、A5/A2/A3 与动作缺口仍待处理。证据见
  `logs/live-audit-highway-b4-20261227.txt`。

## 十九、Round 24 B7/上下文修复进展（2026-12-27）

- **B7 已修复**：SSO 业务默认加密类型改为 d2（登录/转票仍显式 empty）；
  Highway 会话无 type=1 服务列表时抛出 `MessageSendError`，删除 htdata3
  回退；custom-face 请求 osVersion 为空、qVersion 取当前 profile 版本，
  旧 `10.0.26200`/`9.9.28-46928` 常量移除。
- **B6 保留**：Linux 上 `0x902e_1` 的签名策略不改，理由与目标账号此前实测
  证据见上述 B6 决策。
- **测试**：新增默认 d2 加密回归；avatar/files/video 假 HttpConn 响应补
  type1 服务器地址；全部签名相关测试 376 项通过。
- **实机**：重启后 online/123 方法；只读 `fetch_custom_face` 返回 ok/0
  （2 个收藏表情）；自聊发送带 Q24 标记的图片消息返回 ok/0，按发送回执 ID
  撤回 ok/0，最终服务端历史 Q24=0，服务仍在线；上传路径证明当前 HttpConn
  确实提供 type1 服务器列表。QSICK 本地消息缓存仍保留该已撤回测试行
  （Q24=1），未改签名器。
- 限制：默认 d2 与 custom-face modify 的请求字段由单测覆盖；实机只做了
  只读 fetch_custom_face 与图片上传/撤回，未修改用户收藏表情备注。
- B6 参考分歧、发送/历史 ID 命名空间、A5/A2/A3 与动作缺口仍待处理。证据见
  `logs/live-audit-b7-context-20261227.txt`。

## 二十、Round 25 消息 ID 统一与动作验证（2026-12-27）

- **会话内 ID 统一**：历史中的自发消息匹配本地发送记录并复用本地
  message_id；发送回执、发送事件和会话内历史不再出现两套 ID。匹配按 chat +
  clientSequence/random/serverSequence；匹配成功后移除同一消息的服务器 ID
  旧缓存行。
- **测试**：新增历史自发消息复用本地发送 ID 的回归；消息协议 46 项、全部
  签名相关测试 377 项通过。
- **实机（私有）**：重启后 online/123；发送 Q25 后，发送回执 ID == 历史 ID；
  用发送 ID 调 get_msg / mark_msg_as_read 均 ok/0；按发送 ID 撤回成功，
  最终自聊历史 Q25=0。
- **实机（群）**：发送 Q27，用回执 conversation sequence 查询群历史，发送
  ID == 历史 ID；get_msg 与按发送 ID 撤回 ok/0，最终显式锚点历史 Q27=0。
  Q26 未传 message_seq 时 10 秒内未出现，属上述默认锚点观察；稍后无 seq
  查询中未见 Q26/Q27 标记。
- **限制**：跨进程/其它设备的旧历史仍使用服务器 ID；QSICK 本地消息缓存
  仍保留 Q25–Q27 已撤回行（各 1）。未改 QSICK-sign。
- 后续：确认并修复群历史默认锚点可能使用缓存 latest_seq 的问题；A5/A2/A3、
  B6 参考分歧与动作缺口仍待处理。证据见
  `logs/live-audit-message-id-unify-20261227.txt`。

## 二十一、Round 26 群历史默认锚点修复（2026-12-27）

- **群历史默认锚点已修复**：`history.group` 无 message_seq 时强制刷新
  group.info，并把其 latest_seq 与本地 `latest_group_seq` 取 max，避免
  group.info 缓存滞后导致刚发送的群消息不可见。
- **测试**：新增“群列表缓存较旧、本地序列较新”回归；历史定向 5 项、全部
  签名相关测试 378 项通过。
- **实机**：重启后 online/123；先调用一次 group.list 预热群缓存，再发送
  Q28。立即用**不带 message_seq** 的 get_group_msg_history 查询，成功看到
  新消息，且发送回执 ID == 历史 ID；get_msg 与按发送 ID 撤回均 ok/0，
  最终 Q28 群历史残留为 0。本地消息缓存仍保留已撤回 Q28 行（1）。
- 未改 QSICK-sign，无新增签名命令。A5/A2/A3、OIDB field12 参考取舍、B6
  参考分歧与动作缺口仍待处理。证据见
  `logs/live-audit-group-history-anchor-20261227.txt`。

## 二十二、Round 27 A2 回显补 raw_elements（2026-12-27）

- **A2 改进**：`_apply_echo` 在本地发送记录的 raw_elements 为空时，从自聊
  回显复制 raw_elements；历史加载仍用完整历史行覆盖本地记录。这样
  `upload_private_file` 等不构造原始 Elem 的特殊上传路径，在回显/历史到达
  后回复可内嵌 quoted elements，不必只依赖 Flag=0 回取。
- **测试**：回显测试新增 raw_elements 从空到填充的断言；消息协议 46 项、
  全部签名相关测试 378 项通过。同步修正 hook-parity 文档中 custom-face
  osVersion 的过时描述（现按 AppProfile，PC 为空）。
- **实机**：重启后 online/123；未向账号注入私有文件特殊路径（上传会留下
  无法通过现有动作删除的服务器文件对象），因此该路径为单测覆盖。A2 的
  Flag=0 兜底保留。
- 未改 QSICK-sign，无新增签名命令。A5/A3、嵌套合并转发边缘、OIDB field12
  参考取舍、B6 参考分歧与动作缺口仍待处理。

## 二十三、Round 28 forward_group_single_msg 卡片重传（2026-12-27）

- **顶层 forward 卡片重传**：`forward_group_single_msg` 复制源消息时，若元素
  是 forward，会按源会话调用 LongMsg get 取节点，按目标会话重新 upload，并用
  新 `res_id` 构造目标转发预览元素；不再直接把源会话的 `res_id` 发给目标。
- **测试**：新增 fake fetch/upload 回归，验证源 `res_id` 被替换、目标群与节点
  正确、源消息元素不变；forward 定向 7 项、全部签名相关测试 379 项通过。
- **未做实机注入**：该测试会生成无法通过现有动作删除的 LongMsg 资源对象，
  因此只做离线单测；服务重启后仍 online/123 方法。
- **限制**：forward 节点内容内部再嵌套 forward，以及 `forward.send` 输入中的
  nested forward 节点仍明确拒绝（避免再次复用不可打开的旧 res_id）。
  未改 QSICK-sign，无新增签名命令。

## 二十四、Round 29 forward_group_single_msg 持久库 fallback（2026-12-27）

- **动作层 fallback**：`forward_group_single_msg` 在签名账户下先用
  `find_message` 查 QSICK 持久消息库；找到源消息时把
  `_source_elements`/`_source_chat_type` 作为内部字段交给签名引擎。引擎仍优先
  签名缓存，只有在缓存未命中时才采用 fallback；两边都没有时保留原缓存缺失
  报错。正常 headless 账号不触发该查找。
- **测试**：新增签名引擎 fallback、动作层签名账户/混合模式识别、headless
  不变性共 4 项回归；forward+action 定向 11 项、全部签名相关测试 383 项通过。
- **实机**：自聊发送唯一文本标记 → 重启清空签名内存缓存 → 转发同一源消息到
  自聊成功 → 目标 `get_msg` 含标记 → 私有历史出现 2 条标记消息 → 删除 2 条后
  历史标记数为 0。最终服务 online/123 方法。测试仅为文本消息，服务器端已清空；
  本地 QSICK 消息库可能按既有策略保留已撤回行。
- 未改 QSICK-sign，无新增签名命令。

## 二十五、Round 30 forward.send 嵌套节点 piggyback（2026-12-27）

- **嵌套输入**：`forward.send`/`send_group_forward_msg`/
  `send_private_forward_msg`/`send_forward_msg` 的节点 content 为 node 数组时，
  `_parse_nodes` 递归解析为 `inner_forward`，深度上限对齐 SnowLuma 的 3。
- **递归上传与预览**：内层先上传得到 `resId`/UUID；外层节点用 LightApp JSON
  （`com.tencent.multimsg`，`meta.detail.uniseq` 与 `extra.filename` 为内层 UUID）
  替换内嵌链，并把内层 msgBody 与更深层 action 以 UUID 为 actionCommand 放入
  外层 LongMsgResult 的 piggyback action；支持节点级 source/summary/prompt/news。
- **测试**：新增 nested wire 回归（两次上传、外层 MultiMsg+UUID action、LightApp
  resid/uniseq、内层/外层节点 body）与 3 层深度限制回归；forward 定向 10 项、
  全部签名相关测试 385 项通过。新增 outbound 命令为 0，未改 QSICK-sign。
- **实机/限制**：该路径会生成现有动作无法删除的 LongMsg 资源，因此未做账号注入；
  重启后服务 online/123。节点 content 直接含 forward 元素（包括 forward.get 返回
  的嵌套卡片）仍显式拒绝；QQ 客户端对 piggyback 预览的渲染未在实机验证。

## 二十六、Round 31 源 forward 卡片树递归展开（2026-12-27）

- **递归展开**：`forward_group_single_msg` 的源消息顶层 forward 卡片按源会话取
  节点后，节点内再含 forward 时递归处理到 SnowLuma 的 3 层；仅含一个 forward
  的节点转为 innerForward piggyback，混合内容中的每个 forward 按目标会话独立
  重传并替换为新 `res_id` 预览。
- **节点直接 forward**：`forward.send` 系列节点 content 直接给 forward 元素时
  不再拒绝，按调用方提供的 `res_id` 构建平面 serviceID-35 卡片；不会自动按
  目标重传。`forward.get` 返回的嵌套卡片在源消息复制路径中由递归展开处理。
- **测试**：新增节点 direct forward 卡片、单 forward 转 innerForward、混合内容
  重传、卡片树深度限制 4 项回归；forward 定向 14 项、全部签名相关测试 389 项
  通过。新增 outbound 命令为 0，未改 QSICK-sign。
- **实机/限制**：该路径会产生不可删除的 LongMsg 资源，未做账号注入；重启后
  online/123。`forward.send` 输入的 direct forward 元素不自动按目标重传；
  QQ 客户端对嵌套 piggyback/预览树的渲染未在实机验证。

## 二十七、Round 32 forward_friend_single_msg 支持（2026-12-28）

- **公开私聊入口**：`forward_friend_single_msg` 加入签名
  `FORWARD_OPS`/capabilities，复用 `_copy_single` 的私聊目标路径；此前该公开
  动作在签名模式报不支持。方法总数由 123 增至 124。
- **共享 fallback**：动作层抽取共享的 `signature_source_params`，群/私聊入口
  共用签名账户判定与 QSICK 持久库源消息 fallback；headless 请求不经该逻辑。
- **测试**：新增 friend 引擎复制与 friend 动作 fallback 回归，并补 capability
  断言；forward/action/capability 定向 35 项、全部签名相关测试 391 项通过。
- **实机**：重启后签名服务 124 方法并暴露 `forward_friend_single_msg`；自聊
  源消息 → friend 动作转发到自聊成功 → 目标 get_msg 含标记 → 私有历史 2 条
  标记 → 删除 2 条后历史归零。最终 online/124。测试仅文本消息，服务器端已清空；
  本地 QSICK 库可能保留已撤回行。未改 QSICK-sign，无新增签名命令。
- **说明**：QSICK headless 映射中仍没有 friend 入口；本次补齐的是签名侧公开
  动作能力，不改变 hook/headless 的映射。

## 二十八、Round 33 fetch_custom_face_detail（2026-12-28）

- **公开详情动作**：`fetch_custom_face_detail` 加入签名 dispatch/capabilities，
  读取 Faceroam 列表后以 OIDB `0x902E_1` opType=2（`reserved=1`）批量补备注；
  方法数由 124 增至 125。`count` 默认 48，`count=0` 不发请求；重复/缺失 emoji
  id 报错，缺失备注回空串。命令已由现有 QSICK-sign OIDB profile 覆盖，未改签名器。
- **返回契约**：公开动作按 SnowLuma 返回数组
  `{emoji_id,resId,url,md5,desc}`；签名 transport manager 要求 dict，引擎内部
  返回 `{count,faces}`，动作适配器再解包，避免 manager 拒绝非 dict 结果。
- **测试**：新增详情映射/legacy 备注回退、缺失备注默认空串、count=0 无请求、
  engine 分发与动作解包回归；custom-face/action/capability 定向 30 项、全部签名
  相关测试 396 项通过。
- **实机（只读）**：重启后签名服务 125 方法并暴露 `fetch_custom_face_detail`；
  列表 count=2 与详情 count=2 均 HTTP 200，详情数组 2 条、字段齐全、resId/MD5
  与列表一致，desc 均为字符串。未写入账号、无需清理；最终 online/125。
- **说明**：QSICK headless 映射仍无该动作；B6 的 unsigned modify A/B 与 OIDB
  field12 参考取舍仍未验证。证据见 `logs/live-audit-face-detail-20261228.txt`。
