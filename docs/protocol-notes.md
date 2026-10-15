# Limitless Pendant BLE protocol

How the Pendant talks to a phone over Bluetooth LE, written down so a replacement app can be built without Limitless's servers.

Two kinds of claim live here. "The app does X" comes from reading the official Android app (`ai.limitless.mobile` 2.1.11), and only says what the app sends, not what the pendant requires. "Confirmed on hardware" means it was observed on a real Pendant, and the firmware version is given. Section 10 tracks what has and hasn't been confirmed.

Evidence references: `java:` and `js:` point into a local decompile of the app that is not published (see CONTRIBUTING.md). They are there so a claim can be re-checked, not so the code can be read here.

## 1. The short version

- The pendant is a BLE peripheral with one custom GATT service and two characteristics. The phone writes protobuf commands to one and receives protobuf replies on the other, fragmented into 256-byte pieces with a small envelope message.
- Audio is Opus, 16 kHz mono. Two delivery modes: batch (flash pages, the normal path) and real-time (a live stream, used by the voice-assistant feature).
- Stored audio is plaintext Opus unless the phone turns encryption on. Confirmed on firmware 1.1.20: after a factory reset with no key ever sent, every chunk arrives as `codec_beamforming_data`. The official app does turn it on: it generates its own ECDH P-256 keypair, pushes the public key to the pendant, and the pendant then encrypts pages with AES-128-GCM. Limitless's servers are never needed for the key, so a replacement app can skip encryption or own the key end to end.
- Firmware updates use Nordic MCUmgr (SMP over BLE, MCUboot). Images are code-signed, so custom firmware is out of scope, and we do not need it.
- The pendant does not require anything from Limitless's servers. The app sends a server-issued "ingest token" after pairing, but the pendant syncs without one. Confirmed on firmware 1.1.20 (section 10).

## 2. GATT layout

| Role | UUID | Evidence |
|---|---|---|
| Pendant service (also the scan filter) | `632de001-604c-446b-a80f-7963e950f3fb` | `java: c/C2357a.java:35`, scan filter `java: ai/limitless/mobile/bluetooth/j.java:319` and `d.java:117` |
| Phone to pendant (write) | `632de002-604c-446b-a80f-7963e950f3fb` | `java: bluetooth/h.java:854` (`M()` returns the send characteristic) |
| Pendant to phone (notify) | `632de003-604c-446b-a80f-7963e950f3fb` | `java: bluetooth/h.java:878` (`O()` routes notifications), `h.java:1180` (CCCD enable) |
| Battery Service | `0000180F` with Battery Level `00002A19`, notify + initial read | `java: bluetooth/h.java:882`, `h.java:1189` |
| CCCD | `00002902` | `java: bluetooth/h.java:1183` |
| MCUmgr SMP service (firmware) | `8D53DC1D-1DB7-4CD3-868B-8A527460AA84`, char `DA2E7828-FBCE-4E01-AE9E-261174997C48` | `java: ee/C3348a.java:10` (io.runtime.mcumgr) |

Other UUIDs in the dex (`9a04f079-...`, `edef8ba9-...`, `e2719d58-...`) are PlayReady/Widevine/ClearKey DRM constants from ExoPlayer, not the pendant.

## 3. Connection sequence (as the app does it)

