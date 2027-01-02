'use strict';

// Temporary NTV2/rkey startup probe. It must run before the account login
// settles: QQ can fetch and cache rkeys during startup, long before the first
// group-file/action call reaches ensureHook().
(function bootstrapRkeyTrace() {
  try {
    const fs = require('fs');
    const path = require('path');
    const os = require('os');
    const dll = path.join(__dirname, 'inithook.node');
    const marker = path.join(__dirname, 'inithook-rkey-trace');
    if (!fs.existsSync(dll) || !fs.existsSync(marker)) return;
    const bag = { exports: {} };
    process.dlopen(bag, dll, os.constants.dlopen.RTLD_LAZY);
    global.__qsickScanRkeyMemory = () => {
      if (bag.exports.qsickScanRkeyMemory) bag.exports.qsickScanRkeyMemory();
    };
    let tries = 0;
    const timer = setInterval(() => {
      tries += 1;
      try {
        if (bag.exports.qsickTraceInstall && bag.exports.qsickTraceInstall()) {
          clearInterval(timer);
        }
      } catch (_) {
        // wrapper.node may not be loaded yet; retry until the window closes.
      }
      if (tries >= 2400) clearInterval(timer);
    }, 250);
    if (typeof timer.unref === 'function') timer.unref();
  } catch (_) {
    // Diagnostic bootstrap must never affect the action module.
  }
})();

/* Independent adapter against the local client's contracts (not its implementation):
 * its service interfaces,
 * and its types.
 * GeneralCallResult requires result=0; getAllMemberList uses errCode=0 and
 * result.infos; cache/profile-map methods return payloads, not status envelopes.
 * getGroupList/getGroupDetailInfo ACKs are NOT data: correlated events are required.
 * Void card/admin APIs require forced complete state readback; their return alone
 * never establishes success. Kick/destroy remain unsupported and are NOT called.
 * Additional query contracts (all are observations, never mutation confirmations):
 * - group.admins: normalized role=3 members, owner only with include_owner=true;
 *   group.member_count: {group_id, member_count} from the same complete member set.
 * - friend.statuses / friend.relations: one row per unique cached buddy UID; require
 *   initialized cache and ALL typed status/relation fields used below. Missing data
 *   rejects the WHOLE result, not an empty/partial list; no forced refresh available.
 *   Status codes stay numeric: no unverified mapping to online/offline booleans.
 * - group.share_link: ACK+nonempty url; group.share_ark: ACK+JSON-object arkJson.
 *   These only retrieve share content, never send it. No buddy-share alias: the
 *   local UID signature conflicts with its UIN-based OneBot caller.
 * No runtime imports, IO, network, fabricated UIDs or automatic destructive retries.
 */

class ActionError extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.name = 'ActionError';
    this.code = code;
    this.details = details;
  }
  toJSON() { return { code: this.code, error: this.message, details: this.details }; }
}
const fail = (code, message, details) => { throw new ActionError(code, message, details); };
const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);

// Forward retrieval normally attaches each segment's full QQ object as `raw`. That snapshot
// duplicates text, quote metadata and media details, so a large forward grows quickly. The
// WebUI setting reaches this dispatcher as `keep_raw` on every request, which also makes a
// changed setting visible to an already-running session. Only drop snapshots here: `data`
// stays intact, except an unknown segment's `data.raw`, which is the snapshot itself.
function stripForwardRaw(value) {
  if (Array.isArray(value)) return value.map(stripForwardRaw);
  if (!object(value)) return value;
  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (key !== 'raw') out[key] = item;
  }
  if (object(out.data)) {
    const data = { ...out.data };
    if (out.type === 'unknown') delete data.raw;
    for (const key of ['content', 'message']) {
      if (Array.isArray(data[key])) data[key] = data[key].map(stripForwardRaw);
    }
    out.data = data;
  }
  return out;
}

const invalid = message => fail('INVALID_PARAMS', message);
const badResult = message => fail('INVALID_RESULT', message);

// First value of one protobuf field, from the Map `headless_oidb.decode` hands back.
//
// `decode` collects repeats into an array per field number, so reading a singular field is
// `(map.get(n) || [])[0]`. That expression appeared once per field in the voice-URL response and
// the missing-first mistake reads as `undefined` rather than failing, so it lives here instead.
const firstOf = (map, field) => (map.get(field) || [])[0];

