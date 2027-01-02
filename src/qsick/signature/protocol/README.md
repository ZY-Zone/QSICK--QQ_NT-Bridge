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
- Signer responses may carry a real `sec_token`.  `QqSsoClient` keeps the
  latest non-empty token in memory, injects it into `SsoSecureInfo` field 2
  when a later signer response leaves the token empty, and clears it together
  with the A2/D2 credentials.  The engine now acquires and refreshes the token
  automatically from QSICK-sign's wrapper-backed O3 broker: after Linux login,
  after reconnects/A1 repair, and on a periodic wrapper-cache check.  The O3
  `SsoEstablishShareKey` request is sent over the existing QQ connection and
  its raw response is returned to the broker; the resulting 12-byte SecToken is
  memory-only.  `token.py` remains the decoder for the 20-byte SecToken message
  and the 120-byte response body.
- The message layer (MsgPush receive and `MessageSvc.PbSendMsg` send for
  text/@/reply), group/friend directory reads and the generic `oidb.call`
  bridge, plus Qzone/channel web credentials and server-backed group/private
  history, have been live-verified with a real account (events, replies and
  message-cache persistence included).
- No real-account smoke test is run automatically by the test suite.

## Layers

| File | Responsibility |
| --- | --- |
| `signer.py` | `SignerClient`: Lagrange v1, Lagrange v2 `sec-sign`, OneBot root (v2 preferred, v1 fallback), and the stateful `/sign/sec-token/request|response` broker calls; qskey via Bearer + body; Linux/Windows; optional proxy |
| `token.py` | decodes the server-issued SecToken message (field 1 token, field 2 timestamp) and the field-4 token of the decrypted `SsoEstablishShareKey` response; never prints the raw token |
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
| `engine.py` | Non-blocking `QrLoginEngine`: QR/auto-login state machine, online keepalive, kick handling, reconnect, automatic SecToken acquisition/refresh, callbacks and `snapshot()` |
| `messaging.py` | `MessageLayer`: MsgPush decoding to canonical QSICK message events, `MessageSvc.PbSendMsg` for text/@/reply, message/UIN->UID caches and online-device snapshots |

## Protocol flow

1. Try `msfwifi.3g.qq.com` on `8080`, then `80` by default.  A configured
   single port stays single.  Unless disabled, each TCP connection first sends
   the official 21-byte `MSF` pre-handshake and requires the 25-byte reply with
   its fixed 17-byte prefix (the trailing 4 bytes vary and are not pinned).  A
   timeout, malformed reply or EOF closes that socket and reconnects once
   without the preamble (direct SSO fallback); a TCP connect failure advances
   to the next port.  Frames after the preamble remain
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
6. Immediately after every connection, before QR/login, the engine sends one
   best-effort `Heartbeat.Alive` and records its result separately.  Online
   registration tries `RegisterProxy.SsoInfoSync` first and falls back to
   `StatusService.Register`; both require the "register success" message.
   `Heartbeat.Alive` (protocol 13) keeps the session alive on an idle-channel
   cadence: channel traffic postpones its 10-second trigger, capped at two
   intervals.  `StatusService.SsoHeartBeat` is a separate scheduled heartbeat
   (default 360 seconds, configurable in the advanced signature settings).
   With `heartbeat_follow_server` enabled (default), field 3 of a successful
   response replaces the interval, with a minimum of 15 seconds; disabling it
   keeps the configured cadence fixed.
7. A kick push (`StatusService.KickNT`) ends the session with a retained
   reason.  A network drop is retried with the persisted session; rejection
   clears the session and (once) falls back to QR.