1. Scan with a ServiceUuid filter on `632de001...`, `SCAN_MODE_LOW_LATENCY` (`java: bluetooth/j.java:316-319`). First pairing goes through Android Companion Device Manager (`CompanionPendantService`, `java: bluetooth/d.java:117`).
2. `connectGatt`. On connect, if bond state is `BOND_NONE`, call `createBond()` and wait up to 10 s before `discoverServices()`; otherwise discover immediately (`java: bluetooth/h.java:909-916`, `h.java:395`). So the pendant uses standard LE bonding. Pairing method (Just Works vs passkey) is not visible from the app side.
3. On services discovered: after 1 s, `requestMtu(498)` (`java: bluetooth/h.java:452`); enable notifications on `632de003` and `2A19`; read battery level once (`java: bluetooth/h.java:1178-1198`).
4. Send `setCurrentTime{unix_timestamp_ms}` and wait for `setCurrentTimeResponse`, with retries (`js:1605604` `setCurrentTimeOnPendant`).
5. Send `getDeviceInfo`; the reply `DeviceInfoMsg` carries serial, firmware version, flash page range, battery, and `device_audio_encryption_pub_key` (`js:1598512`, `js:1024675-1024715`).
6. Encryption setup (section 6), then `setIngestToken{ingest_token}` (`js:1604513`).
7. Set sync mode with `downloadFlashPages{batch_mode_enabled, real_time_mode_enabled}` (`js:1606452`). After that the pendant pushes `storage_buffer` messages on its own.

The app's unpair path removes the bond via reflection on `BluetoothDevice.removeBond` (`java: bluetooth/h.java:1118`).

## 4. Framing on the wire

Every protobuf, in both directions, is wrapped in a fragment envelope from `limitless.bridge.common` (`js:1123984-1124326`):

```
message BLEMessageFromNativeToPendant {   // written to 632de002
  uint32 index = 1;            // = request_id of the command inside
  uint32 ble_fragment_seq = 2; // 0-based
  uint32 num_fragments = 3;
  bytes  payload = 4;          // a 256-byte slice of the serialized ServerCommandMsg
}
message BLEMessageFromPendantToNative {   // received on 632de003
  uint32 index = 1;
  uint32 ble_fragment_seq = 2;
  uint32 num_fragments = 3;
  bytes  payload = 4;          // slice of the serialized PendantAllMsg
}
```

Outbound: the app serializes a `ServerCommandMsg`, splits it into 256-byte chunks, wraps each chunk, and writes them in order (`java: bluetooth/b.java:410-437`, method `i()`; write issued at `h.java:264`). Write type is passed as an int at `h.java:264`; the exact value (with/without response) was not resolved in this pass.

Inbound: if `num_fragments == 1` parse the payload directly; otherwise collect fragments keyed by `index` then `ble_fragment_seq`, concatenate in seq order, parse `PendantAllMsg`. Hard cap of 1 MiB per reassembled message (`java: bluetooth/h.java:1078-1106`, `x()` at `h.java:1264`).

Request/response matching: every outbound `ServerCommandMsg` gets `request_data{request_id, do_not_ack=false}`; the reply carries `response_data{request_id, error}` (`java: bluetooth/b.java:507-518`, `h.java:942-966`). A per-request timeout coroutine is registered in `k0()` (`h.java:1229`).

## 5. Message schema

Full extracted field tables (220 messages, includes the backend client API and the native bridge) are in `docs/pendant.proto.txt`. The pendant-relevant core:

### Phone to pendant: `ServerCommandMsg` (oneof `content`) `js:1029108-1029352`

