# Pure-protocol QQNT login (signature mode)

This package implements the QQNT **PC** SSO/WTLogin protocol in original
Python.  It talks to QQ's network endpoint directly and uses a QSICK-sign
server only to obtain `sec_sign`/`sec_token`/`sec_extra` values for SSO
packets.  It never injects into, reads, or launches a QQ process and does not
embed Lagrange binaries.  Lagrange.Core and acidify were used as structural
references for field numbers and flow only.

## Status

- QR request (`wtlogin.trans_emp` sub-command `0x31`) is live-verified against
the deployed QSICK-sign server (QR URL and PNG returned); registration,
keepalive, reconnect and session paths are covered by local synthetic-server
tests.  The `wtlogin.login` TLV builder follows Lagrange.Core `BuildOicq09`;
the SSO-version field in TLV `0x100` is an int32 (a one-byte value made QQ
reject the login exchange with error `0x9`), and a regression test pins that
layout.
- Signer requests for all three flavours are covered by a local fake signer.
- The message layer (MsgPush receive and `MessageSvc.PbSendMsg` send for
  text/@/reply), group/friend directory reads and the generic `oidb.call`
  bridge, plus Qzone/channel web credentials and server-backed group/private
  history, have been live-verified with a real account (events, replies and
  message-cache persistence included).
- No real-account smoke test is run automatically by the test suite.

## Layers

| File | Responsibility |
| --- | --- |
| `signer.py` | `SignerClient`: Lagrange v1, Lagrange v2 `sec-sign`, OneBot root (v2 preferred, v1 fallback); qskey via Bearer + body; Linux/Windows; optional proxy |
| `crypto.py` | QQ TEA (classic chained 16-round TEA), secp192k1 ECDH and MD5 shared-key derivation |
| `proto.py` | Big-endian byte reader/writer and a minimal protobuf codec |
| `oidb.py` | OIDB envelope, command routing styles and protobuf field helpers |
| `directory.py` | OIDB group/friend/member/stranger queries with short-lived caches and OneBot response normalization |
| `files.py` | Group/private file upload: group `0x6D6_0` / Highway 71 / `0x6D9_4`; private `0xE37_1700` / Highway 95 (the message is sent by `messaging.py` through `trans0x211`) |
| `qzone.py` | OIDB `0x102a` pskey/client-key fetch, `g_tk` derivation and short-lived credential cache |
| `history.py` | `SsoGetGroupMsg`/`SsoGetC2cMsg`/`SsoGetRoamMsg` history windows with NT-sequence anchors and rate-limited backfill |
| `forward.py` | LongMsg `SsoRecvLongMsg` merged-forward retrieval and node normalization |
| `capabilities.py` | `service.methods` survey exposing the synthetic `Signature` service; never impersonates QQNT native services |
| `sso.py` | TCP framing, SSO protocol 12 (`D2Auth`) and 13 (`Simple`), reserved protobuf, InfoSync/Register/heartbeat payloads |
| `wtlogin.py` | WTLogin request/response packets, secp192k1 ECDH head, code2d envelopes, QR TLVs, login TLVs and credential extraction |
| `transport.py` | Async TCP transport, frame/read loop, sequence matching, push queue, signing/SSO service client |
| `session.py` | Versioned (v1) JSON session store; atomic replace and `0600` mode on POSIX |
| `engine.py` | Non-blocking `QrLoginEngine`: QR/auto-login state machine, online keepalive, kick handling, reconnect, callbacks and `snapshot()` |
| `messaging.py` | `MessageLayer`: MsgPush decoding to canonical QSICK message events, `MessageSvc.PbSendMsg` for text/@/reply, message/UIN->UID caches and online-device snapshots |

## Protocol flow

1. TCP connect to `msfwifi.3g.qq.com:8080`.  Frames are
   `[u32 total_length][SSO packet]`, big-endian, length includes itself.
2. SSO protocol 12 packets are TEA-encrypted (empty key before login, D2 key
   afterwards) and carry A2/command/guid plus a reserved protobuf with trace,
   UID and optional `SsoSecureInfo`.  The signer is called with the exact
   service payload and SSO sequence.
3. `wtlogin.trans_emp` wraps a code2d request.  The request header is the
   Lagrange layout: `2 | u16 len | u16 8001 | cmd | u16 seq | u32 uin |
   u8 3 | u8 0x87 | i32 0 | u8 2 | u16 0 | u16 appVersion | i32 0 |
   0x01 0x01 + random key + u16 0x102 + compressed secp192k1 pubkey | TEA |
   0x03`.  A single wrong width or an extra TGT length field makes QQ silently
   stop replying; `tests/test_signature_protocol_crypto.py` pins both layouts.
