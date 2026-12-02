# 无头桥接能力与验证边界

> **状态：已弃用。** headless 实例不再推荐，主线是 pipe 会话（见 [instances.md](instances.md)）。
> 本文保留为能力边界与历史记录：它说明"裸 Node 加载 `wrapper.node`"这条路能做什么、
> 不能做什么；代码仍保留以兼容旧实例。

本页描述新增的 QQNT 桥接实现，不代表所有注册的 OneBot 动作都已实现。
启动日志中的 adapter_modules 仅表示 Python 适配模块存在。

## 客户端副本（`runtime/`）

无头实例需要 QQ 的 `wrapper.node` 才能加载，因此项目需要一份完整的 QQNT 客户端
副本。它放在**项目根**的 `runtime/`，所有实例共用同一份，且**不入库**（约 1.1 GB）。

首次运行时按下列顺序获取（`src/qsick/runtime_fetch.py`）：

1. **`runtime/` 已存在** → 直接使用，不下载、不覆盖用户手工放入的版本。
2. **自动下载锁定版本** → `http://49.235.134.245/qq_got/QQNT-9.9.33-52230`。
   下载到 `runtime.download.tar.gz`，用 HTTP Range 支持断点续传，校验 sha256
   后解包到 `runtime.staging/`，确认 `wrapper.node`、`package.json`、`major.node`
   齐全才整体换成 `runtime/`——半个包不会被当成可用客户端。
3. **回退到本机 QQ** → 从 `%QSICK_QQ_DIR%` 或已安装的 QQNT 复制一份。

相关开关：

| 环境变量 | 作用 |
| --- | --- |
| `QSICK_RUNTIME_DIR` | 指定 runtime 目录（默认项目根 `runtime/`） |
| `QSICK_RUNTIME_URL` | 指向镜像，默认上表那个地址 |
| `QSICK_SKIP_RUNTIME_DOWNLOAD=1` | 关闭自动下载，自己准备目录 |
| `QSICK_QQ_DIR` | 指定本机 QQNT 安装位置（下载失败时的回退来源） |

为什么锁定 9.9.33-52230：`wrapper.node` 的偏移与版本强相关，混用版本会出现
"能加载但登录失败"。锁一份完整客户端，是为了让 `clientVer`/`qua` 与磁盘上的
二进制始终一致。

### 布局：完整客户端，不是只有应用层

`runtime/` 保留客户端原始目录结构：

```
runtime/
  QQ.exe                          ← 启动器（无头模式不用，但保留）
  extension/
  versions/9.9.33-52230/
    QQNT.dll                      ← 客户端原生库原件（204 MB，保留不动）
    ffmpeg.dll                    ← Electron 组件（flue.dll 依赖它）
    icudtl.dat, libGLESv2.dll ... ← Chromium 运行时
    resources/app/                ← 真正加载的那一层
      wrapper.node  (115 MB)
      package.json  major.node
```

**`runtime/` 是纯客户端副本**，不往里写任何东西——它可能被当作模板硬链接给
`pipe` 实例，混进别的东西会污染那些实例。

**为什么不只抽 `resources/app`**：不丢原件（将来需要真客户端时直接可用）；
而且 app 层里的库可能依赖上层组件——`wmpfsdk/runtime/flue.dll` 导入
`ffmpeg.dll`，后者只在 `versions/<ver>/` 下，抽掉应用层就会缺。

### 垫片（`QQNT.dll`）放哪

垫片本身存在 `build/QQNT.dll`（随仓库分发，15 KB）。**每个实例启动时复制一份到
自己的目录**，并把实例目录加进 `PATH`：

```
headlessClient/C0/QQNT.dll    ← 启动时从 build/ 复制
headlessClient/C0/host.js  config.json  ...
```

为什么靠 `PATH` 而不是放在 `wrapper.node` 旁边：实测结论有点反直觉——

| 条件 | 结果 |
| --- | --- |
| 垫片在 `resources/app/` | 生效 |
| 垫片在实例目录，`PATH` 含实例目录 | **生效**（加载的就是垫片） |
| 垫片在实例目录，`PATH` 不含它 | 失败：`The specified module could not be found` |
| 哪里都没有垫片 | 失败，同上 |

也就是说 `.node` 按绝对路径加载时**不会**优先搜自己所在目录；真正决定的是
**当前工作目录与 `PATH`**。宿主会 `chdir` 到 app 层（那里没有垫片），所以必须把
实例目录塞进 `PATH` 才能让垫片盖过 `versions/<ver>/` 那个 204 MB 原库。

