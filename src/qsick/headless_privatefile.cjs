// Private (C2C) file download URL.
//
// ## 结论（2026-11-30）：正确的命令是 0xE37_**1200**，不是 0xE37_800
//
// 这个模块长时间只有一个探针，理由是"0xE37_800 的请求布局未知"。探针本身没错，错的是子命令：
// NapCat 的私聊取地址走另一个子命令，布局在它的 proto 里是写全的。
//
//   请求  OidbSvcTrpcTcp.0xE37_1200（trpc 风格），信封 field12 = 0（isUid=false）
//     主体 { 1: subCommand=1200, 2: 1, 14: body, 101: 3, 102: 103, 200: 1,
//            99999: c0 85 2c 01 }
//       body { 10: receiverUid, 20: fileUuid, 30: type=2, 60: fileHash, 601: t2=0 }
//   响应  body(14) → { 1: command, 2: subCommand, 14: { 10, 20: state, 30: result, 40: metadata },
//                      50 }
//       result { 20: server, 40: port, 50: url, 60: additionalServer, 80: ssoPort, 90: ssoUrl }
//
// 依据：`napcat-core/packet/transformer/highway/DownloadPrivateFile.ts`（build）、
// `packet/transformer/proto/oidb/Oidb.0xE37_1200.ts`（字段号）、
// `packet/context/operationContext.ts:272`（URL 拼法：
// `http://${server}:${port}${url.slice(8)}&isthumb=0`）。`fileHash` 取元素的 `file10MMd5`
// （`napcat-onebot/api/msg.ts:184`），不是 `fileMd5`/`md5HexStr`。
//
// ## `receiverUid` 是自己，不是对方（实测，与 NapCat 的调用处不同）
//
// NapCat 调用处传的是 `msg.peerUid`，但那三处命名都指向"自己"：proto 字段 `receiverUid`、
// build 参数 `selfUid`、operation 参数 `self_id`。实测（2026-11-30，QQ 9.9.33-52230）：
//
//   对方 uid  -> result=24 请求超时（5 s 以上仍不回），两条文件都一样
//   自己 uid  -> 390–440 ms 回 state=ok，server/port/url 齐全
//               拼出的地址 HTTP 200、1324800 字节，与元素的 file_size 完全一致
//
// 所以这里是"自己"。照 NapCat 的调用处改成对方会重新变成一个永远超时的问题。
//
// ## 0xE37_800 的历史记录（保留，它解释了为什么以前一直不通）
//
// Report 15 只说"私聊文件是 0xE37_800、需要 md5、URL 来自 result.server/port/url、scheme 是
// http://、额外参数 &isthumb=0"，没给请求字段号（原文标注"本次未展开"）。探针据此试了几套布局：
//
//   body (uin, appId=7, busId=102, uuid)       -> errorCode 253 "invalid pkg and decode req failed"
//   + md5 作为 field 5（字符串或裸字节）        -> 253
//   用 peer uid 替代 uin，多种排布              -> 154 "time out"
//
// 当时把 253/154 读成"还差一个字段"，实际是**子命令不对**。探针留在这里只为诊断。
//
// ## 为什么仍然返回证据
//
// 拼错的地址会把失败从"这里报错"挪到"下载时 404"，更难查。所以 `getPrivateFileUrl` 把
// server/port/原始 url/hex 一并返回，并在交出去之前先做一次可解析性检查。

'use strict';

const APP_ID = 7;
const BUS_ID = 102;
const CMD_NUMBER = 0xe37;
//: 旧探针用的子命令；保留以便对照，不再是取地址的路径。
const SUB_COMMAND = 800;
//: 私聊文件下载地址真正的子命令（NapCat `DownloadPrivateFile`）。
const DOWNLOAD_SUB_COMMAND = 1200;

//: 请求主体末尾那 4 个字节。NapCat 原样带着它们（`field99999`），去掉服务端会拒包。
const TRAILER = Buffer.from([0xc0, 0x85, 0x2c, 0x01]);

