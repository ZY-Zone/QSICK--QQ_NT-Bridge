# 监听注册机制与"未实现事件"的真实通路

> 对象：QSICK 注入脚本（`kBridge`）、NapCat 4.18.42、`QQreverse-opus/reversed/reports`
> 目的：在"给未实现事件注册监听"之前，先弄清监听是怎么注册的、以及那几件事到底该不该从监听来。

## 零、结论

**想补的四类事件里，只有一类真的需要动监听。**

| 事件 | NapCat 的真实来源 | 我们能不能靠监听补 |
|---|---|---|
| 资料点赞 `notice/notify/profile_like` | **OLPush 系统消息 528/39** | 不需要监听；纯 Python 可解 |
| 在线文件接收/发送 | **OLPush 系统消息 166/133** | 不需要监听；但报文非 proto，需实抓 |
| 在线文件**消息本体** | msg listener `onRecvOnlineFileMsg` → 当普通消息处理 | 要监听，且它本身不产生新事件 |
| 输入状态 `notice/notify/input_status` | msg listener `onInputStatusPush` | **只能靠监听**（且我们现在没有生产方） |
| 踢下线原因 | msg listener `onKickedOffLine` | **只能靠监听** |

NapCat 里 `addKernelProfileLikeListener` **只有接口声明、全仓库没有任何调用**；点赞事件是由
`api/user.ts:parseLikeEvent()` 解析 OLPush 的 `SysMessage.body.msgContent` 得到的。这条对照
是本次分析里最省事的一条：**点赞不需要注册监听**。

---

## 一、QSICK 现在的机制

### 1.1 注入脚本是 C++ 常量，不是仓库里的 `.cjs`

`native/qsick-pipe/src/ipc_probe.cpp:270` 定义 `static const char* kBridge`，整段 JS 以字符串
字面量拼成；`headlessClient/Pipe/dll/<tmp_id>/injected-script.js` 只是**运行时落盘的一份副本**
（`ipc_probe.cpp:1398-1411`，注释写明是为了让单行脚本的语法错误能找到位置）。

推论：**改监听 = 改 C++ + 重编译 DLL**，不是"重建会话"就能生效的。我们前面改的
`headless_actions.cjs` 是"应用侧载荷"，与会话重建走的是不同的加载路径。

### 1.2 会话获取：三级回退 + 失败诊断

```
global.__qsickSession  →  __lb.sessionObj  →  __ws
```

拿不到就写 `listener.json`：`{stage:'not_ready', reason:'no_session_object'|'no_msg_service'|
'no_addKernelMsgListener', attempts, otelInit, initComplete, …}`，并走 `__scheduleMsgListener`
重试（首次 0 ms、之后 500 ms）。

### 1.3 只注册一个 Msg listener，只覆写 4 个回调

```js
var __listener = {
  onRecvMsg:            function(msgs){ … __emit(m,'message') },
  onAddSendMsg:         function(raw){ … __emit(raw,'sent') },
  onMsgInfoListUpdate:  function(msgs){ … __sender.observe(msgs) },
  onMsgRecall:          function(chatType, uid, msgSeq){ … }
};
var __id = __svc.addKernelMsgListener(__proxiedListener(__listener));
```

`__proxiedListener` 是一个 **Proxy：取不到的方法返回空函数**。因此内核调用我们没写的回调
（`onRecvOnlineFileMsg`、`onKickedOffLine`、`onInputStatusPush` 等 60 多个）时**静默无事**：
不抛错、不记日志、不产生事件。这既是"能安全注册"的原因，也是"事件悄悄丢了"的原因。

### 1.4 事件如何落到 Python

```
内核回调
  └─ __emit(raw, kind)
       ├─ msgBootTime 过滤（丢弃早于本次启动的消息，与 NapCat 的 bootTime 同义）
       ├─ codec.normalizeMessage(raw)
       ├─ pipe_notice_bridge.processMessage(raw, kind, codec, uin)
       │     ├─ 通知提取（headless_notices.cjs：灰条/文件/表情回应…）
       │     └─ mapped 消息
       └─ __append('events.jsonl', json)      // 写入 __qsickQueueDir
```

Python 侧：`headless.read_pipe_events`（按字节偏移增量读）→ `_poll_pipe_events`（归属到账号）→
`transport.push` → `runtime._consume` → `EventMapper`（message / notice / request）→
`_publish`（通知去重、缓存、按协议分流）。

---

## 二、NapCat 的做法（对照）

### 2.1 两份 listener，各自分工

