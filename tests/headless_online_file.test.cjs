"use strict";

// 在线文件（QQ 的"在线文件"通道）载荷 op 的形状。
//
// NapCat 的五个动作全部落在 Msg 服务上（napcat-core/apis/online.ts）：
//   list    getOnlineFileMsgs(peer)
//   send    sendMsg('0', peer, [{elementType:23, fileElement:{fileName,filePath,fileSize}}], new Map())
//   receive getRichMediaElement({msgId, peerUid, chatType:1, elementId, downSourceType:1, downloadType:1})
//   refuse  refuseGetRichMediaElement(同一形状)
//   cancel  cancelSendMsg(peer, msgId)
// 这里钉住：白名单已进、peer 用 uid 而不是号码、拒收/接收的参数形状、以及发送的确认路径。

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { createActionDispatcher, ActionError } = require("../src/qsick/headless_actions.cjs");

const UID = "u_peer123";

function fixture(services = {}, extra = {}) {
  const profile = {
    getUidByUin: () => new Map([["123", UID]]),
  };
  const session = {
    getProfileService: () => profile,
    ...Object.fromEntries(Object.entries(services).map(([name, value]) => [`get${name}Service`, () => value])),
  };
  return createActionDispatcher({
    getSession: () => session,
    getIdentity: () => ({ uin: "123", nickname: "Alice" }),
    timeoutMs: 8000,
    ...extra,
  });
}

const rejects = (promise, code) =>
  assert.rejects(promise, error => error instanceof ActionError && error.code === code);

const fileMessage = () => ({
  msgList: [{
    msgId: "7001",
    msgSeq: "12",
    msgTime: "1796300000",
    senderUid: UID,
    elements: [
      { elementType: 23, elementId: "e1", fileElement: { fileName: "a.zip", fileSize: "12", filePath: "" } },
      { elementType: 30, elementId: "e2", fileElement: { fileName: "dir", fileSize: "0" } },
      { elementType: 1, textElement: { content: "提示条" } },
    ],
  }],
});

test("the five online-file ops are in the payload whitelist", () => {
  const d = fixture({
    Msg: {
      async getOnlineFileMsgs() { return { msgList: [] }; },
      async sendMsg() {},
      async getRichMediaElement() {},
      async refuseGetRichMediaElement() {},
      async cancelSendMsg() {},
    },
  });
  const operations = d.capabilities().operations;
  for (const op of ["online_file.list", "online_file.send", "online_file.receive",
    "online_file.refuse", "online_file.cancel"]) {
    assert.ok(op in operations, `${op} 不在 REQUIREMENTS 里`);
    assert.equal(operations[op].supported, true, `${op} 应报告 supported`);
  }
});

test("online_file.list describes only file/folder elements and uses the uid peer", async () => {
  const calls = [];
  const d = fixture({
    Msg: { async getOnlineFileMsgs(peer) { calls.push(peer); return fileMessage(); } },
  });
  const out = await d.execute("online_file.list", { user_id: 123 });
  assert.deepEqual(calls, [{ chatType: 1, peerUid: UID, guildId: "" }]);
  assert.equal(out.count, 1);
  assert.deepEqual(out.messages[0].elements, [
    { element_id: "e1", element_type: 23, is_dir: false, file_name: "a.zip", file_size: 12, file_path: "" },
    { element_id: "e2", element_type: 30, is_dir: true, file_name: "dir", file_size: 0, file_path: "" },
  ]);
});

test("online_file.refuse sends the rich-media refusal body NapCat uses", async () => {
  const calls = [];
  const d = fixture({
    Msg: { async refuseGetRichMediaElement(body) { calls.push(body); } },
  });
  const out = await d.execute("online_file.refuse", { user_id: 123, msg_id: "7001", element_id: "e1", force: true });
  assert.deepEqual(calls, [{
    msgId: "7001", peerUid: UID, chatType: 1, elementId: "e1", downloadType: 1, downSourceType: 1,
  }]);
  assert.equal(out.refused, true);
});

