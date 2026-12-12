# Gitignore

回复一条消息并发送命令：

```text
取
```

插件会取出被引用消息的内容，引用命令消息回复一份美化后的消息。

## 协议形状

```text
取                   OneBot v11（默认）
取onebotv11          OneBot v11
取obv11              OneBot v11 别名
取ob                  OneBot v11 别名
取onebot             OneBot v11 别名
取milky              Milky
```

协议后缀必须紧贴 `取`，大小写不敏感。`取 onebotv11` 不会匹配。

被引用的消息 id/seq 从命令消息的 `reply` 元素获取；缺少消息 id 时不会猜测，直接回复：

```text
请指定要取的消息
```

## 白名单

配置文件：

```text
data/plugins/gitignore/config.json
```

```json
{
  "whitelist": []
}
```

- `whitelist` 为空：私聊和群聊都不限制使用者。
- 非空：只有列表中的 QQ 号可以使用，私聊/群聊同一规则。
- 白名单外的消息直接静默跳过，不回复，也不产生错误提示。

## 自身黑名单

自身 QQ 号是硬编码黑名单，不写入配置，优先级高于白名单：

```text
发送者 uin == 当前接收账号 uin -> 静默跳过
```

因此即使把自己加入白名单，也不会响应自己发出的 `取`。

## 目录格式

```text
plugins/gitignore/
├── basic.json
├── plugin.py
└── README.md
```

符合 QSICK 插件市场目录格式；发布包以 `gitignore/` 为顶层目录打包即可。
