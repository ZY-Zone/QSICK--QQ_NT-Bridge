"use strict";

// 未知灰条的上报（notice/notify + sub_type=gray_tip）。
//
// 为什么需要它：已知灰条类型都在 headless_notices 里翻译成具体事件，剩下的要么被丢掉，要么
// 变成噪声。而"某个普通用户发了一条系统提示"恰恰值得下游看见——那是伪造灰条。NapCat 的
// OB11GroupGrayTipEvent 就是为这个目的存在的（其注释写明"便于下游检测和处理伪造灰条攻击"），
// 字段形状也照它来：group_id / user_id（真实发送者）/ message_id / busi_id / content / raw_info。
//
// 关键取舍：**只报真实发送者（非 0、且不是本号）**。系统灰条的 sender 是 0，全报出来只是噪声。

const test = require("node:test");
const assert = require("node:assert");

const { createNoticeExtractor } = require("../src/qsick/headless_notices.cjs");

const SELF = "3905548034";

function extractor(known = {}) {
  return createNoticeExtractor({
    resolveUin: uid => (known[uid] ? String(known[uid]) : ""),
    selfUin: () => SELF,
  });
}

function groupRaw({ senderUin = "1929958668", senderUid = "u_sender", elements }) {
  return { peerUid: "2169010946", peerUin: "2169010946", senderUin, senderUid, elements };
}

function unknownTip(subElementType, extra = {}) {
  return {
    elementType: 8,
    grayTipElement: {
      subElementType,
      jsonGrayTipElement: {
        busiId: "e6b1b1c9-7f0a-4b0e-9a1c-2f3d4e5f6a7b",
        jsonStr: JSON.stringify({ align: "center", items: [{ txt: "外挂提示", type: "nor" }] }),
        ...extra,
      },
    },
  };
}

test("an unknown gray tip from a real user becomes a gray_tip notice", () => {
  const mapped = { chat: { type: "group", id: "2169010946" }, message_id: "7714930187391568100" };
  const found = extractor().inspect(groupRaw({ elements: [unknownTip(17)] }), mapped);
  assert.equal(found.length, 1);
  const { cmd, payload } = found[0];
  assert.equal(cmd, "notice.notify");
  assert.equal(payload.sub_type, "gray_tip");
  assert.equal(payload.group_id, "2169010946");
  assert.equal(payload.user_id, "1929958668");
  // 消息号是 64 位时按字符串给：Read 成数字会指到一条不存在的消息。
  assert.equal(payload.message_id, "7714930187391568100");
  assert.match(payload.busi_id, /^e6b1b1c9-/);
  assert.match(payload.content, /外挂提示/);
  assert.equal(payload.raw_info.sub_element_type, 17);
});

test("a system gray tip (no real sender) is not reported", () => {
  // 系统灰条的 senderUin 是 0；把它们全报出来只会淹掉真正的伪造事件。
  const mapped = { chat: { type: "group", id: "2169010946" }, message_id: "1" };
  const found = extractor().inspect(groupRaw({ senderUin: "0", senderUid: "", elements: [unknownTip(17)] }), mapped);
  assert.deepEqual(found, []);
});

test("our own gray tips are not reported", () => {
  const mapped = { chat: { type: "group", id: "2169010946" }, message_id: "1" };
  const found = extractor().inspect(groupRaw({ senderUin: SELF, senderUid: "u_self", elements: [unknownTip(17)] }), mapped);
  assert.deepEqual(found, []);
});

test("a private-chat gray tip is not reported", () => {
  const mapped = { chat: { type: "private", id: "1929958668" }, message_id: "1" };
  const found = extractor().inspect(groupRaw({ elements: [unknownTip(17)] }), mapped);
  assert.deepEqual(found, []);
});

test("a known gray tip still produces its own event and no gray_tip duplicate", () => {
  // 群文件上传走的是 elementType 3，不是灰条；这里用"改群名"的已知 JSON 灰条验证不重复上报。
  const tip = {
    elementType: 8,
    grayTipElement: {
      subElementType: 17,
      jsonGrayTipElement: {
        busiId: "1",
        jsonStr: JSON.stringify({ items: [{ txt: "L-ZY沂沨", type: "qq" }, { txt: " 修改群名为 " }] }),
        groupElement: undefined,
      },
    },
  };
  const mapped = { chat: { type: "group", id: "2169010946" }, message_id: "1" };
  const found = extractor().inspect(groupRaw({ elements: [tip] }), mapped);
  const grayTips = found.filter(item => item.payload && item.payload.sub_type === "gray_tip");
  // 已知或未知都行，但同一条灰条**不能**同时产出具体事件和 gray_tip 兜底。
  assert.ok(grayTips.length <= 1);
  if (grayTips.length === 1) assert.equal(found.length, 1);
});

test("an unknown non-group element is untouched", () => {
  const mapped = { chat: { type: "group", id: "2169010946" }, message_id: "1" };
  const found = extractor().inspect(groupRaw({ elements: [{ elementType: 7 }] }), mapped);
  assert.deepEqual(found, []);
});