// Minimal protobuf writer: only the two wire types this request needs.
//
// 注意 tag 本身也是 varint。以前的写法 `Buffer.from([(field << 3) | 0, ...])` 只写一个字节，
// 字段号 > 15 就会被截断——101 变成 5、99999 变成 79，服务端只会回一句"包体不成立"。字段号
// 小的探针看不出这个问题，而 0xE37_1200 恰好用到 101/102/200/601/99999。
class Writer {
  constructor() {
    this.parts = [];
  }

  _varintValue(value) {
    const bytes = [];
    let v = Number(value);
    if (!Number.isSafeInteger(v) || v < 0) throw new TypeError(`varint value ${value} is not a safe integer`);
    while (v >= 0x80) {
      bytes.push((v & 0x7f) | 0x80);
      v = Math.floor(v / 128);
    }
    bytes.push(v);
    return Buffer.from(bytes);
  }

  varint(field, value) {
    this.parts.push(this._varintValue((Number(field) * 8) | 0), this._varintValue(value));
    return this;
  }

  bytes(field, buffer) {
    const body = Buffer.isBuffer(buffer) ? buffer : Buffer.from(String(buffer), 'utf8');
    this.parts.push(this._varintValue((Number(field) * 8) | 2), this._varintValue(body.length), body);
    return this;
  }

  message(field, writer) {
    return this.bytes(field, writer.toBuffer());
  }

  toBuffer() {
    return Buffer.concat(this.parts);
  }
}

// Reads enough protobuf to list what came back: field number, wire type and a printable value.
//
// Deliberately tolerant. The point is to learn the real layout from one real response, so an
// unexpected wire type is reported rather than thrown -- refusing to describe a response is what
// would leave the next session as blind as this one.
function describe(buffer) {
  const fields = [];
  let offset = 0;
  const readVarint = () => {
    let result = 0;
    let shift = 1;
    while (offset < buffer.length) {
      const byte = buffer[offset++];
      result += (byte & 0x7f) * shift;
      if ((byte & 0x80) === 0) return result;
      shift *= 128;
      if (shift > Number.MAX_SAFE_INTEGER) break;
    }
    throw new RangeError('varint ran past the end of the buffer');
  };
  while (offset < buffer.length) {
    let tag;
    try {
      tag = readVarint();
    } catch (error) {
      fields.push({ error: String((error && error.message) || error) });
      break;
    }
    const field = Math.floor(tag / 8);
    const wire = tag % 8;
    try {
      if (wire === 0) {
        fields.push({ field, wire, value: readVarint() });
      } else if (wire === 2) {
        const length = readVarint();
        const slice = buffer.subarray(offset, offset + length);
        offset += length;
        const asText = slice.toString('utf8');
        // A host or path is printable ASCII; binary is summarised as hex so nothing is invented.
        const printable = /^[\x20-\x7e]*$/.test(asText);
        fields.push({
          field,
          wire,
          length,
          text: printable ? asText : undefined,
          hex: printable ? undefined : slice.toString('hex').slice(0, 120),
        });
      } else if (wire === 5) {
        fields.push({ field, wire, value: buffer.readUInt32LE(offset) });
        offset += 4;
      } else if (wire === 1) {
        fields.push({ field, wire, hex: buffer.subarray(offset, offset + 8).toString('hex') });
        offset += 8;
      } else {
        fields.push({ field, wire, unsupported: true });
        break;
      }
    } catch (error) {
      fields.push({ field, wire, error: String((error && error.message) || error) });
      break;
    }
  }
  return fields;
}