这个替换是安全的：实测 `wrapper.node` 从 `QQNT.dll` 只导入 **99 个符号**，垫片导出
102 个，**缺口为 0**；原库其余 3283 个导出是 QQ 主程序用的，无头模式不碰。

宿主通过 `config.json` 的 `appDir` 拿到 app 层路径，`runtime` 字段仍指向完整客户端根。
旧的"应用层平铺"布局（`runtime/wrapper.node`）同样支持——`app_dir()` 会先看根目录。

为什么用 IP 而不是域名下载：`sickcc.online` 前面挂了 Tencent EdgeOne，它会把
**每一个路径**（连 `/healthz` 和站点根都一样）替换成 ICP 备案提示页，所以那个
域名下取不到任何真实内容。改用源站 IP 直连，并在 nps 上按 `Host: 49.235.134.245`
+ `Location: /qq_got` 加了一条转发规则——只放行这个前缀，该 IP 上的其它路径仍然
匹配不到规则、照旧被丢弃。若将来域名备案完成，把 `DEFAULT_BASE_URL` 换回域名即可。

## 查看运行时能力

WebUI 鉴权保护的 `GET /api/headless/capabilities` 查询当前 C0 宿主的
`runtime.capabilities`，列出方法是否存在、附加条件及明确不支持原因。
未登录、缓存未建立、权限不足、版本变化都可能使某项不能执行。

宿主启动时会复制 `headless_codec.cjs`、`headless_actions.cjs`、
`headless_sender.cjs`、`headless_login.cjs` 到实例目录，并生成仅供本机桥接使用的随机 token。
升级后需要重启 QSICK/实例才能加载这些文件；不会自动修改已有 QQ 登录目录。

## 登录状态持久化

QQ 能否免扫码重启，取决于三件事，缺一不可（对照 NapCat `napcat-shell/data-path.ts`）：

1. **票据目录必须是 global 路径**。Windows 下是 `<QQ 数据根>/nt_qq/global`，
   不是数据根本身。QSICK 以前把 `commonPath` 和 `desktopGlobalPath` 都指向数据根，
   票据无处落地，于是每次重启都报「登录态已失效」。
2. **等网络层就绪再尝试**。`getMsfStatus()` 为 3 时登录服务尚未连上，
   此时调用快捷登录会得到误导性的失败。现在最多等 15 秒。
3. **先用 `getLoginList()` 确认票据存在**。本地登录列表里没有该账号时直接返回
   `NO_TICKET` 并提示只能扫码，不会拿一个注定失败的请求去打 QQ。

**二维码不会被快捷登录挡住**。以前 `onQRCodeGetPicture` 在快捷登录进行中直接丢弃 QQ 返回的
二维码，结果票据失效时面板永远是空的。现在只要会话尚未就绪就发布二维码；
`onLoginConnected` 未触发时启动 2.5 秒后兜底取码；二维码过期自动重新获取。

另外成功判定与 NapCat 一致：`result === "0"` **且** `loginErrorInfo.errMsg` 为空，
两者任一不满足都算失败。旧实例升级后首次启动会创建 global 目录，
但**必须重新扫码一次**才能把票据写进去，此后重启才可能免扫码。

## 手动登录上次账号

账户管理每个实例提供「登录上次账号」。没有历史记录时禁用；已就绪/正在初始化时不重复登录。
停止的实例会以禁止自动登录模式启动，再由鉴权的 `POST /api/accounts/{id}/quick-login`
调用相同实例的 `/quick-login`，不会调用 C0 代替其他实例。
手动尝试不要求上次 `ready` 标记仍为真，QQ 返回失效票据时展示原始原因，不自动弹出二维码。
并发尝试互斥；超时后的 Promise 返回不会再启动旧会话；扫码流程可使旧快捷登录失效。
只在消息服务和监听器就绪后标记成功并保存账号信息，身份缓存不是登录票据。

## 收消息：不再只保留文本

已按本地 QQNT 类型定义实现：

- 文本、@全体、@用户（有可验证的 UIN/UID 映射时）。
- 普通表情、骰子/猜拳实际结果、戳一戳、商城表情。
- 图片、语音、视频、文件的名称、大小、文件标识、原始字段与可用 URL。
- 回复及 native 消息引用信息。
- Ark JSON/XML、长消息/合并转发的资源引用。
- Markdown 和内联键盘数据。

