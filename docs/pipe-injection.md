# pipe 实例的注入实现

pipe 实例启动的是**原版 QQ.exe**，不做任何文件改动；所有定制由一个注入的 DLL
（`native/qsick-pipe/`）在进程内完成。

> **状态说明（2026-11-30）。** 本文写于 2026-11-15，记录当时的注入实验与逆向结论。
> 其中三处已被后续实测推翻，正文相应段落已改写：挂起启动（先否后肯）、`--no-sandbox`
> （从"必需"变成"默认不加"）、数据目录（Documents 钩子方案已回退）。当前行为以
> [instances.md](instances.md) §3/§4 与 `src/qsick/headless.py` 为准。

## 为什么是这个形态

要求里说"阻止 electron 的启动"，实测下来要拆成两件事看：

| 做法 | Electron | 原生后端（`wrapper.node`） |
| --- | --- | --- |
| 拦掉 `ExportedContentMain` | 不启动（`blocked=1`，0 个 `--type=` 子进程） | **也没起来**——进程只有 40 个模块 |
| 正常启动 + 隐藏窗口 | 正常启动 | 正常加载（136~138 个模块） |

原因是 `wrapper.node` 有 41 个 `napi_*` / `node_api_*` 导入，**必须在 Node 运行时
里才能加载**，而把它 `require` 进来的是 Electron 主进程的 JS（`major.node`）。
拦掉 Electron 就等于把加载后端的那条链一起切断了，实例拿不到协议层，对 QSICK
没有意义。

所以最终采用第二种：**保留 Electron 主进程（后端走官方路径），隐藏所有窗口**。

## 启动链路

```
QSICK
  └─ CreateProcess(QQ.exe --user-data-dir=<实例>/owndata/userdata/<账号>, CREATE_SUSPENDED)
       ├─ CreateRemoteThread(LoadLibraryW) 注入 qsick_pipe.dll
       ├─ 绑定 Job Object（此后创建的子进程都随实例回收）
       ├─ ResumeThread，客户端开始初始化
       ├─ 隐藏窗口（IAT hook + 扫窗线程）
       ├─ 登录引导、二维码、队列、诊断写入 dll/<tmp_id>/；业务数据根按 QQ 自己的配置取
       └─ 记录握手值供 QSICK 读回
```

`QQ.exe` 是 QSICK 的子进程；父进程退出后实例也随之结束。

### 挂起启动：先否后肯

最早按"先凝滞、注入、再恢复"试，**当时**这条路走不通：

```
普通启动                          -> 存活，有窗口，4 个子进程
CREATE_SUSPENDED + ResumeThread   -> 12 秒后 0x80000003 退出
空白 DLL（DllMain 只 return TRUE） -> 同样 0x80000003
```

空白 DLL 也崩，当时判断是"挂起本身破坏了 QQ 的初始化"，并把那个 `int3` 定位在
`QQNT.dll+0x26B6E3A`（`0x26B6DFD` 处检查 `--no-sandbox`）。于是改成"正常启动、立刻注入"：
实测注入在 19~40 ms 内完成，远早于 Electron 建窗口。

后来的复测推翻了这个因果：同样挂起、同样空白 DLL，在**目录 ACL 正常**的实例里能正常跑。
真正的原因是实例目录带着特殊 ACL（沙箱环境留下的），而不是挂起本身。现在用的是
`CREATE_SUSPENDED`——冻结路径下 `usable env on JS thread` 从不出现，挂起路径每次都出现：
差别在 DLL 的导入补丁能不能赶上 QQ 的 napi 注册那一波。

### `--no-sandbox` 不是必需的（曾经看起来是）

不加它，QQ 曾在启动约 12 秒后以 `0x80000003` 退出——即使完全不注入也一样；加上就好了。
当时的逆向笔记把这条校验描述成：

```
0x26b6dfd  lea  rdx, "no-sandbox"
0x26b6e07  call CommandLine::HasSwitch
0x26b6e11  jne  0x26b6e31      ; 有 --no-sandbox -> 直接返回
0x26b6e2c  jmp  0x26b6e3a      ; 否则校验失败 -> int3
```