| # | 位置 | 用途 | 覆写的回调 |
|---|---|---|---|
| 1 | `napcat-core/index.ts:253-271` | 框架内部：打日志、同步在线状态 | `onRecvMsg`、`onAddSendMsg`、`onRecvOnlineFileMsg`、`onKickedOffLine` |
| 2 | `napcat-onebot/index.ts:337` | OneBot 分发：转事件上报 | `onRecvMsg`、`onRecvOnlineFileMsg`、`onMsgRecall`、`onKickedOffLine`、`onInputStatusPush` |

（`QQreverse-opus/reversed/reports/17-NapCat消息接收实现分析.md` 第 83-119、345-356 行）

`NodeIKernelMsgListener` 有 **69 个回调**，NapCat 只用 5 个，其余靠 `proxiedListenerOf` 兜底
——但它的兜底是**记一条日志**，我们的 Proxy 是**静默**。排查"事件没来"时，这个差别很关键。

### 2.2 时机：不是 sleep，是一个原生回调

报告 18 的结论：`addKernelMsgListener` 注册太早会失败，NapCat 的判断依据是
`onOpentelemetryInit`：

```
napiloader.dll hook 住 QQ 的 onOpentelemetryInit 分发点
  └─ napi_call_function → JS 回调 → resolve Promise → 继续 initCore() → 注册监听
```

而且 **shell 模式（自己创建 session）根本不需要这个 hook**，只有 framework 模式（QQ 创建
session、DLL 注入）才需要。我们属于后者，却没有接 otel；现状是"重试 + `listener.json` 诊断"。
从实机看够用，但**没有"确实就绪"的正向信号**。

### 2.3 `onRecvOnlineFileMsg` 不产生新事件

`napcat-onebot/index.ts:337-362`：它只做"启动时间过滤 + 生成唯一 id"，然后 `emitMsg(m)`
——也就是**喂普通消息管线**。所以 NapCat 的"在线文件"能力主要体现在动作
（`send_online_file` / `receive_online_file` / `refuse_online_file`），而不是一个独立的接收事件。

---

## 三、那几件事的真正出处

### 3.1 资料点赞 = OLPush 528 / subType 39

NapCat `napcat-onebot/api/msg.ts:1436 parseSysMessage()` 里：

```ts
} else if (SysMessage.contentHead.type === 528
        && SysMessage.contentHead.subType === 39
        && SysMessage.body?.msgContent) {
  return await this.obContext.apis.UserApi.parseLikeEvent(SysMessage.body?.msgContent);
}
```

`parseLikeEvent`（`api/user.ts:15-31`）解 `ProfileLikeTip`，要求 `msgType===0 && subType===203`，
字段号：

```
ProfileLikeTip      { 1 msgType(int32), 2 subType(int32), 203 content }
ProfileLikeSubTip   { 14 msg }
LikeMsg             { 1 times(int32), 2 time(int32), 3 detail }
LikeDetail          { 1 txt(string), 3 uin(int64), 5 nickname(string) }
```

`times` 是从 `detail.txt` 里用正则抓的第一个数字。

**我们这边**：`src/qsick/olpush.py` 已经在解同一条通道（33/34/44/84/85/87/525/528/732），
`TYPE_EVENT_0X210 = 528` 已存在，但只处理 `SUB_FRIEND_REQUEST = 35` 与 `SUB_FRIEND_RECALL = 138`。
加一个 `39` 分支即可，**不需要改 DLL，也不需要监听**。

### 3.2 在线文件 = OLPush 166 / 133（报文不是 proto）

NapCat `api/msg.ts:1595-1638`：

```ts
} else if (type === 166 && c2CCmd === 133 && body?.msgContent) {
  const mainCmd = body.msgContent[15];   // 硬编码偏移
  const subCmd  = body.msgContent[17];
  if (mainCmd === 101) {            // 在线文件
    if (subCmd === 225) → OB11OnlineFileReceiveEvent (对方取消/转离线)
    if (subCmd === 230) → OB11OnlineFileSendEvent('refuse')  (对方拒绝接收)
  } else if (mainCmd === 136) {     // 在线文件夹
    if (subCmd === 225) → receive
    if (subCmd === 230) → send('refuse')
  }
}
```

NapCat 自己在注释里写"body 不是 proto，只能手动提取，**可能是错的**"。所以这条**能做，但要先实抓
帧核对偏移**，不该照抄。

### 3.3 输入状态：标着"支持"，其实没有生产方

我们的事件表把"输入状态事件"标为**是**（备注：默认关闭，需开启 `forward_noise`）。但：

* `kBridge` 没有覆写 `onInputStatusPush`；
* 全仓库搜 `noise.input_status`，只有**消费方**（`events.py:25` / `events.py:100`）与
  **测试替身**（`transport/mock.py`、`tests/test_runtime.py`）；
