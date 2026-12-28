<div align="center">

# QSICK

<img src="logo.png" width = "305" height = "305" alt="QSICK" />

一个QQNT的api导出工具

</div>

***

<div align="center">

声明：仅项目主要结构、readme.md、以及少量代码由创作者人工编写\
其余部分均由cc和ds混合工作完成\
本项目在少部分实现上有所参考napcat/snowluma，实属无奈之举，望见谅\
有任何疑问可以前往QQ群聊：https://qm.qq.com/q/IDnnkW9eSs \
什么，你说你想参与QSICK的开发！？大佬大佬，像作者这样的普通大学生真的有机会让您参与这个小项目吗 
 - QQ：2208948865
 - Email：sickcc.online@gmail.com / SICK-kkk@outlook.com

</div>

***

## 快速上手
**Windows启动器**\
<https://github.com/ZY-Zone/QSICK--QQ_NT-Bridge/releases/download/M1/QSICK-Manager.exe>\
**Linux服务器SSH**\
<https://github.com/ZY-Zone/QSICK--QQ_NT-Bridge/releases/download/M1/SSH-QSICKmanager-Linux.exe>\
站点：<https://www.sickcc.online/QSICK/>\
文档站：<https://www.sickcc.online/QSICK/docs/>

## 文档

| 类别 | 文档                                                                        | 内容                                          |
|----|---------------------------------------------------------------------------|---------------------------------------------|
| 内核 | [architecture.md](docs/architecture.md)                                   | 架构、实例与会话、多实例数据流、消息与动作流水线、失败姿态               |
| 内核 | [instances.md](docs/instances.md)                                         | pipe 会话：目录、端口、启动链路、数据目录、模板硬链接（headless 已弃用） |
| 协议 | [PROTOCOLS.md](docs/PROTOCOLS.md)                                         | 协议层：onebotv11 / milky / maxStore 协作与按连接归属   |
| 协议 | [milky-live-test.md](docs/milky-live-test.md)                             | Milky 实机测试：怎么做、测到什么、哪些结论还不可信                |
| 扩展 | [plugin-api.md](docs/plugin-api.md)                                       | 插件清单、权限、生命周期钩子、配置界面、远程市场                    |
| 扩展 | [payload-abi.md](docs/payload-abi.md)                                     | 原生 payload 的帧协议、op 契约、偏移表、管道认证              |
| 扩展 | [payload-ops.md](docs/payload-ops.md)                                     | 168 行待联调 op 清单；另列 79 条内核直撑动作                |
| 扩展 | [pipe-injection.md](docs/pipe-injection.md)                               | pipe 注入实现：挂起启动、窗口隐藏、数据目录三处结论的演进             |
| 扩展 | [pipe-js-bridge.md](docs/pipe-js-bridge.md)                               | 在 QQ 进程内执行 JavaScript 并导出 API 的通道与边界        |
| 扩展 | [service-method-findings.md](docs/service-method-findings.md)             | `service_methods` 四项能力的实测记录与参数形状            |
| 面板 | [webui.md](docs/webui.md)                                                 | 面板页面、仪表盘图表、登录密码、缓存清理与 JSON 接口               |
| 协议 | [signature-mode.md](docs/signature-mode.md)                               | 签名模式：纯协议登录/消息、单签名实例、启动模式与 qskey 登录记录          |
| 协议 | [sign-number-plugin.md](docs/sign-number-plugin.md)                       | `#sign` 数字签名插件、签名实例路由与 QSICK-sign 纯数字签名接口          |
| 协议 | [signature-hook-parity.md](docs/signature-hook-parity.md)                 | 签名模式对标 hook/pipe 的动作能力审计、剩余缺口与实现路径        |
| 协议 | [signature-event-parity.md](docs/signature-event-parity.md)               | 签名模式事件/Milky/Web 能力对标、已知缺口与实机证据              |
| 其余 | [headless-capabilities.md](docs/headless-capabilities.md)                 | （已弃用）headless 宿主的能力边界与已知限制                  |
| 其余 | [headless-events.md](docs/headless-events.md)                             | 事件从哪来：哪些有、哪些缺通道、为什么（对 pipe 同样适用）            |
| 其余 | [onebot-action-audit-summary.md](docs/onebot-action-audit-summary.md)     | 2026-11-11 动作实现状态的静态审计结论                    |
| 其余 | [QSICK实现实况/README.md](QSICK实现实况/README.md)                         | 2026-12-07 动作/事件实测状态、NapCat/SnowLuma 兼容对照与剩余限制 |
| 其余 | [audit-onebot11-protocol-notes.md](docs/audit-onebot11-protocol-notes.md) | OneBot v11 协议与本地实现的差异记录                     |

## 免责声明

**请在使用前完整阅读本节。**

- **自担风险。** QSICK 会向 `QQ.exe` 注入代码并接管其收发路径。这可能违反腾讯的用户协议，
  可能导致**账号被限制、封禁或永久终止**。作者不对任何账号损失、数据丢失或服务中断负责。
- **仅限学习与研究。** 本项目用于协议互操作的研究与学习，不鼓励也不支持任何违反服务条款
  或当地法律的用途。
- **账号安全。** 注入类工具会让登录态暴露在额外的攻击面上。不要在主力账号上使用，
  更不要在公用或来路不明的机器上运行。建议全程使用一次性账号。
- **无任何担保。** 本项目按"现状"提供，不附带任何明示或暗示的担保，包括适销性、
  特定用途适用性与非侵权。
- **第三方组件。** `qsick_payload.dll` 是专有二进制组件，条款见
  [NATIVE-NOTICE.md](native/qsick-payload/NATIVE-NOTICE.md)；pipe 会话使用的
  `qsick_pipe.dll` 同样以二进制分发、源码不随仓库提供。两者都不在源码许可证范围内，
  仅随 QSICK 分发且仅限非商业用途。源码部分以 [LICENSE](LICENSE)（有限再分发 · 非商业）授权。
- **与腾讯无关。** QQ 与腾讯是各自权利人的商标；QSICK 与腾讯无隶属、背书或支持关系。

**如果你不同意以上任何一条，请不要使用本项目。**