8. A stored A1 can repair dead A2/D2 tickets with the PC NTLogin path:
   `trpc.login.ecdh.EcdhService.SsoKeyExchange` (secp256r1 ECDH + AES-256-GCM)
   followed by `SsoNTLoginEasyLogin` carrying an encrypted NTLogin head and the
   A1.  The refreshed A1/A2/D2/D2-key is persisted before registration is
   retried.  If EasyLogin returns `140022011` with
   `secProtect.unusualDeviceCheckSig`, the original A1, KeyExchange session and
   NTLogin head field-5 cookie are retained; the engine shows a QR code fetched
   with that signal in **TLV 0x11**, requires the confirmed UIN to match the
   session being renewed, and then calls
   `SsoNTLoginEasyLoginUnusualDevice` to obtain the fresh tickets.  The
   refreshed A1/A2/D2/D2-key is persisted before registration is retried.  This
   is attempted before registering an A1-only session, after a ticket-expiry
   registration rejection, during reconnects, and after a heartbeat rejection.
   Signer and transient failures keep the old session.

### Heartbeat and reconnect observability

`QrLoginEngine.snapshot()` (and therefore the signature status API) carries an
`observability` object with three independent areas:

- `transport`: effective `connect_mode` (`msf`, `direct-fallback`, `direct`),
  endpoint, fallback reason, cumulative MSF attempts/successes/fallbacks and
  the last handshake error;
- `heartbeats.alive` and `heartbeats.status`: separate attempt/success/failure
  counters, last RTT in milliseconds, last attempt/success timestamps, origin
  (`startup`, `idle` or `scheduled`) and last error;
- `reconnects`: loss count, last loss reason, attempt/success/failure counters
  and last error.

The counters are diagnostic only.  They never include SSO sequence payloads,
tokens, qskey values or message content.  `startup_heartbeat` defaults to true;
`alive_idle_reset` defaults to true.  Setting `msf_handshake=false` uses the
legacy direct SSO connection while keeping the same port fallback.

### UI/client-shaped layers (5.1–5.4)

5.1 and 5.3 are **enabled by default**.  5.2 is **disabled by default**: it is
an incomplete, no-value TLS probe that cannot issue a real resource request.
5.4 is **disabled by default** because of its bandwidth/disk cost.  Every layer
is configurable through the advanced fields of the signature instance or the
matching `EngineConfig` fields.  Layer 5.5 (loopback polling/port probes) is
intentionally not implemented.

| Layer | Config toggle | Behaviour |
|---|---|---|
| 5.1 Beacon | `ui_beacon` | On login, and every `ui_beacon_interval` seconds (default 600), POSTs the captured QQ Web-SDK heartbeat shape to `https://<ui_beacon_host><ui_beacon_path>?appkey=<ui_beacon_appkey>`. The 600-second default matches the captured `ev_bas_ntpc_heartbeat` event cadence. The body has the live top-level envelope, 12 `common` SDK keys and one `ev_bas_ntpc_heartbeat` event with its 43-field `mapValue`. It uses the running UIN, an engine-GUID-derived `A2`, session/event ids, the configured QQ version and the captured Linux/Windows UA shape. Default host/path/appkey are `otheve.beacon.qq.com`, `/analytics/v2_upload` and `0WEB04SGH543EALS`; the old `0WEB0C0CG154MK0F` placeholder migrates on load. `ui_beacon_transports` chooses `h2`, `h3` or both. h2 requires an actual HTTP/2 negotiation; h3 uses a real QUIC v1 + HTTP/3 connection. The content type is `application/json;charset=utf-8`. |
| 5.2 RDT/CDN | `ui_rdt`, `ui_rdt_host` | **Disabled by default; incomplete, no-value experiment.** Opens a TLS 1.3 connection to `ui_rdt_host:49156` with no ALPN and drains application bytes. This is a reachability probe, not a long-lived private RDT session: the captured endpoint is an HTTPS CDN edge, a bare server-assigned host label has no signed resource URL, and the server closes an idle TLS connection. No private frames or half-open sockets are fabricated. The default is a captured live-verified RDT node (`4ff30be4836fd42ffff991e02d08fb8a.rdt.tfogc.com`); the complete service-assigned host can be overridden. A random DNS label does not resolve. |
| 5.3 NTP | `ui_ntp` | One validated UDP/123 client query per engine lifecycle after online using `ui_ntp_server` (default `106.55.184.199`). The resulting server-minus-local offset calibrates the in-process protocol clock used for wire timestamps. RTT/offset are published under `observability.ui_realism.ntp`; the system clock is never changed. |
| 5.4 Emoji | `ui_emoji` | First-login resource preload from local sources (`ui_emoji_source`, one directory per line) and/or configured HTTP(S) URLs (`ui_emoji_urls`). Files below `ui_emoji_min_bytes` are skipped; eligible local files and downloads are content-addressed by SHA-256 and deduplicated across files and runs. A persistent manifest in `ui_emoji_cache_dir` (default `<session dir>/ui-emoji-cache`) records local source fingerprints, downloaded URLs and completion markers. When no source/URL is configured but the cache already contains complete preloaded objects, those objects satisfy the first-login preload without network or a live QQ directory. Markers use an HMAC keyed by a random per-cache salt, not the raw UIN. |