但"必需"的结论建立在 ACL 异常的实例目录上。ACL 修好后 QQ 自己就能起来，
`--no-sandbox` 从"必需品"变成"新的故障源"：关掉 Chromium 沙箱后，QQ 反而判定
"个人文件夹未授权"，用弹窗顶替崩溃，更难排查。现在默认不加，确实需要时用
`QSICK_PIPE_NO_SANDBOX=1` 临时打开。

## DLL 做了什么

### 窗口隐藏

两条机制并用，因为只靠 hook 不够：

1. **IAT hook** `CreateWindowExW` / `ShowWindow`。这两个在 `QQNT.dll` 里是
   **延迟导入**（实测：常规导入表里没有，`ImgDelayDescr` 在 RVA `0xc545a20`），
   所以 patch 时必须同时走 delay-load 表，只改 `FirstThunk` 会"报告成功但没生效"。
2. **扫窗线程**：每 400 ms 枚举本进程的顶层窗口，可见的一律 `SW_HIDE`。
   Chromium 那个真正的主窗口不是通过我们能看到的那条导入路径创建的，只能靠扫。

实测结果：

```
对照（不注入）: IsWindowVisible=True  WS_VISIBLE=True
注入后        : MainWindowHandle=0    扫窗线程隐藏 10 个窗口
```

### 数据目录：钩子方案已回退

早先把 `SHGetFolderPathW` / `SHGetKnownFolderPath` 的 **Documents** 结果换成
`<实例>/owndata`，想让 QQ 把 `Tencent Files` 写进实例目录。实测两个手段都没达到目的：

- 钩子报告生效（`g_qsickDataDirHooked == 1`），QQ 仍往真实用户目录写；
- 实例启动后稳定弹"个人文件夹保存位置无效"，指名 `{QQ 文件目录}\Tencent Files`。

原因是 QQ 的业务数据根不来自文档目录，而是读
`<公共文档>\Tencent\QQ\UserDataInfo.ini` 的 `[UserDataSet] UserDataSavePath`；文档目录
只是配置缺失时的兜底。改文档等于改那条永不执行的分支，而真正的配置仍指向共享目录——
QQ 请求它、钩子让它看起来不存在，于是 QQ 拒绝继续。

现在按 QQ 自己的方式取数据根（`QSICK_QQ_DATA_ROOT` 可覆盖），并在实例创建时给该目录
授权；`APPDATA` / `LOCALAPPDATA` 保持真实值。Electron 的 userData（Cache、Cookies、
Local Storage、Crashpad）仍由 `--user-data-dir` 指到
`<实例>/owndata/userdata/<账号>`——那是参数管得着的部分，且必须按账号分，否则两个进程
同时写同一份会互相破坏 Cookies。

### 与 QSICK 的握手

DLL 在自己的数据段里放出几个可导出的计数器，注入方用 `ReadProcessMemory` 读回：

| 导出 | 含义 |
| --- | --- |
| `g_qsickMagic` | `0xC0DE0001` 表示 `DllMain` 已跑完 |
| `g_qsickAttachPid` | 目标进程 PID，用来确认读到的不是缓存 |
| `g_qsickDataDirHooked` | 数据目录重定向是否生效 |
| `g_qsickWindowHooked` | 窗口 IAT hook 是否装上 |
| `g_qsickWindowsHidden` | 已隐藏的窗口数 |

不用日志判断成功：早期版本靠写日志，而日志路径依赖模块句柄（`g_hInstance`），
拿到的是宿主 EXE 的目录，结果"注入成功但日志一个字都没有"。计数器走内存，
不受这条依赖影响。

## 配置

DLL 从**自己旁边**的 `qsick_pipe.json` 读配置：

```json
{
  "owndata": "<项目根>\\headlessClient\\Pipe\\owndata",
  "taskDir": "<项目根>\\headlessClient\\Pipe\\dll\\<tmp_id>",
  "stateDir": "<项目根>\\headlessClient\\Pipe\\dll\\<tmp_id>"
}
```

`owndata` 只放长期数据；`taskDir`/`stateDir` 是本次 launch 的队列、事件、登录引导、二维码和诊断。

