# 签名模式（纯协议）设计

签名模式让 QSICK 不依赖 QQNT 进程、pipe session 或注入钩子运行。它通过
qskey 向 `QSICK-sign` 请求包签名，自己实现 QQNT 的登录/SSO/消息协议，并复用
QSICK 现有的消息缓存、在线账号、网络配置和 #QS 应答器。

常规模式并不排斥签名实例：账户管理页可以在注入实例之外同时运行一个签名实例，
两者按账号并存。**签名模式**（`--signature`）则是给不想安装 QQ 的用户准备的纯协议
入口，它跳过 QQNT/pipe 检查和运行时步骤，只启动签名传输。

## 1. 启动模式

QSICK 现在有三个显式传输模式和一个默认模式：

| 入口 | 命令/参数 | 说明 |
| --- | --- | --- |
| 默认 | 无参数 / `start.bat` / `start.sh` | 保持原有的 headless/pipe 行为；可与签名实例并存 |
| 旧模式 | `--pipe`、`--mock` | 与原行为相同 |
| 签名模式 | `--signature` | 仅启动纯协议签名传输 |

启动脚本：

- Windows：`start.bat signature` 或 `start-signature.bat`
- Linux：`./start.sh signature` 或 `bash start-signature.sh`

冻结版启动器（`packaging/launcher.py`）遇到 `--signature` 时跳过
`headlessClient/Pipe` 的 QQNT 客户端门禁。QSICK 源码启动时，签名路径走
`Runtime._start_signature()`；该路径不重置 pipe 队列、不轮询 `Pipe` 事件、
不接管 `headlessClient/Pipe`、也不自动启动 headless/pipe 实例。

QSICK 自己的重启仍通过原进程参数重启，因此 `--signature` 会被保留。

### Manager / SSHmanager

两个 manager 都把启动模式保存在各自的 AppData `settings.json`：

```json
{ "startup_mode": "normal" }
```

或

```json
{ "startup_mode": "signature" }
```

- 键不存在时，启动器会在创建主窗口、调用自检 `Ready()`/`Check()` 之前先弹出
  一个小窗口要求选择；选择前不会执行任何自检，也不会自动启动 QSICK。
- 键选中后立即写入；后续启动不再询问。设置页仍可更改。
- 常规模式传给 QSICK 的参数与原来完全相同，不增加任何新参数。
- 签名模式才追加 `--signature`。SSHmanager 追加在远端 screen 命令的
  `uv run ... qsick` 参数末尾。
- 重启重新读取磁盘上的 `startup_mode`，因此重启保持原模式。
- 签名模式会跳过：
  - QSICK 的 QQ/pipe 运行时检查；
  - manager 的 `headlessClient/Pipe` / `headlessClient/LinuxQQ` 运行时步骤；
  - QQ 客户端下载/校验、LinuxQQ 依赖安装和 quick-connect 的 Pipe 扫描。
  向导中的运行时步骤仍保留，会显示为“签名模式已跳过”。

## 2. 签名实例

账户管理页新增与 pipe session 同级的 **签名协议** 版块。实例是单例，
配置保存在 QSICK data 目录的 `signature/instance.json`，登录会话保存在
`signature/session.json`（POSIX 0600，原子写入）。

创建/更改配置弹窗复用网络配置页的模态框风格，字段：

- 签名平台：Linux（默认）/ Windows
- 签名协议：Lagrangev1 / Lagrangev2（默认）/ onebot
- authorizekey（qskey）
- 签名服务器：可填，留空使用默认 `https://sickcc.online:18080`
- 高级选项（可折叠）：
  - QQ 版本（留空按平台默认）
  - QUA（留空按平台/版本生成）
  - 代理
  - 实例显示名
- 申请 qskey 的链接：<https://qm.qq.com/q/ZeL9PtqDcs>，显示为
  “点我加群申请qskey”。

签名实例支持启动、关闭、删除、更改配置、#QS 开关、登录二维码、自动登录开关，
并显示运行/扫码/已登录/已登录·离线/被踢出/错误状态和当前账号。两种模式下都只
允许一个签名实例；有实例时创建按钮只提供“更改配置”。

常规模式下，签名实例与注入实例同时运行：签名账号通过 `kind = signature` 出现在
在线账号里，动作和网络配置仍按账号路由，不会因为跑着 headless/pipe 就拒绝启动
签名实例。