Layer state and counters are published under `observability.ui_realism`.
Beacon/NTP failures are logged through those counters and never fail login.
The Beacon heartbeat intentionally includes the signed-in UIN, the device id
derived from the engine GUID and per-session/event identifiers, matching the
live SDK payload. It never includes tokens, signatures, qskey values, passwords
or message content. The optional RDT host and emoji sources stay local
configuration.

## Engine integration

```python
from qsick.signature.protocol import QrLoginEngine

engine = QrLoginEngine(config, session_path, on_state=..., on_event=...)
engine.start()                # synchronous, non-blocking; needs a running asyncio loop
engine.refresh_qr()           # while waiting for a scan; fetches a fresh QR code
snapshot = engine.snapshot()  # or engine.status
engine.stop()                 # sync cancel; await engine.wait_done() for cleanup
```

`snapshot()` is JSON-friendly and contains: `running`, `phase`, `stage`,
`logged_in`, `online`, `uin`, `uid`, `nickname`, `error`, `error_code`, `qr_url`,
`qr_data`, `qr_token`, `qr_string`, `qr_image_png_b64`, `qr_created_at`,
`qr_expires_at`, `qr_ttl`, `auto_login`, `platform`, `protocol`,
`qq_version`, `started_at`, `updated_at`, `starts`.

Phases: `starting`, `auto_login`, `qr_ready`, `scanned`, `confirmed`,
`qr_expired`, `cancelled`, `online`, `offline`, `error` (plus `idle` before the
first start and after a successful stop).  A QR expiry or QR wait timeout is
recoverable: the engine stays running with `phase="qr_expired"`, clears the old
QR, and waits for `refresh_qr()` to fetch a fresh code.  Cancelled and invalid
QRs still terminate the login attempt (`cancelled` / `error`).  `on_state(snapshot)`
is called on every observable change; `on_event(event)` receives OneBot/QSICK-
style dictionaries for phase changes (`meta_event` lifecycle/`signature_login`)
and for raw non-login server pushes (`signature_push`).  QR URL, token and PNG
are also available as `engine.qr_url`, `engine.qr_data`, `engine.qr_token` and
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

### SecToken acquisition and refresh

On Linux, with signing enabled, `QrLoginEngine` asks QSICK-sign for a SecToken
after auto-login/QR login.  The same path is retried after a reconnect, after
the A1 heartbeat-repair path, and periodically while online:

1. `SignerClient.start_sec_token()` posts `uin`, `guid`, `qua` and `platform`
   to `/milky/sign/sec-token/request` (or the `/onebot` / `/api` equivalent)
   with the normal qskey authentication and, when available, an optional
   `o3_device_info` report.
2. QSICK-sign returns either a `cached=true` token (the signer's UIN plus
   effective O3 profile cache is still valid) or an exchange challenge with a random id, the
   `trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey` command and the
   signer-generated request bytes.
3. For a challenge, the engine sends the command through the existing
   `QqSsoClient` with D2 request/encrypt framing and signing enabled.  The raw
   QQ response payload is passed to `/sign/sec-token/response` with the
   exchange id.  The pure backend decrypts it with that exchange's ephemeral
   ECDH session, returns the server-issued SecToken and caches it under the
   same UIN+profile key.  Wrapper/hybrid deployments still hand this response
   to their native wrapper; their cache remains UIN-only.
