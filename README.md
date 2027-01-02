<h1 align="center">disc-autorip</h1>

<p align="center"><strong>Put a DVD or Blu-ray in the drive and walk away: automatic ripping with MakeMKV, damaged-disc recovery, and Home Assistant integration over MQTT.</strong></p>

<p align="center">A project of nDessk</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/github/license/TeebooTed/disc-autorip"></a>
  <a href="https://github.com/TeebooTed/disc-autorip/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/TeebooTed/disc-autorip"></a>
  <a href="https://github.com/TeebooTed/disc-autorip/actions/workflows/test.yml"><img alt="Tests" src="https://github.com/TeebooTed/disc-autorip/actions/workflows/test.yml/badge.svg"></a>
</p>


Put a DVD or Blu-ray in your Mac's drive (or your Linux PC's) and walk away. disc-autorip works out whether the disc is a movie or a TV season, rips it with MakeMKV, and copies it to your library folder or network share. It verifies the copy, ejects the disc, and lets you know it's done.

If a disc is scratched or damaged, it doesn't just give up. It works through up to four recovery steps, from slowing the drive down to imaging the whole disc and salvaging what it can. Anything that needed heavy recovery is set aside for you to spot-check.

![The settings screen](docs/settings.png)

## What it does

- **Movies**: rips the main feature only and saves it as `Movies/Title (Year)/Title (Year).mkv`. It checks your library first and skips movies you already have, unless the disc is better: put in a Blu-ray of a film you have on DVD and it asks whether to upgrade. Discs that hide the film among dozens of look-alike decoy titles are handled, and discs with a theatrical and an extended cut can have both ripped.
- **TV discs**: rips every episode, drops "play all" titles, and losslessly splits titles that hold several episodes at chapter marks. Episodes you've named are filed as `TV Shows/Show/Season 01/Show - S01E05.mkv`. Unnamed discs go to a review folder, or wait in the drive for a name if you prefer.
- **Damaged discs**: a recovery ladder that each title climbs only as far as it needs:
  1. Normal rip, with MakeMKV re-reading bad spots.
  2. The same title again at about 2x drive speed.
  3. A full disc image with GNU ddrescue, with the title ripped from the image.
  4. A salvage pass that ignores read errors and stitches the readable pieces together.
