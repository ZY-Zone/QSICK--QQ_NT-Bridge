"""语音转码：SILK → PCM → 目标格式。

QQ 的语音是 **SILK_V3**（magic 头 ``\\x02#!SILK_V3``），文件名却叫 ``.amr``、URL 里也写
``format=amr``——内容和 AMR 无关。FFmpeg 没有 SILK 解码器，所以任何"直接把 .amr 丢给
ffmpeg"的做法都会失败，必须先用 SILK 解码器解成 PCM：

    SILK --(silk-python)--> s16le/24kHz/单声道 PCM --(PyAV 或外部 ffmpeg)--> 目标格式

两边都是可选依赖：缺 `silk-python` 就解不了 SILK；缺 `av` 又找不到外部 ffmpeg 就编不出
目标格式。任何一步缺失都抛 :class:`AudioTranscodeError`，由动作层退化成"原样返回 + 说明"，
而不是给调用方一个它读不了的文件。
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import wave
from typing import Any

#: SILK 的两种 magic 头（有的实现前面多一个 0x02 帧标记）。
SILK_MAGIC = (b"#!SILK_V3", b"\x02#!SILK_V3")

#: 解码后统一用 24 kHz 单声道 16 bit——和 下游适配器 的转码链一致。
PCM_SAMPLE_RATE = 24000

#: QQ 语音常用的 SILK 码率。pysilk 用它编码出的文件与客户端语音一致。
SILK_BIT_RATE = 24000

#: 外部 ffmpeg 兜底时最多等多久。
FFMPEG_TIMEOUT = 60.0

#: out_format -> (PyAV 编码器, 容器格式)。编码器为 None 表示 PyAV 的 wheel 里没有，
#: 交给外部 ffmpeg。
_PYAV_TARGETS: dict[str, tuple[str | None, str]] = {
    "wav": ("pcm_s16le", "wav"),
    "mp3": ("libmp3lame", "mp3"),
    "m4a": ("aac", "mp4"),
    "aac": ("aac", "adts"),
    "ogg": ("libopus", "ogg"),
    "opus": ("libopus", "ogg"),
    "flac": ("flac", "flac"),
    # 下面三个 PyAV 编不出来：AMR-NB 与 Speex 的编码器不在它的 wheel 里，
    # WMAv2 在这个采样率下直接 avcodec_open2 失败。都交给外部 ffmpeg。
    "wma": (None, "asf"),
    "amr": (None, "amr"),
    "spx": (None, "spx"),
}

#: 交给外部 ffmpeg 时按格式补的参数——与参考实现的 `convertFile` 保持一致：
#: AMR 只支持 8 kHz，Speex 用 32 kHz。
_FFMPEG_ARGS: dict[str, list[str]] = {
    "amr": ["-ac", "1", "-ar", "8000", "-b:a", "12.2k", "-f", "amr"],
    # 没有名为 `spx` 的 muxer；Speex 装进 Ogg 容器才是标准做法。
    "spx": ["-ac", "1", "-ar", "32000", "-c:a", "libspeex", "-f", "ogg"],
    "wma": ["-ac", "1", "-f", "asf"],
}

#: `ffmpeg_path()` 的解析结果缓存。`_UNSET` 用来区分"还没找过"和"找过了但没有"。
_UNSET = object()
_FFMPEG_PATH_CACHE: Any = _UNSET

#: 对外声明支持的格式。`silk` 是"原样返回"——QQ 的语音本来就是这个格式，
#: 调用方明确要 silk 时不必过一遍解码再编码。
SUPPORTED_FORMATS = (*_PYAV_TARGETS, "silk")


class AudioTranscodeError(RuntimeError):
    """转码不可用或失败。动作层据此保留原生字节。"""


def is_silk(data: bytes) -> bool:
    """按 magic 头判断是不是 SILK 语音。"""
    return bool(data) and data.startswith(SILK_MAGIC)


def silk_to_pcm(data: bytes, *, sample_rate: int = PCM_SAMPLE_RATE) -> bytes:
    """SILK → s16le 单声道 PCM。"""
    try:
        import pysilk
    except ImportError as exc:  # pragma: no cover - 依赖缺失的环境
        raise AudioTranscodeError(
            "SILK 解码不可用：需要 silk-python（uv sync 会装上）") from exc
    output = io.BytesIO()
    try:
        pysilk.decode(io.BytesIO(data), output, sample_rate)
    except Exception as exc:  # noqa: BLE001 - pysilk 抛的是自家的 SilkError 与一些内置异常
        raise AudioTranscodeError(f"SILK 解码失败：{type(exc).__name__}: {exc}") from exc
    pcm = output.getvalue()
    if not pcm:
        raise AudioTranscodeError("SILK 解码结果为空")
    return pcm


def pcm_to_wav(pcm: bytes, *, sample_rate: int = PCM_SAMPLE_RATE) -> bytes:
    """裸 PCM 包成 WAV。不需要任何第三方依赖。"""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def pcm_duration_seconds(
    pcm: bytes, *, sample_rate: int = PCM_SAMPLE_RATE
) -> float:
    """裸 s16le 单声道 PCM 的时长（秒）。"""

    if sample_rate <= 0:
        raise AudioTranscodeError("采样率必须为正数")
    return len(pcm) / (2 * sample_rate)


def to_pcm(data: bytes, *, sample_rate: int = PCM_SAMPLE_RATE) -> bytes:
    """任意可识别音频 → 单声道 s16le PCM。

    SILK 由 pysilk 解；其余格式（WAV/MP3/AMR/OGG…）使用 ffmpeg 解码并重采样。
    发送语音时用它取得 PCM，再交给 :func:`pcm_to_silk`。
    """

    if not data:
        raise AudioTranscodeError("没有可解码的音频数据")
    if is_silk(data):
        return silk_to_pcm(data, sample_rate=sample_rate)
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise AudioTranscodeError(
            "音频解码不可用：需要 ffmpeg 或 imageio-ffmpeg"
        )
    args = [
        ffmpeg,
        "-loglevel",
        "error",
        "-i",
        "pipe:0",
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ac",
        "1",
        "-ar",
        str(int(sample_rate)),
        "pipe:1",
    ]
    try:
        process = subprocess.run(
            args,
            input=data,
            capture_output=True,
            timeout=FFMPEG_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AudioTranscodeError(
            f"ffmpeg 解码失败：{type(exc).__name__}: {exc}"
        ) from exc
    pcm = process.stdout or b""
    if process.returncode != 0 or not pcm:
        detail = (process.stderr or b"").decode("utf-8", "replace").strip()[:160]
        raise AudioTranscodeError(f"ffmpeg 解码失败：{detail or '无输出'}")
    return bytes(pcm)


def pcm_to_silk(
    pcm: bytes,
    *,
    sample_rate: int = PCM_SAMPLE_RATE,
    bit_rate: int = SILK_BIT_RATE,
) -> bytes:
    """单声道 s16le PCM → Tencent SILK_V3。"""

    if not pcm:
        raise AudioTranscodeError("没有可编码的 PCM")
    if len(pcm) % 2:
        pcm = pcm[:-1]
    if not pcm:
        raise AudioTranscodeError("PCM 长度不足")
    try:
        import pysilk
    except ImportError as exc:  # pragma: no cover - 依赖缺失的环境
        raise AudioTranscodeError(
            "SILK 编码不可用：需要 silk-python（uv sync 会装上）"
        ) from exc
    output = io.BytesIO()
    try:
        pysilk.encode(
            io.BytesIO(pcm),
            output,
            int(sample_rate),
            int(bit_rate),
            max_internal_sample_rate=PCM_SAMPLE_RATE,
            tencent=True,
        )
    except Exception as exc:  # noqa: BLE001 - pysilk 的异常类型随后端变化
        raise AudioTranscodeError(
            f"SILK 编码失败：{type(exc).__name__}: {exc}"
        ) from exc
    silk = output.getvalue()
    if not silk:
        raise AudioTranscodeError("SILK 编码结果为空")
    return silk


def _encode_with_pyav(wav_bytes: bytes, codec: str, container: str) -> bytes:
    import av

    source = av.open(io.BytesIO(wav_bytes), mode="r")
    output = io.BytesIO()
    target = av.open(output, mode="w", format=container)
    try:
        in_stream = source.streams.audio[0]
        out_stream = target.add_stream(codec, rate=_sample_rate_of(in_stream))
        # 显式指定单声道：不指定时 pcm_s16le 会按默认布局升成双声道，
        # 一段 1.5 秒的语音凭空翻倍（73 KB → 146 KB），对语音没有意义。
        try:
            out_stream.layout = "mono"
        except Exception:  # noqa: BLE001 - 个别编码器不接受显式布局，交给它自己决定
            pass
        for frame in source.decode(audio=0):
            for packet in out_stream.encode(frame):
                target.mux(packet)
        for packet in out_stream.encode(None):
            target.mux(packet)
        target.close()
        return output.getvalue()
    finally:
        try:
            source.close()
        except Exception:  # noqa: BLE001
            pass


def _sample_rate_of(stream: Any) -> int:
    """取输入流的采样率（PyAV 的 `rate` 可能是分数对象）。"""
    rate = getattr(stream, "rate", None)
    try:
        return int(rate) or PCM_SAMPLE_RATE
    except (TypeError, ValueError):
        return PCM_SAMPLE_RATE


def ffmpeg_path() -> str | None:
    """找一个可用的 ffmpeg 二进制。

    优先用 ``imageio-ffmpeg`` 里打包的那份：它有确定的版本、开了
    ``libopencore_amrnb``（AMR 编码器），而且**不需要用户机器上装 ffmpeg**。
    退回系统 PATH，最后返回 ``None``（调用方据此降级）。
    """
    global _FFMPEG_PATH_CACHE
    if _FFMPEG_PATH_CACHE is not _UNSET:
        return _FFMPEG_PATH_CACHE
    resolved: str | None = None
    try:
        import imageio_ffmpeg

        candidate = imageio_ffmpeg.get_ffmpeg_exe()
        if candidate and os.path.isfile(candidate):
            resolved = candidate
    except Exception:  # noqa: BLE001 - 缺包、下载失败、平台不支持都退回系统 ffmpeg
        resolved = None
    if resolved is None:
        resolved = shutil.which("ffmpeg")
    _FFMPEG_PATH_CACHE = resolved
    return resolved


def _encode_with_ffmpeg(wav_bytes: bytes, out_format: str) -> bytes:
    """外部 ffmpeg 兜底。参数与参考实现的 `convertFile` 保持一致。

    不传 `-hide_banner`：那是较新版本的选项，老构建会整条命令报 "Unrecognized option"。
    """
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise AudioTranscodeError(f"没有可用的 {out_format} 编码器：PyAV 不支持，也没找到 ffmpeg")
    args = [ffmpeg, "-loglevel", "error", "-i", "pipe:0"]
    args.extend(_FFMPEG_ARGS.get(out_format, ["-f", out_format]))
    args.append("pipe:1")
    try:
        process = subprocess.run(args, input=wav_bytes, capture_output=True,
                                 timeout=FFMPEG_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AudioTranscodeError(f"ffmpeg 调用失败：{type(exc).__name__}: {exc}") from exc
    data = process.stdout or b""
    if process.returncode != 0 or not data:
        detail = (process.stderr or b"").decode("utf-8", "replace").strip()[:160]
        raise AudioTranscodeError(f"ffmpeg 转换 {out_format} 失败：{detail or '无输出'}")
    return bytes(data)


def available_formats() -> list[str]:
    """当前环境真正能编出来的格式。"""
    formats: list[str] = []
    has_pyav = True
    try:
        import av  # noqa: F401
    except ImportError:
        has_pyav = False
    codecs: set[str] = set()
    if has_pyav:
        import av

        codecs = set(av.codecs_available)
    for name, (codec, _container) in _PYAV_TARGETS.items():
        if codec is not None and codec in codecs:
            formats.append(name)
        elif ffmpeg_path():
            formats.append(name)
    return formats


def transcode(data: bytes, out_format: str, *, sample_rate: int = PCM_SAMPLE_RATE) -> bytes:
    """把一段语音转成 ``out_format``。

    **输入不限于 SILK**。QQ 的语音通常是 SILK，但实测有整段就是 AMR 的（URL 里写着
    ``format=amr``，内容也真的是 ``#!AMR``）。以前这里只接受 SILK/WAV，遇到 AMR 直接抛错，
    动作层于是回退成"原样返回"，下游（MaiBot）既认不出 AMR 也放不出来——那正是"没有降级
    但无法播放"的成因。

    现在的分工：

    * SILK → ``silk-python`` 解成 PCM（FFmpeg 没有 SILK 解码器，只能靠它）；
    * WAV → 直接进编码器（PyAV 快路径，编不了再交 ffmpeg）；
    * 其它（AMR/MP3/OGG…）→ 原样交给 ffmpeg，由它按容器自动识别。

    失败抛 :class:`AudioTranscodeError`。
    """
    fmt = str(out_format or "").strip().lower()
    if fmt not in _PYAV_TARGETS:
        raise AudioTranscodeError(f"不支持的 out_format：{out_format!r}")
    if not data:
        raise AudioTranscodeError("没有可转码的音频数据")
    if format_of(data) == fmt:
        # 已经是目标格式（例如调用方要 `silk`，或者本来就要 amr），不必过一遍编码器。
        return data

    if is_silk(data):
        pcm = silk_to_pcm(data, sample_rate=sample_rate)
        return _encode_wav(pcm_to_wav(pcm, sample_rate=sample_rate), fmt)

    if data[:4] == b"RIFF":
        try:
            return _encode_wav(data, fmt)
        except AudioTranscodeError:
            # PyAV 编不了这个目标格式（amr/wma/spx）——交给 ffmpeg。
            pass
    return _encode_with_ffmpeg(data, fmt)


def _encode_wav(wav_bytes: bytes, fmt: str) -> bytes:
    """WAV 输入 → 目标格式。先 PyAV，编不了再 ffmpeg。"""
    codec, container = _PYAV_TARGETS[fmt]
    if codec is not None:
        try:
            return _encode_with_pyav(wav_bytes, codec, container)
        except AudioTranscodeError:
            raise
        except Exception as exc:  # noqa: BLE001 - PyAV 的异常类型很多且随版本变
            raise AudioTranscodeError(
                f"PyAV 编码 {fmt} 失败：{type(exc).__name__}: {exc}") from exc
    return _encode_with_ffmpeg(wav_bytes, fmt)


def format_of(data: bytes) -> str:
    """粗判一段音频的格式，用于在响应里如实说明。"""
    if not data:
        return ""
    if is_silk(data):
        return "silk"
    if data[:4] == b"RIFF":
        return "wav"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:5] == b"#!AMR":
        return "amr"
    # ASF/WMA 以固定 GUID 开头：30 26 b2 75 8e 66 cf 11 a6 d9 00 aa 00 62 ce 6c
    if data[:4] == b"0&\xb2\x75":
        return "wma"
    # MP4/M4A：第 4..8 字节是 'ftyp'
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "m4a"
    # ADTS（裸 AAC）同步字：1111 1111 1111 0001 / 1001
    if len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xF6) == 0xF0:
        return "aac"
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "mp3"
    return "unknown"