4. The engine stores the returned bytes only in the live `QqSsoClient` and
   injects them into later SSO `SsoSecureInfo` frames.  The token echoed by
   normal `/sign/sec-sign` responses is deliberately not adopted: it is the
   signer process's cache, which is not bound to this client's login and may
   survive a logout or kick.  The explicit broker is the only way to seed a
   session, and the client retains that token across a network reconnect until
   a broker refresh replaces it.

On Linux the signature instance collects the 55-entry O3-only device
information with `device_info.collect_o3_device_info()`, including the
protocol-supplied `guid` at entry 16, and reports
`{"platform":"linux","entries":[...]}`.  On a non-Linux host it reports only
the host platform and an empty entry list; it never fabricates a device name
or B48 fields (`devType`/`osVer`/`vendorOs`) and never substitutes them.
QSICK-sign compares the reported host platform with the target protocol
platform.  On a mismatch it selects a pre-stored Linux profile and permanently
binds that profile to the qskey for later O3 requests.  A matching Linux host
reports real entries and does not consume a stored profile.

`enable_sec_token` (default `true`) toggles the feature and
`sec_token_refresh_interval` (default `300.0` seconds, `0` disables periodic
checks) controls how often the engine asks the broker again.  A periodic call
does not force rotation: the signer returns its cached token while it is
valid and emits a new O3 challenge only when the cache needs renewal.
Repeating `/request` is therefore idempotent, and a QSICK-sign process restart
clears all in-memory state so the next check obtains a fresh token.

The pure token cache and pending exchanges are keyed by UIN plus the effective
O3 profile (a qskey-bound profile id, a digest of explicit matching Linux host
entries, or the stable default).  A transient signer failure (offline service,
HTTP 408/409/425/429/5xx, timeout or an empty/rejected O3 round) is retried with
bounded exponential backoff (`sec_token_retry_initial`, default 5 s;
`sec_token_retry_max`, default 120 s) instead of waiting the entire refresh
interval.  Authentication, 404/405/501 and unsupported-backend responses stay
on the normal refresh interval.

The two token endpoints are stateful and are deliberately not retried inside
`SignerClient`.  A
404/405/501 from `/request` means an older or third-party signer does not
support the broker; the engine skips acquisition quietly and continues without
a SecToken rather than adopting a signer-cached one.  Other start, QQ-call or
finish failures are logged and do not fail an otherwise successful login.  The
pure broker allows one pending exchange per UIN+profile key; a duplicate key
returns HTTP 409 with `Retry-After: 1`, while different keys complete
independently.  The broker is limited to Linux QQ 3.2.36-55723.  Wrapper/hybrid
deployments retain their existing native pending/cache semantics and are not
O3-profile-isolated.

Token bytes are never written to `session.json`, qskey files, logs or status
snapshots.  They are kept by the signer process and by the live client only; a signer
restart loses the signer-process cache, and a client reconnect carries the
in-memory token forward until a refresh replaces it.

Production verification (2026-12-28): after the local QSICK manager was
restarted with the new code, its signature instance returned to
`configured/running/logged_in/online=true` with `phase=online`.  The production
QSICK-sign journal recorded an O3 challenge of 1834 bytes followed by a cached
12-byte token.  No token bytes were written to the journal, status API or
session file.  The production QQ process was not restarted.  Staging processes,
the isolated QQ profile, root-only session/token captures and temporary local
raw files were removed after validation.