function encodeBody({ peerUin, fileUuid, fileHash, isSelfSend }) {
  // 探针用的布局（子命令 800）。保留原样：它的价值是"同一通道下另一个子命令怎么答"，
  // 改它就没法对照了。
  //
  //   1: peer uin        (who the conversation is with)
  //   2: app id          7
  //   3: business id     102
  //   4: file uuid       the identifier a received file element carries
  //   5: md5             required for C2C and not for groups (report 15)
  //   6: is self send    whether we sent it
  const inner = new Writer()
    .varint(1, peerUin)
    .varint(2, APP_ID)
    .varint(3, BUS_ID)
    .bytes(4, String(fileUuid));
  if (fileHash) inner.bytes(5, Buffer.from(String(fileHash), 'utf8'));
  if (isSelfSend) inner.varint(6, 1);
  return inner.toBuffer();
}

// OIDB envelope. Field map per OidbSvcTrpcTcpBase: 1 command, 2 subCommand, 4 body, 12 reserved.
//
// `reserved`（field 12）是 `isReserved`/isUid 标志；不传时保持探针原来的 1。
function encodeEnvelope(body, reserved) {
  return new Writer()
    .varint(1, CMD_NUMBER)
    .varint(2, SUB_COMMAND)
    .bytes(4, body)
    .varint(12, reserved === undefined ? 1 : reserved)
    .toBuffer();
}

function commandNames() {
  // Measured once already for a different op (headless_oidb.cjs): the trpc style routes and the
  // plain style does not, on this build. Both are probed so the answer is a measurement, not a
  // recollection.
  return [
    `OidbSvcTrpcTcp.0x${CMD_NUMBER.toString(16)}_${SUB_COMMAND}`,
    `OidbSvc.0x${CMD_NUMBER.toString(16)}_${SUB_COMMAND}`,
  ];
}

/** 0xE37_1200 的请求主体（信封里的 field 4）。 */
function encodeDownloadRequest({ receiverUid, fileUuid, fileHash }) {
  const inner = new Writer()
    .bytes(10, String(receiverUid || ''))
    .bytes(20, String(fileUuid || ''))
    .varint(30, 2)                       // type: 2 —— NapCat 固定传 2
    .bytes(60, String(fileHash || ''))   // fileHash = 元素的 file10MMd5
    .varint(601, 0);                     // t2: 0
  return new Writer()
    .varint(1, DOWNLOAD_SUB_COMMAND)
    .varint(2, 1)
    .message(14, inner)
    .varint(101, 3)
    .varint(102, 103)
    .varint(200, 1)
    .bytes(99999, TRAILER)
    .toBuffer();
}

/** 极简 protobuf 读取：{field: [值]}，wire type 2 的值保持 Buffer。 */
function decodeFields(buffer) {
  const map = new Map();
  let offset = 0;
  const readVarint = () => {
    let result = 0;
    let shift = 1;
    while (offset < buffer.length) {
      const byte = buffer[offset++];
      result += (byte & 0x7f) * shift;
      if ((byte & 0x80) === 0) return result;
      shift *= 128;
    }
    throw new RangeError('varint ran past the end of the buffer');
  };
  while (offset < buffer.length) {
    const tag = readVarint();
    const field = Math.floor(tag / 8);
    const wire = tag % 8;
    let value;
    if (wire === 0) {
      value = readVarint();
    } else if (wire === 2) {
      const length = readVarint();
      value = buffer.subarray(offset, offset + length);
      offset += length;
    } else if (wire === 5) {
      value = buffer.readUInt32LE(offset);
      offset += 4;
    } else if (wire === 1) {
      value = buffer.subarray(offset, offset + 8);
      offset += 8;
    } else {
      break;
    }
    if (!map.has(field)) map.set(field, []);
    map.get(field).push(value);
  }
  return map;
}

const firstOf = (map, field) => (map.get(field) || [])[0];
const textOf = (value) => (Buffer.isBuffer(value) ? value.toString('utf8') : '');

/**
 * 把 server/port/url 拼成可以下载的地址。
 *
 * NapCat 的写法是 `http://${server}:${port}${url.slice(8)}&isthumb=0`——硬砍 8 个字符，前提是
 * 服务端给的 `url` 以 scheme 开头（`https://` 正好 8 个字符）且剩下部分以 `/` 起头。这个前提
 * 没写在任何文档里，所以这里先看返回值是否本来就是完整地址：是就用它（只补 `&isthumb=0`），
 * 不是再按 NapCat 的写法拼。两条路都留痕（`via`），免得下次又靠猜。
 */