API 使用独立命名空间 `/api/signature-instance`，不复用旧的 `/api/accounts*`：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/signature-instance` | 状态和公开配置（不回显 qskey） |
| POST | `/api/signature-instance/config` | 创建/更改配置 |
| POST | `/api/signature-instance/start` | 启动（常规模式与签名模式均可） |
| POST | `/api/signature-instance/close` | 关闭 |
| POST | `/api/signature-instance/delete` | 删除配置和会话 |
| POST | `/api/signature-instance/status-command` | #QS 开关 |
| POST | `/api/signature-instance/auto-login` | 自动登录开关 |
| POST | `/api/signature-instance/qr/refresh` | 刷新二维码 |
| GET | `/api/signature-instance/qrcode` | 二维码/阶段轮询 |
| GET | `/signature-instance/qr` | 二维码 iframe 页面 |

只有在签名模式下，账户管理页 pipe session 版块的所有按钮、输入和下拉（包括
新增、启动、关闭、删除、端口、#QS、自动启动）才禁用；常规模式下注入实例与签名
实例可同时运行，两个版块都保持可用。

### 自动登录

- 开启：QSICK 启动时自动启动签名实例，并优先用已保存会话登录；没有有效会话时
  进入二维码流程。常规模式同样遵守该开关，签名模式则把它作为唯一传输。
- 关闭：QSICK 启动后不自动拉起签名实例；在页面点击启动后走二维码登录。
- 引擎每次启动时也遵循该开关的当前值。登录成功后凭据写入会话文件。

### 断网后的已登录·离线

已经完成在线登录后，如果 QQ 连接因网络切换/中断而断开，签名实例不会把登录态
清掉，也不会进入错误终态。引擎保留账号身份并以“已登录·离线”显示：

- `running = true`、`logged_in = true`、`online = false`、`phase = "offline"`；
- 界面状态徽标显示“已登录·离线”，不再显示红色“错误”；
- 引擎按快速重连次数重试，之后按 `offline_retry_interval`（默认 15 秒）持续重试；
- 网络恢复后自动用保存的会话重新注册并回到在线状态；
- 只有服务器拒绝保存的会话或账号被踢出时，才清会话并转入错误/重新扫码。

离线期间依赖 QQ 的动作会明确报告账号不在线；账号的网络监听和客户端本身保持
已登录状态，网络恢复后无需重启 QSICK 或重新扫码。

### #QS

签名实例登录后，若 #QS 开关开启，其 QQ 号会加入 `Runtime.status_command_accounts()`。
  普通消息仍然走 QSICK 的 EventMapper、消息存储和分发链，因此 `#QS` 回复同样
经过账号路由、内核出站限制和消息缓存。

### 在线账号 / 网络配置

签名账号不仅出现在签名版块，还进入：

- `Runtime.online_accounts()`（`kind = signature`）；
- 网络配置页左侧账号栏；
- 网络配置的账号作用域、#QS 应答和状态接口。

消息事件以实例 id `signature` 发布到 Runtime，由 `InstanceHub` 建立该实例的
MaxStore 数据库，并复用消息缓存和消息分发逻辑；不会为纯协议另写一套缓存。

## 3. 纯协议实现

实现位于 `src/qsick/signature/protocol/`，不调用 QQNT、不注入进程、不使用
Lagrange 二进制或库。协议字段/流程参考公开逆向资料和现有实现结构，但代码是
QSICK 自己的 Python 实现。

分层：

1. `signer.py`：qskey 签名的 HTTP 客户端，支持 Lagrangev1（v1 `{cmd,seq,src}`）、
   Lagrangev2（`/sign/sec-sign` 的 `{uin,command,seq,body,guid,qua,platform}`）
   和下拉三选中的 onebot 根路径。服务器地址可自定义，平台可 Linux/Windows，
   可带 QQ 版本/QUA/代理；408/429/5xx 和传输错误按指数退避重试。
2. `crypto.py` / `proto.py`：TEA、secp192k1 密钥交换、二进制读写和最小
   protobuf 读取器。