Production verification (2026-12-30): the qsick-sign pure release was rebuilt,
deployed and restarted; `/health` remained `status=ok`, `signer_backend=pure`,
`signer_ready=true`, and additionally returned `readiness=ready`,
`token_broker_pending=0` and a healthy process-clock diagnostic.  QSICK was
restarted without a console through its built-in `/restart-hidden` path.  The
new process loaded the local ignored instance configuration with
`msf_handshake=true`, `ports=8080,80`, `startup_heartbeat=true`, UI layers
5.1/5.3 enabled by default (5.2 RDT was enabled in that run; it is now off by
default as an incomplete, no-value probe) and `ui_emoji=true` in the local
ignored config; 5.4 points at the preloaded gitignored cache and needs no
source directory or URL on first login.  Its status showed
`connect_mode=msf`, `msf_attempts=1`, `msf_successes=1`,
`msf_fallbacks=0`, no fallback reason, and one successful startup
`Heartbeat.Alive` (RTT tens of milliseconds).  The local 5.4 preload
deduplicated 43 eligible source files into 20 content-addressed objects
(148,115,169 bytes) in the gitignored data cache.  No full QQ UIN or token was
written to status output, the manifest, logs or this repository.

### Configuration

`EngineConfig` accepts QSICK's `SignatureConfig` (duck typed), a mapping, or
itself.  Important fields: `platform` (`linux`/`windows`), `protocol`
(`lagrange_v1`/`lagrange_v2`/`onebot`), `qskey`, `server_url`, `auto_login`,
`qq_version`, `qua`, `proxy`, `sign_mode`, `enable_signer`, `enable_sec_token`,
`sign_policy`, `sign_ssoheartbeat`, `ssoheartbeat_interval`,
`ssoheartbeat_follow_server`, `sec_token_refresh_interval`, and login
timing/override fields used by tests
(`host`, `port`, `qr_poll_interval`, `qr_timeout`, `qr_ttl`, `alive_interval`,
`heartbeat_interval`, `reconnect_attempts`, `reconnect_delay`,
`offline_retry_interval`,
`server_public_key`).  Unknown mapping keys are ignored.

Transport and fidelity additions: `ports` (default `(8080, 80)`),
`msf_handshake` (default true), `msf_handshake_timeout`,
`startup_heartbeat` (default true), `startup_heartbeat_timeout`,
`alive_idle_reset`, `sec_token_retry_initial` (5 seconds) and
`sec_token_retry_max` (120 seconds).  A transient SecToken failure (signer
offline, HTTP 408/409/425/429/5xx, timeout or an empty/rejected O3 round)
retries with bounded exponential backoff; 404/405/501 and authentication
failures fall back to the normal refresh interval.  The `ui_*` fields described
above are configurable: `ui_beacon` and `ui_ntp` default to true; `ui_rdt`
defaults to false (incomplete, no-value experiment); `ui_emoji` defaults to
false.  `ssoheartbeat_interval` defaults to 360 seconds; the
`ssoheartbeat_follow_server` switch defaults to true.  Omitted legacy Beacon
intervals of 300 seconds migrate to the 600-second default on load.

### Signing policy

`sign_policy` defaults to `whitelist`.  It uses the 179-command runtime-effective
type-2 union captured from Linux QQ 3.2.36-55723, embedded in
`qsick.signature.sign_policy` (`TYPE2_SIGNING_WHITELIST`).  `maximum` signs every
ordinary command, overriding the older per-command/platform hints, but still
excludes `Heartbeat.Alive` and, unless its independent switch is enabled,
`StatusService.SsoHeartBeat`.  `sign_ssoheartbeat` defaults to false and works
in both policies; `Heartbeat.Alive` is never signed.  These two fields are the
advanced signature-instance options in the WebUI.  The internal `sign_mode`
keeps its availability/fallback semantics: `off` disables all signing and
`required` retains the legacy force-all behaviour for non-heartbeat commands.

### Session

