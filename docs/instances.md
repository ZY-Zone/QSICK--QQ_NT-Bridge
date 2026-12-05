# 实例与会话

QSICK 的每个账号是一个**实例**；实例的每一次启动是一个**会话**（session）。

现在的主线是 **pipe 会话**：`headlessClient/Pipe/` 下只有一份客户端，多个会话是这份客户端
被重复启动——各自一个进程、一份 DLL 副本、一个端口，互不影响。早期的 `headless` 实例
（裸 Node 直接 `require` `wrapper.node`）**已弃用**：代码仍保留以兼容旧目录，但不再推荐，
后续可能移除。

## 1. 三个概念

| 概念 | 是什么 | 落在磁盘上 |
| --- | --- | --- |
| 实例 | 一个账号的目录与配置 | `headlessClient/<id>/`，`<id>` 为 `C0`、`C1`… 或 `Pipe` |
| 会话 | `Pipe/QQ.exe` 的一次启动 | `headlessClient/Pipe/dll/<tmp_id>/` |
| 端口 | 该会话的 DLL HTTP 端口，OneBot 事件从这进来 | `dll/<tmp_id>/qsick_pipe.json` |

会话 id 是 4 位小写字母数字（如 `k3m9`）。旧格式的 16 位二进制 id（如
`1110000010111011`）仍然被识别——那些目录里存着端口与配置，不列出来就等于
没法启动、关闭或删除。

显示名只用于界面。目录名稳定，所以改名不会让配置或数据库失联。

## 2. pipe 会话

### 目录

```
headlessClient/
  Pipe/                            ← 一份客户端副本，所有会话共用
    QQ.exe
    versions/9.9.33-52230/resources/app/
      package.json                 ← 原版，一字节未改
      wrapper.node / major.node /  ← 原版客户端文件
      application.asar / application.json
    owndata/                       ← 长期数据（见 §4）
      userdata/<账号|tmp_id>/      ← Electron 的 Cache / Cookies / Local Storage
      temp/                        ← headless host 的 TEMP / TMP
    dll/
      4zcu/                        ← 一个会话
        qsick_pipe.json            ← 端口、nowport、ws_token、queue 路径
        qsick_pipe.dll             ← 该会话自己的 DLL 副本
        tasks.jsonl / results.jsonl / events.jsonl
        login-boot.json / qrcode.txt   ← 该会话的登录引导与二维码
        loop-ticks.txt / dispatcher.json / js-errors.log
        ipc_probe.log / injected-script.js
      vspq/
```

一份客户端只铺一次。早先"每个会话复制一份客户端"每次要 1.3 GB，而"再启动一次 QQ.exe"
本来就不该复制客户端——那不叫多开，叫多装。现在只有 `dll/<tmp_id>/` 和端口是新增的。

`owndata` 只保留跨启动仍有意义的数据（QQ 业务数据、Electron userData）；登录引导、二维码、
任务队列、事件流、诊断日志这些"一次 launch 内有效"的东西都在 `dll/<tmp_id>/`，由
`taskDir`/`stateDir` 指向该会话自己的目录。

### 创建与生命周期

在 WebUI 的 **账户管理 → pipe session** 点「新增 session」：

```http
POST /api/sessions
```

不带 body。它**不创建实例**：它启动 `Pipe/QQ.exe` 的一次新进程，分配一个新的 4 位
id 与一个从 7540 起、到 9198 为止的空闲端口，把 DLL 复制到 `dll/<tmp_id>/`，然后注入。
没有 `Pipe/` 客户端时返回 `404`，提示先在账户管理里创建一个 pipe 实例。

会话的四个动作各自独立：

| 接口 | 作用 | 保留目录 | 保留 `port` |
| --- | --- | --- | --- |
| `POST /api/sessions` | 新建并启动一个会话 | — | — |
| `POST /api/sessions/{id}/start` | 重启已有会话（复用目录与端口） | ✅ | ✅ |
| `POST /api/sessions/{id}/close` | 结束进程（`nowport` 清零） | ✅ | ✅ |
| `POST /api/sessions/{id}/delete` | 删目录 | ❌ | ❌ |

`close` 先请求 DLL 优雅退出，再按 pid 清整棵进程树，并重试到 DLL 句柄释放；`delete`
在目录仍被占用时回 `409`，提示稍后再点一次。会话目录比进程活得久，所以 QSICK 重启后
会话列表还在。

### 端口：`port` 与 `nowport`

一个会话记两个端口：

- `port` —— 操作者想要的，下次启动用它；
- `nowport` —— 进程**实际绑定**的，没在跑时为 `0`。

两者只在"改了运行中会话的端口"时不同。探测必须用 `nowport`，否则健康检查会打到一个
没人监听的号上，把好好的会话报成已停止。

