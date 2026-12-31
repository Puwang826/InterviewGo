"""只识别本人本次选中的邀约截图。图片不入库，结果由本人核对。"""

import asyncio
import os
import subprocess
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import APIRouter, UploadFile

from app.api import Ready
from app.workspace.store import JobInputError

router = APIRouter(prefix="/api/v1/interviews")
MAX_BYTES = 8 * 1024 * 1024
MAX_SIDE = 8192
MAX_PIXELS = 12_000_000
MAX_TEXT = 12000
_slot = BoundedSemaphore(1)
_bad_image = "无法读取这份截图。请选清晰的 PNG 或 JPEG 图片，或粘贴邀约文字。"
_too_large = "截图单边最多 8192 像素，总计最多 1200 万像素。请裁出邀约部分后再选。"
_no_engine = "本机文字识别不可用。请检查 Windows 语言选项中的文字识别支持，或直接粘贴邀约。"


def _dimensions(data: bytes) -> tuple[int, int]:
    # 解码前限制像素数。JPEG 可包含带缩略图的 APP 段，按长度跳过，不能直接找 SOF。
    if data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") and len(data) >= 33:
        return int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
    if data.startswith(b"\xff\xd8"):
        pos = 2
        while pos + 4 <= len(data) and data[pos] == 0xFF:
            pos += 1
            if data[pos] == 0xFF:
                continue
            marker = data[pos]
            size = int.from_bytes(data[pos + 1 : pos + 3])
            if size < 2 or pos + 1 + size > len(data):
                break
            if marker in (0xC0, 0xC1, 0xC2) and size >= 8:
                return int.from_bytes(data[pos + 6 : pos + 8]), int.from_bytes(
                    data[pos + 4 : pos + 6]
                )
            if marker in (0xD9, 0xDA):
                break
            pos += size + 1
    raise JobInputError(_bad_image)


# 仅发送固定代码给系统 PowerShell。图片通过二进制 stdin 输入，不传文件名、不执行识别文字。
_COMMAND = r"""
$ErrorActionPreference = 'Stop'
$failure = 3
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $engineType = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    $decoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
    $bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
    $resultType = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
    $format = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Foundation, ContentType=WindowsRuntime]::Bgra8
    $alpha = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Foundation, ContentType=WindowsRuntime]::Ignore
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
        $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Receive-WinRtResult([object]$operation, [Type]$type) {
        $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
        return $task.GetAwaiter().GetResult()
    }
    $lang = $engineType::AvailableRecognizerLanguages |
        Where-Object { $_.LanguageTag -like 'zh-*' } | Select-Object -First 1
    if ($lang) { $engine = $engineType::TryCreateFromLanguage($lang) }
    else { $engine = $engineType::TryCreateFromUserProfileLanguages() }
    if (-not $engine) { exit 3 }
    $failure = 2
    $memory = [System.IO.MemoryStream]::new()
    [Console]::OpenStandardInput().CopyTo($memory)
    $codec = if ($memory.GetBuffer()[0] -eq 137) { $decoderType::PngDecoderId } else { $decoderType::JpegDecoderId }
    $memory.Position = 0
    $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
    $decoder = Receive-WinRtResult ($decoderType::CreateAsync($codec, $stream)) $decoderType
    $max = [Math]::Min([int]$engineType::MaxImageDimension, 8192)
    if ($decoder.PixelWidth -gt $max -or $decoder.PixelHeight -gt $max -or
        [long]$decoder.PixelWidth * $decoder.PixelHeight -gt 12000000) { exit 4 }
    if ($decoder.FrameCount -ne 1) { exit 2 }
    $bitmap = Receive-WinRtResult ($decoder.GetSoftwareBitmapAsync($format, $alpha)) $bitmapType
    $result = Receive-WinRtResult ($engine.RecognizeAsync($bitmap)) $resultType
    $text = ($result.Lines | ForEach-Object { $_.Text }) -join [Environment]::NewLine
    if ($text.Length -gt 12000) { exit 5 }
    $bytes = [Text.Encoding]::UTF8.GetBytes($text)
    [Console]::OpenStandardOutput().Write($bytes, 0, $bytes.Length)
} catch { exit $failure }
"""


def _recognize(data: bytes) -> str:
    if os.name != "nt":
        raise JobInputError(_no_engine)
    shell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    if not _slot.acquire(blocking=False):
        raise JobInputError("本机正在识别另一份截图，请稍后再选。")
    try:
        result = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _COMMAND],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=20,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise JobInputError("本机识别超时，已停止。请裁出邀约部分，或粘贴文字。") from None
    except OSError:
        raise JobInputError(_no_engine) from None
    finally:
        _slot.release()
    if result.returncode == 4:
        raise JobInputError(_too_large)
    if result.returncode == 5 or len(result.stdout) > MAX_TEXT * 4:
        raise JobInputError("截图文字超过 12000 字，请只选邀约相关部分。")
    if result.returncode:
        raise JobInputError(_bad_image if result.returncode == 2 else _no_engine)
    text = result.stdout.decode("utf-8", errors="replace").strip().replace("\r\n", "\n")
    if not text or len(text) > MAX_TEXT or "\ufffd" in text or "\x00" in text:
        raise JobInputError(_bad_image)
    return text


@router.post("/ocr")
async def recognize_invitation(service: Ready, file: UploadFile):
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise JobInputError("单张截图最大 8 MiB，请裁出邀约部分。")
    width, height = _dimensions(data)
    if not width or not height:
        raise JobInputError(_bad_image)
    if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        raise JobInputError(_too_large)
    return {"text": await asyncio.to_thread(_recognize, data)}
