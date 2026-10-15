# Tools

Everything here runs on a Windows, macOS or Linux computer with Bluetooth LE. Nothing talks to Limitless or Meta.

- `pendant_probe.py` connects to a pendant, syncs its recordings over Bluetooth, and can delete what it synced.
- `log_to_ogg.py` turns the raw log the probe writes into a playable `.ogg` file.
- `pendant_proto.py` is the protocol itself: UUIDs, the protobuf codec, the fragment envelope, and the messages. The other two import it. Start here if you're writing something new.

## Install

Python 3.11 or newer.

```powershell
python -m pip install bleak
```

## Get the pendant ready

The pendant keeps exactly one Bluetooth bond. If it was paired to your phone, it will refuse every other device until it's factory reset. A factory reset erases the recordings stored on the pendant, so if you still have the Limitless app and care about what's on it, sync there first.

1. Turn off Bluetooth on your phone, or force-stop the Limitless app.
2. Factory reset the pendant. With the pendant showing any light except red, press the button twice quickly and keep holding on the second press. Keep holding while the light is pink. Let go when it turns off. It flashes pink to confirm, then shows blue when it's ready to pair.
3. Keep it charged. Under about 20% it's worth plugging in before a long sync.

## Run

```powershell
cd tools
python pendant_probe.py
```

It scans for the pendant, bonds, sets the pendant's clock, prints its device info, syncs stored pages for up to 60 seconds, then turns sync off and disconnects. Ctrl-C stops the sync early and still finishes cleanly.

Options:

- `--listen 120` collect for longer (seconds).
- `--max-pages 500` collect more pages before stopping (default 200).
- `--delete-synced` after collecting, tell the pendant to delete every page up to the highest one received. Without this, the pendant sends the same pages again next time.
- `--address AA:BB:CC:DD:EE:FF` connect to a specific pendant instead of scanning. You can also set `PENDANT_ADDRESS` in your environment.
- `--no-sync` stop after device info.
- `--realtime` also turn on real-time mode (untested).

The script's pair request often prints "refused" even when everything works, because the bond from the factory reset already exists. If the connection carries on and you see `device_info`, ignore it.

## Listen to what you synced

```powershell
python log_to_ogg.py pendant_probe.log
```

That writes `pendant_probe.ogg`. VLC, Chrome, ffmpeg and Windows Media Player all play it.

## Reading the output

- `device_info` shows the firmware version, battery and the pendant's encryption public key. On firmware 1.1.20 the `oldest_flash_page` and `newest_flash_page` fields are always empty, so don't trust them. The page `index` on each `storage_buffer` line is the number that matters.
- Each `storage_buffer` line is one flash page, about 1.5 seconds of audio. `chunks_with_plaintext_audio` above 0 means the audio is readable as-is.
- `session` changes every time the pendant starts a new recording. It records on its own whenever it hears speech.
- `authenticate_ingest` would mean the pendant is asking for a Limitless token. Nobody has seen that yet over Bluetooth. If you do, open an issue.

`pendant_probe.log` keeps every raw byte the pendant sent, in hex. It gets big fast and it contains your recordings, so don't attach it to a public issue. Paste the console output instead.

## Clean room

`pendant_proto.py` is written by hand from the field tables in `docs/`. Nothing here is copied from the Limitless app, and contributions need to keep it that way. See `CONTRIBUTING.md`.