改端口写进 `dll/<id>/qsick_pipe.json`，**下次启动生效**：DLL 侧的
`QsickStartHttp(port)` 由 `InterlockedCompareExchange` 守着，一个进程只建一次监听，
没有停止或重绑。所以运行中的会话保持旧端口，接口返回 `needs_restart`，界面据此标注，
而不是让人自己发现。

### 存活判定

列表不读任何状态文件，而是问每个会话自己的 DLL：`GET /health`。

- 回 `status: "ok"` → 运行中；
- 连接被拒 → 未启动；
- 超时或其它错误 → 未启动。

状态文件记的是"写的时候是什么"，被杀的会话会保留最后一次心跳——那正是死会话一直
显示成"运行中"的原因。探测并发执行：串行时一个连不上的会话会把整个列表拖慢一个超时。
轮询节奏是每 3 秒一次，连续两次没应答后改每 1 秒再试两次，仍无应答就判死并停止探测，
直到操作者重新启动。

会话行上还会带 `logged_in`、`stage`、`ready`、`phase`、`account`、`port_changed`，
分别说明登录态、启动阶段与"改了端口但还没重启"。

## 3. 启动链路

```
start_session()
└─ CREATE_SUSPENDED 启动 QQ.exe --user-data-dir=<owndata>/userdata/<uin|tmp_id>
   ├─ 注入 payload（CreateRemoteThread → LoadLibraryW）
   ├─ 绑定 Job Object（子进程随实例一起回收）
   ├─ 恢复线程，客户端开始初始化
   ├─ 隐藏窗口（IAT hook + 扫窗线程）
   └─ 等 DLL 的 /health 与 LOGIN
```

### 为什么是挂起启动

更早的实现是"正常启动 → 冻结全部线程 → 注入 → 恢复"。差在时机：冻结落地时 QQ 已经
走完 napi 注册，DLL 的导入补丁赶不上它要观察的那一波初始化。症状很隐蔽——客户端看起来
正常、HTTP 也能通，但注入脚本始终拿不到 JS 环境，所有动作超时。实测：冻结路径下
`usable env on JS thread` 从不出现，`CREATE_SUSPENDED` 下每次都出现。

旧笔记里"挂起启动约 12 秒崩溃（`0x80000003`）"是误判：真正原因是实例目录的 ACL 异常。
ACL 修复后这条路径稳定复现。

### Job Object 必须在恢复之前绑

`before_resume` 是唯一"还没有子进程"的窗口。QQ 在毫秒内就派生渲染进程，子进程在创建时
继承 job；晚一步绑，它们就在 job 外面——关掉 QSICK 只杀主进程，正是 job 要防的症状。

### `--no-sandbox` 默认不加

它曾经是硬编码的"必需参数"，理由是"不加就 `0x80000003` 退出"。观察是真的，因果反了：
真正的问题是目录 ACL，`--no-sandbox` 只是绕过了启动失败。而绕过之后 Chromium 沙箱被关，
QQ 反而判定"个人文件夹未授权"，用弹窗顶替崩溃，更难排查。确实需要时用
`QSICK_PIPE_NO_SANDBOX=1` 临时打开。

### 注入不碰客户端文件

`application.asar`、`wrapper.node`、`major.node`、`package.json` 这四个受校验文件
一字节不动，校验必定通过；注入完全在内存里进行。为什么不能照抄 NapCat 改写 `main`，
见 §7。

## 4. 数据目录：按 QQ 自己的方式取，不硬隔离

这是本文件里最容易踩错的一节，因为早期实现与现在的结论相反。

| 位置 | 现状 |
| --- | --- |
| Electron userData（Cache / Cookies / Local Storage / Crashpad） | `--user-data-dir` 指到 `owndata/userdata/<account_key>`；`account_key` 取实例的 `qq`，没有时退回该会话的 `tmp_id`。多个会话是同一份客户端重复启动，共用一份 QQ 业务数据，但进程级缓存必须分开，否则两个进程同时写会互相破坏 |
| QQ 业务数据根（`Documents\Tencent Files` 一类） | 读 `<公共文档>\Tencent\QQ\UserDataInfo.ini` 的 `[UserDataSet] UserDataSavePath`，即 QQ 自己配置的路径；`QSICK_QQ_DATA_ROOT` 可覆盖 |
| `TEMP` / `TMP` | headless host 指到 `owndata/temp`；pipe 子进程通过 `CREATE_SUSPENDED` 启动，不能单独传环境块，继承真实值 |
| `APPDATA` / `LOCALAPPDATA` / `USERPROFILE` | **保持真实值**，不改写 |
| 登录引导 / 二维码 / 队列 / 诊断 | `dll/<tmp_id>/`，按 session 隔离，不进入 `owndata` |

