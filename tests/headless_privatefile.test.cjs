// 私聊文件下载地址：OIDB 0xE37_1200 的请求编码与地址拼装。
//
// 这一组测试守的是"字段号别被截断"和"派发的是 1200 不是 800"这两件事——前者曾经让请求在
// 服务端看来是坏包，后者让这个能力长期表现为"布局未知"。

const test = require('node:test');
const assert = require('node:assert/strict');

const {
  CMD_NUMBER,
  SUB_COMMAND,
  DOWNLOAD_SUB_COMMAND,
  encodeDownloadRequest,
  decodeFields,
  buildPrivateFileUrl,
  getPrivateFileUrl,
} = require('../src/qsick/headless_privatefile.cjs');

test('the download sub-command is 1200, not the probe 800', () => {
  assert.equal(CMD_NUMBER, 0xe37);
  assert.equal(DOWNLOAD_SUB_COMMAND, 1200);
  assert.equal(SUB_COMMAND, 800);
});

test('the request keeps every field number intact, including three-digit ones', () => {
  // 字段号 > 15 时，tag 必须写成多字节 varint。旧 Writer 只写一个字节：101 变 5、99999 变 79，
  // 服务端只会回"包体不成立"，看起来像布局未知。
  const body = encodeDownloadRequest({ receiverUid: 'u_abc123', fileUuid: '/uuid-x', fileHash: 'md5x' });
  const top = decodeFields(body);
  assert.deepEqual([...top.keys()].sort((a, b) => a - b), [1, 2, 14, 101, 102, 200, 99999]);
  assert.equal(top.get(1)[0], 1200);
  assert.equal(top.get(2)[0], 1);
  assert.equal(top.get(101)[0], 3);
  assert.equal(top.get(102)[0], 103);
  assert.equal(top.get(200)[0], 1);
  assert.equal(top.get(99999)[0].toString('hex'), 'c0852c01');
});

test('the business body carries uid, uuid, type, hash and t2', () => {
  const body = encodeDownloadRequest({ receiverUid: 'u_abc123', fileUuid: '/uuid-x', fileHash: 'md5x' });
  const inner = decodeFields(decodeFields(body).get(14)[0]);
  assert.deepEqual([...inner.keys()].sort((a, b) => a - b), [10, 20, 30, 60, 601]);
  assert.equal(inner.get(10)[0].toString(), 'u_abc123');
  assert.equal(inner.get(20)[0].toString(), '/uuid-x');
  assert.equal(inner.get(30)[0], 2);
  assert.equal(inner.get(60)[0].toString(), 'md5x');
  assert.equal(inner.get(601)[0], 0);
});

test('an empty hash still encodes the field so the server sees a complete body', () => {
  const body = encodeDownloadRequest({ receiverUid: 'u_a', fileUuid: '/x', fileHash: '' });
  const inner = decodeFields(decodeFields(body).get(14)[0]);
  assert.ok(inner.has(60));
});

test('a NapCat-shaped url is rebuilt as http://host:port + path', () => {
  // The reference implementation: `http://${server}:${port}${url.slice(8)}&isthumb=0`
  const built = buildPrivateFileUrl({ server: '1.2.3.4', port: 8080, rawUrl: 'https:///ftn_handler/abc?x=1' });
  assert.equal(built.url, 'http://1.2.3.4:8080/ftn_handler/abc?x=1&isthumb=0');
  assert.equal(built.via, 'napcat-expression');
});

test('an already absolute url is used as-is instead of being sliced blindly', () => {
  const built = buildPrivateFileUrl({ server: '1.2.3.4', port: 8080, rawUrl: 'https://h/abc?x=1' });
  assert.equal(built.url, 'https://h/abc?x=1&isthumb=0');
  assert.equal(built.via, 'absolute');
});

test('no host and no absolute url yields no url rather than a fake one', () => {
  assert.equal(buildPrivateFileUrl({ server: '', port: 0, rawUrl: '/abc' }).url, '');
});

test('an unverified peer uid is refused before anything is sent', async () => {
  let sent = 0;
  const service = { async sendSsoCmdReqByContend() { sent += 1; return {}; } };
  const result = await getPrivateFileUrl(() => service, {
    receiverUid: '12345', fileUuid: '/x', fileHash: 'h',
  });
  assert.equal(result.ok, false);
  assert.match(result.note, /u_/);
  assert.equal(sent, 0, '不该发请求');
});