| no | name | sent by the mobile app? |
|---|---|---|
| 1 | set_manufacturing_mode | no |
| 2 | set_mac_address | no |
| 3 | set_led | no |
| 4 | add_wifi_credentials | no |
| 5 | set_ble_pair {string ble_pair} | no |
| 6 | set_current_time {uint64 unix_timestamp_ms} | yes |
| 7 | delete_flash_page {uint32 older_than_or_equal_to_index} | not seen in mobile JS |
| 8 | download_flash_pages {bool batch_mode_enabled, bool real_time_mode_enabled} | yes |
| 9 | set_ingest_token {string ingest_token} | yes |
| 10 | factory_reset_pendant | yes |
| 11 | reset_device | not seen |
| 12 | authenticate_success_ack | not seen |
| 13 | set_device_name | no |
| 14 | get_device_info | yes |
| 15 | unpair_bluetooth | no |
| 16 | set_debug_features | yes (debug screen) |
| 17 | start_recording | yes |
| 18 | stop_recording | yes |
| 19 | connect_to_wifi | no |
| 20 | connect_to_backend | no |
| 21 | get_device_status | yes |
| 22 | set_server_info {string server_url, string server_port} | no |
| 23 | disconnect_wifi | no |
| 24 | set_vad_threshold | yes |
| 25 | clear_pendant_storage | yes |
| 26 | set_led_brightness | yes |
| 27 | set_device_on_shipping_mode | no |
| 28 | set_audio_encryption_server_public_key {bytes server_pub_key} | yes |
| 29 | prepare_for_firmware_update | yes |
| 30 | request_data {int64 request_id, bool do_not_ack} | always attached |
| 31 | sync_firmware_update_state {enum state: IDLE, PREPARING_FOR_UPDATE, UPLOADING_IMAGE} | yes |
| 32 | push_opus_frames {bytes opus_packet, repeated uint32 frame_sizes, uint64 first_frame_index} | yes (assistant audio to the pendant speaker) |
| 33 | real_time_audio_ack | yes |
| 34 | real_time_audio_data | schema only |

"Sent by the mobile app" comes from counting construction sites in the JS outside the schema block (`grep` of the oneof case names). The WiFi, server-info and BLE-pair commands exist in the firmware protocol but the phone app never issues them. They look like manufacturing or Limitless-internal tooling paths. `set_server_info` plus WiFi credentials implies the pendant can upload directly to a backend over WiFi without a phone; untested.

### Pendant to phone: `PendantAllMsg` (oneof `content`) `js:1028337-1028425`

| no | name |
|---|---|
| 1 | device_info (DeviceInfoMsg) |
| 2 | storage_buffer (StorageBufferMsg) |
| 3 | set_current_time_response {uint64 rtc_sync_relative_timestamp, uint32 invalid_rtc_reset_count, uint32 rtc_sync_session_number} |
| 4 | authenticate_ingest {string ingest_token, string language} |
| 5 | device_status (DeviceStatus) |
| 6 | response_data {int64 request_id, ServerCommandRequestError error} (not in the oneof) |
| 7 | battery_status |
| 8 | button_status |
| 9 | real_time_audio_data |
| 10 | real_time_audio_ack |

`DeviceInfoMsg` (`js:1024675`): device_id u64 =1, serial_num =2, firmware_ver =3, storage_version u32 =4, storage_instance u64 =5, storage_run u32 =6, wifi_mac_address1/2 bytes =7/8, ble_mac_address bytes =9, oldest_flash_page u32 =10, newest_flash_page i32 =11, battery_percent u32 =12, debug_features =13, device_status =14, device_audio_encryption_pub_key bytes =15, factory_reset_id u32 =16.

`StorageBufferMsg` field numbers from the compiled class (`java: ai/limitless/pendant/server/ServerProto$StorageBufferMsg.java`): ingest_type =1 (enum UNSPECIFIED, REAL_TIME, BATCH, COMMAND), session =2, run =3, seq =4, index =5, flash_page =6, flash_page_error =7 (enum NONE, CRC).

`DeviceStatus` (`java: ServerProto$DeviceStatus.java`, `js:1026540-1026601`): wifi_status =1, server_info =2, vad_threshold =3, led_brightness u32 =4, storage_state =5, sync_mode enum =6 (`PENDANT_SYNC_MODE_` prefix; values OFF, BLE_BATCH, BLE_REALTIME, WIFI from the enum table at `js:~1021000`), recording_status =7, has_all_fields bool =8, battery_status =9.

`RecordingStatus` (`java: SharedProto$RecordingStatus.java`): recording_state =1 (NOT_RECORDING, RECORDING, LISTENING), recording_source =2 (BUTTON, AMBIENT_SOUND), vad_level u32 =3.

