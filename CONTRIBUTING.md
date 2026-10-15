# Contributing

Glad you're here. A few rules keep this project useful and keep it standing.

## Clean room

This repo describes how the Pendant behaves and contains our own code. It never contains theirs.

- Don't commit the Limitless APK, firmware images, decompiled code, the JavaScript bundle, fonts, icons or any other Limitless asset. Keep that kind of thing under `local/`, which `.gitignore` excludes, and check your diff anyway.
- Don't paste decompiled code into issues, PRs or docs. Describe what it does in your own words and say where you saw it.
- Write new code from the protocol notes and from what you observe on a real Pendant.

If you're not sure whether something crosses the line, ask in an issue first.

## Reporting a test

Testing on your own Pendant is the most useful thing you can do. When you open an issue, include:

- firmware version (it's in the `device_info` output)
- your OS and Bluetooth adapter if you know it
- the console output from `pendant_probe.py`

Don't attach `pendant_probe.log` or audio files publicly. They contain your recordings, and probably other people's voices too.

## Pull requests

- Keep them small and focused.
- If you change the protocol notes, say whether it's confirmed on hardware (and which firmware) or inferred.
- Python stays dependency-light. `bleak` is fine. Ask before adding more.

## Be decent

Everyone here is trying to keep hardware they paid for out of the landfill. Treat people that way.