缺失/未知元素保留为 `unknown`，不会把整条非文本消息丢弃。
不从消息内容自动读取本地文件或下载 URL；“解析媒体元数据”不等于已实现媒体上传、
下载凭证或消息面板内播放。位置/联系人结构无可靠字段时保留原始 unknown/JSON。
临时会话、频道等未确认的 peer 类型不伪装成普通私聊。

消息 ID 在 Node 与桥接 JSON 中使用十进制字符串，不再 `Number(msgId)`；
Python 保持大整数，SQLite 使用 uint64 到有符号主键的可逆映射，并在 JSON 中保留原 ID。
先前已经因浮点数而损坏的历史 ID 无法自动恢复。

## 媒体地址与下载

事件里的媒体段要能被下游真正取到，中间有三层：**壳内地址可能已失效**、**不同媒体的取址命令不同**、
**取址需要会话**。下面每条都有实机或真实字节的验证。

### 图片：事件里的 url 每次都重铸

QQ 元素自带的 `originImageUrl` 里嵌着一枚**收消息那一刻**的 rkey。实测该地址对下载方一律返回
**HTTP 400**（换 UA 无效），而它长得像个完整绝对地址，旧的"有 rkey 就算可用"判定会把它当活链、
跳过重建，导致图片整条不可用。

所以图片的 NTV2 地址（`appid` ∈ {1406, 1407} 且有 `fileid`）**一律重铸**：

```
https://gchat.qpic.cn/download?appid=<appid>&fileid=<fileid>&rkey=<现取>&spec=0
```

- `appid`/`fileid` 从原地址里读回来，不按当前会话猜：一张从私聊转发进群的图仍写着 `1406`。
- 用哪个 rkey 由 **appid** 决定（1407→群，1406→私聊），不由消息落在哪个会话决定。
- 取不到新 rkey 时**保留旧地址**而不是清空——它可能已 400，但比空 url 更接近可用。
- 与 NapCat 同构：它的 `FileApi.getImageUrl` 也是解析 appid/fileid 后重铸。

**`&spec=0` 不是可选项，这一条是实测出来的。** 同一枚 fileid、同一枚刚取的群 rkey：

| 地址 | 结果 |
|---|---|
| 不带 `spec` | **HTTP 400** |
| 带 `spec=0` | **HTTP 200**，1232856 字节、`image/png`，与元素 `file_size` 完全一致 |

少了它，所有重铸出来的图片地址都会 400，而症状看起来完全像"图片已过期"——我一开始就是这么
误判的。NapCat 拼的也是这个形状（`apis/file.ts:getImageUrlFromParsedUrl`）。

**`fileid` 的形态决定走哪条路，不是"能不能用"。** 实测矩阵（两枚现取 rkey × 有无 `spec=0`
全部试过）：

| `fileid` 形态 | `/download?…&rkey=…&spec=0` | `gchatpic_new/0/0-0-<MD5大写>/0` |
|---|---|---|
| `Eh…`（NTV2） | **200**，字节与元素 `file_size` 完全一致 | 不适用 |
| 32 位 md5 | **一律 400** | 命中时 200，未命中 404（CDN 侧已无此图） |

所以遇到 md5 形态的 `fileid` 不要拼 `/download`（那必然 400），直接走 md5 直链——它不需要
rkey。只在**没有 `file_id`** 或拿不到 rkey 时才用 md5 直链兜底（NapCat 同款，
`apis/file.ts:getImageUrlFromMd5`）。

**RKEY 是客户端会话级的，不分账号也不分私聊/群。** 两个已登录账号调 `get_rkey` 拿到的是
同一对（type 10 / type 20）值，两条也完全相同；所以图片地址的差别只来自 `appid` 与 `fileid`
形态，不要试图按会话去挑不同的 token。

**别拿旧图判断取址是否可用，也别把旧图的 400 当结论。** 缓存里几十小时前的图可能整条都失效
（存量地址、重铸地址、md5 直链一起挂），那只说明那张图过期。判断要用刚收到的图；同一张图在两
个账号的库里也可能一个存 NTV2 形态、一个存 md5 形态，表现不同是正常的。

### 商城表情（mface）：发成 image 段

纯元数据的 `mface` 段（`{emoji_id, emoji_package_id, key, summary}`）会被下游整段丢弃
（适配器的分派里没有 mface 分支，连兜底占位都没有）。NapCat 的做法也是把它变成一张图：

```
{"type": "image", "data": {
  "summary": "[委屈]", "file": "68-<emojiId>.gif",
  "url": "https://gxh.vip.qq.com/club/item/parcel/item/<前两位>/<emojiId>/raw300.gif",
  "key": ..., "emoji_id": ..., "emoji_package_id": ...}}
```