`{ "version": 1, "platform", "qq_version", "qua", "uin", "uid", "nickname",
"guid", "device_name", "credentials": {a2,d2,d2_key,a1,tgtgt_key,no_pic_sig} }`.
Values are hex.  The qskey, signer responses (including `sec_token`) and any
password are never persisted.  The token cache is memory-only and is carried
across a network reconnect of the same login.  Files are written to a temp
file, fsynced, chmod 0600 and replaced atomically (POSIX mode; Windows has no
POSIX mode bits).  A platform mismatch,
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
  an `unknown` placeholder so they still reach the runtime cache; group file
  messages also synthesize the headless-equivalent `notice.group_upload`
  (never replayed from history);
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
  leave but not `is_dismiss`; `set_group_search` and
  `set_group_add_option` reuse `0x89a_0` (search tags 35/36, add-option tags
  16/30/31, 55 mapped to 5) under the same signed policy;
  `set_group_kick_members` sends the batch `0x8a0_1` body and checks each
  result row; `set_group_robot_add_option` uses `0xf00_3` with uin-form
  `reserved=1` and EXT tags 29/30; those last two default to unsigned and can
  be forced with `sign_mode=required`; `input.status` sends friend-chat
  `0xcd4_1` with the target UID, chat type 0 and event type, unsigned by
  default; `get_group_admin_settings` reads `0x88d_0` group detail plus
  `0xef0_1` robot-add options (uin-form `reserved=1`), while
  `set_group_member_permissions`, `set_group_member_invite_policy` and
  `set_group_new_member_history_visibility` read the current privilege flag
  where needed and write masked `0x89a_0` settings under the signed path;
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
  HTTP cookies without a QQNT native hook.  Group-honor reads were migrated to
  the current qun.qq.com interactive SPA JSON APIs and continue to use this
  credential path; no dedicated signature op is needed;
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
- `group.file.list`/`group.files.folder` (`0x6d8_1`) returning separated
  `files`/`folders` for OneBot/Milky, with the flat `get_group_files` helper
  keeping folder entries in `files`; list/folder requests carry appId 7 and
  field17/field18 where required by the QQNT schema; `group.folder.create`
  (`0x6d7_0`), folder delete (`0x6d7_1`) and rename (`0x6d7_2`) omit the extra
  appId the old implementation sent; and `get_group_file_system_info` uses
  `0x6d8_2` count (appId 7, busId 6) and `0x6d8_3` space (appId 7) with
  envelope `reserved=0`, returning `file_count`, `limit_count`, `used_space`,
  `total_space`.
  Group-file delete/rename/move use `0x6d6_3/4/5` with the headless default
  `busId=102`, and these mutation/list/folder OIDB envelopes use `reserved=1`
  like the headless `headless_groupfile` implementation.  `trans_group_file`
  uses `0x6d9_0` with appId 7, busId 102 and envelope `reserved=0`.
  Wrapper probes confirmed the
  `0x6d6`/`0x6d7`/`0x6d8` commands use `B48[3]=0x88`/counter 0 and the pure
  block cipher matches their signatures;
- `group.shut_list` filtering cached group members by future
  `shut_up_timestamp` and exposing `shut_up_time` for OneBot's
  `get_group_shut_list`;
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
  fileset members and main-file download URLs; `flash.delete` (OIDB
  `0x9407_1`, fields filesetUuid/empty/7, reserved 0) and `flash.rename`
  (OIDB `0x9427_0`, sub-command 0, reserved 1, filesetUuid plus matching
  new/display names and flag `{field1: 0}`);
- `forward.get`/`forward.get.by_resid` (`SsoRecvLongMsg`) for merged-forward
  retrieval; `ForwardFakePrivateMessage` (`msgType=9`) nodes are accepted as
  private-style nodes, matching SnowLuma's `PkgType.ForwardFakePrivateMessage`;
- outbound merged-forward (`SsoSendLongMsg` + preview card), rich-card XML/JSON
  (`LightApp`/`RichMsg`) and video sends via NTV2 (OIDB/Highway, metadata,
  thumbnail extraction and chunked SHA1); forward nodes cover text/at/face/image/
  record/video/mface/reply/json/xml; nested node arrays are accepted up to
  SnowLuma's three-level limit, uploaded recursively with LightApp previews
  that carry the inner uniseq and outer UUID piggyback actions; a forward
  element directly inside a node becomes a flat card with the supplied resId,
  while source-message copying recursively re-scopes fetched forward trees;
- `forward_group_single_msg` and `forward_friend_single_msg` copy one message's
  content (not a merged forward card) to a group or private chat through the
  normal `message.send` path and return the new `message_id`.  The signature
  cache is preferred; when its
  bounded cache has evicted the source but QSICK's persistent message store
  still has it, the action adapter supplies the source elements to the engine;