test('a full reply is parsed into a downloadable url', async () => {
  // 造一份与参考实现 proto 完全同形的响应体（信封已由 OIDB 层解开）：
  //   body { 14: 业务主体 }；业务 { 20: state, 30: result }；result { 20: server, 40: port, 50: url }
  const varint = (v) => {
    const bytes = [];
    let n = v;
    while (n >= 0x80) { bytes.push((n & 0x7f) | 0x80); n = Math.floor(n / 128); }
    bytes.push(n);
    return Buffer.from(bytes);
  };
  const tag = (field, wire) => varint(field * 8 + wire);
  const str = (field, value) => {
    const body = Buffer.from(String(value), 'utf8');
    return Buffer.concat([tag(field, 2), varint(body.length), body]);
  };
  const num = (field, value) => Buffer.concat([tag(field, 0), varint(value)]);
  const nest = (field, ...parts) => {
    const body = Buffer.concat(parts);
    return Buffer.concat([tag(field, 2), varint(body.length), body]);
  };

  const result = nest(
    30,
    str(20, 'gzc-download.ftn.qq.com'),
    num(40, 80),
    str(50, 'https:///ftn_handler/abc?fname=a.png'),
  );
  // 业务主体 = { 20: state, 30: result }；外层 body 只有一处 14 指向它。
  const biz = Buffer.concat([str(20, 'ok'), result]);
  const envelopeBody = nest(14, biz);

  const sent = [];
  const sendEnvelope = async (cmd, subCmd, body, reserved) => {
    sent.push({ cmd, subCmd, body, reserved });
    return { errorCode: 0, errorMsg: '', body: envelopeBody };
  };

  const reply = await getPrivateFileUrl(sendEnvelope, {
    receiverUid: 'u_abc123', fileUuid: '/uuid-x', fileHash: 'h',
  });
  assert.equal(reply.ok, true);
  assert.equal(reply.server, 'gzc-download.ftn.qq.com');
  assert.equal(reply.port, 80);
  assert.equal(reply.state, 'ok');
  assert.equal(reply.url, 'http://gzc-download.ftn.qq.com:80/ftn_handler/abc?fname=a.png&isthumb=0');
  // 派发的是 0xE37_1200，且 isReserved = 0（参考实现的 isUid=false）
  assert.equal(sent[0].cmd, 0xe37);
  assert.equal(sent[0].subCmd, 1200);
  assert.equal(sent[0].reserved, 0);
});

test('a reply without a result block reports evidence, not a url', async () => {
  const varint = (v) => {
    const bytes = [];
    let n = v;
    while (n >= 0x80) { bytes.push((n & 0x7f) | 0x80); n = Math.floor(n / 128); }
    bytes.push(n);
    return Buffer.from(bytes);
  };
  const tag = (field, wire) => varint(field * 8 + wire);
  const str = (field, value) => {
    const body = Buffer.from(String(value), 'utf8');
    return Buffer.concat([tag(field, 2), varint(body.length), body]);
  };
  const nest = (field, ...parts) => {
    const body = Buffer.concat(parts);
    return Buffer.concat([tag(field, 2), varint(body.length), body]);
  };

  // 业务主体里只有 20=state，没有 30=result
  const biz = str(20, 'bad');
  const sendEnvelope = async () => ({ errorCode: 0, errorMsg: '', body: nest(14, biz) });

  const result = await getPrivateFileUrl(sendEnvelope, {
    receiverUid: 'u_abc', fileUuid: '/x', fileHash: 'h',
  });
  assert.equal(result.ok, false);
  assert.equal(result.url, '');
  assert.equal(result.state, 'bad');
});

test('a refused envelope is reported with its error code', async () => {
  const sendEnvelope = async () => ({ errorCode: 253, errorMsg: 'invalid pkg', body: Buffer.alloc(0) });
  const result = await getPrivateFileUrl(sendEnvelope, {
    receiverUid: 'u_abc', fileUuid: '/x', fileHash: 'h',
  });
  assert.equal(result.ok, false);
  assert.equal(result.error_code, 253);
  assert.match(result.error_msg, /invalid pkg/);
});

test('a sender that throws is reported, not propagated', async () => {
  const sendEnvelope = async () => { throw new Error('hook unavailable'); };
  const result = await getPrivateFileUrl(sendEnvelope, {
    receiverUid: 'u_abc', fileUuid: '/x', fileHash: 'h',
  });
  assert.equal(result.ok, false);
  assert.match(result.note, /hook unavailable/);
});
