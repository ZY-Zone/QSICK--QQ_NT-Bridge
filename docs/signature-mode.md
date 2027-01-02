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
  - QQ 客户端下载/校验和 LinuxQQ 依赖安装。
  向导中的运行时步骤仍保留，会显示为“签名模式已跳过”。
- 快速接入配置的账号选择在两种启动模式下都走 QSICK 的统一账号接口
  `GET /account_list`，不再扫描 Pipe 目录，也不会在签名模式跳过。两个 manager 从
  `qsick.json` 读取 `webui.host/port/access_token`，用 `X-Access-Token` 请求该接口，
  只列出 `status == "online"` 的签名、pipe 与 headless 账号。

## 2. 签名实例

账户管理页新增与 pipe session 同级的 **签名协议** 版块。实例是单例，
配置保存在 QSICK data 目录的 `signature/instance.json`，登录会话保存在
`signature/session.json`（POSIX 0600，原子写入）。
已完成在线注册的账号 UIN 历史保存在 `signature/known_uins.json`，用于决定
上线注册时 `isFirstRegisterProxyOnline` 的值；该文件不包含票据或 qskey，删除
签名实例时一并清除。
开启 NTP 后，上线时测得的时间偏差会用于校准签名实例进程内协议时间戳；系统
时钟不会被修改。偏差及是否已校准显示在签名实例的 UI 观测数据中。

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
  - 签名策略：白名单签名（默认）/ 最大限度签名
  - SsoHeartbeat 签名（默认关闭）
  - SsoHeartbeat 周期（默认 360 秒）与服务端自适应开关（默认开启）
  - MSF 预握手、超时与端口候选、连接后首个 `Heartbeat.Alive`
  - UI / 客户端保真层：Beacon（默认开启，默认周期 600 秒）、RDT、NTP、表情预置等
- 申请 qskey 的链接：<https://qm.qq.com/q/ZeL9PtqDcs>，显示为
  “点我加群申请qskey”。

**签名策略。** 默认的“白名单签名”使用 Linux QQ 3.2.36-55723 实测的
179 条 type2 有效命令集合（内嵌于 `qsick.signature.sign_policy`，不依赖
逆向报告文件），白名单外的请求不签名。“最大限度签名”会覆盖旧的白名单，
对普通命令全部签名，但默认仍排除 `SsoHeartbeat` 和 `Heartbeat.Alive`。
`SsoHeartbeat` 是否签名由独立开关决定，默认关闭；开启后两种策略下都会签。
`Heartbeat.Alive` 始终不签。以上签名策略与 SsoHeartbeat 签名开关均位于
签名实例弹窗的“高级选项”中。

**SsoHeartbeat 周期。** 高级选项中的“SsoHeartbeat 周期”默认 360 秒，与实抓的
稳态间隔一致。“跟随服务端返回的间隔”默认开启：收到成功的 `SsoHeartbeat`
响应后，读取字段 3 并更新周期（不小于 15 秒）。关闭该开关后固定使用上方
填写的周期，不再采用服务端返回值。两个字段均保存在高级选项中。

**Beacon。** 选项位于“高级选项 → UI / 客户端保真层”，默认开启。它不再发送
空事件占位包，而是按实抓的 QQ Web-SDK 结构发送
`ev_bas_ntpc_heartbeat` 事件：包含真实顶层信封、12 个 `common` 字段、43 个
心跳字段、运行账号 UIN、由引擎 GUID 派生的设备 ID，以及递增的会话/事件 ID；
不包含 token、签名、qskey、密码或消息内容。默认 appkey 为
`0WEB04SGH543EALS`，默认上传周期为 600 秒（对齐实抓的
`ev_bas_ntpc_heartbeat` 事件周期）。旧配置中的 `0WEB0C0CG154MK0F` 占位值会
自动迁移；旧布局没有 `ssoheartbeat_interval` 且 Beacon 周期仍为默认 300 秒时，
会迁移为 600 秒。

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

### 二维码过期与刷新

二维码过期或等待扫码超时不再被视为终止性错误，也不会结束签名实例：

- 状态保持 `running = true`、`phase = "qr_expired"`，清空已过期的二维码并保留
  签名实例；界面显示“需刷新二维码 / 二维码已过期，请刷新”；
- 二维码窗口的“刷新”按钮会调用
  `POST /api/signature-instance/qr/refresh`，由引擎重新获取一张二维码，不重启
  整个实例；二维码尚未过期时也可手动刷新；
- 在二维码过期状态下，刷新请求会唤醒当前登录任务；如果直接关闭实例，仍按
  “关闭”流程停止引擎；
- 手机取消扫码（`cancelled`）或 QQ 明确拒绝二维码（`error` / `qr_invalid`）
  仍按终止状态处理。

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

- `Runtime.account_list()` 的统一账号表（`type = signature`）；
- `Runtime.online_accounts()`（`kind = signature`，是统一表的已登录切片）；
- `GET /account_list`（供两个 manager 的快速接入与外部脚本使用，走 WebUI 鉴权）；
- 网络配置页左侧账号栏（直接调用 `Runtime.account_list()`）；
- 网络配置的账号作用域、#QS 应答和状态接口。

统一账号表每行至少包含 `uin`、`type`、`status`，并带 `nickname`、`instance`、
`session`、`session_id`、`logged_in`、`online`、`running`、`kicked`、`reason`、`phase`、`primary`；
`account` / `kind` 保留为兼容别名。`status` 为 `online` / `offline` / `kicked`。
同一个 QQ 号被多个来源报告时去重为一行，在线优先，其次按
`signature > pipe > headless` 选择。