- `ocr_image` (OIDB `0xE07_0`) asks the server to OCR an http(s) image URL or a
  cached image file_id/md5 and returns SnowLuma-shaped `{texts, language}`;
  local-file/Windows OCR is not part of the signature transport;
- `modify_custom_face` (OIDB `0x902E_1`, opType=3) updates one saved custom
  face description with the QSICK hook contract (`emoji_id`, `res_id`, `md5`,
  `desc`);
- `fetch_custom_face` reads the Faceroam.OpReq list (unsigned per the reference
  sign policy) and returns the QSICK hook shape `{count, faces}`; native
  local-path fields are left empty because no local files exist;
- `fetch_custom_face_detail` resolves the same Faceroam ids and reads their
  descriptions through OIDB `0x902E_1` opType=2 (`reserved=1`), returning the
  SnowLuma-shaped array while the engine keeps a `{count, faces}` wrapper for
  the transport contract;
- `fetch_ptt_text` resolves a cached voice record's native msgId and voice
  fingerprint, sends the unsigned `pttTrans.TransC2CPttReq` /
  `TransGroupPttReq`, then waits for the internal MsgPush `0x210/61` result
  (byte-offset chunk reassembly) and returns `{message_id, text}`; the result
  push is consumed instead of being emitted as an OneBot event;
- `_upload_group_notice_image` and `_del_group_notice` use qun.qq.com web
  endpoints (`upload_img` / `del_feed`) with qun cookies minted from the signed
  account's existing `qzone.credentials`; they do not require new signed SSO
  commands;
- `peer.pin` sets friend/group pin state with OIDB `0x5D6_18` / `0x5D6_1`;
  it is unsigned by default (`sign_mode=required` uses the generic OIDB
  profile) and returns the headless-compatible peer-pin result;
- `media.download` for cached inbound image/record/video and group/private files,
  with fresh-rkey/image resolution and explicit local paths;
- PC A1 ticket refresh (`SsoKeyExchange` + `SsoNTLoginEasyLogin`, secp256r1/
  AES-256-GCM) used before registration, after a ticket rejection, on reconnect
  and after heartbeat invalidation; transient and signer failures preserve the
  stored session.  The unusual-device continuation is implemented too:
  `secProtect.unusualDeviceCheckSig`, memory-only NTLogin field-5 cookie,
  unusual-device QR fetch TLV 0x11, account-match check, and
  `SsoNTLoginEasyLoginUnusualDevice`;
- OLPush equivalents for inline gray tips in signature mode (group mute/name/
  title/recall/essence, friend add/recall, private poke); literal QQNT
  `elementType=8` tips are not carried on the SSO wire;
- `friend.relations` SNS flags (`isMsgDisturb`, `isSpecialCareOpen`,
  `isSpecialCareZone`) from OIDB `0xfd4_1`; missing SNS keys report false,
  while block/blocked flags have no discovered wire source and stay `None`;
- `online.clients` from `RegisterProxy.PushParams` or MsgPush `0x210`/`349`
  online-device snapshots;
- `service.methods` capability survey for the synthetic `Signature` service
  (the QQNT native service graph is not present in pure-protocol mode);
- `peer.pins` (`0x12b3_0`) returning the account's pinned friend UIDs and
  group UINs;
- `message.read` (`trpc.msg.msg_svc.MsgService.SsoReadedReport`) for group and
  private read receipts, plus cached `message.get` and local `login.info` for
  the shared OneBot/Milky action layer;
- `friend.like` (`0x7e5_104`) for OneBot `send_like` / Milky
  `send_profile_like`: target UID in field 11, source 71 in field 12 and count
  clamped to 1–20 in field 13, with envelope `reserved=0`; the target UIN is
  resolved through the signature friend/group-member cache;
- group essence set/remove for OneBot `set_essence_msg` / `delete_essence_msg`
  and `group.essence.set` / `group.essence.remove`: OIDB `0xeac_1/2` with
  group in field 1, sequence in field 2 and random in field 3.  Missing
  sequence/random values are recovered from the signature message cache by
  message id or by group + sequence;
