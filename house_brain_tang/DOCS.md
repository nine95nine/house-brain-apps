# House Brain Tang 0.1.1

Owner-approved design: `docs/house-brain/MACBOOK_TANG_UNLOCK_DESIGN_R1_2026-11-08.md` in
`nine95nine/home-assistant-whole-home` (initiative #229). `CONTROL_AUTHORITY=NONE`.

## What it runs

- **Base:** Home Assistant's Debian base image (Debian 13 "trixie"), pinned by digest.
- **Packages (exact versions):** `tang 15-2`, `socat 1.8.0.3-1+deb13u1`, `python3 3.13.5-1` (for `/health`
  only), all from Debian.
- **Server:** `socat -T15 TCP-LISTEN:7500,reuseaddr,fork,max-children=16 EXEC:"/usr/libexec/tangd /data/tang"`.
  Each connection is answered by Debian's `tangd`; nothing of ours is on the request path. At most 16
  connections are served at once (more wait in the queue) and a connection idle for 15 seconds is closed, so
  a misbehaving device on the network cannot fill the Pi with Tang processes (0.1.1). A Clevis unlock needs
  one connection for well under a second.
- **Package pins:** when Debian replaces a pinned version, a rebuild on the Pi fails (closed: the MacBook
  asks for its passphrase). `tools/tang_debian_pin_check.py` in the repository compares the pins with Debian
  trixie (`current`, `update`, `superseded` or `unknown` per package) so a release can move them first.
- **User:** the App starts as root only to create `/data/tang` and give it to Debian's `_tang` user, then
  drops to `_tang` for good (no supplementary groups) before anything else runs.

## Keys

- Made once, on first start, by Tang's own `tangd-keygen` into `/data/tang` (directory mode 700). The App
  runs the key tool only when no active key exists, and never rotates, rewrites or deletes a key.
- Excluded from Home Assistant backups (`backup_exclude` in `config.yaml`), so a leaked backup cannot help
  unlock the disk. That rests on the Supervisor's own matching, so it is checked on a real backup (next
  section) before Clevis is bound.
- **Backup canary (0.1.1):** on start the App writes one harmless file, `tang/BACKUP_CANARY`, next to the keys
  (created once, never through a link, never rewritten; it holds no key and nothing secret). Its name does not
  end in `.jwk`, so Tang never loads it as a key. If a backup ever holds it, the keys are in that backup too.
- **Key age (0.1.1):** the start log says how many days old the oldest active key is (read from the file's
  date, never by opening it). From 365 days the same line says rotation is due; nothing rotates by itself.
- Lost keys (Pi or data lost): the MacBook falls back to its passphrase; Clevis is then re-bound to the new
  keys. Rotation is an explicit owner step, never automatic.

## Before you bind Clevis (backup check)

Do this once before the MacBook is bound to Tang, and again after any Home Assistant update that changes how
backups are made:

1. Make or pick one Home Assistant backup that includes this App (Settings > System > Backups) and download it.
2. List it with `python3 tools/tang_backup_canary_check.py <backup.tar>` from the repository. An encrypted
   backup's App archive needs the key from Home Assistant's emergency kit: open it with that key first and give
   the tool the App's own archive, or its entry list with `--entries`.
3. The answer must be `absent` (the App is in the backup, its `tang/` folder is not). `present` means the keys
   were copied: do not bind Clevis, and treat that backup as a key copy. Record the answer in the repository.

## Rotating the keys (owner step, never automatic)

Tang's own advice is to rotate the keys from time to time. Here it is a planned owner step, because a new key
means the MacBook must be re-bound, and the App never does it by itself. The steps need a shell inside the
App container as Debian's `_tang` user (for example `docker exec -u _tang addon_<prefix>_house_brain_tang ...`
from a terminal App with protection mode off), so plan them as one session with an AI helper:

1. In the App's key folder (`/data/tang` inside the App), run Tang's own `tangd-keygen /data/tang` once: it
   adds a new signing and exchange key next to the old ones.
2. Hide the old pair by renaming each old `<thumbprint>.jwk` to `.<thumbprint>.jwk`. Tang stops advertising a
   hidden key but still answers for it, so the MacBook's existing binding keeps unlocking meanwhile. Nothing
   is deleted.
3. Restart the App and note the new signing-key thumbprint from its log.
4. On the MacBook, re-bind Clevis to the new advertisement (`clevis luks regen`, or unbind the old Tang slot
   and bind a new one with the new thumbprint), then test one reboot at home and one with the Pi off
   (passphrase asked).
5. Keep the hidden old keys: the data rule never deletes them, and they stay out of backups with the rest.

## Network

- `7500/tcp` is published on the Pi's host port, so it answers on **every network the Pi is on**: the home
  network, and also any VPN or tunnel interface the Pi has. **Never forward it on the router**, and do not
  let a VPN or tunnel route to it from outside the home. Tang has no login and needs none: what it serves is
  useless without the MacBook's own disk, but anyone who can reach the port and holds the MacBook could unlock
  it, so the reach is the security boundary.
- `/health` (`house_brain_app_health.v1`) is served on `8099` to the internal Supervisor network and loopback
  only; `8099` is not published. It is OK only when Tang itself answered a valid advertisement at that
  moment; otherwise FAILED with `TANG_ADVERTISEMENT_UNREACHABLE` or `TANG_ADVERTISEMENT_INVALID`. It never
  carries a key, a thumbprint or the advertisement body.

## Log

On start the log shows whether keys were created or already present (a count only), whether the backup
canary was written or already there, the oldest active key's age in days, and the signing-key
thumbprint (SHA-256) from Debian's `tang-show-keys`. Compare that thumbprint with what the MacBook sees at
`http://<pi>:7500/adv` before binding Clevis (design §5 step 3). No key material is ever logged.

## What it does not do

No Home Assistant API, no Supervisor API, no entity, no service call, no proposal, no physical action.
Installing it does not change the MacBook: binding Clevis is a separate owner step on the MacBook.
