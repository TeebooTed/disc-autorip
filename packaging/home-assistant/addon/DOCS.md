# Disc Autorip

Disc Autorip rips DVDs and Blu-rays from a drive plugged into your Home Assistant machine. Put a disc in: it works out
whether it's a movie or a TV season, rips it with MakeMKV, checks the copy, saves it to your library and ejects the
disc. Home Assistant shows what it's doing, and your phone can tell you when it's done.

## Before you start

- **A drive.** Any USB DVD or Blu-ray drive. Plug it in before you start the add-on. A Blu-ray drive that came with
  a Y-cable, or its own power supply, needs that too: one USB port often can't power it.
- **Storage.** A Blu-ray rip is 20 to 50 GB (a 4K disc up to 100 GB). Home Assistant Green has 32 GB in all, so put
  the library on your NAS: **Settings**, **System**, **Storage**, **Add network storage**, with **Media** as its
  use. If you name it `nas`, it is at `/media/nas`. Moving Home Assistant's data to a big USB disk (same page)
  works too. If the library or staging would be on Home Assistant's own storage of under 500 GB, the add-on's
  log and the checklist in the sidebar warn you.
- **A MakeMKV key.** MakeMKV is free while in beta: the current beta key is posted on the
  [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?t=1053) and changes every month or two. A purchased
  key never expires.
- **For notifications and the Home Assistant device:** the **Mosquitto broker** add-on, and the **MQTT**
  integration it offers to set up. Disc Autorip connects to it by itself.

## Setting it up

1. On the **Configuration** tab, set **Library folder** to where rips should go (for example `/media/nas`) and
   paste your **MakeMKV key**. Save.
2. Start the add-on, and turn on **Show in sidebar**.
3. Open **Disc Autorip** in the sidebar. The checklist at the top should show everything ready. If it says no drive
   was found, see Troubleshooting below.
4. Put a disc in. The first one is a good test: watch it in the sidebar, or on the Disc Autorip device under
   **Settings**, **Devices & services**, **MQTT**.

For notifications on your phone with buttons (to answer an upgrade question or rip a disc again), import the
blueprint from the [Home Assistant guide](https://github.com/TeebooTed/disc-autorip/blob/main/docs/home-assistant.md#3-notifications-on-your-phone-with-buttons).
That guide also lists the device's sensors, switches, buttons and events for your own automations.

## Options

| Option | What it does |
| --- | --- |
| Library folder | Where `Movies`, `TV Shows` and `_autorip-review` (discs to check by hand) go. |
| Staging folder | Where a disc is ripped before it's checked and copied to the library. It needs room for a whole disc. Empty: a hidden folder in the library folder, which is right for a NAS. |
| MakeMKV key | A new beta key only needs pasting here and a restart of the add-on. |
| Settings screen password | Only for the add-on's own port (8765, off unless you set it under **Network**). The sidebar doesn't need it. |

These options win over the same settings in the settings screen; everything else is set there. If you set up a
different MQTT broker in the settings screen, that one is kept.

## Things that work differently from the Mac and Linux versions

- **Damaged discs, tier 3.** Tier 3 images the disc with ddrescue, then MakeMKV reads the image as an ISO file.
  That works for DVDs, and for Blu-rays whose keys MakeMKV knows, which it usually does after reading the disc in
  the drive. The Mac and Linux versions mount the image instead, which an add-on isn't allowed to do.
- **Notifications** go through Home Assistant only, with the blueprint above.
- **Updates** come as add-on updates. The settings screen's update notice points at the same release.

## Troubleshooting

- **The checklist says no drive.** Unplug the drive, plug it back in, then restart the add-on. Under
  **Settings**, **System**, **Hardware**, **All hardware**, it should be listed as `sr0`. If it isn't there, Home
  Assistant doesn't see the drive at all: try another USB port or cable, and power it properly.
- **MakeMKV says it can't find a usable drive.** It also needs the drive's `sg` device (listed next to it under
  **All hardware**, like `sg0`). Please report it on GitHub with the add-on's log if it's missing.
- **Nothing shows up in Home Assistant.** Check that the Mosquitto broker add-on is running and the MQTT integration
  is set up, then restart Disc Autorip. The settings screen's **Home Assistant** section has a **Test connection**
  button.
- **The add-on's log** is on its **Log** tab; the ripper's own log is in the settings screen, at the bottom.