插件也能观察签名实例的 `signature_login` / `signature_push` meta event，并通过
`signature.manage` 权限控制实例；详见 [plugin-api.md](plugin-api.md)。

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
- `message.read` 按会话和消息序号标记已读：群聊发
  `SsoReadedReport` 的群号/序号字段，私聊使用目标 UID、时间戳和序号；Milky 的
  `mark_message_as_read` 与 OneBot 的 `mark_msg_as_read` 共用这条路径。
  `message.get` 从签名引擎消息缓存返回消息负载，`login.info` 返回当前登录身份，
  供 OneBot/Milky 的 `get_msg` 和登录信息动作在冷启动时读取。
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
- 群管理设置与输入状态扩展已补齐：`set_group_search` 与
  `set_group_add_option` 经 OIDB `0x89A_0`（搜索字段 35/36，加群选项字段
  16/30/31；`add_type=55` 按 5 下发，5/55 模式清空答案），沿用 `0x89A_0`
  的签名策略；`set_group_kick_members` 经 `0x8A0_1` 批量请求，逐个校验
  `results`；`set_group_robot_add_option` 经 `0xF00_3`（uin-form
  `reserved=1`，EXT 字段 29/30）；`input.status` 经 `0xCD4_1`，按好友
  `chatType=0` 发送 `eventType`。`0x8A0_1`/`0xF00_3`/`0xCD4_1` 默认不签，
  `sign_mode=required` 可强制签名。
- 群管理设置读取与成员权限写入已补齐：`get_group_admin_settings` 通过
  `0x88D_0` 群详情读取 ownerUid/addType/question/answer/privilegeFlag/
  groupFlagExt4/noFingerOpen/noCodeFingerOpen，并通过 `0xEF0_1`（uin-form
  `reserved=1`）读取机器人加群选项；`set_group_member_permissions` 先读当前
  `privilegeFlag`，再按单个权限掩码顺序发送 `0x89A_0`；邀请策略
  `set_group_member_invite_policy` 读取当前 flag 后写 appPrivilegeFlag(23)/
  appPrivilegeMask(24)/allowMemberInvite(29)，policy 支持四种字符串及对象
  包装；`set_group_new_member_history_visibility` 通过 `0x89A_0` 写
  groupFlagExt4(42)/mask(43)。这些 0x89A_0 写入走签名，群详情/机器人选项
  读取也走当前签名路径。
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
  调用方只给 `message_id` 时会从签名消息缓存补齐群号和消息序号；私聊 C2C 贴表情在
  QQ 客户端没有入口/展示，签名侧会明确报错，按用户决定跳过、不计入缺口。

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
  群管理写动作（禁言/踢人/管理员/名片/头衔/群名/群备注/全员禁言/退群、
  批量踢人/群搜索/加群选项/机器人加群选项）、群管理设置读取/成员权限、
  输入状态，
  以及只读的群列表、群信息、群成员/管理员/
  人数/禁言列表、@全体剩余次数、好友列表/分类、陌生人资料查询、通用 `oidb.call` 入口、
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
  通过对应 OIDB 查询获取，闪传文件集列表、主文件下载地址、删除与重命名也已支持；合并转发的
  节点可通过 LongMsg 服务回补，其中 `msgType=9` 的 ForwardFakePrivate 节点按
  私聊形态解析；在线设备列表可从登录后的 PushParams 或
  `0x210`/`349` 推送缓存读取，未收到快照时会明确报告尚未观察到。
- 闪传删除/重命名已补齐：`flash.delete` 经 OIDB `0x9407_1`，请求依次为
  filesetUuid、空字符串和 7，`reserved=0`；`flash.rename` 经
  `0x9427_0`（注意 subCommand=0，`reserved=1`），请求带 filesetUuid 与
  newName/displayName（相同）及 flag `{field1=0}`。QSICK 的
  `rename_flash_file` 适配器现接受文档参数 `new_name`，同时兼容旧
  `name`/`file_id` 形状。
- 群文件上传已补齐：`upload_group_file` 先经 OIDB `0x6D6_0` 申请，使用 HttpConn 和
  Highway 71 流式上传文件字节，再经 OIDB `0x6D9_4` 发布成群聊文件消息；预检不签名、
  发布全平台签名、HttpConn 按非 Linux 平台策略。文件按 MD5/SHA1 校验并返回
  `file_id`。
  私聊文件上传也已补齐：`upload_private_file` 经 OIDB `0xE37_1700` 申请、HttpConn
  和 Highway 95 流式上传，再通过 `MessageSvc.PbSendMsg` 的 `trans0x211` 路由和
  `FileExtra`/`NotOnlineFile` 发送文件消息；哈希字段参考 Lagrange/WeQ 的文件上传扩展
  （含前 10MB MD5 与 TriSha1）。可选的 `0xE37_800` finalize / `FileExtra.field6`
  暂未实现。
- 群文件动作继续补齐：`group.file.list`/`group.files.folder` 经 OIDB `0x6D8_1`
  （appId=7，携带 sort/start 与 field17=2/field18=0）按 `folder_id` 查询并返回
  独立的 `files`/`folders`；内部助手使用的
  `get_group_files` 保留历史行为，把目录条目以 `is_folder=true` 放进 `files`
  供上传/建文件夹查重。`group.folder.create` 经 OIDB `0x6D7_0`，响应仍无
  folder id 时由现有动作轮询群文件列表确认；`delete_group_file_folder`/
  `delete_group_folder` 经 `0x6D7_1`，`rename_group_file_folder` 经
  `0x6D7_2`（字段布局不含额外 appId）。`get_group_file_system_info` 使用
  `0x6D8_2` count（appId=7、busId=6）与 `0x6D8_3` space（appId=7），
  envelope reserved=0，返回 `file_count`、`limit_count`、`used_space`、
  `total_space`。
  群文件删除/重命名/移动（`delete_group_file`/`rename_group_file`/
  `move_group_file` 及其 `group.file.*.oidb` 别名）经 `0x6D6_3/4/5`，默认
  `busId=102`，删除按需携带 `parentFolderId`。`trans_group_file`/
  `group.file.trans` 经 `0x6D9_0`（appId=7、busId=102），返回
  `save_bus_id`/`save_file_path`。
  以上 OIDB 字段按参考协议实现，真实签名账号的接受度尚未验证。