test("online_file.receive reports the path the client hands back", async () => {
  const calls = [];
  const d = fixture({
    Msg: { async getRichMediaElement(body) { calls.push(body); return { filePath: "/tmp/a.zip" }; } },
  });
  const out = await d.execute("online_file.receive", { user_id: 123, msg_id: "7001", element_id: "e1", force: true });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].msgId, "7001");
  assert.equal(out.accepted, true);
  assert.equal(out.path, "/tmp/a.zip");
});

test("online_file.cancel calls cancelSendMsg with peer and message id", async () => {
  const calls = [];
  const d = fixture({
    Msg: { async cancelSendMsg(peer, msgId) { calls.push([peer, msgId]); } },
  });
  const out = await d.execute("online_file.cancel", { user_id: 123, msg_id: "7001", force: true });
  assert.deepEqual(calls, [[{ chatType: 1, peerUid: UID, guildId: "" }, "7001"]]);
  assert.equal(out.cancelled, true);
});

test("online_file.send posts an elementType 23 element and confirms by polling", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qsick-online-"));
  const file = path.join(dir, "upload.zip");
  fs.writeFileSync(file, "hello");
  const sent = [];
  // 会话对象必须是同一个引用：分发器用 `session() !== s` 判断会话是否换过。
  const session = {
    getProfileService: () => ({ getUidByUin: () => new Map([["123", UID]]) }),
    getMsgService: () => ({
      sendMsg(...args) { sent.push(args); },
      async getOnlineFileMsgs() {
        return {
          msgList: [{
            msgId: "8001",
            elements: [{
              elementType: 23,
              elementId: "e9",
              fileElement: { fileName: "upload.zip", fileSize: "5", filePath: file },
            }],
          }],
        };
      },
    }),
  };
  const d = createActionDispatcher({
    getSession: () => session,
    getIdentity: () => ({ uin: "123", nickname: "Alice" }),
    timeoutMs: 8000,
  });

  const out = await d.execute("online_file.send", { user_id: 123, file_path: file, force: true });
  assert.equal(sent.length, 1, "sendMsg 应被调用一次");
  const [msgType, peer, elements] = sent[0];
  assert.equal(msgType, "0");
  assert.deepEqual(peer, { chatType: 1, peerUid: UID, guildId: "" });
  assert.equal(elements[0].elementType, 23);
  assert.equal(elements[0].fileElement.fileName, "upload.zip");
  assert.equal(elements[0].fileElement.filePath, file);
  assert.equal(elements[0].fileElement.fileSize, "5");
  assert.equal(out.confirmed, true);
  assert.equal(out.message_id, "8001");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("online_file ops refuse when the peer uid cannot be resolved", async () => {
  const d = fixture({ Msg: { async getOnlineFileMsgs() { return { msgList: [] }; } } }, {
    getSession: () => ({
      getProfileService: () => ({ getUidByUin: () => new Map() }),
      getMsgService: () => ({ async getOnlineFileMsgs() { return { msgList: [] }; } }),
    }),
  });
  await rejects(d.execute("online_file.list", { user_id: 123 }), "UNSUPPORTED");
});


test("online_file.send refuses unless the caller opts in with force=true", async () => {
  // 实测：`sendMsg` 带 elementType 23 会把注入会话打挂（动作超时 + pipe 断开 + 会话不再服务）。
  // 所以普通调用必须在碰 sendMsg 之前就被挡住，只有显式 force=true 才真的发。
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qsick-online-"));
  const file = path.join(dir, "upload.zip");
  fs.writeFileSync(file, "hello");
  let called = 0;
  const session = {
    getProfileService: () => ({ getUidByUin: () => new Map([["123", UID]]) }),
    getMsgService: () => ({ sendMsg() { called += 1; } }),
  };
  const d = createActionDispatcher({ getSession: () => session, getIdentity: () => ({ uin: "123" }),
                                     timeoutMs: 3000 });
  await rejects(d.execute("online_file.send", { user_id: 123, file_path: file }), "UNSUPPORTED");
  assert.equal(called, 0, "sendMsg 不应被调用");
  fs.rmSync(dir, { recursive: true, force: true });
});


test("receive/refuse/cancel also require force after the crash", async () => {
  // send_online_file 在 2026-12-03 把 QQ 打崩（错误模块 qsick_pipe.dll），同族内核调用在
  // 实机验证之前不默认执行；这里钉住"不传 force 就拒绝，而且内核方法一次都不会被调用"。
  let calls = 0;
  const session = {
    getProfileService: () => ({ getUidByUin: () => new Map([["123", UID]]) }),
    getMsgService: () => ({
      async getRichMediaElement() { calls += 1; },
      async refuseGetRichMediaElement() { calls += 1; },
      async cancelSendMsg() { calls += 1; },
    }),
  };
  const d = createActionDispatcher({ getSession: () => session, getIdentity: () => ({ uin: "123" }),
                                     timeoutMs: 3000 });
  for (const [op, payload] of [
    ["online_file.receive", { user_id: 123, msg_id: "7001", element_id: "e1" }],
    ["online_file.refuse", { user_id: 123, msg_id: "7001", element_id: "e1" }],
    ["online_file.cancel", { user_id: 123, msg_id: "7001" }],
  ]) {
    await rejects(d.execute(op, payload), "UNSUPPORTED");
  }
  assert.equal(calls, 0, "内核方法不应被调用");
});


test("online_file.send can target a group with chatType 2", async () => {
  // NapCat 的 schema 只有 user_id，但 QQ 允许往群发在线文件：传 group_id 时 peer 用
  // {chatType: 2, peerUid: <群号>}，不需要 uid 解析。
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qsick-online-"));
  const file = path.join(dir, "group.zip");
  fs.writeFileSync(file, "hello");
  const sent = [];
  const session = {
    getProfileService: () => ({ getUidByUin: () => new Map() }),
    getMsgService: () => ({
      sendMsg(...args) { sent.push(args); },
      async getOnlineFileMsgs() {
        return { msgList: [{ msgId: "9001", elements: [{
          elementType: 23, elementId: "e1",
          fileElement: { fileName: "group.zip", fileSize: "5", filePath: file },
        }] }] };
      },
    }),
  };
  const d = createActionDispatcher({ getSession: () => session, getIdentity: () => ({ uin: "123" }),
                                     timeoutMs: 8000 });
  const out = await d.execute("online_file.send", { group_id: 1057604000, file_path: file, force: true });
  assert.equal(sent.length, 1);
  const [, peer, elements] = sent[0];
  assert.deepEqual(peer, { chatType: 2, peerUid: "1057604000", guildId: "" });
  assert.equal(elements[0].elementType, 23);
  assert.equal(out.group_id, 1057604000);
  // 群在线文件没有列表接口，发出即返回，confirmed 只能是 false（靠消息流的 onlinefile 段确认）。
  assert.equal(out.sent, true);
  assert.equal(out.confirmed, false);
  fs.rmSync(dir, { recursive: true, force: true });
});


test("online_file.list refuses groups with a clear message", async () => {
  let called = 0;
  const session = {
    getProfileService: () => ({ getUidByUin: () => new Map() }),
    getMsgService: () => ({ async getOnlineFileMsgs() { called += 1; return { msgList: [] }; } }),
  };
  const d = createActionDispatcher({ getSession: () => session, getIdentity: () => ({ uin: "123" }),
                                     timeoutMs: 3000 });
  await rejects(d.execute("online_file.list", { group_id: 1057604000 }), "UNSUPPORTED");
  assert.equal(called, 0, "群聊不该去调 getOnlineFileMsgs");
});