- `set_group_sign` (`0xeb7_1`) for group clock-in, with the outer body field 2
  wrapping `{uin, groupUin, "9.0.90"}` and envelope `reserved=0`;
- `friend.unidirectional` for `get_unidirectional_friend_list`: the custom SSO
  command `MQUpdateSvc_com_qq_ti.web.OidbSvc.0xe17_0`, request field 2 = 0 and
  field 3 = JSON; the response JSON is read from WebSsoResponse field 4 with a
  balanced-object fallback for truncated client envelopes;
- group message reaction lists for `message.reactions` via OIDB `0x9083_1`
  (group, sequence, emoji type/id, cookie and count; response rows carry
  tiny-id, nickname, head URL, cookie and page flags).  The engine fills the
  group/sequence anchor from the signature message cache; private-message
  reaction lists are not covered;
- `user.status` / `nc_get_user_status` via OIDB `0xfe1_2`: resolve the cached
  target UID first and use UID-form (field1 string UID, property key 27372,
  envelope `reserved=0`); fall back to UIN-form (`reserved=1`) when no UID is
  cached.  The Linux 3.2.36 account rejected the UIN-form with OIDB 316 and
  accepted the UID-form; response is `{status, ext_status}`;
- `friend.share_ark` via OIDB `0x12b6_0` with UIN, phone number and jump URL,
  returning the server-built `ark_msg` for the friend share-card path;
- profile writes via OIDB `0x112a_2`: `set_qq_profile` sends only the supplied
  nickname (20002), personal-note (102) and sex (20009) field profiles so
  omitted fields are not rewritten; `set_self_longnick` uses the single
  profile `{tag: 102, value}` form;
- personal avatar via `set_qq_avatar`: after the existing
  `HttpConn.0x6ff_501` session fetch, the image is uploaded over Highway HTTP
  with command id 90, empty `extend`, and the full-file MD5.  This is distinct
  from the group-avatar `GroupAvatarExtra` path.  The result matches headless:
  `{ok, file_path, result}`.  The session fetch follows the non-linux sign
  policy; the Highway POST itself is not an SSO packet;
- profile-like reads via OIDB `0x7ed_13` (self) and `0x7ed_12` (another UID):
  target UIDs resolve from the identity or friend/group-member caches, and the
  SnowLuma-compatible favorite/vote statistics and user rows are returned.
  User UINs are filled best-effort from the identity, friend, member and
  stranger caches;
- signer v1/v2/OneBot formats, qskey auth, Windows platform field, 401/503
  handling and retry/backoff for transient signer transports;
- SecToken carry-over across signed SSO requests using only the live client's
  explicitly acquired token (signer-cached tokens are ignored), plus automatic
  wrapper-backed O3 acquisition, warm-cache reuse, periodic refresh, SecToken
  protobuf/response-body parsing and credential-clear coverage;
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
- forcing a fresh O3 exchange while the native wrapper considers its cached
  token valid, or querying the token's remaining TTL.  Rotation is controlled
  by the wrapper; QSICK-sign reports a cached token until the wrapper emits a
  new `SsoEstablishShareKey` request.  The pure-only signer cannot supply a
  real token, and Windows token acquisition is not implemented.
- `peer.pin` is implemented. OneBot/Milky action ops still missing include the
  online-file actions, `clean_cache`, `service_call` and `set_group_portrait`;
  `message.emoji_like`/`message.reactions` support only
  group chats.  QQ's client has no private C2C reaction entry/display, so C2C
  reactions are skipped and rejected here rather than treated as an open gap.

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
  tests/test_signature_protocol_transport.py \
  tests/test_signature_ui_realism.py \
  tests/test_signature_protocol_messaging.py \
  tests/test_signature_protocol_events.py \
  tests/test_signature_rich_media.py \
  tests/test_signature_protocol_token.py -q
```

`tests/signature_protocol_helpers.py` contains an independent classic QQ-TEA
encryptor (used to cross-check `crypto.py`) and the synthetic QQ SSO server.