`ButtonStatus` (`java: SharedProto$ButtonStatus.java`): button_event =1 (BUTTON_NOT_PRESSED, SHORT_PRESS, LONG_PRESS, DOUBLE_PRESS, SHORT_AND_SUPER_LONG_PRESS), physical_button =2, counters =3..5, absolute_timestamp_ms =6, press durations =7/8.

`BatteryStatus` (`java: SharedProto$BatteryStatus.java`): state =1 (DISCHARGING, CHARGING, FULL), voltage =2, current =3, temperature =4, soc =5, capacity =6, over/under temperature =7/8, usb_state =9.

### Flash page (the batch audio container), package `ai.limitless.pendant.flash_page`

```
message FlashPage {              // js:1016071
  uint64 absolute_timestamp_ms = 1;
  uint64 boot_uptime_ms = 2;
  repeated Chunk chunks = 3;
}
message Chunk {                  // js:1016391
  int32 time_offset_ms = 1;
  PendantAudioData audio_data = 2;
  ButtonStatus button_status = 3;
  WifiStatus wifi_status = 4;
  BleStatus ble_status = 5;
  BatteryStatus battery_status = 6;
  UsbStatus usb_status = 7;
  ImuData imu_data = 8;
  RecordingStatus recording_status = 9;
  LogOutput log_output = 10;
  RuntimeStatus runtime_status = 11;
  StorageStatus storage_status = 12;
  CpuStatus cpu_status = 13;
}
message PendantAudioData {       // js:1017219-1017250, java: FlashPageProto$PendantAudioData.java
  bytes pcm_omni_mic_data = 1;
  bytes pcm_directional_mic_data = 2;
  bytes pcm_beamforming_data = 3;
  bytes codec_beamforming_data = 4;          // plaintext Opus (older firmware / debug?)
  bytes codec_manual_beamforming_data = 5;
  bytes reserved_1 = 6;
  bytes pcm_manual_beamforming_data = 7;
  bool did_start_recording = 8;
  bool did_stop_recording = 9;
  CodecType codec_type = 10;                 // enum: CODEC_OPUS
  uint32 num_frames = 11;
  uint32 degree_of_arrival = 12;
  EncryptedBytes encrypted_codec_beamforming_data = 13;   // what current firmware sends
}
message EncryptedBytes {         // js:1020405
  bytes nonce = 1;
  bytes ciphertext = 2;
  bytes authentication_tag = 3;
  repeated uint32 packet_offsets = 4;   // boundaries of the Opus packets inside the plaintext (inferred from the name)
}
```

The mobile app does not decrypt flash pages. It stores the raw `StorageBufferMsg` bytes natively and uploads them with `POST /v3/device/upload-data-ordered` (`api.client.DeviceDataUploadRequest {device_id, audio_recording_packets}`, `js:984965`). Decryption happens on Limitless's servers using the key material the phone put in Firestore (next section).

### Real-time audio

```
message RealTimeAudioData {      // js:1023543
  uint32 stream_id = 1;
  uint64 first_frame_index = 2;
  uint64 ts_ms = 3;
  bytes  opus_packet = 4;              // several Opus frames concatenated
  repeated uint32 frame_sizes = 5;     // byte length of each frame in opus_packet
}
message RealTimeAudioAck {       // js:1023975
  uint32 stream_id = 1; uint64 ack_index = 2; repeated uint64 missing_indices = 3;
  uint32 free_amplifier_queue_slots = 4; uint32 free_speaker_queue_slots = 5; uint32 free_ble_queue_slots = 6;
}
```

The app slices `opus_packet` by `frame_sizes` and decodes locally (`js:1727810` `didReceiveRealTimeAudioData`, `js:1728136` `decodeAndPlayOpusFrames`). No decryption step is visible on this path, so real-time audio over BLE appears to be plaintext Opus. This path lives in the voice-assistant ("Vapi") store, so it may be gated on newer firmware or a feature flag; whether `download_flash_pages{real_time_mode_enabled=true}` alone turns it on for plain recording is untested.