3. `wtlogin.py` / `tlv.py`：WTLogin code2d 封包、QR 申请/轮询、登录票据解析。
4. `sso.py` / `ntlogin.py`：QQ SSO protocol 12/13 帧、登录后的注册/心跳，
   以及 PC `SsoKeyExchange` + `SsoNTLoginEasyLogin` 的 A1 换票。
5. `session.py`：版本化的会话凭据存储（只保存恢复在线需要的票据，不保存密码或
   qskey）。
6. `engine.py`：异步引擎，对外提供启动/停止/二维码/登录状态和事件回调。
7. `messaging.py`：用同一个 SSO 连接接收 `MsgPush`、发送
   `MessageSvc.PbSendMsg`，把消息转成 QSICK 的 canonical Message 事件。

QSICK 的 `SignatureManager` 负责配置、生命周期和 UI 状态，`SignatureTransport`
实现现有 `Transport` 接口，把登录、消息、通知事件送入 Runtime。

## 4. 签名服务器 qskey 登录记录

`QSICK-sign` 的 `qskey.json` 保持旧的字符串数组格式。登录记录写入同目录的
`qskey.json.logins.json`：

```json
{
  "version": 1,
  "logins": {
    "qskey": [
      {
        "uin": "123456789",
        "last_login_unix": 1798080000,
        "login_count": 1,
        "platform": "Linux",
        "protocol": "milky"
      }
    ]
  }
}
```

qskey 管理页（`https://sickcc.online/qskey_manage`，状态页
`https://sickcc.online/qsick_sign_status`）列出每个 key 下的多个 QQ 号及每个号
的上次登录时间。这两个页面通过 NPS 转发，访问时不需要带端口。记录由两条路径产生：

- 纯协议客户端登录成功后调用 `POST /milky/api/sign/login-report`（带 qskey
  鉴权；`onebot` 使用 `/onebot` 根路径），这是权威记录；
- 兼容旧客户端：带有效 `uin` 的登录类签名请求（`wtlogin.*`、
  `trpc.login.*` 等）成功时也会补记，普通消息签名不会记为登录。

删除 qskey 会同时清理它的记录；最多保留 64 个 QQ/qskey。

## 5. 消息层

登录成功后，`QrLoginEngine` 持有同一个在线 SSO 连接并启用 `MessageLayer`：

- 接收：`trpc.msg.olpush.OlPushService.MsgPush` 中的群聊/私聊消息被解成
  `{"qsick_cmd": "message.group"|"message.private"|"message.sent", "payload": ...}`；
  Manager 把它包成 `PacketEvent`，Runtime 再走现有 EventMapper、实例 MaxStore、
  message cache 和分发链。支持文本、@、回复、表情（旧版 `Elem.face(2)`，以及
  新式 `CommonElem` serviceType 33/37 小黄脸/超级表情，保留超级表情的 result id）、
  商城表情（Elem 6，保留
  emoji 资源 id、表情包 id、key 和摘要）、传统 `notOnlineImage`/`customFace`
  图片（带 md5、尺寸以及可用的摘要/子类型）、NTV2
  `commonElem` 图片（带 file UUID、URL、尺寸、md5/sha1、摘要和子类型）、NTV2
  语音/视频（带文件名、大小、sha1、时长和视频尺寸）以及传统顶层 PTT/VideoFile
  元素，还包含 C2C 文件（`RichText.notOnlineFile`、`MessageBody.msgContent`
  的 `FileExtra`）、群文件（Elem 13、`TransElem` 24）、LightApp/RichMsg 的
  JSON/XML 卡片、JSON/XML 合并转发卡片，以及官方机器人 markdown
  （`CommonElem` serviceType 45，图片链接位于 `MarkdownData.content`）；离线文件
  下载回执会被忽略，成功解码的卡片/markdown 按 QQNT 行为丢弃普通文本兼容项，
  商城表情也会丢弃 QQ 紧跟在其后的摘要文本
  兼容项。同一文件的新旧重复元素会去重，现代元素
  优先。无法识别的纯非文本消息会保留为显式 `unknown` 占位元素，避免整条消息在
  入缓存前消失。
