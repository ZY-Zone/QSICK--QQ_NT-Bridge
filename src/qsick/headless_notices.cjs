// System notices hidden inside received messages: group name changes, mutes, joins, quits, pokes,
// title changes, file uploads, emoji reactions and essence-message changes.
//
// ## Why they live here and not in a listener
//
// QQ NT has no "group member changed" callback. What it does have is a message whose only element is a
// *gray tip* (`elementType` 8): a system line the client renders as "某某 撤回了一条消息" or "某某 被设为
// 管理员" in the conversation. Every implementation that emits these events reads them out of those
// elements — this is the same route, not a workaround.
//
// A group file upload is the same idea one level down: the "upload" itself is a chat message carrying a
// file element (`elementType` 3), so it is read from there rather than from a notification.
//
// The remaining events — a member being removed by force, an admin being appointed, friend and join
// requests — only exist as *packet pushes* (`trpc.msg.olpush.OlPushService.MsgPush`). Their payloads are
// decoded by `src/qsick/olpush.py`; the wire to receive them is not installed yet, so they are absent
// rather than guessed at — see docs/headless-events.md.
//
// ## What is read, and from where
//
// Every field mirrors a structure a working client parses (the reference implementation's `api/group.ts` + `api/msg.ts`,
// cross-checked against Lagrange's `Internal/Logic/Processors/*` and `Internal/Packets/Notify/*`):
//
//     elementType 3 (fileElement)              -> a group file upload
//     grayTipElement.subElementType 4  (group) -> .groupElement.type
//         5  group name changed   .groupName, .memberUid
//         8  mute                 .shutUp.duration, .shutUp.member.uid, .shutUp.admin.uid
//         1  a member was added   .memberUid, .adminUid
//         2  group dissolved      (10 also: dissolved or recycled)
//         3  a member left        .memberUid
//     grayTipElement.subElementType 17 (json)  -> .jsonGrayTipElement.busiId
//         "1061"  a poke          .jsonStr.items[] each with .uid
//         tail "头衔"             .items[1].param[0] = uid, .items[3].txt = the title
//         tail is an essence line .items[0].jp is a URL carrying groupCode + msgSeq
//     grayTipElement.subElementType 12 (xml), .templId "10382"
//         <gtip><qq jp="uin"/><url msgseq="..."/><face id="..."/></gtip>
//
// A field that is absent produces no event. A *uid* that cannot be resolved to a UIN also produces no
// event: OneBot's `user_id` is a QQ number, and writing 0 there would be inventing a user.
//
// ## What is deliberately left out
//
// "Somebody joined the group" (busiId 51) names nobody. The joiner is only identifiable by diffing the
// group's member list before and after, which is an async service call this module cannot make. Emitting
// it with a stand-in value would put a wrong account in a notice, which is worse than a missing notice.
"use strict";

//: `grayTipElement.subElementType`.
const GRAY_SUBTYPE = Object.freeze({
  REVOKE: 1,
  PROCLAMATION: 2,
  GROUP: 4,
  GROUP_NOTIFY: 8,
  XML: 12,
  LOCAL_MSG: 13,
  WALLET: 16,
  JSON: 17,
});

//: `grayTipElement.groupElement.type`.
const GROUP_TYPE = Object.freeze({
  MEMBER_ADD: 1,
  DISBANDED: 2,
  QUIT: 3,
  CREATED: 4,
  NAME_MODIFIED: 5,
  BLOCK: 6,
  UNBLOCK: 7,
  SHUTUP: 8,
  BE_RECYCLED: 9,
  DISBAND_OR_RECYCLED: 10,
});

//: `jsonGrayTipElement.busiId` for a poke. The only json tip that identifies both parties.
const BUSI_POKE = "1061";

//: "you and X are now friends" arrives as a **private** json gray tip with this busiId; the tip body
//: names nobody, so the friend is the message's peer (the reference implementation reads it the same way).
const BUSI_FRIEND_ADD = "19324";