## 6. Audio encryption and key ownership

Flow, all in the JS pendant device store (`js:938596` `PendantAudioEncryptionKeysDoc`, `js:939087` `_deriveKeysForAudioEncryption`, `js:939473` `_deriveAESKeyWithHKDF`, `js:1603946` `updateEncryption`):

1. Pendant reports `device_audio_encryption_pub_key` in `DeviceInfoMsg`. The app imports it as a raw ECDH P-256 public key (`crypto.subtle.importKey('raw', ..., {name:'ECDH', namedCurve:'P-256'})`, `js:~939200`).
2. The app generates its own ECDH P-256 keypair (`generateKey` with `deriveKey, deriveBits`).
3. Shared secret = `deriveBits(ECDH, devicePub, appPriv)`.
4. AES key = HKDF-SHA256(shared secret, salt = empty, info = empty), length 128, for AES-GCM (`js:939473-939570`; two empty `Uint8Array` buffers are passed as salt and info at `js:939207-939225`).
5. The app writes `aesKeyBase64`, `serverPublicKeyBase64`, `serverPrivateKeyBase64`, `devicePublicKeyBase64` to Firestore `pendantAudioEncryptionKeys/{uniqueDeviceId}` (`js:938700-938960` `createOrUpdateEncryptionKey`).
6. The app sends `set_audio_encryption_server_public_key{server_pub_key = app public key, raw 65-byte uncompressed}` to the pendant (`js:1603858`).
7. From then on the pendant fills `encrypted_codec_beamforming_data` using that key.

There is also `GET /v3/pendant/audio-encryption` (`js:1115608`, `fetchPendantServerPublicKeyForAudioEncryption`). It is unclear from this pass whether the backend can hand down a server-generated key in some flows, or whether this only reads back the doc. Either way the pendant accepts whatever public key the phone sends.

Consequence for Unlimitless: generate a P-256 keypair on the phone, derive the AES-128 key exactly as above, send the public key, and decrypt `EncryptedBytes` locally with AES-GCM (nonce from the message, tag from the message). The exact GCM construction (nonce length, whether there is associated data, how `packet_offsets` map to frames) has to be confirmed on hardware; the firmware side is not visible from the app.

## 7. Audio codec

- Opus, decoded with `com.theeasiestway.opus` (`java: ai/limitless/mobile/app/d.java:150`). Default sample rate 16000 Hz, 1 channel; 48000 is also accepted by the codec wrapper (`java: ai/limitless/mobile/app/b.java:390-391`, `d.java:157-162`).
- PCM output format used elsewhere in the app: `pcm_s16le @ 16000` (`js:1039371`).
- The pendant has beamforming (front/left/back/right manual beamform directions, `ManualBeamformDirection` enum) and a degree-of-arrival estimate per audio chunk.

## 8. Firmware update path

- Library: Nordic `io.runtime.mcumgr` (SMP over BLE, MCUboot image upload). Evidence: `java: ee/C3348a.java` (SMP UUIDs), `java: de/C3231d.java`, `fe/C3487b.java`, `me/*`, `ne/*` (McuMgr header and image TLV parsing).
- App sequence: `prepare_for_firmware_update` → `sync_firmware_update_state{PREPARING_FOR_UPDATE}` → McuMgr image upload → `sync_firmware_update_state{UPLOADING_IMAGE}` → reset (`js:1598738` `prepPendantForFirmwareUpdate`, `js:1601172` `notifyFirmwareUpdateStart`).
- Image source: `POST /v3/pendant/getSignedManifest` (`js: endpoint list`). Manifest fields include `channel` (enum `FirmwareChannel`: PRODUCTION=0, DEVELOPMENT=1) and `code_signing_method` (enum `FirmwareCodeSigningMethod`: RELEASE_CODE_SIGNING=0, DEVELOPMENT_CODE_SIGNING=1) (`js:1135930-1135960`, `java: bridge/common/CommonProto.java`).
- Takeaway: images are signed and verified by MCUboot on the device. We cannot ship modified firmware, and the plan does not need it. Worth doing before the servers go dark: capture the latest signed manifest and image for each channel so owners can re-flash stock firmware later.

