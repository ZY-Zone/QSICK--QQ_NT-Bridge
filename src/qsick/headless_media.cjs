'use strict';
/*
 * Media preparation for outgoing picture/file elements.
 *
 * QQ does not expose a separate upload RPC for chat media: the native layer
 * uploads when `sendMsg` runs. All we must do is hand QQ a well-formed element
 * whose sourcePath points at a readable local file inside its rich-media tree.
 * Contract reference: the reference implementation createValidSendPicElement /
 * createValidSendFileElement, and the reference implementation uploadFile.
 *
 * This module performs real file I/O and native calls; callers must not pass
 * paths they cannot read.
 */
const fs = require('fs');
const fsp = require('fs/promises');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { ActionError } = require('./headless_actions.cjs');

const ElementType = Object.freeze({ PIC: 2, FILE: 3, PTT: 4, VIDEO: 5 });
const PicType = Object.freeze({ GIF: 2000, JPEG: 1000 });
const PicSubType = Object.freeze({ NORMAL: 0, STICKER: 1, HOT: 2 });
const PIC_SUB_TYPES = Object.freeze(Object.values(PicSubType));
const DEFAULT_MAX_BYTES = 100 * 1024 * 1024;
const HEAD_BYTES = 512 * 1024;

//: 语音转码用的 ffmpeg。默认取 PATH 上的 ffmpeg；`QSICK_FFMPEG` 可以指向自带 ntsilk 的构建
//: （参考实现发行版里就带一份，路径直接指过去即可）。
const FFMPEG = process.env.QSICK_FFMPEG || 'ffmpeg';
const FFPROBE = process.env.QSICK_FFPROBE || 'ffprobe';
//: 抽帧失败时的封面兜底：1x1 透明 PNG。没有封面 QQ 会拒发整条视频，宁可给张空白图。
const BLANK_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==',
  'base64');
const execFileAsync = require('util').promisify(require('child_process').execFile);
let silkEncoderSupport;

/**
 * 本地 ffmpeg 是否带 Tencent silk 编码器（`ntsilk_s16le`）。
 *
 * 标准 ffmpeg 没有这个编码器，只有腾讯那类定制构建才有；结果缓存一次，避免每条语音都探一遍。
 */
async function ffmpegHasSilkEncoder() {
  if (silkEncoderSupport !== undefined) return silkEncoderSupport;
  try {
    const { stdout } = await execFileAsync(FFMPEG, ['-hide_banner', '-encoders'], { timeout: 20000, windowsHide: true });
    silkEncoderSupport = /ntsilk_s16le/.test(String(stdout));
  } catch (_) {
    silkEncoderSupport = false;
  }
  return silkEncoderSupport;
}

const fail = (code, message, details = {}) => { throw new ActionError(code, message, details); };
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const isPathLike = value => typeof value === 'string' && /[\\/]/.test(value);

function stripFileUri(value) {
  if (typeof value !== 'string') return value;
  if (value.startsWith('file://')) {
    let rest = value.slice('file://'.length);
    if (/^\/[A-Za-z]:[\\/]/.test(rest)) rest = rest.slice(1);
    return decodeURIComponent(rest);
  }
  return value;
}

