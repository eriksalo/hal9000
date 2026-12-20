"""Raw Opus packets <-> 16-bit mono PCM, via PyAV (bundles libopus; no system library)."""

from __future__ import annotations

import av
import numpy as np

_BYTES_PER_SAMPLE = 2


class OpusDecoder:
    """Decode the device's Opus packets to PCM at ``sample_rate``.

    FFmpeg's Opus decoder always produces 48 kHz, so the output is resampled.
    """

    def __init__(self, sample_rate: int = 16000):
        self.sample_rate = sample_rate
        self._codec = av.CodecContext.create("libopus", "r")
        self._codec.sample_rate = 48000
        self._codec.layout = "mono"
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)

    def decode(self, packet: bytes) -> bytes:
        """PCM for one packet; empty if the packet is not valid Opus."""
        pcm = bytearray()
        try:
            for frame in self._codec.decode(av.Packet(packet)):
                for resampled in self._resampler.resample(frame):
                    pcm += resampled.to_ndarray().tobytes()
        except av.FFmpegError:
            return b""
        return bytes(pcm)


class OpusEncoder:
    """Encode PCM to Opus, one packet per ``frame_ms`` of audio."""

    def __init__(self, sample_rate: int = 24000, frame_ms: int = 60, bitrate: int = 32000):
        self.sample_rate = sample_rate
        self.frame_samples = sample_rate * frame_ms // 1000
        self.frame_bytes = self.frame_samples * _BYTES_PER_SAMPLE
        self._codec = av.CodecContext.create("libopus", "w")
        self._codec.sample_rate = sample_rate
        self._codec.layout = "mono"
        self._codec.format = "s16"
        self._codec.bit_rate = bitrate
        self._codec.options = {"frame_duration": str(frame_ms), "application": "voip"}
        self._pts = 0

    def encode(self, pcm: bytes) -> list[bytes]:
        """Packets for ``pcm``; a short final frame is padded with silence."""
        packets: list[bytes] = []
        for start in range(0, len(pcm), self.frame_bytes):
            chunk = pcm[start : start + self.frame_bytes]
            if len(chunk) < self.frame_bytes:
                chunk = chunk + bytes(self.frame_bytes - len(chunk))
            samples = np.frombuffer(chunk, dtype=np.int16).reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
            frame.sample_rate = self.sample_rate
            frame.pts = self._pts
            self._pts += self.frame_samples
            packets += [bytes(packet) for packet in self._codec.encode(frame)]
        return packets