`raw300.gif` 是公开 CDN，**不需要 rkey**（实测 200 / `image/gif` / `GIF89a`）。身份靠 `summary`
保留（非空且不等于 `[图片]` 时下游判成表情而非图片）；`raw_message` 与 WebUI 预览渲染为
`[动画表情:委屈]`，内部元素类型仍是 `mface`。

### 语音：地址来自 NTV2 富媒体，必须命名会话

`media.url` → OIDB `0x126E_200`（群）/ `0x126D_200`（私聊）回 `{domain, urlPath, rKeyParam}`。
rkey 会过期，所以**每次调用都重新问**，不复用事件里那枚。

### 文件：群与私聊是两条命令

| | 命令 | 需要 | 实测 |
|---|---|---|---|
| 群文件 | OIDB `0x6D6_2`（`group.file.download`） | `group_id` + `file_id`（+ 可选 `file_name`） | 536 ms 返回直链，HTTP 200 / `application/zip` / 字节数与元素 `file_size` 一致 |
| 私聊文件 | OIDB `0xE37_1200`（`private.file.download_url`） | 见下 | 390–440 ms 返回，HTTP 200 / 1324800 字节 / JPEG，与 `file_size` 一致 |

私聊这条路有三个**各自独立**的坑，任一踩中都会表现成"永远超时"：

1. **子命令是 `1200`，不是 `800`**。`800` 只回 `invalid pkg`/`time out`，看起来像布局未知；
   `1200` 的请求/响应字段号在 NapCat 的 proto 里是写全的。
2. **必须走 `sendOidbRaw`（napi2native 钩子）**。直接 `sendSsoCmdReqByContend` 会被客户端弄坏
   Buffer 参数，服务端收到解析不了的包。
3. **`receiverUid` 填自己**，不是对方。填对方一律 `result=24 请求超时`；自己的 uid 才回 `state=ok`。
   NapCat 的 proto 字段叫 `receiverUid`、build 参数叫 `selfUid`、调用处却传 `peerUid`——按它的调用处
   写会重新掉进超时。

另外 `fileHash` 要的是元素的 **`file10MMd5`**（`fileMd5`/`md5HexStr` 实测为空），
`private.file.download_url` 的返回地址形如
`http://<server>:<port>/...&isthumb=0`（服务端指自己的 IP:port，scheme 是明文 http）。

### 闪传（文件集）：两步都是内核服务，不是 OIDB

`flash.list` 与 `flash.file_url` 共用第一步：

```
getFileList({seq:0, fileSetId, isUseCache:false, sceneType:1,
             reqInfos:[{count, paginationInfo:{}, parentId:'', reqIndexPath:'', reqDepth:1,
                        filterCondition:{fileCategory:0, filterType:0},
                        sortConditions:[{sortField:0, sortOrder:0}],
                        isNeedPhysicalInfoReady:false}]})
  -> { rsp: { result, errMsg, fileLists: [{ fileList: [...] }] } }
startFileTransferUrl(<file 对象>)  -> { url }
```

形状来自 NapCat 的 `apis/flash.ts`（`getFileListBySetId` / `getFileTransUrl`），其中
`sceneType = 1` 与 `count = 18` 在它那里是硬编码的，这里照抄并注明。

**关键**：`startFileTransferUrl` 只收一个参数，且必须是 `fileList` 里的**文件对象**。
实测传字符串会一直挂着不返回（`argc == 1` 的断言只在零参时触发），所以不能把 fileset id
直接递进去——必须先把文件列出来挑出那一条。`flash.file_url` 因此这样选目标：
只有一个文件时自动选中，多个时用 `file_name` 或 `file_index` 指定，都不给就明确报错并列出
候选名字（不猜）。

`flash.*` 按 `file_set_id` 寻址，既不是群也不是私聊，所以在载荷里被排除在 `group_id`
预检之外——否则会在到达自己的分支前就收到 `group_id must be a positive canonical decimal ID`。

### 标识符路径需要反查会话

`get_record` 只带 `file`/`file_id` 时，会先跨库反查这条媒体属于哪个会话
（请求账号自己的实例库 → 上下文库 → 全局缓存 → 主实例 → 其余实例），再拿 `scope` + `group_id`/
`user_id` 去要地址。只查 `ctx.store` 是不够的：那是"默认实例"的库，多账号运行时语音根本不在里面。

**缓存存的是内部元素，不是协议段。** 段是裁剪结果，`file_id`、`file_10m_md5`、`path` 这些字段
在段上不存在；缓存若按段回填，从缓存重建元素就再也凑不齐取址参数。

