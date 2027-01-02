# Changelog

## Unreleased

- A copy moved while it was being copied to the library (a folder moved under a genre folder) no longer crashes
  the pass: the copy is found where it went, checked and finished there, or the copy counts as failed with the
  staging file kept. Any error that stops a pass is now recorded for the disc ("Stopped by an error"), so the next
  poll doesn't rip it all over again; putting it back tries once more, and after two errors only Rip again does.
- Next step says "Recovering a damaged disc (tier N of 4)…" through the recovery tiers, and
  `state/next-step.json` is written while a rip runs (it was written only when a pass ended).
- A MakeMKV attempt with no progress for 20 minutes (`[recovery] stall_minutes`) is stopped, with a "Drive stuck"
  notification, and recovery goes on to its next tier.
- A disc whose film comes in several versions (seamless branching, like Toy Story's three) rips one of them instead
  of asking which is the movie. A title much shorter than the disc's feature, picked by hand, goes to review
  ("too short"), never into the library under the film's name.
- On a disc with several films, picking a film in Home Assistant's Movie title is logged and kept with the disc
  (it was kept only in memory). With one film left, picking it rips it under the disc's own name; before, it still
  waited for a name. The name already in Disc name names that film too. After a film is left out, the question
  says how many are left instead of "2 different films". An option from before the list changed still works.
- New Next step sensor, and the Waiting for you sensor, say what autorip needs from you now and where to give it,
  and change with each answer ("Title 1 picked. Now type its name in Disc name.", "Nothing needed from you…").
  Status has a `waiting` state. The settings pages and the menu-bar app show it too (`state/next-step.json`).
- An upgrade no longer replaces another film of a series: The Two Towers replaced The Fellowship of the Ring
  because they shared a "Lord of The Rings" folder. A matched folder's files count only when they're this film's,
  and the library copy's title tag and length are checked before asking. A new rip goes into an existing folder of
  the same name under a genre folder.
- `state/mqtt_status.json` gets a `seen` time every 5 minutes while connected.
- A disc with several films is ejected once every film is ripped, already in the library or marked not to rip.
  Before, a disc whose last film's copy found a file already in place stayed in the drive. A disc waiting for its
  films' names that's taken out and put back is continued, also when that happens between two polls (it was left
  alone as "handled already").
- Two films on a DVD with the same segment numbers (each title set counts its own) were taken for one film, and
  only the longer was ripped. On a DVD they're now told apart by length, and asked about like any double feature.
  Blu-rays are unchanged, so decoy playlists that use the same clips aren't taken for films.
- On a double or triple feature with decoy playlists, each film's in-order playlist is ripped. Before, the longest
  look-alike was, which could be a scrambled decoy.
- A `FILMS:` line saved for a disc's label is always followed, and every title it names is ripped, also one the
  layout didn't count as a film (a much shorter one). Before, when the disc's layout didn't show two films,
  the disc was ripped as one film with no name (`Movies/.mkv`).
- Volume and disc numbers in short form (`V3-D1`) count: `PERRY-MASON-MOVIE-V3-D1` is no longer held as a possible
  copy of `…-V2-D1`. Names that share a long beginning and then differ ("The Case of the Glass Coffin" / "The Case
  of the Fatal Fashion") aren't near matches, and a `FILMS:` line saved for a disc's label, like a name saved for
  the disc itself, isn't held by a near match.
- A disc stopped for disk space is ripped once there's room, while it's still in the drive, or when it's put back
  in. Before, it was skipped for good, even after space was freed and the disc put back. The notification says
  how much space the staging folder and the library have and need. A disc stopped because the library was offline
  is tried again when it's put back in, and a disc left alone because it was already handled says so in the log.
- An upgrade question no longer outlives its disc. Keep library copy on a disc that's already out closes the
  question at once (before, it waited for the disc to be read again, and the question stayed). A question left
  unanswered closes when the disc is taken out or another goes in, and is asked again when the disc is back.
- A name typed in Disc name goes only to the disc in the drive, or with the drive empty, to the last disc read if it
  waits; before, it could go to a disc from hours earlier that still waited for a name. A notification says which
  disc got the name.
- A double feature taken out between films is marked Films left instead of waiting forever; put back in, the films
  not ripped yet are ripped or asked about again.
- Home Assistant's device for Disc Autorip no longer changes when the computer's name does. With `node_id` blank,
  the id is made once and kept in `state/mqtt_node_id`; an install whose name already changed keeps the device it
  last connected as. Before, a name change (for example after a router's DNS change) made a second device with `_2`
  entities, and every entity of the first showed Unavailable.
- Disc reports also keep MakeMKV's fields for each title and its audio and subtitle tracks in order, with their
  flags and names, for discs whose titles differ only there (a shorts collection's English and French playlists).

## 1.1.0

- A disc with two or more different films (a double feature or collection) no longer has all but the longest
  silently dropped: it asks **Which films are on this disc?** with each film's length, chapters and size. Each film
  you name is ripped and filed on its own; **Don't rip title N** leaves one out. The titles ripped and left are kept
  with the disc, so putting it back in offers what's left.
- A disc of three or more episode-length titles of different lengths (45-60 minutes) is ripped as TV, not taken for a
  film of a similar name in the library, also when it has one longer extra such as a making-of.
- English is made the default audio track when the title has it (Default audio, under Audio and subtitles), even
  when the disc flags a dubbed track as its default.
- A disc whose main program is shorter than 45 minutes (a 22-minute special) is ripped when that title clearly stands
  out, and asks which title it is when it doesn't, instead of being skipped. A disc skipped this way before is looked
  at again when it's put back in.
- A dashboard page (**Dashboard**, at the top of the Disc Autorip page): the rip in progress, discs waiting for you
  with a Rip button for each look-alike title, upgrade questions, recent discs, history and the main switches.
- A disc you named is no longer stopped by a near match to a different library film, and the Disc name box no
  longer falls back to an older disc while another one is in the drive.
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
- The Home Assistant connection no longer drops every 90 seconds during a rip.
- A disc that asks which title is the movie, or needs a name, is answered from Home Assistant: the **Waiting for
  you** sensor says why and lists the look-alike titles (playlist, length, audio, plays in order or not), **Movie
  title** and **Disc name** answer it, the phone notification has Rip title buttons and opens the add-on's page.
  While it waits, it isn't read again every few minutes.
- A film whose name has a library film's name in the middle ("The LEGO Batman Movie", "Batman") is no longer taken for
  that film; with a series or studio name in front ("Disney's Frozen") it is asked about. A film with a different
  year, also the year of the film inside a folder named without one, is a different film. A drive unplugged and
  plugged in again restarts the add-on again.