4. QR codes are requested with sub-command `0x31` and polled with `0x12`.
   States: 0 confirmed, 17 expired, 48 waiting-for-scan, 53
   waiting-for-confirm, 54 cancelled, 144 invalid.
5. After confirmation, `wtlogin.login` (inner command `0x09`) exchanges the
   temporary A1/TGTGT key for A2, D2, D2-key, UID and nickname (TLV `0x543`,
   `0x11A`).
6. Online registration tries `RegisterProxy.SsoInfoSync` first and falls back
   to `StatusService.Register`; both require the "register success" message.
   `Heartbeat.Alive` (protocol 13) and `StatusService.SsoHeartBeat` keep the
   session alive.
7. A kick push (`StatusService.KickNT`) ends the session with a retained
   reason.  A network drop is retried with the persisted session; rejection
   clears the session and (once) falls back to QR.
8. A stored A1 can repair dead A2/D2 tickets with the PC NTLogin path:
   `trpc.login.ecdh.EcdhService.SsoKeyExchange` (secp256r1 ECDH + AES-256-GCM)
   followed by `SsoNTLoginEasyLogin` carrying an encrypted NTLogin head and the
   A1.  The refreshed A1/A2/D2/D2-key is persisted before registration is
   retried.  This is attempted before registering an A1-only session, after a
   ticket-expiry registration rejection, during reconnects, and after a
   heartbeat rejection.  Signer and transient failures keep the old session.

## Engine integration

```python
from qsick.signature.protocol import QrLoginEngine

engine = QrLoginEngine(config, session_path, on_state=..., on_event=...)
engine.start()                # synchronous, non-blocking; needs a running asyncio loop
snapshot = engine.snapshot()  # or engine.status
engine.stop()                 # sync cancel; await engine.wait_done() for cleanup
```

`snapshot()` is JSON-friendly and contains: `running`, `phase`, `stage`,
`logged_in`, `online`, `uin`, `uid`, `nickname`, `error`, `error_code`, `qr_url`,
`qr_data`, `qr_token`, `qr_string`, `qr_image_png_b64`, `qr_created_at`,
`qr_expires_at`, `qr_ttl`, `auto_login`, `platform`, `protocol`,
`qq_version`, `started_at`, `updated_at`, `starts`.

Phases: `starting`, `auto_login`, `qr_ready`, `scanned`, `confirmed`,
`cancelled`, `expired`, `online`, `offline`, `error` (plus `idle` before the
first start and after a successful stop).  `on_state(snapshot)` is called on
every observable change; `on_event(event)` receives OneBot/QSICK-style
dictionaries for phase changes (`meta_event` lifecycle/`signature_login`) and
for raw non-login server pushes (`signature_push`).  QR URL, token and PNG are
also available as `engine.qr_url`, `engine.qr_data`, `engine.qr_token` and
`engine.qr_png`.

After a verified login, a network-level loss does not fail the engine.  It keeps
`running`/`logged_in` true, clears `online`, enters `phase="offline"` with
`stage="reconnecting"`, and retries with the saved session until the network
returns.  The first `reconnect_attempts` retries use growing `reconnect_delay`;
after that the engine retries every `offline_retry_interval` seconds.  Only a
kicked account or a server-rejected session clears the login state; an initial
connection failure before the first successful login still reports an error.

`stop()` increments the engine generation, cancels the run task, marks the
engine offline with `error_code="stopped"`, and the run-task `finally` closes
the socket and signing client.  `start()` waits for a previous cancelled run
before connecting, so start/stop cycles are safe.

### Configuration

`EngineConfig` accepts QSICK's `SignatureConfig` (duck typed), a mapping, or
itself.  Important fields: `platform` (`linux`/`windows`), `protocol`
(`lagrange_v1`/`lagrange_v2`/`onebot`), `qskey`, `server_url`, `auto_login`,
`qq_version`, `qua`, `proxy`, and login timing/override fields used by tests
(`host`, `port`, `qr_poll_interval`, `qr_timeout`, `qr_ttl`, `alive_interval`,
`heartbeat_interval`, `reconnect_attempts`, `reconnect_delay`,
`offline_retry_interval`,
`server_public_key`).  Unknown mapping keys are ignored.

### Session

