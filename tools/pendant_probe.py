#!/usr/bin/env python3
"""
pendant_probe.py - first contact with a Limitless Pendant over BLE, no Limitless servers involved.

What it does, in order:
  1. Scans for a device advertising the pendant service UUID.
  2. Connects, pairs (bonds) if Windows asks, negotiates MTU, subscribes to the notify characteristic.
  3. Sends setCurrentTime, waits for the response.
  4. Sends getDeviceInfo, prints the DeviceInfoMsg (serial, firmware, flash page range, battery...).
  5. Sends downloadFlashPages{batch_mode_enabled=True} WITHOUT ever sending an ingest token.
  6. Listens for N seconds and reports whether storage_buffer messages arrive.

Everything received is also appended, raw, to pendant_probe.log next to the script, so nothing is lost
even if the decoder here gets something wrong.

Protocol: pendant_proto.py (hand-written from docs/protocol-notes.md and docs/pendant.proto.txt).
Needs Python 3.11 or newer: Ctrl-C relies on asyncio cancelling the main task so the pendant is left
with sync turned off.

Usage:  python pendant_probe.py [--listen 60] [--address XX:XX:XX:XX:XX:XX] [--no-sync] [--delete-synced]
"""

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required.")

try:
    from bleak import BleakClient, BleakScanner
except ImportError:
    sys.exit("bleak is not installed. Run:  pip install bleak")

from pendant_proto import (
    SERVICE_UUID, WRITE_UUID, NOTIFY_UUID, BATTERY_LEVEL_UUID, REQUESTED_MTU,
    Reassembler, fragment, as_dict, first, new_request_id,
    cmd_set_current_time, cmd_get_device_info, cmd_get_device_status,
    cmd_delete_flash_page, cmd_download_flash_pages,
    PENDANT_ALL_FIELDS, parse_device_info, parse_storage_buffer,
    parse_response_data, parse_set_time_response,
)

KNOWN_ADDRESS = os.environ.get("PENDANT_ADDRESS", "").upper()   # optional: your pendant's BLE address
LOG_PATH = Path(__file__).with_name("pendant_probe.log")


# ---------------------------------------------------------------------------
# The probe
# ---------------------------------------------------------------------------
class Probe:
    def __init__(self, client: BleakClient):
        self.client = client
        self.reasm = Reassembler()
        self.pending = {}          # request_id -> Future
        self.storage_buffers = []
        self.events = []
        self.log = LOG_PATH.open("a", encoding="utf-8")
        self.logline(f"=== session start {dt.datetime.now().isoformat()} ===")

    def logline(self, s: str):
        print(s)
        self.log.write(s + "\n")
        self.log.flush()

    def on_notify(self, _handle, data: bytearray):
        raw = bytes(data)
        self.log.write(f"RAW {time.time():.3f} {raw.hex()}\n")
        try:
            full = self.reasm.feed(raw)
        except Exception as e:
            self.logline(f"  ! envelope decode failed: {e}")
            return
        if full is None:
            return
        try:
            msg = as_dict(full)
        except Exception as e:
            self.logline(f"  ! PendantAllMsg decode failed: {e}  hex={full.hex()}")
            return
        self.handle_message(msg, full)

    def on_battery(self, _handle, data: bytearray):
        if data:
            self.logline(f"<- Battery Service level: {data[0]}%")

    def handle_message(self, msg: dict, full: bytes):
        kinds = [PENDANT_ALL_FIELDS.get(f, f"field_{f}") for f in msg if f != 6]
        resp = first(msg, 6)
        rd = parse_response_data(resp) if resp else None

        if 1 in msg:
            info = parse_device_info(first(msg, 1))
            self.logline("<- device_info:\n" + json.dumps(info, indent=2))
        if 2 in msg:
            sb = parse_storage_buffer(first(msg, 2))
            self.storage_buffers.append(sb)
            self.logline(f"<- storage_buffer #{len(self.storage_buffers)}: {json.dumps(sb)}")
        if 3 in msg:
            self.logline(f"<- set_current_time_response: {json.dumps(parse_set_time_response(first(msg, 3)))}")
        if 4 in msg:
            self.logline("<- authenticate_ingest (pendant is asking for an ingest token)")
        if 5 in msg:
            self.logline(f"<- device_status ({len(first(msg, 5))} bytes, raw hex in log)")
        if 7 in msg:
            self.logline(f"<- battery_status ({len(first(msg, 7))} bytes)")
        if 8 in msg:
            self.logline(f"<- button_status ({len(first(msg, 8))} bytes)")
        if 9 in msg:
            self.logline(f"<- real_time_audio_data ({len(first(msg, 9))} bytes)")
        if not kinds and rd:
            self.logline(f"<- ack only: {json.dumps(rd)}")
        elif rd:
            self.logline(f"   response_data: {json.dumps(rd)}")

        if rd and rd.get("request_id") in self.pending:
            fut = self.pending.pop(rd["request_id"])
            if not fut.done():
                fut.set_result((msg, rd))

    async def send(self, name: str, build, timeout: float = 10.0, wait: bool = True):
        rid = new_request_id()
        payload = build(rid)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending[rid] = fut
        frags = list(fragment(payload, rid))
        self.logline(f"-> {name} (request_id={rid}, {len(payload)} bytes, {len(frags)} fragment(s))")
        for fr in frags:
            self.log.write(f"TX {time.time():.3f} {fr.hex()}\n")
            await self.client.write_gatt_char(WRITE_UUID, fr, response=True)
        if not wait:
            return None
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.pending.pop(rid, None)
            self.logline(f"  ! no response_data for {name} within {timeout}s")
            return None


