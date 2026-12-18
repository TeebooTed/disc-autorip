# Changelog

## 1.1.0

- First version of the add-on, for Home Assistant Green, Yellow and every other Home Assistant OS machine (64-bit
  ARM and Intel/AMD).
- Warns in its log and checklist when the library or staging is on Home Assistant's own small storage.
- Finds drives on /dev/sr0-sr3 and /dev/sg0-sg15, and gives a rip being stopped 40 seconds to close its files.
- A drive plugged in while the add-on runs is picked up within a minute (on newer installs, by restarting the
  add-on once, between discs).
- Warns a week before MakeMKV's key expires, and says clearly when it has (also a MakeMKV key sensor).
- Save disc report, for a disc whose titles were picked wrong.
- Kodi is told to rescan after a rip, like Jellyfin, Plex and Emby; a Test button asks them all.
- The phone notification blueprint lets you choose which notifications to send, and a page to open on tap.
- A film whose name has a library film's name in the middle ("The LEGO Batman Movie", "Batman") is no longer taken for
  that film; with a series or studio name in front ("Disney's Frozen") it is asked about. A film with a different
  year, also the year of the film inside a folder named without one, is a different film. A drive unplugged and
  plugged in again restarts the add-on again.
