"""
pendant_proto.py - the Limitless Pendant BLE protocol, as far as this project knows it.

GATT identifiers, a minimal protobuf wire codec, the fragment envelope, and encoders and
decoders for the handful of messages the tools use. Everything is written by hand from
docs/protocol-notes.md and docs/pendant.proto.txt; nothing is generated from or copied
out of the Limitless app. Pure Python, no dependencies.
"""

import time

# ---------------------------------------------------------------------------
# GATT identifiers (docs/protocol-notes.md section 2)
# ---------------------------------------------------------------------------
SERVICE_UUID = "632de001-604c-446b-a80f-7963e950f3fb"
WRITE_UUID = "632de002-604c-446b-a80f-7963e950f3fb"    # phone -> pendant
NOTIFY_UUID = "632de003-604c-446b-a80f-7963e950f3fb"   # pendant -> phone
BATTERY_LEVEL_UUID = "00002a19-0000-1000-8000-00805f9b34fb"

CHUNK_SIZE = 256          # payload bytes per fragment envelope (section 4)
REQUESTED_MTU = 498       # what the official app asks for (section 3)

# ---------------------------------------------------------------------------
# Minimal protobuf wire codec
# ---------------------------------------------------------------------------
VARINT, FIXED64, LENDELIM, FIXED32 = 0, 1, 2, 5


def _varint(n: int) -> bytes:
    if n < 0:
        n += 1 << 64
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def f_varint(field: int, value: int) -> bytes:
    return _varint((field << 3) | VARINT) + _varint(int(value))


def f_bytes(field: int, value: bytes) -> bytes:
    return _varint((field << 3) | LENDELIM) + _varint(len(value)) + value


f_msg = f_bytes


def decode(buf: bytes):
    """Return a list of (field_number, wire_type, value). Nested messages stay as bytes."""
    out = []
    i, n = 0, len(buf)

    def read_varint():
        nonlocal i
        shift, val = 0, 0
        while True:
            if i >= n:
                raise ValueError("truncated varint")
            b = buf[i]
            i += 1
            val |= (b & 0x7F) << shift
            if not b & 0x80:
                return val
            shift += 7

    while i < n:
        key = read_varint()
        field, wt = key >> 3, key & 7
        if wt == VARINT:
            out.append((field, wt, read_varint()))
        elif wt == FIXED64:
            out.append((field, wt, int.from_bytes(buf[i:i + 8], "little")))
            i += 8
        elif wt == LENDELIM:
            ln = read_varint()
            out.append((field, wt, bytes(buf[i:i + ln])))
            i += ln
        elif wt == FIXED32:
            out.append((field, wt, int.from_bytes(buf[i:i + 4], "little")))
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt} at offset {i}")
    return out


def as_dict(buf: bytes):
    d = {}
    for field, _, val in decode(buf):
        d.setdefault(field, []).append(val)
    return d


def first(d, field, default=None):
    v = d.get(field)
    return v[0] if v else default


def to_signed32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


# ---------------------------------------------------------------------------
# Phone -> pendant: ServerCommandMsg (section 5)
# ---------------------------------------------------------------------------
F_SET_CURRENT_TIME = 6
F_DELETE_FLASH_PAGE = 7
F_DOWNLOAD_FLASH_PAGES = 8
F_GET_DEVICE_INFO = 14
F_GET_DEVICE_STATUS = 21
F_REQUEST_DATA = 30

_next_request_id = int(time.time()) & 0x7FFFFFFF


def new_request_id() -> int:
    global _next_request_id
    _next_request_id += 1
    return _next_request_id


def server_command(content_field: int, content: bytes, request_id: int) -> bytes:
    request_data = f_varint(1, request_id) + f_varint(2, 0)      # request_id, do_not_ack=false
    return f_msg(content_field, content) + f_msg(F_REQUEST_DATA, request_data)


def cmd_set_current_time(request_id: int) -> bytes:
    return server_command(F_SET_CURRENT_TIME, f_varint(1, int(time.time() * 1000)), request_id)


def cmd_get_device_info(request_id: int) -> bytes:
    return server_command(F_GET_DEVICE_INFO, b"", request_id)


def cmd_get_device_status(request_id: int) -> bytes:
    return server_command(F_GET_DEVICE_STATUS, b"", request_id)


def cmd_delete_flash_page(request_id: int, older_than_or_equal_to_index: int) -> bytes:
    return server_command(F_DELETE_FLASH_PAGE, f_varint(1, older_than_or_equal_to_index), request_id)


def cmd_download_flash_pages(request_id: int, batch: bool, realtime: bool) -> bytes:
    body = f_varint(1, 1 if batch else 0) + f_varint(2, 1 if realtime else 0)
    return server_command(F_DOWNLOAD_FLASH_PAGES, body, request_id)