- 群禁言列表已补齐：`group.shut_list` 复用签名协议的群成员列表，按
  `shut_up_timestamp` 尚未到期的成员过滤，并为每个成员附上与 headless 一致的
  `shut_up_time` 字段，支撑 OneBot `get_group_shut_list`。
- 好友点赞已补齐：`friend.like`（兼容 `send_like` op 别名）经 OIDB `0x7E5_104`，
  请求字段 `TargetUid=11`、`Source=12(71)`、`Count=13`，`times` 限制为 1–20。
  目标 UID 通过签名协议的好友/群成员缓存解析；未缓存的 UIN 会明确报错。
- 群精华设置/取消已补齐：`set_essence_msg`/`delete_essence_msg`
  （`group.essence.set`/`group.essence.remove`）经 OIDB `0xEAC_1/2`，请求字段为
  group/seq/random。参数缺失时从签名消息缓存按 `message_id` 或 group+seq
  回查 `seq`/`random`，仍缺则明确报错。群精华列表仍使用既有的 qun.qq.com
  web 动作路径。
- 群打卡已补齐：`set_group_sign`（QSICK 动作别名 `send_group_sign` 会归一到它）
  经 OIDB `0xEB7_1`，body 外层 field2 包装 `{uin, groupUin, "9.0.90"}`，
  `reserved=0`；成功返回 `{group_id, signed: true}`。
- 单向好友列表已补齐：`friend.unidirectional`（对应 OneBot
  `get_unidirectional_friend_list`）经自定义 SSO 命令
  `MQUpdateSvc_com_qq_ti.web.OidbSvc.0xe17_0`，请求 field2=0、field3=JSON；
  响应优先取 field4 JSON，也支持客户端截断 envelope 时扫描完整 JSON 对象；
  返回 `uin`/`uid`/`nick_name`/`age`/`source` 行。
- 消息表情回应查询已补齐（仅群消息）：`message.reactions` 经 OIDB
  `0x9083_1`，请求字段 group=2、seq=3、emoji_type=4、emoji_id=5、cookie=6、
  count=8；引擎从签名消息缓存补 group/seq，返回
  `users[{tiny_id, nickname, head_url}]`、`cookie`、`is_last_page`、
  `is_first_page`，支撑 `get_msg_emoji_likes`/`fetch_emoji_like`/`get_emoji_likes`。
  私聊消息的表情回应列表尚未覆盖。
- 用户状态已补齐：`nc_get_user_status` / `user.status` 经 OIDB `0xFE1_2`。
  优先从好友/群成员缓存解析目标 UID，以 UID-form（`reserved=0`，field1=UID）
  请求属性 key 27372；无可用 UID 时回退 UIN-form（`reserved=1`）。2026-12-27
  Linux 3.2.36 实机验证中 UIN-form 返回 OIDB 316，UID-form 成功，返回
  `{status, ext_status}`。
- 好友分享卡片已补齐：`friend.share_ark` 经 OIDB `0x12B6_0`，请求携带
  uin、phone_number 与 jump_url，返回 `ark_msg`，补齐 `share_peer` 的好友路径。
- 资料设置已补齐：`set_qq_profile` 经 OIDB `0x112A_2`，仅写入调用方提供的
  nickname（20002）、personal_note（102）、sex（20009）字段，不重写未提供字段；
  `set_self_longnick` 使用同一命令的 profile `{tag=102, value}` 形态。
  头像/群头像修改仍未覆盖。
- 资料点赞读取已补齐：`get_profile_like` 用 `0x7ED_13` 查自身、`0x7ED_12`
  查他人，目标 UID 来自自身 UID 或好友/群成员缓存；请求带 targetUid、basic、
  vote、favorite=0、userProfile、start/limit，返回与 SnowLuma 兼容的
  `favoriteInfo`/`voteInfo` 统计和 `userInfos` 明细。用户 UIN 尽力从自身、
  好友、群成员和陌生人缓存反查，缺失时保持 0；走当前签名路径。
- `service.methods` 在签名模式下只暴露一个合成的 `Signature` 服务，列出该传输真正
  分发的 op；不会把签名能力伪装成 QQNT 原生服务。查询 `Msg` 等原生服务名会明确
  报错。`friend.relations` 返回的 SNS 标志已从 OIDB `0xFD4_1` 读取；`isBlock`/
  `isBlocked` 暂无已发现的线协议来源，保持 `None`；缺失的 SNS key 按 false
  返回，与 headless/acidify 的布尔契约一致。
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
  `service.methods` 确认暴露；这些写请求当时没有在真实账号上发送，后续轮次已分别验证了
  `message.emoji_like` 的群聊 add/remove 与 `upload_group_file`，其余项的服务端接受度按
  各自轮次证据判断。
- 2026-12-27 QSICK 重启后的只读实机验证：签名实例在线，`service.methods`
  当时返回的 Signature 服务包含 114 个方法（后续动作补齐后现为 125 个），
  本次新增 op 均已暴露；
  `get_group_list`、`get_friend_list`、`get_profile_like`（自身/好友）、
  `get_group_admin_settings`、`get_group_file_system_info`、
  `get_group_root_files` 和 `get_stranger_info` 均成功。未发送任何写动作。
  `nc_get_user_status` 的 UIN-form 请求返回 OIDB 316，UID-form 经通用
  `oidb_call` 验证成功；`user.status` 已改为 UID 优先、无 UID 回退 UIN，
  第二次重启后 `nc_get_user_status` 对多个好友的只读实机调用均成功
  （retcode=0），确认该修复已加载。