> **图片与文件的标识符路径已接上本地取址。** 它们以前和语音一样去调载荷的 `media.url`，
> 而那个 op 只实现语音，于是"只给 file/file_id"必然得到 `media.url handles voice only`——
> 尽管取址逻辑事件路径一直在用（图片重铸 rkey、文件走群 `0x6D6_2` / 私聊 `0xE37_1200`）。
> 现在这两类都走 `actions/media_resolve.py`：先跨库反查会话拿到**元素本身**（私聊取址要
> `file10MMd5`，光有 id 不够），再交给 `ctx.media` 取址。反查不到时明确要求传
> `chat_type` + `chat_id`，不猜。

### 预算

事件路径上取地址只用 **1.5 s**（对齐 NapCat 的 `getFileUrl(..., 1500)`）：这是一条消息的派发路径，
不能为一张文件的链接把后面所有消息堵住，取不到就少一个 `url` 字段。动作路径（`get_private_file_url`
等）有完整预算（12 s 级），要等就显式调动作。

## 动作分发

独立 native 适配操作（含对应 Python / OneBot 别名）：

| 操作 | 条件/确认方式 |
| --- | --- |
| login.info | 真实已就绪的登录身份 |
| group.list / group.info | 请求 ACK 成功且收到匹配的完整列表/群详情回调 |
| group.members / group.member | getAllMemberList 完整结果与 errCode 校验 |
| group.admins / group.member_count | 仅从完整且 UID/UIN 唯一的成员集合查询管理员/人数 |
| group.share_link / group.share_ark | QQ 返回有效链接/卡片且 ACK 成功；只查询，不发送 |
| friend.statuses / friend.relations | 完整好友缓存的原生状态码/关系标志；缺字段不猜测 |
| friend.list / friend.categories | 已初始化的好友分类缓存 + 完整资料映射 |
| friend.info / user.status | 查询返回身份匹配；状态必须存在，不编造“离线” |
| group.at_all_remain | QQ 的 @全体剩余次数字段 |
| group.shut_list | 请求 ACK + 对应群的禁言列表回调 |
| group.mute / group.whole_ban | 已验证 UID 映射；原生结果码必须为 0 |
| group.name / group.remark | 原生结果码必须为 0 |
| group.card / group.admin | 完整成员列表预读；只写一次；强制回读确认同一 UID 的名片/角色已变更 |
| group.kick | 目标已从完整成员列表消失才算成功；不在列表里就不发踢人。**判据只用成员列表**：本机 `kickMemberV2` 的 ack 没有整数 `result`，按状态判会把已经发出的踢人报成失败 |
| friend.like | 结果码为 0 且 succCounts 大于 0；为 0 时不谎报成功 |
| cache.clean | 必须显式给出缓存键；clearCacheDataByKeys 返回结果码为 0 |
| forward.get | getMultiMsg 结果码为 0 且返回非空消息列表；空转发报 NOT_FOUND |
| media.download | 只有 msgId + elementId 都匹配的完成事件、错误码为 0 且有本地路径才算成功 |
| recent.list | 最近会话快照结果码与 info.errCode 均为 0，按 QQ 原生排序返回 |
| message.reactions | 先用宿主缓存的原生消息引用定位，errCode 为 0 才返回列表与分页 |
| system.ocr | Windows OCR 返回 GeneralCallResult，结果码为 0 才返回识别文本 |
| group.leave | 只退群，不解散、不删除本地消息 |
| message.recall | 宿主本次会话缓存中存在该消息的精确 native peer/id |
| message.send | 完整转换后发送，ACK 和对应发送记录都确认才返回成功 |

## 发消息

可转换：纯文本（保留空格/换行）、@用户/@全体、旧式表情 0..221、JSON、带可验证
native 引用的回复、**图片**和**文件**。私聊必须解析出真实 `u_...` UID；无法解析就明确失败。

### 图片与文件上传

聊天输入框支持直接粘贴或拖入图片和文件，也支持发送本地路径。实现要点：

- QQ 没有单独的聊天媒体上传接口，图片/文件在 `sendMsg` 时由 QQ 自行上传；
  宿主只需构造正确的 `picElement` / `fileElement` 并把源文件放进 QQ 富媒体目录。
- 图片会解析真实宽高（PNG/JPEG/GIF/WebP 头），计算 md5，`picType` 对 GIF 用 2000、
  其余用 1000；文件元素带文件名、大小与 `folderId`。