function buildPrivateFileUrl({ server, port, rawUrl }) {
  const raw = String(rawUrl || '');
  const absolute = /^https?:\/\/[^\s/]+/i.test(raw);
  if (absolute) {
    const joiner = raw.includes('?') ? '&' : '?';
    const url = /(?:^|[?&])isthumb=/.test(raw) ? raw : `${raw}${joiner}isthumb=0`;
    return { url, via: 'absolute' };
  }
  if (!server || !port) return { url: '', via: 'missing-host' };
  return { url: `http://${server}:${port}${raw.slice(8)}&isthumb=0`, via: 'napcat-expression' };
}

/**
 * 取私聊文件的下载地址。
 *
 * @param {(command: number, subCommand: number, body: Buffer, reserved: number) => Promise<object>}
 *   sendEnvelope 发一个 OIDB 请求，返回**已解开信封**的 `{errorCode, errorMsg, body}`。
 *   由调用方注入，因为"怎么发"是有讲究的：必须走 `sendOidbRaw`（它装 napi2native 钩子）。
 *   直接 `sendSsoCmdReqByContend` 会让客户端把 Buffer 参数弄坏，服务端收到一个解析不了的包，
 *   回 `invalid pkg and decode req failed` —— 这正是这条路以前一直失败的另一半原因。
 * @param {object} options `{ receiverUid, fileUuid, fileHash }`。
 * @returns {Promise<object>} `{ ok, url, via, server, port, raw_url, state, error_code, hex, note }`
 */
async function getPrivateFileUrl(sendEnvelope, options = {}) {
  if (typeof sendEnvelope !== 'function') {
    return { ok: false, url: '', note: 'no OIDB sender was supplied' };
  }
  const receiverUid = String(options.receiverUid || '');
  if (!/^u_[A-Za-z0-9_-]+$/.test(receiverUid)) {
    return { ok: false, url: '', note: 'receiverUid must be the logged-in account\'s own u_ uid' };
  }
  const fileUuid = String(options.fileUuid || '');
  if (!fileUuid) return { ok: false, url: '', note: 'fileUuid is required' };

  const body = encodeDownloadRequest({
    receiverUid,
    fileUuid,
    fileHash: options.fileHash,
  });

  let envelope;
  try {
    // acidify's GetPrivateFileDownloadUrl is OidbService(..., true);
    // the envelope carries reserved=1. 145 comes back with 0 on this build.
    envelope = await sendEnvelope(CMD_NUMBER, DOWNLOAD_SUB_COMMAND, body, 1);
  } catch (error) {
    return { ok: false, url: '', note: String((error && error.message) || error).slice(0, 300) };
  }
  const errorCode = Number((envelope && envelope.errorCode) ?? 0);
  const errorMsg = String((envelope && envelope.errorMsg) || '');
  const envelopeBody = envelope && envelope.body;
  if (errorCode !== 0 || !Buffer.isBuffer(envelopeBody)) {
    return { ok: false, url: '', error_code: errorCode, error_msg: errorMsg,
      note: 'oidb refused the request' };
  }

  // 内层：14 = 业务主体，30 = result。
  const inner = decodeFields(envelopeBody);
  const biz = firstOf(inner, 14);
  if (!Buffer.isBuffer(biz)) {
    return { ok: false, url: '', error_code: errorCode, note: 'reply had no business body' };
  }
  const bizMap = decodeFields(biz);
  const state = textOf(firstOf(bizMap, 20));
  const resultBuffer = firstOf(bizMap, 30);
  if (!Buffer.isBuffer(resultBuffer)) {
    return { ok: false, url: '', state, note: 'reply had no result block' };
  }
  const result = decodeFields(resultBuffer);
  const server = textOf(firstOf(result, 20));
  const port = Number(firstOf(result, 40) ?? 0);
  const rawUrl = textOf(firstOf(result, 50));
  const { url, via } = buildPrivateFileUrl({ server, port, rawUrl });
  if (!url) {
    return { ok: false, url: '', state, server, port, raw_url: rawUrl,
      hex: resultBuffer.toString('hex').slice(0, 400), note: 'result carried no usable url' };
  }
  return {
    ok: true,
    url,
    via,
    server,
    port,
    raw_url: rawUrl,
    state,
    error_code: errorCode,
    hex: resultBuffer.toString('hex').slice(0, 400),
  };
}