早先的做法是把 `APPDATA`/`LOCALAPPDATA`/`TEMP` 全指向 owndata，并让 DLL 钩
`SHGetKnownFolderPath` 重定向"文档"目录。两个手段都没达到目的：

- 钩子报告生效（`g_qsickDataDirHooked == 1`），但 QQ 仍往真实用户目录写；
- 实例启动后稳定弹"个人文件夹保存位置无效"，指名 `{QQ 文件目录}\Tencent Files`。

原因是 QQ 的业务数据根不是从文档目录推出来的，而是读公共文档下那份 INI；文档目录只是
配置缺失时的兜底。重定向文档改的是永不执行的分支，而真正的配置仍指向共享目录——QQ 请求
它、钩子让它看起来不存在，于是 QQ 拒绝继续。所以现在**按 QQ 自己的方式取数据根**，
并在实例创建时给该目录授权（`_grant_instance_data_access`）。QQ 客户端本身支持多开，
共用同一个配置好的数据根是它设计内的用法。

## 5. headless（已弃用）

headless 不启动 `QQ.exe`，而是用裸 Node 进程直接 `require` `wrapper.node`，由自造的
`QQNT.dll` 垫片补上它需要的一百多个 napi / uv / V8 符号（见 `architecture.md`）。

| | headless | pipe |
| --- | --- | --- |
| 怎么跑 | 裸 Node 加载 `headlessClient/Pipe/.../wrapper.node` | 原版 `QQ.exe` + 注入 |
| 界面 | 无（扫码在 WebUI） | 有窗口，启动后被隐藏 |
| 磁盘 | 复用 `Pipe/` 里的客户端 | `Pipe/` 一份客户端，会话不复制 |
| native 能力 | 只有 `wrapper.node` 暴露的那些 | 完整 |
| 状态 | **弃用**，仅为兼容旧实例保留 | 主线 |

WebUI 已移除 headless 实例的创建与逐实例维护入口（新建实例按钮、实例表、`/api/accounts` 及其子端点）；`/accounts` 页面现在只管理 pipe session。`HeadlessManager` 仍保留底层兼容能力，供旧实例与脚本直接调用。

旧对话框里的两个坑，仍然值得记着：

- **下拉用系统控件。** `<dialog showModal()>` 会被浏览器提升到 **top layer**，层级高于任何
  `z-index`；项目自制的 `.dd-menu` 挂在 `body` 上，怎么调都压不过它，看起来就是"下拉菜单被
  小窗口盖住"。所以对话框里的 `<select>` 标了 `data-native-select`，`app.js` 的事件委托
  跳过它，交给系统弹出层。
- **外框要显式去掉。** 浏览器给 `<dialog>` 的默认外框是 2px 纯黑，不写 `outline: none`
  就会显示成一圈黑边。

创建 pipe 实例时会生成 `launch.bat`，手工排查时可以双击启动该实例的 QQ；正常流程是从
WebUI 点「启动」，由 `start()` 拉起同样的命令。

## 6. 模板：硬链接，不是复制

第一次创建 pipe 实例时，要有一份完整客户端才能启动：`QQ.exe`、
`versions/<版本>/resources/app/wrapper.node` 与全部依赖 DLL。所以先从一份官方客户端
生成模板（`instanceTemplates/pipe-9.9.33-52230/`），之后铺实例时逐个文件 `os.link`：

```
模板 QQ.exe inode == 实例 QQ.exe inode    → 磁盘只存一份数据
```

一份客户端约 1868 个文件、1.1 GB。真复制 5 份就是 5.5 GB，而其中 99% 是一模一样的
只读 DLL 与资源。实测生成模板 0.4 秒（`linked=1868 copied=0`），建一个实例 0.5 秒 /
1871 个文件，磁盘几乎不增。跨卷或不支持硬链接时自动退回复制：宁可占空间，也不能建不出来。

模板来源按顺序查找：

| 顺序 | 位置 |
| --- | --- |
| 1 | `%QSICK_QQ_SOURCE%` |
| 2 | `{项目根}\QQNT-<版本>` |
| 3 | `%ProgramFiles%\Tencent\QQNT` |
| 4 | `%ProgramFiles(x86)%\Tencent\QQNT` |

找不到就是明确报错（不会静默建出一个起不来的实例）。模板不随仓库分发（1.1 GB），
已在 `.gitignore` 里。

铺模板时还要对齐版本：把 `resources/app/package.json` 的 `version` 改成与 `versions/`
目录名一致。启动器靠这个字段判断该运行哪个版本；不一致会以为需要更新，第一次启动就卡在
下载上。

## 7. 为什么 pipe **不**改 `main`（实测结论）

NapCat 的思路是把 `resources/app/package.json` 的 `main` 换成自己的 JS 入口，让 QQ
启动后直接执行它。QSICK 走过一次，在本版本客户端上必然失败，而且失败得很彻底：