- 也接受 `base64://` 载荷与 `file://` URI。
- 发送完成后清理暂存副本与临时上传文件。
- 媒体发送的超时比文本长 120 秒，因为上传发生在发送过程中。

发送使用 QQ 生成的 ID 作为 `peer.guildId` 关联标识，调用 `sendMsg('0', ...)`，
等待匹配的 `onMsgInfoListUpdate` 成功记录，返回记录中的真实消息 ID，而非关联 ID。
只有 ACK、超时、非零结果、未知字段都不是成功。超时表示送达未知，不自动重试。
混合消息含不支持元素时整条拒绝，绝不只发其中的文本。

聊天页对当前无头账号开放私聊文本发送；OneBot/聊天页均要求 UID 缓存可解析且收到 QQ 发送确认，否则明确失败。其他实例不会偷偷落到 C0 代发。

### 群文件与文件夹（实机已暴露两处回执缺口）

`group.file.list` 的根必须是 `'/'`：空 `folderId` 会返回 `retCode 0` 加空列表，看着成功其实什么也没列。

**新建的条目不会立刻出现在列表里。** 三次实测同一操作，"创建 → 列表可见"分别是 6.1 s、16.8 s、
30 s 以上，无规律。任何"写完之后回查列表确认"的设计都不能假设一个固定上限。

由此有两个还没解决的缺口，都表现为"副作用成功、回执缺失"：

| 动作 | 现象 |
| --- | --- |
| `group.folder.create` | 文件夹确实建出来了，但响应里 `folderId` / `resultWithGroupItem.folderId` / `groupItem[].folderInfo.folderId` 全空，拿不到 ID |
| `group.file.upload` | 可能在文件已经上传成功的情况下超时 |

当前做法是回查列表（创建前先快照目录，避免把同名旧文件夹认成新建的），查不到就明确失败、绝不编 ID；
但受上面的滞后所限仍不可靠。正确方向是查清创建响应里 ID 的真实字段名
（`kickMemberV2` 的 ack 形状就是这么查出来的）。细节见 [milky-live-test.md](milky-live-test.md)。

## 富媒体发送

`send_msg` / `send_private_msg` / `send_group_msg` 支持的消息段：

| 段 | 状态 | 说明 |
|---|---|---|
| text / at / face / reply | 支持 | — |
| image | 支持 | 内核在 `sendMsg` 时上传，`sub_type` 区分表情 |
| file | 支持 | 群文件走 RichMedia，私聊走原路径 |
| json / xml / multi_forward | 支持 | 原样透传 |
| record（语音） | 支持 | 输入是 silk 时零转码；其它格式需 ffmpeg 带 `ntsilk_s16le`（`QSICK_FFMPEG`），否则报 `MEDIA_UNSUPPORTED` |
| video | 支持 | ffprobe 读元数据、ffmpeg 抽封面（失败用 1×1 透明 PNG 兜底），封面放在 `Thumb` 兄弟目录 |
| dice / rps | 支持 | 超级表情（faceIndex 358/359） |
| location | 支持 | 有 `lat`/`lng` 时拼 `com.tencent.map` ark（实测与手机端同构）；`from_account`/`uint64_peer_account` 必须是真实账号，填 0 会定位到错误地点，`config.token` 可留空。无坐标时退回 `shareLocationElement`（仅 text） |
| contact | 支持 | 问内核要卡片：`getBuddyRecommendContactArkJson` / `getGroupRecommendContactArkJson` |
| music | 条件支持 | 卡片必须签名；不内置第三方签名服务，需设 `QSICK_MUSIC_SIGN_URL`，否则明确报不支持 |
| mface | 条件支持 | `elementType 11` + `marketFaceElement`，贴纸三元组、无需上传；`key` 必须由调用方提供（从收到的商城表情段里取），缺失时明确报 `INVALID_MFACE` |

**不支持的段（NapCat 同样不支持发送）**：`poke`（它有独立接口，我们也有 `send_poke`）、
`miniapp`、`onlinefile`、`flashtransfer` —— NapCat 的发送转换器对这些直接 `return undefined`；
`markdown` 需要签名，`node` 需用 `send_forward_msg` 构造。

## 仍明确不支持

- 群头衔设置：原生服务没有该方法，仅存在不解析回复的 OIDB 包路径，无法确认成功。
- 解散群、好友删除与备注：native 返回 void/unknown，或完成语义不明确。
- **单向好友**（NapCat 的 `get_unidirectional_friend_list`）：它走**自定义命令名**
  `MQUpdateSvc_com_qq_ti.web.OidbSvc.0xe17_0`，不是 `OidbSvc[TrpcTcp].0x…` 那种标准形态，
  现有 OIDB 通道按 command/sub_command 自己拼名字，拼不出这个服务前缀；请求体还是
  「proto 里套 JSON 字符串」的非常规形状。所以这个 op 在 `UNRESOLVED` 里如实拒绝——
  **不能返回空列表**，否则调用方会以为"没有单向好友"。