/**
 * Ask the server for a private file's download URL and report what actually came back.
 *
 * Returns `{ routed, command, raw_hex, fields, note }`. `routed` is false when the client refused
 * the command outright -- that is a different answer from "routed but the body is unknown", and
 * conflating them is what makes a capability look broken when it is merely unmapped.
 *
 * 这是**诊断**入口，不是取地址的路径（取地址见 `getPrivateFileUrl`）。它的子命令是 800，
 * 那个命令不会回答下载地址；留着它是因为它能在换布局时给出服务端的原话。
 */
async function probePrivateFileUrl(getMsgService, options = {}) {
  const service = getMsgService();
  if (!service || typeof service.sendSsoCmdReqByContend !== 'function') {
    return { routed: false, command: '', fields: [], note: 'sendSsoCmdReqByContend is unavailable' };
  }
  const body = encodeEnvelope(encodeBody({
    peerUin: Number(options.peerUin),
    fileUuid: options.fileUuid,
    fileHash: options.fileHash,
    isSelfSend: Boolean(options.isSelfSend),
  }));
  const attempts = [];
  for (const command of commandNames()) {
    let response;
    try {
      response = await service.sendSsoCmdReqByContend(command, body);
    } catch (error) {
      attempts.push({ command, routed: false, note: String((error && error.message) || error).slice(0, 200) });
      continue;
    }
    // The answer's payload may be `rspbuffer`, `rsp`, a string, or absent entirely. Only an actual
    // buffer-ish value is used: falling back to the response object itself made `Buffer.from` throw
    // "The first argument must be of type string or an instance of Buffer ... Received an instance of
    // Object", which surfaced as a generic SERVICE_ERROR and hid the real answer (`result: 236`).
    const candidate = response && (response.rspbuffer ?? response.rsp);
    let buffer = Buffer.alloc(0);
    if (Buffer.isBuffer(candidate)) buffer = candidate;
    else if (typeof candidate === 'string') buffer = Buffer.from(candidate, 'latin1');
    else if (candidate instanceof Uint8Array) buffer = Buffer.from(candidate);
    attempts.push({
      command,
      routed: buffer.length > 0,
      status: response && response.result !== undefined ? response.result : undefined,
      message: response && response.errMsg ? String(response.errMsg).slice(0, 200) : undefined,
      raw_hex: buffer.toString('hex').slice(0, 2000),
      fields: buffer.length ? describe(buffer) : [],
    });
    if (buffer.length) break; // a routed answer is the one worth reading
  }
  const hit = attempts.find(item => item.routed) || attempts[0] || { routed: false };
  return {
    routed: Boolean(hit.routed),
    command: hit.command || '',
    raw_hex: hit.raw_hex || '',
    fields: hit.fields || [],
    attempts,
    note: hit.routed
      ? 'routed; the body layout is not mapped yet -- read `fields` to finish it'
      : 'not routed on this build; the request layout may be wrong, not the capability',
  };
}

module.exports = {
  CMD_NUMBER,
  SUB_COMMAND,
  DOWNLOAD_SUB_COMMAND,
  commandNames,
  encodeBody,
  encodeEnvelope,
  encodeDownloadRequest,
  decodeFields,
  buildPrivateFileUrl,
  getPrivateFileUrl,
  describe,
  probePrivateFileUrl,
};