`{ "version": 1, "platform", "qq_version", "qua", "uin", "uid", "nickname",
"guid", "device_name", "credentials": {a2,d2,d2_key,a1,tgtgt_key,no_pic_sig} }`.
Values are hex.  The qskey, signer responses and any password are never
persisted.  Files are written to a temp file, fsynced, chmod 0600 and replaced
atomically (POSIX mode; Windows has no POSIX mode bits).  A platform mismatch,
missing both online tickets and A1, bad guid, invalid JSON or schema version
clears the session and falls back to QR.  An A1-only session is accepted and
refreshed on the next login attempt.

## Implemented vs not yet implemented

Implemented:

- QR fetch/poll/confirm, expiry/cancel/invalid handling and polling timeout;
- WTLogin login exchange and credential extraction (A2/D2/D2-key/A1/TGTGT/no-pic
  signature, UID from TLV `0x543`, nickname from `0x11A`);
- online registration (InfoSync + Register fallback), `Heartbeat.Alive`,
  `StatusService.SsoHeartBeat`, unregister builder;
- kick detection, session clearing, auto-login from the persisted session,
  reconnect after network loss, one QR fallback on rejected sessions;
- message layer: incoming `message.group`/`message.private`/`message.sent`
  envelopes from MsgPush (text, @, reply, face, market faces, legacy/NTV2
  images including `customFace`, NTV2
  records and videos plus legacy top-level PTT/VideoFile, C2C/group file
  elements, JSON/XML rich cards and forward cards), outgoing
  text/@/reply/face and NTV2 image/voice uploads via `message.send`, and a bounded
  received/sent message cache; unsupported-only rich messages are preserved as
  an `unknown` placeholder so they still reach the runtime cache;
- non-message MsgPush frames (group membership/admin/mute, recalls, pokes,
  reactions, friend/group requests) are forwarded as `olpush.push` bridge
  events and decoded by the same `olpush.PushEventMapper` used by the injected
  transport;
- `message.recall` for recent cached messages via `SsoGroupRecallMsg` /
  `SsoC2CRecallMsg`;
- group administration: `group.mute` (OIDB `0x1253_1`), `group.kick`
  (`0x8A0_1`), `group.whole_ban` (`0x89A_0`), `group.name` (`0x89A_15`),
  `group.remark` (`0xF16_1`), `group.admin` (`0x1096_1`), `group.card`
  (`0x8FC_3`), `group.special_title` (`0x8FC_2`) and `group.leave`
  (`0x1097_1`); target UIDs resolve through the message/friend/member caches
  and fall back to a group-member-list fetch.  Signing follows the reference
  policy: `0x89a_0`/`0x89a_15` are signed even on Linux, `0x8fc_3` only on
  non-Linux platforms, and the rest are unsigned unless `sign_mode=required`;
  `sign_mode=off` always disables signing.  `group.leave` supports normal
  leave but not `is_dismiss`;
- friend-request handling: `friend.approve` (OIDB `0xB5D_44`) and
  `friend.approve.doubt` (approve `0xD72_0`, reject `0xD69_0`) match a pending
  request from `friend.requests` / `friend.requests.doubt` before acting, and
  an approval can apply the optional remark (`0x912E_0`); `friend.remark`
  sets or clears a friend remark (`0x912E_0` / `0x912F_0`);
- friend deletion: `friend.delete` / `friend.delete.oidb` send OIDB `0x126B_0`
  with the target UID resolved from the message/friend/member caches and an
  optional `block` flag; the request follows the reference discriminator and
  is unsigned with reserved field 0.  The OneBot `delete_friend` action routes
  `block=true` through `friend.delete.oidb`, and clears the cached friend list;
- group-request handling: `group.request.operate` resolves the pending row
  from `group.notices` (raw event type, inbox bucket and `operateTransInfo`
  are preserved) and approves/refuses through OIDB `0x10C8_1` or `0x10C8_2`;
  the ignore action is not supported by that OIDB;
- interaction writes: `poke.send` (OIDB `0xED3_1`, group and private pokes,
  with the reference packet/reserve fallbacks) and `message.emoji_like`
  (OIDB `0x9082_1`/`0x9082_2` for adding/removing a group-message reaction);
  when the action supplies only `message_id`, the signature cache supplies the
  group and message sequence.  Reactions are group-only; private-message
  reactions are rejected explicitly;