- 发送：`engine.send("message.send", {"chat": ..., "elements": [...]})`
  通过 `MessageSvc.PbSendMsg` 发送；当前支持文本、@、回复、QQ 表情（id < 260 走
  旧版 `Elem.face`，id >= 260 走 `CommonElem` 33）、商城表情、图片、
  语音、视频、群/私聊文件、JSON/XML 卡片和合并转发。群文件上传走 OIDB
  `0x6D6_0`/`0x6D9_4` 与 Highway 71，私聊文件走 `0xE37_1700`、Highway 95 和
  `trans0x211`/`FileExtra`；合并转发先经 `SsoSendLongMsg` 上传节点，再发送预览卡片。
  图片支持 `base64://`、`file://`、本地路径和 HTTP(S) 来源，经 NTV2 上传
  （私聊 `0x11C5_100`、群聊 `0x11C4_100`）后发送现代 `commonElem`，服务端
  返回的传统兼容元素也一并带上。发送成功返回
  `message_id`/`message_seq`，并发布一条 canonical 的 `message.sent`。
  语音 `record` 元素也使用本地路径、`base64://`、`file://` 或 HTTP(S) 来源：先用
  `silk-python` 和 ffmpeg 统一编码为 Tencent SILK，再经 `0x126D_100`/`0x126E_100`
  与 Highway 1007/1008 上传，作为 `commonElem`（businessType 12/22）发送；单个私聊
  语音还会附带服务端下发的传统 PTT 兼容 RichText。`can_send_record` 会在签名账号上
  声明支持语音发送。
  商城表情 `mface` 元素要求 `emoji_id`（十六进制 GUID）和 `key`，支持
  `emoji_package_id`、`summary`；发送时重建 Elem 6 的 marketFace（faceId、tabId、
  key、itemType=6、subType=3 及参考实现观测到的 44 字节 reserve）。
  视频发送使用 NTV2（群聊 `0x11EA_100`/Highway 1005/1006，私聊
  `0x11E9_100`/Highway 1001/1002），读取时长/宽高、生成封面并分块计算 SHA1，
  再发送带 `compatQmsgSceneType` 的现代视频元素；富媒体卡片把 JSON/XML 放入
  `LightApp`/`RichMsg` 并保留其压缩封装。
- 回复引用会先查引擎内存中的收到/已发消息缓存；UID 从入站消息、发送回显、
  好友列表和群成员列表中学习，并会在私聊发送、图片上传和数字 @ 目标缺少 UID
  时通过 Directory 主动解析，仍取不到则明确报错；从未出现过的陌生人 UIN
  仍需要可用的 UID 来源。
- 非消息类 MsgPush（群成员增减、管理员/禁言、撤回、戳一戳、表情反应、好友和
  入群申请等）会作为内部 `olpush.push` 事件转发给 Runtime 现有的 OLPush
  解码器，和注入实例共用事件映射，不再在签名连接上丢弃。普通消息元素内的灰条
  元素本身不在 SSO 线协议里；签名模式改为从 OLPush 补齐等价通知（群禁言/改名/
  头衔/撤回/精华、好友添加/撤回、私聊戳一戳等），并在签名桥接上关闭原生灰条通道
  以避免重复上报。
- `message.recall` 可撤回仍在签名引擎内存缓存中的近期消息：群聊发
  `SsoGroupRecallMsg`，私聊发 `SsoC2CRecallMsg`，私聊需要目标 UID 和缓存的
  client/message sequence、random、时间戳。更早、只存在于 QSICK 持久消息库里的
  消息暂缺锚点解析。
- 语音/视频元素的下载地址由共享 `media.url` 解析：群聊走 OIDB
  `0x126E_200`/`0x11EA_200`，私聊走 `0x126D_200`/`0x11E9_200`；私聊请求的
  `scene.c2c` 使用签名账号自己的 UID，和 SnowLuma/WeQ 及现有文件取址路径一致。
- 签名账号的 `media.download` 可按缓存消息与元素 ID 下载入站图片、语音、视频、
  群文件和私聊文件：图片按 MD5 重取 rkey，语音/视频使用 `media.url`，群/私聊
  文件使用对应 OIDB 文件地址；结果写到调用方指定的 `file_path` 或临时文件。