- **Quick or full recovery**: one switch, in the menu bar or at the top of the settings screen. See [Quick and full recovery](#quick-and-full-recovery).
- **Safe copies**: files are written as `.partial`, resumed after network hiccups, size- and content-checked, and only then renamed. Nothing in your library is overwritten or deleted. An upgrade you said yes to moves the old file aside, and it stays there until you delete it. Leftover staging copies can be cleared later with **Clear Staged Copies**, which deletes a staged file only when the library copy exists and matches by size and SHA-256.
- **Locked screen**: a small helper keeps macOS from ejecting the disc while the screen is locked.
- **Progress**: the settings screen shows what's being ripped, which recovery tier it's on, how far along it is and roughly how long is left, with an Eject button for when it's done.
- **Dashboard**: a status page (**Dashboard**, at the top of the settings screen) with the rip in progress, discs waiting for you with their look-alike titles and a Rip button for each, upgrade questions, recent discs and history, and the main switches. It works on a phone too, and needs no internet connection.
- **Notifications**: a Mac notification, a sound, and/or a Home Assistant push to your phone.
- **Menu-bar app** (optional): status and progress in the menu bar, pause, eject, and notifications that come from "Disc Autorip".
- **Languages**: keep only the audio and subtitle languages you want, which saves a lot of space on Blu-rays.
- **Episode titles** (optional): with a free TMDB key, episodes are named `Show - S01E05 - Episode Title.mkv`, and you're warned when a disc's numbering doesn't fit the season. The same key finds the year for a movie disc.
- **Box sets**: name disc 1 of a set and the rest number themselves.
- **Overnight upkeep** (optional): checks your library for silent file damage, compresses large rips to HEVC, and can keep a full backup of each disc.
- **Your media server**: Jellyfin, Plex, Emby and Kodi are told to scan as soon as a rip lands.
- **MakeMKV's key**: you're told when the free beta key has expired, and on Linux, in Docker and in the Home Assistant add-on, a week before it does.
- **History**: every disc, what happened to it and where its files went, plus a check for missing episodes in each season.
- **Quiet hours**: no sounds overnight, and the slow recovery steps can wait until then too.
- Runs on **macOS** and **Linux**.

## Requirements

On a Mac, with the app (the easy way):

- macOS 13 or newer on Apple silicon or Intel, with an optical drive. External USB Blu-ray drives work; see [Drives](docs/drives.md) for 4K discs and drives others have reported.
- [MakeMKV](https://www.makemkv.com/download/). It has its own license, so it isn't bundled, and Homebrew's MakeMKV package is disabled, so download it from the MakeMKV site and drag it to Applications. Register it in the app; a free beta key is posted on the MakeMKV forum.
- Optional: the [MKVToolNix app](https://mkvtoolnix.download/downloads.html#macosx), to split TV titles that hold several episodes. Drag it into Applications; disc-autorip finds it there. Without it, such titles are kept whole and go to the review folder.
- Optional: [FFmpeg](https://ffmpeg.org/download.html#build-mac), for recovery tier 4. Download the `ffmpeg` program and put it in the tools folder (the setup list has a button that opens it). Without it, tier 4 is skipped.

The app brings its own Python, GNU ddrescue (recovery tier 3) and the `hold_disc` helper. If you have [Homebrew](https://brew.sh), the setup list can install MKVToolNix and FFmpeg with it instead, but you don't need it.

On a Mac with Homebrew or a clone of this repository instead:

- Python 3.10 or newer. The Homebrew Python is easiest: `brew install python`. Only the standard library is used.
- MakeMKV, as above.
- [Homebrew](https://brew.sh) packages: `mkvtoolnix` (TV episode splitting), `ddrescue` (recovery tier 3) and `ffmpeg` (recovery tier 4). They're listed in the [`Brewfile`](Brewfile), so `brew bundle` installs them all at once. The settings screen can also install them one at a time.
- Apple's command-line tools (`xcode-select --install`), to build the small `hold_disc` helper and the menu-bar app.

On Linux (tested on Ubuntu and Debian; other distributions need the same tools):

- An optical drive (`/dev/sr0`), and Python 3.10 or newer.
- MakeMKV for Linux, built from `makemkv-oss` and `makemkv-bin` as described in the [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?f=3&t=224), or from your distribution's packages.
- `sudo apt install mkvtoolnix gddrescue ffmpeg libsecret-tools libnotify-bin udisks2 eject faketime`. The setup check names any that are missing. `faketime` is only for the warning a week before MakeMKV's key expires.
- To read a damaged disc directly (recovery tier 3), your user has to be in the drive's group, usually `cdrom`: `sudo usermod -aG cdrom $USER`, then log out and back in.

## Install

### The app (Mac)

1. Download `disc-autorip-<version>-arm64.dmg` (Apple silicon) or `-x86_64.dmg` (Intel) from the [Releases](../../releases) page.
2. Open it and drag **disc-autorip** to Applications.
3. Open **disc-autorip** from Applications. A disc icon appears in the menu bar and the settings screen opens in your browser. (If you open it straight from the disk image, it offers to move itself to Applications first. The background job can't run from the disk image.)

Work down the **Setup** list on the left until everything is ready:

1. Install MakeMKV (there's a download link) and, if you like, the optional tools.
2. Under **Where rips go**, choose a folder on this Mac or an external drive, or enter a network share. For a share, type its password and choose **Save to keychain**. disc-autorip connects right away, so if macOS asks about the password you can answer while you're there. If Finder already saved a password for the share, you're asked whether to replace it: a replaced one is set up so macOS can connect without asking, while a kept one may make macOS ask once more. Passwords and tokens are stored in your login keychain, never in a file.
3. Choose your notifications.
4. Choose **Check permissions** (see below) and allow what macOS asks for.
5. Choose **Install background job**. From then on, inserting a disc starts a rip.

You can close the settings screen; ripping carries on in the background, and the app stays in the menu bar (see [The menu-bar app](#the-menu-bar-app)). Choose **Open Settings…** there, or open disc-autorip again, to change settings or name a disc. The app adds itself to your login items on first launch, so notifications keep coming from it after a restart; turn that off with **Open at Login**.

Your settings, disc names and logs are kept in `~/Library/Application Support/disc-autorip`. If you used a source install in `~/disc-autorip` before, the app uses that folder instead, so nothing is lost. Choose **Reinstall** next to **Background job** once, so the job runs from the app.

Then choose **Run self-test**. It tries each part for real without needing a disc. MakeMKV lists your drive, the helper tools start, a throwaway keychain item is saved and read back, a small file is written to each library folder and deleted, and you get one test notification. It also checks that the background job points at this copy of disc-autorip.

Tip: try **Practice mode** first. It plans every step and logs it, but rips and copies nothing.

### macOS permissions

The background job runs while nobody is at the Mac, and a macOS privacy prompt that nobody answers counts as "no". So the **Privacy permissions** step does now what the job will do later, while you're there to answer:

- **Local Network**: reaching your network share, Home Assistant, Jellyfin, Plex and Emby. Without it you get "No route to host".
- **Removable volumes** and **network volumes**: the disc, an external library drive, the network share.
- **Full Disk Access** is optional. Turn it on only if macOS keeps blocking a folder after you allowed it.

With Homebrew or a clone there's no app for macOS to grant this to, and a Python run by the background job can be kept off the local network however you answer. So on those installs the background job runs through small `/bin/sh` helpers (Dale's fix, from the M1): Home Assistant pushes are queued for a sender that delivers them with `/usr/bin/curl`, and the Home Assistant (MQTT) bridge connects through `/usr/bin/nc`. Apple's own tools aren't blocked. The helpers are copied to `bin/` in the data folder, and reinstalling the background job keeps them. `[agent] network_helper = false` turns this off.

If a prompt appeared, choose **Allow** and then **Check again**. For anything still blocked, the step has a button that opens the right page of System Settings. macOS remembers these permissions for disc-autorip.app, so they survive updates of the app.

### Homebrew or a clone (Mac), and Linux

With Homebrew, which also installs Python, MKVToolNix, ddrescue and FFmpeg and builds the helper:

```sh
brew install <you>/tap/disc-autorip
disc-autorip --settings
```

Or from a clone of this repository:

```sh
git clone https://github.com/TeebooTed/disc-autorip.git ~/disc-autorip
cd ~/disc-autorip
brew bundle                      # Python, MKVToolNix, ddrescue, FFmpeg
python3 autorip.py --settings
```

On Linux:

```sh
git clone https://github.com/TeebooTed/disc-autorip.git ~/disc-autorip
cd ~/disc-autorip
python3 autorip.py --settings
```

Either way, install MakeMKV yourself (see Requirements). The commands below are written as `python3 autorip.py`; with Homebrew, use `disc-autorip` instead. (disc-autorip.app has no command for you to run; everything is in its menu and the settings screen.)

A Homebrew install keeps your settings, state and logs in `~/Library/Application Support/disc-autorip`, so they survive upgrades. A clone keeps them in its own folder. Set `DISC_AUTORIP_HOME` to use a different folder.

The settings screen opens in your browser. Work down the **Setup** list as above, with two extra steps on a Mac: build the `hold_disc` helper, and optionally choose **Build app** to add the menu-bar app (see below). On Linux, passwords and tokens go in your desktop keyring.

The background job is written for wherever you put disc-autorip, and runs Homebrew's `python3` link (not a versioned path, so `brew upgrade` doesn't break it). On a Mac, privacy permissions then belong to that Python, and permission checks run from Terminal are granted to Terminal instead, so the app is the more reliable choice for unattended use.

Then choose **Run self-test** (or run `python3 autorip.py --selftest`).

## Naming TV discs

autorip only files episodes into your library when it knows the show, the season and the first episode on the disc. Otherwise they go to the review folder, so you can rename them yourself.

To name a disc, open disc-autorip and pick it under **Name a disc**, or choose **Read the disc in the drive**. Enter the show, season and first episode, and choose **Save disc name**. If you leave the first episode empty, numbering continues from the previous disc of that season. Turn on **Rip this disc again now** to re-rip a disc that already went to review.

Two optional fields cover the cases autorip can't guess:

- **Folder name**, when your library names the show's folder differently from its files. With the show `Inuyasha (2000)` and the folder `Inuyasha`, episodes are saved as `TV Shows/Inuyasha/Season 02/Inuyasha (2000) - S02E14.mkv`.
- **Episodes on this disc**, when autorip counts them wrong, typically because several episodes are stored as one long title. The long title is then split into that many episodes at chapter marks (or kept whole and sent to review if its chapters don't divide evenly), and the episode numbers move on by that many. Titles autorip already counts as single episodes stay single, and the extra episodes are shared out over the long titles by length: 23, 23 and 46 minute titles with 5 entered become 1, 1 and 3.

If you'd rather not rip unnamed TV discs at all, set **When a TV disc has no name yet** to **Wait for a name**. The disc stays in the drive and you get a notification asking you to name it.

A name saved from **Recent discs** applies to that exact disc, so discs that share a vague label like `DVD_VIDEO` or `DISC1` can each have their own name. Turn off **Only this disc** to name every disc with the same label at once, which is handy for box sets that label each disc clearly.

When you re-rip a disc that went to the review folder, you can have its earlier review copies deleted. Nothing is deleted at that point: autorip waits until the new rip is safely in the library, and if the re-rip fails, the old copies stay.

### Box sets

Discs in a set are often labelled `SHOW_S1_D1`, `SHOW_S1_D2` and so on. When you name one of them, leave **Use this name for the rest of the set too** on and the others take the same show and season. Each disc continues the numbering from the one before it, so disc 3 starts where disc 2 ended. If discs arrive out of order, autorip numbers them from the disc numbers on their labels and tells you if it had to guess.

### Movie discs

Most movie discs need no name: autorip uses the disc's name, or looks it up on TMDB when a key is saved, and checks the year. When that isn't enough, name the disc the same way as a TV disc. The form also lets you:

- **Which title on the disc is the movie**, for when a disc hides the film among many look-alike titles. autorip already tries to find the real one by its playback order; if it isn't sure, it asks. The disc stays in the drive (and isn't read again) until you pick one: at the top of the settings screen, which lists each title's playlist, length, audio languages and whether it plays in order, from the notification on your phone, or with **Movie title** in Home Assistant.
- **Versions of the film**, for when a disc has a theatrical and an extended cut. They're saved side by side as `Title (Year) {edition-Extended}.mkv` for Plex, or `Title (Year) - Extended.mkv` for Jellyfin, which you choose under **Telling movies from TV**.

**Double features and collections.** A disc with two or more different films, such as *The Emperor's New Groove* and *Kronk's New Groove* on one Blu-ray, is told apart from a disc with several versions of one film by its titles' segment maps: versions share most of their segments, different films share none (a shared studio logo doesn't count). Every film on it is at least **Shortest movie** long and at least 60% as long as the longest. Such a disc waits in the drive and asks **Which films are on this disc?**, listing each film's title number, length, chapters and size. Name each film, at the top of the settings screen, on the dashboard or in Home Assistant, and it's ripped and filed on its own as `Title (Year)/Title (Year).mkv`; or choose **Don't rip** for one you don't want. Films named before the disc goes in are ripped one after another without asking; the names are saved as `FILMS: 0=The Emperor's New Groove (2000) | 1=Kronk's New Groove (2005)`. The disc is ejected once every film on it is ripped, already in the library or marked **Don't rip**, however the last one ended, and the log says so; taken out before then, it's marked **Films left**, and put back in, the films not ripped yet are ripped or asked about again. Which titles were ripped, and which were left, is kept with the disc in `processed.json`, so a disc put back in later offers the films it hasn't ripped. On a DVD, two films can have the same segment numbers (each title set counts its own), so there they're also told apart by length. Only on a DVD: on a Blu-ray the numbers are clips shared by the whole disc, and a decoy playlist can use the same clips in the same order, cut a few seconds differently. Three or more films work the same way, on a DVD or a Blu-ray, and where a film has decoy playlists, the one that plays its pieces in order is ripped. A `FILMS:` line saved for a disc, by its label or its fingerprint, is always followed, even when the layout can't tell the films apart or doesn't count one of them (a film much shorter than the others); a line naming titles the disc doesn't have asks for a name instead. A label is only as good as the studio's: some sets reuse labels across volumes, so check the names on the first disc of each volume, or name each disc as it goes in (that name is saved for the disc itself). To rip only the longest film without asking, as before 1.1.0, choose **Rip the longest only** under **Telling movies from TV** (`multiple_films = longest`).

A disc of three or more episode-length titles (15 to 75 minutes) that share no segments, such as *The Dark Crystal: Age of Resistance* with 45 to 60 minute episodes, is TV even when the label doesn't say so and the episodes differ in length; it isn't taken for a film of a similar name in your library. That holds with one longer title besides them, like that show's second disc with an 83-minute making-of, when the episodes are each at least half its length and together at least twice it; the longer title is left as an extra. A film with featurettes, which are a fraction of its length, stays a film.

**Short features.** A title shorter than **Shortest movie** (45 minutes, under **Telling movies from TV**) is normally an extra. On a disc with no title that long and no episodes, such as a 22-minute LEGO or holiday special, the longest title is ripped as the movie when it is at least **Shortest short feature** (15 minutes) and clearly the main program: half again as long as every other title and twice its size. If no title clearly is, the disc waits and asks which title is the movie, as above. A disc with nothing that long isn't ripped; to rip its longest title anyway, name it. A disc skipped by an earlier version is looked at again when you put it back in.

Names are saved in `overrides.tsv`, one disc per line, which you can also edit by hand. See `overrides.example.tsv`.

Sequel numbers count: `HARRYPOTTER3` is never taken for `Harry Potter 2`, `Gremlins_2` is not `Gremlins`, and `The Godfather Part II` is not `The Godfather`, even though the names are nearly the same. A number after Part, Episode, Chapter or Vol is a sequel number, in digits or roman numerals (`Part II` and `Part 2` are the same film), and so is a number at the end of a name, including digits stuck to the last word and II to IX. An Episode number against a library entry that is just the series name (`Star Wars Episode IV` and `Star Wars (1977)`) is asked about: the first film of a series is often not Episode 1, so autorip neither rips a second copy nor offers it as an upgrade. When you name such a disc, use the film's own title without the series name and episode number (`The Empire Strikes Back`, not `Star Wars Episode V The Empire Strikes Back`, which would be unsure again), or the library entry's name (`Star Wars (1977)`) if it is that film; then the upgrade question follows when the disc is better. A number that might be part of the title, such as a year (`Blade Runner 2049` next to `Blade Runner`) or `Ocean's 11` next to `Ocean's`, isn't guessed at: the disc waits for a name, and the notification lists the library entries it nearly matched.

Some labels name the series and a number but not the film: `HARRYPOTTER3` is Prisoner of Azkaban. When your library names that series' films by title (`Harry Potter and the Prisoner of Azkaban`) and nothing matches the label, the disc waits in the drive for a name instead of being ripped as a new film called "Harrypotter3"; the notification lists the films of that series it found. A series your library names by number (`Toy Story`, `Toy Story 2`) is ripped as usual. A label that names neither the film nor a series in your library can't be told apart from a new film: name such discs (or add a line to `overrides.tsv`) before or after ripping.

### Upgrading a DVD copy

When a movie disc is a film you already have, autorip checks both copies' quality: the library file with ffprobe (it comes with FFmpeg) and the disc from MakeMKV's information about its main title. If the disc is clearly better (a DVD in the library and a Blu-ray or 4K disc in the drive, or a Blu-ray in the library and a 4K disc), it asks you instead of ejecting the disc:

> Prisoner of Azkaban is in the library as a DVD (720x480, 6.3 GB). This disc is a Blu-ray (1080p). Upgrade?

The same question comes up when the disc only nearly matches a film in the library (say the library copy is `HARRY POTTER PRISONER OF AZKABAN` and the disc's name has "and the" in it). The question then names the library entry, and you can say it's a different film instead.

You can answer in any of these places. None of them needs Home Assistant or the terminal:

- **Upgrade** or **Keep Library Copy** on the notification from the menu-bar app;
- **Waiting for your answer** at the top of the settings screen, which the menu-bar menu also links to;
- `python3 autorip.py --answer FP upgrade` (or `keep`).

What each answer does:

- **Upgrade**: the main feature is ripped and checked as usual, then saved in the film's folder under the library file's name, so your media server keeps the entry and its artwork. Before that, the old file is moved to `_autorip-review/replaced/` in your Movies folder, which the library check and media servers skip. If the copy fails, the old file is put back. The old file is never deleted by autorip: once the new copy plays, choose **It plays fine: delete the old copy** in the settings screen, or delete it yourself.
- **Keep the library copy**: the disc is ejected and isn't asked about again. Answered after the disc is already out, the question is simply closed.
- If the upgrade is set aside (quick mode, a retry, slow recovery saved for the night) or stops (a failed copy, the library offline), your answer is kept: the later run, or **Rip again**, still replaces the old copy without asking again.
- **No answer**: the disc stays in the drive and the question stays open. If you take the disc out (or put another one in), the question closes, and you're asked again the next time the disc goes in. An **Upgrade** answered after the disc is out is done when it's back in. The question and your answer are saved in `state/processed.json`, so restarting the Mac loses neither.

A film that comes in several versions on the disc (seamless branching: the same segments in the same order, with different short inserts such as language title cards) is ripped without asking which is the movie; decoy playlists, which play the segments out of order, still ask. A title picked by hand that is much shorter than the disc's feature goes to `_autorip-review/too short/`, never into the library under the film's name. An upgrade replaces only a file that is this film's copy. In a folder that holds a series ("Lord of The Rings" with *The Fellowship of the Ring (2001).mp4* in it), a file named for another film of the series is never taken for this one, and before asking, autorip checks the library file's title tag and length against the disc (more than 10 minutes and 10% apart: not asked). A new rip of a film whose folder already exists under a genre folder (`Movies/Action & Adventure/Title (Year)/`) goes into that folder. A disc with read errors that needed recovery is never used to replace a good copy: its rip goes to the review folder and the library copy stays. To turn the question off, so a better disc is treated as already in the library, switch off **Ask before upgrading a DVD copy** under **Telling movies from TV** (`[movies] ask_to_upgrade = false`). A 720p library copy counts as HD, the same as a Blu-ray.

### Episode titles from TMDB

This is optional. Get a free API key at [themoviedb.org](https://www.themoviedb.org/settings/api). In the settings screen, open **Episode titles from TMDB**, turn it on, and save the key; it's stored in your keychain. Then:

- **Find on TMDB** next to the show name links the disc to the right show, including the year.
- The form shows how many episodes the season has and the title of the first episode on the disc, and warns when the numbers don't fit.
- Episodes are named `Show - S01E05 - Episode Title.mkv`. Turn off **Add episode titles to file names** if you prefer plain `S01E05`.

If TMDB can't be reached, or a show name matches more than one show and you haven't linked it, the rip goes ahead without titles.

## Audio and subtitles

By default every audio and subtitle track is kept. Under **Audio and subtitles**, list the audio languages you want as three-letter codes such as `eng, jpn`, and choose all, some or no subtitles. MakeMKV then drops the rest while it rips, so there's no extra time or disk space.

**Shown by default** sets which subtitle track a player turns on by itself: as the disc has it, forced subtitles only (for foreign-language scenes), the first subtitle track, or none. The first language in your audio list becomes the default audio track. With no audio languages listed, English (**Default audio**, `default_audio = eng`) becomes the default when the title has it: its main track (the most channels, not a commentary or audio description), even when the disc flags a dubbed track as its default. Clear **Default audio** to leave the disc's own default. These are changed in the finished file with `mkvpropedit`, which takes a second.

There are three safeguards. Tracks with no language tag, including the video, are always kept. A title with none of your audio languages keeps all its audio. And autorip checks every filtered rip for video and audio, ripping it again with every track if either is missing.

## The menu-bar app

disc-autorip.app is the menu-bar app. With Homebrew or a clone, `python3 autorip.py --build-app` (or **Build app** in Setup) compiles the same app into `~/Applications/Disc Autorip.app` and opens it. That needs Apple's command-line tools, which include the Swift compiler, and the result is signed for your Mac only.

- The disc icon shows what's happening, with the percentage while ripping, and "Quick" next to it in quick mode.
- The menu has **Rip Discs Automatically** (pause and resume), **Eject Disc**, the **Quick** / **Full Recovery** switch, **Open Settings…**, **Run Self-Test**, **Show Log** and **Open at Login**.
- While it's running, notifications come from Disc Autorip instead of Script Editor, and the app sends the Home Assistant push itself. macOS asks once whether Disc Autorip may use your local network; allow it. That avoids the "No route to host" errors background Python can hit.

Notifications from the app have buttons. **Name this disc** opens the settings screen at that disc, **Rip again** puts a failed disc back in the queue, **Show in Finder** opens the folder of a finished rip, and **Upgrade** / **Keep Library Copy** answer an [upgrade question](#upgrading-a-dvd-copy). While a question is open, the menu shows it at the top. The menu also shows **Update available** when a newer release is out.

With Homebrew or a clone the app is optional, and macOS only. Without it, autorip sends notifications itself as before. Rebuild it after moving disc-autorip to another folder.

## Quick and full recovery

Recovery can take hours, so there are two modes:

- **Full recovery (I'm away)**: every tier you've turned on in the ladder. This is the default.
- **Quick (I'm here)**: tier 1 only, with fewer re-reads per bad spot (3 instead of 20, set under tier 1). Titles that read cleanly are saved as usual. If any title has read errors, the disc is ejected and goes on the **Needs recovery** list in the settings screen. It is not marked as finished. A failure that isn't a read error (an expired MakeMKV key, a drive problem) isn't set aside, since recovery can't fix it. The disc is ejected and you get a "Rip failed" notification with the reason. Fix the cause and put the disc back in: only the titles that failed are tried again. (A disc that didn't eject isn't retried until it has been taken out and put back.)

To finish a disc from the list, switch to **Full recovery** and put it back in. autorip rips only the titles that failed, starting at tier 2 since tier 1 has already been tried. (With **Save tiers 3 and 4 for the night** on, those tiers still wait for the night window.) TV episodes keep the numbers they were given the first time. If you put a listed disc back in while still in quick mode, it's ejected again with a reminder to switch.

Switch from the disc icon in the menu bar, from the top of the settings screen, or with `autorip.py --mode quick` / `--mode full`. Switching is allowed during a rip and applies from the next disc. Your tier settings are kept for full mode.

If a disc comes back for recovery but stops before ripping (library offline, out of space, waiting for a name), or a recovered movie rips but doesn't copy, it stays on the list with a **Try again** button. For a movie whose copy failed, Try again copies the file kept in staging instead of ripping again. TV discs don't reuse staging files yet: if an episode rips but doesn't copy, the disc counts as done ("Some episodes failed"), and the rip stays in the staging folder for you to copy by hand. **Forget** removes it from the list, and the disc is then ripped from the start the next time it goes in.

## Recovery and administrator access

Tier 3 reads the drive directly, and macOS usually only allows that with your administrator password. When a disc reaches tier 3, autorip shows the standard macOS password prompt. If you approve, the current user can read *that disc* until it's ejected, and nothing else changes. If you decline, or nobody is there to answer within two minutes, tier 3 is skipped and you get a notification saying so. You can turn the prompt off in the ladder.

On Linux there's no password prompt: tier 3 works when your user is in the drive's group (see Requirements), and the setup check tells you if it isn't.

Tiers 3 and 4 can take hours. Turn on **Save tiers 3 and 4 for the night** and a damaged disc gets everything it can from the quick tiers right away; the rest waits for the overnight window (00:30 to 06:30 unless you change it). The disc stays in the drive, you get a notification saying so, and the slow work starts on its own at night. Only the unfinished titles are done then: the deferred ones go straight to tier 3, any that failed for another reason (a copy that didn't verify, say) are tried again, and titles already saved, such as the other edition of a movie, aren't touched. A TV disc keeps its episode numbers in the meantime.

A damaged Blu-ray needs about 45 GB of free space for its disc image, on top of the rip itself. Images are kept, not deleted, whenever anything on the disc didn't rip cleanly, so you can try again by hand.

Tier 4 output can have a glitch, a frozen frame or a few missing seconds near the damage, so it always goes to `_autorip-review/recovered/` with "(recovered tier 4)" in its name.

## Media servers

Under **Where rips go**, **Tell Plex, Emby or Kodi about new rips** takes the server's address and a token (saved in the keychain; for Kodi, its web server's user and password). After each disc, autorip asks the server to scan its libraries, so new rips show up straight away. **Test** asks them all now and says what each answered. Jellyfin works the same way and has its own setting.

Kodi scans its own video sources, so one of them has to be the library folder, and **Allow remote control via HTTP** has to be on (Kodi's Settings, Services, Control).

## Home Assistant

**Home Assistant**, in the settings screen, connects Disc Autorip to Home Assistant through MQTT. It then shows up as a device with its status, the disc, stage, progress and time left, switches for **Rip discs automatically** and **Practice mode**, the recovery mode, **Eject**, **Upgrade** and **Keep library copy** buttons, and events for each finished disc and each notification, for your own automations. A blueprint sends notifications to your phone with buttons, so an upgrade question can be answered, or a disc queued to rip again, from the lock screen.

[![Open your Home Assistant instance and show the blueprint import dialog with a specific blueprint pre-filled.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FTeebooTed%2Fdisc-autorip%2Fblob%2Fmain%2Fpackaging%2Fhome-assistant%2Fdisc_autorip_notifications.yaml)

It needs an MQTT broker; on Home Assistant OS that's the Mosquitto add-on. [docs/home-assistant.md](docs/home-assistant.md) walks through the whole setup, and has a [dashboard card](packaging/home-assistant/dashboard_card.yaml) to paste in. New versions of disc-autorip show in Home Assistant's update list (Settings, Updates), and a **MakeMKV key** sensor says when the key runs out.

## Overnight upkeep

These run while the drive is idle in the upkeep window (01:00 to 06:00 unless you change it), and stop when a disc goes in.

- **Check files for silent damage.** A checksum is taken as each file is copied, and every file is re-read every 30 days. If one has changed, you get a notification. It covers files autorip copies; files already in your library before then aren't tracked.
- **Compress large rips to HEVC.** Rips over 8 GB are re-encoded with the Mac's hardware encoder (`libx265` on Linux). The original is replaced only after the new file is checked: same length, video and audio present, smaller than the original, copied back and verified. Off by default.
- **Also keep a full backup of each disc.** A decrypted copy of the whole disc, menus and extras included, saved in `_disc-archive` in your library right after the rip. A Blu-ray backup is the size of the disc. Off by default.

## History and missing episodes

**History** lists every disc: when it was ripped, what happened, which recovery tiers it needed, and where each file went. It's searchable, and kept in `state/history.jsonl`.

**Check seasons** looks through your TV library and lists seasons with episodes missing. For shows linked to TMDB it knows how many episodes a season should have; otherwise it reports gaps in the numbering. From the command line: `python3 autorip.py --coverage`.

## Quiet hours

With **Quiet hours** on, notifications still arrive between the times you set, but without a sound, and Home Assistant pushes are sent as passive notifications.

## Updates

Once a day, autorip asks GitHub whether a newer release is out, and the settings screen shows a link if there is. Nothing is downloaded. Turn it off with `python3 autorip.py --set updates.check=false`.

## Linux

The ripper, the settings screen and every feature above work the same way on Linux, with these differences:

- The background job is a systemd user timer (`~/.config/systemd/user/`) that looks for a disc every 60 seconds. To keep it running when nobody is logged in, run `loginctl enable-linger $USER` once.
- Passwords and tokens go in your desktop keyring through `secret-tool`. On a machine with no desktop session, use a folder for the library (a share mounted through `/etc/fstab` works) and leave Home Assistant off, or set up a keyring yourself.
- A network share is mounted with GVfs (`gio mount`), the same way the file manager does it.
- Notifications use `notify-send`. There's no menu-bar app, and `hold_disc` isn't needed because a locked Linux desktop doesn't eject discs.
- If you have more than one drive, choose it under **Telling movies from TV**, **More**, **Drive device**.

## Command line

From a source install (the app runs the same script with its own Python):

```sh
python3 autorip.py --settings          # the settings screen
python3 autorip.py --check             # what's installed and configured
python3 autorip.py --selftest          # try every part for real, no disc needed (--no-notify to skip the test notification)
python3 autorip.py --diagnostics       # a zip for bug reports, with personal details replaced
python3 autorip.py --disc-report       # how the last disc's titles looked and what was picked (or --disc-report FP)
python3 autorip.py --install-agent     # install or reinstall the background job
python3 autorip.py --uninstall-agent   # remove it
python3 autorip.py --build-hold        # build the hold_disc helper
python3 autorip.py --eject             # eject the disc (not while ripping)
python3 autorip.py --clear-staged-copies          # delete leftover staging copies whose library files are verified
python3 autorip.py --clear-staged-copies --dry-run  # preview that cleanup; delete nothing
python3 autorip.py --build-app         # build and open the menu-bar app
python3 autorip.py --set general.enabled=false   # change a setting (same checks as the settings screen)
python3 autorip.py --coverage          # seasons with missing episodes (--json for a list)
python3 autorip.py --requeue FP        # rip a disc again (FP from the history); add --cleanup to drop its old review copies,
                                       # or --forget to start a set-aside disc over instead of resuming recovery
python3 autorip.py --answer FP upgrade # answer an upgrade question (or keep)
python3 autorip.py --mqtt-test         # try connecting to the Home Assistant MQTT broker
python3 autorip.py --mqtt              # the Home Assistant bridge (started for you when MQTT is on)
python3 autorip.py --maintenance       # one upkeep pass now (only inside the upkeep window; normally started for you)
python3 autorip.py --version
python3 autorip.py --check-permissions # trigger and check macOS privacy permissions
python3 autorip.py --test-library      # connect to the library folder or share now
python3 autorip.py --mode quick        # or full: switch recovery mode (from the next disc)
python3 autorip.py --get-mode          # print the recovery mode
python3 autorip.py --live-once         # one supervised rip of the disc in the drive, ignoring Practice mode
python3 autorip.py --parse-info FILE   # how a disc would be classified, from saved `makemkvcon -r info` output
tail -f logs/autorip.log               # watch what it's doing
```

Installing, reinstalling or removing the background job, changing its settings, changing MakeMKV's retry count, checking permissions and testing the library connection are refused while a rip is running, because they would interrupt it or touch the share mid-copy. Try again when it finishes. If a save can't be applied, config.ini is left as it was.

The helper that keeps discs in the drive also blocks the keyboard's eject key. To eject a disc yourself, use **Eject disc** at the top of the settings screen, or:

```sh
python3 autorip.py --eject             # refuses while a rip is running
```

## Files

| Path | What it is |
|---|---|
| `autorip.py` | The command. The background job runs it each time a volume mounts, and every 60 seconds for discs that don't mount. |
| `disc_autorip/` | The ripper itself, one module per job. See "Working on the code". |
| `autorip_settings.py`, `ui/` | The settings screen and the dashboard: local web pages served only to this Mac. |
| `config.ini` | Your settings, created from `config.example.ini` the first time you save. This and the rows below live in the data folder. |
| `overrides.tsv` | Your disc names. |
| `tools/hold_disc.c` | The helper that keeps a disc in the drive while the screen is locked. |
| `app/main.swift` | The menu-bar app: disc-autorip.app, and what `--build-app` builds. |
| `packaging/macos/` | The script that builds, signs and notarizes disc-autorip.app as a `.dmg`, with its Info.plist and icon. |
| `packaging/home-assistant/` | The Home Assistant blueprint for phone notifications with buttons. |
| `docs/home-assistant.md` | Setting up Home Assistant, step by step. |
| `packaging/homebrew/`, `packaging/release.sh` | The Homebrew formula template and the release script. |
| `state/processed.json` | Discs already handled, so a disc left in the drive isn't ripped twice. If it ever becomes unreadable, a copy is kept as `processed.json.corrupt-<time>` and nothing is ripped until you repair or remove it. |
| `state/history.jsonl` | The rip history. |
| `bin/` | Mac, Homebrew or a clone: the network helpers the background job runs through (`run-trigger.sh`, `ha-sender.sh`, `mqtt-relay.sh`, from `disc_autorip/launchd/`). |
| `state/ha_spool/`, `state/ha_spool_failed/` | Home Assistant pushes waiting for the sender, and ones it couldn't deliver. |
| `state/mqtt_status.json`, `state/ha_outbox/` | The Home Assistant bridge's connection status, and notifications waiting for it. |
| `state/integrity.json`, `state/compress_queue.json` | Checksums and the compression queue for overnight upkeep. |
| `staging/` | Rips in progress, leftover copies waiting to be cleared, and `staging/recovery/` disc images. |
| `logs/` | Everything autorip decided and did, plus full MakeMKV and ddrescue output. |

## Troubleshooting

**Home Assistant says "No route to host" but the address is right.** macOS's Local Network privacy setting is blocking the background job. With disc-autorip.app, run **Check permissions** in the setup list and allow disc-autorip. With Homebrew or a clone, the most reliable fix is the menu-bar app: it sends the push itself, and macOS asks once whether to allow it. Reinstalling the background job (the settings screen, or `--install-agent`) sets up the network helpers, which send the push with `/usr/bin/curl` from outside Python; `logs/autorip.log` then says "sent by the Home Assistant sender". Failed pushes are kept in `state/ha_spool_failed/`.

**A disc wasn't ripped: "not enough disk space."** Ripping needs room for the disc's titles plus **Keep free beyond each rip** (15 GB) in the staging folder, and the titles' size in the library. The notification and `logs/autorip.log` say how much each has and needs. Free some space: the disc stays in the drive and is ripped within a minute or so once there's room, or take it out and put it back. A disc that stopped because the library was offline is tried again when you put it back in. A disc autorip leaves alone because it was already handled says so in the log, with how to rip it again.

**The wrong titles were ripped** (an extra instead of the film, a film taken for TV, or the other way round). Pick the disc under **Name a disc**, choose **Save disc report**, and attach the file to a [Wrong titles picked](../../issues/new?template=wrong_titles.md) issue, saying which titles it should have ripped. The report holds only the disc's title lengths and layout. It becomes a test case, so that disc keeps working in later versions. To get the disc right now, name it as a movie or TV show in the same form.

**Discs stopped ripping, and the log says MakeMKV's key expired.** The free beta key lasts a month or two, and MakeMKV deletes it when it runs out (in our tests, at midnight UTC at the start of the last day of the month the forum names). Paste the current key from the [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?t=1053) into MakeMKV (Help, Register), or into the add-on's options or `MAKEMKV_KEY` in Docker, then put the disc back in. A purchased key never expires.

**A disc isn't picked up again after I fixed something.** Each disc is remembered once it's handled, including failures and "not enough space". Pick it under **Name a disc** and save with **Rip this disc again now** turned on. Or remove its line from `state/processed.json`.

**macOS asks whether NetAuthAgent may use a password.** That's the network share login you saved. Choose Always Allow. Passwords saved in the settings screen already allow it, and saving one connects right away, so this should only come up for a password saved by Finder that you chose to keep.

**"Disc history" is red in the setup list.** `state/processed.json` can't be read. Nothing is ripped until it's fixed, so your history isn't overwritten. Repair the file, or move it away to start fresh (a disc that's still in the drive will then be ripped again). A copy of the broken file is kept next to it.

**Build app says the macOS SDK wasn't found.** The app is compiled with the SDK that `xcrun --show-sdk-path` reports (or `$SDKROOT`, if set). With only the Command Line Tools installed and no Xcode, that comes from `/Library/Developer/CommandLineTools`. If nothing is reported, reinstall the tools with `xcode-select --install`, or run `sudo xcode-select --reset` if they're already there, then build again. Older versions ran `swiftc` without the SDK and failed with "unable to load standard library".

## Docker

A Docker image runs disc-autorip on a home server, a NAS or a Raspberry Pi with a drive plugged in, for Intel/AMD
and ARM. It has MakeMKV and every helper inside, runs the background job itself, and serves the settings screen on
port 8765 behind a password. You give it the drive, your MakeMKV key and a library folder:

```sh
docker run -d --name disc-autorip --restart unless-stopped --device /dev/sr0 --device /dev/sg1 \
  -e PUID=1000 -e PGID=1000 -e MAKEMKV_KEY=... -v disc-autorip-data:/data -v /path/to/library:/library \
  -p 8765:8765 ghcr.io/teebooted/disc-autorip:latest
```

[docs/docker.md](docs/docker.md) covers finding the drive, Compose, a library on a NAS, Home Assistant and
recovery tier 3.

### Home Assistant add-on

On Home Assistant OS (Green, Yellow, and the OS on a Pi or PC) the same image runs as an add-on, with the drive
plugged into Home Assistant itself. It opens from the sidebar, connects to Home Assistant's Mosquitto broker by
itself, and saves rips to Home Assistant's media folder or to a NAS added under **Settings**, **System**,
**Storage**.

[![Add the repository to your Home Assistant.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FTeebooTed%2Fdisc-autorip)

Or add `https://github.com/TeebooTed/disc-autorip` under **Settings**, **Add-ons**, **Add-on store**, the menu,
**Repositories**. Then install **Disc Autorip**; its **Documentation** tab walks through the rest
([packaging/home-assistant/addon/DOCS.md](packaging/home-assistant/addon/DOCS.md)).

## Releasing

Push a tag like `v1.2.0`. The `release` workflow runs the tests, then builds the app for Apple silicon and Intel with `packaging/macos/build.sh`, signs it with your Developer ID, notarizes and staples it, and attaches the `.dmg` files to the GitHub release. It needs these repository secrets: `MACOS_CERT_P12` (base64 of your Developer ID Application certificate as .p12), `MACOS_CERT_PASSWORD`, and an App Store Connect API key as `NOTARY_KEY_P8` (base64 of the .p8), `NOTARY_KEY_ID` and `NOTARY_ISSUER_ID`. To build on your own Mac: `SIGN_IDENTITY="Developer ID Application: …" NOTARY_PROFILE=… packaging/macos/build.sh 1.2.0 arm64`. Without `SIGN_IDENTITY` the build is only ad-hoc signed. Until the signing secrets are added, a tag still makes the release (the Docker image and the add-on don't need them) with a note that the Mac app isn't attached. A tag with a hyphen, like `v1.1.0-rc1`, is made a pre-release, which the update check never offers. macOS ties privacy permissions to that exact build, so run **Check permissions** again after every ad-hoc rebuild.

The add-on's version (`packaging/home-assistant/addon/config.yaml`) must match `__version__` in `disc_autorip/config.py` (the test workflow checks), because Home Assistant pulls the image tagged with the add-on's version. Home Assistant offers the update as soon as the change is on `main`, so push the tag with it: the image is published a few minutes later. To try an add-on change first, push it to a branch with a test version such as `1.1.0-rc1`, tag `v1.1.0-rc1`, and add the repository in Home Assistant as `https://github.com/TeebooTed/disc-autorip#that-branch`. Home Assistant
pulls the image without signing in to GitHub, so the first time an image is published (the rc tag, if you start
with one), make the `disc-autorip` package public before installing: your profile's **Packages** tab, the package,
**Package settings**, **Change visibility**.

The same tag runs the `docker` workflow, which publishes the image for amd64 and arm64 to `ghcr.io/<owner>/disc-autorip` with the version's tags and `latest`. It needs no secrets. After the first one, make the package public in its GitHub package settings (see above).

## Reporting a bug

Choose **Save bug report file** in the settings screen, or run `python3 autorip.py --diagnostics`. You get a zip with your Mac and tool versions, the setup check, your settings and recent logs. Network addresses, user and share names, Home Assistant addresses and device names, tokens and drive serial numbers are replaced with placeholders such as `<ip>` and `<nas.server>`. Disc labels are kept because they're usually what the bug is about. Look it over, then attach it to a [new issue](../../issues/new/choose) along with the self-test output.

## Working on the code

The ripper is the `disc_autorip` package, in roughly the order a disc goes through it:

| Module | What it does |
|---|---|
| `config` | Paths, the data folder, settings, logging, keychain, shared flags |
| `drive` | The optical drive, MakeMKV's drive list, `hold_disc`, eject |
| `detect` | Reading MakeMKV's output, movie or TV, disc names, checking the library |
| `run` | What happens when a disc is inserted: the movie flow, and handing TV discs to `tv` |
| `upgrade` | Comparing a disc with the film's library copy, the upgrade question and its answers, moving the old file aside |
| `tv` | Episodes, play-all detection, lossless splitting, numbering, filing |
| `recovery` | Ripping one title, and the four-tier recovery ladder |
| `tracks`, `tmdb` | Language selection; episode lookup |
| `library` | The library folder or share, hang protection, verified copies, review cleanup |
| `staging` | Leftover staging copies, removed only after a verified size and SHA-256 match in the library |
| `progress`, `notify` | Progress for the screen and app; notifications |
| `history`, `coverage` | The rip history; missing-episode check |
| `mediaservers` | Plex and Emby refreshes |
| `maintenance`, `archive` | Overnight upkeep (checksums, integrity checks, compression); full-disc backups |
| `updates` | The once-a-day release check |
| `homeassistant`, `mqtt` | The Home Assistant bridge (`--mqtt`): MQTT discovery, state, commands, events; a small MQTT 3.1.1 client |
| `host` | The Linux versions of the drive, keyring, notification and background-job calls. Callers branch on `host.LINUX`; `DISC_AUTORIP_PLATFORM` overrides the detection |
| `setup`, `selftest`, `diagnostics`, `app`, `cli` | `--check` and the background job, `--selftest`, `--diagnostics`, the app build and `--set`, the command line |

Modules refer to each other by module name, for example `library.copy_to_nas(...)`, so a test can replace a function in one place. `tests/_support.py` loads a fresh copy of the package against a temporary data folder.

To release, update `__version__` in `disc_autorip/config.py`, commit, and run `packaging/release.sh <version>`. It tags the release, fetches GitHub's source archive, and writes the Homebrew formula into your `homebrew-tap` clone.

## The dashboard's styles

`ui/dashboard.html` uses [Tailwind CSS](https://tailwindcss.com) classes. The styles it needs are built into `ui/dashboard.css`, which is committed, so the app needs no build step or internet connection. After changing classes in the page, rebuild it (needs Node.js and npm; Tailwind is fetched into a temporary folder):

```sh
tools/build-dashboard-css.sh
```

## Tests

```sh
python3 -m unittest discover tests
```

The Linux code is tested against stand-in commands, so both platforms' code runs on either machine. GitHub Actions runs the tests on a Mac and on Ubuntu for every push and pull request ([`.github/workflows/test.yml`](.github/workflows/test.yml)). The workflow also builds and runs `hold_disc`, builds the menu-bar app and checks that it starts and picks up a notification, installs the `Brewfile`, runs the self-test, and checks that the settings screen turns away requests without its token. The Ubuntu job installs the apt packages, runs the setup check, self-test and diagnostics, and checks the systemd unit files. It also installs Mosquitto, so the Home Assistant tests run against a real MQTT broker (they're skipped where Mosquitto isn't installed).

## A note on use

Use disc-autorip for discs you own. Laws on copying discs, and on getting around their copy protection, vary by country.

## License

MIT. See [LICENSE](LICENSE). MakeMKV, MKVToolNix and FFmpeg are separate projects under their own licenses and are not included. The app includes CPython (PSF License) and GNU ddrescue (GPL v2 or later); their licenses, and ddrescue's source code, are in `disc-autorip.app/Contents/Resources/licenses/`.