## 9. Backend endpoints the app depends on (for the "what breaks in December" list)

`/v3/pendant/provision`, `/v3/pendant/assign-user`, `/v3/pendant/audio-encryption`, `/v3/pendant/getSignedManifest`, `/v3/pendant/transcribe`, `/v3/device/upload-data-ordered`, plus Firebase/Firestore for the pendant docs. Hosts: `api.limitless.ai`, `api-internal.limitless.ai`, `api-fast-internal.limitless.ai`, with `dev.` and `staging.` variants (`js:~2367895` and the endpoint string table).

Everything in this list is replaceable on the phone side except whatever the pendant itself enforces (see unknowns).

## 10. What is still unknown (needs a real pendant)

1. **Ingest token enforcement: ANSWERED on hardware, 2026-10-14, firmware 1.1.20.** After a factory reset and a fresh bond with a Windows PC, `tools/pendant_probe.py` sent only `setCurrentTime`, `getDeviceInfo`, `getDeviceStatus` and `downloadFlashPages{batch_mode_enabled=true}`. No ingest token, no server. The pendant answered every request (`set_current_time_response` with `rtc_sync_session_number=2`, full `DeviceInfoMsg`) and then pushed 12 `storage_buffer` messages (BATCH, session 1 and 2, pages of ~4 KB, 42 to 84 chunks each). The pendant syncs without Limitless. Bonus observed on the same run: with no `set_audio_encryption_server_public_key` ever sent after the reset, every audio chunk arrived as plaintext `codec_beamforming_data` (field 4) and none as `encrypted_codec_beamforming_data` (field 13). A replacement app can leave encryption off and skip the AES/ECDH work entirely; the key derivation in section 6 is only needed if we choose to turn encryption on.
2. **Bonding details, partly answered on hardware (2026-10-14).** A Windows PC running `tools/pendant_probe.py` could scan and connect, but every SMP pairing request (protection levels 3, 2, 1) came back `FAILED` and the pendant dropped the link each time. The app's own UI text explains it: the pendant holds a single bond and a new central is only accepted after a factory reset ("You will need to manually factory reset it to reconnect"; the "moving from another device" onboarding step walks through the reset). Reset gesture from the app text: with the pendant showing any light except red, press the button twice quickly and keep holding on the second press, keep holding while the light is pink, release when it turns off, it flashes pink to confirm, and a blue light means ready to pair. A factory reset wipes stored recordings. Still unknown: pairing method once the slot is free (expected Just Works), and whether the custom service responds at all on an unbonded link (observed: it drops the connection).
3. **GCM specifics.** Nonce size, associated data, and the meaning of `packet_offsets`. Only matters if a replacement app chooses to turn encryption on.
4. **Write type** for the 256-byte chunks (with or without response) and whether the pendant tolerates larger chunks after the 498 MTU negotiation.
5. **Real-time mode availability** for plain recording, and the backpressure rules implied by `RealTimeAudioAck` queue-slot fields.
6. **Flash page lifecycle: ANSWERED on hardware, 2026-10-14, firmware 1.1.20.** `delete_flash_page{older_than_or_equal_to_index=N}` does what the name says. After a sync that reached index 199, the probe sent it with N=199; the next connection started at index 200 and pages below it never came back. Without the delete the pendant resends every stored page on each `download_flash_pages`. Still unknown: whether the pendant ever frees pages on its own (ring-buffer overwrite when full).
7. **Factory reset / re-provisioning.** `/v3/pendant/provision` and `assign-user` are server-side; does the pendant hold any "owner" state that a new app needs to clear (`factory_reset_id` suggests it tracks resets)?