async def find_pendant(address: str | None, timeout: float):
    if address:
        print(f"Looking for {address} ...")
        dev = await BleakScanner.find_device_by_address(address, timeout=timeout)
        if not dev:
            raise SystemExit("Pendant not found at that address. Is it awake and free from the phone?")
        return dev
    print(f"Scanning {timeout:.0f}s for service {SERVICE_UUID} ...")
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    matches = []
    for dev, adv in found.values():
        uuids = [u.lower() for u in (adv.service_uuids or [])]
        name = (adv.local_name or dev.name or "")
        if SERVICE_UUID in uuids or "pendant" in name.lower() or (KNOWN_ADDRESS and dev.address.upper() == KNOWN_ADDRESS):
            matches.append((dev, adv))
    if not matches:
        print("No device advertised the pendant service, a 'Pendant' name, or the known address.")
        print("Everything seen (address  rssi  name  services):")
        for dev, adv in sorted(found.values(), key=lambda m: -(m[1].rssi or -999)):
            print(f"  {dev.address}  {adv.rssi:>4}  {adv.local_name or dev.name or '?':<24}  {adv.service_uuids or []}")
        raise SystemExit(
            "\nMake sure the Limitless app is force-stopped on your phone (or phone Bluetooth is off),\n"
            "press the pendant button once to wake it (light should be blue), then try again."
        )
    dev, adv = max(matches, key=lambda m: m[1].rssi or -999)
    print(f"Found pendant: {dev.address}  name={adv.local_name or dev.name}  rssi={adv.rssi}")
    return dev


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", help="skip scanning, connect to this BLE address")
    ap.add_argument("--scan", type=float, default=15.0, help="scan seconds (default 15)")
    ap.add_argument("--listen", type=float, default=60.0, help="max seconds to collect storage_buffer messages (default 60)")
    ap.add_argument("--max-pages", type=int, default=200, help="stop collecting after this many pages (default 200)")
    ap.add_argument("--no-sync", action="store_true", help="stop after getDeviceInfo, do not send downloadFlashPages")
    ap.add_argument("--realtime", action="store_true", help="also set real_time_mode_enabled=true")
    ap.add_argument("--delete-synced", action="store_true",
                    help="after listening, send delete_flash_page for every page index received, then re-read device info")
    ap.add_argument("--skip-pair", action="store_true",
                    help="do not request pairing from the script (use after pairing in Windows Settings)")
    args = ap.parse_args()

    dev = await find_pendant(args.address, args.scan)

    client = BleakClient(dev, timeout=30.0)
    print("Connecting ...")
    await client.connect()
    print("Connected.")

    # The official app bonds before service discovery and the pendant drops unbonded links.
    # On Windows, bleak's pair() takes a protection level: 1 = none, 2 = encryption,
    # 3 = encryption + authentication. Try the stronger ones first, then plain.
    if not args.skip_pair:
        paired = False
        for level in (3, 2, 1):
            try:
                paired = await client.pair(protection_level=level)
                print(f"Pair/bond (protection_level={level}): {'ok' if paired else 'refused'}")
            except TypeError:
                # non-Windows backend without the parameter
                try:
                    paired = await client.pair()
                    print(f"Pair/bond: {'ok' if paired else 'refused'}")
                except Exception as e:
                    print(f"Pair/bond failed: {e}")
            except Exception as e:
                print(f"Pair/bond (protection_level={level}) failed: {e}")
            if paired:
                break
            if not client.is_connected:
                print("Pendant dropped the connection after the refused bond. Reconnecting ...")
                try:
                    await client.connect()
                    print("Reconnected.")
                except Exception as e:
                    print(f"Reconnect failed: {e}")
                    break
        if not paired:
            print(
                "\nThe script's pair request was refused. That is often harmless: if the pendant was\n"
                "already bonded to this PC (after a factory reset), the connection carries on below.\n"
                "If it drops instead, the pendant is still bonded to another device (usually your phone).\n"
                "It only keeps one bond. Factory reset it (see tools/README.md) and run this again.\n"
            )
    if not client.is_connected:
        print("Not connected; stopping here. See pendant_probe.log.")
        return

    probe = Probe(client)
    try:
        # bleak negotiates MTU itself on Windows/WinRT; just report what we got.
        probe.logline(f"MTU: {getattr(client, 'mtu_size', 'unknown')} (app requests {REQUESTED_MTU})")

        svc_uuids = [s.uuid.lower() for s in client.services]
        if SERVICE_UUID not in svc_uuids:
            probe.logline(f"  ! pendant service not in discovered services: {svc_uuids}")
            return

        await client.start_notify(NOTIFY_UUID, probe.on_notify)
        try:
            await client.start_notify(BATTERY_LEVEL_UUID, probe.on_battery)
            lvl = await client.read_gatt_char(BATTERY_LEVEL_UUID)
            probe.logline(f"<- Battery Service level (read): {lvl[0] if lvl else '?'}%")
        except Exception as e:
            probe.logline(f"  (battery service not available: {e})")

        await asyncio.sleep(1.0)

        # 1. time sync (the app does this first and retries until set_current_time_response arrives)
        r = await probe.send("setCurrentTime", cmd_set_current_time)
        if r is None:
            probe.logline("  retrying setCurrentTime once")
            await probe.send("setCurrentTime", cmd_set_current_time)

        # 2. device info
        await probe.send("getDeviceInfo", cmd_get_device_info)

        # 3. device status (optional, informative)
        await probe.send("getDeviceStatus", cmd_get_device_status, timeout=5.0)

        if args.no_sync:
            probe.logline("--no-sync given, stopping here.")
            return

        # 4. the real test: ask for flash pages with no ingest token ever sent
        await probe.send(
            "downloadFlashPages(batch=True, realtime=%s)" % args.realtime,
            lambda rid: cmd_download_flash_pages(rid, True, args.realtime),
        )
        probe.logline(f"Listening up to {args.listen:.0f}s or {args.max_pages} pages for storage_buffer messages (Ctrl-C to stop early) ...")
        t0 = time.time()
        try:
            while time.time() - t0 < args.listen and len(probe.storage_buffers) < args.max_pages:
                await asyncio.sleep(0.5)
        except (KeyboardInterrupt, asyncio.CancelledError):
            probe.logline("Stopped listening (Ctrl-C).")

        n = len(probe.storage_buffers)
        probe.logline("")
        probe.logline("=== RESULT ===")
        if n:
            enc = sum(s.get("chunks_with_encrypted_audio", 0) for s in probe.storage_buffers)
            plain = sum(s.get("chunks_with_plaintext_audio", 0) for s in probe.storage_buffers)
            probe.logline(f"Received {n} storage_buffer message(s) WITHOUT an ingest token.")
            probe.logline(f"Audio chunks: {enc} encrypted, {plain} plaintext.")
            probe.logline("Conclusion: the pendant syncs without server involvement. Unknown #1 is answered.")
        else:
            probe.logline("No storage_buffer messages arrived.")
            probe.logline("Either the pendant has nothing stored (check oldest/newest_flash_page above),")
            probe.logline("or it requires an ingest token / something else before syncing. See the log.")

        if args.delete_synced and n:
            idxs = [s["index"] for s in probe.storage_buffers if s.get("index") is not None]
            if idxs:
                top = max(idxs)
                probe.logline(f"--delete-synced: sending delete_flash_page(older_than_or_equal_to_index={top})")
                await probe.send(f"deleteFlashPage(<= {top})", lambda rid: cmd_delete_flash_page(rid, top))
                await asyncio.sleep(1.0)
                probe.logline("Re-reading device info to see whether oldest/newest_flash_page moved:")
                await probe.send("getDeviceInfo", cmd_get_device_info)
            else:
                probe.logline("--delete-synced: no page indexes seen, nothing to delete")

        # Leave the pendant in a quiet state: sync off. Otherwise it keeps pushing pages at whoever is connected.
        await probe.send("downloadFlashPages(batch=False, realtime=False)",
                         lambda rid: cmd_download_flash_pages(rid, False, False), timeout=5.0)
    finally:
        try:
            await client.stop_notify(NOTIFY_UUID)
        except Exception:
            pass
        probe.logline(f"=== session end {dt.datetime.now().isoformat()} ===")
        probe.log.close()
        try:
            await client.disconnect()
        except Exception:
            pass
        print(f"Full raw log: {LOG_PATH}")


if __name__ == "__main__":
    import signal

    async def _runner():
        task = asyncio.ensure_future(main())
        loop = asyncio.get_running_loop()
        try:
            loop.add_signal_handler(signal.SIGINT, task.cancel)
        except NotImplementedError:
            pass   # Windows: KeyboardInterrupt lands inside the listen loop's sleep instead
        try:
            await task
        except asyncio.CancelledError:
            pass

    try:
        asyncio.run(_runner())
    except KeyboardInterrupt:
        pass
