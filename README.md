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
新项目起步，请多关照，谢谢

</div>

***

## 快速上手
前往 http://www.sickcc.online/QSICK/ 以快速上手QSICK

## 文档

| 文档                                                                             | 内容                                  |
|--------------------------------------------------------------------------------|-------------------------------------|
| [docs/architecture.md](docs/architecture.md)                                   | 架构、多实例数据流、消息与动作流水线、失败姿态             |
| [docs/PROTOCOLS.md](docs/PROTOCOLS.md)                                         | 协议层：onebotv11 / milky / maxStore 协作 |
| [docs/plugin-api.md](docs/plugin-api.md)                                       | 插件清单、权限、钩子、配置界面、市场                  |
| [docs/payload-abi.md](docs/payload-abi.md)                                     | 原生 payload 的帧协议、op 契约、偏移表           |
| [docs/payload-ops.md](docs/payload-ops.md)                                     | 242 个动作的清单与 QQ 侧实现状态                |
| [docs/headless-capabilities.md](docs/headless-capabilities.md)                 | 无头宿主的能力边界与已知限制                      |
| [docs/headless-events.md](docs/headless-events.md)                             | 事件从哪来：哪些有、哪些缺通道、为什么                 |
| [docs/instances.md](docs/instances.md)                                         | 实例类型（headless / pipe）、创建对话框、模板与硬链接  |
| [docs/onebot-action-audit-summary.md](docs/onebot-action-audit-summary.md)     | 动作实现状态的静态审计结论                       |
| [docs/audit-onebot11-protocol-notes.md](docs/audit-onebot11-protocol-notes.md) | OneBot v11 协议与本地实现的差异记录             |

## 免责声明

**请在使用前完整阅读本节。**

- **自担风险。** QSICK 会向 `QQ.exe` 注入代码并接管其收发路径。这违反了腾讯的用户协议，
  可能导致**账号被限制、封禁或永久终止**。作者不对任何账号损失、数据丢失或服务中断负责。
- **仅限学习与研究。** 本项目用于协议互操作的研究与学习，不鼓励也不支持任何违反服务条款
  或当地法律的用途。
- **账号安全。** 注入类工具会让登录态暴露在额外的攻击面上。不要在主力账号上使用，
  更不要在公用或来路不明的机器上运行。建议全程使用一次性账号。
- **无任何担保。** 本项目按"现状"提供，不附带任何明示或暗示的担保，包括适销性、
  特定用途适用性与非侵权。
- **第三方组件。** `qsick_payload.dll` 是专有二进制组件，不在 AGPL 范围内，仅随 QSICK
  分发且仅限非商业用途；条款见 [NATIVE-NOTICE.md](native/qsick-payload/NATIVE-NOTICE.md)。
  源码部分以 LICENSE for QSICK 授权，见 [LICENSE](LICENSE)。
- **与腾讯无关。** QQ 与腾讯是各自权利人的商标；QSICK 与腾讯无隶属、背书或支持关系。

**如果你不同意以上任何一条，请不要使用本项目。**