- read-only directory operations: `group.list`, `group.info`,
  `group.member_count`, `group.members`, `group.member`, `group.admins`,
  `group.at_all_remain`, `friend.list`, `friend.categories`, `friend.statuses`
  and `friend.info`; `rkey` fetches NTV2 image download rkeys (OIDB
  `0x9067_202`, types 10/20/2) for the shared media resolver;
  `media.url` resolves record/video download URLs through OIDB `0x126D_200` /
  `0x126E_200` (voice) and `0x11E9_200` / `0x11EA_200` (video);
  the generic `oidb.call` bridge is also available for unmapped OIDB commands;
- `qzone.credentials` (`0x102a_0` per-domain pskey + `0x102a_1` client key),
  which lets the existing Qzone, guild and group-web read actions mint their
  HTTP cookies without a QQNT native hook;
- `history.group` and `history.private` (latest pages via group tail sequence or
  `SsoGetRoamMsg`, explicit anchors via `SsoGetGroupMsg`/`SsoGetC2cMsg`); fetched
  messages are remembered in the engine's reply/deduplication cache;
- `group.notices` (`0x10c0_1`/`0x10c0_2`) with OIDB-to-client notify-type
  translation, both inbox buckets, request flags, the UID required by the
  existing group-request approval paths, and `operateTransInfo` preservation
  for `group.request.operate`;
- `group.share_ark` (`0x8b7_5`) returning the server-built group recommend-card
  JSON without sending it;
- `group.share_link`/`get_group_share_link` (`0x9060_3`) returning the server
  join-link URL without opening it;
- `friend.requests` (`0x5cf_11`) returning pending/undecided requests and
  `friend.requests.doubt` (`0xd69_0`) returning the filtered bucket;
- `group.file.download`/`private.file.download_url` (`0x6d6_2`/`0xe37_1200`)
  resolving download URLs for group and private files;
- `upload_group_file` (OIDB `0x6d6_0` preflight, HttpConn/Highway command 71,
  then OIDB `0x6d9_4` publish) for local group files.  Files are hashed and
  streamed in Highway blocks; the preflight is unsigned, publish is signed for
  all platforms, and HttpConn follows the non-Linux policy;
- `upload_private_file` (OIDB `0xe37_1700` preflight, HttpConn/Highway command
  95, then `MessageSvc.PbSendMsg` through `trans0x211` with a `FileExtra`
  NotOnlineFile) for local private files.  The message layout mirrors
  Lagrange.Core's `SendFriendFile`/`BuildTrans0X211`; the upload uses head-10MB MD5 and
  the referenced Lagrange/WeQ file-extension hashes; the `0xe37_800` finalize
  (optional `FileExtra.field6`) is not implemented yet;
- `flash.file_url`/`flash.list` (`0x93d4_1` + `0x12a9_200`) resolving flash
  fileset members and main-file download URLs;
- `forward.get`/`forward.get.by_resid` (`SsoRecvLongMsg`) for merged-forward
  retrieval; `ForwardFakePrivateMessage` (`msgType=9`) nodes are accepted as
  private-style nodes, matching SnowLuma's `PkgType.ForwardFakePrivateMessage`;
- outbound merged-forward (`SsoSendLongMsg` + preview card), rich-card XML/JSON
  (`LightApp`/`RichMsg`) and video sends via NTV2 (OIDB/Highway, metadata,
  thumbnail extraction and chunked SHA1); forward nodes cover text/at/face/image/
  record/video/mface/reply/json/xml;
- `media.download` for cached inbound image/record/video and group/private files,
  with fresh-rkey/image resolution and explicit local paths;
- PC A1 ticket refresh (`SsoKeyExchange` + `SsoNTLoginEasyLogin`, secp256r1/
  AES-256-GCM) used before registration, after a ticket rejection, on reconnect
  and after heartbeat invalidation; transient and signer failures preserve the
  stored session;
- OLPush equivalents for inline gray tips in signature mode (group mute/name/
  title/recall/essence, friend add/recall, private poke); literal QQNT
  `elementType=8` tips are not carried on the SSO wire;
- `friend.relations` SNS flags (`isMsgDisturb`, `isSpecialCareOpen`,
  `isSpecialCareZone`) from OIDB `0xfd4_1`; block/blocked flags have no
  discovered wire source and stay `None`;
- `online.clients` from `RegisterProxy.PushParams` or MsgPush `0x210`/`349`
  online-device snapshots;
- `service.methods` capability survey for the synthetic `Signature` service
  (the QQNT native service graph is not present in pure-protocol mode);
- `peer.pins` (`0x12b3_0`) returning the account's pinned friend UIDs and
  group UINs;
- signer v1/v2/OneBot formats, qskey auth, Windows platform field, 401/503
  handling and retry/backoff for transient signer transports;
