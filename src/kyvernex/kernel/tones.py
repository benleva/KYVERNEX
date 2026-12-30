"""Sound driver: bytes to a WAV signal and back, one tone per half byte.

Verified on digital signals only. Speakers, microphones and noise are out of scope.
"""
from __future__ import annotations

import io
import math
import struct
import wave
import zlib

SAMPLE_RATE = 16_000
SAMPLES_PER_TONE = 320
MAX_PAYLOAD_BYTES = 4_096
# Multiples of SAMPLE_RATE / SAMPLES_PER_TONE, so the tones do not interfere.
FREQUENCIES = tuple(1_000 + 100 * index for index in range(16))
_HEADER = struct.Struct(">HI")  # payload length, CRC-32

_TONES = tuple(
    struct.pack(
        f"<{SAMPLES_PER_TONE}h",
        *(int(20_000 * math.sin(2 * math.pi * f * t / SAMPLE_RATE)) for t in range(SAMPLES_PER_TONE)),
    )
    for f in FREQUENCIES
)
_COEFFICIENTS = tuple(2 * math.cos(2 * math.pi * f / SAMPLE_RATE) for f in FREQUENCIES)


class ToneError(ValueError):
    """Raised when a signal is not a complete, intact KYVERNEX tone message."""


def encode_tones(payload: bytes) -> bytes:
    if not payload or len(payload) > MAX_PAYLOAD_BYTES:
        raise ToneError("DIMENSIONE_SEGNALE_NON_VALIDA")
    frame = _HEADER.pack(len(payload), zlib.crc32(payload)) + payload
    output = io.BytesIO()
    with wave.open(output, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(b"".join(_TONES[byte >> 4] + _TONES[byte & 15] for byte in frame))
    return output.getvalue()


def decode_tones(signal: bytes) -> bytes:
    tone_bytes = SAMPLES_PER_TONE * 2
    limit = (_HEADER.size + MAX_PAYLOAD_BYTES) * 2 * SAMPLES_PER_TONE
    try:
        with wave.open(io.BytesIO(signal), "rb") as handle:
            if (handle.getnchannels(), handle.getsampwidth(), handle.getframerate()) != (1, 2, SAMPLE_RATE):
                raise ToneError("FORMATO_SEGNALE_NON_VALIDO")
            if handle.getnframes() > limit:
                raise ToneError("DIMENSIONE_SEGNALE_NON_VALIDA")
            audio = handle.readframes(handle.getnframes())
    except (wave.Error, EOFError, TypeError, struct.error) as exc:
        raise ToneError("FORMATO_SEGNALE_NON_VALIDO") from exc
    if len(audio) % (tone_bytes * 2) or len(audio) < _HEADER.size * tone_bytes * 2:
        raise ToneError("SEGNALE_INCOMPLETO")
    halves = [_detect(audio[start:start + tone_bytes]) for start in range(0, len(audio), tone_bytes)]
    frame = bytes(high << 4 | low for high, low in zip(halves[::2], halves[1::2]))
    length, checksum = _HEADER.unpack_from(frame)
    payload = frame[_HEADER.size:]
    if len(payload) != length or zlib.crc32(payload) != checksum:
        raise ToneError("SEGNALE_CORROTTO")
    return payload


def _detect(chunk: bytes) -> int:
    """Return the strongest tone (Goertzel algorithm)."""
    samples = struct.unpack(f"<{SAMPLES_PER_TONE}h", chunk)
    energies = []
    for coefficient in _COEFFICIENTS:
        previous = before = 0.0
        for sample in samples:
            previous, before = sample + coefficient * previous - before, previous
        energies.append(previous * previous + before * before - coefficient * previous * before)
    return energies.index(max(energies))