- 动作能力对标 hook/pipe 的审计结果见
  [signature-hook-parity.md](signature-hook-parity.md)。随后实现的
  `forward_group_single_msg` 复用签名消息缓存与 `message.send`，按源消息内容
  发送到群/私聊并返回 `message_id`；`ocr_image` 新增 OIDB `0xE07_0` 服务端
  OCR，接受 http(s) URL 或签名缓存图片 file_id/md5，返回 SnowLuma 形状
  `{texts, language}`；`modify_custom_face` 新增 OIDB `0x902E_1` 收藏表情
  备注修改，按实际动作契约接收 `emoji_id/res_id/md5/desc` 并返回同样字段；
  `_upload_group_notice_image`/`_del_group_notice` 通过 qun.qq.com Web（复用
  `qzone.credentials` 的 qun cookie）补齐群公告图片上传与删除；`peer.pin`
  通过 OIDB `0x5D6_1`/`0x5D6_18` 设置群/好友置顶（默认不签名，
  `sign_mode=required` 走通用 OIDB 签名）；`fetch_custom_face` 走
  Faceroam.OpReq（无签名）返回 hook 形状的 `{count, faces}`。方法总数当时为
  121，运行中的签名实例已确认全部暴露。
- 2026-12-27 目标实测账号的签名动作级实机验证（round0-5）：`fetch_custom_face`
  返回 3 个 face；`ocr_image` 以 http(s) 测试图片 URL 成功识别 1 个文本块；
  `modify_custom_face` 经 0x902E 详情读回原备注、修改并读回、恢复并再次读回；
  `forward_group_single_msg` 将自聊测试消息转发到测试群，`get_msg` 确认目标群
  与内容后撤回；群公告完成图片上传/发布、列表确认含图、删除及列表复核；`peer.pin`
  用公开 `is_pinned` 参数完成好友/测试群 pin 与 unpin，并以 0x12B3 直读确认后
  恢复原状态。测试写入均已撤回、删除或还原，临时图片已清理。实测发现动作层
  `pinned` 别名默认 true 覆盖 `is_pinned=false`，已改为 null 并补 registry 级
  回归测试；签名传输的 peer.pin 仍按参考策略默认无签名。
  当时签名协议测试 297 项、定向 directory/capability 测试 96 项、动作/注册表/
  元数据回归 85 项通过；证据见同级 QSICK-sign 仓库的
  `logs/live-actions-round0-5-20261227.txt`
  （不记录账号、群号、聊天内容或 OCR 文本）。
- 2026-12-27 目标实测账号的 round6 `fetch_ptt_text` 实机验证：运行中的签名
  实例返回 122 个方法，公开 `fetch_ptt_text` 对已加载到会话缓存的好友入站语音返回
  非空文本与 `message_id`；实现中 0x210/61 转写结果 push 被内部消费、不作为
  OneBot 事件上报（该分支由离线测试覆盖）。未记录转写文本、消息内容、账号或消息 ID。pttTrans 按参考策略
  无签名，QSICK-sign 无需改动；该动作通过 `pttTrans.TransC2CPttReq` 请求并
  等待 0x210/61 结果，支持按字节分片重组。签名协议测试 307 项、定向
  directory/capability 测试 97 项、动作/注册表/元数据回归 85 项通过；证据见
  同级 QSICK-sign 仓库的 `logs/live-fetch-ptt-text-20261227.txt`。
- 签名传输现已补上 `message.read`、`message.get`、`login.info`、
  `group.file.list`/`group.files.folder`/`get_group_files`、
  `group.folder.create`/`delete`/`rename`、`get_group_file_system_info` 和
  群文件删除/重命名/移动 `0x6D6_3/4/5`、`group.shut_list`、好友点赞
  `friend.like`/`send_like`、群精华设置/取消 `set_essence_msg`/
  `delete_essence_msg`（`0xEAC_1/2`）、群打卡 `set_group_sign`（`0xEB7_1`）和
  单向好友列表 `friend.unidirectional`、群消息表情回应
  `message.reactions`（`0x9083_1`）、用户状态 `user.status`/
  `nc_get_user_status`（`0xFE1_2`）、好友分享卡片 `friend.share_ark`、
  群文件转存 `trans_group_file`（`0x6D9_0`）、资料设置
  `set_qq_profile`/`set_self_longnick`（`0x112A_2`）、群搜索
  `set_group_search`、加群选项 `set_group_add_option`、批量踢人
  `set_group_kick_members`、机器人加群选项 `set_group_robot_add_option`、
  输入状态 `input.status`、群管理设置读取 `get_group_admin_settings`、
  成员权限 `set_group_member_permissions`、成员邀请策略
  `set_group_member_invite_policy` 和新成员历史可见性
  `set_group_new_member_history_visibility`、资料点赞读取
  `get_profile_like`（`0x7ED_12/13`）和闪传删除/重命名
  `flash.delete`/`flash.rename`（`0x9407_1`/`0x9427_0`）；仍有在线文件、
  群头像修改、`clean_cache`、`service_call` 等动作 op 未覆盖。
- 2026-12-27 群文件上传事件：签名消息层会为群聊中的文件消息派生与 headless 等价的
  `notice.group_upload`，消息事件与通知共存，私聊/无文件名/历史加载都不派生。目标
  账号上通过公开 `upload_group_file` 上传临时文件，OneBot 事件流收到
  `message_sent(group)`（带 file 段）与 `notice.group_upload`，Milky 事件流收到
  `message_receive` 与 `group_file_upload`，字段均与上传结果匹配；测试文件已删除
  并由群文件列表复核，上传消息已撤回。该派生不新增签名命令，QSICK-sign 无需改动。
  签名协议测试 313 项、定向 directory/capability 测试 97 项、事件单测 6 项（含在
  313 项内）、动作/注册表/元数据回归 85 项通过；证据见同级 QSICK-sign 仓库的
  `logs/live-group-upload-event-20261227.txt`。事件对标与剩余限制见
  [signature-event-parity.md](signature-event-parity.md)。