- 群签到：仅有不读回复的包路径，没有可确认的接口。
- 精华消息、忽略群通知、频道、空间等未核实完整 native/Web API 合约的动作。
- 匿名聊天：相关原生方法全部返回 unknown 且无调用先例。
- 模块未注册的其他动作：返回 `UNSUPPORTED`，不返回空对象/空列表冒充实现。
- 每个实例的事件进入它自己的消息处理器与数据库（`data/instances/<实例>/messages.db`），
  不再共用一条主通道；实例之间不会互相替换核心身份，`message_id` 相同也不会互相覆盖。

注意：`get_image`/`get_record` 只有拿到消息 ID 与元素 ID 才能**保证**下载到本地文件；
只给文件标识时会先跨库反查会话再取地址（见「媒体地址与下载」），取到就一并回本地路径与
`base64`，取不到则退回远程 URL 并说明原因。

**语音转码是支持的**（`out_format`）：输入可以是 SILK，也可以是 AMR 等 ffmpeg 认得的格式——
实测 QQ 有整段语音就是 `#!AMR`（URL 里写着 `format=amr`，内容也真是），只接受 SILK 会让它原样
漏过去、下游放不出来。解码链为 SILK→PCM（`silk-python`，FFmpeg 没有 SILK 解码器）或直接交 ffmpeg；
编码走 PyAV（wav/mp3/m4a/aac/ogg/opus/flac）或 imageio-ffmpeg（amr/wma/spx）。
目标格式与原生相同时原样返回，不过编码器。
输出强制单声道（`pcm_s16le` 不指定布局会升成双声道，语音大小凭空翻倍）。

清理缓存与重启是两回事：缓存清理有结果码确认，而 QQ 没有原生重启接口，`set_restart` 仍不可用。

## 安全与测试

`/action`、`/send`、`/refresh` 和状态/能力接口使用实例随机 bearer token。
核心事件入口要求 loopback + C0 标识 + 同一 token。管理操作不做破坏性自动重试。

当前适配层声明 47 个规范操作，其中 34 个有实现路径、13 个明确不支持，并提供 56 个别名。新增查询的 Python OneBot 路由也已注册，不仅是 Node 内部函数。是否可在当前 QQ 上执行仍以运行时能力与返回结果为准，不用注册数冒充可用数。

## OIDB 包通道（rkey）

之前判断「QSICK 没有包通道、拿不到 rkey」是**错的**。核实 NapCat 源码后确认：
发包并不需要 hook，QQ 的 `NodeIKernelMsgService` 上就有

```js
sendSsoCmdReqByContend(cmd, buffer) -> Promise<{ rspbuffer }>
```

它接受任意 SSO 命令名与二进制负载。QSICK 的宿主本来就能拿到 msg service，
所以只缺一个 protobuf 编解码器——现已实现 `headless_oidb.cjs`（自写编解码，
无第三方依赖）：

- `encodeOidb` / `decodeOidb`：OIDB 信封。字段映射按
  `OidbSvcTrpcTcpBase`：1=command、2=subCommand、**3=errorCode、4=body**、
  5=errorMsg、12=isReserved。（把 3 和 4 弄反会让每个响应体变成一个整数。）
- `encodeFetchRkey` / `decodeFetchRkeyResponse`：`0x9067_202` 取 rkey，
  返回 `{rkey, ttl, time, type}`，type 10=私聊、20=群。
- `sendOidb`：带超时、错误码校验。

对应动作 `system.rkey`，Python 侧 `rkey` 请求会映射到它，
媒体 URL 构建因此可以拿到真实 rkey。

## 被踢下线与自动重新登陆

QQ 通过 `onKickedOffLine(KickedOffLineInfo)` 明确告知会话为何终止，其中
`securityKickedType` 表示是否由腾讯安全策略强制下线。QSICK 现在区分三种情况：

| 状态 | 含义 |
|---|---|
| `kicked` | 账号被踢（可能来自其他设备登录，也可能安全策略） |
| `offline` | 登录连接断开 |
| `login_failed` | 登录流程本身失败 |