//: QQ 9.9.33-52230 实抓（2026-12-01，390 通过一条申请）：好友添加提示**不是**灰条，而是一条
//: `elementType 1` 的普通文本，`grayTipElement` 为 null、没有 busiId，发送者被记成本号。
//: 参考实现只认 19324 灰条；这里两种形状都认，否则当前版本的好友添加事件一条也发不出来。
const FRIEND_ADDED_TEXT = "已成功添加为好友";

//: `xmlElement.templId` for "somebody reacted to your message".
const TEMPL_REACTION = "10382";

//: The tail text that identifies a title-change tip. The tipless alternative — a busiId — does not exist
//: for this one, so the text is the only handle.
const TITLE_TAIL = "头衔";

const INTEGER = /^-?\d+$/;

function digits(value) {
  if (typeof value === "number" && Number.isSafeInteger(value) && value > 0) return String(value);
  if (typeof value === "string" && INTEGER.test(value) && Number(value) > 0) return String(Number(value));
  return "";
}

function parseJson(text) {
  if (typeof text !== "string" || !text) return null;
  try {
    const parsed = JSON.parse(text);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch (_) {
    return null;
  }
}

/**
 * The value of one attribute on the first `<tag ...>` in an XML string.
 *
 * A full parser is not needed for any of the fields here: each one is a single attribute on a
 * single tag, and the tags are distinguishable by name (`gtip`, `qq`, `url`, `face`). Written as an
 * attribute reader rather than a regex per field so a missing tag returns "" instead of `undefined`.
 */
function attributeOf(xml, tag, attribute) {
  const text = String(xml || "");
  if (!text) return "";
  const open = text.match(new RegExp(`<${tag}\\b([^>]*)>`, "i"));
  if (!open) return "";
  const pair = open[1].match(new RegExp(`\\b${attribute}\\s*=\\s*"([^"]*)"`, "i"))
    || open[1].match(new RegExp(`\\b${attribute}\\s*=\\s*'([^']*)'`, "i"));
  return pair ? pair[1] : "";
}

/**
 * Build an extractor.
 *
 * `resolveUin(uid)` maps a QQ uid (`u_...`) to its UIN, or returns "" when unknown. `selfUin` is the
 * logged-in account, used to tell "I was added" apart from "somebody else was".
 */
function createNoticeExtractor(options) {
  const opts = options || {};
  const resolveUin = typeof opts.resolveUin === "function" ? opts.resolveUin : () => "";
  const debug = typeof opts.debug === "function" ? opts.debug : () => {};
  const selfUin = () => String((typeof opts.selfUin === "function" ? opts.selfUin() : opts.selfUin) || "");

  // The message that carries a gray tip is itself the record of who did it: its sender is the operator
  // for every event that has no explicit one. Seeding from it means a mute by an admin whose uid was
  // never seen before still resolves -- the pair travels on the very message being parsed.
  function uinOf(uid, seeded) {
    const key = String(uid || "");
    if (!key) return "";
    const fromMessage = seeded.get(key);
    if (fromMessage) return fromMessage;
    const known = digits(resolveUin(key));
    if (known) return known;
    // Some payloads put a UIN where a uid would normally be; accept it then, and only then.
    return digits(key);
  }

  function seed(raw) {
    const pairs = new Map();
    for (const [uidKey, uinKey] of [["senderUid", "senderUin"], ["peerUid", "peerUin"]]) {
      const uid = String(raw[uidKey] || "");
      const uin = digits(raw[uinKey]);
      if (uid && uin && uid !== uin) pairs.set(uid, uin);
    }
    return pairs;
  }

  /** Every notice this message carries. Never throws: a malformed element is one lost event. */
  function inspect(raw, mapped) {
    const found = [];
    if (!raw || typeof raw !== "object" || !Array.isArray(raw.elements)) return found;
    const isGroup = Boolean(mapped && mapped.chat && mapped.chat.type === "group");
    const groupId = isGroup ? digits(mapped.chat.id) : "";
    const seeded = seed(raw);
    const context = {
      groupId,
      isGroup,
      seeded,
      // 未知灰条要带消息号（下游可能据此撤回伪造的那条）；取自已归一化的载荷，比再猜一次原生键可靠。
      messageId: mapped && mapped.message_id !== undefined ? String(mapped.message_id) : "",
      peerUid: String(raw.peerUid || ""),
      peerUin: digits(raw.peerUin),
      senderUid: String(raw.senderUid || ""),
      senderUin: digits(raw.senderUin),
    };
    for (const element of raw.elements) {
      try {
        readElement(element, context, found);
      } catch (error) {
        debug("notice element failed: " + String(error && error.message ? error.message : error));
      }
    }
    return found;
  }

  function readElement(element, context, found) {
    if (!element || typeof element !== "object") return;
    const kind = String(element.elementType);
    // A group file upload is not a tip at all: it is a chat message carrying a file element. Translating
    // it here is what makes `notice.group_upload` exist — QQ never emits a separate notification for it.
    if (kind === "3") {
      readFileElement(element, context, found);
      return;
    }
    if (kind === "1") {
      readTextElement(element, context, found);
      return;
    }
    if (kind !== "8") return;
    const tip = element.grayTipElement;
    if (!tip || typeof tip !== "object") return;
    const sub = Number(tip.subElementType);
    const before = found.length;
    if (sub === GRAY_SUBTYPE.GROUP && tip.groupElement) readGroupElement(tip.groupElement, context, found);
    else if (sub === GRAY_SUBTYPE.JSON && tip.jsonGrayTipElement) readJsonElement(tip.jsonGrayTipElement, context, found);
    else if (sub === GRAY_SUBTYPE.XML && tip.xmlElement) readXmlElement(tip.xmlElement, context, found);
    // 只在"这个灰条我们**不认识**"时兜底。已知但解析失败的（缺 seq、跨群的精华链接、私聊
    // busiId 出现在群里…）保持静默：那是我们看不懂的残缺提示，不是可疑的伪造提示，报出去只会
    // 让下游把它们当成需要处理的信号。
    if (found.length === before && sub === GRAY_SUBTYPE.JSON
        && tip.jsonGrayTipElement && !isKnownTipShape(tip.jsonGrayTipElement)) {
      reportUnknownTip(tip, context, found);
    }
  }

  // 这个 JSON 灰条的形状是已知的吗（无论解析成功与否）。
  //
  // 三种已知形状：带已知 busiId、尾项是改头衔文案、首项带跳转链接（精华）。判断"形状"而不是
  // "是否产出事件"是刻意的：解析失败与"没见过的形状"是两件事，只有后者值得上报。
  function isKnownTipShape(body) {
    const busi = String((body && body.busiId) || "");
    if (busi === BUSI_POKE || busi === BUSI_FRIEND_ADD) return true;
    const parsed = parseJson(body && body.jsonStr);
    const items = parsed && Array.isArray(parsed.items) ? parsed.items : [];
    const tail = items.length ? String((items[items.length - 1] || {}).txt || "") : "";
    if (tail === TITLE_TAIL) return true;
    if (items[0] && String(items[0].jp || "")) return true;
    return false;
  }

  // 未知灰条：**只有发送者是真实用户时**才上报。
  //
  // 已知的类型（入群、禁言、改名、精华、戳一戳…）在上面已经翻译成具体事件，这里兜底剩下的。
  // 为什么要求真实发送者：系统灰条的 sender 是 0，把它们全报出来只是噪声；而"某个普通用户发
  // 了一条系统提示"恰恰值得下游看见——那是伪造灰条。参考实现的 `OB11GroupGrayTipEvent` 就是
  // 为这个目的存在的（它的注释写明"便于下游检测和处理伪造灰条攻击"），字段形状也照它。
  function reportUnknownTip(tip, context, found) {
    if (!context.isGroup) return;
    const sender = context.senderUin;
    if (!sender || sender === selfUin()) return;
    const json = tip.jsonGrayTipElement;
    const busiId = json && json.busiId !== undefined ? String(json.busiId) : "";
    const content = json && typeof json.jsonStr === "string" ? json.jsonStr : "";
    // 64 位消息号：超过 2^53 时按字符串给，免得消费者读到一个不存在的号码。
    const rawId = context.messageId || "";
    const numeric = Number(rawId);
    const messageId = Number.isSafeInteger(numeric) && numeric > 0 ? numeric : rawId;
    found.push({
      cmd: "notice.notify",
      payload: {
        sub_type: "gray_tip",
        group_id: context.groupId,
        user_id: sender,
        message_id: messageId,
        busi_id: busiId,
        content,
        raw_info: { sub_element_type: Number(tip.subElementType), busi_id: busiId },
      },
    });
  }

  // ------------------------------------------------------------ plain-text tips

  function readTextElement(element, context, found) {
    if (context.isGroup) return;
    const text = String((element.textElement && element.textElement.content) || "");
    if (!text || text.indexOf(FRIEND_ADDED_TEXT) === -1) return;
    // The system tip is attributed to this account. Requiring that keeps a friend who literally types
    // the sentence from being reported as a new friendship.
    if (!context.senderUin || context.senderUin !== selfUin()) return;
    const friend = context.peerUin || uinOf(context.peerUid, context.seeded);
    if (!friend) return;
    found.push({ cmd: "notice.friend_add", payload: { user_id: friend } });
  }

  // ---------------------------------------------------------------- file upload

  function readFileElement(element, context, found) {
    const body = element.fileElement;
    if (!body || typeof body !== "object") return;
    if (!context.groupId) return;                 // a private file transfer is not a group upload
    const name = String(body.fileName || "").trim();
    if (!name) return;
    const size = Number(body.fileSize);
    // `fileBizId` is the sub-type the client shows; OneBot carries it as `busid`.
    const busid = Number(body.fileBizId);
    found.push({
      cmd: "notice.group_upload",
      payload: {
        group_id: context.groupId,
        user_id: context.senderUin || uinOf(context.senderUid, context.seeded),
        file: {
          // OneBot's `id` is an opaque handle for later downloads. QQ's own uuid is what a client can
          // act on, so it is used as-is rather than wrapped in a request-shaped identifier.
          id: String(body.fileUuid || body.fileMd5 || ""),
          name,
          size: Number.isFinite(size) ? size : 0,
          busid: Number.isFinite(busid) ? busid : 0,
        },
      },
    });
  }

  // ---------------------------------------------------------------- group tips

  function readGroupElement(body, context, found) {
    const type = Number(body && body.type);
    if (!context.groupId) return;               // a group-only structure outside a group: nothing to report
    const operator = uinOf(body.memberUid || body.adminUid, context.seeded) || context.senderUin;

    if (type === GROUP_TYPE.NAME_MODIFIED) {
      const name = typeof body.groupName === "string" ? body.groupName : "";
      if (!name) return;
      // `notice_type: notify` + `sub_type: group_name`, field `name_new`.
      //
      // OneBot v11 has no top-level `group_name` notice; the reference implementation reports this as
      // `OB11GroupNameEvent` with `notice_type = 'notify'`, `sub_type = 'group_name'` and a
      // `name_new` field. Emitting `notice.group_name` with a `group_name` field meant a
      // The reference implementation-compatible client listening for the documented shape saw nothing at all.
      found.push({
        cmd: "notice.notify",
        payload: { sub_type: "group_name", group_id: context.groupId, user_id: operator,
                   name_new: name },
      });
      return;
    }

    if (type === GROUP_TYPE.SHUTUP) {
      const shut = body.shutUp || {};
      const duration = Number(shut.duration);
      if (!Number.isFinite(duration)) return;
      const member = shut.member && shut.member.uid ? uinOf(shut.member.uid, context.seeded) : "";
      const admin = shut.admin && shut.admin.uid ? uinOf(shut.admin.uid, context.seeded) : "";
      const actor = admin || operator;
      // duration 0 lifts a mute; a whole-group mute carries no member at all.
      const subType = duration > 0 ? "ban" : "lift_ban";
      if (member) {
        found.push({
          cmd: "notice.group_ban",
          payload: { group_id: context.groupId, sub_type: subType, user_id: member,
                     operator_id: actor, duration: duration > 0 ? duration : 0 },
        });
      } else {
        found.push({
          cmd: "notice.group_whole_ban",
          payload: { group_id: context.groupId, sub_type: subType, operator_id: actor },
        });
      }
      return;
    }

    if (type === GROUP_TYPE.MEMBER_ADD) {
      const member = uinOf(body.memberUid, context.seeded);
      const admin = body.adminUid ? uinOf(body.adminUid, context.seeded) : "";
      if (!member) return;
      const me = selfUin();
      // OneBot splits "I was added" into approve/invite. Only self-joins can be told apart this way:
      // QQ does not say who invited somebody else on this tip.
      if (me && member === me) {
        found.push({
          cmd: "notice.group_increase",
          payload: { group_id: context.groupId, user_id: member, operator_id: admin || 0,
                     sub_type: admin ? "approve" : "invite" },
        });
      }
      return;
    }

    if (type === GROUP_TYPE.QUIT) {
      const member = uinOf(body.memberUid, context.seeded) || context.senderUin;
      if (!member) return;
      found.push({
        cmd: "notice.group_decrease",
        payload: { group_id: context.groupId, user_id: member, operator_id: member, sub_type: "leave" },
      });
      return;
    }

    if (type === GROUP_TYPE.DISBANDED || type === GROUP_TYPE.DISBAND_OR_RECYCLED) {
      // OneBot v11 has no `group_disband` notice. A disband is a `group_decrease` whose
      // `sub_type` is `disband` -- the reference implementation maps message type 129 to exactly that
      // (`OB11GroupDecreaseEvent`, `GroupDecreaseSubType = 'leave'|'kick'|'kick_me'|'disband'`).
      //
      // `user_id` is required by the event but there is no member to name in a disband, so it is 0
      // rather than invented. Milky, which does have a standalone `group_disband` event, splits this
      // back out in `protocols/milky/events.py`.
      found.push({
        cmd: "notice.group_decrease",
        payload: { group_id: context.groupId, sub_type: "disband",
                   user_id: 0, operator_id: operator },
      });
    }
    // CREATED / BLOCK / UNBLOCK / BE_RECYCLED have no OneBot v11 event. Reported as nothing rather
    // than folded into a neighbouring type.
  }

  // ----------------------------------------------------------------- json tips

  function readJsonElement(body, context, found) {
    const busi = String((body && body.busiId) || "");
    const parsed = parseJson(body && body.jsonStr);
    if (!parsed) return;
    const items = Array.isArray(parsed.items) ? parsed.items : [];
    const tail = items.length ? String((items[items.length - 1] || {}).txt || "") : "";

    if (busi === BUSI_POKE) {
      // A poke names two parties. Taking the first two uids in order is what makes it interpretable;
      // with any other count the direction is unknowable, so it is skipped.
      const named = items.filter((item) => item && String(item.uid || ""));
      if (named.length !== 2) return;
      const from = uinOf(named[0].uid, context.seeded);
      const to = uinOf(named[1].uid, context.seeded);
      if (!from || !to) return;
      const payload = {
        sub_type: "poke", user_id: from, target_id: to,
        // OneBot clients (the other reference implementation adapter) parse raw_info as a list of
        // template items and read `txt` at the action/suffix positions.
        raw_info: items,
      };
      if (context.groupId) payload.group_id = context.groupId;
      found.push({ cmd: "notice.notify", payload });
      return;
    }

    if (busi === BUSI_FRIEND_ADD) {
      // 只发生在私聊；群消息里同 busiId 的灰条不是好友添加，peer 是群号。
      if (context.isGroup) return;
      // 只发生在私聊；群消息里同 busiId 的灰条不是好友添加，peer 是群号。
      if (context.isGroup) return;
      // Private tip: the peer is the new friend. `peerUin` is usually seeded by the same message;
      // falling back to the sender covers the shape where the tip is sent by the friend themselves.
      const friend = context.peerUin || uinOf(context.peerUid, context.seeded)
        || context.senderUin || uinOf(context.senderUid, context.seeded);
      if (!friend) return;
      found.push({ cmd: "notice.friend_add", payload: { user_id: friend } });
      return;
    }

    if (!context.groupId) return;

    // A title change reads its two facts out of fixed slots: the member's uid in `items[1].param[0]`,
    // the new title in `items[3].txt`. Matching on the tail text is the only way to tell this tip apart
    // — it carries no busiId of its own.
    if (tail === TITLE_TAIL) {
      const param = items[1] && Array.isArray(items[1].param) ? items[1].param : [];
      const member = uinOf(param[0], context.seeded);
      const title = items[3] ? String(items[3].txt || "") : "";
      if (!member) return;
      // `notice_type: notify` + `sub_type: title`, per OneBot v11 / the reference implementation's `OB11GroupTitleEvent`.
      // There is no `notice.group_title` type; a client listening for the documented shape never
      // saw our title changes.
      found.push({
        cmd: "notice.notify",
        // An empty string is a real value here: it means the title was cleared.
        payload: { sub_type: "title", group_id: context.groupId, user_id: member, title },
      });
      return;
    }

    // An essence change links the pinned message through a URL on the first item, not through a field.
    const jump = items[0] ? String(items[0].jp || "") : "";
    if (!jump) return;
    const seq = /[?&]msgSeq=(\d+)/i.exec(jump) || /[?&]msgseq=(\d+)/i.exec(jump);
    const group = /[?&]groupCode=(\d+)/i.exec(jump);
    if (!seq) return;
    if (group && group[1] !== context.groupId) return;
    found.push({
      // `essence`, not `group_essence`: OneBot v11 names this notice without the `group_` prefix,
      // and the reference implementation's `OB11GroupEssenceEvent` sets `notice_type = 'essence'`.
      cmd: "notice.essence",
      payload: {
        group_id: context.groupId,
        // The event field is `message_id`. The value we have is a message *sequence* (it comes from
        // `msgSeq` in the tip's URL), so it is reported under the sequence name too rather than
        // relabelled -- a client that needs a real message id can tell the two apart this way.
        message_id: 0,
        message_seq: seq[1],
        // The tip says "a message was made an essence"; which one is in the URL, who did it is the
        // sender of the tip itself. Neither field is invented.
        operator_id: context.senderUin || uinOf(context.senderUid, context.seeded),
        sub_type: "add",
      },
    });
  }

  // ------------------------------------------------------------------ xml tips

  function readXmlElement(body, context, found) {
    if (String((body && body.templId) || "") !== TEMPL_REACTION) return;
    if (!context.groupId) return;
    const xml = String((body && body.content) || "");
    if (!xml) return;
    // <gtip><qq jp="<uin>"/><url msgseq="<seq>"/><face id="<face id>"/></gtip>
    const member = digits(attributeOf(xml, "qq", "jp")) || uinOf(attributeOf(xml, "qq", "jp"), context.seeded);
    const seq = digits(attributeOf(xml, "url", "msgseq"));
    const faceId = String(attributeOf(xml, "face", "id") || "");
    if (!member || !seq) return;
    found.push({
      cmd: "notice.group_msg_emoji_like",
      payload: {
        group_id: context.groupId,
        user_id: member,
        message_seq: seq,
        // A reaction is added or removed; a tip only exists for the addition of the first one.
        is_add: true,
        likes: faceId ? [{ emoji_id: faceId, count: 1 }] : [],
      },
    });
  }

  /** True when every element is a system tip — such a message is a notice, not a chat message. */
  function isSystemOnly(raw) {
    if (!raw || !Array.isArray(raw.elements) || !raw.elements.length) return false;
    return raw.elements.every((element) => {
      if (!element || typeof element !== "object") return false;
      return String(element.elementType) === "8";
    });
  }

  return { inspect, isSystemOnly };
}

module.exports = { createNoticeExtractor, GRAY_SUBTYPE, GROUP_TYPE, BUSI_POKE, BUSI_FRIEND_ADD, FRIEND_ADDED_TEXT, TEMPL_REACTION };
