# Drives

Disc Autorip uses MakeMKV to read discs, so a drive works with Disc Autorip if it works with MakeMKV. This page
lists what each kind of disc needs, then drives people have reported, on which computers.

## What each kind of disc needs

- **DVD:** any DVD or Blu-ray drive.
- **Blu-ray:** any Blu-ray drive. MakeMKV handles the copy protection itself.
- **4K Ultra HD Blu-ray:** a drive MakeMKV can use in its **LibreDrive** mode. That depends on the drive's chipset
  and firmware, not just its model name: the same model can ship with firmware that works and firmware that
  doesn't. The MakeMKV forum ([forum.makemkv.com](https://forum.makemkv.com/forum/)) keeps the current lists
  and firmware notes. Disc Autorip never changes a drive's firmware.

### Which drive and firmware you have

When a disc is read, the ripper's log (at the bottom of the settings screen) has a line starting
`drive preflight`, with MakeMKV's LibreDrive status. The lines before it show the drive's model and firmware.

- **Mac:** System Information, Disc Burning.
- **Linux:** `lsscsi` or `cat /sys/block/sr0/device/{vendor,model,rev}`.
- **Home Assistant:** Settings, System, Hardware, All hardware, `sr0`.

## Power on Home Assistant Green, Yellow and Raspberry Pi

A slim USB drive draws its power from the USB port, and spinning up a Blu-ray can take more than one port gives.
If the drive disconnects while reading, or isn't seen at all, use the Y-cable it came with (both plugs), a drive
with its own power supply, or a powered USB hub. Plug the drive in while the add-on is running and it's picked up
within a minute.

## Reported drives

Filled in from [drive reports](https://github.com/TeebooTed/disc-autorip/issues/new?template=drive_report.md).
"Works" means a disc of that kind ripped from start to finish with Disc Autorip; a blank means not tried.

| Drive | Connection | Firmware | DVD | Blu-ray | 4K UHD | Computer | Power | Report |
|---|---|---|---|---|---|---|---|---|
| *No reports yet: yours could be the first.* | | | | | | | | |

To add a row from a report, keep the reporter's words for anything that didn't work, and link the issue.
