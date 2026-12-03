"use strict";

// 三个「声明已实现、载荷无 op」的动作补实之后的行为。
//
// 背景：`set_group_sign` / `modify_custom_face` / `fetch_ptt_text` 在 Python 侧一直是
// `PayloadAction` 空壳，`actions.json` 标 implemented，但载荷的 op 白名单（REQUIREMENTS）里
// 根本没有它们，请求在分发前就被 `Unsupported operation` 挡掉。这里钉住：白名单已进、
// 各自的原生调用形状正确、缺参时明确拒绝而不是静默成功。

const test = require("node:test");
const assert = require("node:assert");

const { createActionDispatcher, ActionError } = require("../src/qsick/headless_actions.cjs");

function fixture(services = {}, extra = {}) {
  const session = Object.fromEntries(Object.entries(services).map(([name, value]) => [`get${name}Service`, () => value]));
  return createActionDispatcher({ getSession: () => session, getIdentity: () => ({ uin: "123", nickname: "Alice" }), timeoutMs: 80, ...extra });
}
const rejects = (promise, code) => assert.rejects(promise, e => e instanceof ActionError && e.code === code);

test("the three ops are in the payload whitelist and report as supported", () => {
  const d = fixture({ Msg: { async modifyFavEmojiDesc() {}, async getMsgsByMsgId() {}, async translatePtt2Text() {} } });
  const operations = d.capabilities().operations;
  for (const op of ["set_group_sign", "modify_custom_face", "fetch_ptt_text"]) {
    assert.ok(op in operations, `${op} 不在 REQUIREMENTS 里`);
    assert.equal(operations[op].supported, true, `${op} 应报告 supported`);
  }
});

test("modify_custom_face calls modifyFavEmojiDesc with the four identifying fields", async () => {
  const calls = [];
  const d = fixture({ Msg: { async modifyFavEmojiDesc(items) { calls.push(items); return { result: 0 }; } } });
  const out = await d.execute("modify_custom_face", {
    emoji_id: 3, res_id: "3905548034_0_0_0_ABC_0_0", md5: "9990E1BE9FE9C9A11C675F72815AE4ED", desc: "新描述",
  });
  // 别名 set_custom_face_desc 必须走到同一个实现
  assert.deepEqual(calls, [[{
    emojiId: 3, resId: "3905548034_0_0_0_ABC_0_0",
    md5: "9990e1be9fe9c9a11c675f72815ae4ed", desc: "新描述",
  }]]);
  assert.equal(out.desc, "新描述");
});

test("modify_custom_face refuses to guess a missing description", async () => {
  let called = 0;
  const d = fixture({ Msg: { async modifyFavEmojiDesc() { called++; } } });
  // 缺 desc 不能当成「清空描述」——那是两种不同的意图。
  await rejects(d.execute("modify_custom_face", {
    emoji_id: 1, res_id: "r", md5: "9990e1be9fe9c9a11c675f72815ae4ed",
  }), "INVALID_PARAMS");
  // 显式空串才等于清空。
  await d.execute("modify_custom_face", {
    emoji_id: 1, res_id: "r", md5: "9990e1be9fe9c9a11c675f72815ae4ed", desc: "",
  });
  assert.equal(called, 1);
});

test("modify_custom_face rejects a malformed md5 instead of sending it", async () => {
  let called = 0;
  const d = fixture({ Msg: { async modifyFavEmojiDesc() { called++; } } });
  await rejects(d.execute("modify_custom_face", {
    emoji_id: 1, res_id: "r", md5: "not-a-md5", desc: "x",
  }), "INVALID_PARAMS");
  assert.equal(called, 0);
});

test("fetch_ptt_text reads the transcript back out of the message", async () => {
  const calls = [];
  const ptt = { elementType: 4, pttElement: { text: "" } };
  const d = fixture({
    Msg: {
      async getMsgsByMsgId(peer, ids) { calls.push(["get", peer, ids]); return { result: 0, msgList: [{ elements: [ptt] }] }; },
      async translatePtt2Text(msgId, peer, element) {
        calls.push(["translate", msgId, peer, element]);
        ptt.pttElement.text = "转写结果";
        return { result: 0 };
      },
    },
  }, {
    messageRefs: new Map([["9001", { peer: { chatType: 2, peerUid: "456" }, msgId: "9001" }]]),
  });
  const out = await d.execute("fetch_ptt_text", { message_id: 9001 });
  assert.equal(out.text, "转写结果");
  assert.equal(calls[0][0], "get");
  assert.equal(calls[1][0], "translate");
});

test("fetch_ptt_text uses a cached transcript without a second native call", async () => {
  let translated = 0;
  const d = fixture({
    Msg: {
      async getMsgsByMsgId() { return { result: 0, msgList: [{ elements: [{ elementType: 4, pttElement: { text: "已转写" } }] }] }; },
      async translatePtt2Text() { translated++; },
    },
  }, { messageRefs: new Map([["9002", { peer: { chatType: 2, peerUid: "456" }, msgId: "9002" }]]) });
  assert.equal((await d.execute("fetch_ptt_text", { message_id: 9002 })).text, "已转写");
  assert.equal(translated, 0);
});

test("fetch_ptt_text refuses a message it has never seen", async () => {
  const d = fixture({ Msg: {} }, { messageRefs: new Map() });
  await rejects(d.execute("fetch_ptt_text", { message_id: 9003 }), "NOT_FOUND");
});

test("fetch_ptt_text refuses a message without a voice element", async () => {
  const d = fixture({
    Msg: { async getMsgsByMsgId() { return { result: 0, msgList: [{ elements: [{ elementType: 1 }] }] }; } },
  }, { messageRefs: new Map([["9004", { peer: { chatType: 2, peerUid: "456" }, msgId: "9004" }]]) });
  await rejects(d.execute("fetch_ptt_text", { message_id: 9004 }), "NOT_FOUND");
});

test("set_group_sign builds the 0xEB7_1 body and reports the group", async () => {
  const sent = [];
  const d = fixture({ Msg: {} }, {
    loadModule(name) {
      if (name === "headless_groupfile.cjs") {
        return { async sendOidbRaw(factory, cmd, sub, body) { sent.push({ cmd, sub, body }); } };
      }
      return require(`../src/qsick/${name}`);
    },
  });
  const out = await d.execute("set_group_sign", { group_id: 456 });
  assert.equal(out.group_id, 456);  // 数字，与其它动作一致
  assert.equal(sent.length, 1);
  assert.equal(sent[0].cmd, 0xeb7);
  assert.equal(sent[0].sub, 1);
  // body: field 2 包着 {1 uin(123), 2 groupUin(456), 3 version(9.0.90)}
  // `OidbSvcTrpcTcp0XEB7 = { body: ProtoField(2, …) }` —— 少这层包装服务端回 100001。
  const hex = sent[0].body.toString("hex");
  const inner = Buffer.concat([
    Buffer.from([0x0a, 0x03]), Buffer.from("123", "utf8"),
    Buffer.from([0x12, 0x03]), Buffer.from("456", "utf8"),
    Buffer.from([0x1a, 0x06]), Buffer.from("9.0.90", "utf8"),
  ]);
  const expected = Buffer.concat([Buffer.from([0x12, inner.length]), inner]).toString("hex");
  assert.equal(hex, expected);
});

test("set_group_sign refuses without a group id", async () => {
  const d = fixture({ Msg: {} });
  await rejects(d.execute("set_group_sign", {}), "INVALID_PARAMS");
});