界面上会显示「被安全策略踢下线」或「已被踢下线」及 QQ 给出的原因，
而不是笼统的「登录异常」。手机 QQ 仍显示 Windows 在线、而 QSICK 显示未登录，
通常是会话已被服务端回收但本地尚未感知；此时点快捷登录会得到 `kicked` 或失败原因。

每个实例有「自动重新登陆」开关（默认关闭）。开启后，运行时会每 5 秒检查一次，
发现该实例处于 `kicked` 就结束它的子进程、重新启动并尝试登录上次账号。
关闭时只显示状态，不做任何自动操作。悬停开关旁的 `?` 可看到完整说明。

## 系统表情

表情图来自 QQ 客户端自己的资源目录，构建时复制到项目内的 `assets/qq-faces/`
（294 个 PNG，约 4.9 MB），随项目分发，不依赖运行机器的 QQ 安装。

- 找不到对应资源时，界面显示固定文案 `[QQ版本过低，无法显示对应表情]`，
  **不会用外观相似的 Unicode emoji 冒充**。
- QQ 的系统表情里混有 **APNG 动态表情**（`367`、`466`、`468`、`469`，
  69–72 帧、无限循环）。服务端检测 `acTL` 块并标记 `face_animated`，
  前端对这些图不做懒加载，避免停在第一帧。
- 商城表情（`mface`）的动态图**不需要 rkey**：地址可由 `emojiId` 唯一算出来
  （`https://gxh.vip.qq.com/club/item/parcel/item/<前两位>/<emojiId>/raw300.gif`），实测公开可下
  （200 / `image/gif` / `GIF89a`），与 NapCat 用的是同一条路径。接收侧把它发成 `image` 段
  （见「媒体地址与下载」），前端按 GIF 播放。

## 与 NapCat / SnowLuma 的对照

以两仓的动作注册表为准做名集对比（不是读文档）：

> **口径提示。** 下面几条的计数采集于 2026-11-15 的语义名集，分母与 2026-11-30 的端点表
> 不同：后者按 NapCat ∪ SnowLuma 去重是 **243 个端点，实测 226 支持 / 1 部分 / 16 不支持**。
> 两套数字不能互相加减——一套按"语义名"，一套按"端点"（含别名与点号内部名）。


- **OneBot v11 标准动作 36/36 全部注册**，按本仓实际实现路径区分可用性。
- **NapCat 206 个动作里，QSICK 覆盖 202 个**。真正缺口只有 `.ocr_image`（本轮已补，Windows OCR）；其余差异是测试脚手架、已废弃别名，以及 NavCat 自己注释掉的两个匿名动作。
- **SnowLuma 219 个动作全部覆盖**（差集里的 2 项是源码示例字符串误匹配，1 项是测试脚手架）。
- 反向看，QSICK 有约 45 个扩展动作在两仓中都没有对应实现，例如 `get_recent_contact_list`、`get_group_admin_list`、`oidb_call`。

NapCat 中有一批**返回硬编码或空实现却报成功**的动作，QSICK 没有照抄：
`_get_model_show`、`_set_model_show`、`check_url_safely`、`can_send_record`、
`get_guild_list`、`get_guild_service_profile`、`nc_get_packet_status`。
QSICK 对同类接口返回 `UNSUPPORTED`，不返回假数据。

新增的 Node codec/actions/sender/host 测试全用合成数据和假 native 服务；
Python 用临时 SQLite/内存库及本机假 HTTP 宿主。

当前隔离回归（2026-12-02 实测）：

| 套件 | 跑法 | 结果 |
|---|---|---|
| Python | `.venv/Scripts/python.exe -m pytest -q tests/ --ignore=tests/test_market_client.py --deselect tests/test_logic.py::test_onebot_listener_hot_restart -m 'not pipe_e2e'`（独立 `TEMP`/`--basetemp`） | **1953 passed / 15 deselected / 0 failed**（收集 1968；15 = 14 个 `pipe_e2e` + 1 个 hot_restart） |
| Node | `node --test tests/*.test.cjs` | **213 项 / 201 通过 / 0 失败 / 12 跳过** |

Node 侧注意：`node --test tests/`（目录）在 Node 24 下会被当成模块路径而报
`Cannot find module`，必须写 glob。那 12 个跳过项是**既有失败**，统一标成
`{ skip: '已知失败（…待单独排查后再摘掉 skip）' }`，作用是别让老噪声掩盖新回归；
新增失败不允许用 skip 掩盖。

没有对真实 QQ 发消息、禁言、退群、撤回或删除数据。离线测试通过证明了转换和协议处理，
不等于每个 QQ 版本均已实测。