- synthetic TCP QQ server tests, exact-body/header regression tests and a
  local fake HTTP signer.

Not implemented yet (extension points):

- Android QR login (`wtlogin.qrlogin` 0x13/0x14/0x16), password login, captcha/
  SMS/device-lock flows;
- UID lookup for never-seen peers (friend and group member lists now populate
  UID facts, but a profile lookup for an unknown UIN still needs a UID source),
  block/blocked relation flags, the native recent-contact snapshot (the list
  actions fall back to QSICK's local message history) and other write actions
  beyond the request, deletion and group-administration set above;
- the optional `0xE37_800` finalize / `FileExtra.field6` file-upload step;
- outgoing super/animated face metadata (`CommonElem` 37 with pack/sticker ids)
  and `<faceType=...>` system-face markup embedded in a `TextElem`; incoming
  `CommonElem` 33/37 faces and outgoing small faces (ids >= 260) are decoded;
- outgoing official-bot markdown (`CommonElem` 45); incoming markdown is
  decoded with its content and embedded image links;
- literal QQNT client-side `grayTipElement` (`elementType=8`) reconstruction
  from raw protocol; signature mode emits the OLPush equivalents listed above;
- live validation on Windows (the deployed signing server currently answers
  503 for Windows).

## Message layer

`MessageLayer` is owned by the engine and reuses the same signer, SSO client
and online session; it does not open a second connection.

Incoming `trpc.msg.olpush.OlPushService.MsgPush` frames are decoded from
`MsgPush > CommonMessage` (ContentHead.Type 82 group, 166 private) into:

```json
{"qsick_cmd": "message.group",
 "payload": {
   "message_id": 111, "seq": 10, "time": 1700000000,
   "chat": {"type": "group", "id": 987654321, "name": "..."},
   "sender": {"uin": 123456, "uid": "u_alice", "nickname": "",
              "card": "AliceCard", "role": "member"},
   "elements": [
     {"type": "text", "data": {"text": "hello"}},
     {"type": "at", "data": {"user_id": "123456", "name": "@Alice", "uid": "u_alice"}},
     {"type": "reply", "data": {"message_id": 999, "seq": 9,
                                "sender_uin": 123456, "sender_uid": "u_alice"}}
   ],
   "account": "10001"}}
```

Mapped elements: text, at (including @all), reply, face (legacy `Elem.face(2)`,
plus QQNT `CommonElem` serviceType 33/37 for newer small/super faces; the
super-face result id in field 6 is retained), market faces (Elem
6 -> `mface` with emoji GUID, package id, key and summary), traditional
`notOnlineImage` and `customFace` images (with MD5, dimensions and reserve
summary/subtype), NTV2 images (businessType 10/20), NTV2 records/voice
(12/22), NTV2 videos (11/21), legacy top-level PTT, legacy `VideoFile`
elements (Elem 19), C2C files from `RichText.notOnlineFile` and
`MessageBody.msgContent` (`FileExtra`), group files from Elem field 13 and
`TransElem` type 24, LightApp JSON/XML cards, `RichMsg` cards, JSON/XML
multimsg forward cards, and official-bot markdown (`CommonElem` serviceType
45, businessType 1/3/4, with embedded image links in `MarkdownData.content`).
Offline-file download receipts are ignored.  A successfully decoded
card/markdown drops its plain compatibility text sibling, matching QQNT; a
market face drops the sibling summary text that QQ serializes after the
sticker.  A failed card/markdown decode keeps the text.  The NTV2 parser exposes the file UUID, download URL,
sha1, filename, size, duration and video dimensions; images also carry
summary/subtype.  When QQ sends the legacy and modern image/voice/video copies
of the same file, only the modern element is kept: images dedupe by MD5, the
top-level PTT is skipped when a modern record exists, and legacy videos are
skipped when their UUID is present in a modern element.  Messages whose
elements are all still unsupported are emitted with one
`{"type": "unknown", "data": {"original_type": "signature"}}` element instead
of being dropped, so the runtime still stores and caches them.

Record and video elements initially have no URL.  The shared media resolver
asks the transport for `media.url`; the signature Directory builds the NTV2
download OIDB for the kind (voice or video) and scope (group or private).
Private requests put the signature account's own UID in `scene.c2c`, matching
SnowLuma/WeQ and the injected file-URL path; they do not use the peer UID.

`engine.send("message.send", {"chat": {...}, "elements": [...]})` builds
`MessageSvc.PbSendMsg` for text, at (`user_id`: QQ number or `"all"`), reply,
face (`id`; classic ids < 260 use legacy `Elem.face(2)`, ids >= 260 use
`CommonElem` serviceType 33), market face (`emoji_id` plus `key`, with optional
`emoji_package_id` and `summary`), and image elements.  Market faces rebuild
Elem.marketFace(6) with the GUID bytes, pack id, key, subType 3 and the
observed 44-byte reserve.  Images are read from `base64://`, `data:`,
`file://`, local paths or HTTP(S) URLs, uploaded via NTV2
(`0x11C5_100` private / `0x11C4_100` group, then `HttpConn.0x6ff_501` and the
Highway PUT), and sent as a modern `commonElem` plus the server's compat element
when present.  Private image upload resolves the peer UID from the message
cache or the directory resolver.  Voice `record` elements use the same source
schemes, are decoded to PCM and encoded to Tencent SILK with `silk-python`
(non-SILK inputs are decoded through ffmpeg), uploaded via
`0x126D_100`/`0x126E_100` with Highway ids 1007/1008, and sent as a
`commonElem` with businessType 12 (private) or 22 (group).  A single private
record also appends the server's legacy PTT compatibility RichText.  The
`can_send_record` action advertises this transport for the active signature
account.  All private-chat sends require the peer UID
(the cached value or an async directory lookup), and numeric @ targets resolve
their UID the same way; an unresolved UID fails explicitly instead of sending
a packet the server cannot route.  The request path returns
`{message_id, message_seq, seq, time, sequence, client_sequence}` (the manager
wraps this as a successful `SendResult`) and emits a canonical `message.sent`
envelope.  `message_id` is a local synthetic outgoing id
`(0x10000000 << 32) | random` (the same scheme Lagrange uses); `message_seq`
comes from the send response's client sequence (falling back to the server
sequence), and `time` from the send time.  A reply needs its target in
`engine.messages.records` (populated by received or self-sent messages) for
sequence/sender-UID metadata; if only a sequence is supplied that fallback is
used.  Echoes of our own immediate sends are recognised by random/client
sequence and are not emitted twice.

