# Unlimitless Pendant

Keep your Limitless Pendant working after the servers go away, and plug it into whatever AI you want.

This is an unofficial community project. It isn't affiliated with, endorsed by, or connected to Limitless or Meta in any way.

## Why this exists

Meta bought Limitless in December 2025 and stopped selling the Pendant. Owners outside the EU and UK were promised support for about a year. After that, the app and the servers behind it can stop at any time, and the Pendant does everything through them.

The hardware itself is fine. It's a good microphone with a battery that lasts all day. I didn't want mine to end up in a drawer, and I doubt I'm the only one.

## What works today

Tested on my own Pendant, firmware 1.1.20, from a Windows PC over Bluetooth:

- Pairing with a computer after a factory reset. No Limitless account, app or server involved.
- Syncing everything the Pendant recorded, about eight times faster than real time.
- The audio comes off as plain Opus (16 kHz, mono). No key, no decryption.
- Deleting pages once they're synced, so storage doesn't fill up.
- Turning a sync into an `.ogg` file you can play.

The Pendant keeps recording on its own whenever it hears speech, with no phone connected. That's the behavior everything here builds on.

## Try it

You'll need Python 3.11+, Bluetooth LE on your computer, and a Pendant you're okay factory resetting. The reset erases whatever is stored on it.

Step by step instructions are in [tools/README.md](tools/README.md).

## How it works

The Pendant speaks protobuf messages over one custom Bluetooth service. The full write-up, with every command and message we know about and the questions still open, is in [docs/protocol-notes.md](docs/protocol-notes.md).

## Where this is going

The goal is a real app: Pendant in, transcript and memory out, with you choosing the speech-to-text and the AI. Whisper on your own machine, Claude, OpenAI, something local, your call. Nothing should depend on one company's servers again.

Things that would help right now, if you want to jump in:

- Run the probe on your Pendant and report what firmware you have and what happened. Different firmware versions are the biggest unknown.
- A desktop sync tool that turns each recording session into an audio file and a transcript.
- An Android app. Then iOS.
- The rough edges in the notes: real-time streaming mode, re-pairing without a factory reset.

Open an issue before starting something big so we don't build the same thing twice.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. The one rule that matters: nothing from the Limitless app, firmware or website goes in this repo. We describe how the device behaves in our own words and write our own code.

## Legal

"Limitless" is a trademark of its owner and is used here only to say what hardware this works with. This project documents a Bluetooth protocol so people can keep using hardware they own. It contains no Limitless code, firmware, images or other assets.

MIT licensed. See [LICENSE](LICENSE).
