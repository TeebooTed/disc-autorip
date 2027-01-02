# Home Assistant

Disc Autorip can show up in Home Assistant as a device, through MQTT. Once it's connected you get:

| Entity | What it is |
|---|---|
| **Status** | `off`, `practice`, `idle`, `waiting` (a disc or an upgrade question waits for you) or `ripping` |
| **Next step** | Always says what autorip needs from you now and where to give it, changing with each answer: "Which films are on this disc? … Title 1 (1h 25m) picked. Now type its name (and year) in Disc name.", then "Nothing needed from you. … its next film is ripped within a minute.", "Nothing needed from you. Ripping: …, 42%, about 50 min left.", and on a damaged disc "Nothing needed from you. Recovering a damaged disc (tier 3 of 4). Imaging the disc: …, 11%, about 2 h left (12 MB unreadable so far)." Good for a wall or tablet dashboard |
| **Disc**, **Stage**, **Progress**, **Time left**, **Recovery tier** | What the running rip is doing |
| **Ripping**, **Disc in drive** | On/off sensors |
| **Last result** | The last disc's result; its attributes hold the name, files and minutes |
| **Upgrade question** | The open "upgrade this film?" question, or `none`; attributes list every open question. **Upgrade** and **Keep library copy** answer the one shown. A question closes when its disc leaves the drive (taken out, or another disc in), and is asked again when the disc is back |
| **Needs recovery**, **Needs attention** | How many discs are waiting; attributes list them, with the reason |
| **Waiting for you** | The disc that waits for a title or a name, with the next step, like `Which title is the movie? Cars: 3 titles look like the movie. Pick the movie's title in Movie title…`, or `none`. Attributes: each look-alike title (playlist, length, audio languages, chapters, size, and whether it plays in order), the library entries a near match was found for, whether it is in the drive, the title picked, the titles left out or ripped, and the next step (`how`) |
| **Movie title** | Pick which title of the waiting disc is the movie. It is saved for that disc and the disc is read again and ripped. For a disc with different films (**Which films are on this disc?**): with more than one film to name, **Name title N** picks the film the next **Disc name** is for (kept with the disc, so a restart doesn't lose it), and **Next step** says so; with one film left, **Rip title N as …** rips it under the disc's own name (its year looked up, and checked against the library as usual). **Don't rip title N** leaves that film out. An option from before the list changed still works, by its title number |
| **Disc name** | Type the waiting disc's name, like `Cars (2006)`: saved for that disc (keeping a title you picked), and the disc is read again and ripped. For a film of a disc with several films, the name is for the film picked in **Movie title**, or the only one left (the name already shown counts too); with more than one left and none picked, a notification asks you to pick first. Sending a movie disc's name unchanged saves nothing and says so. The waiting disc is the one in the drive, or with the drive empty, the last disc read if it waits; never an older one (name those on the settings screen). A notification says which disc got the name |
| **Rip discs automatically**, **Practice mode** | Switches |
| **Recovery mode** | `quick` or `full` |
| **Eject**, **Upgrade**, **Keep library copy**, **Clear staged copies** | Buttons (Upgrade and Keep answer the open question; Clear staged copies removes leftover staging files whose library copies are verified) |
| **Disc finished** | An event for every finished disc: `ripped`, `partial`, `needs_attention`, `needs_recovery`, `deferred`, `skipped` or `failed` |
| **Notification** | An event for every notification: `info`, `attention` or `question` |
| **MakeMKV key** | `ok`, `expiring` (stops within a week; the `expires` attribute has the day), `expired`, `invalid`, `too_old`, `none` (no key) or `unknown` |
| **Disc Autorip** (update) | In **Settings, Updates** when a newer release is out, with a link to it. Not in the add-on, whose updates Home Assistant shows itself |

Notifications can go to your phone with buttons (Upgrade, Keep library copy, Rip again, and Rip title N when a
disc asks which title is the movie), and tapping one answers Disc Autorip. In the add-on, tapping the notification
itself opens Disc Autorip's page, where the waiting disc is at the top. That part is a blueprint, below.

A disc that waits for you stays in the drive and isn't read again until you answer or take it out: Disc Autorip
tells it's the same disc by its size, without spinning it up.

If the computer running it is off or Disc Autorip stops, every entity shows as unavailable within a minute or two.

> **Using the Disc Autorip add-on?** Install the Mosquitto broker (step 1) and Disc Autorip connects to it by
> itself: skip step 2. Steps 3 onwards are the same.

## 1. An MQTT broker in Home Assistant

Skip this if you already have the MQTT integration set up.

On Home Assistant OS (most Home Assistant boxes, Green and Yellow included):

1. **Settings > Add-ons > Add-on store**, find **Mosquitto broker**, choose **Install**, then **Start**. Turn on
   **Start on boot**.
2. Make a user for Disc Autorip: **Settings > People > Users > Add user** (if there's no Users tab, turn on
   **Advanced mode** in your profile first). Name it `disc-autorip`, give it a long password, and turn on
   **Can only log in from the local network**. The Mosquitto add-on accepts Home Assistant users.
3. **Settings > Devices & services**. Home Assistant finds the broker by itself: choose **Configure** on
   **MQTT**, then **Submit**. If it isn't listed, choose **Add integration > MQTT** and accept the defaults.

On Home Assistant Container or Core there are no add-ons: run Mosquitto yourself (for example the
`eclipse-mosquitto` Docker image), with a user and password, then add the **MQTT** integration pointed at it.

## 2. Connect Disc Autorip

In Disc Autorip's settings screen, **Home Assistant** panel:

1. Turn on **Connect to Home Assistant (MQTT)**.
2. **Broker address**: your Home Assistant's address, like `homeassistant.local` or its IP address.
   **Port**: `1883`.
3. **MQTT user**: `disc-autorip`. Type its password and choose **Save to keychain**. (The password is kept in the
   login keychain, or on Linux the desktop keyring, never in `config.ini`.)
4. **Save**, then **Test connection**.

Within a minute the background job starts the bridge, and **Disc Autorip** appears under
**Settings > Devices & services > MQTT**. The settings screen's checks show **Home Assistant (MQTT)** as connected.

Or from the command line:

```bash
python3 autorip.py --set mqtt.enabled=true mqtt.host=homeassistant.local mqtt.username=disc-autorip
```

```bash
security add-generic-password -a disc-autorip -s mqtt-password -w
```

(`-w` with nothing after it asks for the password, so it isn't left in your shell history.) Then:

```bash
python3 autorip.py --mqtt-test
```

**Mac, Homebrew or a clone install:** macOS Local Network privacy can keep a Python run by launchd off the local
network, whatever you allow. So there the bridge gets its own LaunchAgent (`<job label>.mqtt`, installed the
first time the background job runs with MQTT on), which runs `bin/mqtt-relay.sh`: the connection to the broker is
made by Apple's `/usr/bin/nc` (`/usr/bin/openssl` with TLS), and the bridge talks MQTT through it. If the job was
installed before this version, reinstall it once (settings screen, or `--install-agent`).
**Test connection** runs from the settings screen, not the background job, so it can succeed while the
background job is blocked; the check list's **Home Assistant (MQTT)** line shows what the bridge itself sees.
The app install asks for Local Network access as Disc Autorip itself and connects directly.

TLS: turn on **Use TLS** and use port 8883 if your broker has a TLS listener. `tls_insecure = true` in
`config.ini` skips checking the certificate, for a broker with a self-signed one.

## 3. Notifications on your phone, with buttons

[![Open your Home Assistant instance and show the blueprint import dialog with a specific blueprint pre-filled.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FTeebooTed%2Fdisc-autorip%2Fblob%2Fmain%2Fpackaging%2Fhome-assistant%2Fdisc_autorip_notifications.yaml)

1. Install the Home Assistant companion app on your phone and sign in, so it has a notify action
   (**Developer tools > Actions**, search for `notify.mobile_app`).
2. Import the blueprint: **Settings > Automations & scenes > Blueprints > Import blueprint**, and paste the address
   of `packaging/home-assistant/disc_autorip_notifications.yaml` in your copy of the repository (the "Raw" link on
   GitHub). Or copy the file to `blueprints/automation/disc_autorip/` in your Home Assistant config folder and
   reload automations.
3. **Create automation** from it: pick the **Disc Autorip Notification** entity, and type the notify action, like
   `notify.mobile_app_my_phone`. Choose which notifications to send (finished discs, ones that need you,
   questions), and optionally a page to open when one is tapped: a dashboard like `/lovelace/discs`, or the
   add-on's sidebar page (open it and copy the address after the host name).

Now an "Upgrade this film?" question arrives with **Upgrade** and **Keep library copy** buttons, and a disc that
needs recovery with **Rip again**. Tapping one answers Disc Autorip the same way the settings screen does, and is
recorded the same way. During quiet hours notifications arrive without sound (iPhone: passive).

Turn off Disc Autorip's older **Home Assistant (to your phone)** notification switch once this works, or the phone
gets every notification twice.

Notifications only go to Home Assistant when **Tell me when a disc finishes or needs attention** is on and practice
mode is off, the same as the other notification kinds.

## Automation examples

Flash a light when a disc needs you:

```yaml
triggers:
  - trigger: state
    entity_id: event.disc_autorip_disc_finished
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.event_type in ['needs_attention', 'needs_recovery', 'failed'] }}"
actions:
  - action: light.turn_on
    target: {entity_id: light.office}
    data: {flash: long}
```

Announce a finished film:

```yaml
triggers:
  - trigger: state
    entity_id: event.disc_autorip_disc_finished
conditions:
  - "{{ trigger.to_state.attributes.event_type == 'ripped' }}"
actions:
  - action: tts.speak
    target: {entity_id: tts.home_assistant_cloud}
    data:
      media_player_entity_id: media_player.kitchen
      message: "{{ trigger.to_state.attributes.name }} is ready to watch."
```

Stop ripping at bedtime and start again in the morning: use the **Rip discs automatically** switch
(`switch.disc_autorip_rip_discs_automatically`) in a time-triggered automation.

The entity ids above are what Home Assistant usually makes; check yours under the device.

## A dashboard card

[`packaging/home-assistant/dashboard_card.yaml`](../packaging/home-assistant/dashboard_card.yaml) is a card made of
Home Assistant's own cards. It has:

- the status;
- while ripping, a progress gauge with the disc, stage, time left and recovery tier;
- the discs that need a name or recovery, and the open upgrade question with its buttons, shown only when there
  are any;
- the controls.

To add it: in a dashboard, **Edit**, **Add card**, **Manual**, then paste the file. It uses the entity ids Home
Assistant normally gives the device; if yours differ, change them in the card.

For something smaller:

```yaml
type: entities
title: Disc Autorip
entities:
  - sensor.disc_autorip_status
  - sensor.disc_autorip_progress
  - switch.disc_autorip_rip_discs_automatically
  - button.disc_autorip_eject
```

## Commands for automations

Everything the buttons do can be sent with `mqtt.publish` (with the default topic prefix and node id
`disc_autorip_<computer name>`, made the first time and kept in `state/mqtt_node_id`; the node id is shown in
`state/mqtt_status.json` and in the device's MQTT info):

| Topic | Payload |
|---|---|
| `disc_autorip/<node>/set/enabled` | `ON` or `OFF` |
| `disc_autorip/<node>/set/practice` | `ON` or `OFF` |
| `disc_autorip/<node>/set/mode` | `quick` or `full` |
| `disc_autorip/<node>/set/eject` | anything |
| `disc_autorip/<node>/set/clear_staged_copies` | anything to clear; `DRY` to preview without deleting |
| `disc_autorip/<node>/set/upgrade`, `.../set/keep` | anything: answers the newest open question |
| `disc_autorip/<node>/set/answer` | `{"id": "<disc id>", "choice": "upgrade"}` or `"keep"` |
| `disc_autorip/<node>/set/requeue` | a disc id: rip it again next time it goes in |
| `disc_autorip/<node>/set/title` | one of **Movie title**'s options: the waiting disc's movie title |
| `disc_autorip/<node>/set/name` | a name like `Cars (2006)` for the waiting disc |
| `disc_autorip/action` | `DAR_TITLE_<disc id>_<title number>` (what the phone's Rip title button sends) |

Disc ids are in the attributes of **Upgrade question**, **Needs recovery**, **Needs attention** and **Waiting for you**, and in each
event.

## How it works

`autorip --mqtt` is a small bridge that runs alongside the background job: the job starts it when MQTT is on and
it isn't running, so a rip never waits on the network. It keeps one connection to the broker, publishes the device
(MQTT discovery, retained) and its state, and turns commands into the same setting changes and answers the
settings screen makes. The broker marks it offline (a last will) if the Mac sleeps or the bridge stops. It writes
`logs/homeassistant.log` and `state/mqtt_status.json`. On a Mac with Homebrew or a clone, launchd runs it
(`mqtt-relay.sh`, above) and starts it again ten seconds after a connection ends.

Turning MQTT off stops the bridge within ten seconds. Changing the broker settings makes it reconnect.

## Removing it

Turn the connection off, then in Home Assistant open the device (**Settings > Devices & services > MQTT >
Disc Autorip**) and choose **Delete**. Its retained messages stay on the broker until they're cleared; MQTT Explorer
can delete the `homeassistant/+/disc_autorip_*` and `disc_autorip/#` topics if you want them gone.

## Troubleshooting

* **Test connection says "not authorized"**: the user name or password is wrong, or the password isn't saved in the
  keychain. Save it again.
* **"Connection refused"**: the broker isn't running, or isn't on that port.
* **"No route to host"** on a Mac: with the app, allow it Local Network access; with Homebrew or a clone,
  reinstall the background job so the bridge runs through `mqtt-relay.sh` (above).
* **The device doesn't appear**: check **Settings > Devices & services > MQTT** is set up, and that the discovery
  prefix (`homeassistant`) matches. `logs/homeassistant.log` says whether the bridge connected.
* **Every entity shows Unavailable, and a second device with `_2` entities appeared**: the node id changed. In
  versions up to 1.1.0, a blank `node_id` followed the computer's name, which can change (a router's DNS change can
  turn `OfficeMini` into `Office-Mac-mini.local`). Now it is kept in `state/mqtt_node_id` and doesn't change. To
  go back to the old device, put its id (the part after `disc_autorip/` in its topics, like
  `disc_autorip_officemini`) in that file, or as `node_id` in `config.ini`, and restart the add-on or the app. Then
  delete the new device in Home Assistant (**Settings > Devices & services > MQTT**).
* **Buttons on the phone do nothing**: the blueprint's answer topic must be `<topic prefix>/action`
  (`disc_autorip/action` unless you changed it).