不用环境变量传递：实测 `CreateProcessW` 只要收到非 NULL 的 `lpEnvironment` 就
返回 `ERROR_INVALID_PARAMETER (87)`，与本项目所用工具链下用哪种指针类型无关。
文件更可靠，出问题时也能直接打开看。

因为配置在 DLL 旁边，**每个 session 必须拿到自己那份 DLL 副本**。启动时会把
`native/qsick-pipe/qsick_pipe.dll` 复制到 `dll/<tmp_id>/qsick_pipe.dll`，并把
`qsick_pipe.json` 写在同一目录。

这一点是有代价才学到的：早先所有实例共用仓库里那一份，同时起 C1 和 C2 之后
json 里只剩下 C2 的 owndata——C1 看起来正常，只是因为它恰好在被覆盖前读完了
配置。这类竞态在单实例测试里测不出来，现在由 `tests/test_pipe_isolation.py`
盯着。

## 多会话隔离

同一个 `Pipe/` 客户端会被重复启动为多个 session。需要拆开的是**进程即时状态**，
长期 QQ 数据则按客户端自己的设计共享：

| 资源 | 隔离方式 | 说明 |
| --- | --- | --- |
| Electron userData（Cache、Cookies、Local Storage） | `--user-data-dir=owndata/userdata/<account_key>` | `account_key` 优先账号，尚未登录时用 `tmp_id` |
| 动作队列 / 事件流 / 登录引导 / 二维码 / 诊断 | `dll/<tmp_id>/` | `taskDir` 与 `stateDir` 都指向该会话 |
| QQ 业务数据根（`Documents\Tencent Files`） | 由 QQ 的 `UserDataInfo.ini` 决定 | 不是 QSICK 按实例硬隔离的 |

现在由 `tests/test_pipe_isolation.py` 与 `tests/test_pipe_login_qr.py` 分别盯住：
每个 session 的 `qsick_pipe.json` 都有自己的 `taskDir`/`stateDir`；登录引导和二维码
从该 session 目录读取，`owndata` 只保留长期数据。

## 生命周期

`stop()` 会清理整棵进程树。pipe 实例不是单进程——QQ.exe 会派生 3 个子进程
（gpu/utility/crashpad），只杀主 PID 会留下孤儿并保持登录态。实测：

```
started pid=36448  children=[32752, 36872, 35988]
--- stop() ---
main pid still alive: False
surviving QQ.exe: []          # 无残留
status phase: stopped  pid=0
```

## 已知边界

* **握手不是控制通道**：目前 DLL 只做窗口/数据目录的静默化，消息和动作仍然走
  现有的 API（`headless_actions.cjs`）。要做成"由 DLL 直接暴露动作"，需要在
  DLL 里起一个 Node 运行时来 `require("wrapper.node")`，工作量比现在大得多。
* **`ipc.node` 未必加载**：实测有的实例里它是 `False`，与 QQEX 子进程的启动
  时机有关，不影响 `wrapper.node` 这条主链路。
* **窗口是"藏起来"而不是"不创建"**：Chromium 仍会建窗口对象，只是不可见。
  对批量挂号够用，但严格说不是无窗口进程。

## 验证方法

```bat
rem 1. 构建 DLL
native\qsick-pipe\build\build_pipe_dll.bat

rem 2. 建一个 pipe 实例并启动（需要先有 pipe 模板）
uv run python -c "from qsick.headless import HeadlessManager; m=HeadlessManager('headlessClient'); print(m.create(kind='pipe'))"

rem 3. 看 DLL 日志与 owndata
type headlessClient\C1\owndata\qsick_pipe.log
dir  headlessClient\C1\owndata
```

日志里应有：

```
attach pid=... exe=...\QQ.exe
hook set for LoadLibraryExW
window sweep thread started
late hook watcher started
QQNT.dll loaded at ... -> installing late hooks
shell folder hooks applied to QQNT.dll
window sweep hid 1 window(s)
```

同时 `Get-Process -Id <pid>` 的 `MainWindowHandle` 应为 **0**。
