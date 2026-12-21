# Docker

disc-autorip runs in a Docker container on any Linux machine with an optical drive plugged in: a home server, a
NAS (Unraid, TrueNAS, Synology, QNAP), a Raspberry Pi 4 or 5, or the machine that runs Home Assistant. The image
works on Intel/AMD (amd64) and ARM (arm64) and has everything inside: MakeMKV, MKVToolNix, FFmpeg and ddrescue.

The container does what the background job does on a Mac: it looks for a disc every 60 seconds and rips it. It
also serves the settings screen on port 8765, behind a password.

> **Home Assistant OS** (Home Assistant Green, Yellow, or the OS on a Pi or VM) doesn't let you run your own
> containers, only add-ons: use the [Disc Autorip add-on](../packaging/home-assistant/addon/DOCS.md), which is
> this image run by Home Assistant. Or run the container on another machine and connect it to Home Assistant over
> MQTT: the drive can then sit next to your other media hardware, and a long rip doesn't slow Home Assistant down.
> **Home Assistant Container** and **Supervised** installs run Docker, so the container can go on the same
> machine.

## What you need

- A Linux machine with Docker and an optical drive (USB or internal). A Blu-ray drive needs a [compatible firmware](https://forum.makemkv.com/forum/viewforum.php?f=19) for UHD discs, as with MakeMKV anywhere.
- A MakeMKV key. MakeMKV is free while in beta: the current beta key is posted on the [MakeMKV forum](https://forum.makemkv.com/forum/viewtopic.php?t=1053) and changes every month or two. A purchased key never expires.
- A folder for the library: a disk on that machine, or a network share mounted on it.

## 1. Find the drive

```bash
lsscsi -g
```

It prints a line like `[2:0:0:0]  cd/dvd  HL-DT-ST BD-RE  WH16NS40  1.05  /dev/sr0  /dev/sg1`. You need both
devices at the end: `/dev/sr0` for the disc, `/dev/sg1` for MakeMKV to talk to the drive. Without `lsscsi`,
`ls -l /dev/sr* /dev/sg*` lists them; the `sg` device whose number matches is usually the drive. If there's no
`/dev/sg*` at all, load the driver: `sudo modprobe sg` (and add `sg` to `/etc/modules` so it stays loaded).

## 2. Start it

With Docker Compose: copy [docker-compose.example.yml](../docker-compose.example.yml) to `docker-compose.yml`
next to a `.env` file that holds your key, change the lines marked CHANGE, and start it:

```bash
echo 'MAKEMKV_KEY=T-your-key' > .env && chmod 600 .env
```

```bash
docker compose up -d
```

Or with plain Docker:

```bash
docker run -d --name disc-autorip --restart unless-stopped \
  --device /dev/sr0 --device /dev/sg1 \
  -e PUID=1000 -e PGID=1000 -e TZ=Europe/Berlin --env-file .env \
  -v disc-autorip-data:/data -v /path/to/library:/library \
  -p 8765:8765 ghcr.io/teebooted/disc-autorip:latest
```

## 3. Open the settings screen

```bash
docker logs disc-autorip 2>&1 | grep 'settings password'
```

Open `http://<that machine>:8765/` and sign in with that password. It is saved in `secrets/ui-password` in the
data volume, so it stays the same when the container is replaced. To choose your own, set
`DISC_AUTORIP_UI_PASSWORD`. The checklist at the top should show everything ready (disc-image mounting shows a
warning unless you set up FUSE, below; tier 3 still works without it). Then put a disc in.

The first start writes a `config.ini` that rips into `/library`: movies into `Movies/`, TV into `TV Shows/`, discs
it isn't sure about into `_autorip-review/`. Everything else is set in the settings screen, as on a Mac.

`http://<that machine>:8765/dashboard` (or **Dashboard** at the top of the settings screen) is a status page for
day-to-day use: the rip in progress, discs waiting for you, recent discs and the main switches.

## Settings for the container

| Variable | What it does |
| --- | --- |
| `MAKEMKV_KEY` | Your MakeMKV key. Put into MakeMKV's settings at every start, so a new beta key only needs the container recreated (`docker compose up -d` after editing `.env`). You're told a week before a beta key expires. |
| `PUID`, `PGID` | Run as this user and group, so ripped files belong to you, not root. The drive's group is added for you. Leave them out to run as root (for example as a Home Assistant add-on). |
| `TZ` | Your time zone, like `America/Chicago`. Quiet hours and overnight recovery use it. |
| `DISC_AUTORIP_UI_PASSWORD` | The settings screen's password. Without it, one is made up on first start. |
| `DISC_AUTORIP_UI_PORT` | The settings screen's port inside the container (8765). |

| Path | What's in it |
| --- | --- |
| `/data` | Settings, disc history, logs, saved passwords and tokens (`secrets/`, readable only by the container's user), MakeMKV's own settings, and rips in progress (`staging/`). Keep it on a volume: a disc's whole rip passes through here, so it needs room for one Blu-ray (up to about 100 GB for UHD). |
| `/library` | Your library. Mount a folder here. If nothing is mounted, the checklist says so and finished rips wait in `/data/staging` instead of disappearing with the container. |

## A library on a NAS

Mount the share on the machine running Docker, then mount that folder at `/library`. For example, in
`/etc/fstab` with the share's password in a file only root can read:

```
//nas.local/media  /mnt/media  cifs  credentials=/root/.nas-credentials,uid=1000,gid=1000,iocharset=utf8,_netdev  0  0
```

```bash
docker run ... -v /mnt/media:/library ...
```

The settings screen's **Network share (SMB)** option mounts shares itself on a Mac or a Linux desktop. In the
container, use the folder option.

## Home Assistant

Follow [home-assistant.md](home-assistant.md): it works the same from the container. In step 2, the broker's
address is your Home Assistant's address (with the Mosquitto add-on), as seen from the machine running the
container. Phone notifications go through Home Assistant, which is what the container uses instead of Mac
notifications.

## Recovery tier 3 (disc images)

Tier 3 images a damaged disc with ddrescue, then rips from the image. In a plain container, MakeMKV reads the image
as an ISO file. That works for DVDs, and for Blu-rays whose keys MakeMKV already knows (usually the case, since it
has just read the disc in the drive). To also mount Blu-ray images, with the key data saved from the drive beside
them, the container needs FUSE:

```yaml
    devices:
      - /dev/fuse:/dev/fuse
    cap_add: [SYS_ADMIN]
    security_opt: ["apparmor:unconfined"]   # Ubuntu and Debian hosts with AppArmor
```

`SYS_ADMIN` lets the container mount filesystems, which widens what a compromised container could do, so it is
off unless you add it. Without it, the checklist says tier 3 reads the image as an ISO file.

## Updating

```bash
docker compose pull && docker compose up -d
```

Stopping the container while a disc is ripping stops that rip; the next start rips the disc again from the start,
as a reboot would on a Mac. `docker compose` waits 30 seconds (`stop_grace_period`) so files are closed cleanly.

## Commands

Any `autorip` option runs in the container:

```bash
docker exec disc-autorip autorip --check
```

```bash
docker exec disc-autorip autorip --eject
```

```bash
docker exec disc-autorip autorip --clear-staged-copies --dry-run
```

```bash
docker exec disc-autorip autorip --set general.enabled=false
```

## Building the image yourself

```bash
docker build -t disc-autorip .
```

```bash
docker build --target test .
```

The second runs the unit tests inside the image. `packaging/docker/smoke-test.sh IMAGE` starts an image the way a
user would and checks it end to end without a drive. Building it yourself compiles MakeMKV from its source and
binary packages, which means accepting [MakeMKV's licence](https://www.makemkv.com/eula/).

## Troubleshooting

- **The checklist says no drive.** The container doesn't have `/dev/sr0`: check `--device`, and that the drive
  shows in `lsscsi -g` on the host. A USB drive plugged in after the container started needs a restart of the
  container, unless you start it with `--device-cgroup-rule 'b 11:* rwm' --device-cgroup-rule 'c 21:* rwm'`
  (compose: `device_cgroup_rules:`) and without `PUID`: then it creates the new drive's `/dev/srN` and `/dev/sgN`
  itself within a minute. Those rules let the container open any optical drive and any SCSI generic device on the
  host, which includes disks; leave them out if that's more than you want to give it.
- **MakeMKV finds no drive, or "can't open device".** Add the drive's `/dev/sgN` too (step 1).
- **Permission denied on the library.** The folder must be writable by `PUID`/`PGID`: `ls -ln /path/to/library`
  on the host shows its owner's numbers.
- **The settings screen says the password is wrong after a reinstall.** A new data volume means a new password:
  look in the log again, or set `DISC_AUTORIP_UI_PASSWORD`.
- **Synology or QNAP.** Their kernels may not have the `sg` driver loaded; `sudo modprobe sg` over SSH. Some
  models only pass devices to containers started with `--privileged`.