| 对 `package.json` 的动作 | `[preload]` 成功次数 | 结果 |
| --- | --- | --- |
| 不动 | 2 | 正常启动 |
| 加一个无害的键 | 0 | 弹「退出」框 |
| **只改缩进** | 0 | 弹「退出」框 |

`[preload] succeeded` 是客户端自己打的日志，`major.node` 与 `wrapper.node` 各一条；
0 条就意味着引擎根本没起来。**只改缩进也失败**是关键：QQ 对 `package.json` 做的是
**内容哈希**校验，不是解析后比对字段。改一个字节就等于改文件，没有"小心地改"的余地。

校验清单是四个文件，签名存在 `resources/app/application.json` 里（每个 344 字符，
RSA-3072），校验实现位于 `major.node`：

```
application.asar   wrapper.node   major.node   package.json
```

### NapCat 为什么不会被检出

它**不动磁盘上的文件**。改好的 `package.json` 放在 NapCat 自己的目录（`qqnt.json`），
再由 `NapCatWinBootHook.dll` 在进程内拦截文件读取（`CreateFileW` /
`GetFileInformationByHandleEx` / `GetFileInformationByName`），把路径重定向到那份副本。
磁盘上的文件签名依旧有效。

```text
NapCatWinBootMain.exe
  CreateProcessW(QQ.exe, CREATE_SUSPENDED)   → 注入 NapCatWinBootHook.dll
  CreateRemoteThread(LoadLibraryW) → ResumeThread
    DllMain 读 NAPCAT_PATCH_PACKAGE / NAPCAT_LOAD_PATH
    Patch QQ.exe IAT: GetProcAddress
      → 拿到 QQNT.dll 句柄后 Patch 它的 IAT:
        CreateFileW / GetFileInformationByName / GetFileInformationByHandleEx
          resources\app\package.json → qqnt.json
          loadNapCat.js             → NapCat 自己的 loader
```

一个易踩的细节：`NapCatWinBootMain.exe` 是按**自己所在目录**拼 `"<dir>\QQ.exe"` 与
`"<dir>\NapCatWinBootHook.dll"` 的，不读命令行里的路径。所以这套 kit 必须放进客户端
目录才能跑。

### 为什么 QSICK 不照搬这套 hook

试过了，在本版本客户端上**注入 hook 反而会失败**。对照实验（同一份客户端副本，唯一差别
是走不走 NapCat 启动器）：

| 场景 | `[preload]` 成功次数 | 结果 |
| --- | --- | --- |
| A 直接启动 `QQ.exe`，无 kit | 2 | 正常启动 |
| B 经 `NapCatWinBootMain.exe` 注入 hook | 0 | 弹「退出」框（文件已损坏） |

那份 hook 是为 9.9.22 / 9.9.37 写的，与本版本客户端不匹配。要自己走这条路，代价是写一个
hook 上述文件 API 的 DLL，并逐版本跟进客户端校验——一块独立的 native 工作，目前没有做。

### 老实例

早前版本的 `start()` 会往实例里装一个 `qsick_pipe_loader.js` 并改 `main`，那种实例现在
启动会弹「文件已损坏」。`start()` 每次启动前都会调用 `remove_loader()` 还原：`main`
换回原版、删掉我们加的文件。幂等——没装过的实例不被触碰。

## 8. 三条路线的区别

| | NapCat | SnowLuma | QSICK headless | QSICK pipe |
| --- | --- | --- | --- | --- |
| 起点 | 原版 `QQ.exe` | 原版 `QQ.exe` | 裸 Node | 原版 `QQ.exe` |
| 关键手段 | 改写 `main` + hook 文件读取 | 注入 DLL | 直接 `require` wrapper.node | 注入 DLL |
| 动磁盘上受校验的文件 | 不动（改的是副本） | 不动 | 不适用 | **不动** |
| 用 Electron 主进程 | 用 | 未知 | 不用 | 用 |
| 有窗口 | 无 | 未知 | 无 | 有（启动后隐藏） |

NapCat 与 SnowLuma 两项的结论来自其源码 / 二进制核对；SnowLuma 本地无源码，除"注入"
外未做核实。QSICK 的 pipe 走注入：原版启动、四文件不动、`CreateRemoteThread` 注入
`qsick_pipe.dll`，代价是窗口会出现（随后隐藏）。

## 9. 目录与不入库的东西

```
headlessClient/          ← 整个不入库：Pipe 客户端、登录态与会话目录
temp/                    ← 所有临时产物，不入库
```

`headlessClient/` 里是客户端、登录态与会话目录，都不该进版本历史。删除会话只删
`dll/<tmp_id>/`；要连客户端一起删，删整个 `Pipe/` 实例，再重建。