- 群管理写动作已补齐：`group.mute`（`0x1253_1`）、`group.kick`（`0x8A0_1`）、
  `group.whole_ban`（`0x89A_0`）、`group.name`（`0x89A_15`）、`group.remark`
  （`0xF16_1`）、`group.admin`（`0x1096_1`）、`group.card`（`0x8FC_3`）、
  `group.special_title`（`0x8FC_2`）和 `group.leave`（`0x1097_1`）。目标成员 UID
  先查消息/好友/群成员缓存，取不到时回补一次群成员列表；`0x89a_0`/`0x89a_15`
  走签名，`0x8fc_3` 仅非 Linux 平台签名，其余默认不签（`sign_mode=required/off`
  仍优先生效）。`group.leave` 只支持普通退群，不支持 `is_dismiss`。
- 好友/入群申请处理已补齐：`friend.approve`（`0xB5D_44`）与
  `friend.approve.doubt`（同意 `0xD72_0`、拒绝 `0xD69_0`）会先核对
  `friend.requests`/`friend.requests.doubt` 中的待处理行，同意时可同时设置好友备注
  （`0x912E_0`）；`friend.remark` 支持设置和清除备注（`0x912E_0`/`0x912F_0`）。
  `friend.delete`/`friend.delete.oidb` 通过 `0x126B_0` 删除好友并可选同时拉黑，
  `delete_friend` 动作的 `block` 参数会走 OIDB 路径并清空好友缓存。
  `group.request.operate` 从 `group.notices` 找到对应待处理行，保留原始
  `event_type`、过滤箱归属和 `operateTransInfo`，再通过 `0x10C8_1`/`0x10C8_2`
  同意或拒绝；该 OIDB 不支持“忽略”。好友处理类命令按参考实现不签名，入群申请
  操作走全平台签名。
- 戳一戳和表情回应已补齐：`poke.send` 走 OIDB `0xED3_1`，群聊填群号与目标成员，
  私聊填对方 UIN，并按参考包形状尝试 `ext`/`reserved` 变体；`message.emoji_like`
  通过 `0x9082_1`/`0x9082_2` 给群消息贴表情或撤回，Linux/Windows 按参考实现签名。
  调用方只给 `message_id` 时会从签名消息缓存补齐群号和消息序号；私聊表情回应不被
  QQ 该协议支持，会明确报错。

因此签名账号的 `#QS` 回复会走完整的普通发送动作（账号路由、内核出站限制、
消息缓存），而不是绕过 QSICK 的专用通道。

## 6. 当前边界

- QSICK-sign 目前只有 Linux 原生签名端点；Windows 平台需要签名隧道在线，否则
  返回 503。界面保留 Windows 选项以便后续接入。
- 纯协议已实现二维码/会话登录、在线注册与心跳、踢出检测、断网后的登录态保留与
  自动重连，以及用持久化 A1 经 `SsoKeyExchange` + `SsoNTLoginEasyLogin` 换取新
  A2/D2（启动、注册被拒、重连和心跳失效时都会尝试，瞬态/签名器失败保留原会话），
  文本/@/回复/表情/图片/语音/视频/文件/富媒体卡片/合并转发发送和
  文本/@/回复/表情/传统+NTV2 图片、语音、
  视频接收，
  近期消息撤回、非消息 MsgPush 的通知/申请事件、好友/入群申请处理与好友备注、
  戳一戳、群消息表情回应，
  群管理写动作（禁言/踢人/管理员/名片/头衔/群名/群备注/全员禁言/退群），
  以及只读的群列表、群信息、群成员/管理员/
  人数、@全体剩余次数、好友列表/分类、陌生人资料查询、通用 `oidb.call` 入口、
  图片下载 rkey（OIDB `0x9067_202`，供现有消息媒体解析器重铸图片地址）和
  Qzone/频道 Web 凭据（`qzone.credentials`）；依赖该凭据的 Cookie、Qzone 和频道
  只读查询已可走签名传输；群/好友历史已支持从服务器回补最新页和按序号的锚点页，
  并写入引擎的回复/去重缓存；入群/邀请/管理员变动等群通知可通过 `group.notices`
  查询，并保留审批所需的通知序号、UID、过滤桶和 `operateTransInfo`；好友在线/扩展状态可随好友列表从 OIDB
  读取；群推荐名片 JSON 也可通过 `group.share_ark` 获取；置顶好友和置顶群可通过
  OIDB `0x12b3_0` 查询（`peer.pins`）。好友关系 SNS 标志已返回，最近会话的原生
  快照信息、好友拉黑标志以及其它未覆盖的写动作仍需继续补齐；`get_recent_contact` 和
  `get_recent_contact_list` 在传输不支持时会从 QSICK 本地消息历史推导会话列表，
  不包含原生置顶、未读、备注字段（置顶列表由 `get_peer_pins` 单独查询）；好友待处理申请和过滤箱申请已可通过
  `friend.requests`/`friend.requests.doubt` 查询，群分享链接也已可用。未实现的动作
  会明确返回不支持，而不是悄悄转给 pipe/headless；群文件和私聊文件的下载地址也可
  通过对应 OIDB 查询获取，闪传文件集列表和主文件下载地址也已支持；合并转发的
  节点可通过 LongMsg 服务回补，其中 `msgType=9` 的 ForwardFakePrivate 节点按
  私聊形态解析；在线设备列表可从登录后的 PushParams 或
  `0x210`/`349` 推送缓存读取，未收到快照时会明确报告尚未观察到。