/** Read image dimensions from header bytes. Returns null when unrecognised. */
function imageSize(head) {
  if (!Buffer.isBuffer(head) || head.length < 10) return null;
  // PNG: 89 50 4E 47 ... IHDR width/height at 16..24, big endian.
  if (head.length >= 24 && head[0] === 0x89 && head.toString('ascii', 1, 4) === 'PNG') {
    return { width: head.readUInt32BE(16), height: head.readUInt32BE(20) };
  }
  // GIF: 'GIF8' + width/height little endian at 6..10.
  if (head.toString('ascii', 0, 4) === 'GIF8') {
    return { width: head.readUInt16LE(6), height: head.readUInt16LE(8) };
  }
  // WebP: RIFF....WEBP then VP8 / VP8L / VP8X chunk.
  if (head.length >= 30 && head.toString('ascii', 0, 4) === 'RIFF' && head.toString('ascii', 8, 12) === 'WEBP') {
    const chunk = head.toString('ascii', 12, 16);
    if (chunk === 'VP8 ') return { width: head.readUInt16LE(26) & 0x3fff, height: head.readUInt16LE(28) & 0x3fff };
    if (chunk === 'VP8L') {
      const bits = head.readUInt32LE(21);
      return { width: (bits & 0x3fff) + 1, height: ((bits >> 14) & 0x3fff) + 1 };
    }
    if (chunk === 'VP8X') {
      const width = 1 + (head[24] | (head[25] << 8) | (head[26] << 16));
      const height = 1 + (head[27] | (head[28] << 8) | (head[29] << 16));
      return { width, height };
    }
  }
  // JPEG: walk segments to a start-of-frame marker.
  if (head.length >= 4 && head[0] === 0xff && head[1] === 0xd8) {
    let offset = 2;
    while (offset + 9 < head.length) {
      if (head[offset] !== 0xff) { offset++; continue; }
      const marker = head[offset + 1];
      if (marker === 0xd8 || marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) { offset += 2; continue; }
      const length = head.readUInt16BE(offset + 2);
      if (length < 2) return null;
      const isSof = marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc;
      if (isSof) return { height: head.readUInt16BE(offset + 5), width: head.readUInt16BE(offset + 7) };
      offset += 2 + length;
    }
  }
  return null;
}

function picTypeFor(file) {
  const lower = file.toLowerCase();
  if (lower.endsWith('.gif')) return PicType.GIF;
  return PicType.JPEG;
}