function id(value, name, wide = false) {
  if (typeof value === 'number') {
    if (!Number.isSafeInteger(value) || value <= 0) invalid(`${name} must be a positive safe integer or decimal string`);
    value = String(value);
  }
  if (typeof value !== 'string' || !/^[1-9]\d*$/.test(value) || value.length > (wide ? 20 : 16)) {
    invalid(`${name} must be a positive canonical decimal ID`);
  }
  const max = wide ? 18446744073709551615n : BigInt(Number.MAX_SAFE_INTEGER);
  if (BigInt(value) > max) invalid(`${name} exceeds the supported exact integer range`);
  return value;
}
function uid(value) {
  if (typeof value !== 'string' || !/^u_[A-Za-z0-9_-]{1,128}$/.test(value)) badResult('Service returned an invalid UID');
  return value;
}
function bool(p, key, fallback = false) {
  const v = p[key] === undefined ? fallback : p[key];
  if (typeof v !== 'boolean') invalid(`${key} must be boolean`);
  return v;
}
function integer(v, name, min, max) {
  if (!Number.isSafeInteger(v) || v < min || v > max) invalid(`${name} must be an integer in [${min}, ${max}]`);
  return v;
}
function text(v, name, allowEmpty = true) {
  if (typeof v !== 'string' || (!allowEmpty && !v.trim()) || v.includes('\0')) invalid(`${name} must be ${allowEmpty ? 'a' : 'a non-empty'} string without NUL`);
  return v;
}
// Last path segment, for deriving a file name when the caller supplies only a path.
//
// Splits on both separators because a path may arrive in either form regardless of the platform the
// caller builds it on, and queries/trailing separators are stripped so a URL-ish path still yields a
// usable name.
function basenameOf(value) {
  const cleaned = String(value || '').replace(/[?#].*$/, '').replace(/[\\/]+$/, '');
  const parts = cleaned.split(/[\\/]/);
  return parts.length ? parts[parts.length - 1] : '';
}
// Some QQNT service calls resolve to a plain object with no integer status. Treating that as a
// failure made a working call look broken: the kick path reported "Service result is not an integer
// status" for a kick that had been issued. Callers that can confirm the effect objectively (the
// member list) read the status from here and let the effect decide.
function summarizeAck(ack) {
  if (!object(ack)) return { code: undefined, fields: [] };
  for (const field of ['result', 'errCode', 'code']) {
    if (!own(ack, field)) continue;
    const value = ack[field];
    if (value === 0 || value === '0') return { code: 0, field, fields: Object.getOwnPropertyNames(ack).slice(0, 12) };
    if (typeof value === 'number' && Number.isSafeInteger(value)) return { code: value, field, fields: Object.getOwnPropertyNames(ack).slice(0, 12) };
    if (typeof value === 'string' && /^-?(?:0|[1-9]\d*)$/.test(value)) return { code: Number(value), field, fields: Object.getOwnPropertyNames(ack).slice(0, 12) };
  }
  // No usable status: report which fields did arrive, so the next investigation starts with facts.
  return { code: undefined, fields: Object.getOwnPropertyNames(ack).slice(0, 12) };
}
function resultCode(result, field = 'result') {
  if (!object(result) || !own(result, field)) badResult(`Service response is missing ${field}`);  const code = result[field];
  if (code === 0 || code === '0') return result;
  if ((typeof code !== 'number' || !Number.isSafeInteger(code)) &&
      (typeof code !== 'string' || !/^-?(?:0|[1-9]\d*)$/.test(code))) {
    badResult(`Service ${field} is not an integer status`);
  }
  fail('SERVICE_ERROR', typeof result.errMsg === 'string' && result.errMsg ? result.errMsg : `QQNT returned ${field}=${code}`, { serviceCode: code, field });
}
function resultInteger(value, name, fallback = 0) {
  if (value === undefined) return fallback;
  if (typeof value === 'string' && /^(0|[1-9]\d*)$/.test(value)) value = Number(value);
  if (!Number.isSafeInteger(value) || value < 0) badResult(`Invalid ${name} in service data`);
  return value;
}
function resultId(v, name) {
  try { return Number(id(v, name)); }
  catch (e) { if (e instanceof ActionError) badResult(`Invalid ${name} in service data`); throw e; }
}
const sex = value => value === 1 ? 'male' : value === 2 ? 'female' : 'unknown';

const ALIASES = Object.freeze({
  get_login_info: 'login.info', get_group_list: 'group.list', get_friend_list: 'friend.list',
  get_group_info: 'group.info', get_group_member_list: 'group.members', get_group_member_info: 'group.member',
  'group.member.list': 'group.members', 'group.member.info': 'group.member',
  get_stranger_info: 'friend.info', 'user.info': 'friend.info', 'user.profile': 'friend.info', 'profile.info': 'friend.info',
  delete_msg: 'message.recall', set_group_ban: 'group.mute', set_group_whole_ban: 'group.whole_ban',
  'group.mute_all': 'group.whole_ban', set_group_kick: 'group.kick', set_group_name: 'group.name',
  set_group_card: 'group.card', set_group_admin: 'group.admin', set_group_leave: 'group.leave',
  set_group_remark: 'group.remark', set_group_special_title: 'group.special_title',
  set_friend_remark: 'friend.remark', delete_friend: 'friend.delete',
  get_friends_with_category: 'friend.categories', get_group_at_all_remain: 'group.at_all_remain',
  get_group_shut_list: 'group.shut_list', nc_get_user_status: 'user.status',
  get_group_ignored_notifies: 'group.ignored_notifies', get_essence_msg_list: 'group.essence.list',
  set_essence_msg: 'group.essence.set', delete_essence_msg: 'group.essence.remove',
  del_essence_msg: 'group.essence.remove', get_group_latest_essence: 'group.essence.latest',
  get_guild_list: 'guild.list', get_guild_service_profile: 'guild.profile',
  get_group_admin_list: 'group.admins', get_group_member_count: 'group.member_count',
  get_group_share_link: 'group.share_link', get_group_share_ark: 'group.share_ark',
  get_friend_status_list: 'friend.statuses', get_friend_relation_list: 'friend.relations',
  get_group_admin_permissions: 'group.admin_permissions', get_group_admin_settings: 'group.admin_settings',
  get_not_joined_group_info: 'group.not_joined_info', get_online_clients: 'online.clients',
  _get_model_show: 'model.show', get_online_friend_list: 'friend.online',
  send_like: 'friend.like', clean_cache: 'cache.clean', get_forward_msg: 'forward.get',
  get_image: 'media.download', get_record: 'media.download',
  get_recent_contact: 'recent.list', get_recent_contact_list: 'recent.list',
  get_msg_reaction: 'message.reactions', get_msg_emoji_likes: 'message.reactions',
  ocr_image: 'system.ocr', '.ocr_image': 'system.ocr',
  // Both forward sends map to the same kernel call; the destination contact is what differs.
  send_group_forward_msg: 'forward.send', send_private_forward_msg: 'forward.send',
  send_forward_msg: 'forward.send',
  upload_forward_msg: 'forward.send', forward_group_single_msg: 'forward.send',
  // 在线文件：五个 OneBot 动作名都映射到 `online_file.*` 载荷 op（参考实现的动作名保留）。
  get_online_file_msg: 'online_file.list', send_online_file: 'online_file.send',
  receive_online_file: 'online_file.receive', refuse_online_file: 'online_file.refuse',
  cancel_online_file: 'online_file.cancel',
  // Group files. Names follow OneBot/the reference implementation so existing callers keep working.
  get_group_root_files: 'group.file.list', get_group_files_by_folder: 'group.file.list',
  get_group_file_system_info: 'group.file.count', get_group_file_count: 'group.file.count',
  // Delete goes through the OIDB path, not the kernel one.
  //
  // RichMediaService.deleteGroupFile exists in the method list but is not callable on this client -- the
  // kernel variant fails with "Required Group service methods are unavailable". The OIDB variant is the
  // one the reference implementation uses anyway, so the alias points at it and callers get a working delete under the plain
  // OneBot name.
  get_group_file_info: 'group.file.info', delete_group_file: 'group.file.delete.oidb',
  get_group_file_url: 'group.file.download', get_group_file_download_url: 'group.file.download',
  // The OneBot name for creating a group file. It is the action the reference implementation uses,
  // so accepting it directly is the point of the op.
  upload_group_file: 'group.file.upload', upload_group_file_to_folder: 'group.file.upload',
  create_group_file_folder: 'group.folder.create', delete_group_folder: 'group.folder.delete',
  rename_group_file: 'group.file.rename.oidb', move_group_file: 'group.file.move.oidb',
  // The OneBot name for kicking off a transfer of a group file to the local client. It is the kernel
  // transGroupFile call, which the RichMedia service exposes directly.
  trans_group_file: 'group.file.trans', transfer_group_file: 'group.file.trans',
  search_group_file: 'group.file.search',
  // The dotted names the existing OneBot adapters call.
  //
  // Three adapters (get_group_root_files, get_group_files_by_folder, create_group_file_folder) pass
  // these instead of the flat names above, so without them those adapters were dead even though the
  // capability existed. Both spellings must resolve to the same implementation.
  'group.files.root': 'group.file.list',
  'group.files.folder': 'group.file.list',
  'group.files.create_folder': 'group.folder.create',
  // `upload_group_file` and `create_group_file_folder`查同目录是否已有同名项时用的是这个裸名字，
  // 而载荷的 op 叫 `group.file.list`，于是两个动作每次都先吃一个 Unsupported operation（被
  // 宽泛的 except 吞掉，表现为"上传成功但没进目录"）。名字只是拼写差异，映射到同一个实现。
  get_group_files: 'group.file.list',
  // 最近会话：动作侧叫 `recent.contacts`，载荷的 op 是 `recent.list`。缺这一条时该动作恒定失败。
  'recent.contacts': 'recent.list',
  // Folder-level names map to the folder ops that exist.
  delete_group_file_folder: 'group.folder.delete',
  rename_group_file_folder: 'group.folder.rename',
  // Qzone adapter names.
  //
  // All 29 of the existing OneBot Qzone adapters name a flat op (`get_qzone_feeds`,
  // `like_qzone`, ...) rather than one of the dotted qzone.* names. Mapping them means a caller
  // gets the measured 4001 explanation instead of "unknown op" -- the conclusion is the same
  // either way, but the reason is what makes it actionable.
  get_qzone_feeds: 'qzone.feeds', get_qzone_home_feeds: 'qzone.feeds',
  get_qzone_feed_detail: 'qzone.detail', get_qzone_msg_list: 'qzone.feeds',
  get_qzone_msg_detail: 'qzone.detail',
  get_qzone_public_feeds: 'qzone.feeds', get_qzone_public_feed_detail: 'qzone.detail',
  get_qzone_public_comments: 'qzone.comments', get_qzone_public_replies: 'qzone.replies',
  get_qzone_public_capabilities: 'qzone.capabilities',
  get_qzone_profile: 'qzone.detail', get_qzone_share_ark: 'qzone.detail',
  like_qzone: 'qzone.like', unlike_qzone: 'qzone.unlike',
  comment_qzone: 'qzone.add_comment', comment_qzone_public_feed: 'qzone.add_comment',
  reply_qzone_public_feed: 'qzone.add_comment',
  delete_qzone_msg: 'qzone.delete_comment', delete_qzone_public_comment: 'qzone.delete_comment',
  delete_qzone_public_reply: 'qzone.delete_comment',
  forward_qzone_public_feed: 'qzone.forward',
  set_qzone_public_like: 'qzone.like', set_qzone_public_comment_like: 'qzone.like',
  set_qzone_public_upvote: 'qzone.like', set_qzone_public_follow: 'qzone.detail',
  send_qzone_msg: 'qzone.forward', set_qzone_ban: 'qzone.detail',
  set_qzone_msg_right: 'qzone.detail', set_qzone_profile: 'qzone.detail',
});
const UNRESOLVED = Object.freeze({
  'friend.remark': 'setBuddyRemark returns void; cached profile remark readback does not establish server-confirmed completion',
  // `group.special_title` used to be listed here as "No verified title-setting service signature".
  // That reading was right about the service -- there is none -- and wrong about the capability: it
  // is OIDB 0x8FC_2, and it works. Measured on a live session: the member's title changed and the
  // group chat announced "获得群主授予的…头衔". The two things that had been missing were
  // `isReserved = 0` (omitted from the envelope, not written as zero) and addressing the target by
  // uid rather than uin.
  'group.ignored_notifies': 'General notify pages do not verify ignored-only filtering or complete ignored-list retrieval',
  'guild.list': 'Local guild list action is an empty void stub; no verified service payload contract',
  'guild.profile': 'Local guild profile action is an empty void stub; no verified service payload contract',
  'group.admin_permissions': 'Member roles do not define granular permissions; native privilege flag meanings are not verified',
  'group.admin_settings': 'No verified native admin-settings result and flag semantics',
  'group.not_joined_info': 'getGroupInfoForJoinGroup returns unknown; joined-list absence does not provide non-member group details',
  'online.clients': 'Local OneBot action returns an empty placeholder; no verified complete native device-list contract',
  'model.show': 'Local OneBot model action returns a hardcoded placeholder, not native model data',
  'friend.online': 'UserStatus defines numeric codes but no online/offline enum; use friend.statuses for exact cached codes',
  // Cookies and credentials are not kernel calls.
  //
  // The OneBot actions do not use this op any more: `get_cookies` / `get_credentials` /
  // `get_csrf_token` mint the jar in Python from `qzone.credentials` (actions/system/_cookies.py),
  // which already carries clientKey + keyIndex. This entry stays as the honest answer for a direct
  // `cookies` call, since the payload itself still has no request layer.
  //
  // The reference implementation builds them by issuing an HTTPS request to a QQ endpoint with the client's own credentials
  // (`UserApi.getCookies` -> `RequestUtil.HttpsGetCookies`), then deriving bkn from skey/p_skey. That needs a
  // request layer carrying the right login headers, which this payload does not have -- so returning anything
  // here would be a guess, and a wrong bkn silently breaks every qzone/web feature that consumes it.
  'cookies': 'Cookies require a signed HTTPS call to a QQ endpoint (NapCat RequestUtil.HttpsGetCookies); no verified in-process equivalent',
  'credentials': 'Credentials are derived from those same cookies; unavailable for the same reason',
  // Group honors are in the same boat, which is not obvious from the action name.
  //
  // The reference implementation's `getGroupHonorInfo` builds every list from
  // `UserApi.getCookies('qun.qq.com')` plus HTTP requests to the honor endpoint. It is not a kernel call, so
  // there is nothing to forward -- it fails for the same reason `cookies` does.
  'group.honor': 'Group honors are fetched over HTTP with qun.qq.com cookies (NapCat WebApi.getGroupHonorInfo); no kernel equivalent',
  'get_group_system_msg': 'Requires the group-notify pull chain (NapCat uses getGroupNotifiesUnreadCount plus a notifies fetch); not implemented',
  'get_profile_like': 'Profile-like reads go through NodeIKernelProfileLikeService, whose response shape has not been measured on this client',
  // `media.url` used to be listed here. It now answers for voice: a received voice element carries
  // no URL, and the picture rkey route does not work for it (measured: HTTP 400 for appid 1403 with
  // and without a token). Voice comes from NTV2 rich media instead -- OIDB 0x126E_200 group /
  // 0x126D_200 private -- which is implemented below. Pictures keep their rkey route, files keep
  // their download commands.
  // Group notices are the third member of the cookies family, despite living under group.*.
  //
  // The reference implementation reads them with `RequestUtil.HttpGetJson` against the qun.qq.com notice endpoint
  // (the reference implementation `getGroupNotice`), and writes them the same way. No kernel method involved.
  '_get_group_notice': 'Group notices are fetched over HTTP with qun.qq.com cookies (NapCat WebApi.getGroupNotice); no kernel equivalent',
});
const REQUIREMENTS = Object.freeze({
  'group.list': ['Group', 'getGroupList', 'addKernelGroupListener', 'removeKernelGroupListener'],
  'group.info': ['Group', 'getGroupDetailInfo', 'addKernelGroupListener', 'removeKernelGroupListener'],
  'group.members': ['Group', 'getAllMemberList'], 'group.member': ['Group', 'getAllMemberList'],
  'group.admins': ['Group', 'getAllMemberList'], 'group.member_count': ['Group', 'getAllMemberList'],
  'group.share_link': ['Group', 'getJoinGroupLink'], 'group.share_ark': ['Group', 'getGroupRecommendContactArkJson'],
    'friend.share_ark': ['Buddy', 'getBuddyRecommendContactArkJson'],
  'friend.info': ['Profile', 'getUserDetailInfoByUin'],
  'set_qq_avatar': ['Profile', 'setHeader'],
  'set_qq_profile': ['Profile', 'modifyDesktopMiniProfile', 'getUserDetailInfoByUin'],
  'set_group_portrait': ['Group', 'setHeader'],
  'message.read': ['Msg', 'sendSsoCmdReqByContend'],
  'friend.delete': ['Buddy', 'delBuddy', 'getBuddyListFromCache'],
  'friend.delete.oidb': ['Msg', 'sendSsoCmdReqByContend'],
  'peer.pin': ['Buddy', 'setTop'],
  '_del_group_notice': ['Group', 'deleteGroupBulletin'],
  '_upload_group_notice_image': ['Group', 'uploadGroupBulletinPic'],
  'group.mute': ['Group', 'setMemberShutUp'], 'group.whole_ban': ['Group', 'setGroupShutUp'],
  'group.name': ['Group', 'modifyGroupName'], 'group.remark': ['Group', 'modifyGroupRemark'],
  'group.card': ['Group', 'modifyMemberCardName', 'getAllMemberList'],
  'group.admin': ['Group', 'modifyMemberRole', 'getAllMemberList'],
  'group.kick': ['Group', 'kickMemberV2', 'getAllMemberList'],
  'group.leave': ['Group', 'quitGroupV2'], 'message.recall': ['Msg', 'recallMsg'],
  'group.at_all_remain': ['Group', 'getGroupRemainAtTimes'],
  'group.shut_list': ['Group', 'getGroupShutUpMemberList', 'addKernelGroupListener', 'removeKernelGroupListener'],
  'user.status': ['Profile', 'getCoreAndBaseInfo'],
  'fetch_custom_face': ['Msg', 'fetchFavEmojiList'],
  // 这三个 op 曾经只在 Python 侧声明为 implemented，载荷里连白名单都没进——请求会被
  // 「Unsupported operation」挡在分发之前。白名单是 op 的准入条件，必须一起加。
  'modify_custom_face': ['Msg', 'modifyFavEmojiDesc'],
  'fetch_ptt_text': ['Msg', 'getMsgsByMsgId', 'translatePtt2Text'],
  // 群打卡只走 OIDB 0xEB7_1，不需要内核方法；列 `Msg` 只为让能力上报有东西可查
  // （`capabilities()` 会对每一项做一次 service 探测）。
  'set_group_sign': ['Msg'],
  // A custom SSO command rather than a kernel service; the transport method is still required.
  'friend.unidirectional': ['Msg', 'sendSsoCmdReqByContend'],
  'friend.like': ['ProfileLike', 'setBuddyProfileLike'],
  'cache.clean': ['StorageClean', 'clearCacheDataByKeys'],
  'forward.get': ['Msg', 'getMultiMsg'],
  'forward.get.by_resid': ['Msg', 'sendSsoCmdReqByContend'],
  // Message history.
  //
  // getLatestDbMsgs is what every other read depends on -- forward.send resolves msgIds through it,
  // and the essence set/remove path needs msgSeq and msgRandom from its records. It had no op, so
  // the dispatcher could not reach it at all while the tool scripts used it constantly.
  'message.history': ['Msg', 'getLatestDbMsgs'],
  // Reading a message back by id, and paging a conversation's history.
  //
  // The reference implementation does both through the same kernel service: `message.get` is `getMsgsByMsgId(peer, [msgId])` after
  // resolving the peer from its msgId index, and history is `getMsgsIncludeSelf(peer, msgId, count, order)` or
  // `getAioFirstViewLatestMsgs(peer, count)` when no anchor is given.
  //
  // The peer lookup for `message.get` comes from `messageRefs`, which already stores the native record per
  // received message -- the raw record carries `chatType` and `peerUid`, so no separate index is needed.
  'message.get': ['Msg', 'getMsgsByMsgId'],
  'history.group': ['Msg', 'getMsgsIncludeSelf', 'getAioFirstViewLatestMsgs'],
  'history.private': ['Msg', 'getMsgsIncludeSelf', 'getAioFirstViewLatestMsgs'],
  // Group files live on RichMediaService, not GroupService.
  //
  // GroupService has 243 methods and only two mention files, both about sharing a group card. The
  // real location is confirmed by measurement and by the reference implementation's own wrapper: the method is on
  // RichMediaService while the event is delivered through MsgService's ordinary listener, so the
  // service name here is 'RichMedia' but the listener functions come from 'Msg'.
  'group.file.list': ['RichMedia', 'Msg', 'getGroupFileList'],
  'group.file.count': ['RichMedia', 'batchGetGroupFileCount'],
  'group.file.info': ['RichMedia', 'getGroupFileInfo'],
  'group.file.delete': ['RichMedia', 'deleteGroupFile'],
  // OIDB variants, matching the reference implementation's packet layout byte for byte. the reference implementation drives delete/rename/move
  // over OIDB 0x6D6 sub-services 3/4/5 rather than through kernel services, so a caller checking
  // parity with the reference implementation wants these; the kernel ones above remain the convenient default.
  'group.file.delete.oidb': ['Msg', 'sendSsoCmdReqByContend'],
  'group.file.rename.oidb': ['Msg', 'sendSsoCmdReqByContend'],
  'group.file.move.oidb': ['Msg', 'sendSsoCmdReqByContend'],
  'group.file.delete.kernel': ['RichMedia', 'deleteGroupFile'],
  // Kick off a transfer of a group file to the local client.
  //
  // The reference implementation routes this through the kernel (GroupApi.transGroupFile -> RichMediaService.transGroupFile)
  // rather than OIDB, so there is no packet to build. It is the operation behind the reference implementation's
  // trans_group_file action, and it is separate from group.file.download: that one yields a URL, this
  // one asks the client to fetch the file into its own transfer pipeline.
  'group.file.trans': ['RichMedia', 'transGroupFile'],
  'group.folder.create': ['RichMedia', 'createGroupFolder'],
  'group.folder.delete': ['RichMedia', 'deleteGroupFolder'],
  'group.folder.rename': ['RichMedia', 'renameGroupFolder'],
  'group.file.rename': ['RichMedia', 'renameGroupFile'],
  'group.file.move': ['RichMedia', 'moveGroupFile'],
  'group.file.search': ['RichMedia', 'searchGroupFile'],
  // Download URL comes from OIDB 0x6d6_2, not from any service.
  //
  // That was the missing part: this project already had the OIDB transport, and the capability looked
  // absent only because no message builder existed. See headless_groupfile.cjs for the field numbers.
  // Pending group notifications: the only source of a request's flag (`seq`) and the applicant's uid.
  'group.notices': ['Group', 'getSingleScreenNotifies', 'addKernelGroupListener', 'removeKernelGroupListener'],
  // Pending friend requests. The call is a trigger and the list arrives on a listener, exactly like
  // group notices; `reqTime` -- the value OneBot calls `flag` -- lives on these objects, not on the
  // OLPush frame that announces a request.
  'friend.requests': ['Buddy', 'getBuddyReq', 'addKernelBuddyListener', 'removeKernelBuddyListener'],
  'friend.requests.doubt': ['Buddy', 'getDoubtBuddyReq', 'addKernelBuddyListener', 'removeKernelBuddyListener'],
  // Approve / refuse / remark. `approvalFriendRequest` is a direct call; the list is read first so a
  // caller that only has a uin (the OLPush frame carries no reqTime) can still be matched.
  'friend.approve': ['Buddy', 'getBuddyReq', 'approvalFriendRequest', 'setBuddyRemark',
    'addKernelBuddyListener', 'removeKernelBuddyListener'],
  'friend.approve.doubt': ['Buddy', 'getDoubtBuddyReq', 'approvalDoubtBuddyReq',
    'addKernelBuddyListener', 'removeKernelBuddyListener'],
  // Agree / refuse / ignore one pending request. `operateSysNotify` spreads its second argument.
  'group.request.operate': ['Group', 'operateSysNotify'],
  'group.file.download': ['Msg', 'sendSsoCmdReqByContend'],
  // Both of these are OIDB-only: the client exposes no kernel method for either.
  //
  // `group.special_title` additionally needs the UID of the target, because the request addresses
  // the member by uid and the caller only knows the uin.
  'group.special_title': ['Msg', 'sendSsoCmdReqByContend', 'Profile', 'getUidByUin'],
  // Poke addresses the target by uin, so it needs nothing but the SSO transport.
  'poke.send': ['Msg', 'sendSsoCmdReqByContend'],
  // Private (C2C) file download URL. `0xE37_800` per report 15; its request layout is not
  // reverse-engineered, so this op probes and reports rather than pretending to answer.
  'private.file.download_url': ['Msg', 'sendSsoCmdReqByContend'],
  // What the client's own service objects expose.
  //
  // Four capabilities -- a member's special title, a message reaction, a nudge, approving a join
  // request -- have no entry in this table because no service method was found for them. Guessing
  // OIDB command numbers to reach them is expensive and the empty-body signal is worthless (an
  // empty packet cannot decode, so every command answers 253). This op answers the question
  // directly: ask the client which methods exist.
  'service.methods': [],
  // Invoke one method on a service, for the capabilities that exist but whose argument shapes are
  // not published.
  //
  // Same class of tool as `oidb.call`: a transport, not a capability. Discovering that
  // `Group.setIdentityTitleInfo` exists is half the answer; calling it with no arguments and reading
  // the complaint is what reveals what it wants, and that beats guessing a struct shape and shipping
  // an op that fails in a way nobody can debug.
  'service.call': [],
  // A generic OIDB call, for the operations QQ exposes only as packets.
  //
  // Several capabilities have no kernel service method at all -- setting a member's title, adding a
  // reaction, sending a nudge, approving a join request -- and the only path to them is an OIDB
  // command number plus a body. Building each one separately would mean N copies of the same
  // envelope handling; this exposes the transport and lets a caller probe or use it directly.
  //
  // It returns QQ's own status and the raw body: a caller that knows the layout can parse it, and a
  // caller that does not yet learns it from the answer. Nothing is interpreted here.
  'oidb.call': ['Msg', 'sendSsoCmdReqByContend'],
  // Upload rides on a message send: the client uploads the bytes for a FILE element itself.
  //
  // The same call serves C2C. A private file is a FILE element sent to `chatType: 1` instead of a
  // group, and the client uploads the bytes the same way -- QQ has no separate "upload to friend"
  // endpoint to call. `upload_private_file` differs only in the destination.
  'group.file.upload': ['Msg', 'sendMsg', 'addKernelMsgListener', 'removeKernelMsgListener'],
  'upload_private_file': ['Msg', 'sendMsg', 'addKernelMsgListener', 'removeKernelMsgListener'],
  // Essence messages. Set/unset go through the kernel and work; listing does not, on this account.
  //
  // Measured: addGroupEssence and removeGroupEssence both return errCode 0 "success" with the
  // parameter object {groupCode, msgId, msgSeq, msgRandom}. The listing entry points return errCode 5
  // on a 3-person group, a 59-person group and a 126-person group alike -- an account-level
  // restriction, not an empty list -- and the two-argument form never settles at all. There is no
  // cookie getter in the session either, so the reference implementation's HTTP fallback (qun.qq.com with cookies) is not
  // reachable from here.
  //
  // So the list op is registered but reports why it cannot answer, instead of pretending.
  'group.essence.set': ['Group', 'addGroupEssence'],
  'group.essence.remove': ['Group', 'removeGroupEssence'],
  'group.essence.list': ['Group', 'fetchGroupEssenceListV2'],
  'group.essence.latest': ['Group', 'getGroupLatestEssenceList'],
  // Qzone. Reachable, and the earlier note here said it was not.
  //
  // The old reading was "the RPC endpoint refuses every request with retcode 4001 before it looks at
  // credentials", based on identical 4001 with a valid p_skey, with only a uin, and with no cookie. The
  // control was sound but measured the wrong thing: those requests carried no `x-oidb` header, and the
  // gateway is addressed by it. Without it there is no command to authorize, so 4001 answered "which
  // command is this?".
  //
  // Re-measured with the header: retcode 0, and both GetFriendFeeds (0x97e5/0) and GetShuoshuoList
  // (0x9a97/1) return real data. So these ops stay registered and unimplemented, not blocked -- see
  // the qzone.* handler below and docs/qzone-findings.json.
  'qzone.capabilities': ['__http__', 'qzone'],
  'qzone.feeds': ['__http__', 'qzone'],
  'qzone.detail': ['__http__', 'qzone'],
  'qzone.comments': ['__http__', 'qzone'],
  'qzone.replies': ['__http__', 'qzone'],
  'qzone.like': ['__http__', 'qzone'],
  'qzone.unlike': ['__http__', 'qzone'],
  'qzone.add_comment': ['__http__', 'qzone'],
  'qzone.delete_comment': ['__http__', 'qzone'],
  'qzone.forward': ['__http__', 'qzone'],
  // Merged forward, sent as a snapshot.
  //
  // The entry point is multiForwardMsgWithComment, not multiForwardMsg. That is measured, not
  // inferred: report 12/13 intercepted 42 real forward calls and found 21 to
  // multiForwardMsgWithComment and zero to multiForwardMsg, despite the latter having a complete
  // implementation. Calling the wrong one is why every argument shape I tried returned
  // {result: 5, errMsg: ''} -- a constant error that never varied with the arguments, because it
  // was never looking at them.
  'forward.send': ['Msg', 'multiForwardMsgWithComment', 'addKernelMsgListener', 'removeKernelMsgListener'],
  'media.download': ['Msg', 'downloadRichMedia', 'addKernelMsgListener', 'removeKernelMsgListener'],
  // Voice URLs come from an OIDB exchange (0x126E_200 / 0x126D_200), not a kernel rich-media call,
  // so the only thing it needs from the service is the SSO channel.
  'media.url': ['Msg', 'RichMedia', 'sendSsoCmdReqByContend'],
  'recent.list': ['RecentContact', 'getRecentContactListSnapShot'],
  'message.reactions': ['Msg', 'getMsgEmojiLikesList'],
  // 闪传（文件集）：两步都走内核服务，不是 OIDB。
  'flash.list': ['FlashTransfer', 'getFileList'],
  'flash.file_url': ['FlashTransfer', 'getFileList', 'startFileTransferUrl'],
  // 在线文件（QQ 的"在线文件"通道）：没有独立服务，参考实现全部走 Msg 服务
  // （参考实现）。接收侧的方法名与 C2C 的下载复用同一族：
  //   getOnlineFileMsgs(peer) / getRichMediaElement(body) / refuseGetRichMediaElement(body)
  // 发送侧是 `sendMsg('0', peer, [elementType 23], new Map())` + 轮询确认，取消是
  // `cancelSendMsg(peer, msgId)`。
  'online_file.list': ['Msg', 'getOnlineFileMsgs'],
  'online_file.send': ['Msg', 'sendMsg', 'getOnlineFileMsgs'],
  'online_file.receive': ['Msg', 'getRichMediaElement'],
  'online_file.refuse': ['Msg', 'refuseGetRichMediaElement'],
  'online_file.cancel': ['Msg', 'cancelSendMsg'],  // Setting a reaction, as opposed to listing the ones on a message.
  //
  // Signature verified against the native declaration and the client reaction event:
  //   setMsgEmojiLikes(peer, msgSeq, emojiId, emojiType, setFlag)
  // and confirmed by the reaction appearing in the client. `setFlag` is a boolean -- passing the
  // number 1 instead *removes* the reaction, which is why an early probe looked like it had failed.
  'message.emoji_like': ['Msg', 'setMsgEmojiLikes'],
  'system.ocr': ['NodeMisc', 'wantWinScreenOCR'],
  // Qzone credentials: a p_skey for qzone.qq.com plus the g_tk derived from it. The HTTP itself is done in
  // Python -- this op exists only because the ticket lives behind a kernel service inside the session.
  'qzone.credentials': ['TipOff', 'getPskey'],
  'system.rkey': ['Msg', 'sendSsoCmdReqByContend'],
  'system.oidb_probe': ['Msg', 'sendSsoCmdReqByContend'],
  'emoji.favorites': ['Msg', 'fetchFavEmojiList'],
  'emoji.favorite.add': ['Msg', 'addFavEmoji'],
  'emoji.favorite.remove': ['Msg', 'deleteFavEmoji'],
});

function createActionDispatcher(options = {}) {
  if (typeof options.getSession !== 'function' || typeof options.getIdentity !== 'function') {
    throw new TypeError('getSession and getIdentity functions are required');
  }
  const timeoutMs = options.timeoutMs === undefined ? 5000 : integer(options.timeoutMs, 'timeoutMs', 1, 120000);
  // 有些 op 要让服务器真去取东西，5 秒不够。
  //
  // 预算按 op 给，而不是把全局默认值调大：全局值也是"每条动作最多挂多久"的上限，调大之后任何
  // 一个卡住的 op 都会把调用方一起拖住。这里列的三个都是"发一个查询等服务器回话"的类型。
  // 12 s 小于管道客户端默认的 15 s，免得两边先超时的那一个随机化。
  const OP_DEADLINE_MS = {
    'oidb.call': 12000,
    'private.file.download_url': 12000,
    'group.notices': 12000,
    // These wait for a RichMedia completion and have a list-feed fallback,
    // so the outer deadline must leave room for the fallback to finish.
    'group.file.info': 15000,
    'group.file.search': 15000,
  };
  const uidByUin = new Map();
  let cachedSession;
  // Session identity changes invalidate all facts: never reuse mappings across accounts.
  function session() {
    const s = options.getSession();
    if (!s || typeof s !== 'object' || typeof s.then === 'function') fail('NOT_READY', 'QQNT session is not available');
    if (s !== cachedSession) { uidByUin.clear(); cachedSession = s; }
    return s;
  }
  function service(s, type, methods = []) {
    const getter = s[`get${type}Service`];
    const svc = typeof getter === 'function' ? getter.call(s) : null;
    if (!svc || methods.some(m => typeof svc[m] !== 'function')) {
      fail('UNSUPPORTED', `Required ${type} service methods are unavailable`, { service: type, methods });
    }
    return svc;
  }
  function remember(uin, userUid) {
    if (uin === undefined || userUid === undefined) return;
    const key = id(uin, 'uin');
    // A profile that carries no uid is not an error.
    //
    // This is a cache of "uin -> uid facts", so a record without a usable uid simply contributes no fact.
    // Throwing here instead made `get_stranger_info` fail outright on this client: its
    // `getUserDetailInfoByUin` returns `detail.uid` but leaves `detail.simpleInfo.coreInfo.uid` empty, and the
    // caller only needs the uin, nickname, sex and age. Measured: the whole action answered
    // "Service returned an invalid UID" for a perfectly ordinary QQ number.
    const raw = typeof userUid === 'string' ? userUid.trim() : '';
    if (!/^u_[A-Za-z0-9_-]{1,128}$/.test(raw)) return;
    const fact = uid(raw);
    if (uidByUin.has(key) && uidByUin.get(key) !== fact) badResult('Conflicting cached UID facts');
    uidByUin.set(key, fact);
  }
  async function bounded(fn, op, deadlineMs) {
    const budget = deadlineMs === undefined ? timeoutMs : deadlineMs;
    let timer;
    try {
      return await Promise.race([
        Promise.resolve().then(fn),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new ActionError('TIMEOUT', `${op} timed out; completion is unknown and must not be blindly retried`, { op, timeoutMs: budget })), budget); }),
      ]);
    } finally { clearTimeout(timer); }
  }
  async function resolveUid(userId) {
    const uin = id(userId, 'user_id');
    const s = session();
    if (uidByUin.has(uin)) return uidByUin.get(uin);
    if (typeof options.resolveUid === 'function') {
      // Injectors must return verified cached facts only; no synthetic u_<uin> mapping.
      const resolved = await bounded(() => options.resolveUid(uin), 'resolveUid');
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during UID resolution');
      if (resolved !== undefined && resolved !== null) { remember(uin, resolved); return uidByUin.get(uin); }
    }
    const profile = service(s, 'Profile', ['getUidByUin']);
    const facts = profile.getUidByUin('qsick', [uin]); // synchronous cache-map contract
    if (!(facts instanceof Map)) badResult('getUidByUin must return a Map');
    if (facts.has(uin) && facts.get(uin)) {
      remember(uin, facts.get(uin));
      return uidByUin.get(uin);
    }
    // 同步缓存里没有，就试**异步**的资料接口。
    //
    // `getUidByUin` 只读本地缓存：对方最近没在会话里露过面就没有记录，于是以前一律
    // `No verified cached UID mapping`——"第一次见到的人"解析不出 uid，牵连所有需要 uid 的
    // 动作（私聊反应、私聊文件地址、私聊语音）。
    //
    // `getUserDetailInfoByUin` 是异步的、会真的去问服务器，`friend.info` 已经在用它，返回的
    // `detail.uid` 就是我们要的值。这条兜底只加在一次缓存未命中之后：缓存命中时行为和以前完全
    // 相同，不会为每条消息多付一次网络请求。
    if (typeof profile.getUserDetailInfoByUin === 'function') {
      let reason = '';
      try {
        const answer = await profile.getUserDetailInfoByUin(uin);
        const code = object(answer) && answer.result !== undefined ? Number(answer.result) : 0;
        const detail = object(answer) && object(answer.detail) ? answer.detail : null;
        const found = detail && typeof detail.uid === 'string' ? detail.uid : '';
        if (code === 0 && found) {
          remember(uin, found);
          if (session() !== s) fail('NOT_READY', 'QQNT session changed during UID resolution');
          if (uidByUin.has(uin)) return uidByUin.get(uin);
        }
        reason = code === 0 ? 'profile carried no uid' : `result=${code}`;
      } catch (error) {
        reason = String((error && error.message) || error);
      }
      fail('UNSUPPORTED',
        `No verified UID for this user: the cached map has none and the async profile lookup did not answer (${reason.slice(0, 160)})`,
        { user_id: uin });
    }
    fail('UNSUPPORTED', 'No verified cached UID mapping for user', { user_id: uin });
  }
  /**
   * Send one OIDB request, preferring the hook-backed binary path.
   *
   * This mirrors exactly what the `oidb.call` op does, and for a measured reason: sending through
   * `headless_oidb.sendOidb` alone returns `result=145 请求包解析失败` for both 0x8FC_2 and 0xED3_1,
   * while the same body through `sendOidbRaw` succeeds.
   *
   * The difference is the napi2native hook. `sendOidbRaw` installs it before sending; without it the
   * client's transport mangles a Buffer argument, so the server receives a packet it cannot parse.
   * Routing every new OIDB op through this helper means none of them can rediscover that the hard way.
   */
  async function sendOidbThrough(session_, cmd, subCmd, body, timeoutMs, reserved) {
    let binary = null;
    try {
      binary = typeof options.loadModule === 'function'
        ? options.loadModule('headless_groupfile.cjs')
        : require('./headless_groupfile.cjs');
    } catch (error) { binary = null; }
    if (binary && typeof binary.sendOidbRaw === 'function') {
      try {
        await binary.sendOidbRaw(() => session_.getMsgService(), cmd, subCmd, body, {
          require: typeof require === 'function' ? require
            : (options.loadModule && options.loadModule.require),
          reserved,
        });
        return { transport: 'napi2native', name: 'OidbSvcTrpcTcp.0x'
          + Number(cmd).toString(16).toUpperCase() + '_' + subCmd, errorCode: 0 };
      } catch (error) {
        const code = error && error.code;
        // A refusal is an answer: report it rather than retrying through the string path.
        if (code === 'TRANSPORT') throw error;
        // NO_BUFFER: the hook ran but the reply carried nothing usable. The string path may still
        // have an `rsp`, so fall through instead of declaring failure.
      }
    }
    const oidb = typeof options.loadModule === 'function'
      ? options.loadModule('headless_oidb.cjs')
      : require('./headless_oidb.cjs');
    return oidb.sendOidb(() => session_.getMsgService(), cmd, subCmd, body, timeoutMs, 'trpc', reserved);
  }

  // OneBot notices need a QQ number, not a uid; Milky's `FriendRequest.initiator_id` does too.
  // Invert the uin->uid fact cache first, then ask the profile cache once for every uid still
  // missing. A failure here must not fail the listing: unresolved rows simply carry uin 0/empty.
  const uinsOfUids = async (s, targets) => {
    const wanted = [...new Set((targets || []).map((item) => String(item || '')).filter(Boolean))];
    const found = new Map();
    const missing = [];
    for (const uidText of wanted) {
      let hit = '';
      for (const [cachedUin, cachedUid] of uidByUin.entries()) {
        if (cachedUid === uidText && /^\d+$/.test(cachedUin)) { hit = cachedUin; break; }
      }
      if (hit) found.set(uidText, hit); else missing.push(uidText);
    }
    if (!missing.length) return found;
    try {
      const profile = service(s, 'Profile', ['getCoreAndBaseInfo']);
      const info = await profile.getCoreAndBaseInfo('qsick', missing);
      if (info instanceof Map) {
        for (const uidText of missing) {
          const uin = String((info.get(uidText) || {}).coreInfo?.uin || '');
          if (/^\d+$/.test(uin)) { remember(uin, uidText); found.set(uidText, uin); }
        }
      }
    } catch (error) {
      // Profile is an enrichment, not a prerequisite for listing pending requests.
    }
    return found;
  };

  // 从若干候选键里取第一个"有值"的，取不到返回 undefined。
  //
  // 群详情事件的字段名没有公开契约（`getGroupDetailInfo` 的 ACK 不是数据，真数据在
  // `onGroupDetailInfoChange` 里），所以这里按已知的几种写法都试一遍：命中就多给一个字段，
  // 没命中就少一个 —— 不猜值，也不编。
  function pick(source, names) {
    if (!object(source)) return undefined;
    for (const name of names) {
      const value = source[name];
      if (value !== undefined && value !== null && value !== '') return value;
    }
    return undefined;
  }
  function optionalText(value) {
    return typeof value === 'string' ? value : (typeof value === 'number' ? String(value) : '');
  }
  function optionalInteger(value) {
    const number = Number(value);
    return Number.isFinite(number) ? Math.trunc(number) : 0;
  }
  function normalizeGroup(g) {
    if (!object(g) || typeof (g.groupName ?? (g.info || {}).groupName) !== 'string') {
      badResult('Malformed group record');
    }
    const info = object(g.info) ? g.info : {};
    const custom = object(g.customInfo) ? g.customInfo : {};
    const created = pick(g, ['createTime', 'groupCreateTime', 'createTimeStamp', 'create_time'])
      ?? pick(info, ['createdTime', 'createTime', 'groupCreateTime', 'createTimeStamp']);
    const out = { group_id: resultId(g.groupCode, 'groupCode'), group_name: g.groupName,
      member_count: resultInteger(g.memberCount ?? g.memberNum, 'member_count'),
      max_member_count: resultInteger(g.maxMember ?? g.maxMemberNum, 'max_member_count') };
    // Milky 的 GroupEntity 还要求这几项；能拿到就给，拿不到就不写（下游会看到缺失，
    // 比写一个空串更诚实）。
    const remark = pick(g, ['groupRemark', 'remark']) ?? pick(custom, ['remark']);
    const description = pick(g, ['groupMemo', 'fingerMemo', 'groupDesc', 'description'])
      ?? pick(info, ['description', 'groupMemo', 'fingerMemo']);
    const question = pick(g, ['groupQuestion', 'question']) ?? pick(info, ['question']);
    const announcement = pick(g, ['groupNotice', 'announcement']) ?? pick(info, ['announcement']);
    if (remark !== undefined) out.remark = optionalText(remark);
    if (description !== undefined) out.description = optionalText(description);
    if (question !== undefined) out.question = optionalText(question);
    if (announcement !== undefined) out.announcement = optionalText(announcement);
    if (g.isTop !== undefined) out.is_top = Boolean(g.isTop);
    if (created !== undefined) out.create_time = optionalInteger(created);
    const owner = pick(g, ['ownerUin', 'ownerUid']);
    if (owner !== undefined) out.owner = optionalText(owner);
    return out;
  }
  // 这个会话自己的昵称。
  //
  // `options.getIdentity()` 只回 uin/uid —— 本客户端的登录回调就只给这两个，所以昵称一直是空的，
  // 而 QSICK 的状态行（WebUI 账号页与 OneBot get_status 共用同一份）要显示它。这里用一个 Profile
  // 查询补上，并按 uin 缓存：一个进程内昵称不会变，而 `login.info` 在状态路径上被调用，必须便宜。
  //
  // 不用 `service()`：它会直接抛 UNSUPPORTED，而昵称只是装饰——取不到就该退化成空串，
  // 不能让整个 `login.info` 失败（QSICK 靠它判断"这个会话登录了没有"）。
  const selfNickname = { uin: '', value: '' };
  async function resolveSelfNickname(uin, identity) {
    const wanted = String(uin || '');
    const fromIdentity = identity && typeof identity.nickname === 'string' ? identity.nickname : '';
    if (fromIdentity) {
      selfNickname.uin = wanted;
      selfNickname.value = fromIdentity;
      return fromIdentity;
    }
    if (wanted && selfNickname.uin === wanted && selfNickname.value) return selfNickname.value;
    let s = null;
    try { s = options.getSession(); } catch (error) { s = null; }
    if (!s || typeof s !== 'object' || typeof s.then === 'function') return '';
    const userUid = identity && typeof identity.uid === 'string' ? identity.uid : '';
    try {
      if (userUid) {
        const profile = typeof s.getProfileService === 'function' ? s.getProfileService() : null;
        if (profile && typeof profile.getCoreAndBaseInfo === 'function') {
          const info = await profile.getCoreAndBaseInfo('qsick', [userUid]);
          const row = info instanceof Map ? info.get(userUid) : null;
          const nick = row && row.coreInfo && typeof row.coreInfo.nick === 'string' ? row.coreInfo.nick : '';
          if (nick) {
            selfNickname.uin = wanted;
            selfNickname.value = nick;
            return nick;
          }
        }
      }
      if (wanted) {
        const buddy = typeof s.getBuddyService === 'function' ? s.getBuddyService() : null;
        if (buddy && typeof buddy.getUserDetailInfoByUin === 'function') {
          const detail = await buddy.getUserDetailInfoByUin(wanted);
          const nick = detail && typeof detail.nick === 'string' ? detail.nick : '';
          if (nick) {
            selfNickname.uin = wanted;
            selfNickname.value = nick;
            return nick;
          }
        }
      }
    } catch (error) {
      // 取昵称失败不影响登录状态本身。
    }
    return '';
  }
  function normalizeUser(info, expectedUid) {
    if (!object(info) || !object(info.coreInfo) || !object(info.baseInfo)) badResult('Malformed profile record');
    const c = info.coreInfo;
    const userId = resultId(c.uin, 'uin');
    if (expectedUid && c.uid && c.uid !== expectedUid) badResult('Profile UID does not match requested UID');
    // `coreInfo.uid` is empty on some responses (see `remember`); the caller's `expectedUid` is the same fact
    // when it has one, so prefer whichever is present rather than reporting an empty uid.
    const effectiveUid = (typeof c.uid === 'string' && c.uid) || (typeof expectedUid === 'string' ? expectedUid : '');
    remember(c.uin, effectiveUid);
    const out = { user_id: userId, uin: userId, uid: effectiveUid, nickname: typeof c.nick === 'string' ? c.nick : '',
      remark: typeof c.remark === 'string' ? c.remark : '', sex: sex(info.baseInfo.sex), age: resultInteger(info.baseInfo.age, 'age') };
    // `baseInfo` 里还有 `qid` / `longNick` / `categoryId`，以前一个都没往外传，于是 Milky 的
    // FriendEntity / UserProfile 缺 qid 与 bio（个性签名）、FriendEntity 缺 category。
    // 这是同一个响应里已有的字段，取出来不需要额外调用；**只有宿主真的给了才写**——
    // 空串不写，免得给消费者一堆"看起来有其实没有"的字段。
    const qid = pick(info.baseInfo, ['qid']);
    if (qid !== undefined) out.qid = optionalText(qid);
    const longNick = pick(info.baseInfo, ['longNick']);
    if (longNick !== undefined) out.long_nick = optionalText(longNick);
    const categoryId = pick(info.baseInfo, ['categoryId']);
    if (categoryId !== undefined) out.category_id = optionalInteger(categoryId);
    for (const key of ['level', 'country', 'city', 'school']) {
      const value = pick(info.baseInfo, [key]);
      if (value !== undefined) out[key] = typeof value === 'number' ? value : optionalText(value);
    }
    const topTime = pick(c, ['topTime', 'top_time'])
      ?? pick(info.baseInfo, ['topTime', 'top_time'])
      ?? pick(info, ['topTime', 'top_time']);
    if (topTime !== undefined) out.is_top = Boolean(String(topTime) && String(topTime) !== '0');
    return out;
  }
  function normalizeMember(m, groupId) {
    if (!object(m) || typeof m.nick !== 'string' || ![1, 2, 3, 4].includes(m.role)) badResult('Malformed member record');
    const userId = resultId(m.uin, 'uin');
    // Member UID/UIN data is returned to callers, not used as a global buddy/profile fact.
    return { group_id: Number(groupId), user_id: userId, uin: userId, uid: uid(m.uid), nickname: m.nick,
      card: typeof m.cardName === 'string' ? m.cardName : '', role: m.role === 4 ? 'owner' : m.role === 3 ? 'admin' : 'member',
      sex: sex(m.sex), age: resultInteger(m.age, 'age'),
      join_time: resultInteger(m.joinTime, 'joinTime'), last_sent_time: resultInteger(m.lastSpeakTime, 'lastSpeakTime'),
      level: String(resultInteger(m.memberRealLevel, 'memberRealLevel')), title: m.memberSpecialTitle ?? '',
      shut_up_timestamp: resultInteger(m.shutUpTime, 'shutUpTime') };
  }
  function normalizeStatus(info, user) {
    const status = info.status;
    if (status === null || status === undefined) fail('UNSUPPORTED', 'No cached status exists for this user');
    if (!object(status) || status.uid !== user.uid || String(status.uin) !== String(user.uin) || status.status === undefined || status.extStatus === undefined) badResult('Status identity or fields are invalid');
    return { status: resultInteger(status.status, 'status'), ext_status: resultInteger(status.extStatus, 'extStatus') };
  }
  function normalizeRelations(info) {
    const flags = info.relationFlags;
    if (flags === null || flags === undefined) fail('UNSUPPORTED', 'No cached relationship flags exist for this friend');
    if (!object(flags)) badResult('Relationship flags must be an object');
    const out = {};
    // Preserve exact typed native names, especially isBlock versus isBlocked;
    // neither is relabeled as a verified server-side mutual-friend relation.
    for (const key of ['isBlock', 'isBlocked', 'isMsgDisturb', 'isSpecialCareOpen', 'isSpecialCareZone']) {
      if (typeof flags[key] !== 'boolean') badResult(`Missing or invalid relationship flag ${key}`);
      out[key] = flags[key];
    }
    return out;
  }
  async function groupEvent(svc, method, args, eventName, select, timeoutOverrideMs,
    listenerMethods = ['addKernelGroupListener', 'removeKernelGroupListener']) {
    // `timeoutOverrideMs` exists because one deadline does not fit every call. The dispatcher-wide
    // 5 s is right for a listener that fires with a list the client already has; a call that makes
    // the server answer a query first needs longer. Measured: `getSingleScreenNotifies` timed out at
    // 5 s while a request was pending, and the same call with no pending request answered at once.
    const eventTimeoutMs = timeoutOverrideMs === undefined ? timeoutMs
      : integer(timeoutOverrideMs, 'timeoutMs', 1, 120000);
    // Register first so synchronous/early callbacks cannot be lost. ACK success and
    // a matching event are BOTH required. Mutating list deltas are not full lists.
    let handle, timer, accept, rejectEvent;
    let closed = false;
    const event = new Promise((resolve, reject) => { accept = resolve; rejectEvent = reject; });
    const listener = { [eventName]: (...eventArgs) => {
      if (closed) return;
      try { const match = select(...eventArgs); if (match !== undefined) accept(match); }
      catch (error) { rejectEvent(error); }
    } };
    try {
      handle = svc[listenerMethods[0]](listener);
      // Listener handle validation.
      //
      // The kernel returns this handle as a decimal *string* (measured: "12"), not a number.
      // Requiring Number.isSafeInteger here rejected every listener registration -- which is why
      // group.list, group.members and every other event-delivered action failed through the
      // dispatcher while the tool scripts, which only checked for non-null, worked fine.
      //
      // A number is still accepted in case a client build returns one. What is rejected is anything
      // that is not a usable token: null, undefined, an empty string, or a non-numeric value.
      const handleText = (typeof handle === 'number') ? String(handle)
        : (typeof handle === 'string' ? handle.trim() : '');
      if (!(handleText !== '' && /^\d+$/.test(handleText))) {
        badResult(`Group listener registration did not return a valid handle (got ${JSON.stringify(handle)})`);
      }
      const deadline = new Promise((_, reject) => { timer = setTimeout(() => reject(new ActionError('TIMEOUT', `No complete ${eventName} response before timeout`, { timeoutMs: eventTimeoutMs })), eventTimeoutMs); });
      const ack = Promise.resolve().then(() => svc[method](...args)).then(resultCode);
      const [, payload] = await Promise.race([Promise.all([ack, event]), deadline]);
      return payload;
    } finally {
      closed = true;
      clearTimeout(timer);
      if (handle !== undefined && handle !== null && handle !== '') svc[listenerMethods[1]](handle);
    }
  }
  // Group-file calls: method on RichMediaService, result through MsgService's listener.
  //
  // The split is not guesswork. Measured on a live client: RichMediaService has no listener methods
  // at all, and getGroupFileList returns a plain number (a request id) rather than data. the reference implementation's
  // own wrapper shows the intended pairing --
  //
  //     callNormalEventV2('NodeIKernelRichMediaService/getGroupFileList',
  //                       'NodeKernelMsgListener/onGroupFileInfoUpdate', [GroupCode, params], ...)
  //
  // -- and a direct test reproduced it: registering on onGroupFileInfoUpdate and calling with
  // {folderId:'', startIndex:0} yielded {retCode:0, item:[], allFileCount:0}.
  //
  // So this registers on MsgService, calls the RichMedia method, and waits for the event.
  async function richMediaEvent(rm, msg, method, args, eventName, select) {
    let handle, timer, accept, rejectEvent;
    let closed = false;
    const event = new Promise((resolve, reject) => { accept = resolve; rejectEvent = reject; });
    const listener = { [eventName]: (...eventArgs) => {
      if (closed) return;
      try { const match = select(...eventArgs); if (match !== undefined) accept(match); }
      catch (error) { rejectEvent(error); }
    } };
    try {
      handle = msg.addKernelMsgListener(listener);
      const handleText = (typeof handle === 'number') ? String(handle)
        : (typeof handle === 'string' ? handle.trim() : '');
      if (!(handleText !== '' && /^\d+$/.test(handleText))) {
        badResult(`Message listener registration did not return a valid handle (got ${JSON.stringify(handle)})`);
      }
      const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => reject(new ActionError('TIMEOUT',
          `No complete ${eventName} response before timeout`, { timeoutMs })), timeoutMs);
      });
      // The method's return value is a request id, not an ack with a code, so it is not checked for
      // success -- the event carries retCode and that is what decides.
      const called = Promise.resolve().then(() => rm[method](...args));
      const [, payload] = await Promise.race([Promise.all([called, event]), deadline]);
      return payload;
    } finally {
      closed = true;
      clearTimeout(timer);
      if (handle !== undefined && handle !== null && handle !== '') msg.removeKernelMsgListener(handle);
    }
  }
  // Numbers often arrive as decimal strings ("0", "1794938767"). Returning a string where a number is
  // documented would leak into JSON output and break comparisons, so convert when possible and keep
  // undefined when the field is absent -- 0 and "missing" are different facts.
  function numberOrUndefined(value) {
    if (value === undefined || value === null || value === '') return undefined;
    const n = Number(value);
    return Number.isFinite(n) ? n : undefined;
  }
  // Normalises one native file entry.
  //
  // Measured shape: an entry is not flat. It is
  //
  //   { peerId, type, folderInfo: {...} | null, fileInfo: {...} | null }
  //
  // with the meaningful fields one level down. Reading item.fileName directly -- which is what an
  // earlier version did -- yields empty strings for every field while the listing itself looks
  // successful, so a folder can be created and then appear to not exist.
  //
  // Unknown fields are kept under `raw`: busId and the folder id are needed by delete/move/rename,
  // and a later client build may add fields this mapping does not know about.
  function normalizeFileEntry(item, groupId) {
    if (!object(item)) return null;
    const folder = object(item.folderInfo) ? item.folderInfo : null;
    const file = object(item.fileInfo) ? item.fileInfo : null;
    const body = folder || file;
    if (!body) return null;
    const isFolder = folder !== null;
    const entry = {
      group_id: Number(groupId),
      is_folder: isFolder,
      file_id: String(isFolder ? (folder.folderId ?? '') : (file.fileId ?? '')),
      file_name: String(isFolder ? (folder.folderName ?? '') : (file.fileName ?? '')),
      parent_folder_id: String(isFolder ? (folder.parentFolderId ?? '') : (file.parentId ?? '')),
      upload_time: numberOrUndefined(isFolder ? folder.createTime : file.uploadTime),
      modify_time: numberOrUndefined(isFolder ? folder.modifyTime : file.modifyTime),
      uploader: numberOrUndefined(isFolder ? folder.createUin : file.uploaderUin),
      uploader_name: String(isFolder ? (folder.creatorName ?? '') : (file.uploaderName ?? '')),
      file_size: numberOrUndefined(isFolder ? folder.usedSpace : file.fileSize),
      download_times: isFolder ? undefined : numberOrUndefined(file.downloadTimes),
      dead_time: isFolder ? undefined : numberOrUndefined(file.deadTime),
      // Only files carry this, and delete/rename/move all require it.
      bus_id: isFolder ? undefined : numberOrUndefined(file.busId),
      // A folder reports how many files sit inside it.
      total_file_count: isFolder ? numberOrUndefined(folder.totalFileCount) : undefined,
    };
    entry.raw = item;
    return entry;
  }

  // Some RichMedia calls accept the request but never emit their completion
  // event on Linux no-UI clients. The same data is available through the file
  // list feed, which is reliable, so info/search degrade to filtering it.
  function withTimeout(promise, milliseconds, message) {
    let timer;
    return Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(Object.assign(new Error(message), { code: 'TIMEOUT' })), milliseconds);
      }),
    ]).finally(() => clearTimeout(timer));
  }

  async function listGroupFiles(groupId, folderId = '/', count = 200) {
    const live = session();
    const rm = service(live, 'RichMedia', ['getGroupFileList']);
    const msg = service(live, 'Msg', ['addKernelMsgListener', 'removeKernelMsgListener']);
    const response = await richMediaEvent(rm, msg, 'getGroupFileList',
      [groupId, { folderId, startIndex: 0, fileCount: count }],
      'onGroupFileInfoUpdate',
      (payload) => (object(payload) && payload.isEnd === true ? payload : undefined));
    const code = Number(response.retCode);
    if (code !== 0) fail('UPSTREAM', `Group file listing failed: retCode=${code} ${response.retMsg || ''}`.trim());
    return {
      files: (Array.isArray(response.item) ? response.item : [])
        .map(item => normalizeFileEntry(item, groupId)).filter(Boolean),
      all_file_count: response.allFileCount === undefined ? 0 : Number(response.allFileCount),
    };
  }
  // Group member lists, cached per group.
  //
  // `getAllMemberList` is a full re-fetch of every member and takes tens of seconds on a real group --
  // measured 38 s for 59 members and 34 s for 125, and a repeat call was no faster (45 s). A bot consumer
  // asks for this on every message (permission checks, card lookups), so serving it straight from the kernel
  // made every command take tens of seconds.
  //
  // The reference implementation keeps exactly this cache (`GroupApi.groupMemberCache`) and only refetches when it is missing or
  // the caller passes `no_cache`; the O(1) serve is the whole reason its commands are responsive.
  //
  // Freshness: `onGroupMemberListUpdate` bumps a version token in `global.__qsickMemberVersion` (written by
  // the injected listener), and a different token invalidates the entry immediately. That is stricter than
  // the reference implementation's cache, which lives for the whole process regardless of membership changes.
  const memberCache = new Map();
  const memberInflight = new Map();
  // 60 s, deliberately the same as the Python layer's action cache (`runtime._ACTION_CACHE_TTL`).
  //
  // Two caches at different horizons would be worse than one: a membership change would be invisible for
  // whichever is longer. At 60 s the worst-case staleness is a minute -- tolerable for permission checks, and
  // still one real fetch per group per minute instead of one per message.
  const MEMBER_TTL_MS = 60 * 1000;
  // How long past the TTL a list may still be *served* while a refresh runs in the background.
  //
  // Without this, every 60 s one caller pays the full native fetch (measured 14-15 s on a 59- and a
  // 125-member group). Stale-while-revalidate moves that cost off the caller entirely: the only wait left is
  // the very first fetch for a group this process has never seen.
  //
  // A version change still invalidates outright, so a membership change is never served stale.
  const MEMBER_SERVE_MS = 10 * 60 * 1000;
  function memberVersion(groupId) {
    try {
      const table = global.__qsickMemberVersion;
      return table && table[groupId] ? String(table[groupId]) : '';
    } catch (_) { return ''; }
  }
  function cachedMembers(groupId, force) {
    const entry = memberCache.get(groupId);
    if (!entry) return null;
    if (force) return null;
    // A membership change invalidates immediately, whatever the age.
    if (entry.version !== memberVersion(groupId)) return null;
    if (Date.now() - entry.at > MEMBER_TTL_MS) return null;
    return entry.list;
  }
  async function fetchMembers(s, groupId, force, requireCard, requireRole) {
    // One fetch per group at a time: a burst of parallel lookups must not each pay the full cost.
    const running = memberInflight.get(groupId);
    if (running && !force) return running;
    const task = (async () => {
      const svc = service(s, 'Group', ['getAllMemberList']);
      const response = resultCode(await svc.getAllMemberList(groupId, force), 'errCode');
      if (!object(response.result) || response.result.finish !== true || !(response.result.infos instanceof Map) || !Array.isArray(response.result.ids)) badResult('Member response is incomplete or missing result.infos Map / ids');
      const { ids, infos } = response.result;
      const seen = new Set();
      for (const entry of ids) {
        if (!object(entry) || !infos.has(entry.uid) || seen.has(entry.uid)) badResult('Member IDs do not match complete member records');
        seen.add(entry.uid);
      }
      if (seen.size !== infos.size) badResult('Member ID count does not match member records');
      const seenUins = new Set();
      const list = Array.from(infos, ([key, m]) => {
        if (!object(m) || m.uid !== key) badResult('Member UID does not match map key');
        const uin = resultId(m.uin, 'uin');
        if (seenUins.has(uin)) badResult('Multiple member records match the same UIN');
        seenUins.add(uin);
        if (requireCard && typeof m.cardName !== 'string') badResult('Card readback is missing cardName');
        if (requireRole && ![2, 3, 4].includes(m.role)) badResult('Role readback is not a member/admin/owner role');
        return normalizeMember(m, groupId);
      });
      memberCache.set(groupId, { at: Date.now(), version: memberVersion(groupId), list });
      return list;
    })();
    memberInflight.set(groupId, task);
    try { return await task; }
    finally {
      // Only clear our own entry: a forced refresh may have started a second one meanwhile.
      if (memberInflight.get(groupId) === task) memberInflight.delete(groupId);
    }
  }
  async function members(s, groupId, force, requireCard = false, requireRole = false) {
    if (!force) {
      const hit = cachedMembers(groupId, false);
      if (hit) return hit;
      const entry = memberCache.get(groupId);
      // Stale but usable: serve it and refresh in the background, so the caller never pays the fetch.
      // Errors are swallowed on purpose -- the refresh is an optimisation, and its failure must not surface as
      // a failure of a call that was already answered.
      if (entry && entry.version === memberVersion(groupId) && Date.now() - entry.at <= MEMBER_SERVE_MS) {
        fetchMembers(s, groupId, false, false, false).catch(() => {});
        return entry.list;
      }
    }
    return fetchMembers(s, groupId, force, requireCard, requireRole);
  }
  async function confirmKick(s, svc, groupId, userId, deadline) {
    const guard = () => {
      if (Date.now() >= deadline) fail('TIMEOUT', 'group.kick confirmation deadline exceeded; completion is unknown, do not blindly retry', { op: 'group.kick' });
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during kick confirmation');
    };
    const readTarget = async () => {
      guard();
      const rows = await members(s, groupId, true);
      guard();
      return rows.filter(m => String(m.user_id) === userId);
    };
    const before = await readTarget();
    if (before.length > 1) badResult('Multiple member records match the target UIN');
    if (!before.length) fail('NOT_FOUND', 'Target is not in the complete member list; kick not issued');
    const target = before[0];
    guard();
    // kickMemberV2 is the only kick path that returns an inspectable status;
    // the legacy Promise<void> overload gives no objective signal. kickFlag and
    // optFlag meanings are undocumented, so the plain flag (0) is used and the
    // absence of "refuse forever" is stated rather than guessed.
    const ack = await svc.kickMemberV2({
      groupCode: groupId,
      kickFlag: 0,
      kickList: [{ optFlag: 0, optOperate: 0, optMemberUid: target.uid, optBytesMsg: '' }],
      kickListUids: [target.uid],
      kickMsg: ''
    });
    // Measured on this build: the ack carries no integer `result` at all -- `resultCode` therefore
    // reported "Service result is not an integer status" for a kick that had in fact been issued,
    // which turned a working call into a reported failure. The objective signal is the member
    // list, so a missing status is not treated as an error: the confirmation poll below decides,
    // and the raw ack is attached to whatever it decides.
    const ackStatus = summarizeAck(ack);
    // Validate the field the status was actually read from. `resultCode(ack)` used to be called with
    // the default field name, so an ack carrying `errCode` but no `result` still failed with
    // "Service result is not an integer status" -- the same dead end, one layer down.
    if (ackStatus.code !== undefined) resultCode(ack, ackStatus.field);
    for (;;) {
      const after = await readTarget();
      if (!after.length) return ackStatus.code === undefined ? { ack_fields: ackStatus.fields } : {};
      if (after.length > 1) badResult('Multiple member records match the target UIN');
      if (after[0].uid !== target.uid) badResult('Member identity changed during kick confirmation');
      guard();
      await new Promise(resolve => setTimeout(resolve, Math.min(50, Math.max(1, deadline - Date.now()))));
    }
  }
  async function confirmMemberState(s, svc, op, groupId, userId, requested, deadline) {
    const guard = () => {
      if (Date.now() >= deadline) fail('TIMEOUT', `${op} state confirmation deadline exceeded; completion is unknown, do not blindly retry`, { op });
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during state confirmation');
    };
    const isCard = op === 'group.card';
    const readTarget = async () => {
      guard();
      const rows = await members(s, groupId, true, isCard, !isCard);
      guard();
      const found = rows.filter(m => String(m.user_id) === userId);
      if (found.length > 1) badResult('Multiple member records match the target UIN');
      return found[0];
    };
    const matches = member => member && (isCard ? member.card === requested : member.role === (requested === 3 ? 'admin' : 'member'));
    const before = await readTarget();
    if (!before) fail('NOT_FOUND', 'Target is not in the complete member list; mutation not issued');
    if (matches(before)) return {}; // Desired state already verified; no write required.
    if (!isCard && before.role === 'owner') fail('UNSUPPORTED', 'Owner role cannot be changed using the admin/member setter');
    guard();
    // Exactly one writer invocation. Undefined is NOT an acknowledgment. If a
    // build returns an explicit status envelope, reject its failure as well.
    const ack = await (isCard
      ? svc.modifyMemberCardName(groupId, before.uid, requested)
      : svc.modifyMemberRole(groupId, before.uid, requested));
    if (ack !== undefined) resultCode(ack);
    for (;;) {
      const after = await readTarget();
      if (after && after.uid !== before.uid) badResult('Member identity changed during confirmation');
      if (matches(after)) return {};
      guard();
      // Retry only observational reads, never the writer. The outer action
      // deadline also bounds a native read that never resolves.
      await new Promise(resolve => setTimeout(resolve, Math.min(50, Math.max(1, deadline - Date.now()))));
    }
  }
  async function executeInner(op, p, deadline = Date.now() + timeoutMs) {
    if (own(UNRESOLVED, op)) fail('UNSUPPORTED', UNRESOLVED[op], { op });
    if (op === 'login.info') {
      const identity = await options.getIdentity();
      const kicked = object(identity) && identity.kicked === true;
      if (!object(identity) || (identity.logged_in === false && !kicked) || !identity.uin || String(identity.uin) === '0') fail('NOT_READY', 'Login identity is not available');
      // An account is the confirmation. `stage` is reported alongside it and is not a gate.
      //
      // An earlier version also required the injected side to report `ready` (its message listener attached).
      // That looked stricter, but the stage it derives from is rewritten by the 20 s QR refresh and by every
      // retry, so a session that was serving perfectly well reported "not confirmed" in between -- measured as
      // a session alternating between 已登录 and 未登录 every few seconds, and only when more than one session
      // was running, because the extra load made the rewrites overlap.
      //
      // The uin is the honest signal: it exists only after QQ has authenticated this session, and it does not
      // flicker. Anything that genuinely needs the listener waits for the events it is missing anyway.
      const userId = resultId(identity.uin, 'uin');
      // 昵称要自己解析：这个客户端的登录回调只给 uin/uid，`identity.nickname` 一直是空的。
      // QSICK 的状态行（WebUI 账号页与 get_status 共用）要显示昵称，就得由会话自己回答，
      // 而不是让上游去猜或再查一次。
      const nickname = await resolveSelfNickname(userId, identity);
      return {
        user_id: userId, uin: userId, nickname,
        kicked,
        kick_reason: kicked ? String(identity.kick_reason || '') : '',
        security_kicked: kicked && identity.security_kicked === true,
      };
    }
    const friendListOp = ['friend.list', 'friend.categories', 'friend.statuses', 'friend.relations'].includes(op);
    if (!own(REQUIREMENTS, op) && !friendListOp && op !== 'message.send') fail('UNSUPPORTED', `Unsupported operation: ${op}`, { op });
    const s = session();
    if (op === 'message.send') {
      if (typeof options.sendMessage !== 'function') fail('UNSUPPORTED', 'message.send requires an injected verified send handler');
      const out = await options.sendMessage(p, { session: s, resolveUid, messageRefs: options.messageRefs, codec: options.codec });
      if (out === undefined || out === null) badResult('Injected send handler returned no confirmation');
      return out;
    }
    if (friendListOp) {
      const completeFacts = op === 'friend.statuses' || op === 'friend.relations';
      const force = bool(p, 'no_cache');
      if (force) fail('UNSUPPORTED', 'friend.list is cache-backed; forced refresh has no version-independent signature');
      const buddy = service(s, 'Buddy', completeFacts ? ['getBuddyListFromCache', 'hasBuddyList'] : ['getBuddyListFromCache']);
      const profile = service(s, 'Profile', ['getCoreAndBaseInfo']);
      if (typeof buddy.hasBuddyList === 'function' && buddy.hasBuddyList() !== true) fail('NOT_READY', 'Buddy cache has not been initialized');
      // The native binding asserts argc == 2 even though the reference implementation's own TypeScript declaration shows a
      // single `reqType` parameter. Calling with one argument throws
      //
      //     assertion (argc == 2) failed:
      //     NodeIKernelBuddyService::getBuddyListFromCache needs 2 arguments
      //
      // which is what broke get_friend_list for a real client. The second argument is not a result
      // filter: measured on a live client, `0`, `null`, `false`, `{}`, `[]` and a paging object all
      // return the same populated list (16 friends across 2 categories), so the binding only counts
      // arguments and ignores the value. An empty object is passed because it is the least surprising
      // thing to hand a parameter whose meaning is unknown.
      const categories = await buddy.getBuddyListFromCache(0, {});
      if (!Array.isArray(categories)) badResult('Buddy cache did not return categories');
      const uids = new Set();
      for (const c of categories) {
        if (!object(c) || !Array.isArray(c.buddyUids)) badResult('Malformed buddy category');
        for (const u of c.buddyUids) uids.add(uid(u));
      }
      if (!uids.size && typeof buddy.hasBuddyList !== 'function') fail('UNSUPPORTED', 'Cannot distinguish an uninitialized buddy cache from an empty friend list');
      // Argument order is (callfrom, uids), not (uids). Getting it backwards is worse than an error:
      // measured on a live client, `getCoreAndBaseInfo(uids, 'qsick')` returns an **empty Map** rather
      // than throwing, so a wrong order silently produces friends with no profile data.
      //
      // The first argument is a caller label the client uses for logging; any non-empty string works
      // and it appears in diagnostics, so this project's own name is used.
      const profiles = uids.size ? await profile.getCoreAndBaseInfo('qsick', [...uids]) : new Map();
      if (!(profiles instanceof Map)) badResult('Profile lookup did not return a Map');
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during friend lookup');
      const users = new Map([...uids].map(u => [u, normalizeUser(profiles.get(u), u)]));
      if (op === 'friend.list') return [...users.values()];
      if (completeFacts) return [...users].map(([u, user]) => ({ ...user,
        ...(op === 'friend.statuses' ? normalizeStatus(profiles.get(u), user) : { relation_flags: normalizeRelations(profiles.get(u)) }) }));
      return categories.map(c => {
        if (typeof c.categroyName !== 'string' || c.categoryId === undefined || c.categroyMbCount === undefined) badResult('Category metadata is incomplete');
        // Preserve category membership/order, including empty categories; do not
        // silently filter missing profiles or replace server counts with guesses.
        return { categoryId: resultInteger(c.categoryId, 'categoryId'),
          categorySortId: resultInteger(c.categorySortId, 'categorySortId'), categoryName: c.categroyName,
          categoryMbCount: resultInteger(c.categroyMbCount, 'categoryMbCount'),
          onlineCount: resultInteger(c.onlineCount, 'onlineCount'), buddyList: [...new Set(c.buddyUids)].map(u => users.get(u)) };
      });
    }
    if (op === 'friend.unidirectional') {
      // QQ exposes this only as a custom SSO command, not a kernel service. The command is
      // deliberately not an OIDB envelope: its payload is protobuf field 2 = subCommand and
      // field 3 = a JSON request, which is why it goes through sendSsoCmdReqByContend directly.
      //
      // Contract: the reference client GetUnidirectionalFriendList.ts and the other reference implementation
      // oidb-services/profile/get-unidirectional-friend-list.ts, both validated on this client.
      const svc = service(s, 'Msg', ['sendSsoCmdReqByContend']);
      const oidb = require('./headless_oidb.cjs');
      const self = String((global.__qsickLoginBoot || {}).uin || options.getIdentity().uin || '');
      if (!/^\d{1,20}$/.test(self)) fail('NOT_READY', 'The signed-in account is not known yet');
      const request = {
        uint64_uin: self,
        uint64_top: 0,
        uint32_req_num: 99,
        bytes_cookies: '',
      };
      const packet = new oidb.ProtoWriter()
        .varint(2, 0)
        .bytes(3, JSON.stringify(request))
        .toBuffer();
      const response = await svc.sendSsoCmdReqByContend(
        'MQUpdateSvc_com_qq_ti.web.OidbSvc.0xe17_0', packet);
      if (response && typeof response === 'object' && response.result !== undefined
          && response.result !== 0 && !response.rspbuffer && !response.rsp) {
        fail('UPSTREAM', `unidirectional friend list rejected: result=${response.result} ${response.errMsg || ''}`.trim());
      }
      const raw = response && (response.rspbuffer || response.rsp);
      if (!raw) badResult('unidirectional friend list returned no payload');
      const buffer = Buffer.isBuffer(raw) ? raw
        : Buffer.from(typeof raw === 'string' ? raw : String(raw), 'latin1');
      // Some clients return this custom command's protobuf as a JS string whose declared
      // field-4 length is larger than the bytes the binding hands back. The embedded JSON is
      // still complete (measured: 4 rows in 696 bytes with a 765-byte length field), so a
      // strict protobuf decode would reject a perfectly usable answer. Decode the envelope
      // when possible, then fall back to the balanced JSON object in the raw bytes.
      let fields = null;
      try { fields = oidb.decode(buffer); } catch (_) { fields = null; }
      if (fields) {
        const errorCode = Number(firstOf(fields, 3) || 0);
        const errorText = Buffer.from(firstOf(fields, 5) || Buffer.alloc(0)).toString('utf8');
        if (errorCode !== 0) fail('UPSTREAM',
          `unidirectional friend list failed: ${errorCode} ${errorText}`.trim());
      }
      let jsonText = fields
        ? Buffer.from(firstOf(fields, 4) || Buffer.alloc(0)).toString('utf8') : '';
      if (!jsonText) {
        const start = buffer.indexOf(0x7b); // '{'
        if (start < 0) badResult('unidirectional friend list has no JSON body');
        let depth = 0;
        let quoted = false;
        let escaped = false;
        let end = -1;
        for (let at = start; at < buffer.length; at += 1) {
          const byte = buffer[at];
          if (quoted) {
            if (escaped) escaped = false;
            else if (byte === 0x5c) escaped = true;
            else if (byte === 0x22) quoted = false;
          } else if (byte === 0x22) quoted = true;
          else if (byte === 0x7b) depth += 1;
          else if (byte === 0x7d) {
            depth -= 1;
            if (depth === 0) { end = at + 1; break; }
          }
        }
        if (end <= start) badResult('unidirectional friend list has no complete JSON object');
        jsonText = buffer.subarray(start, end).toString('utf8');
      }
      if (!jsonText) badResult('unidirectional friend list has no JSON body');
      let parsed;
      try { parsed = JSON.parse(jsonText); } catch (e) {
        badResult(`unidirectional friend list JSON is invalid (${buffer.length} bytes)`);
      }
      if (!object(parsed) || !Array.isArray(parsed.rpt_block_list)) {
        badResult('unidirectional friend list is missing rpt_block_list');
      }
      if (parsed.ActionStatus !== undefined && parsed.ActionStatus !== 'OK') {
        fail('UPSTREAM', `unidirectional friend list failed: ${parsed.ActionStatus} ${parsed.ErrorInfo || ''}`.trim());
      }
      const decodeField = value => {
        if (typeof value !== 'string' || !value) return '';
        try { return Buffer.from(value, 'base64').toString('utf8'); } catch (_) { return ''; }
      };
      return parsed.rpt_block_list.map(block => {
        if (!object(block)) badResult('unidirectional friend row is not an object');
        const uin = Number(block.uint64_uin);
        return {
          uin: Number.isSafeInteger(uin) ? uin : block.uint64_uin,
          uid: String(block.str_uid || ''),
          nick_name: decodeField(block.bytes_nick),
          age: Number(block.uint32_age) || 0,
          source: decodeField(block.bytes_source),
        };
      });
    }
    if (op === 'friend.info') {
      const uin = id(p.user_id, 'user_id');
      bool(p, 'no_cache');
      const svc = service(s, 'Profile', ['getUserDetailInfoByUin']);
      const r = resultCode(await svc.getUserDetailInfoByUin(uin));
      if (!object(r.detail) || String(r.detail.uin) !== uin) badResult('Profile response does not match requested UIN');
      const out = normalizeUser(r.detail.simpleInfo, r.detail.uid);
      if (String(out.uin) !== uin) badResult('Profile core UIN mismatch');
      return out;
    }
    if (op === 'set_qq_avatar') {
      const filePath = text(p.file_path ?? p.file ?? p.path, 'file_path', false);
      const profile = service(s, 'Profile', ['setHeader']);
      const response = await profile.setHeader(filePath);
      const code = object(response) && response.result !== undefined ? Number(response.result) : 0;
      if (code !== 0) {
        fail('SERVICE_ERROR', String((object(response) && response.errMsg)
          || `setHeader returned ${code}`), { serviceCode: code });
      }
      return { ok: true, file_path: filePath, result: code };
    }
    if (op === 'set_qq_profile') {
      // The kernel call is atomic: omitted fields are overwritten, not preserved. Read the
      // current profile first and merge only the fields the caller actually supplied.
      const identity = await options.getIdentity();
      const selfUin = id(identity.uin, 'uin');
      const profile = service(s, 'Profile', ['modifyDesktopMiniProfile', 'getUserDetailInfoByUin']);
      const current = await profile.getUserDetailInfoByUin(selfUin);
      const detail = object(current) && object(current.detail) ? current.detail : {};
      const simple = object(detail.simpleInfo) ? detail.simpleInfo : {};
      const core = object(simple.coreInfo) ? simple.coreInfo : {};
      const base = object(simple.baseInfo) ? simple.baseInfo : {};
      const oldNick = text(core.nick ?? detail.nick ?? '', 'nickname', true);
      const oldNote = text(base.longNick ?? detail.longNick ?? '', 'personal_note', true);
      const oldSex = Number(base.sex ?? detail.sex ?? 0);
      const nickname = p.nickname === undefined ? oldNick : text(p.nickname, 'nickname', false);
      const personalNote = p.personal_note === undefined ? oldNote : text(p.personal_note, 'personal_note');
      const sex = p.sex === undefined ? (Number.isFinite(oldSex) ? oldSex : 0) : Number(p.sex);
      if (![0, 1, 2].includes(sex)) invalid('sex must be 0, 1 or 2');
      const birthday = object(detail.birthday) ? {
        birthday_year: String(detail.birthday.birthday_year ?? ''),
        birthday_month: String(detail.birthday.birthday_month ?? ''),
        birthday_day: String(detail.birthday.birthday_day ?? ''),
      } : {
        birthday_year: String(detail.birthday_year ?? ''),
        birthday_month: String(detail.birthday_month ?? ''),
        birthday_day: String(detail.birthday_day ?? ''),
      };
      const response = await profile.modifyDesktopMiniProfile({
        nick: nickname, longNick: personalNote || '', sex, birthday, location: undefined,
      });
      const code = object(response) && response.result !== undefined ? Number(response.result) : 0;
      if (code !== 0) {
        fail('SERVICE_ERROR', String((object(response) && response.errMsg)
          || `modifyDesktopMiniProfile returned ${code}`), { serviceCode: code });
      }
      return { nickname, personal_note: personalNote, sex, ok: true };
    }
    if (op === 'friend.delete.oidb') {
      // 0x126B_0 is the packet the two reference implementations use for friend deletion. The kernel's
      // delBuddy currently answers `req0x47d code=18 "取资料失败"` for a normal friend on
      // this build, so the OIDB form is the fallback that can actually complete.
      const userId = id(p.user_id, 'user_id');
      const userUid = await resolveUid(userId);
      const oidb = typeof options.loadModule === 'function'
        ? options.loadModule('headless_oidb.cjs') : require('./headless_oidb.cjs');
      const inner = new oidb.ProtoWriter()
        .varint(1, 130)
        .varint(2, 109)
        .message(3, new oidb.ProtoWriter().varint(1, 8).varint(2, 8).varint(3, 50));
      const body = new oidb.ProtoWriter()
        .message(1, new oidb.ProtoWriter()
          .bytes(1, userUid)
          .message(2, inner)
          .varint(3, bool(p, 'block') ? 1 : 0)
          .varint(4, 1))
        .toBuffer();
      const sent = await sendOidbThrough(s, 0x126B, 0, body, 15000, 0);
      if (sent && sent.errorCode !== undefined && Number(sent.errorCode) !== 0) {
        fail('UPSTREAM', `delete friend OIDB failed: errorCode=${sent.errorCode} ${sent.errorMsg || ''}`.trim());
      }
      return { user_id: Number(userId), uid: userUid, removed: true, via: 'oidb-0x126B_0' };
    }
    if (op === 'friend.delete') {
      const userId = id(p.user_id, 'user_id');
      const userUid = await resolveUid(userId);
      const buddy = service(s, 'Buddy', ['delBuddy', 'getBuddyListFromCache']);
      const response = await buddy.delBuddy({
        uid: userUid,
        tempBlock: bool(p, 'temp_block'),
        tempBothDel: bool(p, 'temp_both_del'),
      });
      if (object(response) && response.result !== undefined && Number(response.result) !== 0) {
        fail('SERVICE_ERROR', String(response.errMsg || `delBuddy returned ${response.result}`));
      }
      // delBuddy is void/unknown on this build. A cached-list readback is the only objective
      // confirmation available here; allow the client a short moment to apply the removal.
      await new Promise(resolve => setTimeout(resolve, 500));
      const categories = await buddy.getBuddyListFromCache(0, {});
      if (!Array.isArray(categories)) badResult('Buddy cache did not return categories');
      const stillThere = categories.some(category => object(category)
        && Array.isArray(category.buddyUids) && category.buddyUids.includes(userUid));
      if (stillThere) {
        fail('SERVICE_ERROR', 'QQ accepted the delete but the friend is still in the buddy cache');
      }
      return { user_id: Number(userId), uid: userUid, removed: true };
    }
    if (op === 'peer.pin') {
      const scene = String(p.message_scene ?? p.scene ?? '').toLowerCase();
      const pinned = bool(p, 'is_pinned', true);
      if (scene === 'group') {
        const groupId = id(p.peer_id ?? p.group_id, 'peer_id');
        const group = service(s, 'Group', ['setTop']);
        await group.setTop(String(groupId), pinned);
        return { message_scene: 'group', peer_id: Number(groupId), is_pinned: pinned, ok: true };
      }
      if (scene === 'friend') {
        const userId = id(p.peer_id ?? p.user_id, 'peer_id');
        const peerUid = await resolveUid(userId);
        const buddy = service(s, 'Buddy', ['setTop']);
        await buddy.setTop(peerUid, pinned);
        return { message_scene: 'friend', peer_id: Number(userId), is_pinned: pinned, ok: true };
      }
      fail('UNSUPPORTED', 'set_peer_pin supports only friend and group scenes');
    }
    if (op === 'modify_custom_face') {
      // 改一条收藏表情的描述。参考实现的 `set_custom_face_desc` 就是这个：
      // `MsgApi.modifyFavEmojiDesc([{emojiId, resId, md5, desc}])`。
      //
      // 这个 op 之前根本不存在——动作在 Python 侧声明为 implemented，载荷却回
      // `Unsupported operation: modify_custom_face`。四个参数都是定位那条表情必需的：
      // `emojiId` 在列表里的位置、`resId`/`md5` 是它在服务端的标识。
      const svc = service(s, 'Msg', ['modifyFavEmojiDesc']);
      const emojiId = integer(p.emoji_id, 'emoji_id', 0, 0x7fffffff);
      const resId = text(p.res_id === undefined ? '' : String(p.res_id), 'res_id', false);
      const md5 = text(p.md5 === undefined ? '' : String(p.md5), 'md5', false);
      if (!/^[0-9a-fA-F]{32}$/.test(md5)) invalid('md5 must be 32 hexadecimal digits');
      // 统一小写再送下去：原生不区分大小写，但两处写法不一致会让日志对不上。
      const normalizedMd5 = md5.toLowerCase();
      // 空描述合法（等于清空），但必须显式给：缺参时不要拿 '' 冒充"调用方想清空"。
      if (p.desc === undefined) invalid('desc is required (an empty string clears it)');
      const desc = text(String(p.desc), 'desc', true);
      await svc.modifyFavEmojiDesc([{ emojiId, resId, md5: normalizedMd5, desc }]);
      return { emoji_id: emojiId, res_id: resId, md5: normalizedMd5, desc };
    }
    if (op === 'fetch_ptt_text') {
      // 语音转文字。与参考实现的 `fetch_ptt_text` 同一套三步：
      //
      //   1. 用 messageRefs 找到那条消息的 peer（native 的 getMsgsByMsgId 要 peer）；
      //   2. `translatePtt2Text(msgId, peer, pttElement)` 让客户端去要转写结果；
      //   3. **重读**消息，从 `pttElement.text` 取结果——第 2 步只返回调用结果，不带文本。
      //
      // 结果不在这里猜：转写失败或没开启时服务端不给文本，就报 NOT_FOUND，不返回空串冒充。
      const msgId = String(id(p.message_id, 'message_id', true));
      const ref = options.messageRefs instanceof Map ? options.messageRefs.get(msgId) : undefined;
      if (!ref) {
        fail('NOT_FOUND', '语音转文字需要先见过这条消息（消息引用不在本会话里）', { message_id: msgId });
      }
      if (!object(ref.peer) || ![1, 2].includes(ref.peer.chatType)) badResult('Invalid native message reference');
      const peer = {
        chatType: ref.peer.chatType,
        peerUid: ref.peer.chatType === 2 ? id(ref.peer.peerUid, 'peerUid') : uid(ref.peer.peerUid),
        guildId: ref.peer.guildId ?? '',
      };
      const svcRead = service(s, 'Msg', ['getMsgsByMsgId']);
      const first = resultCode(await svcRead.getMsgsByMsgId(peer, [String(ref.msgId ?? msgId)]));
      const before = Array.isArray(first && first.msgList) ? first.msgList[0] : null;
      if (!before) fail('NOT_FOUND', '消息不存在或已被撤回', { message_id: msgId });
      const ptt = (Array.isArray(before.elements) ? before.elements : [])
        .find(element => element && Number(element.elementType) === 4);
      if (!ptt) fail('NOT_FOUND', '这条消息里没有语音', { message_id: msgId });
      // 已经有转写结果就不用再问一次（客户端会缓存，但省一次往返）。
      const cached = ptt.pttElement && typeof ptt.pttElement.text === 'string' ? ptt.pttElement.text : '';
      if (!cached) {
        const svcTranslate = service(s, 'Msg', ['translatePtt2Text']);
        resultCode(await svcTranslate.translatePtt2Text(String(ref.msgId ?? msgId), peer, ptt));
        if (session() !== s) fail('NOT_READY', 'QQNT session changed while translating the voice message');
      }
      const second = resultCode(await svcRead.getMsgsByMsgId(peer, [String(ref.msgId ?? msgId)]));
      const after = Array.isArray(second && second.msgList) ? second.msgList[0] : null;
      const translated = (Array.isArray(after && after.elements) ? after.elements : [])
        .map(element => (element && element.pttElement && element.pttElement.text) || '')
        .find(Boolean) || cached;
      if (!translated) {
        fail('NOT_FOUND', '语音转文字没有结果（可能未开启该功能，或转写还在进行）', { message_id: msgId });
      }
      return { message_id: msgId, text: String(translated) };
    }
    if (op === 'set_group_sign') {
      // 群打卡。客户端没有对应内核方法，只能走 OIDB：0xEB7_1。
      //
      // 布局来自参考实现（`packet/transformer/action/GroupSign.ts` 与 `Oidb.0xEB7`）：
      //
      //     1 uin(string)   2 groupUin(string)   3 version("9.0.90")
      //
      // `OidbBase.build(0xEB7, 1, body, false, false)` —— 第四个参数是 isUid，落成 isReserved=0，
      // 与 0x8FC_2 一样：这个字段写 1 服务端会拒包。
      const groupId = id(p.group_id, 'group_id');
      const selfUin = String(options.getIdentity().uin || '');
      if (!/^[1-9]\d*$/.test(selfUin)) fail('NOT_READY', '本号 UIN 未知，无法打卡');
      let oidb;
      try {
        oidb = typeof options.loadModule === 'function'
          ? options.loadModule('headless_oidb.cjs')
          : require('./headless_oidb.cjs');
      } catch (error) {
        fail('UNSUPPORTED', `OIDB module unavailable: ${String((error && error.message) || error).slice(0, 160)}`);
      }
      // 注意外面还包一层：proto 是 `OidbSvcTrpcTcp0XEB7 = { body: ProtoField(2, …) }`，
      // 真正的 `{1 uin, 2 groupUin, 3 version}` 在 **field 2** 里面。第一次按顶层字段写，
      // 服务端回 `result=100001`（命令/报文不被接受）——不是权限问题，是报文形状不对。
      const inner = new oidb.ProtoWriter()
        .bytes(1, Buffer.from(selfUin, 'utf8'))
        .bytes(2, Buffer.from(String(groupId), 'utf8'))
        .bytes(3, Buffer.from('9.0.90', 'utf8'))
        .toBuffer();
      const body = new oidb.ProtoWriter().bytes(2, inner).toBuffer();
      try {
        await sendOidbThrough(s, 0xEB7, 1, body,
          p.timeout_ms === undefined ? 15000 : integer(p.timeout_ms, 'timeout_ms', 1000, 60000), 0);
      } catch (error) {
        fail('UPSTREAM', String((error && error.message) || error).slice(0, 300),
          { command: 0xEB7, sub_command: 1, group_id: groupId });
      }
      return { group_id: Number(groupId), signed: true };
    }
    if (op === 'fetch_custom_face') {
      // 收藏表情列表：原生只有 `MsgService.fetchFavEmojiList(count)`，没有分页参数。
      // 返回的就是 emojiInfoList 数组，元素里带 emojiId/emojiPackageId/md5 等。
      const svc = service(s, 'Msg', ['fetchFavEmojiList']);
      const requested = Number(p.count ?? 0);
      // 原生签名是 4 个参数：('', num, backward, forceRefresh)，只传 num 会断言 argc==4 失败。
      const reply = await svc.fetchFavEmojiList('', requested > 0 ? requested : 100, true, true);
      const list = reply && Array.isArray(reply.emojiInfoList) ? reply.emojiInfoList : [];
      // 必须返回对象：适配层的 PayloadAction 收到裸数组会判 invalid payload。
      return { count: list.length, faces: list };
    }
    if (op === 'user.status') {
      const uin = id(p.user_id, 'user_id');
      if (bool(p, 'no_cache')) fail('UNSUPPORTED', 'User status is a cached profile fact; forced status refresh is not verified');
      const userUid = await resolveUid(uin);
      const svc = service(s, 'Profile', ['getCoreAndBaseInfo']);
      const profiles = await svc.getCoreAndBaseInfo('qsick', [userUid]);
      if (!(profiles instanceof Map)) badResult('Profile lookup did not return a Map');
      const info = profiles.get(userUid);
      const user = normalizeUser(info, userUid);
      if (String(user.uin) !== uin) badResult('Status profile UIN mismatch');
      return normalizeStatus(info, user);
    }
    // Read one message back by id, and page a conversation's history.
    //
    // Both were missing, which left `get_msg` (for anything not already in the local store), `get_group_msg_history`
    // and `get_friend_msg_history` answering "Unsupported operation". A consumer that quotes a message or asks
    // for context therefore failed with nothing useful to fall back on.
    //
    // Shapes follow the reference implementation: `message.get` resolves the peer from the msgId index and returns the message
    // itself, while history returns `{ messages: [...] }`. Both come back normalized, so the Python side runs
    // them through the same `message_json_payload` that received messages use.
    if (op === 'message.read') {
      const msgId = p.message_id === undefined ? '' : String(p.message_id);
      if (!msgId) invalid('message_id is required');
      const ref = options.messageRefs instanceof Map ? options.messageRefs.get(msgId) : undefined;
      let chatType;
      let peerUid;
      let msgSeq;
      if (object(ref) && object(ref.peer) && typeof ref.msgSeq === 'string') {
        chatType = Number(ref.peer.chatType);
        peerUid = String(ref.peer.peerUid);
        msgSeq = ref.msgSeq;
      } else {
        // A message not indexed by this process still has a conversation on the event the
        // caller received. The read receipt is per-conversation, so a peer and a sequence
        // are sufficient -- but only when the caller actually supplied both.
        const groupId = p.group_id === undefined ? undefined : id(p.group_id, 'group_id');
        const userId = p.user_id === undefined ? undefined : id(p.user_id, 'user_id');
        if (groupId !== undefined) {
          chatType = 2;
          peerUid = String(groupId);
        } else if (userId !== undefined) {
          chatType = 1;
          peerUid = await resolveUid(userId);
        } else {
          fail('NOT_FOUND', 'No cached message reference; pass group_id or user_id with message_seq');
        }
        msgSeq = text(p.message_seq === undefined ? '' : String(p.message_seq), 'message_seq');
        if (!msgSeq || msgSeq === '0') {
          invalid('message_seq is required when the message is not cached');
        }
      }
      if (chatType !== 1 && chatType !== 2) fail('UNSUPPORTED', 'Read receipts support only C2C and group messages');
      const oidb = typeof options.loadModule === 'function'
        ? options.loadModule('headless_oidb.cjs')
        : require('./headless_oidb.cjs');
      // Read up to `message_seq`, not the whole conversation.
      //
      // `Msg.setMsgRead(peer)` takes no sequence, so a Milky
      // mark_message_as_read(message_seq=N) previously marked every message in
      // the conversation. Acidify's ReportMessageRead uses this same
      // `trpc.msg.msg_svc.MsgService.SsoReadedReport` request.
      const report = new oidb.ProtoWriter();
      if (chatType === 2) {
        report.message(1, new oidb.ProtoWriter()
          .varint(1, Number(peerUid))
          .varint(2, Number(msgSeq)));
      } else {
        const sentAt = p.time === undefined || p.time === ''
          ? Math.floor(Date.now() / 1000)
          : integer(p.time, 'time', 0, 4294967295);
        report.message(2, new oidb.ProtoWriter()
          .bytes(2, peerUid)
          .varint(3, sentAt)
          .varint(4, Number(msgSeq)));
      }
      try {
        const svc = service(s, 'Msg', ['sendSsoCmdReqByContend']);
        const response = await svc.sendSsoCmdReqByContend(
          'trpc.msg.msg_svc.MsgService.SsoReadedReport', report.toBuffer());
        if (object(response) && response.result !== undefined
            && Number(response.result) !== 0 && !response.rspbuffer && !response.rsp) {
          fail('SERVICE_ERROR', String(response.errMsg
            || `SsoReadedReport returned ${response.result}`));
        }
        return { message_id: msgId, message_seq: msgSeq, chat_type: chatType === 2 ? 'group' : 'private',
          read: true, via: 'SsoReadedReport' };
      } catch (seqError) {
        // The custom SSO channel is lossy for binary bodies on some Windows
        // builds ("request body decode failed"). Keep the API usable, but be
        // explicit that this fallback marks the whole conversation.
        const legacy = service(s, 'Msg', ['setMsgRead']);
        const peer = { chatType, peerUid: String(peerUid), guildId: '' };
        const fallback = await legacy.setMsgRead(peer);
        if (object(fallback) && fallback.result !== undefined && Number(fallback.result) !== 0) {
          fail('SERVICE_ERROR', String(fallback.errMsg || 'The read receipt was refused'));
        }
        return { message_id: msgId, message_seq: msgSeq,
          chat_type: chatType === 2 ? 'group' : 'private', read: true,
          via: 'setMsgRead-fallback', sequence_fallback: String(seqError && seqError.message || seqError).slice(0, 200) };
      }
    }
    if (op === 'message.get') {
      const msgId = id(p.message_id, 'message_id', true);
      const ref = options.messageRefs instanceof Map ? options.messageRefs.get(msgId) : undefined;
      // No record means no peer, and a message cannot be fetched without one. 参考实现 answers "娑堟伅涓嶅瓨鍦?
      // here for the same reason: the id was never seen in this session.
      if (!ref) fail('NOT_FOUND', '娑堟伅涓嶅瓨鍦? this message id was never seen in this session', { message_id: msgId });
      if (!object(ref.peer) || ![1, 2].includes(ref.peer.chatType)) badResult('Invalid native message reference');
      const peer = {
        chatType: ref.peer.chatType,
        peerUid: ref.peer.chatType === 2 ? id(ref.peer.peerUid, 'peerUid') : uid(ref.peer.peerUid),
        guildId: ref.peer.guildId ?? ''
      };
      const svc = service(s, 'Msg', ['getMsgsByMsgId']);
      const response = resultCode(await svc.getMsgsByMsgId(peer, [String(ref.msgId ?? msgId)]));
      if (session() !== s) fail('NOT_READY', 'QQNT session changed while reading the message');
      const list = Array.isArray(response.msgList) ? response.msgList : [];
      if (!list.length) fail('NOT_FOUND', '娑堟伅涓嶅瓨鍦ㄦ垨宸茶鎾ゅ洖');
      const mapped = options.codec.normalizeMessage(list[0], String(options.getIdentity().uin || ''), {});
      if (!mapped) badResult('Message could not be normalized');
      return mapped;
    }
    if (op === 'history.group' || op === 'history.private') {
      const isGroup = op === 'history.group';
      const peerId = isGroup ? id(p.group_id, 'group_id', true) : id(p.user_id, 'user_id', true);
      const count = Math.max(1, Math.min(100, Number(p.count) || 20));
      const reverse = bool(p, 'reverse_order') || bool(p, 'reverseOrder');
      // `message_seq` is the anchor. the reference implementation treats "absent", "0" and "" alike: all mean "latest".
      const rawSeq = p.message_seq;
      const hasSeq = rawSeq !== undefined && rawSeq !== null
        && !(String(rawSeq) === '' || String(rawSeq) === '0');
      let peer;
      if (isGroup) {
        peer = { chatType: 2, peerUid: peerId, guildId: '' };
      } else {
        // A private conversation is addressed by the peer's uid, not its uin. Use the dispatcher's own
        // `resolveUid`: it checks cached facts and then the native `Profile.getUidByUin` cache. Calling
        // `options.resolveUid` directly only sees locally observed pairs and returns undefined for anyone we
        // have not exchanged a message with yet -- which surfaced as "Service returned an invalid UID".
        peer = { chatType: 1, peerUid: await resolveUid(peerId), guildId: '' };
      }
      const svc = service(s, 'Msg', hasSeq
        ? ['getMsgsIncludeSelf']
        : ['getAioFirstViewLatestMsgs']);
      const response = resultCode(hasSeq
        ? await svc.getMsgsIncludeSelf(peer, String(rawSeq), count, reverse)
        : await svc.getAioFirstViewLatestMsgs(peer, count));
      if (session() !== s) fail('NOT_READY', 'QQNT session changed while reading history');
      let list = Array.isArray(response.msgList) ? response.msgList : [];
      // `getMsgsIncludeSelf` takes an order argument; `getAioFirstViewLatestMsgs` does not, so the anchorless
      // path has to reverse the page itself. Without this `reverse_order` was accepted and silently ignored --
      // measured: [1308, 1309, 1310] whichever way it was set.
      if (reverse && !hasSeq) list = list.slice().reverse();
      const selfUin = String(options.getIdentity().uin || '');
      const messages = [];
      for (const raw of list) {
        try {
          const mapped = options.codec.normalizeMessage(raw, selfUin, {});
          if (!mapped) continue;
          messages.push(mapped);
          // Index what we just read.
          //
          // `get_msg` resolves a message's peer from this map, and without indexing history results it could
          // only answer for messages that arrived while this process was running -- so quoting anything older
          // returned "娑堟伅涓嶅瓨鍦?. 参考实现的 MessageUnique accumulates the same way, from every message it maps.
          try {
            if (mapped.native && options.messageRefs instanceof Map) {
              options.messageRefs.set(mapped.message_id, mapped.native);
              while (options.messageRefs.size > 10000) {
                options.messageRefs.delete(options.messageRefs.keys().next().value);
              }
            }
          } catch (_) { /* indexing is best-effort */ }
        } catch (_) { /* one unreadable record must not drop the page */ }
      }
      return { messages };
    }
    if (op === 'message.recall') {
      const msgId = id(p.message_id, 'message_id', true);
      const ref = options.messageRefs instanceof Map ? options.messageRefs.get(msgId) : undefined;
      if (!ref) fail('NOT_FOUND', 'No native message reference for recall', { message_id: msgId });
      if (!object(ref.peer) || String(ref.msgId) !== msgId || ![1, 2].includes(ref.peer.chatType)) badResult('Invalid native message reference');
      const peer = { chatType: ref.peer.chatType, peerUid: ref.peer.chatType === 2 ? id(ref.peer.peerUid, 'peerUid') : uid(ref.peer.peerUid), guildId: ref.peer.guildId ?? '' };
      const svc = service(s, 'Msg', ['recallMsg']);
      resultCode(await svc.recallMsg(peer, [msgId]));
      return {};
    }
    if (op === 'group.list') {
      const force = bool(p, 'no_cache');
      const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
      return groupEvent(svc, 'getGroupList', [force], 'onGroupListUpdate', (type, list) => {
        if (type !== 0 && type !== 1) return undefined;
        if (!Array.isArray(list)) badResult('Full group-list event is missing its list');
        return list.map(normalizeGroup);
      });
    }
    // Ops that do NOT require a group_id.
    //
    // Every op below falls through to `id(p.group_id, 'group_id')`, which throws when the field is absent.
    // That is right for the group-scoped ops -- they genuinely need one -- but wrong for anything that can
    // also address a private chat, and wrong for the ops that take no target at all.
    //
    // Measured: `send_private_forward_msg` ({user_id, messages:[node鈥}) failed with "group_id must be a
    // positive canonical decimal ID" even though the handler below resolves `user_id` into a private
    // destination perfectly well. It never got the chance: this check ran first.
    const NO_GROUP_ID_OPS = new Set([
      'friend.like', 'friend.unidirectional', 'friend.delete', 'friend.delete.oidb',
      'set_qq_avatar', 'set_qq_profile',
      'message.read', 'peer.pin', 'cache.clean', 'forward.get', 'forward.get.by_resid',
    'media.download', 'recent.list',
      'message.reactions', 'message.emoji_like', 'system.ocr', 'system.rkey', 'system.oidb_probe',
      // Addresses a chat by `scope`: a group by group_id, a private chat by user_id. Without the
      // exemption the private branch was unreachable -- it failed on the group_id check first.
      'media.url',
      // A raw OIDB call addresses nothing by itself: the command and its body are the whole request,
      // and the target (if any) is encoded inside `body_hex`. Without this exemption it failed with
      // "group_id must be a positive canonical decimal ID" before its own branch was reached.
      'oidb.call',
      // Pure introspection: it reads property names off a service getter and takes no target.
      'service.methods',
      'service.call',
      // Same reasoning for the private-file ops: they are addressed by `user_id`, and one of them
      // takes no target at all.
      // Neither addresses a group by id: one lists notices across groups, the other names its
      // target by `seq`.
      'group.notices', 'group.request.operate',
      // Pending friend requests (both buckets) address nothing: they list what the kernel holds.
      // Without this exemption the probe failed on the group_id check before reaching its branch.
      'friend.requests', 'friend.requests.doubt', 'friend.approve', 'friend.approve.doubt',
      // A poke is addressed by `user_id` and may target a group OR a private chat. Requiring
      // `group_id` up front would reject the private case before its own branch could look at it.
      'poke.send',
      'upload_private_file', 'private.file.download_url',
      // 闪传按 `file_set_id` 寻址，既不是群也不是私聊；不豁免会在到达自己的分支前
      // 先被 group_id 预检拒掉（实测：`group_id must be a positive canonical decimal ID`）。
      'flash.list', 'flash.file_url',
      // 在线文件按 user_id 寻址（参考实现的 schema 只有 user_id，全部是私聊），
      // 同样不该被 group_id 预检挡在前面。
      'online_file.list', 'online_file.send', 'online_file.receive', 'online_file.refuse',
      'online_file.cancel',
      'emoji.favorites', 'emoji.favorite.add', 'emoji.favorite.remove',
      // Destination is resolved by the handler from group_id OR user_id.
      'forward.send',
      // Ark sharing for a friend is addressed by user_id, not group_id.
      'friend.share_ark',
      // Same: its handler reads `group_id` and `user_id` as alternatives and rejects only when both are
      // absent. Without this exemption the private half was unreachable -- measured, `{user_id, count}`
      // failed with the group_id message while `{group_id, count}` worked.
      'message.history',
    ]);
    // qzone.* is exempt by prefix: those ops are HTTP calls keyed by the account, not by a group. Without the
    // exemption the handler below was unreachable -- measured, qzone.feeds answered "group_id must be a positive
    // canonical decimal ID" and the reason the op exists for was never printed.
    const groupId = (NO_GROUP_ID_OPS.has(op) || op.startsWith('qzone.')) ? '' : id(p.group_id, 'group_id');
    if (op === 'group.share_link') {
      const needShortUrl = bool(p, 'need_short_url', true);
      const srcId = integer(p.src_id === undefined ? 73 : p.src_id, 'src_id', 0, 2147483647);
      const additionalParam = text(p.additional_param === undefined ? '' : p.additional_param, 'additional_param');
      const svc = service(s, 'Group', ['getJoinGroupLink']);
      const response = resultCode(await svc.getJoinGroupLink({ groupCode: groupId, srcId, needShortUrl, additionalParam }));
      if (typeof response.url !== 'string' || !response.url.trim() || response.url.includes('\0')) badResult('Group share link is missing or invalid');
      return { url: response.url }; // Native data only; never fetch/open the URL.
    }
    if (op === 'friend.share_ark') {
      const userId = id(p.user_id, 'user_id');
      const phone = (p.phone_number === undefined || p.phone_number === '') ? '' : text(p.phone_number, 'phone_number', false);
      const svc = service(s, 'Buddy', ['getBuddyRecommendContactArkJson']);
      const response = await svc.getBuddyRecommendContactArkJson(String(userId), phone);
      if (object(response) && response.result !== undefined && Number(response.result) !== 0) {
        fail('UPSTREAM', String(response.errMsg || `getBuddyRecommendContactArkJson returned ${response.result}`), { serviceCode: Number(response.result) });
      }
      if (!object(response) || typeof response.arkMsg !== 'string' || !response.arkMsg) {
        badResult('Friend share card is missing arkMsg');
      }
      return { ark_msg: response.arkMsg };
    }
    if (op === 'group.share_ark') {
      const svc = service(s, 'Group', ['getGroupRecommendContactArkJson']);
      const response = await svc.getGroupRecommendContactArkJson(groupId);
      if (!object(response)) badResult('Group share card returned no object');
      if (response.result !== undefined && Number(response.result) !== 0) {
        fail('UPSTREAM', String(response.errMsg || `getGroupRecommendContactArkJson returned ${response.result}`), { serviceCode: Number(response.result) });
      }
      if (typeof response.arkJson !== 'string') badResult('Group share card is missing arkJson');
      let card;
      try { card = JSON.parse(response.arkJson); } catch { badResult('Group share card is not JSON'); }
      if (!object(card)) badResult('Group share card must be a JSON object');
      return { ark_json: response.arkJson }; // Preserve original JSON; no send side effect.
    }
    if (op === 'group.card' || op === 'group.admin') {
      const userId = id(p.user_id, 'user_id');
      const requested = op === 'group.card' ? text(p.card === undefined ? '' : p.card, 'card') : (bool(p, 'enable', true) ? 3 : 2);
      const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
      return confirmMemberState(s, svc, op, groupId, userId, requested, deadline);
    }
    if (op === 'group.kick') {
      const userId = id(p.user_id, 'user_id');
      const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
      return confirmKick(s, svc, groupId, userId, deadline);
    }
    if (op === 'group.at_all_remain') {
      const svc = service(s, 'Group', ['getGroupRemainAtTimes']);
      const response = resultCode(await svc.getGroupRemainAtTimes(groupId), 'errCode');
      const at = response.atInfo;
      if (!object(at) || typeof at.canAtAll !== 'boolean' || at.RemainAtAllCountForUin === undefined || at.RemainAtAllCountForGroup === undefined) badResult('At-all quota response is incomplete');
      return { can_at_all: at.canAtAll,
        remain_at_all_count_for_group: resultInteger(at.RemainAtAllCountForGroup, 'RemainAtAllCountForGroup'),
        remain_at_all_count_for_uin: resultInteger(at.RemainAtAllCountForUin, 'RemainAtAllCountForUin') };
    }
    if (op === 'service.call') {
      // Call one method on one service, with arguments supplied by the caller.
      //
      // Diagnostic, and honest about it: the four capabilities that have no op of their own -- a
      // member's title, a reaction, a nudge, a join request -- were blocked on not knowing the
      // argument shapes. Calling with no arguments and reading the error reveals them; inventing a
      // struct shape and shipping an op around it produces a failure that is much harder to read.
      //
      // `args` is passed through untouched. Vanilla JS objects are what these methods take, and
      // marshalling them here would be a second, wrong schema.
      const serviceName = text(p.service === undefined ? '' : String(p.service));
      if (!/^[A-Za-z]+$/.test(serviceName)) invalid('service must be a plain name such as Msg or Group');
      const method = text(p.method === undefined ? '' : String(p.method));
      if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(method)) invalid('method must be a plain identifier');
      if (p.args !== undefined && !Array.isArray(p.args)) invalid('args must be an array');
      const args = Array.isArray(p.args) ? p.args : [];
      if (args.length > 24) invalid('args may hold at most 24 entries');
      const s = session();
      const getter = s[`get${serviceName}Service`];
      if (typeof getter !== 'function') {
        fail('UNSUPPORTED', `this client has no get${serviceName}Service`, { service: serviceName });
      }
      const svc = getter.call(s);
      if (!svc || typeof svc !== 'object') fail('UNSUPPORTED', `get${serviceName}Service returned nothing`);
      if (typeof svc[method] !== 'function') {
        fail('UNSUPPORTED', `${serviceName} service has no method ${method}`, {
          service: serviceName, method,
          methods: Object.getOwnPropertyNames(Object.getPrototypeOf(svc) || {})
            .filter(key => key !== 'constructor').sort().slice(0, 500),
        });
      }
      let raw;
      try {
        raw = await Promise.resolve(svc[method](...args));
      } catch (error) {
        // The complaint is the payload: it names the missing property or the wrong type, which is
        // exactly what a caller probing an unpublished signature needs.
        fail('UPSTREAM', `${serviceName}.${method}: ${String((error && error.message) || error).slice(0, 300)}`,
          { service: serviceName, method, args });
      }
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during service call');
      // Result is reported as-is when JSON can express it; a Map or a class instance is described
      // rather than silently serialised into an empty object.
      let result;
      try {
        result = raw === undefined ? null : JSON.parse(JSON.stringify(raw));
      } catch (error) {
        result = { unserialisable: String((raw && raw.constructor && raw.constructor.name) || typeof raw) };
      }
      return {
        service: serviceName,
        method,
        arg_count: args.length,
        result,
        // A void method returning nothing is still a successful call, and worth saying plainly.
        returned: raw === undefined ? 'undefined' : typeof raw,
      };
    }
    if (op === 'service.methods') {
      // List what the client's service objects actually expose.
      //
      // `service: "*"` surveys every `getXxxService` on the session in one call. That matters
      // because only one question is being asked -- does this client have a method for a member's
      // title, a reaction, a nudge, a join request? -- and asking it one service at a time means one
      // session rebuild per guess.
      //
      // Read-only and side-effect free: it reads property names off the getters and calls nothing.
      // That is the point: "the client cannot do X" and "nobody found where X lives" look identical
      // from the outside, and only one of them is true.
      const wanted = text(p.service === undefined ? '' : String(p.service));
      const needle = text(p.contains === undefined ? '' : String(p.contains)).toLowerCase();
      const s = session();

      const methodNames = (svc) => {
        // Walk the prototype chain: these are class instances, so the methods sit one or more
        // levels up from the own properties.
        //
        // Property *descriptors* are read rather than values: `svc[key]` would invoke an accessor,
        // and a survey that can run arbitrary getters is not the read-only thing it claims to be.
        const found = new Set();
        let cursor = svc;
        let depth = 0;
        // Stop before `Object.prototype`: every object inherits `hasOwnProperty`,
        // `__defineGetter__` and friends, and listing eleven of those under every service buries
        // the methods the caller actually asked about.
        while (cursor && cursor !== Object.prototype && depth < 6) {
          for (const key of Object.getOwnPropertyNames(cursor)) {
            if (key === 'constructor') continue;
            const descriptor = Object.getOwnPropertyDescriptor(cursor, key);
            if (descriptor && typeof descriptor.value === 'function') found.add(key);
          }
          cursor = Object.getPrototypeOf(cursor);
          depth += 1;
        }
        const all = Array.from(found).sort();
        return needle ? all.filter(key => key.toLowerCase().includes(needle)) : all;
      };

      if (wanted === '*') {
        // Every service reachable from the session.
        const getters = new Set();
        let cursor = s;
        let depth = 0;
        while (cursor && cursor !== Object.prototype && depth < 6) {
          for (const key of Object.getOwnPropertyNames(cursor)) {
            if (/^get[A-Za-z]+Service$/.test(key)) getters.add(key);
          }
          cursor = Object.getPrototypeOf(cursor);
          depth += 1;
        }
        const services = {};
        let total = 0;
        for (const getter of Array.from(getters).sort()) {
          const name = getter.slice(3, -'Service'.length);
          let methods = [];
          try {
            const svc = s[getter]();
            if (!svc || typeof svc !== 'object') {
              services[name] = { error: 'returned nothing', methods: [] };
              continue;
            }
            methods = methodNames(svc);
          } catch (error) {
            services[name] = { error: String((error && error.message) || error).slice(0, 160), methods: [] };
            continue;
          }
          // Without a filter the full list would be enormous (Group alone has 243 methods), so an
          // unfiltered survey reports only services that have something worth showing and counts the
          // rest.
          if (!needle) {
            services[name] = { total: methods.length };
            total += methods.length;
            continue;
          }
          if (methods.length) services[name] = { total: methods.length, methods };
          total += methods.length;
        }
        return { service: '*', filtered: Boolean(needle), total, services };
      }

      if (!/^[A-Za-z]+$/.test(wanted)) invalid('service must be a plain name such as Msg, or "*"');
      const getter = s[`get${wanted}Service`];
      if (typeof getter !== 'function') {
        fail('UNSUPPORTED', `this client has no get${wanted}Service`, {
          service: wanted,
          getters: Object.getOwnPropertyNames(s).filter(key => /^get[A-Za-z]+Service$/.test(key)).slice(0, 40),
        });
      }
      const svc = getter.call(s);
      if (!svc || typeof svc !== 'object') fail('UNSUPPORTED', `get${wanted}Service returned nothing`);
      const matched = methodNames(svc);
      return { service: wanted, filtered: Boolean(needle), matched: matched.length,
               methods: matched.slice(0, 500) };
    }
    if (op === 'oidb.call') {
      // Send one OIDB command and hand back QQ's status plus the raw body.
      //
      // The envelope, the command-name style (`OidbSvcTrpcTcp.0x….sub` routes where the plain style
      // does not, per headless_oidb.cjs) and the decode all live in that module already; this is the
      // thin seam that makes them reachable from an action instead of only from rkey handling.
      const command = integer(p.command, 'command', 1, 0x7fffffff);
      const subCommand = integer(p.sub_command === undefined ? 0 : p.sub_command,
        'sub_command', 0, 0xffff);
      const bodyHex = text(p.body_hex === undefined ? '' : String(p.body_hex));
      if (bodyHex && !/^[0-9a-fA-F]*$/.test(bodyHex)) invalid('body_hex must be hexadecimal');
      if (bodyHex.length % 2 !== 0) invalid('body_hex must contain whole bytes');
      let oidb;
      try {
        oidb = typeof options.loadModule === 'function'
          ? options.loadModule('headless_oidb.cjs')
          : require('./headless_oidb.cjs');
      } catch (error) {
        fail('UNSUPPORTED', `OIDB module unavailable: ${String((error && error.message) || error).slice(0, 160)}`);
      }
      const body = Buffer.from(bodyHex, 'hex');
      const style = text(p.style === undefined ? '' : String(p.style));
      if (style && !['plain', 'trpc', 'lower'].includes(style)) {
        invalid('style must be one of plain / trpc / lower');
      }
      // `isReserved` is not a constant across commands: 0x8FC_2 (set a member's title) is sent with
      // 0 by the reference implementation's own builder, and always writing 1 makes the server reject the packet.
      const reserved = p.reserved === undefined ? 1
        : integer(p.reserved, 'reserved', 0, 1);
      // Prefer the binary-safe path: `headless_groupfile.sendOidbRaw` installs the napi2native
      // hook (inithook.node) and reads `rspbuffer` instead of the lossy string form. It is the same
      // transport group-file download uses, and the hook is what makes a binary reply legible.
      //
      // The plain `headless_oidb.sendOidb` remains as the fallback for a client where the hook
      // cannot be installed; a caller can tell which one ran from `transport` in the result.
      let binary = null;
      // Why the hook-backed path was abandoned, when it was. Empty means it either ran or was never
      // available at all; a message here means it ran and had nothing usable to hand back.
      let binaryNote = '';
      try {
        binary = typeof options.loadModule === 'function'
          ? options.loadModule('headless_groupfile.cjs')
          : require('./headless_groupfile.cjs');
      } catch (error) {
        binary = null;
      }
      if (binary && typeof binary.sendOidbRaw === 'function') {
        try {
          const raw = await binary.sendOidbRaw(() => s.getMsgService(), command, subCommand, body, {
            require: typeof require === 'function' ? require : (options.loadModule && options.loadModule.require),
            // Forwarding this is the whole point: `sendOidbRaw` used to hardcode `isReserved = 1`,
            // so `reserved: 0` never reached the packet while the result below still echoed it back.
            reserved,
            style,
          });
          const buffer = Buffer.isBuffer(raw) ? raw : Buffer.from(raw || []);
          return {
            command: Number(command),
            sub_command: Number(subCommand),
            reserved: Number(reserved),
            resolved: style === 'plain'
              ? `OidbSvc.0x${Number(command).toString(16).toUpperCase()}_${Number(subCommand)}`
              : style === 'lower'
                ? `OidbSvcTrpcTcp.0x${Number(command).toString(16).toLowerCase()}_${Number(subCommand)}`
                : `OidbSvcTrpcTcp.0x${Number(command).toString(16).toUpperCase()}_${Number(subCommand)}`,
            transport: 'napi2native',
            error_code: 0,
            error_message: '',
            body_hex: buffer.toString('hex'),
            body_size: buffer.length,
          };
        } catch (error) {
          const code = error && error.code;
          // A refusal from the server is an answer, not a transport failure -- report it as such.
          if (code !== 'TRANSPORT' && code !== 'NO_BUFFER') {
            fail('UPSTREAM', String((error && error.message) || error).slice(0, 300),
              { command, sub_command: subCommand, transport: 'napi2native' });
          }
          if (code === 'TRANSPORT') {
            fail('UPSTREAM', String((error && error.message) || error).slice(0, 300),
              { command, sub_command: subCommand, transport: 'napi2native' });
          }
          // NO_BUFFER: fall through to the string path, which may still have an `rsp`.
          // Remember why, so the caller can tell "the hook is not installed" from "the reply was
          // empty" without guessing -- the fallback used to report the same shape for both.
          binaryNote = String((error && error.message) || error).slice(0, 200);
        }
      }
      let decoded;
      try {
        decoded = await oidb.sendOidb(() => s.getMsgService(), command, subCommand, body,
          p.timeout_ms === undefined ? 10000 : integer(p.timeout_ms, 'timeout_ms', 1000, 60000),
          style, reserved);
        decoded = decoded || {};
        decoded.transport = 'sendSsoCmdReqByContend';
      } catch (error) {
        // A refusal here is QQ's answer, not a bug in the caller: report it as upstream so the
        // difference between "the command is not routed" and "the payload was wrong" survives.
        fail('UPSTREAM', String((error && error.message) || error).slice(0, 300), {
          command, sub_command: subCommand,
        });
      }
      const responseBody = decoded && (decoded.body || decoded.payload);
      const buffer = Buffer.isBuffer(responseBody) ? responseBody
        : Buffer.from(responseBody || []);
      // The exact envelope that went out, not a reconstruction from the parameters.
      //
      // Two rounds were spent on 0x8FC_2 assuming `reserved` reached the wire because the result
      // echoed it back; it had not. Reporting the bytes makes that class of mistake impossible to
      // repeat -- and lets a caller diff against another client's request byte for byte.
      let sentHex = '';
      try {
        sentHex = oidb.encodeOidb(command, subCommand, body, reserved).toString('hex');
      } catch (error) { sentHex = ''; }
      return {
        command: Number(command),
        sub_command: Number(subCommand),
        reserved: Number(reserved),
        request_hex: sentHex,
        request_size: sentHex ? sentHex.length / 2 : 0,
        // Present only when the binary path was tried and gave up; see `binaryNote`.
        binary_note: binaryNote,
        // Which sender actually ran. A caller probing an unmapped command needs to know whether it
        // used the hook-backed binary path or the older string one.
        transport: decoded && decoded.transport ? String(decoded.transport) : '',
        // The name that actually worked, reported by the transport rather than reconstructed here.
        resolved: decoded && decoded.name ? String(decoded.name) : '',
        error_code: decoded && decoded.errorCode !== undefined ? Number(decoded.errorCode) : 0,
        error_message: decoded && typeof decoded.errorMsg === 'string' ? decoded.errorMsg : '',
        body_hex: buffer.toString('hex'),
        body_size: buffer.length,
      };
    }
    if (op === 'system.oidb_probe') {
      const svc = service(s, 'Msg', ['sendSsoCmdReqByContend']);
      const oidb = require('./headless_oidb.cjs');
      const names = Array.isArray(p.names) ? p.names.filter(n => typeof n === 'string').slice(0, 12) : [];
      if (!names.length) invalid('names must be a non-empty array of command strings');
      const payload = Buffer.from(typeof p.payload_hex === 'string' && p.payload_hex ? p.payload_hex : '', 'hex');
      const results = [];
      for (const name of names) results.push({ name, ...(await oidb.probeCommand(() => svc, name, payload)) });
      return { results };
    }
    if (op === 'qzone.credentials') {
      // The ticket, and the derived g_tk, for the HTTP client in Python.
      //
      // Only `qzone.qq.com` matters: it is the one domain that answers (44 chars), and every measured Qzone call
      // works with it. The others are asked for and reported so the answer shows what was available rather than
      // implying the list was refused.
      const svc = service(s, 'TipOff', REQUIREMENTS[op].slice(1));
  // `pd.qq.com` is the channel web origin.  It is a separate p_skey from
  // `qzone.qq.com`: asking TipOff for it here avoids falling back to the qzone
  // ticket, which the channel gateway does not accept.
  const domains = ['qzone.qq.com', 'qun.qq.com', 'h5.qzone.qq.com', 'user.qzone.qq.com', 'pd.qq.com'];
      const answer = await svc.getPskey(domains, true);
      const map = answer && answer.domainPskeyMap;
      const keys = {};
      for (const domain of domains) {
        let value = '';
        try {
          value = map ? (typeof map.get === 'function' ? map.get(domain) : map[domain]) : '';
        } catch (error) { value = ''; }
        keys[domain] = value ? String(value) : '';
      }
      const pskey = keys['qzone.qq.com'];
      if (!pskey) {
        fail('UPSTREAM', 'getPskey returned no key for qzone.qq.com, so Qzone cannot be called from this session',
             { domains: Object.fromEntries(Object.entries(keys).map(([k, v]) => [k, v ? v.length : 0])) });
      }
      // hash33, the same accumulation Qzone's own pages use for g_tk.
      let hash = 5381;
      for (let index = 0; index < pskey.length; index += 1) {
        hash += (hash << 5) + pskey.charCodeAt(index);
      }
      const gtk = hash & 0x7fffffff;
      const boot = global.__qsickLoginBoot || {};
      const uin = String(boot.uin || '');
      // The client key, for the ptlogin2 jump that mints a real cookie jar.
      //
      // `pskey` alone is enough for the trpc gateway and the `emotion_cgi_*` endpoints, which is
      // why every Qzone action worked without this. It is NOT enough for the more browser-shaped h5
      // endpoints (`feeds3_html_more` and friends): those check a cookie set that ptlogin2 hands out
      // in exchange for a `clientKey` + `keyIndex`. Measured on a live session:
      //
      //     0x102A_1 (empty body)  -> keyIndex=19, clientKey (96 chars), expireTime=1800
      //     ptlogin2 /jump + follow -> 11 cookies incl. p_skey (44 chars), skey, p_uin, pt4_token
      //     feeds3_html_more       -> HTTP 200, 155 KB, code 0
      //
      // Best effort: a failure here must not cost the caller its pskey, which is what every other
      // Qzone route runs on.
      let clientKey = '';
      let keyIndex = 19;
      let clientKeyExpire = 0;
      try {
        const oidb = typeof options.loadModule === 'function'
          ? options.loadModule('headless_oidb.cjs')
          : require('./headless_oidb.cjs');
        // `sendOidbRaw` (the binary channel) rather than `sendOidb`: the same lesson 0x126E taught --
        // the string channel is lossy, and this request/response pair is protobuf.
        let raw = null;
        try {
          const binary = typeof options.loadModule === 'function'
            ? options.loadModule('headless_groupfile.cjs')
            : require('./headless_groupfile.cjs');
          if (binary && typeof binary.sendOidbRaw === 'function') {
            raw = await binary.sendOidbRaw(() => s.getMsgService(), 0x102A, 1, Buffer.alloc(0), {
              require: typeof require === 'function' ? require : (options.loadModule && options.loadModule.require),
              reserved: 0,
            });
          }
        } catch (error) { raw = null; }
        if (!raw) {
          const svcMsg = service(s, 'Msg', ['sendSsoCmdReqByContend']);
          const result = await oidb.sendOidb(() => svcMsg, 0x102A, 1, Buffer.alloc(0), 8000, 'trpc', 0);
          if (result.errorCode !== 0) throw new Error('OIDB errorCode=' + result.errorCode);
          raw = result.body;
        }
        const buffer = Buffer.isBuffer(raw) ? raw : Buffer.from(raw || []);
        const answer = oidb.decode(buffer);
        const key = firstOf(answer, 3);
        const index = firstOf(answer, 2);
        const expire = firstOf(answer, 4);
        if (key) clientKey = key.toString('utf8');
        if (index !== undefined) keyIndex = Number(index);
        if (expire !== undefined) clientKeyExpire = Number(expire);
      } catch (error) {
        clientKey = '';
      }
  return {
    uin: uin || String(account || ''),
    pskey,
    pd_qq_com: keys['pd.qq.com'] || '',
    g_tk: gtk,
        // Empty means "could not be fetched"; the caller then keeps the pskey-only cookie.
        client_key: clientKey,
        key_index: keyIndex,
        client_key_expire: clientKeyExpire,
        // Lengths, not values: enough to see which domains the client will hand over without copying tickets
        // around in logs.
        available: Object.fromEntries(Object.entries(keys).map(([name, value]) => [name, value ? value.length : 0])),
      };
    }
    if (op === 'system.rkey') {
      const svc = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      const oidb = require('./headless_oidb.cjs');
      if (global.__qsickScanRkeyMemory && !global.__qsickRkeyScanDone) {
        global.__qsickRkeyScanDone = true;
        try { global.__qsickScanRkeyMemory(); } catch (_) {}
      }
      // NTV2RichMediaResp field 4 is DownloadRKeyResp. 0x11c4/0x11c5 are
      // image-download commands and return DownloadResp (field 3), not rkeys.
      // The standalone fetch is 0x9067_202; SnowLuma sends it via the trpc
      // UIN-form (reserved=1), matching the NTV2 request_body below.
      const candidates = [
        { cmd: 0x9067, sub: 202, body: 202, style: 'trpc', reserved: 1 },
      ];
      const attempts = [];
      for (const candidate of candidates) {
        try {
          // The plain `sendOidb` path returns the lossy string form; every
          // binary OIDB request through it comes back as errorCode 253. Use
          // the binary-safe sender, which also installs the native hook.
          const rawSender = require('./headless_groupfile.cjs');
          const body = await rawSender.sendOidbRaw(
            () => svc, candidate.cmd, candidate.sub,
            oidb.encodeFetchRkey(candidate.body),
            { reserved: candidate.reserved, style: candidate.style },
          );
          const list = oidb.decodeFetchRkeyResponse(Buffer.from(body || []));
          if (list.length) {
            if (session() !== s) fail('NOT_READY', 'QQNT session changed during rkey fetch');
            return {
              rkeys: list.map(item => ({
                rkey: item.rkey, ttl: item.ttl, type: item.type, time: item.time,
              })),
              transport: 'native-richmedia',
              command: candidate.cmd,
              sub_command: candidate.sub,
            };
          }
          attempts.push(`0x${candidate.cmd.toString(16)}_${candidate.sub}: empty`);
        } catch (error) {
          attempts.push(`0x${candidate.cmd.toString(16)}_${candidate.sub}: `
            + String((error && error.message) || error).slice(0, 120));
        }
      }
      fail('SERVICE_ERROR', 'native rkey request failed; no candidate returned keys',
        { attempts: attempts.slice(-5) });
    }
    if (op === 'media.url') {
      // Resolve a received media element to a URL on QQ's own content servers.
      //
      // Measured on a live session: a received voice element carries only a local `path` and a
      // `fileUuid` -- no URL at all. The rkey `/download?appid=&fileid=&rkey=` route used for
      // pictures does not answer for voice either (HTTP 400 for appid 1403, with and without a
      // token), because voice is served by NTV2 rich media: OIDB 0x126E_200 for a group and
      // 0x126D_200 for a private chat, both replying with `{domain, urlPath, rKeyParam}` that
      // concatenate into the address (the reference implementation's `DownloadGroupPtt` / `DownloadPtt`).
      //
      // Only `record` and `video` are implemented here. Pictures already resolve through their own
      // rkey route, and files have dedicated commands (`group.file.download` /
      // `private.file.download_url`); answering for those from here would mean guessing which
      // route a caller wanted.
      //
      // Video needs both the message and the element: QQ's `getVideoPlayUrlV2(peer, msgId,
      // elementId, ...)` cannot identify the rich-media element from the file UUID alone.
      const kind = text(p.kind, 'kind', false) || '';
      if (kind === 'video') {
        const messageId = text(p.message_id, 'message_id');
        const elementId = text(p.element_id, 'element_id');
        const inGroup = String(p.scope || 'group') === 'group';
        let peer;
        if (inGroup) {
          peer = { chatType: 2, guildId: '', peerUid: String(id(p.group_id, 'group_id')) };
        } else {
          const userId = id(p.user_id, 'user_id');
          const peerUid = await resolveUid(userId);
          if (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid)) {
            fail('UNSUPPORTED', 'No verified private-peer UID for this video download');
          }
          peer = { chatType: 1, guildId: '', peerUid };
        }
        let media = null;
        try {
          media = service(s, 'RichMedia', []);
        } catch (error) {
          media = null;
        }
        let method = media && typeof media.getVideoPlayUrlV2 === 'function'
          ? 'getVideoPlayUrlV2' : '';
        let serviceObject = media;
        if (!method && typeof s.getMsgService === 'function') {
          const msgService = s.getMsgService();
          if (msgService && typeof msgService.getVideoPlayUrlV2 === 'function') {
            serviceObject = msgService;
            method = 'getVideoPlayUrlV2';
          }
        }
        if (!method) fail('UNSUPPORTED', 'getVideoPlayUrlV2 is unavailable on this client');
        let answer;
        try {
          answer = await serviceObject[method](peer, messageId, elementId, 0, {
            downSourceType: 1,
            triggerType: 1,
          });
        } catch (error) {
          fail('SERVICE_ERROR', `video URL request failed: ${String(error && error.message || error)}`);
        }
        if (session() !== s) fail('NOT_READY', 'QQNT session changed during the video URL lookup');
        const urlResult = answer && answer.urlResult;
        const url = urlResult && (urlResult.domainUrl || urlResult.url);
        if (!url) fail('SERVICE_ERROR', 'video URL response carried no domainUrl');
        return { url: String(url) };
      }
      if (kind !== 'record') {
        fail('UNSUPPORTED', `media.url handles voice and video only; ${kind || 'this kind'} has its own `
          + 'command (pictures: rkey download route; files: group.file.download / private.file.download_url)');
      }
      const fileUuid = text(p.file_id ?? p.file_uuid ?? p.file, 'file_id');
      if (!fileUuid) invalid('file_id is required');
      const inGroup = String(p.scope || 'group') === 'group';
      let target;
      if (inGroup) {
        target = { groupId: id(p.group_id, 'group_id') };
      } else {
        const userId = id(p.user_id, 'user_id');
        const peerUid = await resolveUid(userId);
        if (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid)) {
          fail('UNSUPPORTED', 'No verified private-peer UID for this voice download');
        }
        target = { peerUid };
      }
      const oidb = typeof options.loadModule === 'function'
        ? options.loadModule('headless_oidb.cjs')
        : require('./headless_oidb.cjs');

      // NTV2RichMediaReq. Field numbers from the client's own schema:
      //   1 reqHead{1 common{1 requestId, 2 command}, 2 scene{101 requestType, 102 businessType,
      //     200 sceneType, 201 c2C{1 accountType, 2 targetUid}, 202 group{1 groupUin}},
      //             3 client{1 agentType}}
      //   3 download{1 node{2 fileUuid, 3 storeId, 4 uploadTime, 5 ttl, 6 subType},
      //              2 download{2 video{1 busiType, 2 sceneType}}}
      const scene = new oidb.ProtoWriter()
        .varint(101, 1)     // requestType: download
        .varint(102, 3)     // businessType: ptt
        .varint(200, inGroup ? 2 : 1);
      if (inGroup) scene.bytes(202, new oidb.ProtoWriter().varint(1, target.groupId).toBuffer());
      else {
        scene.bytes(201, new oidb.ProtoWriter()
          .varint(1, 2)     // accountType: uid
          .bytes(2, Buffer.from(target.peerUid, 'utf8'))
          .toBuffer());
      }
      const head = new oidb.ProtoWriter()
        .bytes(1, new oidb.ProtoWriter().varint(1, 1).varint(2, 200).toBuffer())
        .bytes(2, scene.toBuffer())
        .bytes(3, new oidb.ProtoWriter().varint(1, 2).toBuffer())
        .toBuffer();
      const node = new oidb.ProtoWriter()
        .bytes(2, Buffer.from(fileUuid, 'utf8'))
        .varint(3, 1)       // storeId
        .varint(4, 0)       // uploadTime
        .varint(5, 0)       // ttl
        .varint(6, 0)       // subType
        .toBuffer();
      const downloadExt = new oidb.ProtoWriter()
        .bytes(2, new oidb.ProtoWriter().varint(1, 0).varint(2, 0).toBuffer())
        .toBuffer();
      const body = new oidb.ProtoWriter()
        .bytes(1, head)
        .bytes(3, new oidb.ProtoWriter().bytes(1, node).bytes(2, downloadExt).toBuffer())
        .toBuffer();

      // 0x126E_200 for a group, 0x126D_200 for a private chat; `isReserved=0` is what the client
      // builds for both.
      const command = inGroup ? 0x126E : 0x126D;

      // Send it through the **binary** channel first, and only fall back to the string one.
      //
      // Measured: the string path (`headless_oidb.sendOidb` -> `sendSsoCmdReqByContend` with the
      // packet as a JS string) answers `result=145 请求包解析失败` for this request, while the very
      // same bytes through `sendOidbRaw` (the napi2native hook, which carries a Buffer) return
      // errorCode=0. The string form is lossy for protobuf bytes -- protobuf is not UTF-8 -- which is
      // exactly why `oidb.call` prefers the hook too. A voice URL request is the first op here whose
      // body carries non-ASCII bytes, so this path had never been exercised before.
      let responseBody = null;
      let errorCode = 0;
      let errorMessage = '';
      let transport = '';
      let binary = null;
      try {
        binary = typeof options.loadModule === 'function'
          ? options.loadModule('headless_groupfile.cjs')
          : require('./headless_groupfile.cjs');
      } catch (error) {
        binary = null;
      }
      if (binary && typeof binary.sendOidbRaw === 'function') {
        try {
          const raw = await binary.sendOidbRaw(() => s.getMsgService(), command, 200, body, {
            require: typeof require === 'function'
              ? require
              : (options.loadModule && options.loadModule.require),
            reserved: 0,
          });
          // `sendOidbRaw` hands back the OIDB **body**, not the envelope: `oidb.call` publishes the
          // same buffer raw as `body_hex`, and parsing that as the inner response is what works.
          // Wrapping it in `decodeOidb` here stripped a layer that was not there, and the parse then
          // failed with "no header" for a request the server had already answered successfully.
          responseBody = Buffer.isBuffer(raw) ? raw : Buffer.from(raw || []);
          errorCode = 0;      // a non-zero SSO result throws inside sendOidbRaw
          errorMessage = '';
          transport = 'napi2native';
        } catch (error) {
          const code = error && error.code;
          // A transport refusal is an answer worth reporting; NO_BUFFER means "the hook ran but had
          // nothing to hand back", which the string path may still answer.
          if (code === 'TRANSPORT') {
            fail('UPSTREAM', String((error && error.message) || error).slice(0, 300),
              { command, sub_command: 200, transport: 'napi2native' });
          }
        }
      }
      if (!responseBody) {
        const svc = service(s, 'Msg', ['sendSsoCmdReqByContend']);
        const result = await oidb.sendOidb(() => svc, command, 200, body,
          Math.max(5000, timeoutMs), 'trpc', 0);
        errorCode = Number(result.errorCode || 0);
        errorMessage = result.errorMsg || '';
        responseBody = result.body || Buffer.alloc(0);
        transport = 'sendSsoCmdReqByContend';
      }
      if (errorCode !== 0) {
        fail('SERVICE_ERROR',
          (errorMessage || ('OIDB returned errorCode=' + errorCode))
            + ' | command=0x' + command.toString(16).toUpperCase() + ' sub=200'
            + ' transport=' + transport
            + ' bodyHex=' + responseBody.toString('hex').slice(0, 120),
          { serviceCode: errorCode });
      }
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during the voice URL lookup');

      // NTV2RichMediaResp: 1 respHead{2 retCode, 3 message}, 3 download{1 rKeyParam,
      // 3 info{1 domain, 2 urlPath}}. The answer's own retCode is checked because the OIDB
      // envelope reports 0 even when the inner request was refused.
      const root = oidb.decode(responseBody);
      const inner = firstOf(root, 1);
      if (!inner) fail('INVALID_RESULT', 'Voice URL response has no header');
      const headFields = oidb.decode(inner);
      const innerCode = Number(firstOf(headFields, 2) ?? 0n);
      const innerMessage = firstOf(headFields, 3);
      if (innerCode !== 0) {
        fail('SERVICE_ERROR', `Voice URL request refused: retCode=${innerCode} `
          + `${innerMessage ? innerMessage.toString('utf8') : ''}`.trim());
      }
      const downloadRaw = firstOf(root, 3);
      if (!downloadRaw) fail('INVALID_RESULT', 'Voice URL response has no download section');
      const downloadFields = oidb.decode(downloadRaw);
      const rKeyParam = firstOf(downloadFields, 1);
      const infoRaw = firstOf(downloadFields, 3);
      if (!infoRaw) fail('INVALID_RESULT', 'Voice URL response has no download info');
      const info = oidb.decode(infoRaw);
      const domain = firstOf(info, 1);
      const urlPath = firstOf(info, 2);
      if (!domain || !urlPath) {
        fail('INVALID_RESULT', 'Voice URL response is missing domain or path');
      }
      // `rKeyParam` already starts with `?` and carries the token, which is why the client
      // concatenates rather than joins.
      const url = `https://${domain.toString('utf8')}${urlPath.toString('utf8')}`
        + (rKeyParam ? rKeyParam.toString('utf8') : '');
      return { url, kind: 'record', scope: inGroup ? 'group' : 'private', file_id: fileUuid };
    }
    if (op === 'emoji.favorites') {
      const count = integer(p.count === undefined ? 48 : p.count, 'count', 1, 500);
      const svc = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      // Signature verified from the native declaration: (startId, count,
      // backward, forceRefresh). An empty start id means "from the beginning".
      const response = resultCode(await svc.fetchFavEmojiList('', count, true, true));
      if (!object(response)) badResult('Favourite-emoji response is malformed');
      if (!Array.isArray(response.emojiInfoList)) badResult('Favourite-emoji response is missing its list');
      const items = response.emojiInfoList.map(row => {
        if (!object(row)) badResult('Favourite-emoji row is malformed');
        const pick = key => (typeof row[key] === 'string' ? row[key] : '');
        const resId = pick('resId') || pick('eId');
        if (!resId) return undefined; // Without an id the row cannot be deleted or sent.
        return {
          res_id: resId,
          emoji_id: row.emoId === undefined || row.emoId === null ? '' : String(row.emoId),
          md5: pick('md5'),
          url: pick('url'),
          path: pick('emoPath'),
          original_path: pick('emoOriginalPath'),
          thumb_path: pick('thumbPath'),
          desc: pick('desc') || pick('modifyWord') || pick('ocrWord'),
          is_mark_face: row.isMarkFace === true,
          is_apng: row.isAPNG === true,
          expose_num: resultInteger(row.exposeNum, 'exposeNum'),
          click_num: resultInteger(row.clickNum, 'clickNum'),
        };
      }).filter(Boolean);
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during favourite-emoji lookup');
      return { emoticons: items };
    }
    if (op === 'emoji.favorite.add') {
      const emojiPath = text(p.file, 'file', false);
      if (emojiPath.includes('\0')) invalid('file must not contain NUL');
      const svc = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      let info;
      try {
        info = require('fs').statSync(emojiPath);
      } catch (error) {
        fail('NOT_FOUND', 'Favourite-emoji source file is not readable: ' + error.message);
      }
      if (!info.isFile() || info.size === 0) fail('INVALID_RESULT', 'Favourite-emoji source must be a non-empty file');
      // QQ keys the upload on the file hash, so it must be computed, never guessed.
      const md5 = typeof p.md5 === 'string' && /^[0-9a-fA-F]{32}$/.test(p.md5)
        ? p.md5.toLowerCase()
        : require('crypto').createHash('md5').update(require('fs').readFileSync(emojiPath)).digest('hex');
      const payload = {
        emojiId: p.emoji_id === undefined || p.emoji_id === null ? '' : String(p.emoji_id),
        packageId: p.package_id === undefined ? 0 : integer(p.package_id, 'package_id', 0, 2147483647),
        emojiPath,
        fileSize: String(p.file_size === undefined ? info.size : integer(p.file_size, 'file_size', 0, 2147483647)),
        fileName: typeof p.file_name === 'string' && p.file_name
          ? p.file_name
          : require('path').basename(emojiPath),
        md5,
        isMarkFace: bool(p, 'is_mark_face', false),
        isOrigin: bool(p, 'is_origin', true),
      };
      // The native method returns unknown, so completion cannot be asserted here;
      // callers verify by re-reading the list.
      await svc.addFavEmoji(payload);
      if (session() !== s) fail('NOT_READY', 'QQNT session changed while adding a favourite emoji');
      return { submitted: true, md5, res_id: '', verify: 're-read emoji.favorites to confirm' };
    }
    if (op === 'emoji.favorite.remove') {
      const raw = Array.isArray(p.res_ids) ? p.res_ids : (p.res_id === undefined ? [] : [p.res_id]);
      const ids = raw.map((value, index) => text(value, 'res_ids[' + index + ']', false)).filter(Boolean);
      if (!ids.length) invalid('res_ids must list at least one resource id');
      const svc = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      // deleteFavEmoji takes the string resource ids returned by emoji.favorites,
      // never the MD5 or the numeric emoji id.
      await svc.deleteFavEmoji(ids);
      if (session() !== s) fail('NOT_READY', 'QQNT session changed while removing a favourite emoji');
      return { submitted: true, res_ids: ids, verify: 're-read emoji.favorites to confirm' };
    }
    if (op === 'system.ocr') {
      const imagePath = text(p.image_path, 'image_path', false);
      if (imagePath.includes('\0')) invalid('image_path must not contain NUL');
      const misc = service(s, 'NodeMisc', REQUIREMENTS[op].slice(1));
      // Returns GeneralCallResult in the verified native declaration.
      const response = resultCode(await misc.wantWinScreenOCR(imagePath));
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during OCR');
      const result = response.result === 0 || response.result === '0' ? (response.text ?? response.ocrText) : undefined;
      return { text: typeof result === 'string' ? result : '' };
    }
    if (op === 'message.emoji_like') {
      // Add or remove one emoji reaction on a message.
      //
      // The message has to be one this session already knows: the kernel call needs the peer and the
      // message *sequence*, and neither is derivable from the message id alone. `messageRefs` is the
      // same index the reaction-listing op reads, filled by the receive path.
      const ref = options.messageRefs instanceof Map
        ? options.messageRefs.get(String(p.message_id)) : undefined;
      const emojiId = text(p.emoji_id === undefined ? '128077' : String(p.emoji_id), 'emoji_id', false);
      if (!emojiId) invalid('emoji_id is required');
      // Boolean, not a number: `1` is how the client says "remove", so coercing would invert the
      // meaning of the call.
      const setFlag = p.set === undefined ? true : p.set === true || p.set === 'true';

      let chatType;
      let peerUid;
      let msgSeq;
      if (object(ref) && object(ref.peer) && typeof ref.msgSeq === 'string') {
        chatType = Number(ref.peer.chatType);
        peerUid = String(ref.peer.peerUid);
        msgSeq = ref.msgSeq;
      } else {
        // Fallback for a message this process has not indexed.
        //
        // `messageRefs` is filled from history reads, so a message that just arrived is not in it --
        // and a reaction is almost always to a message that just arrived. The caller can supply the
        // conversation and the sequence instead; both are on the event it received.
        const groupId = p.group_id === undefined ? undefined : id(p.group_id, 'group_id');
        const userId = p.user_id === undefined ? undefined : id(p.user_id, 'user_id');
        if (groupId !== undefined) {
          chatType = 2;
          peerUid = String(groupId);
        } else if (userId !== undefined) {
          chatType = 1;
          peerUid = await resolveUid(userId);
          if (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid)) {
            fail('UNSUPPORTED', 'No verified peer UID for this account; a private reaction needs it');
          }
        } else {
          fail('NOT_FOUND',
            'No cached native reference for this message; pass group_id (or user_id) and message_seq '
            + 'from the message event');
        }
        const seq = text(p.message_seq === undefined ? '' : String(p.message_seq));
        if (!seq || seq === '0') {
          fail('INVALID_PARAMS', 'message_seq is required when the message is not in the cache');
        }
        msgSeq = seq;
      }
      if (chatType !== 1 && chatType !== 2) fail('UNSUPPORTED', 'Reactions support only C2C and group messages');
      const peer = { chatType, peerUid: String(peerUid), guildId: '' };
      const msg = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      // The native declaration is
      //   setMsgEmojiLikes(peer, msgSeq, emojiId, emojiType, setFlag)
      // There is no message-id argument. Passing message_id here makes QQ
      // create a reaction whose emoji id is the message id.
      const emojiType = emojiId.length > 3 ? '2' : '1';
      const response = await msg.setMsgEmojiLikes(peer, String(msgSeq), emojiId,
        emojiType, setFlag);
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during reaction');
      const result = object(response) ? response : {};
      if (Number(result.result) !== 0) {
        fail('SERVICE_ERROR', String(result.errMsg || 'The reaction was refused'), {
          serviceCode: result.result === undefined ? null : Number(result.result),
        });
      }
      return { message_id: String(p.message_id), emoji_id: emojiId, set: setFlag,
               chat_type: chatType === 2 ? 'group' : 'private' };
    }
    if (op === 'message.reactions') {
      const ref = options.messageRefs instanceof Map ? options.messageRefs.get(String(p.message_id)) : undefined;
      if (!object(ref) || !object(ref.peer) || typeof ref.msgSeq !== 'string') {
        fail('NOT_FOUND', 'No cached native reference for this message; reaction list requires a received message');
      }
      const chatType = Number(ref.peer.chatType);
      if (chatType !== 1 && chatType !== 2) fail('UNSUPPORTED', 'Reaction list supports only C2C and group messages');
      const emojiId = text(p.emoji_id === undefined ? '128077' : String(p.emoji_id), 'emoji_id', false);
      const emojiType = p.emoji_type === undefined ? (emojiId.length > 3 ? '2' : '1') : text(String(p.emoji_type), 'emoji_type', false);
      const count = integer(p.count === undefined ? 20 : p.count, 'count', 1, 100);
      const peer = { chatType, peerUid: String(ref.peer.peerUid), guildId: '' };
      const msg = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      const response = await msg.getMsgEmojiLikesList(peer, ref.msgSeq, emojiId, emojiType,
        p.cookie === undefined ? '' : text(p.cookie, 'cookie'), false, count);
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during reaction lookup');
      if (!object(response)) badResult('Reaction response is missing its payload');
      if (Number(response.errCode) !== 0) fail('SERVICE_ERROR', String(response.errMsg || 'Reaction lookup failed'), { serviceCode: response.errCode });
      if (!Array.isArray(response.emojiLikesList)) badResult('Reaction response is missing its list');
      return {
        users: response.emojiLikesList.map(row => {
          if (!object(row) || typeof row.tinyId !== 'string') badResult('Reaction row is missing tinyId');
          return { tiny_id: row.tinyId, nickname: typeof row.nickName === 'string' ? row.nickName : '', head_url: typeof row.headUrl === 'string' ? row.headUrl : '' };
        }),
        cookie: typeof response.cookie === 'string' ? response.cookie : '',
        is_last_page: response.isLastPage === true,
        is_first_page: response.isFirstPage === true,
      };
    }
    if (op === 'flash.list' || op === 'flash.file_url') {
      // 闪传（文件集）。两步都是**内核服务方法**，不是 OIDB：
      //   getFileList({seq, fileSetId, isUseCache, sceneType, reqInfos:[...]}) -> { rsp: { result,
      //     errMsg, fileLists: [{ fileList: [...] }] } }
      //   对选中的**文件对象**调 startFileTransferUrl -> { url }
      //
      // 两条都是参考实现的形状（`apis/flash.ts: getFileListBySetId` / `getFileTransUrl`），
      // `sceneType = 1` 与 `count = 18` 在它那里是硬编码的，这里照抄并注明。
      //
      // 关键：`startFileTransferUrl` 只收一个参数，且必须是 fileList 里的**对象**。
      // 实测传字符串会一直挂着不返回（`argc == 1` 断言只在零参时触发），所以不能把
      // fileset id 直接递进去——必须先把文件列出来挑出那一条。
      const fileSetId = text(p.file_set_id ?? p.fileset_id ?? p.id, 'file_set_id', false) || '';
      if (!fileSetId) invalid('file_set_id is required');
      const flash = service(s, 'FlashTransfer', REQUIREMENTS[op].slice(1));
      const listed = await flash.getFileList({
        seq: 0,
        fileSetId,
        isUseCache: false,
        sceneType: 1,
        reqInfos: [{
          count: p.count === undefined ? 18 : integer(p.count, 'count', 1, 200),
          paginationInfo: {},
          parentId: '',
          reqIndexPath: '',
          reqDepth: 1,
          filterCondition: { fileCategory: 0, filterType: 0 },
          sortConditions: [{ sortField: 0, sortOrder: 0 }],
          isNeedPhysicalInfoReady: false,
        }],
      });
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during flash file lookup');
      const rsp = object(listed) && object(listed.rsp) ? listed.rsp : null;
      if (!rsp) badResult('Flash file list response is missing its rsp payload');
      if (Number(rsp.result) !== 0) {
        fail('SERVICE_ERROR', String(rsp.errMsg || 'Flash file set could not be listed'),
          { serviceCode: Number(rsp.result) || null, file_set_id: fileSetId });
      }
      const folders = Array.isArray(rsp.fileLists) ? rsp.fileLists : [];
      const files = [];
      for (const folder of folders) {
        const rows = object(folder) && Array.isArray(folder.fileList) ? folder.fileList : [];
        for (const row of rows) {
          if (object(row)) files.push(row);
        }
      }
      if (op === 'flash.list') {
        return {
          file_set_id: fileSetId,
          files: files.map(row => ({
            name: typeof row.name === 'string' ? row.name : '',
            size: Number(row.fileSize ?? row.size ?? 0) || 0,
            file_id: typeof row.fileId === 'string' ? row.fileId : '',
            folder_id: typeof row.parentId === 'string' ? row.parentId : '',
          })),
          count: files.length,
        };
      }

      const fileName = p.file_name === undefined ? '' : text(p.file_name, 'file_name');
      const fileIndex = p.file_index === undefined ? -1
        : integer(p.file_index, 'file_index', 0, 100000);
      let target;
      if (fileName || fileIndex >= 0) {
        target = files.find((row, index) => (fileName && row.name === fileName)
          || (fileIndex >= 0 && index === fileIndex));
        if (!target) {
          fail('NOT_FOUND',
            `No file in set ${fileSetId} matches ${fileName ? `name=${fileName}` : `index=${fileIndex}`}`,
            { file_set_id: fileSetId, available: files.length });
        }
      } else if (files.length === 1) {
        // 只有一个文件时不必让调用方再报一次名字。
        target = files[0];
      } else {
        fail('INVALID_PARAMS',
          `The set holds ${files.length} files; pass file_name or file_index to pick one`,
          { file_set_id: fileSetId, names: files.slice(0, 12).map(row => row.name) });
      }
      const answer = await flash.startFileTransferUrl(target);
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during flash transfer URL');
      const url = object(answer) && typeof answer.url === 'string' ? answer.url : '';
      if (!url) fail('SERVICE_ERROR', 'Flash transfer returned no url', { file_set_id: fileSetId });
      return {
        file_set_id: fileSetId,
        url,
        file_name: typeof target.name === 'string' ? target.name : '',
      };
    }
    if (op === 'recent.list') {
      const count = integer(p.count === undefined ? 50 : p.count, 'count', 1, 500);
      const svc = service(s, 'RecentContact', REQUIREMENTS[op].slice(1));
      const response = resultCode(await svc.getRecentContactListSnapShot(count));
      if (!object(response.info)) badResult('Recent-contact snapshot is missing its info payload');
      const info = response.info;
      if (Number(info.errCode) !== 0) fail('SERVICE_ERROR', String(info.errMsg || 'Recent-contact snapshot failed'), { serviceCode: info.errCode });
      if (!Array.isArray(info.changedList)) badResult('Recent-contact snapshot is missing its contact list');
      if (!Array.isArray(info.sortedContactList)) badResult('Recent-contact snapshot is missing sort order');
      const byUid = new Map();
      for (const row of info.changedList) {
        if (!object(row) || typeof row.peerUid !== 'string' || !row.peerUid) badResult('Recent-contact row is missing peerUid');
        if (byUid.has(row.peerUid)) badResult('Duplicate recent-contact row');
        const chatType = Number(row.chatType);
        if (chatType !== 1 && chatType !== 2) continue; // Other chat kinds are not C2C/group.
        byUid.set(row.peerUid, {
          chat_type: chatType === 2 ? 'group' : 'private',
          peer_uid: row.peerUid,
          peer_uin: row.peerUin === undefined ? '' : String(row.peerUin),
          nickname: typeof row.sendNickName === 'string' ? row.sendNickName : (typeof row.peerName === 'string' ? row.peerName : ''),
          card: typeof row.sendMemberName === 'string' ? row.sendMemberName : '',
          remark: typeof row.remark === 'string' ? row.remark : '',
          last_message_id: row.msgId === undefined ? '' : String(row.msgId),
          last_time: resultInteger(row.msgTime, 'msgTime'),
          is_top: Boolean(row.topFlag),
        });
      }
      // Preserve the native ordering, dropping entries we cannot describe.
      const rows = [];
      for (const uid of info.sortedContactList) {
        const row = byUid.get(uid);
        if (row) { rows.push(row); byUid.delete(uid); }
      }
      for (const row of byUid.values()) rows.push(row);
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during recent-contact lookup');
      return rows;
    }
    if (op === 'media.download') {
      const messageId = text(p.message_id, 'message_id', false);
      const elementId = text(p.element_id, 'element_id', false);
      const chat = p.chat;
      if (!object(chat) || !['group', 'private'].includes(chat.type)) invalid('chat must specify group/private');
      const chatType = chat.type === 'group' ? 2 : 1;
      const chatId = id(chat.id, 'chat.id');
      const peerUid = chatType === 2 ? chatId : await resolveUid(chatId);
      if (chatType === 1 && (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid))) {
        fail('UNSUPPORTED', 'No verified private-peer UID mapping for this media download');
      }
      // 路径可以留空：参考实现自己的 downloadMedia(..., '') 就是"用默认位置"。
      // 之前按非空校验，所有传空串的调用方（get_image / get_record）都被挡在这里。
      const filePath = p.file_path === undefined || p.file_path === null
        ? ''
        : text(p.file_path, 'file_path');
      const msg = service(s, 'Msg', ['downloadRichMedia', 'addKernelMsgListener', 'removeKernelMsgListener']);
      // Completion is correlated by msgId + elementId; it is not request-scoped,
      // so the listener is removed as soon as the matching record arrives.
      let handle;
      let settle;
      const done = new Promise((resolve, reject) => {
        let timer;
        const cleanup = () => { clearTimeout(timer); try { if (handle !== undefined) msg.removeKernelMsgListener(handle); } catch (_) {} };
        settle = { resolve: value => { cleanup(); resolve(value); }, reject: error => { cleanup(); reject(error); } };
        timer = setTimeout(() => settle.reject(new ActionError('TIMEOUT', 'Rich-media download did not confirm; file may be unavailable')), Math.max(1, deadline - Date.now()));
        handle = msg.addKernelMsgListener(new Proxy({
          onRichMediaDownloadComplete(info) {
            if (!object(info)) return;
            if (String(info.msgId) !== String(messageId) || String(info.msgElementId) !== String(elementId)) return;
            if (info.fileErrCode !== undefined && Number(info.fileErrCode) !== 0) {
              settle.reject(new ActionError('SERVICE_ERROR', String(info.fileErrMsg || 'Rich-media download failed'), { fileErrCode: info.fileErrCode }));
              return;
            }
            if (typeof info.filePath !== 'string' || !info.filePath) {
              settle.reject(new ActionError('INVALID_RESULT', 'Download completed without a local file path'));
              return;
            }
            settle.resolve({ file_path: info.filePath, file_size: resultInteger(info.totalSize, 'totalSize') });
          }
        }, { get: (target, prop) => target[prop] || function () {} }));
      });
      done.catch(() => {}); // avoid an unhandled rejection if the call throws first
      msg.downloadRichMedia({
        fileModelId: p.file_model_id === undefined ? '' : text(p.file_model_id, 'file_model_id'),
        downSourceType: integer(p.down_source_type === undefined ? 0 : p.down_source_type, 'down_source_type', 0, 100),
        triggerType: integer(p.trigger_type === undefined ? 0 : p.trigger_type, 'trigger_type', 0, 100),
        msgId: messageId, chatType, peerUid: String(peerUid), elementId,
        thumbSize: integer(p.thumb_size === undefined ? 0 : p.thumb_size, 'thumb_size', 0, 65535),
        downloadType: integer(p.download_type === undefined ? 1 : p.download_type, 'download_type', 0, 100),
        filePath, downloadSourceType: integer(p.download_source_type === undefined ? 0 : p.download_source_type, 'download_source_type', 0, 100)
      });
      return await done;
    }
    if (op === 'online_file.list' || op === 'online_file.send' || op === 'online_file.receive'
        || op === 'online_file.refuse' || op === 'online_file.cancel') {
      // QQ 的"在线文件"没有独立服务，参考实现全部走 Msg 服务（参考实现）：
      //   list    getOnlineFileMsgs(peer)                                -> { msgList: [...] }
      //   send    sendMsg('0', peer, [{elementType:23, fileElement:{fileName,filePath,fileSize}}], new Map())
      //           然后每 1s 轮询 getOnlineFileMsgs，直到出现同名元素（参考实现也是这么确认的）
      //   receive getRichMediaElement({msgId, peerUid, chatType:1, elementId, downSourceType:1, downloadType:1})
      //   refuse  refuseGetRichMediaElement（同一形状）
      //   cancel  cancelSendMsg(peer, msgId)
      //
      // 目标：参考实现的五个 schema 只有 `user_id`（在线文件在它那里是私聊专属），但 QQ 本身
      // 允许往群发在线文件。传 `group_id` 就按 chatType 2 走、peerUid 直接用群号；传 `user_id`
      // 仍是 chatType 1 + u_… 的 uid 解析（解析不出来就 UNSUPPORTED，不把号码当 uid 递进去）。
      const groupId = p.group_id === undefined || p.group_id === null || String(p.group_id) === ''
        ? null : id(p.group_id, 'group_id');
      const userId = groupId === null ? id(p.user_id, 'user_id') : null;
      let peerUid;
      if (groupId !== null) {
        peerUid = String(groupId);
      } else try {
        peerUid = await resolveUid(userId);
      } catch (error) {
        // 新登录的会话还没见过这个人的消息时，uid 表是空的，只剩 `Profile.getUidByUin` 一条路；
        // 而这个方法在某些启动阶段并不在服务上（实测：刚重建会话、还没收到任何消息时），
        // resolveUid 会抛 "Required Profile service methods are unavailable"。
        // 那是"现在还查不到"，不是"这个动作不支持"，换一条能指导调用方的错误。
        if (error instanceof ActionError && error.code === 'UNSUPPORTED') {
          fail('UNSUPPORTED',
            'No verified peer UID yet: this session has not seen a message from that account. '
            + 'Wait for one (or let the account message you) and retry.',
            { user_id: userId });
        }
        throw error;
      }
      if (groupId === null && (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid))) {
        fail('UNSUPPORTED', 'No verified peer UID for this account; online files need a known peer');
      }
      const peer = groupId === null
        ? { chatType: 1, peerUid, guildId: '' }
        : { chatType: 2, peerUid, guildId: '' };
      const msg = service(s, 'Msg', REQUIREMENTS[op].slice(1));

      // `msgList` 里的元素只有 elementType 23（文件）与 30（文件夹）才有 fileElement；
      // 其它（例如提示条）没有可描述的字段，直接跳过。
      const describe = (raw) => {
        const rows = object(raw) && Array.isArray(raw.msgList) ? raw.msgList : [];
        const messages = [];
        for (const row of rows) {
          if (!object(row)) continue;
          const elements = [];
          for (const element of Array.isArray(row.elements) ? row.elements : []) {
            if (!object(element)) continue;
            const elementType = Number(element.elementType);
            if (elementType !== 23 && elementType !== 30) continue;
            const file = object(element.fileElement) ? element.fileElement : {};
            elements.push({
              element_id: text(String(element.elementId ?? ''), 'elementId'),
              element_type: elementType,
              is_dir: elementType === 30,
              file_name: text(String(file.fileName ?? ''), 'fileName'),
              file_size: Number(file.fileSize) || 0,
              file_path: text(String(file.filePath ?? ''), 'filePath'),
            });
          }
          messages.push({
            message_id: String(row.msgId ?? ''),
            msg_seq: String(row.msgSeq ?? ''),
            msg_time: Number(row.msgTime) || 0,
            sender_uid: String(row.senderUid ?? ''),
            elements,
          });
        }
        return messages;
      };

      if (op === 'online_file.list') {
        // `getOnlineFileMsgs` 只认私聊；群在线文件没有列表接口（实测：群里发出后
        // 列表里查不到，但消息本身以 elementType 23 出现在群消息流里）。
        if (groupId !== null) {
          fail('UNSUPPORTED', '群在线文件没有列表接口：getOnlineFileMsgs 仅支持私聊；'
            + '群消息里的在线文件请从消息事件（onlinefile 段）读取');
        }
        const raw = await msg.getOnlineFileMsgs(peer);
        if (session() !== s) fail('NOT_READY', 'QQNT session changed during online-file lookup');
        const messages = describe(raw);
        return { user_id: userId || 0, group_id: groupId || 0, count: messages.length, messages };
      }

      if (op === 'online_file.send') {
        // 实测（2026-12-03）：`Msg.sendMsg('0', peer, [{elementType:23,…}])` 在这台客户端上
        // **会把注入会话打挂**——动作等到超时，紧接着的调用报 `[WinError 10054] 远程主机强迫
        // 关闭了一个现有的连接`，运行时随后报 `no running pipe session is serving account
        // 3905548034`（QQ 进程本身没退）。也就是说这个同步调用阻塞了注入侧的事件循环，
        // pipe 的服务线程跟着停摆。
        //
        // 参考实现的注释写着 wrapper 的 sendMsg "根本不返回（会卡死）"，它是靠不等待返回值 +
        // 轮询 getOnlineFileMsgs 工作的；我们这里是同一个 JS 线程，阻塞就等于整体停摆。
        // 所以默认拒绝，只在调用方显式 `force: true` 时才真的发——留给以后验证，
        // 不让一条普通调用顺手把会话打死。
        if (p.force !== true) {
          fail('UNSUPPORTED',
            'send_online_file 在本客户端会把注入会话打挂（实测：动作超时 + pipe 连接被重置 + '
            + '会话不再服务）。确认要试请显式传 force=true');
        }
        const sourcePath = text(p.file_path ?? p.path ?? p.file, 'file_path');
        const fileName = text(p.file_name ?? p.name ?? '') || basenameOf(sourcePath);
        if (!fileName) invalid('file_name is required when file_path has no basename');
        let size = 0;
        try {
          size = require('fs').statSync(sourcePath).size;
        } catch (error) {
          fail('INVALID', `file_path is not readable from the client process: ${String(
            (error && error.message) || error).slice(0, 160)}`);
        }
        if (!size) invalid('file is empty; QQ rejects zero-byte online files');
        const element = [{
          elementType: 23, // ONLINE_FILE
          elementId: '',
          fileElement: { fileName, filePath: sourcePath, fileSize: String(size) },
        }];
        // wrapper 的 sendMsg 不返回（参考实现的注释写着"根本不返回"），所以这里不等它，
        // 失败留给后面的轮询去暴露：确认不到就如实说"已交给 QQ，但没在 10s 内出现在在线文件列表里"。
        try {
          msg.sendMsg('0', peer, element, new Map());
        } catch (error) {
          fail('SERVICE_ERROR', String((error && error.message) || error));
        }
        // 群聊没有可轮询的列表：发出去之后只能等消息流确认（elementType 23 的 onlinefile 段）。
        // 私聊仍按参考实现的方式轮询 getOnlineFileMsgs，但次数压到动作预算之内
        // （之前 10×1s 超过了 dispatcher 的超时，明明发成功却报 timed out）。
        const attempts = groupId === null ? 4 : 1;
        const interval = groupId === null ? 800 : 1200;
        for (let attempt = 0; attempt < attempts; attempt += 1) {
          await new Promise(resolve => setTimeout(resolve, interval));
          if (session() !== s) fail('NOT_READY', 'QQNT session changed during online-file send');
          if (groupId !== null) break;
          const messages = describe(await msg.getOnlineFileMsgs(peer));
          const matched = messages.find(item => item.elements.some(el => el.file_name === fileName));
          if (matched) {
            return {
              user_id: userId || 0,
              group_id: groupId || 0,
              message_id: matched.message_id,
              file_name: fileName,
              file_size: size,
              sent: true,
              confirmed: true,
            };
          }
        }
        return {
          user_id: userId || 0,
          group_id: groupId || 0,
          file_name: fileName,
          file_size: size,
          sent: true,
          confirmed: false,
          note: groupId !== null
            ? '群在线文件不受支持：元素已发出，但 QQ 在群里留下 busiId=9 的灰条'
              + '“发送异常，点击继续发送”（实测 2026-12-03）；私聊可用，群聊请改用群文件'
            : 'QQ 收到了发送请求，但短时间内没有在在线文件列表里出现同名元素；'
              + '对端可能未在线，或该会话不支持在线文件',
        };
      }

      // 2026-12-03 事故之后：除 list 之外的内核调用都要求显式 force。
      // `sendMsg` 已经把 QQ 打崩过一次（错误模块 qsick_pipe.dll），
      // 接收/拒收/取消虽然调用的是别的内核方法，但在实机验证之前不走同一条老路。
      if (p.force !== true) {
        fail('UNSUPPORTED',
          op + ' 需要在实机验证前显式传 force=true（2026-12-03 的 send_online_file 曾把 QQ 打崩，'
          + '同族内核调用暂不默认执行）');
      }
      const messageId = String(text(p.msg_id ?? p.message_id, 'msg_id'));
      if (op === 'online_file.cancel') {
        // cancel 只认 msg_id；参考实现用的也是 cancelSendMsg(peer, msgId)。
        await msg.cancelSendMsg(peer, messageId);
        if (session() !== s) fail('NOT_READY', 'QQNT session changed during online-file cancel');
        return { user_id: userId || 0, group_id: groupId || 0, message_id: messageId, cancelled: true };
      }
      const elementId = text(p.element_id, 'element_id');
      const body = {
        msgId: messageId,
        peerUid,
        chatType: 1,
        elementId,
        downloadType: 1,
        downSourceType: 1,
      };
      if (op === 'online_file.receive') {
        const raw = await msg.getRichMediaElement(body);
        if (session() !== s) fail('NOT_READY', 'QQNT session changed during online-file receive');
        return {
          user_id: userId,
          message_id: messageId,
          element_id: elementId,
          accepted: true,
          path: object(raw) ? (text(String((object(raw) && raw.filePath) ?? ''), 'filePath')) : '',
        };
      }
      if (op === 'online_file.refuse') {
        await msg.refuseGetRichMediaElement(body);
        if (session() !== s) fail('NOT_READY', 'QQNT session changed during online-file refuse');
        return { user_id: userId || 0, group_id: groupId || 0, message_id: messageId, element_id: elementId, refused: true };
      }
    }
    if (op === 'friend.like') {
      const userId = id(p.user_id, 'user_id');
      const times = integer(p.times === undefined ? 1 : p.times, 'times', 1, 20);
      const userUid = await resolveUid(userId);
      if (Date.now() >= deadline) fail('TIMEOUT', 'UID resolution exhausted action deadline; like was not issued');
      const like = service(s, 'ProfileLike', REQUIREMENTS[op].slice(1));
      // Wrapper-verified shape (apis/user.ts like()): friendUid + sourceId 71.
      const response = resultCode(await like.setBuddyProfileLike({
        friendUid: userUid, sourceId: 71, doLikeCount: times, doLikeTollCount: 0
      }));
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during like');
      const succ = resultInteger(response.succCounts, 'succCounts');
      if (succ <= 0) fail('SERVICE_ERROR', 'QQ accepted the request but reported no successful like', { succCounts: succ });
      return { succ_counts: succ };
    }
    if (op === 'cache.clean') {
      const keys = p.keys;
      if (!Array.isArray(keys) || !keys.length || !keys.every(k => typeof k === 'string' && k)) {
        invalid('keys must be a non-empty array of cache key strings');
      }
      const clean = service(s, 'StorageClean', REQUIREMENTS[op].slice(1));
      const response = resultCode(await clean.clearCacheDataByKeys([...keys]));
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during cache clean');
      return { keys: [...keys], result: response.result };
    }
    if (op === 'forward.get.by_resid') {
      // `getMultiMsg(peer, root, resId)` needs a conversation; a Milky
      // `get_forwarded_messages(forward_id)` does not have one. Read the
      // service-side resource directly through the LongMsg TRPC service.
      const resId = text(p.res_id === undefined ? p.id : p.res_id, 'res_id');
      // The switch defaults to off, so a caller that omits the option gets no snapshots.
      const keepRaw = bool(p, 'keep_raw', false);
      const who = await options.getIdentity();
      if (!object(who) || (!who.uid && !who.uin)) {
        fail('NOT_READY', 'Login identity is not available for the forward request');
      }
      const selfUid = /^u_[A-Za-z0-9_-]+$/.test(String(who.uid || ''))
        ? String(who.uid) : await resolveUid(who.uin);
      if (!/^u_[A-Za-z0-9_-]+$/.test(selfUid)) {
        fail('UNSUPPORTED', 'No verified self UID for the forward request');
      }
      const isGroup = bool(p, 'is_group', true);
      const oidb = typeof options.loadModule === 'function'
        ? options.loadModule('headless_oidb.cjs') : require('./headless_oidb.cjs');
      const svc = service(s, 'Msg', ['sendSsoCmdReqByContend']);
      // `sendSsoCmdReqByContend` returns its payload as a UTF-8 string unless
      // the napi2native hook is installed; that string destroys every byte
      // above 0x7F, which is why the first live response looked like truncated
      // protobuf. Install the same hook group-file download uses.
      let hook = null;
      try {
        const binary = typeof options.loadModule === 'function'
          ? options.loadModule('headless_groupfile.cjs')
          : require('./headless_groupfile.cjs');
        if (binary && typeof binary.ensureHook === 'function') {
          hook = binary.ensureHook(typeof require === 'function'
            ? require : (options.loadModule && options.loadModule.require));
        }
      } catch (error) {
        hook = { ok: false, reason: String(error && error.message || error).slice(0, 200) };
      }
      // A nested forward is addressed as `outerResId:fileName` (acidify does
      // the same). A plain resId means the root `MultiMsg` item.
      const sep = resId.indexOf(':');
      const outerResId = sep > 0 ? resId.slice(0, sep) : resId;
      const targetName = sep > 0 ? resId.slice(sep + 1) : 'MultiMsg';
      const parseResponse = response => {
        if (!object(response)) badResult('LongMsg response is not an object');
        const rawReply = response.rspbuffer || response.rsp;
        if (!rawReply) fail('UPSTREAM', 'LongMsg response carried no payload');
        // Native bindings return the business packet either as a Buffer or as a
        // binary/latin1 string. Some builds hand back base64 text; try both
        // encodings rather than assuming one (the string path in
        // `friend.unidirectional` also reads latin1).
        const candidates = Buffer.isBuffer(rawReply)
          ? [rawReply]
          : [Buffer.from(String(rawReply), 'latin1'), Buffer.from(String(rawReply), 'base64')];
        let lastError = null;
        for (const candidate of candidates) {
          try {
            let raw = candidate;
            // `rspbuffer` is the business packet, not the gzip blob: unwrap
            // LongMsgInterfaceRsp.1.recvRsp.4.payload first when present.
            try {
              const envelope = oidb.decode(raw);
              const recv = firstOf(envelope, 1);
              if (recv) {
                const inner = oidb.decode(recv);
                const innerPayload = firstOf(inner, 4);
                if (innerPayload) raw = Buffer.from(innerPayload);
              }
            } catch {
              // Some client builds hand back the payload directly; leave it alone.
            }
            const zlib = require('zlib');
            try {
              raw = zlib.unzipSync(raw);
            } catch {
              raw = zlib.inflateSync(raw);
            }
            const root = oidb.decode(raw);
            const items = root.get(2) || [];
            let messages = [];
            for (const itemBytes of items) {
              const item = oidb.decode(itemBytes);
              const name = String(firstOf(item, 1) || '');
              const buffer = firstOf(item, 2);
              if (!buffer || (name !== targetName && name !== 'MultiMsg')) continue;
              const inner = oidb.decode(buffer);
              messages = inner.get(1) || [];
              if (name === targetName) break;
            }
            if (!messages.length) messages = root.get(1) || [];
            if (messages.length) return messages;
            lastError = new Error('LongMsg returned no messages');
          } catch (error) {
            lastError = error;
          }
        }
        if (lastError instanceof ActionError) throw lastError;
        const probe = Buffer.from(String(rawReply), 'latin1');
        fail('UPSTREAM', `LongMsg payload could not be decoded (${typeof rawReply}, `
          + `${probe.length} bytes, head=${probe.subarray(0, 24).toString('hex')}, `
          + `preview=${JSON.stringify(probe.subarray(0, 80).toString('latin1'))}): `
          + String(lastError && lastError.message || lastError));
      };
      // The two known implementations disagree about msgType/acquire and
      // the LongMsgAttr fields.  Try the Lagrange-shaped request first, then
      // the NapCat-shaped one, before reporting failure.
      let messages = [];
      let lastError = null;
      const attempts = isGroup
        ? [{ acquire: 1, attrs: [2, 1, 3, 0] },
           { acquire: 1, attrs: [2, 0, 0, 0] },
           { acquire: 3, attrs: [2, 1, 3, 0] }]
        : [{ acquire: 3, attrs: [2, 1, 3, 0] },
           { acquire: 1, attrs: [2, 0, 0, 0] },
           { acquire: 1, attrs: [2, 1, 3, 0] }];
      for (const attempt of attempts) {
        const body = new oidb.ProtoWriter()
          .message(1, new oidb.ProtoWriter()
            .message(1, new oidb.ProtoWriter().bytes(2, selfUid))
            .bytes(2, outerResId)
            .varint(3, attempt.acquire))
          .message(15, new oidb.ProtoWriter()
            .varint(1, attempt.attrs[0]).varint(2, attempt.attrs[1])
            .varint(3, attempt.attrs[2]).varint(4, attempt.attrs[3]))
          .toBuffer();
        try {
          messages = parseResponse(await svc.sendSsoCmdReqByContend(
            'trpc.group.long_msg_interface.MsgService.SsoRecvLongMsg', body));
          if (messages.length) break;
        } catch (error) {
          lastError = error;
        }
      }
      if (!messages.length) {
        if (lastError instanceof ActionError) throw lastError;
        fail('NOT_FOUND', 'LongMsg returned no messages');
      }
      if (!options.codec || typeof options.codec.normalizeMessage !== 'function') {
        fail('UNSUPPORTED', 'Message codec is unavailable');
      }
      const nodes = [];
      for (const rawMessage of messages) {
        const mapped = options.codec.normalizeMessage(rawMessage, String(who.uin || ''), {});
        if (!mapped) continue;
        const senderUin = String(mapped.sender.uin || '');
        nodes.push({ type: 'node', data: {
          user_id: Number(senderUin) || 0,
          nickname: mapped.sender.nickname || '',
          time: Number(mapped.time) || 0,
          message_seq: Number(mapped.seq) || 0,
          avatar_url: senderUin && senderUin !== '0'
            ? `https://q.qlogo.cn/headimg_dl?dst_uin=${senderUin}&spec=0&img_type=jpg` : '',
          content: keepRaw ? mapped.elements : stripForwardRaw(mapped.elements),
        } });
      }
      if (!nodes.length) fail('NOT_FOUND', 'Forward contains no readable messages');
      return { message: nodes };
    }
    if (op === 'forward.get') {
      const resId = p.res_id === undefined ? p.id : p.res_id;
      if (typeof resId !== 'string' || !/^[A-Za-z0-9_+/=-]{8,4096}$/.test(resId)) invalid('res_id must be a forward resource ID string');
      const keepRaw = bool(p, 'keep_raw', false);
      const rootId = p.root_msg_id === undefined ? resId : text(p.root_msg_id, 'root_msg_id', false);
      const chat = p.chat;
      if (!object(chat) || !['group', 'private'].includes(chat.type)) invalid('chat must specify group/private');
      const chatType = chat.type === 'group' ? 2 : 1;
      const chatId = id(chat.id, 'chat.id');
      const peerUid = chatType === 2 ? chatId : await resolveUid(chatId);
      if (chatType === 1 && (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid))) {
        fail('UNSUPPORTED', 'No verified private-peer UID mapping for this forward');
      }
      const msg = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      const peer = { chatType, peerUid: String(peerUid), guildId: '' };
      // Measured QQNT signature: getMultiMsg(peer, parentMsgId, msgId).
      // Both id arguments are real message ids -- the forward resource id is
      // not accepted as the third argument (it returns result=5 forever).
      // A top-level card uses the same id twice; a nested card passes the
      // outer parent and the child card's own message id.
      const parentId = p.msg_id === undefined ? rootId : text(p.msg_id, 'msg_id', false);
      const response = resultCode(await msg.getMultiMsg(peer, rootId, parentId));
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during forward retrieval');
      if (!Array.isArray(response.msgList)) badResult('Forward response is missing its message list');
      if (!options.codec || typeof options.codec.normalizeMessage !== 'function') fail('UNSUPPORTED', 'Message codec is unavailable');
      const nodes = [];
      for (const raw of response.msgList) {
        const mapped = options.codec.normalizeMessage(raw, String(options.getIdentity().uin || ''), {
          resolveUin: uid => options.resolveUin ? undefined : undefined
        });
        if (!mapped) continue;
        // Milky 的 IncomingForwardedMessage 要 `message_seq` 与 `avatar_url`，而 OneBot 的
        // node 段只要 user_id/nickname/content——所以这两个字段是给 Milky 用的附加信息，
        // OneBot 消费者忽略即可。`seq` 来自原生 `msgSeq`（codec 已经解析）。
        // 头像用公开的 qlogo 模板（与参考实现一致），不需要 rkey；uid 取不到就不编地址。
        const senderUin = String(mapped.sender.uin || '');
        const nodeData = {
          user_id: Number(senderUin) || 0,
          nickname: mapped.sender.nickname || '',
          time: Number(mapped.time) || 0,
          message_seq: Number(mapped.seq) || 0,
          avatar_url: senderUin && senderUin !== '0'
            ? `https://q.qlogo.cn/headimg_dl?dst_uin=${senderUin}&spec=0&img_type=jpg` : '',
          content: keepRaw ? mapped.elements : stripForwardRaw(mapped.elements)
        };
        // A nested forward card needs its own message id for
        // getMultiMsg(peer, parentMsgId, msgId); this is not the sequence.
        if (mapped.message_id !== undefined && mapped.message_id !== null
            && String(mapped.message_id) !== '') {
          nodeData.message_id = String(mapped.message_id);
        }
        nodes.push({ type: 'node', data: nodeData });
      }
      if (!nodes.length) fail('NOT_FOUND', 'Forward contains no readable messages');
      return { message: nodes };
    }
    if (op === 'forward.send') {
      // Sends a merged forward.
      //
      // The client's own call shape, from the intercepted captures:
      //
      //   multiForwardMsgWithComment(
      //     msgInfos,          [{msgId, senderShowName}]
      //     srcContact,        {chatType, peerUid, guildId}
      //     dstContact,        {chatType, peerUid, guildId}
      //     commentElements,   [] always
      //     msgAttributeInfos  {} always
      //   )
      //
      // msgInfos carries only two fields per message. The native layer resolves the bodies from the
      // local store by msgId, so elements must NOT be supplied -- passing a full message record is
      // accepted by the shape check and then ignored, which is a confusing way to fail.
      const svc = service(s, 'Msg', REQUIREMENTS[op].slice(1));

      // Two caller shapes reach this op:
      //
      //   OneBot v11    {group_id|user_id, messages: [node...]}   node = {type:'node', data:{...}}
      //   internal      {chat: {type,id}, source: {type,id}, messages: [{message_id, name}]}
      //
      // OneBot is the one that matters for protocol work, so it is handled directly. Its nodes carry
      // the message content rather than message ids, which the merged-forward call cannot accept --
      // it resolves bodies from the local store by id. So a OneBot node list is rejected with the
      // reason spelled out, instead of silently producing an empty card.
      const dstChat = p.chat
        || (p.group_id !== undefined
          ? { type: 'group', id: p.group_id }
          : (p.user_id !== undefined ? { type: 'private', id: p.user_id } : null));
      if (!object(dstChat) || !['group', 'private'].includes(dstChat.type)) {
        invalid('chat must specify group or private');
      }
      const dstType = dstChat.type === 'group' ? 2 : 1;
      const dstId = id(dstChat.id, 'chat.id');
      const dstPeer = dstType === 2 ? dstId : await resolveUid(dstId);
      if (dstType === 1 && (typeof dstPeer !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(dstPeer))) {
        fail('UNSUPPORTED', 'No verified private-peer UID mapping for this forward target');
      }

      const srcChat = p.source;
      let srcContact;
      let msgInfos;

      // A `source` only applies to the internal shape, where messages are bare `{message_id, name}`.
      //
      // OneBot callers build `node` segments instead, and a node's content has to be materialized before it
      // has an id -- so `source` cannot describe it. Testing for node segments rather than for `source`
      // keeps a caller that sends both from being routed into a branch that would reject every entry.
      // OneBot names this field ``messages``; the reference implementation's action wrapper also
      // accepts ``message``. QSICK advertises the former but must accept the
      // latter so a the reference implementation-profile consumer can forward without special-casing.
      const forwardEntries = Array.isArray(p.messages)
        ? p.messages
        : (Array.isArray(p.message) ? p.message : null);
      const looksLikeNodes = Array.isArray(forwardEntries)
        && forwardEntries.some(n => object(n) && n.type === 'node');
      if (object(srcChat) && Array.isArray(forwardEntries) && !looksLikeNodes) {
        // Explicit source conversation: messages are identified by msgId within it.
        const srcType = srcChat.type === 'group' ? 2 : 1;
        const srcId = id(srcChat.id, 'source.id');
        const srcPeer = srcType === 2 ? srcId : await resolveUid(srcId);
        srcContact = { chatType: srcType, peerUid: String(srcPeer), guildId: '' };
        msgInfos = forwardEntries.map(item => {
          if (!object(item) || item.message_id === undefined) {
            invalid('each message needs message_id');
          }
          const m = String(item.message_id);
          if (!/^\d{1,20}$/.test(m)) invalid('message_id must be a decimal string');
          const name = typeof item.name === 'string' ? item.name : '';
          return { msgId: m, senderShowName: name.slice(0, 64) };
        });
      } else if (Array.isArray(forwardEntries)) {
        // OneBot node list.
        //
        // A node carries either a message id (`data.id`) or message *content* (`data.content`). The
        // merged-forward call resolves bodies from the local store by msgId, so content has to become a real
        // message before it can be forwarded. The reference implementation does exactly that: it sends each node's content to
        // itself -- a C2C message to its own uid -- and then forwards the resulting ids with itself as the
        // source conversation.
        //
        // This used to be a flat refusal, which made every go-cqhttp-shaped `send_group_forward_msg` /
        // `send_private_forward_msg` fail. That is the shape real plugins send -- Yunzai's update plugin
        // builds nodes from content alone -- so the feature was simply unusable.
        const selfUin = String(options.getIdentity().uin || '');
        const selfUid = String(options.getIdentity().uid || '');
        if (!selfUid) fail('NOT_READY', 'The account has no uid yet; cannot materialize forward nodes');
        const infos = [];
        for (const node of forwardEntries) {
          if (!object(node) || node.type !== 'node' || !object(node.data)) {
            invalid('each entry must be a node with a data object');
          }
          const nd = node.data;
          const name = typeof nd.name === 'string' ? nd.name.slice(0, 64) : '';
          const nodeId = nd.id !== undefined && nd.id !== null ? nd.id : nd.message_id;
          if (nodeId !== undefined && nodeId !== null && String(nodeId) !== '') {
            // An id refers to a message this session has seen; the native record carries both the real
            // msgId and the peer it came from.
            const ref = options.messageRefs instanceof Map ? options.messageRefs.get(String(nodeId)) : undefined;
            if (!ref || !object(ref.peer)) {
              fail('NOT_FOUND', '转发消息失败，未找到消息: ' + String(nodeId), { id: String(nodeId) });
            }
            infos.push({ msgId: String(ref.msgId ?? nodeId), senderShowName: name });
            continue;
          }
          if (!Array.isArray(nd.content) || !nd.content.length) {
            invalid('a node needs either data.id or a non-empty data.content');
          }
          if (typeof options.sendMessage !== 'function') {
            fail('UNSUPPORTED', 'materializing forward nodes needs an injected verified send handler');
          }
          // Sent to self so it lands in the local store with a msgId the forward call can resolve. This goes
          // through the sender rather than `sendMsg` directly because the raw ack carries no message id --
          // only the receipt does.
          const staged = await options.sendMessage(
            { chat: { type: 'private', id: selfUin }, elements: nd.content },
            { session: s, resolveUid, messageRefs: options.messageRefs });
          const stagedId = String((staged && (staged.message_id_str || staged.message_id)) || '');
          if (!stagedId) fail('INVALID_RESULT', '转发消息失败，生成节点为空');
          infos.push({ msgId: stagedId, senderShowName: name || String(options.getIdentity().nickname || '') });
        }
        msgInfos = infos;
        // Every node was materialized as a message to ourselves, so that is the source conversation.
        srcContact = { chatType: 1, peerUid: selfUid, guildId: '' };
      } else {
        invalid('messages must be an array of nodes');
      }

      if (!msgInfos.length) fail('INVALID', 'forward needs at least one message');
      // The client renders a summary; an oversized list is refused here rather than after upload.
      if (msgInfos.length > 200) invalid('forward is limited to 200 messages');

      const dstContact = { chatType: dstType, peerUid: String(dstPeer), guildId: '' };
      // The last argument is a Map, not a plain object.
      //
      // The reference implementation's measured call (the reference implementation `multiForwardMsg`):
      //
      //     multiForwardMsgWithComment(msgInfos, srcPeer, destPeer, [], new Map())
      //
      // Passing `{}` there is a type mismatch the native binding does not reject cleanly: measured on this
      // client the call never returned at all, which blocked the JS thread and with it every later action
      // (`loop-ticks.txt` stops advancing and the only way out is a restart).
      // Capture the card that was already at the top before sending. The
      // native record is published asynchronously and its msgTime can be
      // zero or slightly behind this process's clock, so "newer than now"
      // alone is not a reliable test; a different msgId is.
      let previousMessageId = '';
      try {
        const before = await svc.getAioFirstViewLatestMsgs(dstContact, 1);
        const beforeList = object(before) && Array.isArray(before.msgList) ? before.msgList : [];
        if (object(beforeList[0]) && beforeList[0].msgId !== undefined) {
          previousMessageId = String(beforeList[0].msgId);
        }
      } catch (_) { /* a missing baseline only weakens the newness check */ }
      const startedAt = Math.floor(Date.now() / 1000);
      // The ack has no message id; the client publishes the card through
      // NodeIKernelMsgListener/onMsgInfoListUpdate. Listen for it instead of
      // polling the latest card, which can lag behind the native record.
      let forwardHandle = null;
      let forwardSettled = false;
      let forwardResolve = () => {};
      const selfUin = String(options.getIdentity().uin || '');
      const receipt = new Promise((resolve) => { forwardResolve = resolve; });
      const finishReceipt = (value) => {
        if (forwardSettled) return;
        forwardSettled = true;
        try { if (forwardHandle !== null) svc.removeKernelMsgListener(forwardHandle); } catch (_) { /* gone */ }
        forwardResolve(value);
      };
      const receiptTimer = setTimeout(() => finishReceipt(''), 3500);
      try {
        forwardHandle = svc.addKernelMsgListener({
          onMsgInfoListUpdate: (payload) => {
            let list = payload;
            if (list && !Array.isArray(list) && Array.isArray(list[0])) list = list[0];
            if (!Array.isArray(list)) return;
            for (const item of list) {
              if (!object(item)) continue;
              if (String(item.chatType) !== String(dstType)) continue;
              if (String(item.peerUid) !== String(dstPeer)) continue;
              const sender = String(item.senderUin || (item.sender && item.sender.uin) || '');
              if (selfUin && sender && sender !== selfUin) continue;
              const mid = item.msgId === undefined ? '' : String(item.msgId);
              if (mid) { finishReceipt(mid); return; }
            }
          },
        });
      } catch (_) {
        finishReceipt('');
      }
      let ack;
      try {
        ack = resultCode(await svc.multiForwardMsgWithComment(
          msgInfos, srcContact, dstContact, [], new Map()));
      } catch (error) {
        clearTimeout(receiptTimer);
        finishReceipt('');
        throw error;
      }
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during forward send');
      // The ack carries no message id; the card is published asynchronously.
      //
      // The reference implementation gets the id by waiting on `NodeIKernelMsgListener/onMsgInfoListUpdate` for a message from this
      // peer. The dispatcher has no event bus, so it asks the same service for the newest message instead and
      // accepts it only if it appeared after the call started. Bounded on purpose: a client that cannot answer
      // still gets `message_id: 0` rather than a stalled action.
      let messageId = 0;
      const eventMessageId = await receipt;
      clearTimeout(receiptTimer);
      if (eventMessageId) messageId = eventMessageId;
      const resId = ack && ack.resId ? String(ack.resId) : '';
      // Reuse `svc`: it is already this session's Msg service. Asking `service()` for a second one re-validates
      // and can throw, which would abandon the lookup entirely -- measured as a 0.3 s return with no id even
      // though the very same method answers fine when the history action calls it.
      for (let attempt = 0; attempt < 12 && !messageId; attempt += 1) {
        try {
          if (attempt) await new Promise(resolve => setTimeout(resolve, 250));
          const latest = await svc.getAioFirstViewLatestMsgs(dstContact, 1);
          const list = object(latest) && Array.isArray(latest.msgList) ? latest.msgList : [];
          const newest = list[0];
          if (!object(newest)) continue;
          const candidate = resultId(newest.msgId, 'msgId');
          const sentAt = Number(newest.msgTime) || 0;
          // Prefer a different id from the baseline; fall back to the
          // timestamp when the baseline could not be read.
          if (candidate !== previousMessageId || (!previousMessageId && sentAt >= startedAt)) {
            messageId = candidate;
          }
        } catch (_) { /* keep trying, the forward itself already succeeded */ }
      }
      return { message_id: messageId, res_id: resId };
    }
    if (op === 'group.file.list') {
      // Lists one folder. The root is "/", not "" -- measured: an empty folderId returns an empty
      // item list with retCode 0, so the call looks successful while showing nothing. A folder
      // created moments earlier only appeared once the id was "/".
      const groupId = id(p.group_id, 'group_id');
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(2));
      const msg = service(s, 'Msg', ['addKernelMsgListener', 'removeKernelMsgListener']);
      const folderId = p.folder_id === undefined || p.folder_id === '' ? '/' : String(p.folder_id);
      const start = p.start_index === undefined ? 0 : Number(p.start_index);
      const count = p.file_count === undefined ? 50 : Number(p.file_count);
      if (!Number.isFinite(start) || start < 0) invalid('start_index must be >= 0');
      if (!Number.isFinite(count) || count <= 0 || count > 200) invalid('file_count must be 1..200');
      const response = await richMediaEvent(rm, msg, 'getGroupFileList',
        [groupId, { folderId, startIndex: start, fileCount: count }],
        'onGroupFileInfoUpdate',
        (payload) => {
          if (!object(payload)) return undefined;
          // The event fires per page; only a finished page answers this request.
          if (payload.isEnd !== true) return undefined;
          return payload;
        });
      const code = Number(response.retCode);
      if (code !== 0) fail('UPSTREAM', `Group file listing failed: retCode=${code} ${response.retMsg || ''}`.trim());
      const items = Array.isArray(response.item) ? response.item : [];
      return {
        group_id: Number(groupId),
        folder_id: folderId,
        files: items.map(item => normalizeFileEntry(item, groupId)).filter(Boolean),
        all_file_count: response.allFileCount === undefined ? items.length : Number(response.allFileCount),
        next_index: response.nextIndex === undefined ? 0 : Number(response.nextIndex),
      };
    }
    if (op === 'group.file.count') {
      const groupId = id(p.group_id, 'group_id');
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      const response = resultCode(await rm.batchGetGroupFileCount([groupId]));
      const counts = Array.isArray(response.groupFileCounts) ? response.groupFileCounts : [];
      return { group_id: Number(groupId), file_count: counts.length ? Number(counts[0]) : 0 };
    }
    if (op === 'group.file.info') {
      const groupId = id(p.group_id, 'group_id');
      const fileId = text(p.file_id);
      if (!fileId) invalid('file_id is required');
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      let response;
      try {
        response = resultCode(await withTimeout(Promise.resolve(rm.getGroupFileInfo(groupId, fileId)),
          5000, 'group.file.info timed out'));
      } catch (error) {
        // Linux no-UI clients can leave this RichMedia completion hanging. The
        // list feed returns the same fileInfo object and completes reliably.
        const listing = await listGroupFiles(groupId);
        const found = listing.files.find(item => item.file_id === fileId);
        if (!found) throw error;
        return { group_id: Number(groupId), file_id: fileId, info: found.raw, fallback: true };
      }
      // The info payload nests the entry; keep both so a caller can see the whole thing.
      return { group_id: Number(groupId), file_id: fileId, info: response };
    }
    if (op === 'group.file.trans') {
      // Asks the client to transfer a group file into its own pipeline.
      //
      // The kernel signature is (groupCode, fileId), and the reply nests a result object:
      // { transGroupFileResult: { result: { retCode, retMsg } } }. Reading retCode out of that shape
      // rather than treating a returned object as success is the difference between reporting the
      // server's answer and reporting that a call returned.
      const groupId = id(p.group_id, 'group_id');
      const fileId = text(p.file_id);
      if (!fileId) invalid('file_id is required');
      const rm = service(s, 'RichMedia', ['transGroupFile']);
      const raw = await rm.transGroupFile(groupId, fileId);
      if (!object(raw)) badResult('transGroupFile response is not an object');
      const nested = object(raw.transGroupFileResult) ? raw.transGroupFileResult : {};
      const result = object(nested.result) ? nested.result : nested;
      const code = Number(result.retCode === undefined ? result.result : result.retCode);
      if (Number.isFinite(code) && code !== 0) {
        fail('UPSTREAM', `transGroupFile failed: retCode=${code} ${result.retMsg || result.errMsg || ''}`.trim());
      }
      return { group_id: Number(groupId), file_id: fileId, ok: true, raw };
    }
    if (op === 'group.file.delete.oidb'
        || op === 'group.file.rename.oidb'
        || op === 'group.file.move.oidb') {
      // OIDB variants of delete / rename / move, matching the reference implementation's packet layout.
      //
      // The kernel methods (RichMediaService.deleteGroupFile and friends) already work and stay as the
      // default. These exist because the reference implementation drives the same operations over OIDB 0x6D6 with
      // sub-services 3/4/5, and a caller that wants byte-for-byte parity with the reference implementation needs that path.
      // The send path also needs the native hook, since the reply carries binary fields.
      const groupId = id(p.group_id, 'group_id');
      const fileId = text(p.file_id);
      if (!fileId) invalid('file_id is required');
      let groupfile;
      try {
        groupfile = typeof options.loadModule === 'function'
          ? options.loadModule('headless_groupfile.cjs')
          : require('./headless_groupfile.cjs');
      } catch (error) {
        fail('UNSUPPORTED', `group file module unavailable: ${String(error && error.message || error).slice(0, 160)}`);
      }
      const sendOptions = {
        require: (typeof require === 'function') ? require : options.loadModule.require,
      };
      try {
        let result;
        if (op === 'group.file.delete.oidb') {
          result = await groupfile.deleteGroupFile(
            () => s.getMsgService(), groupId, fileId, sendOptions);
          return { group_id: Number(groupId), file_id: fileId, ok: true, via: 'oidb' };
        }
        if (op === 'group.file.rename.oidb') {
          const name = text(p.file_name ?? p.name);
          if (!name) invalid('file_name is required');
          const parent = p.folder_id === undefined ? '/' : String(p.folder_id);
          result = await groupfile.renameGroupFile(
            () => s.getMsgService(), groupId, fileId, name, parent, sendOptions);
          return { group_id: Number(groupId), file_id: fileId, file_name: name, ok: true, via: 'oidb' };
        }
        const from = p.folder_id === undefined ? '/' : String(p.folder_id);
        const to = p.target_folder_id === undefined ? '/' : String(p.target_folder_id);
        result = await groupfile.moveGroupFile(
          () => s.getMsgService(), groupId, fileId, from, to, sendOptions);
        return { group_id: Number(groupId), file_id: fileId, from_folder: from, to_folder: to,
                 ok: true, via: 'oidb' };
      } catch (error) {
        const code = error && error.code;
        const message = String((error && error.message) || error);
        if (code === 'NO_BUFFER') fail('UNSUPPORTED', message.slice(0, 260));
        if (code === 'NO_BODY' || code === 'UPSTREAM' || code === 'TRANSPORT') {
          fail('UPSTREAM', message.slice(0, 300));
        }
        throw error;
      }
    }
    if (op === 'group.file.delete.kernel') {
      const groupId = id(p.group_id, 'group_id');
      const fileId = text(p.file_id);
      if (!fileId) invalid('file_id is required');
      // busId identifies which storage a file sits in; it is required by the kernel, not optional.
      const busId = p.bus_id === undefined ? undefined : Number(p.bus_id);
      if (busId === undefined || !Number.isFinite(busId)) {
        invalid('bus_id is required to delete a group file; read it from group.file.list');
      }
      const rm = service(s, 'RichMedia', ['deleteGroupFile']);
      const response = resultCode(await rm.deleteGroupFile(groupId, fileId, busId));
      return { group_id: Number(groupId), file_id: fileId, result: response, via: 'kernel' };
    }
    if (op === 'group.folder.create') {
      const groupId = id(p.group_id, 'group_id');
      const name = text(p.folder_name ?? p.name);
      if (!name) invalid('folder_name is required');
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      const response = resultCode(await rm.createGroupFolder(groupId, name));
      // The reference implementation's RichMedia declaration returns resultWithGroupItem.groupItem, not the name as an ID.
      // Read only explicit native folder IDs from this creation response. A name-only list lookup
      // cannot distinguish an existing folder or concurrent creation; never create again to retry.
      const ids = new Set();
      const addId = value => { if (typeof value === 'string' && value.trim()) ids.add(value); };
      addId(response.folderId);
      const created = response.resultWithGroupItem;
      if (object(created)) {
        addId(created.folderId);
        if (Array.isArray(created.groupItem)) {
          for (const item of created.groupItem) {
            if (object(item) && object(item.folderInfo)) addId(item.folderInfo.folderId);
          }
        }
      }
      // A creation that the service confirmed but whose response names no folder ID is still a
      // creation: `resultCode` above would have thrown otherwise. Failing here turned a folder that
      // now exists into "nothing was created", and a caller that retried made a second one. The ID
      // is left empty for the action layer to resolve, which checks the listing before and after so
      // that a pre-existing folder of the same name cannot be mistaken for this one.
      if (ids.size > 1) {
        badResult('Folder creation returned several different folderIds; refusing to guess which one is new');
      }
      if (ids.size === 0) {
        return { group_id: Number(groupId), folder_id: '', folder_name: name,
                 result: response, folder_id_unavailable: true };
      }
      return { group_id: Number(groupId), folder_id: [...ids][0], folder_name: name, result: response };
    }
    if (op === 'group.folder.delete') {
      const groupId = id(p.group_id, 'group_id');
      const folderId = text(p.folder_id);
      if (!folderId) invalid('folder_id is required');
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      const response = resultCode(await rm.deleteGroupFolder(groupId, folderId));
      return { group_id: Number(groupId), folder_id: folderId, result: response };
    }
    if (op === 'group.folder.rename') {
      const groupId = id(p.group_id, 'group_id');
      const folderId = text(p.folder_id);
      const name = text(p.folder_name ?? p.name);
      if (!folderId) invalid('folder_id is required');
      if (!name) invalid('folder_name is required');
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      const response = resultCode(await rm.renameGroupFolder(groupId, folderId, name));
      return { group_id: Number(groupId), folder_id: folderId, folder_name: name, result: response };
    }
    if (op === 'group.file.rename') {
      const groupId = id(p.group_id, 'group_id');
      const fileId = text(p.file_id);
      const name = text(p.file_name ?? p.name);
      if (!fileId) invalid('file_id is required');
      if (!name) invalid('file_name is required');
      // Optional, defaulting to bus 102, for the same reason as move: the reference implementation marks it optional.
      const busId = p.bus_id === undefined || p.bus_id === null ? 102 : Number(p.bus_id);
      if (!Number.isFinite(busId)) invalid('bus_id must be a number');
      // Rename takes five arguments; the fifth is the parent folder, empty for the root.
      //
      // Root is '/', not '' -- the same distinction that made group.file.list return nothing when it
      // was passed an empty folder id. An absent parent_folder_id means "the root", so it maps to '/'.
      const parent = p.parent_folder_id === undefined || p.parent_folder_id === ''
        ? '/' : String(p.parent_folder_id);
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      const response = resultCode(await rm.renameGroupFile(groupId, fileId, name, busId, parent));
      return { group_id: Number(groupId), file_id: fileId, file_name: name, result: response };
    }
    if (op === 'group.file.move') {
      const groupId = id(p.group_id, 'group_id');
      const fileId = text(p.file_id);
      if (!fileId) invalid('file_id is required');
      // busId identifies which storage the file sits in. the reference implementation treats it as optional everywhere it
      // appears (`bus_id?` / `busid?`), so requiring it rejected requests both clients consider valid.
      // Group files live on bus 102 -- the constant both implementations send when they do fill it in.
      const busId = p.bus_id === undefined || p.bus_id === null ? 102 : Number(p.bus_id);
      if (!Number.isFinite(busId)) invalid('bus_id must be a number');
      // Move also takes five; the last two are the source and destination folders.
      const from = p.folder_id === undefined ? '' : String(p.folder_id);
      const to = p.target_folder_id === undefined ? '' : String(p.target_folder_id);
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      const response = resultCode(await rm.moveGroupFile(groupId, fileId, busId, from, to));
      return { group_id: Number(groupId), file_id: fileId, from_folder: from, to_folder: to, result: response };
    }
    if (op === 'group.file.upload' || op === 'upload_private_file') {
      // Creates a group file, or sends a file to a friend, by sending a FILE message element.
      //
      // This is the route the reference implementation's own upload_group_file action takes, and it is the one that works.
      // The alternative -- building the BDH highway transfer by hand -- needs a `serviceTicket` from
      // HttpConn.0x6ff_501, and that request returns an empty buffer unless `ver` is encoded at field
      // 15 *and* the client's BDH config has already been refreshed. Both conditions were painful to
      // find and neither is needed here: the client uploads the bytes itself when asked to send a file
      // element, so the ticket, the chunk framing, the retries and the progress reporting all stay
      // inside the client where they cannot drift.
      //
      // The element needs exactly four fields. Supplying a hash or a file uuid is neither required nor
      // expected -- the client fills those in during send and replaces the element with the server's
      // identifiers. `folderId` may be empty for the group root, and C2C has no folders at all.
      const isPrivate = op === 'upload_private_file' || p.group_id === undefined;
      let groupId = 0;
      let peer;
      if (isPrivate) {
        const userId = id(p.user_id, 'user_id');
        // A C2C peer is addressed by uid, not by account number, so the mapping has to be known.
        // Guessing `u_<uin>` is wrong on this build; report the gap instead of sending into nothing.
        const peerUid = await resolveUid(userId);
        if (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid)) {
          fail('UNSUPPORTED', 'No verified peer UID for this account; a private file needs it');
        }
        peer = { chatType: 1, peerUid, guildId: '' };
      } else {
        groupId = id(p.group_id, 'group_id');
        peer = { chatType: 2, peerUid: String(groupId), guildId: '' };
      }
      // A private upload must never be handed to the group element fields by accident.
      const sourcePath = text(p.file_path ?? p.path ?? p.file);
      if (!sourcePath) invalid('file_path is required');
      const fileName = text(p.name ?? p.file_name ?? '') || basenameOf(sourcePath);
      if (!fileName) invalid('name is required when file_path has no basename');
      const folderId = isPrivate ? '' : (p.folder_id === undefined || p.folder_id === null
        ? '' : String(p.folder_id));

      // Verify the file is readable here, in the injected process. A path that exists on the caller's
      // side may not be visible from QQ's process, and the resulting failure (an empty size) would be
      // reported much later as a generic transfer error.
      let size = 0;
      try {
        const fs = require('fs');
        size = fs.statSync(sourcePath).size;
      } catch (error) {
        fail('INVALID', `file_path is not readable from the client process: ${String(
          (error && error.message) || error).slice(0, 160)}`);
      }
      if (!size) invalid('file is empty; QQ rejects zero-byte uploads');

      const msg = service(s, 'Msg', ['sendMsg', 'addKernelMsgListener', 'removeKernelMsgListener']);

      // Watch for the outcome. A successful file send lands as a message; the file id is what a caller
      // needs, and it only exists once the client has uploaded and the server has assigned it.
      //
      // The wait is deliberately shorter than the op's own deadline. An earlier version waited 25s,
      // which is longer than the action lets it run: the upload itself succeeded and the file appeared
      // in the group, but the op had already been killed, so a successful operation was reported as a
      // timeout. Losing the file id is a lesser problem than losing the whole result -- a caller can
      // still confirm the upload by listing the group.
      const confirmation = new Promise((resolve) => {
        let handle = null;
        const timer = setTimeout(() => finish(null), 8000);
        function finish(value) {
          clearTimeout(timer);
          try { if (handle !== null) msg.removeKernelMsgListener(handle); } catch (error) { /* gone */ }
          resolve(value);
        }
        try {
          handle = msg.addKernelMsgListener({
            onMsgInfoListUpdate: (payload) => {
              // The callback receives a list; scan it for our file element rather than assuming the
              // first entry is ours -- other traffic can arrive in the same batch.
              let list = payload;
              if (list && !Array.isArray(list) && Array.isArray(list[0])) list = list[0];
              if (!Array.isArray(list)) return;
              for (const item of list) {
                if (!object(item)) continue;
                const elements = Array.isArray(item.elements) ? item.elements : [];
                for (const element of elements) {
                  if (!object(element)) continue;
                  if (!object(element.fileElement)) continue;
                  const uuid = text(element.fileElement.fileUuid);
                  if (uuid) { finish({ file_id: uuid, msg_id: text(item.msgId) }); return; }
                }
              }
            },
          });
        } catch (error) {
          finish(null);
        }
      });

      const element = {
        elementType: 3, // FILE
        elementId: '',
        fileElement: {
          fileName,
          folderId,
          filePath: sourcePath,
          fileSize: String(size),
        },
      };
      const ack = await msg.sendMsg('0', peer, [element], new Map());
      if (object(ack) && Number(ack.result) !== 0 && Number(ack.result) !== -1) {
        fail('UPSTREAM', `QQ rejected the file send: ${text(ack.errMsg) || text(ack.result)}`);
      }
      // A -1 here is not decisive: the ack and the message list race, and the file can still land.
      const result = await confirmation;

      // The upload itself is what this op does, and by the time sendMsg returns the client has taken
      // the file and started transferring. The file id is extra -- it arrives on a message the client
      // may report after the action deadline, so treating its absence as failure reported a completed
      // upload as a timeout in roughly one run in three.
      //
      // Reporting success on the send, with the id when it arrives, means a caller who needs the id can
      // wait for it or look it up in the listing, while a caller who just wanted the file uploaded is
      // not made to care.
      const accepted = Boolean(result) || !(object(ack) && Number(ack.result) < 0);
      if (!accepted) {
        fail('UPSTREAM', `QQ did not accept the file send: ${text(ack && ack.errMsg) || 'no reason given'}`);
      }
      // The result shape follows the destination: a group upload reports its folder, a private one
      // has no folder and reports the recipient instead, so a caller is not handed a `folder_id`
      // that means nothing.
      const location = isPrivate
        ? { user_id: Number(p.user_id), chat_type: 'private' }
        : { group_id: Number(groupId), folder_id: folderId || '/', chat_type: 'group' };
      return {
        ...location,
        file_name: fileName,
        file_size: size,
        file_id: result ? result.file_id : '',
        msg_id: result ? result.msg_id : '',
        ok: true,
        file_id_pending: !result,
        note: result ? '' : 'upload accepted; the file id was not reported in time -- '
          + (isPrivate ? 'read it from the sent message' : 'list the group to read it'),
      };
    }
    if (op === 'private.file.download_url') {
      // A private file's download URL, or an honest account of why it is not available yet.
      //
      // Two sources, tried in order:
      //
      //   1. The received message element, if it carried `downloadUrl`. That is free and exact --
      //      but it has not been observed populated on this build, so it cannot be the only path.
      //   2. OIDB 0xE37_800 (report 15). The command and the md5 requirement are known; the request
      //      layout is not, which is why `headless_privatefile.cjs` returns the raw response.
      //
      // What is never done here: inventing a URL by templating a host and a path. A wrong URL moves
      // the failure to the download, where it is much harder to diagnose.
      const userId = id(p.user_id, 'user_id');
      const fileId = text(p.file_id);
      if (!fileId) invalid('file_id is required');
      const fileHash = text(p.file_hash ?? p.file_md5 ?? '');
      const known = text(p.download_url ?? '');
      if (known) {
        return { user_id: Number(userId), file_id: fileId, url: known, via: 'message-element' };
      }
      let privatefile;
      try {
        privatefile = typeof options.loadModule === 'function'
          ? options.loadModule('headless_privatefile.cjs')
          : require('./headless_privatefile.cjs');
      } catch (error) {
        fail('UNSUPPORTED', `private file module unavailable: ${String((error && error.message) || error).slice(0, 160)}`);
      }

      // 真正取地址：OIDB 0xE37_1200，也就是参考实现 `DownloadPrivateFile` 用的子命令。
      //
      // 以前这里直接调探针（子命令 800）然后无条件 fail —— 800 根本不回答下载地址。1200 的
      // 请求/响应字段号在参考实现的 proto 里是写全的；`fileHash` 要的是元素的 `file10MMd5`。
      //
      // 发送必须走 `sendOidbRaw`（它装 napi2native 钩子）。实测直接 `sendSsoCmdReqByContend`
      // 会被客户端把 Buffer 参数弄坏，服务端回 `invalid pkg and decode req failed` —— 与
      // `sendOidbThrough` 那段注释记录的是同一件事，只是这里需要拿到回复正文，不能复用它
      // （它把 buffer 丢掉了，只回 errorCode 0）。
      // `receiverUid` 要填**自己**，不是对方。
      //
      // 参考实现的调用处传的是 `msg.peerUid`（`api/msg.ts:184`），但它的三处命名都指向"自己"：
      // proto 字段 `receiverUid`、build 参数 `selfUid`、operation 参数 `self_id`。实测也确认了：
      // 用对方 uid 一律 `result=24 请求超时`（5 s 以上仍不回），用自己的 uid 390–440 ms 就回
      // `state=ok`，并带一个能直接下载的地址（HTTP 200、1324800 字节，与元素的 file_size 一致）。
      // 所以这里按实测来，并在注释里留下这条与参考实现调用处的差异，免得下一个人照它改回去。
      const who = await options.getIdentity();
      if (!object(who) || !who.uin) fail('NOT_READY', 'Login identity is not available for the private file request');
      // 优先用登录身份里带的 uid；它偶尔是空的（登录早期），所以退回按自己的 uin 解析。
      const selfUid = /^u_[A-Za-z0-9_-]+$/.test(String(who.uid || ''))
        ? String(who.uid)
        : await resolveUid(who.uin);
      const sendEnvelope = async (cmd, subCmd, packetBody, reserved) => {
        let binary = null;
        try {
          binary = typeof options.loadModule === 'function'
            ? options.loadModule('headless_groupfile.cjs')
            : require('./headless_groupfile.cjs');
        } catch (error) { binary = null; }
        const oidb = typeof options.loadModule === 'function'
          ? options.loadModule('headless_oidb.cjs')
          : require('./headless_oidb.cjs');
        if (binary && typeof binary.sendOidbRaw === 'function') {
          const raw = await binary.sendOidbRaw(() => s.getMsgService(), cmd, subCmd, packetBody, {
            require: typeof require === 'function' ? require
              : (options.loadModule && options.loadModule.require),
            reserved,
          });
          const buffer = Buffer.isBuffer(raw) ? raw : Buffer.from(raw || []);
          // `rspbuffer` 已经是**业务包**：客户端把 OIDB 信封剥掉了。
          //
          // 再套一次 `decodeOidb` 会去找 field 4（信封里的 body），而这里没有信封，于是得到
          // 空 body、上层的说法变成"reply had no business body"——看起来像服务端没回内容，
          // 实际是我们多解了一层。字符串那条路径（`sendOidb`）返回的 `decoded.body` 同样是
          // 业务包，所以两条路在这里汇合。
          return { errorCode: 0, errorMsg: '', body: buffer };
        }
        return oidb.sendOidb(() => s.getMsgService(), cmd, subCmd, packetBody, 8000, 'trpc', reserved);
      };
      const download = await privatefile.getPrivateFileUrl(sendEnvelope, {
        receiverUid: selfUid,
        fileUuid: fileId,
        fileHash,
      });
      if (download.ok && download.url) {
        return {
          user_id: Number(userId),
          file_id: fileId,
          url: download.url,
          via: 'oidb-0xE37_1200',
          server: download.server,
          port: download.port,
          raw_url: download.raw_url,
        };
      }

      fail('UNSUPPORTED',
        `private file URL (OIDB 0x${privatefile.DOWNLOAD_SUB_COMMAND}): ${download.note || 'no url'}`
        + (download.error_code ? ` errorCode=${download.error_code}` : '')
        + (download.error_msg ? ` ${download.error_msg}` : '')
        + (download.state ? ` state=${download.state}` : '')
        + (selfUid ? '' : ' (no self uid)')
        + (download.server ? ` server=${download.server}:${download.port}` : '')
        + (download.raw_url ? ` path=${String(download.raw_url).slice(0, 120)}` : ''),
        {
          sub_command: privatefile.DOWNLOAD_SUB_COMMAND,
          has_hash: Boolean(fileHash),
          has_self_uid: Boolean(selfUid),
          hex: download.hex,
        });
    }
    if (op === 'friend.requests' || op === 'friend.requests.doubt'
        || op === 'friend.approve' || op === 'friend.approve.doubt') {
      // Read-only listings and the approval that needs them. The kernel objects are passed through as
      // plain JSON on purpose: their field names (`reqTime`, `friendUid`, ...) are what the approval
      // quotes, and a probe that only returned pre-picked fields could not tell a wrong pick from a
      // missing one. Measured 2026-12-01 on QQ 9.9.33-52230:
      //   buddyReqs[] { friendUid, friendNick, reqTime, extWords, isDecide, isAgreed, isInitiator,
      //                 isDoubt, reqType, reqSubType, addSource, sourceId, groupCode, flag=0, ... }
      //   doubtList[] { uid, nick, reqTime, msg, reason, source, sex, age, groupCode }
      // `flag` in the kernel object is NOT the OneBot flag; `reqTime` is (the reference implementation uses it the same way).
      const svc = service(s, 'Buddy', REQUIREMENTS[op].slice(1));
      const deadlineMs = p.timeout_ms === undefined ? 15000
        : integer(p.timeout_ms, 'timeout_ms', 1000, 120000);
      const buddy = ['addKernelBuddyListener', 'removeKernelBuddyListener'];
      const plain = (value) => {
        try { return JSON.parse(JSON.stringify(value)); } catch (error) { return { unserializable: true }; }
      };
      const pending = async () => {
        const ret = await groupEvent(svc, 'getBuddyReq', [], 'onBuddyReqChange', (...eventArgs) => {
          const first = eventArgs[0];
          if (Array.isArray(first)) return { buddyReqs: first };
          if (first && typeof first === 'object' && Array.isArray(first.buddyReqs)) return first;
          return undefined;
        }, deadlineMs, buddy);
        return Array.isArray(ret && ret.buddyReqs) ? ret.buddyReqs : [];
      };
      const doubts = async () => {
        const date = Date.now().toString();
        const count = p.count === undefined ? 20 : integer(p.count, 'count', 1, 200);
        const ret = await groupEvent(svc, 'getDoubtBuddyReq', [date, count, ''], 'onDoubtBuddyReqChange',
          (data) => (data && String(data.reqId) === date ? data : undefined), deadlineMs, buddy);
        return Array.isArray(ret && ret.doubtList) ? ret.doubtList : [];
      };
      const uinOfUid = async (target) => (await uinsOfUids(s, [target])).get(String(target || '')) || '';
      if (op === 'friend.requests') {
        const rows = await pending();
        const uins = await uinsOfUids(s, rows.map((item) => item && item.friendUid));
        return { count: rows.length, requests: rows.map((item) => ({
          ...plain(item), friendUin: uins.get(String((item && item.friendUid) || '')) || '' })) };
      }
      if (op === 'friend.requests.doubt') {
        const rows = await doubts();
        const uins = await uinsOfUids(s, rows.map((item) => item && item.uid));
        return { count: rows.length, requests: rows.map((item) => ({
          ...plain(item), friendUin: uins.get(String((item && item.uid) || '')) || '' })) };
      }

      const approve = bool(p, 'approve', true);
      const wantedUid = String(p.user_id_uid || '').trim();
      const wantedFlag = String(p.flag || '').trim();
      let uid = wantedUid;
      if (!uid && p.user_id !== undefined && p.user_id !== null && p.user_id !== '') {
        uid = await resolveUid(p.user_id);
      }
      if (op === 'friend.approve') {
        const rows = await pending();
        const row = rows.find((item) => item && (
          (wantedFlag && String(item.reqTime) === wantedFlag)
          || (uid && String(item.friendUid) === uid)));
        if (!row) {
          fail('NOT_FOUND', 'no pending friend request matches flag/user_id', {
            count: rows.length, flag: wantedFlag, uid });
        }
        // These two calls answer void on this client (the reference implementation does not await a status either); only an
        // object with a `result` field is checked, so a void return is not mistaken for a failure.
        const checked = async (callable) => {
          const ret = await Promise.resolve(callable);
          if (object(ret)) resultCode(ret);
          return ret;
        };
        await checked(svc.approvalFriendRequest({
          friendUid: String(row.friendUid), reqTime: String(row.reqTime), accept: approve,
        }));
        const remark = text(p.remark === undefined ? '' : p.remark, 'remark').trim();
        if (approve && remark) {
          await checked(svc.setBuddyRemark({ uid: String(row.friendUid), remark }));
        }
        // Only an approval raises a notice; a rejection must not wait on a profile lookup. When the
        // caller supplied `user_id`, that number is already proven to match this row, so it is a
        // usable fallback if the uid is unknown to both caches.
        const friendUin = approve
          ? ((await uinOfUid(row.friendUid)) || (/^\d+$/.test(String(p.user_id ?? '').trim())
            ? String(p.user_id).trim() : ''))
          : '';
        return { friendUid: String(row.friendUid), friendUin, reqTime: String(row.reqTime), accept: approve,
          friendNick: String(row.friendNick || ''), remark: approve ? remark : '' };
      }
      // friend.approve.doubt: the filtered bucket, addressed by uid (the OneBot flag there) or reqTime.
      const rows = await doubts();
      // In this bucket the OneBot flag IS the uid; `reqTime` is accepted too so one flag shape
      // works for both buckets. (First live run matched flag against reqTime and found nothing.)
      const row = rows.find((item) => item && (
        (wantedUid && String(item.uid) === wantedUid)
        || (uid && String(item.uid) === uid)
        || (wantedFlag && (String(item.uid) === wantedFlag || String(item.reqTime) === wantedFlag))));
      if (!row) {
        fail('NOT_FOUND', 'no filtered friend request matches flag/user_id', {
          count: rows.length, flag: wantedFlag, uid });
      }
      // The reference implementation passes two empty strings here; their meaning is not documented and was not probed.
      await Promise.resolve(svc.approvalDoubtBuddyReq(String(row.uid), '', ''));
      // This kernel method has no accept parameter: the call above always approves, so reporting
      // `accept: approve` would let a caller believe a rejection happened when it did not.
      const friendUin = (await uinOfUid(row.uid)) || (/^\d+$/.test(String(p.user_id ?? '').trim())
        ? String(p.user_id).trim() : '');
      return { friendUid: String(row.uid), friendUin, reqTime: String(row.reqTime), accept: true,
        nick: String(row.nick || '') };
    }

    if (op === 'group.notices') {
      // The pending group notifications: join requests, invitations, admin changes.
      //
      // This is the only source of a request's `flag` (the kernel calls it `seq`) and of the
      // applicant's uid -- the OLPush frame that announces a request carries neither, which is why
      // the event stream could only say "a request exists" with no applicant.
      //
      // The call is a trigger and the list arrives on a listener. Measured: the earlier pair
      // (fetchGroupNotify / onGroupNotifiesUpdated) answered an empty list on a session that had a
      // pending request; `getSingleScreenNotifies(doubt, '', count)` +
      // `onGroupSingleScreenNotifies(doubt, seq, notifies)` is what the reference implementation uses, and it takes a count.
      //
      // ## Why both `doubt` buckets
      //
      // `doubt` selects a *bucket*, not a filter: the same method with `false` and with `true` returns
      // two different lists. This is not a guess -- the reference implementation's `findNotify` queries `false` and, when
      // that misses, queries `true` (`SetGroupAddRequest.ts:59-62`), and its `get_group_add_request`
      // queries `true` **only** (`GetGroupAddRequest.ts:47`). So a join request can live in the
      // `true` bucket while `false` answers an empty list and nothing looks wrong.
      //
      // That is exactly how a pending request from 192***6487 was reported as `count: 0`: the earlier
      // implementation only ever asked the `false` bucket, and an empty list was then read as "there is
      // nothing pending" rather than "this is the wrong bucket". Querying both removes the guess.
      //
      // Shape per the reference implementation's `NodeIKernelGroupService`:
      //     GroupNotify { seq, type, status, group: { groupCode, groupName }, user1: { uid, nickName },
      //                   user2: {...}, actionUser: {...}, actionTime, postscript, ... }
      // `type` 7 is "a request to join that needs an admin's approval"; `NTGroupRequestOperateTypes`
      // 1 = agree, 2 = refuse, 3 = ignore.
      const svc = service(s, 'Group',
        ['getSingleScreenNotifies', 'addKernelGroupListener', 'removeKernelGroupListener']);
      const count = p.count === undefined ? 50 : integer(p.count, 'count', 1, 200);
      // 15 s, not the dispatcher-wide 5 s: this call makes the server answer a query, and a 5 s
      // deadline reported TIMEOUT while a request was genuinely pending.
      const deadlineMs = p.timeout_ms === undefined ? 15000
        : integer(p.timeout_ms, 'timeout_ms', 1000, 120000);
      // `doubt` pins one bucket when the caller names one. Absent means "ask both".
      //
      // Converted by hand rather than through `bool(p, 'doubt')`: that helper requires an actual
      // boolean and throws otherwise, while this param also arrives as `1`/`0`/`"true"` from JSON
      // callers. What matters here is only "did the caller express a preference at all".
      const rawDoubt = p.doubt;
      const pinnedDoubt = (rawDoubt === undefined || rawDoubt === null || rawDoubt === '')
        ? null
        : (rawDoubt === true || rawDoubt === 1 || rawDoubt === '1' || rawDoubt === 'true');

      const query = async (doubt) => {
        // `doubt` arrives as the callback's first argument and has to be captured here: it is not in
        // scope where the rows are built, and referring to it there threw `doubt is not defined`
        // *after* the call had already succeeded -- a confusing failure for a working request.
        let echoed = doubt;
        const list = await groupEvent(svc, 'getSingleScreenNotifies', [doubt, '', count],
          'onGroupSingleScreenNotifies', (flag, seq, notifies) => {
            echoed = Boolean(flag);
            return Array.isArray(notifies) ? notifies : undefined;
          }, deadlineMs);
        return { doubt: echoed, list };
      };

      const buckets = [];
      if (pinnedDoubt === null) {
        buckets.push(await query(false));
        // A second query only when the first did not already answer. Costs one extra round trip in
        // the ordinary case (the listener fires with an empty list promptly), and that is cheaper
        // than reporting "nothing pending" while something is pending.
        buckets.push(await query(true));
      } else {
        buckets.push(await query(pinnedDoubt));
      }

      // Merge by `seq`. A notification cannot legitimately appear in both buckets, but if the client
      // ever reports one twice the operator should see it once -- acting on a duplicate `seq` is what
      // would make a second approval fail.
      const seen = new Set();
      const rows = [];
      for (const bucket of buckets) {
        for (const row of bucket.list) {
          if (!object(row)) continue;
          const seq = text(row.seq === undefined ? '' : String(row.seq), 'seq', false);
          if (seq && seen.has(seq)) continue;
          if (seq) seen.add(seq);
          const group = object(row.group) ? row.group : {};
          const applicant = object(row.user1) ? row.user1 : {};
          const inviter = object(row.user2) ? row.user2 : {};
          rows.push({
            // `flag` is what OneBot hands back when approving, and it is this `seq`.
            flag: seq,
            seq,
            type: Number(row.type || 0),
            status: Number(row.status || 0),
            group_id: Number(group.groupCode || group.groupCodeStr || 0),
            group_name: typeof group.groupName === 'string' ? group.groupName : '',
            user_id_uid: typeof applicant.uid === 'string' ? applicant.uid : '',
            nickname: typeof applicant.nickName === 'string' ? applicant.nickName : '',
            inviter_uid: typeof inviter.uid === 'string' ? inviter.uid : '',
            inviter_nickname: typeof inviter.nickName === 'string' ? inviter.nickName : '',
            comment: typeof row.postscript === 'string' ? row.postscript : '',
            action_time: row.actionTime === undefined ? '' : String(row.actionTime),
            // Which bucket this row came from. `operateSysNotify(doubt, ...)` takes it as its first
            // argument, so approving a row from the wrong bucket asks the client to look in a list the
            // notification is not in. It travels with the row for exactly that reason.
            doubt: Boolean(bucket.doubt),
          });
        }
      }
      // 申请人的 uid 在这里一次性换成 QQ 号。
      //
      // OneBot 的 `user_id` 与 Milky 的 `FriendRequest.initiator_id` 都是号码，而通知里只有 uid；
      // 名称卡片（`nickname`）也不保证能反查。解析失败的行保持 0，不猜。
      const wantedUids = [];
      for (const row of rows) {
        if (row.user_id_uid) wantedUids.push(row.user_id_uid);
        if (row.inviter_uid) wantedUids.push(row.inviter_uid);
      }
      const uidToUin = await uinsOfUids(s, wantedUids);
      for (const row of rows) {
        row.user_id = Number(uidToUin.get(row.user_id_uid) || 0);
        row.inviter_id = Number(uidToUin.get(row.inviter_uid) || 0);
      }
      return {
        // Kept for callers that read it: "at least one row needed the doubt bucket".
        doubt: rows.some(row => row.doubt),
        count: rows.length,
        notifies: rows,
      };
    }
    if (op === 'group.request.operate') {
      // Agree to, refuse or ignore one pending group request.
      //
      // `operateSysNotify(doubt, { operateType, targetMsg: { seq, type, groupCode, postscript } })`
      // -- the second argument is spread by the client, which is why every earlier probe answered
      // "Cannot convert undefined or null to object": it was handed a string or a number.
      const seq = text(p.seq === undefined ? '' : String(p.seq));
      if (!seq) invalid('seq is required; read it from group.notices');
      const type = integer(p.type === undefined ? 0 : p.type, 'type', 0, 0xffff);
      const groupCode = text(p.group_code === undefined ? '' : String(p.group_code));
      // `postscript` is the reason text, and it is optional -- but an EMPTY one makes the client
      // reject the operation, so the default is a single space.
      //
      // Measured: approving without a reason threw `postscript must be a non-empty string without
      // NUL` and the request stayed pending. The earlier code defaulted to `''` and then required
      // non-empty, so every approval without a reason failed before reaching the client.
      //
      // Same rule the reference implementation uses (`apis/group.ts:551`): `postscript: reason ?? ' '`, with the comment
      // "仅传空值可能导致处理失败，故默认给个空格".
      //
      // `allowEmpty = true`, and that is the whole point: the first attempt at this fix substituted
      // the space but still asked `text()` for a non-empty value -- and `' '.trim()` is empty, so it
      // threw exactly the same error. What `text()` still guards here is the type and the NUL byte.
      const rawPostscript = (p.postscript === undefined || p.postscript === null)
        ? '' : String(p.postscript);
      const postscript = text(rawPostscript.trim() ? rawPostscript : ' ', 'postscript', true);
      const action = text(p.action === undefined ? 'agree' : String(p.action));
      // NTGroupRequestOperateTypes: 1 agree, 2 refuse, 3 ignore.
      const operateType = { agree: 1, refuse: 2, ignore: 3 }[action];
      if (operateType === undefined) invalid('action must be agree / refuse / ignore');
      const svc = service(s, 'Group', ['operateSysNotify']);
      const response = await svc.operateSysNotify(Boolean(p.doubt), {
        operateType,
        targetMsg: { seq, type, groupCode, postscript },
      });
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during the request operation');
      // The method is declared `Promise<void>`; whether a build adds a result code is not known, so
      // the answer is reported when there is one and not invented when there is not.
      const result = resultCode(response, 'result');
      if (result && Number(result.code ?? result.result ?? 0) !== 0) {
        fail('SERVICE_ERROR', String(result.errMsg || 'The request operation was refused'), {
          serviceCode: Number(result.code ?? result.result),
        });
      }
      return { seq, action, operate_type: operateType, result: result ?? null };
    }
    if (op === 'group.file.download') {
      // Returns a download URL for one group file.
      //
      // Obtained over OIDB 0x6d6_2 rather than through a kernel service -- see the header of
      // headless_groupfile.cjs. The URL is a plain HTTPS endpoint needing no cookies, so the caller
      // does the transfer; doing it here would put file I/O inside the injected context for no gain.
      const groupId = id(p.group_id, 'group_id');
      const fileId = text(p.file_id);
      if (!fileId) invalid('file_id is required');
      // The module is loaded lazily so a client without the OIDB path still gets everything else.
      //
      // Which loader to use depends on where this file is running: loaded as a module it has its own
      // require, but the injected copy is eval'd and has no require in scope. `options.loadModule`
      // is the hook the caller can supply; when absent, this file's own require works (as it does
      // for headless_oidb.cjs above).
      let groupfile;
      try {
        groupfile = typeof options.loadModule === 'function'
          ? options.loadModule('headless_groupfile.cjs')
          : require('./headless_groupfile.cjs');
      } catch (error) {
        fail('UNSUPPORTED', `group file download module unavailable: ${String(error && error.message || error).slice(0, 160)}`);
      }
      let result;
      try {
        result = await groupfile.getGroupFileDownloadUrl(
          () => s.getMsgService(), groupId, fileId, {
            thumbnail: p.thumbnail === true || p.thumbnail === 'true',
            urlType: p.url_type === undefined ? undefined : Number(p.url_type),
            preview: p.preview === true || p.preview === 'true',
            src: p.src === undefined ? undefined : Number(p.src),
            // The name the download is saved under. Passed by the caller so the file keeps the name the message
            // showed, rather than whatever the server picked at upload time.
            fileName: typeof p.file_name === 'string' ? p.file_name : undefined,
            timeoutMs: p.timeout_ms === undefined ? 10000 : Number(p.timeout_ms),
            // The hook setup needs fs/os/process.dlopen. This file's own require is used when it is
            // loaded as a module; the injected copy supplies one through loadModule's module object.
            require: (typeof require === 'function') ? require
              : (typeof options.loadModule === 'function' ? options.loadModule.require : undefined),
          });
      } catch (error) {
        // Report the specific stage that failed, because they mean different things.
        //
        // NO_BUFFER means the hook is not installed, so the client only offers the lossy string form of
        // the reply and binary fields cannot be read. That is a setup problem with a known fix, not a
        // rejected request. NO_BODY with the hook active would mean the envelope came back without a
        // download result, which would be a server-side answer worth investigating separately.
        const code = error && error.code;
        const message = String((error && error.message) || error);
        if (code === 'NO_BUFFER') {
          fail('UNSUPPORTED',
            'Group file download needs the rspbuffer path: ' + message.slice(0, 260)
            + '. Install tooling/native hook (napi2native) to enable it.');
        }
        if (code === 'NO_BODY') {
          fail('UPSTREAM', 'Group file download reply had no DownloadFileRsp body: ' + message.slice(0, 200));
        }
        if (code === 'TRANSPORT' || code === 'UPSTREAM') {
          fail('UPSTREAM', message.slice(0, 300));
        }
        throw error;
      }
      if (!result.url) badResult('Group file download returned no URL');
      return {
        group_id: Number(groupId),
        file_id: fileId,
        url: result.url,
        file_name: result.file_name,
        md5: result.md5,
        sha1: result.sha1,
        host: result.host,
      };
    }
    if (op === 'group.file.search') {
      const groupId = id(p.group_id, 'group_id');
      const keyword = text(p.keyword ?? p.word);
      if (!keyword) invalid('keyword is required');
      const rm = service(s, 'RichMedia', REQUIREMENTS[op].slice(1));
      const msg = service(s, 'Msg', ['addKernelMsgListener', 'removeKernelMsgListener']);
      // Search reports through the same file-list event, so it reuses the same wait.
      let response;
      try {
        response = await withTimeout(richMediaEvent(rm, msg, 'searchGroupFile',
          [groupId, { keyword, startIndex: 0, fileCount: p.file_count === undefined ? 50 : Number(p.file_count) }],
          'onGroupFileInfoUpdate',
          (payload) => (object(payload) && payload.isEnd === true ? payload : undefined)),
        5000, 'group.file.search timed out');
      } catch (error) {
        const listing = await listGroupFiles(groupId);
        const needle = keyword.toLocaleLowerCase();
        const files = listing.files.filter(item => item.file_name.toLocaleLowerCase().includes(needle));
        return { group_id: Number(groupId), keyword, files, all_file_count: files.length, fallback: true };
      }
      const code = Number(response.retCode);
      if (code !== 0) fail('UPSTREAM', `Group file search failed: retCode=${code} ${response.retMsg || ''}`.trim());
      const items = Array.isArray(response.item) ? response.item : [];
      return {
        group_id: Number(groupId),
        keyword,
        files: items.map(item => normalizeFileEntry(item, groupId)).filter(Boolean),
        all_file_count: response.allFileCount === undefined ? items.length : Number(response.allFileCount),
      };
    }
    if (op === 'message.history') {
      // Recent messages for a conversation, newest first as the kernel returns them.
      //
      // The raw records are passed through with only the fields that callers consistently need
      // hoisted to the top. Trimming to a schema would lose elements, msgMeta and the id triple
      // (msgId/msgSeq/msgRandom), and that triple is exactly what essence set/remove requires.
      const groupId = p.group_id === undefined ? undefined : id(p.group_id, 'group_id');
      const userId = p.user_id === undefined ? undefined : id(p.user_id, 'user_id');
      if (groupId === undefined && userId === undefined) invalid('group_id or user_id is required');
      let peer;
      if (groupId !== undefined) {
        peer = { chatType: 2, peerUid: String(groupId), guildId: '' };
      } else {
        const peerUid = await resolveUid(userId);
        if (typeof peerUid !== 'string' || !/^u_[A-Za-z0-9_-]+$/.test(peerUid)) {
          fail('UNSUPPORTED', 'No verified private-peer UID mapping for this conversation');
        }
        peer = { chatType: 1, peerUid, guildId: '' };
      }
      const count = p.count === undefined ? 20 : Number(p.count);
      if (!Number.isFinite(count) || count <= 0 || count > 200) invalid('count must be 1..200');
      const svc = service(s, 'Msg', REQUIREMENTS[op].slice(1));
      const response = await svc.getLatestDbMsgs(peer, count);
      if (!object(response)) badResult('Message history response is not an object');
      const list = Array.isArray(response.msgList) ? response.msgList : [];
      const messages = list.map(raw => {
        if (!object(raw)) return null;
        return {
          message_id: String(raw.msgId ?? ''),
          msg_seq: String(raw.msgSeq ?? ''),
          msg_random: String(raw.msgRandom ?? ''),
          time: numberOrUndefined(raw.msgTime),
          sender_uin: numberOrUndefined(raw.senderUin),
          sender_uid: String(raw.senderUid ?? ''),
          sender_name: String(raw.sendNickName || raw.sendMemberName || raw.sendRemarkName || ''),
          chat_type: numberOrUndefined(raw.chatType),
          peer_uid: String(raw.peerUid ?? ''),
          elements: Array.isArray(raw.elements) ? raw.elements : [],
          raw,
        };
      }).filter(Boolean);
      return { messages, count: messages.length };
    }
    if (op === 'group.essence.set' || op === 'group.essence.remove') {
      // Set or unset an essence message.
      //
      // Both take one params object, measured: {groupCode, msgId, msgSeq, msgRandom} returns
      // errCode 0 "success". msgSeq and msgRandom come from the message record; supplying only a
      // msgId is not enough, because the server identifies the message by all three.
      const groupId = id(p.group_id, 'group_id');
      const msgId = text(p.message_id ?? p.msg_id);
      if (!msgId) invalid('message_id is required');
      let msgSeq = p.msg_seq === undefined ? '' : String(p.msg_seq);
      let msgRandom = p.msg_random === undefined ? '' : String(p.msg_random);

      // Missing sequence/random are looked up, the way the reference implementation does it.
      //
      // `addGroupEssence` / `removeGroupEssence` take `{groupCode, msgSeq, msgRandom}` -- there is
      // no msgId in the kernel call at all. the reference implementation's OneBot action accepts only `message_id` and
      // resolves the pair first (`apis/group.ts:396-409`) via
      // `getMsgsIncludeSelf({chatType:2, guildId:'', peerUid: groupCode}, msgId, 1, false)`.
      //
      // This matters for a message this process sent: it is not in the message store unless the
      // network profile reports self messages, so a cache-only lookup cannot supply these and the
      // action used to refuse. The kernel call below returns it regardless of who sent it.
      if (!msgSeq || !msgRandom) {
        const msgService = service(s, 'Msg', ['getMsgsIncludeSelf']);
        const peer = { chatType: 2, guildId: '', peerUid: String(groupId) };
        const response = resultCode(await msgService.getMsgsIncludeSelf(peer, msgId, 1, false));
        if (session() !== s) fail('NOT_READY', 'QQNT session changed while reading the message');
        const list = response && Array.isArray(response.msgList) ? response.msgList : [];
        const record = list[0];
        if (!object(record)) {
          fail('NOT_FOUND',
            'The message is not readable from the client, so its sequence and random id are '
            + 'unknown; the server identifies an essence message by those, not by message id');
        }
        if (!msgSeq) msgSeq = String(record.msgSeq === undefined ? '' : record.msgSeq);
        if (!msgRandom) msgRandom = String(record.msgRandom === undefined ? '' : record.msgRandom);
      }
      if (!msgSeq || !msgRandom) {
        invalid('msg_seq and msg_random are required: the server identifies an essence message by all three ids');
      }
      const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
      const method = op === 'group.essence.set' ? 'addGroupEssence' : 'removeGroupEssence';
      const response = await svc[method]({
        groupCode: groupId, msgId, msgSeq, msgRandom,
      });
      if (!object(response)) badResult('Essence response is not an object');
      const code = Number(response.errCode);
      if (code !== 0) {
        fail('UPSTREAM', `Essence operation failed: errCode=${code} ${response.errMsg || ''}`.trim());
      }
      return { group_id: Number(groupId), message_id: msgId, ok: true };
    }
    if (op === 'group.essence.list' || op === 'group.essence.latest') {
      // Reads the essence list. Not available on this account.
      //
      // Recorded rather than guessed: errCode 5 comes back identically for a 3-person group, a
      // 59-person group and a 126-person group, so it is a restriction on the account rather than
      // "this group has no essence messages". The two-argument form (which wants a pskey) never
      // settles. the reference implementation avoids all of this by reading qun.qq.com over HTTP with cookies, and this
      // session exposes no cookie getter, so that route is closed too.
      //
      // The call is still attempted and its answer reported: if a future client build lifts the
      // restriction this starts working without a code change, and until then the caller gets the
      // real reason instead of a generic "unsupported".
      const groupId = id(p.group_id, 'group_id');
      const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
      const method = op === 'group.essence.list' ? 'fetchGroupEssenceListV2' : 'getGroupLatestEssenceList';
      const response = await svc[method](groupId);
      if (!object(response)) badResult('Essence listing response is not an object');
      const code = Number(response.errCode);
      if (code === 5) {
        fail('UNSUPPORTED',
          'The client refuses essence listing for this account (errCode 5 on every group tested); '
          + 'set and remove work, listing does not. NapCat reads it over HTTP with cookies and this '
          + 'session exposes no cookie getter.');
      }
      if (code !== 0) {
        fail('UPSTREAM', `Essence listing failed: errCode=${code} ${response.errMsg || ''}`.trim());
      }
      const result = object(response.result) ? response.result : {};
      const items = Array.isArray(result.list) ? result.list
        : (Array.isArray(result.msgList) ? result.msgList : []);
      return {
        group_id: Number(groupId),
        items,
        is_end: result.isEnd === true,
        total_count: numberOrUndefined(result.totalCount),
      };
    }
    if (op.startsWith('qzone.')) {
      // Registered so the answer is specific rather than "unknown op".
      //
      // The transport is *known good*, and it was once believed not to be. The note here used to say the endpoint
      // answered `retcode 4001 not authorized` before checking credentials, which would have made Qzone unreachable
      // from this client. That reading came from a probe that omitted the `x-oidb` header: the gateway
      // `/http2rpc/gotrpc/v1/{service}/{method}` is addressed *by* that header, so without it there was no command to
      // authorize, and 4001 answered "which command is this?" rather than "are you allowed?".
      //
      // Measured since -- same session, same pskey, only that header differing:
      //
      //     no x-oidb                          -> retcode 4001
      //     x-oidb                             -> retcode 0
      //     FeedsReader/GetFriendFeeds  0x97e5/0 -> retcode 0, feed list
      //     FeedsReader/GetShuoshuoList 0x9a97/1 -> retcode 0, own posts
      //
      // What is missing is therefore not permission but the request builders: every route needs its own body shape,
      // plus a response normaliser. Until those exist this op says that, instead of claiming the client is refused.
      // See docs/qzone-findings.json; tools/probe_qzone_auth.py re-measures.
      fail('UNSUPPORTED',
        'Qzone is reachable from this client (pskey + g_tk + x-oidb all verified) '
        + 'but no request builders are implemented yet, so there is nothing to call. '
        + 'See docs/qzone-findings.json.');
    }
    if (op === 'group.shut_list') {
      const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
      return groupEvent(svc, 'getGroupShutUpMemberList', [groupId], 'onShutUpMemberListChanged', (code, list) => {
        if (String(code) !== groupId) return undefined;
        if (!Array.isArray(list)) badResult('Mute-list event is missing its member list');
        return list.map(m => {
          if (!object(m) || m.shutUpTime === undefined) badResult('Mute-list member is missing shutUpTime');
          const normalized = normalizeMember(m, groupId);
          return { ...normalized, shut_up_time: normalized.shut_up_timestamp };
        });
      });
    }
    if (['group.members', 'group.member', 'group.admins', 'group.member_count'].includes(op)) {
      const force = bool(p, 'no_cache');
      const userId = op === 'group.member' ? id(p.user_id, 'user_id') : undefined;
      const includeOwner = op === 'group.admins' ? bool(p, 'include_owner') : false;
      const list = await members(s, groupId, force, false, op === 'group.admins' || op === 'group.member_count');
      if (session() !== s) fail('NOT_READY', 'QQNT session changed during member lookup');
      if (op === 'group.admins') return list.filter(m => m.role === 'admin' || (includeOwner && m.role === 'owner'));
      if (op === 'group.member_count') return { group_id: Number(groupId), member_count: list.length };
      if (!userId) return list;
      let member = list.find(m => String(m.user_id) === userId);
      if (!member && !force) {
        // A miss may just mean the cache predates a join, so refetch once before declaring it absent.
        // Serving a stale "no such member" would be a wrong answer, which is worse than a slow one; the
        // refetch only happens on a miss, so the common path stays cached.
        const fresh = await members(s, groupId, true);
        if (session() !== s) fail('NOT_READY', 'QQNT session changed during member lookup');
        member = fresh.find(m => String(m.user_id) === userId);
      }
      if (!member) fail('NOT_FOUND', 'Group member not found', { group_id: groupId, user_id: userId });
      return member;
    }
    if (op === 'group.info') {
      bool(p, 'no_cache');
      const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
      return groupEvent(svc, 'getGroupDetailInfo', [groupId, 2], 'onGroupDetailInfoChange', detail => {
        if (!object(detail) || String(detail.groupCode) !== groupId) return undefined;
        return normalizeGroup(detail);
      });
    }
  if (op === 'group.special_title') {
    // Set one member's group title.
    //
    // OIDB 0x8FC_2 -- there is no kernel service method for this in the client, which is why it sat
    // in UNRESOLVED for so long. Layout, from the reference implementation (`proto/oidb/Oidb.0x8FC_2.ts` and
    // `transformer/action/SetSpecialTitle.ts`, which builds it against a live client):
    //
    //     1 groupUin
    //     3 body { 1 targetUid(string), 5 specialTitle(optional), 6 expiredTime(int32),
    //               7 uinName(optional), 8 targetName }
    //
    // Three separate things had to be right, and two of them were not:
    //
    //   * `isReserved` must be 0. the reference implementation calls `OidbBase.build(0x8FC, 2, body, false, false)`, where
    //     the fourth argument is `isUid` and it becomes `isReserved`. It is also OMITTED from the
    //     envelope rather than written as zero -- see the note in `headless_oidb.encodeOidb`.
    //   * The target is a **uid**, not a uin. Measured on a live session: a bogus uid is accepted
    //     and silently ignored, while a bogus group code is rejected -- so a "success" reply proves
    //     nothing about the target. It must be resolved, not passed through.
    //   * `postscript`-style emptiness does not apply here, but an empty title DOES clear the title,
    //     which is why the field is written whenever the caller supplied one (even empty).
    const groupId = id(p.group_id, 'group_id');
    const userId = id(p.user_id, 'user_id');
    const title = text(p.special_title === undefined ? '' : String(p.special_title),
      'special_title', true);
    // `-1` is the reference implementation's constant: no expiry. A caller may pass a duration in seconds instead, which
    // is how the OneBot action has always parameterised it.
    const duration = p.duration === undefined || p.duration === null || p.duration === ''
      ? -1 : integer(Number(p.duration), 'duration', -1, 31536000);

    const targetUid = await resolveUid(userId);
    if (session() !== s) fail('NOT_READY', 'QQNT session changed; the title was not issued');
    if (Date.now() >= deadline) fail('TIMEOUT', 'UID resolution exhausted the action deadline; the title was not issued');

    let oidb;
    try {
      oidb = typeof options.loadModule === 'function'
        ? options.loadModule('headless_oidb.cjs')
        : require('./headless_oidb.cjs');
    } catch (error) {
      fail('UNSUPPORTED', `OIDB module unavailable: ${String((error && error.message) || error).slice(0, 160)}`);
    }

    const inner = new oidb.ProtoWriter()
      .bytes(1, Buffer.from(targetUid, 'utf8'))
      .bytes(5, Buffer.from(title, 'utf8'))
      // `-1` goes in as-is: `ProtoWriter._varint` already sign-extends through
      // `BigInt.asUintN(64, v)`, which is exactly protobuf's int32-on-the-wire form.
      //
      // Do NOT pre-convert with `2 ** 64 + duration`: that arithmetic happens in float64, so
      // `2**64 - 1` becomes …552000 and then …551616 (2^64), which is not a valid uint64 and made
      // the whole packet unparsable -- the server answered nothing at all and the call timed out
      // after the full deadline.
      .varint(6, duration)
      .bytes(7, Buffer.from(title, 'utf8'))
      .toBuffer();
    const body = new oidb.ProtoWriter()
      .varint(1, groupId)
      .bytes(3, inner)
      .toBuffer();

    let sent;
    try {
      sent = await sendOidbThrough(s, 0x8FC, 2, body,
        p.timeout_ms === undefined ? 15000 : integer(p.timeout_ms, 'timeout_ms', 1000, 60000),
        0);
    } catch (error) {
      fail('UPSTREAM', String((error && error.message) || error).slice(0, 300), {
        command: 0x8FC, sub_command: 2, group_id: groupId,
      });
    }

    // Read the title back, so the caller is told what actually happened rather than what was asked.
    //
    // The read-back is forced through the kernel (`members(..., true)`). An earlier version of this
    // note claimed an empty title was silently ignored -- that conclusion came from reading the
    // member list through a cached path, which kept returning the old value. With a forced refresh
    // an empty title does take effect and the member ends up with no title text, matching what the
    // QQ client itself shows when the owner clears it.
    //
    // What the client does NOT offer is "revoke": the title is set to empty rather than removed, so
    // there is no distinct cancelled state to reproduce. Reporting the observed value keeps that
    // visible instead of asserting a semantic the server does not have.
    let titleAfter = null;
    try {
      const list = await members(s, groupId, true);
      const found = list.find(m => String(m.user_id) === String(userId));
      if (found) titleAfter = typeof found.title === 'string' ? found.title : '';
    } catch (error) {
      // Leave null: "not checked" must not be reported as "unchanged".
      titleAfter = null;
    }
    if (session() !== s) fail('NOT_READY', 'QQNT session changed during the title read-back');

    return {
      group_id: groupId,
      user_id: userId,
      user_id_uid: targetUid,
      special_title: title,
      duration,
      // The title as observed after the request; null when it could not be read.
      title_after: titleAfter,
      // true / false when known, null when the read-back failed.
      applied: titleAfter === null ? null : titleAfter === title,
      resolved: sent && sent.name ? String(sent.name) : '',
      error_code: sent && sent.errorCode !== undefined ? Number(sent.errorCode) : 0,
    };
  }
  if (op === 'poke.send') {
    // Poke someone in a group or a private chat.
    //
    // OIDB 0xED3_1. the reference implementation's `transformer/action/SendPoke.ts`:
    //
    //     1 uin (the target)   2 groupUin   5 friendUin   6 ext
    //
    // and it builds with `OidbBase.build(0xED3, 1, data)` -- **no** fourth argument, so `isUid`
    // defaults to true and `isReserved` is 1. That is the opposite of 0x8FC_2 above, which is why
    // the flag cannot be a constant in the envelope encoder.
    //
    // Verified on a live session: a self-poke in group 216***0946 produced a `notice.notify` with
    // `sub_type: poke`, so the request really reaches the client rather than being acknowledged and
    // dropped.
    const targetId = id(p.user_id, 'user_id');
    // `0` means "no group" here, not "group 0".
    //
    // OneBot's `friend_poke` fills `group_id` with 0 because its handler has a numeric default, and
    // Milky's `send_friend_nudge` reaches the same op through `send_poke`. Passing that 0 to `id()`
    // threw `group_id must be a positive safe integer` -- so a *friend* poke failed on a group check
    // it should never have reached. A group code is never 0, so treating it as absent loses nothing.
    const hasGroup = !(p.group_id === undefined || p.group_id === null || p.group_id === ''
      || p.group_id === 0 || p.group_id === '0');
    const groupRaw = hasGroup ? id(p.group_id, 'group_id') : 0;
    const isGroup = hasGroup;

    let oidb;
    try {
      oidb = typeof options.loadModule === 'function'
        ? options.loadModule('headless_oidb.cjs')
        : require('./headless_oidb.cjs');
    } catch (error) {
      fail('UNSUPPORTED', `OIDB module unavailable: ${String((error && error.message) || error).slice(0, 160)}`);
    }

    const writer = new oidb.ProtoWriter().varint(1, targetId);
    if (isGroup) writer.varint(2, groupRaw); else writer.varint(5, targetId);
    // The reference implementation's SendPoke sets `ext: 0` in the protobuf payload and builds
    // 0xED3_1 with isUid=true (field 12 = 1). QSICK used to omit `ext`;
    // QQ answers that with result=145 ("request packet parse failed").
    // Keep the old shape as the first variant for older clients, then try
    // the the reference implementation-compatible shape and the other reserve flag. Only a
    // transport/parse failure retries, so a successful poke is never sent
    // twice.
    const variants = [
      { ext: false, reserved: 1 },
      { ext: true, reserved: 1 },
      { ext: false, reserved: 0 },
      { ext: true, reserved: 0 },
    ];
    let sent = null;
    let lastError = null;
    for (const variant of variants) {
      const writer = new oidb.ProtoWriter().varint(1, targetId);
      if (isGroup) writer.varint(2, groupRaw); else writer.varint(5, targetId);
      if (variant.ext) writer.varint(6, 0);
      try {
        sent = await sendOidbThrough(s, 0xED3, 1, writer.toBuffer(),
          p.timeout_ms === undefined ? 15000 : integer(p.timeout_ms, 'timeout_ms', 1000, 60000),
          variant.reserved);
        break;
      } catch (error) {
        lastError = error;
        const message = String((error && error.message) || error);
        if (!/result=145|parse failed|解析失败/.test(message)) break;
      }
    }
    if (!sent) {
      fail('UPSTREAM', String((lastError && lastError.message) || lastError || 'poke failed').slice(0, 300), {
        command: 0xED3, sub_command: 1, user_id: targetId,
      });
    }
    return {
      user_id: targetId,
      group_id: isGroup ? Number(groupRaw) : 0,
      is_group: isGroup,
      resolved: sent && sent.name ? String(sent.name) : '',
      error_code: sent && sent.errorCode !== undefined ? Number(sent.errorCode) : 0,
    };
  }
    if (op === 'set_group_portrait') {
      const groupId = id(p.group_id, 'group_id');
      const filePath = text(p.file_path ?? p.file ?? p.path, 'file_path', false);
      const group = service(s, 'Group', ['setHeader']);
      const response = await group.setHeader(String(groupId), filePath);
      const code = object(response) && response.result !== undefined ? Number(response.result) : 0;
      if (code !== 0) {
        fail('SERVICE_ERROR', String((object(response) && response.errMsg)
          || `setHeader returned ${code}`), { serviceCode: code });
      }
      return { group_id: Number(groupId), file_path: filePath, ok: true, result: code };
    }
    if (op === '_upload_group_notice_image') {
      const groupId = id(p.group_id, 'group_id');
      const filePath = text(p.file_path ?? p.file, 'file_path', false);
      const tipoff = service(s, 'TipOff', ['getPskey']);
      const answer = await tipoff.getPskey(['qun.qq.com'], true);
      const map = object(answer) ? answer.domainPskeyMap : null;
      const pskey = map
        ? (typeof map.get === 'function' ? map.get('qun.qq.com') : map['qun.qq.com'])
        : '';
      if (!pskey) fail('UPSTREAM', 'qun.qq.com pskey is unavailable; re-login may be required');
      const group = service(s, 'Group', ['uploadGroupBulletinPic']);
      const response = await group.uploadGroupBulletinPic(String(groupId), String(pskey), filePath);
      if (!object(response)) badResult('uploadGroupBulletinPic returned no result');
      const code = Number(response.errCode ?? response.result ?? 0);
      if (code !== 0) {
        fail('SERVICE_ERROR', String(response.errMsg || `uploadGroupBulletinPic returned ${code}`));
      }
      const info = object(response.picInfo) ? response.picInfo : {};
      if (!info.id) badResult('uploadGroupBulletinPic returned no picture id');
      return {
        group_id: Number(groupId),
        pic_id: String(info.id),
        width: Number(info.width) || 0,
        height: Number(info.height) || 0,
      };
    }
    if (op === '_del_group_notice') {
      const groupId = id(p.group_id, 'group_id');
      const noticeId = text(p.notice_id, 'notice_id', false);
      const tipoff = service(s, 'TipOff', ['getPskey']);
      const answer = await tipoff.getPskey(['qun.qq.com'], true);
      const map = object(answer) ? answer.domainPskeyMap : null;
      const pskey = map
        ? (typeof map.get === 'function' ? map.get('qun.qq.com') : map['qun.qq.com'])
        : '';
      if (!pskey) fail('UPSTREAM', 'qun.qq.com pskey is unavailable; re-login may be required');
      const group = service(s, 'Group', ['deleteGroupBulletin']);
      const response = await group.deleteGroupBulletin(String(groupId), String(pskey), noticeId);
      if (object(response)) {
        const code = Number(response.result ?? response.errCode ?? 0);
        if (code !== 0) fail('SERVICE_ERROR', String(response.errMsg || response.errorMsg || `deleteGroupBulletin returned ${code}`));
      }
      return { group_id: Number(groupId), notice_id: noticeId, ok: true };
    }
    const svc = service(s, 'Group', REQUIREMENTS[op].slice(1));
    let response;
    if (op === 'group.mute') {
      const userId = id(p.user_id, 'user_id');
      const duration = integer(p.duration === undefined ? 1800 : p.duration, 'duration', 0, 2592000);
      const userUid = await resolveUid(userId);
      if (Date.now() >= deadline) fail('TIMEOUT', 'UID resolution exhausted action deadline; mute was not issued');
      if (session() !== s) fail('NOT_READY', 'QQNT session changed; mute was not issued');
      response = await svc.setMemberShutUp(groupId, [{ uid: userUid, timeStamp: duration }]);
    } else if (op === 'group.whole_ban') {
      response = await svc.setGroupShutUp(groupId, bool(p, 'enable', true));
    } else if (op === 'group.name') {
      response = await svc.modifyGroupName(groupId, text(p.group_name, 'group_name', false), false);
    } else if (op === 'group.remark') {
      response = await svc.modifyGroupRemark(groupId, text(p.remark === undefined ? '' : p.remark, 'remark'));
    } else if (op === 'group.leave') {
      if (bool(p, 'is_dismiss')) fail('UNSUPPORTED', 'destroyGroup is void; dismiss completion cannot be verified');
      // Never delete local messages as a side effect of the OneBot leave action.
      response = await svc.quitGroupV2({ groupCode: groupId, needDeleteLocalMsg: false });
    }
    resultCode(response);
    return {};
  }
  // Field spellings that mean the same thing, per operation.
  //
  // This mirrors the OneBot-side table in qsick/onebot/compat.py. It has to exist here as well because
  // this op endpoint is callable directly, without going through the OneBot action layer. Both tables
  // canonicalise onto the names the code below actually reads, so whichever path a request takes it
  // arrives with the same keys.
  //
  // Canonical name always wins when both are present -- the reference implementation's spelling takes precedence, matching
  // the OneBot side, and the losing spelling is removed rather than left behind for some later reader
  // to pick up by accident.
  const FIELD_ALIASES = Object.freeze({
    'group.file.move': {
      folder_id: ['current_parent_directory', 'parent_directory', 'from_folder'],
      target_folder_id: ['target_parent_directory', 'target_directory', 'to_folder'],
    },
    'group.file.move.oidb': {
      folder_id: ['current_parent_directory', 'parent_directory', 'from_folder'],
      target_folder_id: ['target_parent_directory', 'target_directory', 'to_folder'],
    },
    // The kernel rename reads parent_folder_id, the OIDB one reads folder_id. Both are filled so
    // either implementation works, which is why these two entries mirror each other rather than
    // sharing one alias list.
    'group.file.rename': {
      parent_folder_id: ['current_parent_directory', 'parent_directory', 'folder', 'folder_id'],
      folder_id: ['current_parent_directory', 'parent_directory', 'folder', 'folder_id'],
      file_name: ['new_name', 'name', 'new_file_name'],
    },
    'group.file.rename.oidb': {
      parent_folder_id: ['current_parent_directory', 'parent_directory', 'folder', 'folder_id'],
      folder_id: ['current_parent_directory', 'parent_directory', 'folder', 'folder_id'],
      file_name: ['new_name', 'name', 'new_file_name'],
    },
    'group.file.delete': {
      bus_id: ['busid', 'busId'],
    },
    'group.file.delete.oidb': {
      bus_id: ['busid', 'busId'],
    },
    'group.file.delete.kernel': {
      bus_id: ['busid', 'busId'],
    },
    'group.folder.create': {
      folder_name: ['name'],
    },
    'group.file.list': {
      folder_id: ['folder', 'parent_folder_id'],
      file_count: ['count', 'limit'],
    },
    'group.files.root': {
      file_count: ['count', 'limit'],
    },
    'group.files.folder': {
      folder_id: ['folder'],
      file_count: ['count', 'limit'],
    },
  });

  // Applies the alias table for one operation. Absent and null both count as "not supplied": clients
  // commonly serialise every schema field, and a null must not overwrite a real value sent under
  // another spelling.
  function normaliseParams(canonical, params) {
    const table = own(FIELD_ALIASES, canonical) ? FIELD_ALIASES[canonical] : null;
    if (!table) return params;
    const out = Object.assign({}, params);
    for (const key of Object.keys(table)) {
      const alternatives = table[key];
      const has = name => out[name] !== undefined && out[name] !== null;
      if (has(key)) {
        for (const alt of alternatives) if (alt !== key) delete out[alt];
        continue;
      }
      let winner = null;
      for (const alt of alternatives) {
        if (has(alt)) { winner = alt; break; }
      }
      if (winner === null) continue;
      out[key] = out[winner];
      for (const alt of alternatives) if (alt !== key) delete out[alt];
    }
    return out;
  }

  // OneBot send names.
  //
  // Not a rename: OneBot describes a target as `group_id` / `user_id` and the content as `message`, which may be
  // a plain string or an array of segments, while `message.send` takes `chat` and `elements`. Converting here --
  // before anything else looks at `op` -- keeps every caller (OneBot layer, tools, WebUI) on one path.
  const ONEBOT_SEND = Object.freeze({
    send_group_msg: 'group', send_group_message: 'group',
    send_private_msg: 'private', send_private_message: 'private'
  });

  function oneBotChat(op, params) {
    const kind = ONEBOT_SEND[op] || (String(params.message_type || '') === 'group' ? 'group' : 'private');
    const raw = kind === 'group'
      ? (params.group_id !== undefined ? params.group_id : params.group_code)
      : (params.user_id !== undefined ? params.user_id : params.qq);
    return { kind, id: raw };
  }

  function oneBotElements(message) {
    if (typeof message === 'string') return [{ type: 'text', data: { text: message } }];
    if (!Array.isArray(message)) return null;
    // Segments already have the `{type, data}` shape the codec wants, so they pass through. Only the `at` target
    // spelling differs between clients, and the codec accepts both `qq` and `uid`.
    return message.map((segment) => {
      if (typeof segment === 'string') return { type: 'text', data: { text: segment } };
      if (!object(segment)) return segment;
      const type = String(segment.type || '');
      const data = object(segment.data) ? segment.data : {};
      if (type === 'at' && data.qq !== undefined && data.uid === undefined) {
        return { type: 'at', data: { ...data, uid: String(data.qq) } };
      }
      return { type, data };
    });
  }

  function normalizeOneBotSend(op, params) {
    const isSendMsg = op === 'send_msg';
    if (!ONEBOT_SEND[op] && !isSendMsg) return null;
    const chat = oneBotChat(op, params);
    if (chat.id === undefined || chat.id === null || String(chat.id) === '') {
      invalid(`${op} requires ${chat.kind === 'group' ? 'group_id' : 'user_id'}`);
    }
    const elements = oneBotElements(params.message);
    if (!elements || !elements.length) invalid(`${op} requires a message`);
    const out = { chat: { type: chat.kind, id: String(chat.id) }, elements };
    // Auto-escape means "treat the text as plain text", which is already how a string message is encoded.
    return out;
  }

  async function execute(op, params = {}) {
    if (typeof op !== 'string' || !op) invalid('op must be a non-empty string');
    if (!object(params) || (Object.getPrototypeOf(params) !== Object.prototype && Object.getPrototypeOf(params) !== null)) invalid('params must be a plain object');
    const oneBotSend = normalizeOneBotSend(op, params);
    if (oneBotSend) { op = 'message.send'; params = oneBotSend; }
    const canonical = own(ALIASES, op) ? ALIASES[op] : op;
    // Fold client-specific field spellings before dispatch.
    //
    // The OneBot layer does this too, but only for requests that came through it. This op endpoint is
    // also called directly -- by tools and by the WebUI -- and an alias like rename_group_file resolves
    // to the OIDB op, which reads `file_name` where the alias's own caller sends `new_name`. Without
    // folding here the alias lookup succeeds and the op then reports a missing field, which reads like a
    // bug in the op rather than a naming difference.
    params = normaliseParams(canonical, params);
    const deadline = Date.now() + timeoutMs;
    try {
      // Event operations own their deadline/cleanup; do not race their cleanup.
      return canonical === 'group.list' || canonical === 'group.info' || canonical === 'group.shut_list' || canonical === 'message.send'
        ? await executeInner(canonical, params)
        : await bounded(() => executeInner(canonical, params, deadline), canonical,
            own(OP_DEADLINE_MS, canonical) ? OP_DEADLINE_MS[canonical] : undefined);
    } catch (e) {
      if (e instanceof ActionError) throw e;
      throw new ActionError('SERVICE_ERROR', e instanceof Error ? e.message : String(e), { op: canonical });
    }
  }
  function capabilities() {
    const operations = {};
    let s;
    try { s = session(); } catch { /* not logged in */ }
    for (const [op, req] of Object.entries(REQUIREMENTS)) {
      try { if (!s) throw new Error('QQNT session unavailable'); service(s, req[0], req.slice(1)); operations[op] = { supported: true }; }
      catch (e) { operations[op] = { supported: false, reason: e.message }; }
    }
    operations['login.info'] = { supported: true, condition: 'requires current login identity' };
    try { service(s || {}, 'Buddy', ['getBuddyListFromCache']); service(s || {}, 'Profile', ['getCoreAndBaseInfo']); operations['friend.list'] = { supported: true, condition: 'initialized buddy/profile cache only' }; }
    catch (e) { operations['friend.list'] = { supported: false, reason: e.message }; }
    operations['friend.categories'] = { ...operations['friend.list'] };
    for (const op of ['friend.statuses', 'friend.relations']) {
      try {
        service(s || {}, 'Buddy', ['getBuddyListFromCache', 'hasBuddyList']);
        service(s || {}, 'Profile', ['getCoreAndBaseInfo']);
        operations[op] = { supported: true };
      } catch (e) { operations[op] = { supported: false, reason: e.message }; }
      operations[op].condition = 'complete initialized cache only; every buddy profile and requested fact required; no forced refresh';
    }
    operations['group.admins'].condition = 'complete member result only; role=admin, owner excluded unless include_owner=true';
    operations['group.member_count'].condition = 'count unique members in complete result, not max capacity or cached group metadata';
    operations['group.share_link'].condition = 'query only; zero-status ACK and nonempty native URL required';
    operations['group.share_ark'].condition = 'query only; zero-status ACK and native JSON-object arkJson required; does not send';
    operations['user.status'].condition = 'requires cached UID mapping and non-null profile status; no forced refresh';
    operations['message.send'] = { supported: typeof options.sendMessage === 'function', condition: 'requires injected send handler' };
    for (const [op, reason] of Object.entries(UNRESOLVED)) operations[op] = { supported: false, reason };
    operations['group.card'].condition = 'one writer call; success requires requested state in a forced complete member readback';
    operations['group.admin'].condition = 'one writer call; success requires requested role in a forced complete member readback';
    operations['group.mute'].condition = 'requires verified cached UID mapping';
    operations['group.leave'].condition = 'leave only; is_dismiss=true is unsupported';
    operations['message.recall'].condition = 'requires cached native message reference';
    return { operations, aliases: { ...ALIASES }, timeout_ms: timeoutMs };
  }
  return { execute, capabilities, resolveUid };
}

module.exports = { createActionDispatcher, ActionError };
