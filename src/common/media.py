"""Small bounded checks on media headers. These do not decode pixels or frames."""

import io
import struct
import wave
import zlib


def pcm_wave(audio: bytes, seconds: int) -> bytes:
    """Keep only complete PCM frames. Discard metadata and any trailing data."""
    try:
        with wave.open(io.BytesIO(audio), "rb") as clip:
            frames, rate = clip.getnframes(), clip.getframerate()
            channels = clip.getnchannels()
            if (
                clip.getsampwidth() != 2
                or channels not in (1, 2)
                or not 8000 <= rate <= 48000
                or not 0 < frames <= seconds * rate
            ):
                raise ValueError
            samples = clip.readframes(frames)
            if len(samples) != frames * 2 * channels:
                raise ValueError
    except (EOFError, wave.Error, RuntimeError, ValueError):
        raise ValueError("Invalid WAV file") from None
    output = io.BytesIO()
    with wave.open(output, "wb") as clip:
        clip.setparams((channels, 2, rate, frames, "NONE", ""))
        clip.writeframes(samples)
    return output.getvalue()


def _dimensions(width: int, height: int, limit: int) -> None:
    if not (0 < width <= limit and 0 < height <= limit):
        raise ValueError("Invalid or oversized dimensions")


def _png(data: bytes, limit: int) -> None:
    view = memoryview(data)
    offset = 8
    found_data = False
    for _ in range(4096):
        if offset + 12 > len(data):
            break
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + size
        if end + 4 > len(data) or zlib.crc32(view[offset + 4 : end]) != int.from_bytes(
            data[end : end + 4]
        ):
            raise ValueError("Invalid PNG chunk")
        if offset == 8:
            if kind != b"IHDR" or size != 13:
                raise ValueError("Missing PNG header")
            _dimensions(*struct.unpack_from(">II", data, offset + 8), limit)
        elif kind in (b"IHDR", b"acTL"):
            raise ValueError("Only single images are supported")
        elif kind == b"IDAT" and size:
            found_data = True
        elif kind == b"IEND":
            if found_data and size == 0 and end + 4 == len(data):
                return
            break
        offset = end + 4
    raise ValueError("Incomplete PNG")


def _jpeg(data: bytes, limit: int) -> None:
    # Walk length-prefixed segments only up to the first scan. Metadata can
    # embed thumbnails, so a raw byte search for SOF is not a dimension check.
    offset = 2
    frame = False
    for _ in range(1024):
        if offset + 4 > len(data) or data[offset] != 0xFF:
            break
        marker = data[offset + 1]
        length = int.from_bytes(data[offset + 2 : offset + 4])
        end = offset + 2 + length
        if length < 2 or end > len(data):
            break
        if marker in (0xC0, 0xC1, 0xC2):
            if frame or length < 11:
                break
            height, width = struct.unpack_from(">HH", data, offset + 5)
            _dimensions(width, height, limit)
            frame = True
        elif marker == 0xDA:
            if frame and length >= 8 and end < len(data) - 2 and data.endswith(b"\xff\xd9"):
                return
            break
        offset = end
    raise ValueError("Invalid JPEG")


def validate_image(data: bytes, *, max_dimension: int = 4096) -> str:
    """Return the detected MIME type of a bounded still PNG or JPEG."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        _png(data, max_dimension)
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        _jpeg(data, max_dimension)
        return "image/jpeg"
    raise ValueError("Expected PNG or JPEG")


def _boxes(view: memoryview):
    """Iterate ISO BMFF boxes at one level without copying their contents."""
    offset = 0
    for _ in range(1024):
        if offset == len(view):
            return
        if offset + 8 > len(view):
            break
        size, kind = struct.unpack_from(">I4s", view, offset)
        header = 8
        if size == 1:
            header = 16
            size = int.from_bytes(view[offset + 8 : offset + 16])
        elif size == 0:
            size = len(view) - offset
        if size < header or offset + size > len(view):
            break
        yield kind, view[offset + header : offset + size]
        offset += size
    raise ValueError("Invalid MP4 boxes")


def validate_mp4(data: bytes, *, max_dimension: int = 4096, max_seconds: int = 60) -> None:
    """Check the declared duration and display sizes of a standalone MP4 clip."""
    if data[4:8] != b"ftyp":
        raise ValueError("Expected an MP4")
    movie = None
    media = False
    for kind, box in _boxes(memoryview(data)):
        if kind == b"ftyp" and len(box) < 8:
            raise ValueError("Invalid file type")
        if kind == b"moov":
            if movie is not None:
                raise ValueError("Multiple movies")
            movie = box
        if kind == b"mdat" and box:
            media = True
        if kind == b"moof":
            raise ValueError("Fragmented MP4 is not supported")
    if not media or movie is None:
        raise ValueError("Incomplete MP4")

    timed = video = False
    for kind, box in _boxes(movie):
        if kind == b"mvhd":
            if timed or not box or (box[0], len(box)) not in ((0, 100), (1, 112)):
                raise ValueError("Invalid movie header")
            # Version 1 extends timestamps and duration to 64 bits.
            scale, duration = (
                struct.unpack_from(">IQ", box, 20) if box[0] else struct.unpack_from(">II", box, 12)
            )
            if not 0 < duration <= max_seconds * scale:
                raise ValueError("Invalid or excessive duration")
            timed = True
        elif kind == b"trak":
            headers = [part for name, part in _boxes(box) if name == b"tkhd"]
            if len(headers) != 1 or not headers[0]:
                raise ValueError("Missing track header")
            header = headers[0]
            if (header[0], len(header)) not in ((0, 84), (1, 96)):
                raise ValueError("Invalid track header")
            width, height = struct.unpack_from(">II", header, len(header) - 8)
            if width or height:  # Non-visual tracks have zero display size.
                _dimensions(width, height, max_dimension << 16)
                video = True
    if not (timed and video):
        raise ValueError("Missing movie duration or video track")