function createMediaPreparer({ getSession, maxBytes = DEFAULT_MAX_BYTES } = {}) {
  if (typeof getSession !== 'function') throw new TypeError('getSession is required');
  const cleanup = new Set();
  let tempRoot = null;

  function tempDir() {
    if (!tempRoot) {
      tempRoot = path.join(os.tmpdir(), 'qsick-media-' + process.pid);
      fs.mkdirSync(tempRoot, { recursive: true });
    }
    return tempRoot;
  }

  /** Resolve an element's file reference to a readable absolute local path. */
  async function resolveLocalFile(data, index) {
    if (!object(data)) fail('INVALID_PARAMS', 'media element requires a data object', { index });
    let reference = data.path ?? data.file_path ?? data.file_id ?? data.file;
    if (typeof reference !== 'string' || !reference) {
      if (typeof data.base64 === 'string' && data.base64) {
        const payload = data.base64.startsWith('base64://') ? data.base64.slice('base64://'.length) : data.base64;
        const bytes = Buffer.from(payload, 'base64');
        if (!bytes.length) fail('INVALID_PARAMS', 'base64 payload decoded to zero bytes', { index });
        const target = path.join(tempDir(), crypto.randomUUID() + (typeof data.name === 'string' && path.extname(data.name) ? path.extname(data.name) : ''));
        await fsp.writeFile(target, bytes);
        cleanup.add(target);
        return { file: target, name: typeof data.name === 'string' ? data.name : path.basename(target), size: bytes.length };
      }
      fail('INVALID_PARAMS', 'media element requires path, file_id, file or base64', { index });
    }
    // An inline `base64://` payload arrives in `file`, not in `base64` -- that is the form OneBot clients
    // send (Yunzai's image segments, for one) and the reference implementation accepts it. It is data, not a path, so it has to be
    // decoded before anything stats it. Previously this fell through and produced
    // "Media file is not readable: <cwd>\base64:\9j\4AAQSkZJRg..." -- the decoder was never reached because
    // the string was non-empty and looked like a relative path.
    if (reference.startsWith('base64://')) {
      const bytes = Buffer.from(reference.slice('base64://'.length), 'base64');
      if (!bytes.length) fail('INVALID_PARAMS', 'base64 payload decoded to zero bytes', { index });
      const suffix = typeof data.name === 'string' && path.extname(data.name) ? path.extname(data.name) : '';
      const target = path.join(tempDir(), crypto.randomUUID() + suffix);
      await fsp.writeFile(target, bytes);
      cleanup.add(target);
      return { file: target, name: typeof data.name === 'string' ? data.name : path.basename(target), size: bytes.length };
    }
    const absolute = path.resolve(stripFileUri(reference));
    let stat;
    try { stat = await fsp.stat(absolute); }
    catch (_) { fail('NOT_FOUND', 'Media file is not readable: ' + absolute, { index, path: absolute }); }
    if (!stat.isFile()) fail('INVALID_PARAMS', 'Media reference is not a regular file: ' + absolute, { index, path: absolute });
    if (stat.size === 0) fail('INVALID_PARAMS', 'Media file is empty: ' + absolute, { index, path: absolute });
    if (stat.size > maxBytes) fail('INVALID_PARAMS', `Media file exceeds ${maxBytes} bytes`, { index, size: stat.size });
    const name = typeof data.name === 'string' && data.name ? data.name : path.basename(absolute);
    return { file: absolute, name, size: stat.size };
  }

  function md5Of(file) {
    return new Promise((resolve, reject) => {
      const hash = crypto.createHash('md5');
      const stream = fs.createReadStream(file);
      stream.on('data', chunk => hash.update(chunk));
      stream.on('error', reject);
      stream.on('end', () => resolve(hash.digest('hex')));
    });
  }

  async function readHead(file) {
    const handle = await fsp.open(file, 'r');
    try {
      const buffer = Buffer.alloc(HEAD_BYTES);
      const { bytesRead } = await handle.read(buffer, 0, HEAD_BYTES, 0);
      return buffer.subarray(0, bytesRead);
    } finally { await handle.close(); }
  }

  function msgService() {
    const session = getSession();
    if (!session) fail('NOT_READY', 'QQ message session is not ready');
    const service = session.getMsgService && session.getMsgService();
    if (!service || typeof service.getRichMediaFilePathForGuild !== 'function') {
      fail('UNSUPPORTED', 'QQNT rich-media path API is unavailable on this build');
    }
    return service;
  }

  /** Stage a copy inside QQ's own media tree (required for group transfers). */
  async function stage(service, source, md5, name, elementType, elementSubType) {
    const mediaPath = service.getRichMediaFilePathForGuild({
      md5HexStr: md5, fileName: name, elementType, elementSubType,
      thumbSize: 0, needCreate: true, downloadType: 1, file_uuid: ''
    });
    if (typeof mediaPath !== 'string' || !mediaPath) fail('INVALID_RESULT', 'QQNT did not return a rich-media path');
    await fsp.mkdir(path.dirname(mediaPath), { recursive: true });
    await fsp.copyFile(source, mediaPath);
    cleanup.add(mediaPath);
    return mediaPath;
  }

  async function prepareImage(data, context = {}, index = 0) {
    const resolved = await resolveLocalFile(data, index);
    const service = msgService();
    const md5 = await md5Of(resolved.file);
    const head = await readHead(resolved.file);
    const size = imageSize(head);
    // picSubType 决定接收端把它当"图片"还是"表情"：
    //   0 = 普通图片，1 = 表情（收藏表情/表情包），2 = 热图（QQ 侧另有含义）
    // 以前这里写死 NORMAL，所以收藏表情发出去是一张图片，动图也不再是表情——
    // 接收端没有任何依据把它渲染成表情。调用方明确要发表情时才允许改。
    //
    // 两个字段名都认：OneBot 标准段里叫 `sub_type`，WebUI 上传表单历史上用
    // `pic_sub_type`。只认其中一个，就等于其中一条链路悄悄退回普通图片。
    const requested = Number(data.sub_type !== undefined ? data.sub_type : data.pic_sub_type);
    const subType = PIC_SUB_TYPES.includes(requested) ? requested : PicSubType.NORMAL;
    const staged = await stage(service, resolved.file, md5, resolved.name, ElementType.PIC, subType);
    const picElement = {
      md5HexStr: md5,
      fileSize: String(resolved.size),
      picWidth: size ? size.width : 0,
      picHeight: size ? size.height : 0,
      fileName: resolved.name,
      sourcePath: staged,
      original: true,
      picType: picTypeFor(resolved.file),
      picSubType: subType,
      fileUuid: '',
      fileSubId: '',
      thumbFileSize: 0,
      summary: typeof data.summary === 'string' ? data.summary : ''
    };
    return { elementType: ElementType.PIC, elementId: '', picElement };
  }

  async function prepareFile(data, context = {}, index = 0) {
    const resolved = await resolveLocalFile(data, index);
    const service = msgService();
    const group = !context.peer || Number(context.peer.chatType) === 2;
    // Group files live in QQ's rich-media tree; C2C files are sent from the
    // original path (mirrors uploadFile(..., uploadGroupFile=false)).
    const sourcePath = group
      ? await stage(service, resolved.file, await md5Of(resolved.file), resolved.name, ElementType.FILE, 0)
      : resolved.file;
    return {
      elementType: ElementType.FILE,
      elementId: '',
      fileElement: {
        fileName: typeof data.name === 'string' && data.name ? data.name : resolved.name,
        folderId: typeof data.folder_id === 'string' ? data.folder_id : '',
        filePath: sourcePath,
        fileSize: String(resolved.size)
      }
    };
  }

  /**
   * 语音：把任意音频变成 QQ 认的 silk，再交给内核在 sendMsg 时上传。
   *
   * 和图片一样，内核没有独立的上传 RPC——`pttElement.filePath` 指向媒体树里的一份文件即可，
   * 发送时由 QQ 自己上传。区别在于**格式必须是 silk**，所以要先把输入转一遍：
   *
   *   1. 已经是 silk（`#!SILK_V3`）→ 原样使用（MaiBot 的 TTS 就属于这种，零转码）；
   *   2. ffmpeg 带 `ntsilk_s16le` 编码器 → 直接转（参考实现用的就是这条路，得是它那版 ffmpeg）；
   *   3. 都不满足 → 明确报错，而不是发出一条客户端放不出来的语音。
   *
   * 转码参数与参考实现的 `convertToNTSilkTct` 对齐：单声道、24kHz。
   */
  async function toSilk(source) {
    const head = await readHead(source);
    if (Buffer.isBuffer(head) && head.toString('latin1').includes('#!SILK')) return { path: source, converted: false };
    if (!(await ffmpegHasSilkEncoder())) {
      fail('MEDIA_UNSUPPORTED',
        'voice input is not silk and the local ffmpeg has no ntsilk_s16le encoder; '
        + 'send a .silk file, or use an ffmpeg build with Tencent silk (set QSICK_FFMPEG)',
        { source });
    }
    const dir = await fsp.mkdtemp(path.join(os.tmpdir(), 'qsick-silk-'));
    const out = path.join(dir, 'voice.silk');
    try {
      await execFileAsync(FFMPEG, [
        '-v', 'error', '-y', '-i', source, '-vn', '-ac', '1', '-ar', '24000',
        '-c:a', 'ntsilk_s16le', '-f', 'ntsilk_s16le', out,
      ], { timeout: 120000, windowsHide: true });
    } catch (error) {
      fail('MEDIA_UNSUPPORTED', `voice transcode failed: ${error && error.message ? error.message : error}`, { source });
    }
    cleanup.add(out);
    return { path: out, converted: true };
  }

  async function prepareRecord(data, context = {}, index = 0) {
    const resolved = await resolveLocalFile(data, index);
    const silk = await toSilk(resolved.file);
    const service = msgService();
    const md5 = await md5Of(silk.path);
    const size = (await fsp.stat(silk.path)).size;
    if (!size) fail('INVALID_MEDIA', 'voice file is empty', { index });
    // 名字统一成 .silk：沿用输入扩展名会让 QQ 侧的媒体树里出现一份"mp3 内容、silk 后缀"的怪文件。
    const name = path.basename(resolved.name).replace(/\.[^.]+$/, '') + '.silk';
    const staged = await stage(service, silk.path, md5, name, ElementType.PTT, 0);
    const asked = Number(data.duration);
    const duration = Number.isFinite(asked) && asked > 0 ? Math.round(asked) : silkDuration(size);
    return {
      elementType: ElementType.PTT,
      elementId: '',
      pttElement: {
        fileName: name,
        filePath: staged,
        md5HexStr: md5,
        fileSize: String(size),
        duration,
        formatType: 1,
        voiceType: 1,
        voiceChangeType: 0,
        canConvert2Text: true,
        // 波形只是客户端画进度用，参考实现也写死一组固定值。
        waveAmplitudes: [0, 18, 9, 23, 16, 17, 16, 15, 44, 17, 24, 20, 14, 15, 17],
        fileSubId: '',
        playState: 1,
        autoConvertText: 0,
        storeID: 0,
        otherBusinessInfo: { aiVoiceType: 0 },
      },
    };
  }

  /**
   * 视频：和语音同一条思路——把文件放进媒体树，让 `sendMsg` 自己去上传。
   *
   * 额外两件事：
   *   - 元数据（时长/宽高）用 ffprobe 读；读不到就填 0，客户端仍能播放；
   *   - 必须带一张封面：QQ 侧的 `thumbPath` 是 `Ori` 目录旁边的 `Thumb` 目录，
   *     参考实现也是用 `path.replace('\Ori\', '\Thumb\')` 得到的。抽帧失败时写一张
   *     透明 1x1 PNG 兜底，避免因为封面问题整条视频发不出去。
   */
  async function prepareVideo(data, context = {}, index = 0) {
    const resolved = await resolveLocalFile(data, index);
    const service = msgService();
    const md5 = await md5Of(resolved.file);
    const size = (await fsp.stat(resolved.file)).size;
    if (!size) fail('INVALID_MEDIA', 'video file is empty', { index });
    const staged = await stage(service, resolved.file, md5, resolved.name, ElementType.VIDEO, 0);
    const thumbDir = staged.includes(`${path.sep}Ori${path.sep}`)
      ? staged.replace(`${path.sep}Ori${path.sep}`, `${path.sep}Thumb${path.sep}`)
      : path.dirname(staged);
    const thumbPath = path.join(path.dirname(thumbDir), `${md5}_0.png`);
    await fsp.mkdir(path.dirname(thumbPath), { recursive: true });
    const info = await probeVideo(resolved.file);
    try {
      // `scale=320:-2` 在 ffmpeg 5 之前不被接受（报 "Size values less than -1 are not acceptable"），
      // 失败就退化成透明封面，客户端会画一张蓝色占位图——实测就是这么来的。改成 -1 兼容老构建。
      await execFileAsync(FFMPEG, ['-v', 'error', '-y', '-ss', '0', '-i', resolved.file,
        '-frames:v', '1', '-vf', 'scale=320:-1', thumbPath], { timeout: 60000, windowsHide: true });
    } catch (_) { /* 下面统一兜底 */ }
    if (!fs.existsSync(thumbPath) || !fs.statSync(thumbPath).size) {
      await fsp.writeFile(thumbPath, BLANK_PNG);
    }
    const thumb = await fsp.stat(thumbPath);
    return {
      elementType: ElementType.VIDEO,
      elementId: '',
      videoElement: {
        fileName: resolved.name,
        filePath: staged,
        videoMd5: md5,
        thumbMd5: await md5Of(thumbPath),
        fileTime: Math.max(0, Math.round(info.duration)),
        // 2 = mp4，参考实现的 NTVideoType.VIDEO_FORMAT_MP4。发送端只认这一种容器。
        fileFormat: 2,
        fileSize: String(size),
        fileWidth: info.width,
        fileHeight: info.height,
        thumbPath: new Map([[0, thumbPath]]),
        thumbSize: thumb.size,
        // 缩略图被 scale=320 压过：宽高按同一比例算，不要写死 320/0。
        thumbWidth: Math.min(320, info.width || 0),
        thumbHeight: info.width ? Math.round((info.height || 0) * Math.min(320, info.width) / info.width) : 0,
      },
    };
  }

  /** ffprobe 读视频时长与宽高；没有 ffprobe 或文件损坏时返回 0，让调用方仍能发送。 */
  async function probeVideo(file) {
    try {
      const { stdout } = await execFileAsync(FFPROBE, ['-v', 'error', '-print_format', 'json',
        '-show_format', '-show_streams', file], { timeout: 30000, windowsHide: true });
      const parsed = JSON.parse(String(stdout));
      const stream = (parsed.streams || []).find(item => item.codec_type === 'video') || {};
      return {
        duration: Number((parsed.format && parsed.format.duration) || stream.duration || 0),
        width: Number(stream.width || 0),
        height: Number(stream.height || 0),
      };
    } catch (_) {
      return { duration: 0, width: 0, height: 0 };
    }
  }


  /**
   * 音乐卡片（music 段）。
   *
   * 这里没有"自己拼 JSON"这条路：QQ 要求卡片带签名，签名算法由第三方服务提供，
   * 参考实现也是把数据 POST 给签名服务再拿回 ark 串（它内置了两个第三方地址）。
   * 我们不内置任何第三方端点——那等于把用户的消息内容发给一个陌生服务器，
   * 所以改成读 `QSICK_MUSIC_SIGN_URL`，没配置就明确报不支持。
   */
  async function prepareMusic(data) {
    const signUrl = String(process.env.QSICK_MUSIC_SIGN_URL || '').trim();
    if (!signUrl) {
      fail('UNSUPPORTED',
        'music cards require an ark signing service; set QSICK_MUSIC_SIGN_URL to one, '
        + 'or sign the card yourself and send it as a json segment');
    }
    const payload = { ...data };
    if (payload.content && payload.singer === undefined) {
      payload.singer = payload.content;
      delete payload.content;
    }
    let response;
    try {
      response = await fetch(signUrl, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(15000),
      });
    } catch (error) {
      fail('UNSUPPORTED', `music signing service unreachable: ${error && error.message ? error.message : error}`);
    }
    const body = await response.text();
    if (!response.ok || !body) fail('UNSUPPORTED', `music signing service returned ${response.status}`);
    return { elementType: 10, elementId: '', arkElement: { bytesData: body, linkInfo: null, subElementType: null } };
  }

  /**
   * 推荐联系人卡片（contact 段）。
   *
   * 它没有可拼的固定 JSON：卡片内容由 QQ 自己按 uid/群号生成，所以要么问内核要，
   * 要么不发。两个 native 方法分别对应好友与群：
   *   User.getBuddyRecommendContactArkJson(uid, '') -> { arkMsg }
   *   Group.getGroupRecommendContactArkJson(groupId) -> { arkJson }
   * 拿到的串直接当成 ark 元素（elementType 10）发出去，和参考实现的做法一致。
   */
  async function prepareContact(data) {
    // `from_onebot` 把段的 `type` 改名成了 `contact_type`（type 已经被段类型占了），两个都认。
    const asked = String((data && (data.contact_type ?? data.type)) || 'qq');
    const kind = asked === 'group' ? 'group' : 'qq';
    const id = String((data && data.id) ?? '');
    if (!id) fail('INVALID_PARAMS', 'contact requires id');
    const session = getSession();
    if (!kind || !session) fail('NOT_READY', 'QQ session is not ready');
    if (kind === 'group') {
      const svc = serviceOf(session, 'Group', ['getGroupRecommendContactArkJson']);
      const reply = await svc.getGroupRecommendContactArkJson(id);
      const bytes = reply && (reply.arkJson || reply.arkMsg);
      if (typeof bytes !== 'string' || !bytes) fail('UNSUPPORTED', 'QQ did not return a group contact card', { id });
      return { elementType: 10, elementId: '', arkElement: { bytesData: bytes, linkInfo: null, subElementType: null } };
    }
    const svc = serviceOf(session, 'User', ['getBuddyRecommendContactArkJson']);
    const reply = await svc.getBuddyRecommendContactArkJson(id, '');
    const bytes = reply && (reply.arkMsg || reply.arkJson);
    if (typeof bytes !== 'string' || !bytes) fail('UNSUPPORTED', 'QQ did not return a buddy contact card', { id });
    return { elementType: 10, elementId: '', arkElement: { bytesData: bytes, linkInfo: null, subElementType: null } };
  }

  /** 取原生服务；缺方法时按"不支持"报错，而不是抛一个看不出所以然的 TypeError。 */
  function serviceOf(session, type, methods) {
    const getter = session[`get${type}Service`];
    const svc = typeof getter === 'function' ? getter.call(session) : null;
    if (!svc || methods.some(name => typeof svc[name] !== 'function')) {
      fail('UNSUPPORTED', `Required ${type} service methods are unavailable`, { service: type, methods });
    }
    return svc;
  }

  /**
   * silk 没有可用的容器头时，用体积估时长：silk v3 在 24kHz 单声道下约 3 KB/s。
   *
   * 估值只影响客户端显示的秒数，不影响播放；调用方给了 `duration` 就用调用方的。
   */
  function silkDuration(size) {
    return Math.max(1, Math.round(Number(size) / 3000));
  }


  /**
   * Download a received picture/file into QQ's own media tree so the WebUI can
   * serve it from disk. QQ does not cache received media in headless mode, so
   * without this every image element is only a file id and a dead URL.
   * Contract: the reference implementation downloadMedia -> downloadRichMedia +
   * onRichMediaDownloadComplete correlated on msgId + elementId.
   */
  async function downloadReceived(native, element) {
    const session = getSession();
    if (!session) return null;
    const msg = session.getMsgService && session.getMsgService();
    if (!msg || typeof msg.downloadRichMedia !== 'function' || typeof msg.addKernelMsgListener !== 'function') return null;
    const peer = native && native.peer;
    if (!peer) return null;
    const msgId = String(native.msgId || '');
    const elementId = String(element.id || '');
    if (!msgId || !elementId) return null;
    // A copy may already exist on disk (QQ downloads lazily); reuse it instead of
    // triggering another transfer.
    if (typeof element.sourcePath === 'string' && element.sourcePath) {
      try { if (fs.existsSync(element.sourcePath) && fs.statSync(element.sourcePath).size > 0) return element.sourcePath; }
      catch (_) {}
    }
    if (typeof element.thumbPath === 'string' && element.thumbPath) {
      try { if (fs.existsSync(element.thumbPath) && fs.statSync(element.thumbPath).size > 0) return element.thumbPath; }
      catch (_) {}
    }
    let handle;
    let settle;
    const done = new Promise(resolve => {
      const timer = setTimeout(() => { cleanup(); resolve(null); }, 30000);
      const cleanup = () => {
        clearTimeout(timer);
        try { if (handle !== undefined) msg.removeKernelMsgListener(handle); } catch (_) {}
      };
      settle = value => { cleanup(); resolve(value); };
      handle = msg.addKernelMsgListener(new Proxy({
        onRichMediaDownloadComplete(info) {
          if (!object(info)) return;
          if (String(info.msgId) !== msgId || String(info.msgElementId) !== elementId) return;
          if (info.fileErrCode !== undefined && Number(info.fileErrCode) !== 0) { settle(null); return; }
          settle(typeof info.filePath === 'string' && info.filePath ? info.filePath : null);
        }
      }, { get: (target, prop) => target[prop] || function () {} }));
    });
    try {
      msg.downloadRichMedia({
        fileModelId: '0', downSourceType: 0, downloadSourceType: 0, triggerType: 1,
        msgId, chatType: Number(peer.chatType), peerUid: String(peer.peerUid),
        elementId, thumbSize: 0, downloadType: 1, filePath: ''
      });
    } catch (_) { return null; }
    return done;
  }

  /** Remove staged copies and decoded base64 temporaries. Best effort. */
  async function release() {
    const paths = [...cleanup];
    cleanup.clear();
    await Promise.all(paths.map(target => fsp.rm(target, { force: true }).catch(() => {})));
    if (tempRoot) await fsp.rm(tempRoot, { recursive: true, force: true }).catch(() => {});
    tempRoot = null;
  }

  return { prepareImage, prepareFile, prepareRecord, prepareVideo, prepareContact, prepareMusic, downloadReceived, release, pending: () => cleanup.size };
}

module.exports = { createMediaPreparer, imageSize, stripFileUri, ElementType, PicType, PicSubType, DEFAULT_MAX_BYTES };
