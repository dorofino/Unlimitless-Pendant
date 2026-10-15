#!/usr/bin/env python3
"""
log_to_ogg.py - turn a pendant_probe.log into a playable Ogg Opus file.

Reads the RAW notification lines the probe wrote, reassembles the fragment envelopes, walks
PendantAllMsg -> storage_buffer -> FlashPage -> Chunk -> PendantAudioData, takes the plaintext
Opus packet in codec_beamforming_data (field 4) of every chunk, and writes them into an Ogg
Opus container (RFC 7845). No decoding is done here, so there is no libopus dependency; VLC,
Chrome, ffmpeg, Windows Media Player and friends all play .ogg/.opus natively.

Observed on firmware 1.1.20 (2026-10-14): one Opus packet per chunk, TOC 0xB8 = CELT-only,
20 ms frames, mono, ~40 bytes per packet (~16 kbps). Chunk time_offset_ms advances ~20 ms
per packet, so packets are written back to back. Encrypted chunks (field 13) are skipped and
counted. A page seen more than once (the log spans several runs, and the pendant resends
pages that were never deleted) is used once.

Usage:  python log_to_ogg.py pendant_probe.log [out.ogg]
"""
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pendant_proto import Reassembler, as_dict, first, audio_packets  # noqa: E402

OPUS_RATE = 48000
FRAME_SAMPLES = 960   # 20 ms at 48 kHz
MAX_SEGMENTS = 255    # Ogg page limit


# ---------------------------------------------------------------------------
# Ogg writer
# ---------------------------------------------------------------------------
_CRC_TABLE = []
for i in range(256):
    r = i << 24
    for _ in range(8):
        r = ((r << 1) ^ 0x04C11DB7) if r & 0x80000000 else (r << 1)
    _CRC_TABLE.append(r & 0xFFFFFFFF)


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) & 0xFF) ^ b]
    return crc


def _segments(packet: bytes) -> int:
    return len(packet) // 255 + 1


class OggWriter:
    def __init__(self, fh, serial=0x4C4D5054):
        self.fh = fh
        self.serial = serial
        self.seq = 0

    def page(self, packets, granule, bos=False, eos=False):
        segs = bytearray()
        body = bytearray()
        for p in packets:
            n = len(p)
            while n >= 255:
                segs.append(255)
                n -= 255
            segs.append(n)
            body += p
        assert len(segs) <= MAX_SEGMENTS, "too many segments for one page"
        header = bytearray(b"OggS")
        header += struct.pack("<BBqIIIB", 0, (0x02 if bos else 0) | (0x04 if eos else 0),
                              granule, self.serial, self.seq, 0, len(segs))
        header += segs
        page = bytes(header) + bytes(body)
        crc = _ogg_crc(page)
        page = page[:22] + struct.pack("<I", crc) + page[26:]
        self.fh.write(page)
        self.seq += 1


def opus_head(channels=1, pre_skip=0, input_rate=16000):
    return b"OpusHead" + struct.pack("<BBHIhB", 1, channels, pre_skip, input_rate, 0, 0)


def opus_tags(vendor=b"unlimitless-pendant", comments=()):
    out = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(comments))
    for c in comments:
        out += struct.pack("<I", len(c)) + c
    return out


# ---------------------------------------------------------------------------
# Log -> packets
# ---------------------------------------------------------------------------
def packets_from_log(path):
    reasm = Reassembler()
    pages = {}   # (session, index) -> (absolute_timestamp_ms, flash_page bytes)
    duplicates = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.startswith("RAW "):
                continue
            full = reasm.feed(bytes.fromhex(line.split()[2]))
            if full is None:
                continue
            sb = first(as_dict(full), 2)
            if not sb:
                continue
            sd = as_dict(sb)
            page = first(sd, 6, b"")
            if not page:
                continue
            key = (first(sd, 2, 0), first(sd, 5, 0))
            if key in pages:
                duplicates += 1
                continue
            pages[key] = (first(as_dict(page), 1, 0), page)

    pkts, encrypted, pageinfo = [], 0, []
    for (session, index), (ts, page) in sorted(pages.items()):
        n = 0
        for packet, enc in audio_packets(page):
            if enc:
                encrypted += 1
            elif packet:
                pkts.append(packet)
                n += 1
        pageinfo.append({"session": session, "index": index, "absolute_timestamp_ms": ts, "opus_packets": n})
    return pkts, encrypted, duplicates, pageinfo


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    log = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else log.with_suffix(".ogg")

    pkts, encrypted, duplicates, pageinfo = packets_from_log(log)
    if not pkts:
        print("No plaintext Opus packets found in the log.")
        if encrypted:
            print(f"({encrypted} encrypted chunks were present; decryption is not implemented here.)")
        sys.exit(2)

    tocs = {p[0] for p in pkts}
    with open(out, "wb") as fh:
        w = OggWriter(fh)
        w.page([opus_head()], 0, bos=True)
        w.page([opus_tags(comments=[b"ENCODER=unlimitless log_to_ogg.py"])], 0)
        granule = 0
        batch, segs = [], 0
        for i, p in enumerate(pkts):
            last = i == len(pkts) - 1
            if batch and (len(batch) == 50 or segs + _segments(p) > MAX_SEGMENTS):
                w.page(batch, granule)
                batch, segs = [], 0
            batch.append(p)
            segs += _segments(p)
            granule += FRAME_SAMPLES
            if last:
                w.page(batch, granule, eos=True)

    seconds = len(pkts) * FRAME_SAMPLES / OPUS_RATE
    print(f"Wrote {out}  ({len(pkts)} Opus packets, {seconds:.1f} s, TOC bytes seen: {sorted(hex(t) for t in tocs)})")
    if encrypted:
        print(f"Skipped {encrypted} encrypted chunks.")
    if duplicates:
        print(f"Skipped {duplicates} pages the log contained more than once.")
    print(f"Pages: {len(pageinfo)}; first {json.dumps(pageinfo[:3])}")


if __name__ == "__main__":
    main()