- 2026-12-27 缺口复核：修正静态审计脚本漏识 `base.call`/`base.PayloadAction` 后，
  真实动作缺口由 7 项更正为 9 项（新增 `set_qq_avatar`、`set_group_portrait`）；
  `message.emoji_like`/`message.reactions` 仍只支持群聊；私聊 C2C 客户端无入口，
  跳过不计缺口。对 `set_group_portrait` 的 Highway HTTP + `GroupAvatarExtra` 做了
  多组实机测试（cmdId 3000/90、A2/Tgt、profile AppID 组合）：目标账号上部分动作
  返回成功，但 OIDB `0x88D_110` 的 `portraitSequence`/`portrait` 未变化；部分组合
  返回 highway error 67，且没有待审核 portrait。该 op 未暴露，签名实例方法数仍为
  122；过程见同级 QSICK-sign 仓库的 `logs/avatar-protocol-probe-20261227.txt`，
  缺口清单见 [signature-hook-parity.md](signature-hook-parity.md)。
- 2026-12-27 群荣誉 Web 迁移与群表情回应实测（round9）：腾讯把
  `qun.qq.com/interactive/honorlist` 改为 Vite SPA，旧 `window.__INITIAL_STATE__`
  不再返回。`get_group_honor_info` 现走 `/cgi-bin/qunapp/honor_talkative`、
  `/cgi-bin/qunapp/honor_continuous`（performer=2、legend=3、strong_newbie=5）与
  `/cgi-bin/qunapp/honor_emotion`（6），由 `qzone.credentials` 的 qun cookie 加 bkn
  访问；保持 `user_id/nickname/avatar/description` 字段，头像按页面规则拼接
  `avatar_size`，描述由 day_count 字段生成，并补齐 `strong_newbie` 类型。签名模式目标
  账号 4 个群均返回成功（只读）：talkative 52、performer 3、legend 4、emotion 0、
  strong_newbie 0；字段结构、头像可访问与描述均核对通过。测试群单独请求
  talkative/performer/legend/strong_newbie/emotion 均成功；目标账号暂无
  strong_newbie/emotion 数据，非空条目映射由单测覆盖。另在群聊新建临时消息实测
  `message.emoji_like`：emoji "1"/"128077" 的 add/remove 均成功，`fetch_emoji_like`
  读回 1 人，消息已撤回；未记录群号、消息 ID、URL 或成员信息。私聊 C2C 贴表情跳过。
  `test_qun_web` 12 项、动作合约/接线 45 项、签名协议套件 313 项通过；未新增签名命令，
  QSICK-sign 未改动，签名实例仍 122 方法。证据见同级 QSICK-sign 仓库的
  `logs/live-group-honor-20261227.txt`。
- 2026-12-27 私聊文件上传事件实测（round10）：通过公开 `upload_private_file` 向自身
  发送临时文本文件并订阅 OneBot v11/Milky 调试事件流；Milky 收到 `message_receive`
  （friend 场景）与 `friend_file_upload`（`is_self=true`，六字段齐全，file_id/file_name/
  file_size 与上传结果一致；`file_hash` 为空串沿用 TriSHA1 缺省规则），OneBot 收到
  `message_sent`（private/friend，带 file 段）。`delete_msg` 成功，20 条自身会话历史
  未检出测试文件，本机临时文件已删除。未新增签名命令，QSICK-sign 未改；
  `tests/test_milky_friend_file_upload.py` 与 `tests/test_signature_protocol_events.py`
  15 项通过。证据见同级 QSICK-sign 仓库的
  `logs/live-friend-file-upload-event-20261227.txt`。
- 2026-12-27 群头像旧 Web 路径复查（round10）：按 oicq/icqq 的
  `htdata3.qq.com/cgi-bin/httpconn?htcmd=0x6ff0072` 接口，以群主权限和目标账号全局
  skey（原始与 URL 编码两种）上传测试图，均返回 HTTP 200 空体；OIDB 0x88D_110 的
  `portraitSequence`/picture 结构未变且无 pending，重传原图亦无变化。该路径未形成
  能力，`set_group_portrait` 仍未暴露，签名实例仍 122 方法；过程见同级 QSICK-sign
  仓库的 `logs/group-avatar-web-probe-20261227.txt`。
- 2026-12-27 频道凭据只读检查：签名模式 `get_cookies(domain="pd.qq.com")` 可取出
  uin/p_uin/p_skey；`get_guild_list`/`get_guild_service_profile` 因 headless 侧为
  stub（不计基线）、签名侧返回 1502，无法枚举 guild_id，频道 action/watch 仍未
  实机验证。
- 2026-12-27 个人头像补齐与实机验证（round11）：签名侧新增 `set_qq_avatar`
  （Milky `set_avatar` 复用）。先用现有 `HttpConn.0x6ff_501` 取 Highway 会话，再以
  命令号 90、空 `extend`、文件全长 MD5 经 Highway HTTP 上传；不使用群头像的
  `GroupAvatarExtra`。Linux 上会话获取不签名，Highway POST 不是 SSO 包；没有新增
  签名命令，QSICK-sign 签名器未改，pure 对 `HttpConn.0x6ff_501` 的覆盖继续适用。QSICK
  WebUI 重启后签名实例 `service.methods` 从 122 增至 123。目标账号以备份原图加
  32×32 角落标记的临时图调用公开动作：空文件调用先在读取阶段报 image is empty；
  上传返回 ok/0，公共 640 头像的新 cache-busting 读回出现标记（与测试图差值 0.00），
  随后恢复动作返回 ok/0，两个公共入口与 5 秒后独立复核均回到原图（差值 0.00）。
  标记在读回后立即恢复，原图备份/测试图/脚本均已删除。新增协议测试 3 项；签名协议
  子套件 323 项、全部签名相关测试 344 项通过；动作缺口由 9 减为 8。详见
  [signature-hook-parity.md](signature-hook-parity.md)，证据见同级 QSICK-sign 仓库的
  `logs/live-self-avatar-20261227.txt`。
