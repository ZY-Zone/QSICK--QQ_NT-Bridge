# Linux QQ no-UI host

QSICK treats a Linux session exactly like a Windows pipe session at the protocol
boundary:

- `GET /health` → `{"status":"ok","transport":"pipe"}`
- `POST /action` → `{"op": "...", "params": {...}}`
- `WS /qsick` → state/heartbeat frames, `X-QSICK-Token`
- authoritative session state in `login-boot.json` / `qrcode.txt`
- message/notice events appended to the session's `events.jsonl`

There is **no QQ BrowserWindow**. Electron is used only as the process that hosts
`wrapper.node`; the entry point is `headless_host.js`.

## Prepare a Linux client

The current archive is a Debian package. Extract it, then prepare the extracted
`/opt/QQ` tree:

```bash
dpkg-deb -x linuxqq_3.2.34-53644_amd64_repacked.deb /tmp/qq334
python3 tools/prepare_linux_qq.py \
  --source /tmp/qq334/opt/QQ \
  --dest headlessClient/LinuxQQ
```

`--appimage` is still accepted for older archives, but the pinned 3.2.34 client
is distributed as a deb.

The source tree is copied into a separate directory; the original file is not
modified. The script copies the host modules, sets
`resources/app/package.json` `main` to `./headless_host.js`, and copies the
native offset table when present.

Then point QSICK at it:

```bash
export QSICK_LINUX_QQ_ROOT="$PWD/headlessClient/LinuxQQ"
```

The prepared client records its `package.json` version and the Linux AppID in
`linux-client.json`. The current supported build is `3.2.34-53644`; QQ rejects
`3.2.32` with `请前往QQ官网im.qq.com下载最新版QQ后重试`.

## Runtime

`runtime_fetch` downloads QSICK's pinned 3.2.34 deb through the v4 gh-proxy
with six threads:

```text
https://github.com/SICKCC754/LinuxQQnt/releases/download/M1/linuxqq_3.2.34-53644_amd64_repacked.deb
```

The proxy prefix is `https://v4.gh-proxy.org/`; the downloader falls back to a
single stream only if Range is unsupported. The archive is extracted with
`dpkg-deb -x` (or `ar` + the data tarball when `dpkg-deb` is absent) and the
resulting `/opt/QQ` tree is prepared for the host.

`HeadlessManager.start_session` detects a prepared Linux client and launches:

```text
<LinuxQQ>/qq --no-sandbox --disable-gpu --disable-dev-shm-usage \
  --user-data-dir=<session>/electron --config <session>/linux-host.json
```

If no `DISPLAY` is set, QSICK starts `Xvfb :98`; this is a virtual display for
Electron, not the QQ UI. Each session owns:

```text
Pipe/dll/<tmp_id>/qsick_pipe.json   port/token/session identity
Pipe/dll/<tmp_id>/linux-host.json   host configuration
Pipe/dll/<tmp_id>/status.json       live phase
Pipe/dll/<tmp_id>/login-boot.json   stage/uin
Pipe/dll/<tmp_id>/qrcode.txt        data:image/png;base64 QR
Pipe/dll/<tmp_id>/events.jsonl      message/notice stream
```

The session QR button in the WebUI reads `qrcode.txt`; it works for both the
Windows pipe bridge and this Linux host.

## Offsets

The Linux entry now carries both the packet-hook coordinates and the native
inithook coordinates:

```json
"3.2.34-53644": {
  "platform": "linux",
  "send": "6E5AB20",
  "recv": "3A12CD0",
  "packet": {
    "send": "CBF25A0",
    "recv": "CBF60E0"
  },
  "inithook": {
    "send": "6E5AB20",
    "recv": "3A12CD0",
    "pattern": "linux-native",
    "call_offset": "0x0",
    "err_msg_offset": "0x20",
    "rsp_offset": "0x38"
  }
}
```

`send` is the NAPI value-to-`InternalString` converter; `recv` is the async
completion callback that fills `{result, errMsg, rsp}`. The values were derived
from NapCat's `napi2native.json` for this build and verified against the
shipped `wrapper.node`. The `packet` table is a separate pair of functions and
is not used for inithook; its values are doubled in `packet.json`, so the
observer uses `recv / 2`.

## Native packet observer

`native/linux-packet/` builds `src/qsick/packet_observer.node`:

```bash
native/linux-packet/build.sh
```

The host starts it immediately after loading `wrapper.node`, before login. It
installs a receive-only inline hook on the packet function, parses the same
command/sequence/body layout used by the Windows observer, and appends:

```text
<stateDir>/packet-events.jsonl
```

Each line is:

```json
{"type":"packet","cmd":"trpc.msg.olpush.OlPushService.MsgPush","uin":"...","seq":0,"byte_length":123,"body_hex":"..."}
```

The hook is independent of `inithook.node`; the latter is still loaded lazily
for binary OIDB/group-file calls.

## Native inithook

The Linux addon is built from source in `native/linux-inithook/`:

```bash
native/linux-inithook/build.sh
```

It produces `src/qsick/inithook.node`. `prepare_linux_qq.py` and
`runtime_fetch` copy it next to `headless_host.js`; `headless_groupfile.cjs`
loads it only when a binary OIDB/group-file operation needs it.

Starting a Linux session also refreshes the shared `headless_*.cjs` / offsets
files from `src/qsick` into the prepared client's `resources/app`; otherwise
an existing LinuxQQ tree would keep running the action layer it was originally
prepared with after a source update. Native artifacts are refreshed only when
the source file is an ELF; build the Linux addons with the two `build.sh`
scripts before starting the session.

`initHook(send, recv[, pattern])`:

- resolves `wrapper.node` through `dl_iterate_phdr`;
- verifies the exact entry prologues before patching;
- patches the NAPI converter so a Buffer becomes raw `InternalString` bytes;
- patches the completion callback to add `rspbuffer` (raw Buffer) to
  `{result, errMsg, rsp}`.

The optional third `pattern` argument is accepted for API compatibility with
the shared JS caller; the Linux addon does not scan for a string allocator and
ignores it.

`headless_groupfile.cjs` selects the host platform's table entry, so Windows
continues to use its NAPI2NATIVE/inithook coordinates while Linux uses the
Linux converter/completion pair.