# ---------------------------------------------------------------------------
# Fragment envelope (section 4): 1 index, 2 ble_fragment_seq, 3 num_fragments, 4 payload
# ---------------------------------------------------------------------------
def fragment(message: bytes, index: int):
    chunks = [message[i:i + CHUNK_SIZE] for i in range(0, len(message), CHUNK_SIZE)] or [b""]
    n = len(chunks)
    for seq, chunk in enumerate(chunks):
        yield f_varint(1, index) + f_varint(2, seq) + f_varint(3, n) + f_bytes(4, chunk)


class Reassembler:
    def __init__(self):
        self.partial = {}   # index -> {seq: payload}

    def feed(self, raw: bytes):
        env = as_dict(raw)
        index = first(env, 1, 0)
        seq = first(env, 2, 0)
        num = first(env, 3, 1)
        payload = first(env, 4, b"")
        if num <= 1:
            return payload
        bucket = self.partial.setdefault(index, {})
        bucket[seq] = payload
        if len(bucket) == num:
            del self.partial[index]
            return b"".join(bucket[k] for k in sorted(bucket))
        return None


# ---------------------------------------------------------------------------
# Pendant -> phone: PendantAllMsg (section 5)
# ---------------------------------------------------------------------------
PENDANT_ALL_FIELDS = {
    1: "device_info", 2: "storage_buffer", 3: "set_current_time_response", 4: "authenticate_ingest",
    5: "device_status", 6: "response_data", 7: "battery_status", 8: "button_status",
    9: "real_time_audio_data", 10: "real_time_audio_ack",
}
INGEST_TYPE = {0: "UNSPECIFIED", 1: "REAL_TIME", 2: "BATCH", 3: "COMMAND"}
FLASH_PAGE_ERROR = {0: "NONE", 1: "CRC"}


def mac(b: bytes) -> str:
    return ":".join(f"{x:02X}" for x in b) if b else ""


def parse_device_info(buf: bytes) -> dict:
    d = as_dict(buf)
    return {
        "device_id": first(d, 1),
        "serial_num": (first(d, 2) or b"").decode(errors="replace"),
        "firmware_ver": (first(d, 3) or b"").decode(errors="replace"),
        "storage_version": first(d, 4),
        "storage_instance": first(d, 5),
        "storage_run": first(d, 6),
        "wifi_mac_address1": mac(first(d, 7, b"")),
        "wifi_mac_address2": mac(first(d, 8, b"")),
        "ble_mac_address": mac(first(d, 9, b"")),
        "oldest_flash_page": first(d, 10),
        "newest_flash_page": to_signed32(first(d, 11, 0)),
        "battery_percent": first(d, 12),
        "device_audio_encryption_pub_key_len": len(first(d, 15, b"")),
        "device_audio_encryption_pub_key_hex": first(d, 15, b"").hex(),
        "factory_reset_id": first(d, 16),
    }


def audio_packets(flash_page: bytes):
    """Yield (plaintext_opus_packet_or_None, encrypted: bool) for every audio chunk in a FlashPage."""
    fp = as_dict(flash_page)
    for c in fp.get(3, []):
        audio = first(as_dict(c), 2)
        if not audio:
            continue
        ad = as_dict(audio)
        if 13 in ad:
            yield None, True
        elif 4 in ad:
            yield first(ad, 4), False


def parse_storage_buffer(buf: bytes) -> dict:
    d = as_dict(buf)
    page = first(d, 6, b"")
    info = {
        "ingest_type": INGEST_TYPE.get(first(d, 1, 0), first(d, 1)),
        "session": first(d, 2), "run": first(d, 3), "seq": first(d, 4), "index": first(d, 5),
        "flash_page_bytes": len(page),
        "flash_page_error": FLASH_PAGE_ERROR.get(first(d, 7, 0), first(d, 7)),
    }
    if page:
        fp = as_dict(page)
        info["absolute_timestamp_ms"] = first(fp, 1)
        info["boot_uptime_ms"] = first(fp, 2)
        info["chunks"] = len(fp.get(3, []))
        pk = list(audio_packets(page))
        info["chunks_with_encrypted_audio"] = sum(1 for _, e in pk if e)
        info["chunks_with_plaintext_audio"] = sum(1 for _, e in pk if not e)
    return info


def parse_response_data(buf: bytes) -> dict:
    d = as_dict(buf)
    out = {"request_id": first(d, 1)}
    err = first(d, 2)
    if err:
        ed = as_dict(err)
        out["error_category"] = first(ed, 1)
        out["error_message"] = (first(ed, 2) or b"").decode(errors="replace")
    return out


def parse_set_time_response(buf: bytes) -> dict:
    d = as_dict(buf)
    return {"rtc_sync_relative_timestamp": first(d, 1), "invalid_rtc_reset_count": first(d, 2),
            "rtc_sync_session_number": first(d, 3)}