- 2026-12-27 Web 只读重审（round11）：`_get_group_notice` 返回 status=ok（测试群当前
  0 条）、`get_essence_msg_list` status=ok（10 条）、`get_qzone_profile`、
  `get_qzone_home_feeds`、`get_qzone_feeds` 均 status=ok；未输出内容，未做写操作。
  腾讯官方帮助仍将群头像编辑指向 PC 客户端群资料
  （[来源](https://kf.qq.com/faq/161223miqYva161223m2UJRr.html)），qun.qq.com 没有
  对应设置页；未发现可替代 `set_group_portrait` 的新 Web 路径。
- 2026-12-27 群头像 yogurt 当前实现复测（round12）：参照 acidify/yogurt 当前 0x501
  会话请求（uin/A2/新字段号）、profile appId、Highway cmdId 3000/`GroupAvatarExtra`、
  seq=1 临时补齐并实机验证 `set_group_portrait`；上传与恢复动作均 ok/0，但 OIDB
  0x88D_110 的 `portraitSequence`/单图在约 60 秒及延后复核中不变、无待审核字段，
  公开群头像亦为原图。按未验证不暴露约定撤回，签名实例仍 123 方法，动作缺口仍 8；
  临时备份/测试图/脚本已删除，全部签名测试 344 项通过。未改/重部署签名器，证据见
  同级 QSICK-sign 仓库 `logs/group-avatar-yogurt-probe-20261227.txt`。
- 2026-12-27 yogurt 纯协议审计（round13）：按用户选择，在剩余动作缺口阻塞的情况下
  完成 QSICK 纯协议与 acidify/yogurt 的只读静态审计，并用 Lagrange.Core、SnowLuma
  2.4.2、NapCatQQ 4.18.42 交叉核对。高优先级发现集中在 C2C 撤回/已读序列、回复
  SourceMsg reserve、私聊合并转发 peerUid、群发送者元数据/转发节点和语音
  ExtBizInfo；详情与修复建议见 [yogurt-protocol-audit.md](yogurt-protocol-audit.md)。
  本轮未修改协议源码、未改签名器、无新增在线调用；签名实例仍 123 方法，全部签名
  相关测试 344 项通过。
- 2026-12-27 审计修复（round14）：修复 C2C 撤回/已读序列字段、回复引用
  SourceMsgResvAttr/senderUin、私聊合并转发 peerUid；群发送者信息改从
  Elem.extraInfo 取昵称/名片/角色。回复 quoted elements 仍未内嵌，群发送者
  无 ExtraInfo 时尚未接成员缓存兜底，A5/A6 与传输层发现待处理。定向 48 项、
  全部签名相关测试 344 项通过；自聊发送/引用回复/已读/撤回和目标群只读历史
  元数据抽查通过，清理前后历史标记数 2→0；签名实例仍 123 方法，未改签名器。
  证据见同级 QSICK-sign 仓库 `logs/live-audit-message-fixes-20261227.txt`。
- 2026-12-27 审计修复（round15）：删除群合并转发节点里误写的
  CommonGroup.field2 senderName，保留群名片 field4；私聊 LongMsg 的
  type=9 与 Lagrange/acidify 的 166 为参考冲突，QSICK 按 NapCatQQ/
  SnowLuma 保留 9，fromUid/pkgNum 等差异未单方面修改。修复私聊/群语音
  ExtBizInfo 的 f11/f12/f13；定向 49 项、全部签名相关测试 344 项通过。
  自聊两次临时语音发送 ok/0，第二次撤回前 `get_msg` 查到 record，撤回
  ok/0；签名实例仍 online/123 方法，未改签名器。证据见同级 QSICK-sign
  仓库 `logs/live-audit-a5-a6-20261227.txt`。
- 2026-12-27 审计修复（round16）：回复 SourceMsg.field5 写入过滤后的缓存
  原始 Elem（剥离嵌套引用/群伴随@/空格/反应元数据），入站与出站消息都缓存
  raw elements；成员事实缓存新增 nickname/role，群事件 sender 缺失/名片回退
  时补全，OneBot/Milky 共用内部 sender。签名测试 345 项、EventMapper/Milky
  相关 105 项、定向 54 项通过。自聊发送/引用回复实机均 ok/0；测试消息最终
  用历史 message ID 清理，标记归零。实机发现发送回执 ID 与历史 message_id
  不同，按回执 ID 撤回返回 ok/0 但不生效，已登记为待处理的高优先级动作
  一致性问题；签名实例仍 online/123 方法，未改签名器。证据见同级
  QSICK-sign 仓库 `logs/live-audit-a2-a4-20261227.txt`。
- 2026-12-27 审计修复（round17）：自聊回显按发送预约回填本地发送记录的服务器
  sequence/random/time/native id，并处理回显先于发送响应的 pending 合并；
  发送回执 ID 不变。消息测试 45 项、签名相关测试 347 项通过；实机分别等待
  2 秒和发送后立即用回执 ID 撤回均成功，Q16–Q19 标记最终为 0。发送回执与
  历史 message_id 数值仍不同，完整 ID 命名空间统一与其它动作验证待后续；
  签名实例仍 online/123 方法，未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-send-id-20261227.txt`。
- 2026-12-27 传输修复（round18）：HttpConn.0x6ff_501 会话请求改为当前
  uin/A2/bid/f9/f10 布局；Highway baseHead/loginSigHead 的 appId 改为
  client.profile.appId，覆盖图片/语音/视频/缩略图/self-avatar 上传；
  base seq 仍待 B4。全部签名相关测试 348 项、富媒体+头像定向 11 项通过。
  自聊图片+文本发送 ok/0，get_msg 含 image，历史标记 1→0，Q16–Q20 残留为 0；
  签名实例仍 online/123 方法，未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-highway-20261227.txt`。
- 2026-12-27 传输修复（round19）：SSO reserved msg_type 改为 profile 驱动：
  Linux/Windows PC 默认不写 msg_type/nt_core_version，Android 映射32/100，
  且 `QqSsoClient.call` 可显式覆盖；密码学/客户端级测试 64 项、全部签名相关
  测试 351 项通过。实机重启后 online/123，等待 3 秒及动作后仍在线；群列表
  只读动作 ok/0，自聊发送/按发送回执 ID 撤回 ok/0，Q21 标记清零。未做新 QR
  登录，只验证现有会话恢复与请求；未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-msg-type-20261227.txt`。
- 2026-12-27 传输/服务修复（round20）：未匹配 push 增加 2048 项有界 sequence
  去重并在新连接清空；群文件 Ext field400 改为前 10,002,432 字节 head MD5，
  field200 保留全文 MD5。transport+file 定向 13 项、全部签名相关测试 354 项
  通过。实机 10,002,433 字节临时文件上传 ok/0、清单可见，删除并撤回本地捕获
  上传事件均 ok/0；服务端群历史与文件清单最终为 0，本地临时文件已删。本地
  消息缓存仍保留已撤回测试行（既有缓存行为）；B5 仅单测；未改签名器。证据
  见同级 QSICK-sign 仓库 `logs/live-audit-b5-groupfile-20261227.txt`。
- 2026-12-27 服务修复（round21）：`group.notices` 读取 nextStartSeq/isEnd
  并逐 doubt 桶翻页（count 上限、重复游标/isEnd 终止）；群文件列表按
  item.type 1/2 分发，type 缺失才回退存在性。目录定向 84 项、全部签名相关
  测试 357 项通过。实机重启后 online/123，只读 get_group_notices 与
  get_group_root_files 均 ok/0，服务在线；本轮无写操作、无需回收。多页与
  type=2 路径仅单测；未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-groupnotices-filetype-20261227.txt`。
- 2026-12-27 服务修复（round22）：群成员解析/列表保留带 UID 的 uin=0 行，
  去重键 (uin, uid)；好友 SNS 请求补 13580，isMsgDisturb 改为偏移 4 起任意
  0xff，缺失的 SNS 三标志返回 false（isBlock/isBlocked 仍 None）。新增
  缺失/非标准字节形状与 UID-only 成员测试；目录定向 90 项、全部签名相关
  测试 363 项通过。实机重启后 online/123；只读好友关系列表 ok/0，15 行
  SNS 标志均为 bool（无 None）；只读测试群成员列表 ok/0（4 行，UID-only
  0 行）；本轮无写操作、无需回收。UID-only 与非标准 SNS 形状仅单测；未改
  签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-sns-uidonly-20261227.txt`。
- 2026-12-27 传输修复（round23）：B3 Highway baseHead seq 改为首包1并随
  DataUp/QueryOffset 请求递增，群/私聊文件 baseHead 也使用 profile appId；
  B4 共享 Highway 状态机补齐响应 seq/ack、allowRetry/超窗/delayTime、
  isReset、range、SegHead.flag、cache、服务器轮换/指数退避、QueryOffset
  hole 重传与重置上限。新增 Highway 测试12项；媒体/文件定向28项、全部签名
  相关测试375项通过。实机 1.5MB 临时文件群上传 ok/0、published、清单可见，
  删除文件并撤回本地上传事件后服务端历史/清单 Q23=0；本地缓存仍保留已撤回
  测试行，临时文件已删，服务 online/123。保持顺序上传，未引入并发窗口；
  QueryOffset/hole 路径仅单测；未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-highway-b4-20261227.txt`。
- 2026-12-27 上下文修复（round24）：B7 将 `QqSsoClient.call` 默认加密类型
  改为 d2；Highway 无 type=1 服务列表改为抛错，不再回退 htdata3；custom-face
  osVersion 为空、qVersion 取 profile 版本并移除旧常量。B6 Linux 0x902e_1
  签名策略保留为参考分歧。新增默认 d2 回归；avatar/files/video 假 HttpConn
  补 type1 服务器；全部签名相关测试 376 项通过。实机只读 fetch_custom_face
  ok/0（2 个收藏表情），自聊图片发送 ok/0、按发送回执 ID 撤回 ok/0，服务端
  Q24 残留 0；本地缓存保留已撤回行（Q24=1），服务 online/123。默认 d2 与
  modify 字段仅单测；未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-b7-context-20261227.txt`。
- 2026-12-27 消息 ID 修复（round25）：历史中的自发消息按 chat +
  clientSequence/random/serverSequence 匹配本地发送记录并复用本地
  message_id，删除同消息的服务器 ID 旧行；发送回执/事件/会话内历史统一。
  新增历史映射测试；消息协议 46 项、全部签名相关测试 377 项通过。实机重启后
  online/123：自聊发送 ID == 历史 ID，用发送 ID 调 get_msg /
  mark_msg_as_read / delete_msg 均 ok/0；群消息用回执 sequence 查历史时 ID
  相等，get_msg/撤回 ok/0；Q25/Q27 服务端残留为 0。未传 message_seq 的群历史
  10 秒内未见 Q26（可能使用缓存 group.info latest_seq），记为后续项。本地缓存
  仍保留 Q25–Q27 已撤回行；未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-message-id-unify-20261227.txt`。
- 2026-12-27 群历史修复（round26）：history.group 无 message_seq 时强制
  刷新 group.info，并与本地 latest_group_seq 取 max；新增“缓存较旧、本地
  较新”回归。历史定向 5 项、全部签名相关测试 378 项通过。实机预热群缓存后
  发送 Q28，立即不带 message_seq 的群历史可见，发送 ID == 历史 ID，get_msg/
  撤回 ok/0，最终 Q28 群历史残留 0；本地缓存仍保留已撤回行（Q28=1），服务
  online/123。未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-group-history-anchor-20261227.txt`。
- 2026-12-27 A2 改进（round27）：自聊回显合并时若本地 raw_elements 为空则
  从回显填充，历史加载继续用完整行覆盖；特殊上传路径在回显/历史后可内嵌引用
  元素，之前仍走 Flag=0。回显测试新增断言；消息协议 46 项、全部签名相关测试
  378 项通过。服务重启 online/123；未注入私有文件特殊路径以免留下不可删除的
  服务器文件对象，故仅单测。同步修正 custom-face osVersion 文档。未改签名器。
  证据见同级 QSICK-sign 仓库 `logs/live-audit-a2-echo-20261227.txt`。
- 2026-12-27 转发修复（round28）：`forward_group_single_msg` 复制源消息时，
  顶层 forward 元素不再复用源会话 res_id，而是按源会话取节点、按目标会话重新
  上传并构造新 res_id 的转发预览。新增 fake fetch/upload 回归；forward 定向
  7 项、全部签名相关测试 379 项通过。为避免留下不可删除的 LongMsg 资源，
  未做实机注入；服务重启后 online/123。forward 节点内部再嵌套 forward、
  `forward.send` 的 nested forward 输入仍明确拒绝；源消息不在缓存仍需先拉取。
  未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-forward-nested-20261227.txt`。
- 2026-12-27 持久库 fallback（round29）：`forward_group_single_msg` 在签名账户
  下先查 QSICK 持久消息库；签名缓存未命中时把源元素与源会话类型作为内部字段
  交给签名引擎，缓存命中仍优先缓存，两边都无才保留缓存缺失报错。新增引擎
  fallback、签名/混合模式动作识别、headless 不变性 4 项回归；forward+action
  定向 11 项、全部签名相关测试 383 项通过。实机自聊源消息→重启清签名缓存→
  转发成功→目标内容确认→历史 2 条标记→删除后 0 条；最终 online/123。测试仅
  文本消息，服务器端已清空；本地 QSICK 库可能保留已撤回行。未改签名器。证据见
  同级 QSICK-sign 仓库 `logs/live-audit-forward-store-fallback-20261227.txt`。
- 2026-12-27 嵌套节点 piggyback（round30）：`forward.send`/`send_*_forward_msg`
  的节点 content 为 node 数组时，递归解析 innerForward（SnowLuma 3 层上限）；
  每层先上传并用 UUID piggyback action 把内层 msgBody 放入外层 LongMsgResult，
  外层节点以 LightApp JSON 预览内层 resId/uniseq；支持节点级
  source/summary/prompt/news。新增 nested wire 与深度限制回归；forward 定向
  10 项、全部签名相关测试 385 项通过。该路径产生不可删除的 LongMsg 资源，
  未做实机注入；服务重启后 online/123。节点 content 直接含 forward 元素仍拒绝。
  未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-forward-nested-input-20261227.txt`。
- 2026-12-27 源卡片树递归展开（round31）：`forward_group_single_msg` 的源消息
  顶层 forward 卡片按源会话取节点，节点内再含 forward 时递归展开到 SnowLuma 的
  3 层；单 forward 节点转 innerForward piggyback，混合内容中的 forward 按目标
  会话重传并换新预览。`forward.send` 输入节点的 direct forward 元素按给定
  resId 构建平面卡片，不自动重传。新增 4 项回归；forward 定向 14 项、全部签名
  相关测试 389 项通过。该路径产生不可删除的 LongMsg 资源，未做实机注入；服务
  重启后 online/123。未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-forward-card-tree-20261227.txt`。
- 2026-12-28 私聊转发入口（round32）：`forward_friend_single_msg` 加入签名
  FORWARD_OPS/capabilities（方法数 123→124），复用群入口的 `_copy_single` 与
  共享 `signature_source_params` 持久库 fallback。新增 friend 引擎/动作回归与
  capability 断言；定向 35 项、全部签名相关测试 391 项通过。实机重启后 124 方法；
  自聊源消息→friend 转发→目标内容确认→历史 2 条标记→删除后 0 条；final
  online/124。测试仅文本消息，服务器端已清空；本地 QSICK 库可能保留已撤回行。
  QSICK headless 映射仍无 friend 入口。未改签名器。证据见同级 QSICK-sign 仓库
  `logs/live-audit-forward-friend-20261228.txt`。
- 2026-12-28 收藏表情详情（round33）：新增 `fetch_custom_face_detail`，先读
  Faceroam 列表，再以 OIDB 0x902E_1 opType=2（reserved=1）批量补备注；count
  默认48、count=0 不发请求、缺失备注回空串、重复/缺失 emoji id 报错。公开动作
  按 SnowLuma 返回数组，引擎内部以 `{count,faces}` 满足 transport dict 契约后由
  动作解包。新增 5 项回归；定向 30 项、全部签名相关测试 396 项通过。目标账号
  只读实测：方法数 125，列表/详情均 ok，2 条详情字段齐全且 resId/MD5 与列表一致；
  未写入账号。QSICK headless 映射仍无该动作。未改签名器。证据见同级 QSICK-sign
  仓库 `logs/live-audit-face-detail-20261228.txt`。