Non-message `MsgPush` frames that the message parser does not turn into a chat
message are emitted as an internal `olpush.push` event carrying the raw payload,
and Runtime feeds them through the existing OLPush mapper.  That supplies
group membership/admin/mute notices, recalls, pokes, reactions and friend/group
requests from the signature connection without a second decoder.  Inline gray
tips carried inside ordinary message elements (for example some title changes
and group-upload notices) still need a port of the headless extractor.

`engine.send("message.recall", {"message_id": ...})` recalls a message that is
still present in `MessageLayer.records` (the recent received/sent cache).
Group recalls send `SsoGroupRecallMsg`; private recalls need the peer UID and
send `SsoC2CRecallMsg` with the cached client/message sequence, random,
timestamp and the server-sequence value learned from the push or send
response.  Older messages, including those only in the persistent runtime
store, cannot be recalled before an anchor resolver is added.

Integration state exposed on the engine:

- `engine.messages` — `MessageLayer` (`records`, `uid_by_uin`, `name_by_uin`,
  `get(message_id)`, `ids`);
- `engine.message_cache` — snapshot mapping message_id -> `CachedMessage`;
- `engine.message_ids` — cached received and self-sent IDs, oldest first;
- `engine.client` — the online `QqSsoClient` for future protocol layers;
- `engine.incoming` — raw non-message pushes (non-MsgPush) for later layers.

Known limits: no general UID lookup outside the friend/member caches (a
stranger UIN that is in neither source still has no UID); recall is limited to
the in-memory recent message cache; inline gray-tip notices inside chat message
elements are not extracted yet; no video upload; flash transfers and legacy
Elem 3 online-image elements are still not mapped; voice, group-file and
private-file uploads are implemented but not yet verified against a live send;
the private-file `0xe37_800` finalize and its optional `FileExtra.field6` are
not implemented yet; and the
message ID returned for a
self-sent message is local until a server push assigns the real MsgUid.

## Tests

```bash
python -m pytest tests/test_signature_protocol_crypto.py \
  tests/test_signature_protocol_signer.py \
  tests/test_signature_protocol_engine.py \
  tests/test_signature_protocol_messaging.py \
  tests/test_signature_rich_media.py -q
```

`tests/signature_protocol_helpers.py` contains an independent classic QQ-TEA
encryptor (used to cross-check `crypto.py`) and the synthetic QQ SSO server.