* 没有任何一处产生这个 cmd。

也就是说：打开 `forward_noise` 也不会来事件。这是"表面实现"的又一例，和之前 `fetch_ptt_text`
那类空壳同构，只是这次缺的是**事件源**而不是动作实现。

### 3.4 踢下线原因

NapCat 用 `onKickedOffLine(Info)` 同时做三件事：打日志、把 `selfInfo.online` 置 false、发内部事件。
我们没有任何监听，只能从 `get_status` 的会话状态推断"掉线了"，拿不到 `tipsTitle/tipsDesc`
这类原因文本。

---

## 四、如果确实要动监听（两种改法）

### B1：在 kBridge 里加回调（推荐，改动最小）

在 `__listener` 对象里补三个方法，并按既有 `__append` 通道发事件：

```js
onInputStatusPush: function(event) { … __append('events.jsonl', JSON.stringify({cmd:'noise.input_status', …})) },
onKickedOffLine:  function(info)  { … __append('events.jsonl', JSON.stringify({cmd:'notice.bot_offline', …})) },
onRecvOnlineFileMsg: function(msgs) { for (…) __emit(msgs[i],'online_file'); }
```

代价与风险：

* 必须**重编译 DLL**（`native/qsick-pipe/build/build_pipe_dll.bat`，MSVC 在
  `C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\…\vcvars64.bat`）；
* `kBridge` 是**单行拼接的字符串**，一个引号错就只剩 `NAPI_GENERIC_FAILURE`，没有行号；
* 加载新 DLL 需要重启 + 重建会话（注入发生在进程启动时）；
* `onInputStatusPush` 的回调签名未知，需先探一次（用 `__save` 把参数 dump 出来）。

### B2：暴露 `global.__qsickAppend`，让应用侧注册

一行改动（`global.__qsickAppend = __append;`），之后 `headless_actions.cjs` 可以通过
`getSession()` 自己 `addKernelProfileLikeListener` / `addKernelMsgListener` 并追加事件。

优点：监听逻辑放进可热更新的应用侧载荷；缺点：仍然要改一次 C++（虽然只有一行），并且
**应用侧注册的 listener 生命周期与会话绑定，需要在每次会话重建后重放**（会话对象变了，
旧 listener 无效）。

---

## 五、建议顺序

1. **资料点赞（纯 Python，零 DLL 改动）** —— ✅ **已实机验证**：`olpush.py` 的 528/39
   分支 + `ProfileLikeTip` 解码。实抓发现正文比 NapCat 字段表**多包一层**
   （`frame.body.field1` 才是 tip），已兼容两种形状；客户端实测收到
   `sub_type=profile_like, operator_id=3660169217, operator_nick=喵喵, times=5`。
2. **输入状态（B1 最小改动）** —— ✅ **已实机验证**：kBridge 覆写 `onInputStatusPush`，
   回调形状实测为 `{chatType, fromUin(uid), toUin(uid), interval, showTime, eventType,
   statusText, timestamp}`；载荷照发 `noise.input_status`，**号码由 Python 的 uid→uin 表解析**
   （载荷侧那张表按会话学、常常不够；解析不出就丢弃）。实测拿到 7 条原始行。
   默认 `forward_noise=false`，打开后才推给客户端。
   **被踢下线已一并实现且与 NapCat 对齐**：`onKickedOffLine` → `notice.bot_offline`，形状照它的
   `BotOfflineEvent` —— `tag` 是 tipsTitle、`message` 是 tipsDesc（那个类的构造参数就叫 tag/message），
   `user_id` 为本号；完整 `kickedType/securityKickedType/sameDevice` 另 dump 到 `probe-kick.json`。
   DLL 已重建。
3. **在线文件** —— 已接线一半：`onRecvOnlineFileMsg` 会 dump `probe-online-file.json`
   并把消息交给普通消息管线（与 NapCat 一致）；独立的"对方取消/拒绝"事件仍等 166/133 实抓核对。
4. **踢下线原因** —— ✅ **已实现**（与 2 同一批）：`onKickedOffLine` → `notice.bot_offline`，`tag=tipsTitle`、`message=tipsDesc`，与 NapCat 的 `BotOfflineEvent` 一致。

## 六、这次分析纠正的两条既有结论

* 事件表里"在线文件接收/发送：仅 NapCat 提供"—— NapCat 的在线文件**接收**并不产生独立事件，
  它只是把消息喂进普通管线；真正的事件是"对方取消/拒绝"这类**系统消息**。
* 事件表里"输入状态：是"—— 实际上没有生产方，打开 `forward_noise` 也不会来。