- 群文件上传已补齐：`upload_group_file` 先经 OIDB `0x6D6_0` 申请，使用 HttpConn 和
  Highway 71 流式上传文件字节，再经 OIDB `0x6D9_4` 发布成群聊文件消息；预检不签名、
  发布全平台签名、HttpConn 按非 Linux 平台策略。文件按 MD5/SHA1 校验并返回
  `file_id`。
  私聊文件上传也已补齐：`upload_private_file` 经 OIDB `0xE37_1700` 申请、HttpConn
  和 Highway 95 流式上传，再通过 `MessageSvc.PbSendMsg` 的 `trans0x211` 路由和
  `FileExtra`/`NotOnlineFile` 发送文件消息；哈希字段参考 Lagrange/WeQ 的文件上传扩展
  （含前 10MB MD5 与 TriSha1）。可选的 `0xE37_800` finalize / `FileExtra.field6`
  暂未实现。
- `service.methods` 在签名模式下只暴露一个合成的 `Signature` 服务，列出该传输真正
  分发的 op；不会把签名能力伪装成 QQNT 原生服务。查询 `Msg` 等原生服务名会明确
  报错。`friend.relations` 返回的 SNS 标志已从 OIDB `0xFD4_1` 读取；`isBlock`/
  `isBlocked` 暂无已发现的线协议来源，保持 `None`。
- 图片、语音和视频发送已通过 NTV2 上传（OIDB + Highway）支持；语音/视频入站解析、
  商城表情与传统 `customFace` 图片入站解析及 `media.url` 下载地址解析、
  C2C/群文件与卡片入站解析、`media.download`、群文件与私聊文件上传、合并转发
  和富媒体卡片发送已实现，私聊取址使用本号 UID。以上新增发送/下载路径完成离线
  编码与协议测试，尚未用真实账号逐项验证。
- QQ 系统表情入站覆盖旧版 `Elem.face` 与 `CommonElem` 33/37（保留超级表情
  result id）；出站覆盖经典 id 与 id >= 260 的 `CommonElem` 33。QQ 超级表情出站
  所需的 pack/sticker 元数据、`CommonElem` 37 发送以及 `TextElem` 内的
  `<faceType=...>` 标记仍未覆盖。
- 二维码请求、真实账号扫码登录、会话自动恢复、入站/出站消息、SSE 事件、消息
  缓存入库、签名账号的群语音 NTV2 取址（`media.url`/`get_record`），以及
  `group.notices`、`friend.requests`、`friend.requests.doubt` 的读取和
  `get_forward_msg` 的合并转发展开、签名账号的 `can_send_image`/`can_send_record`
  能力查询、群历史中的商城表情入站解析（Elem 6 转成带 emoji_id/摘要的 image 段）
  均已实机验证；
  自动测试仍使用合成 QQ 服务端，不会自行触发真实账号登录。
- 群管理写动作与 `friend.approve`/`friend.approve.doubt`/`friend.remark`/
  `friend.delete`/`friend.delete.oidb`/`group.request.operate`/`poke.send`/
  `message.emoji_like`/`upload_group_file`/`upload_private_file` 已在运行中的签名实例上通过
  `service.methods` 确认暴露；这些写请求（包括群文件和私聊文件上传）没有在真实账号上
  发送，服务端接受度需要在首次实际使用时验证。
