# House Brain Maintenance

This App keeps your Home Assistant Apps up to date safely and tells you about problems with a
suggested fix. It never changes anything without a rule you chose: every update and every fix
waits for your approval on your iPhone, unless you switch on automatic installs of low-risk
bug-fix updates at night.

## What it does (0.9.30)

**App updates.** About once an hour it looks for Apps with an update waiting, one at a time:

1. **Review.** It reads the release notes and the facts Home Assistant reports, then labels the
   update **low risk**, **risky** or **held**:
   - *held* (not offered): the new version needs a newer Home Assistant than you run, the store
     says it cannot be installed, Home Assistant reports it is unhealthy, or this exact version
     already failed here;
   - *risky*: a major version jump, release notes that mention breaking changes or migrations,
     no release notes, new permissions, an experimental version, or other Apps rely on it
     (for example Zigbee2MQTT relies on the Mosquitto broker);
   - *low risk*: none of the above.
2. **Ask.** Your phone shows the App, versions, the review and the plan. Approve needs Face ID.
3. **Backup.** A backup of **that App only** is made and checked before anything changes.
4. **Update.** Only that App is updated. Home Assistant itself is not updated or restarted. Right before the update (from 0.9.66) it
   reads the offer again and stops, keeping the backup, if the update is gone, was replaced by another version,
   was already installed, or Home Assistant no longer reports a newer version; an automatic install also stops
   when Home Assistant says there is no update or the new version is not a normal step up.
5. **Health watch** (3 minutes by default). The App must be running (if it was running before),
   Home Assistant must answer and stay healthy, and Apps that rely on it must still be running.
6. **Automatic restore.** If the watch fails, that App's backup is restored and the version is
   never offered again. If even the restore fails, the App pauses all work and tells you.

If you tap Reject, that version is not offered again. If you do not answer, it asks again after
`update_reask_hours` (default 6 hours; until 0.6.4 it was the next day), or right away when you ask for it
(**Ask me now**, below).

**Home Assistant Core and OS updates** (new in 0.6.0, owner decision 2026-10-06). On the same hourly check it
reads whether Core or the OS has an update. It never installs one by itself, also not with `auto_low_risk`:

1. **Review.** It posts one review on the tracking issue (`report_issue`): the kind (CORE or OS), from and to
   version, how old the latest backup with Home Assistant is, and the free disk. From 0.8.9 the phone asks only
   after the AI review is posted on that issue (see **Update review queue**), or after 48 hours without one.
2. **Ask.** About an hour later your phone asks, with the same facts. Approve needs Face ID. Reject means that
   version is not offered again; no answer asks again after `update_reask_hours` (default 6 hours), or right
   away with **Ask me now** (below). Only one Core or OS update is asked at a
   time (Core first), and never in the same run as an App update or the other one.
3. **Full backup.** After Approve it makes a full backup (`hbm-pre-core-<version>` or `hbm-pre-os-<version>`)
   and checks it exists. If there is not enough free disk, or the backup fails, it stops: nothing is updated.
4. **Core:** it updates Core to exactly the approved version and checks that Core answers, reports that
   version, runs normally (not safe mode) and that Home Assistant did not become unhealthy. If that fails and
   the old version is running and well again, it stays on and you choose Keep or Restore (from 0.9.77, below). If
   the old version is not well, it **restores Home Assistant only** from that backup by itself (not your Apps or
   folders), checks the old version is back and reports ROLLED_BACK. If the restore fails or cannot be proven
   finished, it pauses all work and tells you.
5. **OS (changed in 0.8.3).** Since Supervisor 2026.07 an OS update is *installed* into the Pi's spare slot
   without a restart; the old OS keeps running until the next restart. So:
   - It installs exactly the approved version. Nothing restarts yet.
   - Your phone asks **"Restart to finish the OS update?"** (Face ID). On Approve it runs Home Assistant's
     configuration check (a failed check means no restart; it asks again later) and then restarts the Pi.
   - After the restart: the new OS and a healthy Home Assistant is DONE. The old OS means the new one could not
     boot and the Pi fell back by itself (A/B): ROLLED_BACK, and that version is not offered again.
   - New OS but Home Assistant not healthy: your phone offers **"Roll back the OS?"**. Approve restarts the Pi
     into the previous OS (still in the other slot). Reject keeps the new OS.
   - No answer asks again after `update_reask_hours`. **Reject** keeps the OS installed and does not ask again.
   - Waiting never pauses this App: other updates, the problem watch and key changes go on.
   - **On a Raspberry Pi 4 any restart, a power cut too, switches to an installed OS.** The App checks such a
     restart the same way, and the morning summary warns while an installed OS waits (also one installed from
     Settings).
   - An older Supervisor that restarts during the install is handled as before.

**Known issues and release notes before a Core update** (new in 0.8.4, owner pop-up 2026-10-11). The Core
review on GitHub and the phone ask now also say:
- **Known issues for your integrations in that version**, from Home Assistant's own alerts feed
  (`alerts.home-assistant.io`, the feed behind Settings → Repairs alerts), checked against the *new* version and
  only for integrations you run, with a link to each alert;
- **Release notes for your integrations**: the changes in that version that touch an integration you run, with
  the breaking ones listed first (from the version's GitHub release notes).

This is information only: it never blocks or approves anything. If a feed cannot be read, the review says so.
Switch it off with `upgrade_checks: false`.

**Configuration check before a restart** (new in 0.8.4). After a HACS integration update, and before Home
Assistant restarts, the App runs Home Assistant's configuration check. If the check passed before the install and
fails after it, the old version is put back, Home Assistant is **not** restarted, and that version is not offered
again. (0.8.3 already checks the configuration before the restart that finishes an OS update.)

**HACS and device-firmware updates** (new in 0.7.0, owner decisions 2026-10-08: "have the maintenance app
handle any and all applications"). On the same hourly check it reads every Home Assistant update item that the
Supervisor does not own (Apps, Core and OS keep their own paths above) and handles one at a time:

| Kind | Examples | What happens |
|---|---|---|
| HACS card or theme | Mushroom | Reviewed like an App. With `update_mode: auto_low_risk` a low-risk bug-fix update installs by itself in the night window after `auto_wait_days`; anything bigger asks. |
| HACS integration (and other HACS code) | B-hyve, HACS itself | **Always asks.** One Approve covers the Home Assistant restart it needs and, if the check fails, the rollback restart. |
| Device firmware | Z-Wave relays, the Z-Wave stick, a router | **Always asks, never automatic**, and only after the version has been offered for `firmware_wait_days` (default 30), so other people find a bad firmware first. |
| Unknown kind (from 0.9.52) | an update from an integration this App does not know | **Never installed.** It shows as a problem ("An update from … is waiting, and this App does not know that kind of update", `UPDATE_PLATFORM_UNKNOWN`). Update it yourself, or a later release learns it. |

From 0.9.52 (Home Assistant 2026.11 folds HACS into core as the built-in "Marketplace"): an item from the
`marketplace` platform is handled exactly like a HACS item, and the repository list is read with
`hacs/repositories/list`, then `marketplace/repositories/list`. If HACS items are waiting but neither list answers,
none of them is installed and it shows as a problem (`HACS_LIST_UNAVAILABLE`); a list that cannot be read is never
taken as "nothing to update". Device firmware is recognised by a closed list of integrations (Z-Wave JS, ZHA, Matter,
ESPHome, MQTT, Shelly, B-hyve and other known firmware sources); anything else is the unknown kind above.

1. **Review.** The release notes Home Assistant shows for that item, the version jump and, for HACS, the minimum
   Home Assistant version it declares: **held** (needs a newer Home Assistant, failed here before, already
   installing, Home Assistant unhealthy), **risky** (major jump, breaking/migration wording, no notes) or **low risk**.
2. **Backup (HACS only).** A backup of the Home Assistant configuration without its database (it holds the HACS
   files), named `hbm-pre-<item>-<version>`. Firmware cannot be backed up.
3. **Install** exactly that version (firmware: the version the device offers), through Home Assistant's own
   update service. HACS integrations: then Home Assistant restarts.
4. **Health check.** Home Assistant must run normally; the item must report the new version; an integration must
   load again and its entities must not be more unavailable than before; a device must come back.
5. **Automatic rollback (HACS).** If the check fails, the previous version is reinstalled (and Home Assistant
   restarted again for an integration) and the failed version is never offered again. **Firmware cannot be
   rolled back**: a device that does not come back is reported and the App pauses (`FAILED_MANUAL`).

**Hold list** (new in 0.7.3, owner decisions 2026-10-08: "Hold list", "Auto-hold .0 + my list", "AI files a
request"). An update on hold is **never sent to your phone**, so a tap cannot approve it by mistake. Every update
path respects it (Apps, Core, OS, HACS, firmware and `ASK_UPDATE_NOW`).

- **Automatic:** every new Core `YYYY.M.0` is held until a later patch (`.1` or newer) is offered. It is your
  standing rule "wait for .1" (option `hold_core_dot_zero`, default on). The App says so once on the tracking issue.
- **Your list:** tell the AI in chat. It files a `HOLD_UPDATE` or `RELEASE_UPDATE` request, and the App confirms
  on the tracking issue with the whole list. Items: `core`, `os`, `core@2026.10.0`, `os@18.4`, `app:<slug>`,
  `app:<slug>@<version>`, `update.<item>`. `RELEASE_UPDATE core@2026.10.0` lets one held `.0` through.
- Nothing in Home Assistant changes; the list lives in this App's own storage.

**After-update check** (new in 0.7.3, owner decision 2026-10-08). Before every Core, OS or App update the App notes
which integrations are running. `after_update_minutes` (default 10) after a successful update it compares:

1. If everything that ran before still runs, it posts one line on the tracking issue.
2. If an integration that ran before now fails to start (as GoveeLife did after Core 2026.10.0), your phone asks
   **Reload** and the App reloads exactly those integrations and checks them.
3. If any still fail, your phone asks **Undo the update**:
   - Core goes back by restoring Home Assistant only from the full backup the update took. Anything changed in
     Home Assistant since then is lost.
   - An App is restored from the App backup the update took.
   - The undone version goes on the hold list.
   - Reject keeps the update.
4. An OS update cannot be undone. The App reports it, and the problem watch keeps offering fixes.

Undo is offered for `undo_hours` (default 24). While a check is open, no new update starts, and the problem watch
does not ask about the same integrations, so you get one prompt, not two.

Skipped versions (Skip in Home Assistant's update dialog), items that update themselves, and items listed in
`update_hold` or the hold list are never asked. Reject is final, as for Apps. Results go to the tracking issue as `UPDATE_HACS` or
`UPDATE_FIRMWARE`.

**Problem alerts** (`issue_checks`, on by default). Every check it looks, without changing
anything, at: Home Assistant **Repairs**, Supervisor health and its own suggested fixes, **Apps**
that crashed or stopped although they start at boot, **integrations** that failed to start or keep
retrying, **errors in the log**, **disk space** and **backups** (warns if no backup including Home
Assistant in 7 days). A problem must be seen twice in a row before you hear about it.

New in 0.5.0, all read-only:
- **Backup copy off the Pi**: warns when no backup in the last 7 days is stored anywhere but the Pi
  (Home Assistant Cloud, Google Drive, OneDrive or a network share count). A dead SD card or SSD
  takes the copies on the Pi with it.
- **Low batteries and offline devices**: about every 6 hours it reads device states and lists devices
  at 15% battery or less (cleared above 25%) and devices whose every entity has been unavailable for
  3 days. Phones and tablets are skipped. Only the device name and the number go into the summary.
  From 0.9.38 the App remembers when each device went offline, so a Home Assistant restart (which resets every
  entity's "last changed" time) no longer makes a retired device vanish and come back as new three days later. A
  device offline for **14 days or more** moves into one entry, **"Devices offline for 2+ weeks"**, that names
  them; its words stay the same, so it is reviewed once instead of every few days. A device that reports again
  leaves it by itself. To silence a retired device for good, disable it (Settings -> Devices -> the device ->
  Disable); disabled devices are always skipped.
- **Disk filling too fast**: it notes the free space twice a day and warns when, at the current rate,
  the disk would be full within 30 days (urgent within 7). Home Assistant does not report the size of
  its history database itself; that database is the usual cause, and the advice says how to shrink it.

New in 0.5.1, all read-only:
- **Re-login needed**: an integration waiting for you to log in again is named, with the steps. No reload is
  offered for it, because a reload cannot fix a login.
- **Liveness ping failing**: when the optional outside "home reachable" ping has failed for 30 minutes.
- **App stopped for 30+ days**: said once, so you can uninstall Apps you no longer need. Apps kept stopped on
  purpose can be ignored, and nothing is removed. From 0.9.70 an App whose own settings say it never starts by
  itself (`boot: manual_only`, such as the Inventory Scout and its spare copy kept after the move to the store) is
  not counted: it is meant to be off. If its start setting cannot be read, it is still counted.
- **Sign-ins that expire (0.9.11)**: an AI connector (Claude, ChatGPT, Grok) unused for 90 days must be
  reconnected. From the AI Access sensor `sensor.house_brain_ai_connectors` it warns 14, 7 and 1 day ahead (Claude's
  alert links to https://claude.ai/customize/connectors) and at once when a sign-in was refused. The Cloudflare
  control's token warnings on #454 (30/14/7/1 days) are pushed to the phone too.
- **Unusual AI activity (0.9.17)**: from the AI Access sensor `sensor.house_brain_ai_activity` (the last 7 days of
  AI requests, counts only). One push when an AI had many refused requests, hit the per-minute limit, or read the
  house for the first time; the AI kill switch tile in Home Assistant (`FULL_STOP`) stops AI reads. The Sunday weekly health message also carries one line: each AI's requests that week.
- **AI cut off (0.9.55)**: from the AI kill switch tile `sensor.house_brain_ai_kill_switch_effective` (AI Access
  0.1.11-dev and later). When no heartbeat has reached Cloudflare for 10 minutes, every AI and the House Brain
  Companion are refused even though the tile still says `READ_ONLY`. One critical push; this App first restarts AI
  Access by itself (at most twice a day). If Cloudflare refused the heartbeat key, it tells you which App option to
  check instead.
- **Kept local Observer / Inspector (0.9.10)**: after a store switch, the local Engineering Observer or Inspector
  is stopped on purpose as the rollback. Home Assistant shows it as "error" after that stop, but it is not reported
  as a problem while the store one is in use. If an undo puts the local one back in use, it is watched again.
- **Backup size jump**: the newest full backup is much smaller than usual (something left out) or much bigger
  (something growing fast).

New in 0.5.2 (Recovery Report), all read-only:
- **Right verdict for each restart**: Connection Forensics' clean/unclean verdict is used only once it was
  written for this restart. The report waits up to 5 minutes, then says "verdict not yet available". Installing
  Connection Forensics does not send a push.
- **PLANNED or UNPLANNED_CLEAN**: a clean restart caused by a House Brain Deployer install shows its request id.
- **Restart ledger**: restarts in the last 30 and 90 days by kind, and the mean time between unplanned failures
  (crashes, unexpected reboots, power cuts). A text block is ready to paste into the stability ledger.
- **Mesh rejoin**: how long Zigbee (ZHA), Z-Wave and Matter devices took to come back after a restart.

New in 0.5.3 (fixes for two false warnings seen on 2026-10-05), all read-only:
- **Google Drive Backup App counts as off the Pi**: if you use the Home Assistant Google Drive Backup App, its
  copies in Google Drive count. It reads only that App's status entity (`sensor.backup_state`): its state, the
  date of the newest backup in Google Drive and how many are there. If that App reports an error, you are told
  to open it (usually Google needs you to sign in again).
- **Backup sizes compared like with like**: a settings-only backup (a few MB) is no longer compared with a full
  backup of everything (GB). Each kind is compared with earlier backups of the same kind.
- **Broker check**: the House Brain AI can ask which Maintenance Broker version is live (`CHECK_BROKER`). It reads
  the Broker's public health page only, needs no approval and changes nothing. A Scout run reports it too.

**History measurement** (`HISTORY_MEASURE`, from 0.9.27; owner pop-ups 2026-10-24 "Yes, measure first" and "Yes,
0.9.27 next", for the history archive proposal). A House Brain chat files it with one UTC day (`day: YYYY-MM-DD`;
optional `chunk` 1-200 entities per read, default 25, and `max_minutes` 5-60, default 30). The App reads that whole
day through Home Assistant's own history and statistics APIs, chunk by chunk, counts rows and bytes, runs each chunk
through `xz` and lets it go. It reports rows, entities, raw JSON bytes, the compressed size (also in the proposed
archive shape: seconds since midnight, state, changed attributes), the 10 largest entities, and the 5-minute and
hourly statistics the same way. It needs no approval, keeps nothing (no file, no document, no value in the report)
and changes nothing. A chunk Home Assistant cannot answer is split down to one entity; the time cap ends it early
with a partial result that says so. Other checks wait while it runs (up to the cap), so file it at a quiet time.

**Ask me now** (new in 0.6.5, owner decision 2026-10-07). When an update ask timed out (you did not tap in time),
any House Brain chat (Claude, ChatGPT, Grok, Gemini, Codex) or you can file an `ASK_UPDATE_NOW` request and your phone asks again on
the next poll instead of after the re-ask wait. It works for a Core, OS or App update and only for the exact
update this App already asked you about that is still waiting right now (Core/OS: its review is already on the
tracking issue and the hour for the release-note check has passed). Anything else is refused and nothing is
asked: another version, an update you rejected (Reject is final, also here), a version that failed before, this
App itself, the OS while a Core update waits, or an unhealthy Home Assistant. After Approve exactly the same steps
run as always (backup, update, health watch, automatic restore). It counts against
`max_approval_requests_per_day` like every ask. The request (on the `requests_branch`, default `maint/requests`, file
`maint/requests/<id>/manifest.json`):

```json
{"schema": "house_brain_maintenance_request.v1", "request_id": "ask-core-2026-10-07a",
 "job": "ASK_UPDATE_NOW", "requested_by": "claude", "tracking_issue": 454,
 "params": {"kind": "core", "version": "2026.9.4"}}
```

`kind` is `core`, `os` or `app`; for `app` add `"slug"` (for example `"core_mosquitto"`) and use the version it
updates **to**. The result is posted on the tracking issue.

- Serious problems: one notification right away, with what to do.
- Safe fixes (only for Apps set to start at boot; an App set to start by hand, such as the
  AquaRite bridge, is only reported and never restarted): restart or start that App, reload that integration, or let Home Assistant run its own
  repair. The notification has **Approve** (Face ID) and **Reject**; nothing runs without Approve.
  Afterwards you get **fixed** or **not fixed** with next steps. Reject means it will not ask again
  while that problem stays.
- Everything else, and problems that cleared, come in one summary at `digest_hour` (8 am).
- Each problem is reported once; details go to the tracking issue (`report_issue`) with passwords,
  tokens, IP, MAC and e-mail addresses removed.
- It never reboots, stops, removes or updates anything as a fix, and never touches itself.
- **Pool Wi-Fi extender** (`extender_plug_entity`): when iAquaLink has been offline for 10 minutes it can
  offer to power-cycle the extender's smart plug (off 10 s, on, checked). Only that plug, only after your
  Approve, at most 3 times a day. Leave the option empty to get the manual steps instead. From 0.9.67, after a power
  cycle you approved that did not bring iAquaLink back, it is not offered again for 24 hours while the problem stays
  (the problem's message says so); it is offered again after that, or at once if the problem clears and comes back.
- **UPnP router not found** (0.4.1): when the UPnP/IGD integration can't find the router, it reads, for a few
  seconds and without changing anything, what Home Assistant hears announced on the network. The alert then says
  the real cause and the right steps: the router stopped announcing UPnP (turn UPnP on / restart the router), the
  router came back with a new identity (add the discovered one, delete the old), Home Assistant hears nothing at
  all (its network adapter), or the router is heard again (then a reload is offered). Only counts are reported.
  For this house a router that drops out and comes back by itself is known (0.6.2): the alert says so and only
  asks for a router restart if it lasts more than 30 minutes.

**Recovery Report** (`recovery_report`, on by default; 0.3.0). When Home Assistant comes back from
being down, or a network or power outage ends, the **Maintenance** page (sidebar) shows:

- how long it lasted;
- the likely cause and how sure it is (planned update or restart, power cut with the UPS running
  out, unexpected reboot, crash with the last error lines, network only, or "could not tell");
- a checklist (smoke/CO sensors first, UPS recharging, thermostat, Sense, solar). From 0.9.78 the smoke/CO line says
  "a detector is not reporting (not an alarm)" when Home Assistant's own check (`binary_sensor.smoke_co_detector_not_reporting`)
  says so, and "no answer yet about whether every detector reports" when that check itself cannot be read. Neither
  ever sends an alarm or an urgent message;
- what to do, and the earlier outages.

You also get one notification on your phone once the internet is back. Short planned restarts,
such as a Deployer install, are only shown on the page. If the smoke/CO sensors are still not
back after 15 minutes, every phone in `safety_notify_services` gets an urgent notification.
Tap **Got it** on the page when you have read it. It only reads; it never fixes or restarts anything.
This report comes after the event. While Home Assistant is still silent, the off-site ping below tells you (from 0.9.78).

**Scout jobs** (proposed by the House Brain AI, each needs your approval):

| Job | What happens |
|---|---|
| Run the Scout once | The Inventory Scout lists your Apps (short ids, versions, state; no names and no settings) and sends the list to your own Maintenance Broker. From 0.9.78 only the exact address of your Broker is accepted. |
| Rotate the Scout key | A new key is made here (only its fingerprint leaves this Home Assistant). The Scout switches to it only after the Broker already accepts it, so it never stops working. |
| Check the Broker (0.5.3, no approval) | Reads the Broker's public health page and reports its version. Nothing is sent, started or changed. |
| Install a House Brain App source (0.7.4, one approval) | See "One-tap install of a House Brain App" below. |
| App log window (0.5.4, no approval) | Reads one House Brain App's log for one boot (this boot or up to 5 before), keeps only the lines in a UTC time window (at most 6 hours) that contain one of up to 5 words, removes secrets, addresses and long ids, and posts at most 200 lines to the tracking issue. Only Apps named `local_house_brain_…` or `<store>_house_brain_…` that are installed; never this App. Nothing is written to any App. |

## Your messages — from 0.9.18

Owner request 2026-10-18: "I want all the messages that I get somehow available for me to view within Home Assistant
once I click them on my pop-up ... with the solution that the AI took, or with the solution that I need to take."

**Every message says who does what.** Each push and each kept message has:
- **What happened**: one line.
- **Done**: what this App or the system already did, or "Nothing yet". It never claims an action that was not taken.
- **You**: what you need to do, or "Nothing: this is for your information".
- **If you do nothing**: what happens then, when that matters.

**Where to find them.**
- **Tap any Maintenance push.** It opens the Maintenance page. Its **Messages** list shows every message from the last
  90 days, newest first (at most 500). "Open only" shows the problems still open.
- **The bell.** Each open problem is also a Home Assistant notification (the bell, on your phone and computer). It
  goes away by itself when the problem clears or when you mark it handled. At most 20 are shown at once. If you
  dismiss one in the bell, or Home Assistant restarts, it stays in the Messages list.
- Warnings that only go into the morning summary are kept too, so you can read each one in full.

**Handled.** A problem push has a **Handled** button, and each open problem on the page has **I've handled this**.
- Either one only marks the message (and removes it from the bell).
- It never switches, fixes or changes anything.
- Only your owner account counts.

**Pushes no longer replace each other.** Each push has its own tag, and pushes are grouped on your phone by area
(problems, AI, summaries, results, updates).

**Quiet hours** (option `quiet_hours`, default `22-7`; `off` or empty turns them off).
- Between those hours (local time) warnings are kept but not pushed. In the morning you get one push: "N message(s)
  while you slept".
- Critical problems always come through at once.

**Repeats.** A critical problem you have not marked handled is pushed again every 4 hours, at most 3 times.

**Sunday.** The weekly "still open" push adds "Open messages: N".

**From 0.9.23: the solution is on the message.**
- **The AI review.** Each problem shows the AI review in words (for example "approve the offered fix" or "needs a
  step by you"), its summary, the AI's numbered steps and a **Full AI review** link. Links go only to github.com.
  A review counts only for the facts it was written about (from 0.9.19).
- **Fix it.** A problem that has a built-in fix (restart or start an App, reload an integration, apply a Repairs
  suggestion, correct a statistics label) has a **Fix it: …** button. It opens the same confirm screen as "Needs your
  decision"; after **Yes, approve** the fix runs within seconds with its usual checks, and the message shows
  "Fixed: …" or "The fix did not help: …". The button alone changes nothing, and only your owner account counts.
  "The AI recommends this fix" is shown when the AI says so. The extender power cycle stays on your phone only.
- **Links instead of "see GitHub".** A failed job, the morning summary and the Sunday list link to their report on
  GitHub. A summary lists the problems it names, each one a tap away on the same page.
- **One message first.** The page address with `?msg=<message id>` shows that message at the top. A push still opens
  the Maintenance page with the newest message first.
- **Names of busy sensors.** Long sensor names (entity ids) in the large-database details are no longer hidden.
  Runs of 6 or more digits in them (serial numbers) show as `[n]`.

## What it can never do

- Update Home Assistant Core or the OS without your Approve, automatically, or to another version than
  the one you approved; update Core and the OS together.
- Update the Supervisor, or update itself.
- Reboot or shut down the Pi. The only exceptions (0.8.3, owner pop-up 2026-10-11 "Ask me, then reboot"): the
  restart that finishes an OS update, after its own Approve, and the restart into the previous OS after you
  approve a rollback; from 0.8.6 also the one restart that finishes a Pi firmware update you approved. It never
  shuts the Pi down.
- Update more than one App at a time, or any App without a backup of it first.
- Uninstall, stop or rebuild Apps, change other Apps' settings (except one Broker key option of the Observer,
  Inspector, AI Access and Scout during an automatic key change, from 0.8.0), make
  full backups except right before a Core/OS update you approved, or restore anything but the one App
  it just updated or, after a failed Core update, Home Assistant only from the backup it just made (by itself
  only when the old version is not well; otherwise only when you choose Restore).
  The only stops are the store switch-overs you approve, each once (the Deployer from 0.6.6, the Engineering
  Observer from 0.9.8, the Engineering Inspector from 0.9.9): the local App is stopped (the Observer and Deployer
  are also set to manual start; the Inspector is manual-only already), never uninstalled by the Observer or
  Inspector switch, and started again automatically if the switch fails.
- Keep, log or report other Apps' settings or passwords (it reads only versions and states).
- Touch files, restart Home Assistant (except as part of the Core update or restore above), or control
  any device. The one exception (0.7.4): after your Approve of a one-tap install, the carrier's own script writes
  the new source of the Inspector, Observer or Inventory Scout into that one App folder and keeps its backup under
  `/share/hb91-app-update`. Nothing else in `/addons` or `/share` is written, and `/config` is never touched.
- Delete long-term statistics. The one statistics change (0.9.6) is the unit label of a sensor's history, after
  your Approve, with the numbers unchanged.
- Send anything to an App's input (stdin). The one exception (0.9.24, owner pop-up 2026-10-20 "I approve the
  exception"): after your Approve of an Energy AI settings request, one message with the exact bytes it pinned,
  to the store Energy AI App only. See "Energy AI settings" below.

## Systems AI relay — from 0.9.30

Owner pop-ups 2026-10-20 "Maintenance relays it" and "Maintenance pulls /proposals" (AI family plan step 4).
Only when the store House Brain Systems AI App is installed; nothing to set up.

- **Family status sensor.** On every problem check this App reads Systems AI's `/digest` on the internal
  Supervisor network (its own store hostname and port only, no token sent, at most 16 KiB) and writes the one
  sensor `sensor.house_brain_family_status` for Companion: the family word (`OK`, `WATCH`, `PROBLEMS`, `HELD`,
  `DEGRADED`, `FAILED` or `UNKNOWN`) as its state, the line and one short line per App as attributes. It writes when
  the word changes, otherwise at most every 30 minutes (about 50 recorder rows a day). Systems AI stopped or not
  answering: `UNKNOWN`, never `OK`.
- **Family cause sensor** (from 0.9.65; family cause code, Q5-B). Beside the word, the sensor `sensor.house_brain_family_cause`
  says why, as a state only (no attributes), so its 24-hour history keeps the cause: `OK`, `UNKNOWN`, a Systems AI
  reason code such as `DISK_FREE_LOW`, or a code with its App such as `APP_HEALTH_FAILED:house_health_ai`. Only
  codes and App names in the closed list `contracts/house_brain_family_cause_codes.v1.json` (embedded in the App)
  are kept; anything else, a Systems AI version that does not send a cause yet, or a cause that contradicts the
  word (an `OK` cause with a non-OK word, or the reverse) is written as `UNKNOWN`. The cause is written first, then
  the word, and a change of either one publishes both.
- **Systems AI version on the family sensor** (from 0.9.69). The family status sensor also carries the attribute
  `systems_ai_version`: the Systems AI version Home Assistant has installed, taken from the App list this App
  already reads (no extra read). It is left out when the version is missing or not a plain `x.y.z`, never guessed.
  A Systems AI update publishes at once, even when the word stays the same (one extra row per update). AI helpers
  read this attribute only after the next read-rules update (1.17.0, shipped with Systems AI 0.3.32).
- **Suggestions in "Needs your decision".** It reads `/proposals` the same way. Each suggestion (only *restart* or
  *start* of a House Brain App) becomes a normal problem with the Fix button, so nothing runs until you tap and
  approve. Never offered: an App this App already reports (one problem, one owner), a manual-start App, this App,
  the Scout and Systems AI itself; the fix checks the target again when you approve. Expired or malformed
  suggestions, and every suggestion while Systems AI reports itself `FAILED`, are dropped. If `/proposals` cannot be
  read, the suggestions already shown stay (never a false clear).

## Energy AI settings — from 0.9.24

Energy AI needs your private household settings once before it can work. They are delivered by a request file
on the private request branch (`maint/requests/<request id>/manifest.json`, with the settings next to it as
`household.bundle`):

- `READBACK` asks Energy AI which settings are active. Nothing changes.
- `ACTIVATE` delivers the settings. The request names their SHA-256, the `main` commit they came from and the
  fingerprint of the settings that are active now (`null` when there are none yet).

Before anything is asked, it checks that Energy AI is the store App, is installed, is stopped, is at the version
the request names and has `setup_only` off, and that the settings file matches the request. After your Approve it
switches `setup_only` on, starts Energy AI, sends the one message and reads its receipt from Energy AI's log. The
report shows Energy AI's answer (for example `ACTIVATED`, `ALREADY_ACTIVE` or `ACTIVE`) and the settings'
fingerprint, never their contents. `setup_only` is switched off again whatever happened. If no receipt arrives
within 75 seconds, or the receipt does not match, the request fails: file a `READBACK` request to see what is
active before trying again.

## One-tap install of a House Brain App — from 0.7.4

Owner decision 2026-10-10 ("Approve design, build it"). Before 0.7.4 a new Engineering Inspector, Engineering
Observer or Inventory Scout version needed six steps: download the carrier, upload it in Studio Code Server, paste a
command, refresh the store, tap Update, start the App. Now an assistant files one `STAGE_LOCAL_APP_SOURCE` request
and your phone asks once:

> Install Inspector 0.2.4 → 0.2.5 (source from GitHub `1e54ebb`, checked). Approve / Reject

Before it asks, the App checks everything and stops **without asking** when anything is off:
- the App must be one of those three local Apps, installed at the version the request names;
- the carrier must be a `deploy/carriers/hb<n>-<name>.tar` file at a commit on `main`, at most 1 MiB, with exactly
  the SHA-256 in the request;
- the carrier's own `check` must say the App folder holds exactly the old version and is ready.

After your Approve: the carrier's own script puts the new source in place (verified backup of the old one under
`/share/hb91-app-update`, one atomic swap), the App store is refreshed, then the normal App update runs (backup of
that App only, update, health watch, restore on failure) without a second ask. The App is started again only if it
was running before. If anything fails after the source was put in place, the carrier's `undo` puts the old source
back and the store is refreshed. The result is posted on the tracking issue.

Reject is final for that version. No answer changes nothing; ask again with a new request. It counts toward
`max_approval_requests_per_day`. The App needs the folder permissions `addons` and `share` (read-write) for this;
its AppArmor profile lets it write only those three App folders and the backup folder.

## Installed Apps it cannot read — from 0.9.15

If the Supervisor lists an App whose name (slug) this App does not accept, that one App is skipped and counted.
Every other App is still watched and updated. You get one problem, "N installed App(s) could not be read, so they
are not watched or updated", and the status sensor shows `apps_skipped`. Nothing about that App is shown. Before
0.9.15 one such App stopped every job ("APPS_SHAPE", live 2026-10-18).

**From 0.9.22:** Apps with a hyphen in their slug are read, reviewed and updated like any other. Before 0.9.22 an
update for such an App stopped every check (status `ERROR` "ForbiddenCall", live 2026-10-19). If the update check
itself ever fails again, problem checks, messages and reports keep running, and you get one problem, "Maintenance
cannot check for updates", until it works again.

## Automatic Broker keys — from 0.8.0

Owner decisions 2026-10-11 (K1–K4): "Once it's set up, I want to be involved as little as possible, especially with
things like swapping out keys."

**What changes by itself.** The Engineering Observer, Engineering Inspector, AI Access and the Inventory Scout each
use a key to talk to the Maintenance Broker. This App changes those keys by itself, then its own rotation key:
- one App per night, inside the automatic-update window;
- each one every `key_rotate_days` (default 90).

**One change, step by step:**
1. **New key.** The App makes a new random key (384 bits) and keeps it in `/data/keys.json` (readable by this App
   only). It never appears in a log, on GitHub or on your phone; only a short fingerprint does.
2. **Broker accepts both.** The Broker accepts the new key next to the old one. Only this App's rotation key can ask
   for that; a stolen App key cannot.
3. **Switch.** The App's key option is set to the new key; every other option stays exactly as it was. The App is
   restarted, but only if it was running. A stopped App is never started; it uses the new key at its next start. The
   Scout is never restarted.
4. **Check.** The Observer and Inspector must actually use the new key within 10 minutes. AI Access and the Scout are
   checked against the Broker.
5. **Commit.** The Broker makes the new key the current one. The old key keeps working for 24 hours (7 days after
   the very first change), so nothing that still uses it is cut off mid-change.
   For this App's own rotation key the Broker may still answer "not allowed" for a few seconds (each Broker
   instance keeps its key list for 30 seconds); from 0.9.14 that answer is retried for up to 90 seconds.

**If something fails.** Anything before step 5 is undone:
- the old key goes back into the App (restarted again only if it was running);
- the Broker forgets the new key;
- the old key works throughout.

One failed night is simply tried again the next night. An App without a Broker key (reported "SKIPPED") is looked at
once per key cycle, not every night (0.9.14). Two failures in a row send you one message and appear in the
morning summary. If something besides the App still uses an old key after a change, you get one message too.

**What you are asked.** Once, in the daytime, before the very first change: "Start automatic key changes?"
- Approve: you are never asked again.
- Reject: nothing changes and it never asks again.
- No answer: it asks again the next day.

**Setup (one time).**
1. At its first start the App posts its rotation key's fingerprint on the tracking issue (`KEYS_SETUP`).
2. An assistant puts that fingerprint into the Broker's config.
3. You tap Promote on the Broker update.

Until then nothing changes.

**Emergency.** An assistant can file `ROTATE_KEYS_NOW` (`role`: one key or `all`) when a key may have leaked. The
change then runs at once, one App after another, without asking.

**Status.** The status sensor shows each key's age, last result and next change.

**Permission (standing, owner K3/K4).** During a key change only, for those four Apps only, this App may:
- read that App's options;
- write them back with the same option names;
- restart the Observer, AI Access or Inspector right after their key changed, or to undo that change.

## Cloudflare approvals on your phone — from 0.8.2

When a chat files a Cloudflare control request (for example "promote the Broker"), the control Worker posts its plan
on GitHub #454 and waits for your Approve. From 0.8.2 this App reads #454 every poll and sends you an ordinary Home
Assistant notification:

1. **"Cloudflare: approve?"** with the Worker, the planned steps and the time left. Tap **Open Approve page**
   (or the notification). Cloudflare may ask you to sign in, then tap **Approve** or **Reject** on that page.
2. When that request ends, a second notification replaces the first: done, failed, rejected, expired, and so on.

- **Safe by design.** This App only reads GitHub and notifies. It cannot approve anything; the tap on the
  Cloudflare page (behind Cloudflare Access) is the only approval.
- **Links can't be faked.** Only your account's control results count, and the button always opens the control's
  own address for that request id. Nothing in a comment chooses where the button goes.
- **No old news.** A request is announced only while it is still waiting (6 hours). Requests that end before
  the next poll are not announced.
- **Cost.** One GitHub read per poll (288 a day at the default 5 minutes), $0.
- **Off.** Set `cf_control_issue` to `0`.

## Settings

| Option | Meaning |
|---|---|
| `github_token` | Optional from 0.6.3: only needed until the GitHub App is connected (see **GitHub connection**). Its own fine-grained token: this repository only, Contents read-only, Issues read and write. |
| `github_auth` | Leave `auto` (GitHub App when connected, else the token). `github_app` = never use the token; `pat` = never use the GitHub App. |
| `retire_old_token` | Default `true`: after 24 hours of GitHub App sign-ins, revoke the old `github_token` on GitHub automatically (from 0.6.6). |
| `notify_service` | Your phone, for example `mobile_app_my_iphone`. |
| `owner_username` | Your Home Assistant user name. Only this user can approve. |
| `dry_run` | Starts as `true`: updates are reviewed and reported, nothing is asked or changed. |
| `update_mode` | `ask` (default): every update asks you. `auto_low_risk`: bug-fix updates reviewed as low risk install at night without asking, but only after 3 updates you approved went well. Everything else still asks. `tiers` (from 0.9.56): patch updates of Apps and HACS cards/themes install by themselves on a clean evidence card (see *Rules-first updates*); everything else asks or waits for your tap. |
| `auto_window_start_hour`, `auto_window_end_hour` | The night window for automatic installs (local time, default 2 to 5). |
| `auto_wait_days` | Waiting period for automatic installs (default 3 days, 0 to 30): a low-risk update installs by itself only after this App first saw it offered this long ago, so other people find a bad release first. While it waits, it is not asked. Updates you approve install when you approve them. |
| `update_check_minutes` | How often it looks for App, Core, OS, HACS and firmware updates (default 60). |
| `entity_updates` | From 0.7.0: HACS and device-firmware updates (default `true`). `false` = Apps, Core and OS only. |
| `firmware_wait_days` | From 0.7.0: a firmware version is asked only after it has been offered this long (0–90, default 30). |
| `update_hold` | From 0.7.0: update items never to ask about or install, for example `update.backyard_zen_16_multirelay_firmware`. |
| `hold_core_dot_zero` | From 0.7.3: hold every Core `YYYY.M.0` until a later patch is offered (default `true`). |
| `after_update_minutes` | From 0.7.3: after-update check delay in minutes (0–120, default 10; `0` = off). |
| `undo_hours` | From 0.7.3: how long the after-update check offers Undo (1–72, default 24). |
| `key_rotation` | From 0.8.0: automatic Broker key changes (default `true`; see **Automatic Broker keys**). |
| `key_rotate_days` | From 0.8.0: each Broker key is changed this often (30–365, default 90). |
| `keep_old_deployer` | From 0.8.1: keep the stopped old local Deployer and never ask to remove it (default `true`; owner decision 2026-10-11). `false` = ask once, 7 days after the switch, as before. |
| `cf_control_issue` | From 0.8.2: the GitHub issue where the Cloudflare control posts its requests (default `454`; `0` = no Cloudflare pushes). See **Cloudflare approvals on your phone**. |
| `cf_control_url` | From 0.8.2: the Cloudflare control address the button opens. Leave empty: the App uses the control on the same Cloudflare account as the Broker the Scout reports to. |
| `upgrade_checks` | From 0.8.4: known issues and release notes for your integrations in Core update reviews and asks (default `true`; `false` = no reads). |
| `backup_report` | From 0.8.5: the monthly backup report on GitHub plus one phone line (default `true`). The backup checks themselves are always on. |
| `pi_health` | From 0.8.6: power/heat, disk errors, App outliers and the weekly health score (default `true`; `false` = none of these reads). |
| `pi_firmware_updates` | From 0.8.6: Pi firmware (bootloader) updates in the approval flow (default `true`; never automatic). |
| `ai_review` | From 0.8.9: the updates-waiting list and an AI review on the tracking issue before any update is asked or installed by itself (default `true`). |
| `housekeeping` | From 0.8.7: failing automations, missing entities, error floods, database size and the monthly housekeeping report (default `true`; `false` = none of these reads). |
| `restore_drill` | From 0.9.58: `off` (default) or `monthly`: once a month the phone asks to back up one App and restore it from that backup, proving the undo path (the App restarts once; Reject or no answer skips the month). |
| `health_check_minutes` | How long it watches an App after updating it (default 3). |
| `approval_timeout_minutes` | How long an ask waits for your tap: 2-60 min. From 0.9.38 the default for a new install is 60 (was 15). An existing install keeps its saved value: to wait an hour, set it to 60 in this App's Configuration tab. A missed ask is listed on the Maintenance page and asked again after `update_reask_hours`. |
| `update_reask_hours` | From 0.6.5: an App, Core or OS update ask you did not answer is asked again after this many hours (1–48, default 6; was fixed at 24). From 0.7.2 the same wait applies to fix asks and the Deployer switch-over ask (were fixed at 24 hours). Reject is never asked again. |
| `report_issue` | Optional GitHub issue number for result reports (0 = none). |
| `scout_slug`, `observer_slug` | The Scout and Observer Apps. Leave the defaults. |
| `clear_freeze_for` | After a `FAILED_MANUAL` result the App pauses until you enter that request id here. |
| `recovery_report` | The Recovery Report (default on). |
| `safety_notify_services` | Phones for urgent smoke/CO "not back" notifications, for example `mobile_app_my_iphone` (up to 4). Empty = only `notify_service`. |
| `liveness_url`, `liveness_key` | Optional off-site "still alive" ping to your own liveness Worker (both or neither; empty = off). The key is a password field. |
| `liveness_interval_minutes` | How often the ping is sent (2–30, default 2; the Worker's free tier allows about 1,000 writes a day). |

**What the "still alive" ping says (from 0.9.78).** A time, a counter and one yes or no: does Home Assistant answer. The
Worker then tells two faults apart:

| What happens | What reaches your phone |
|---|---|
| The Pi, the power or the internet is gone | "Home not reachable" after 10 to 20 minutes (as before) |
| The Pi runs, Home Assistant does not answer | "Home Assistant not responding" after about 15 to 25 minutes, once; "responding again" when it is back |
| Home Assistant restarts and is back within 15 minutes | nothing |
| An update or a restore of Home Assistant is running (started here or anywhere else) | nothing for up to 90 minutes; after that the same message, 15 to 25 minutes later |
| The Supervisor does not answer either | nothing for 15 minutes (it may be updating itself), then as for a hang |
| Home Assistant keeps crashing and coming back (from 0.9.79) | the same message, once, about an hour after it began; "responding again" after 10 minutes without a break |

While it says nothing about Home Assistant, the App sends the old form of the ping, which has no yes or no in it. If the
Worker is an older one that refuses the new form, the App sends the old form for a day and then tries again, so "home
not reachable" always keeps working. The message about a long update cannot say yet that an update is the reason.

To pause everything: set `update_mode` to `ask` and simply do not approve, or stop this App.

## Approvals

The push shows Approve and Reject; Approve needs Face ID or your passcode. Tapping the push
opens the approval page; opening it never approves. Only your user counts. No answer within
the timeout counts as No.

From 0.7.2, when an update ask (App, Core or OS) ends with no answer, one more push without buttons tells you:
"Missed: update Home Assistant Core 2026.10.1. I'll ask again at 14:05 (local), or tap Ask me again on the
Maintenance page." It is sent once per missed ask, never after Reject and never in dry run. From 0.9.0 it reads
"Tap to approve or decline it on the Maintenance page, or I'll ask again at 14:05 (local)." (see below).

## Free reviewer (lockout mode) — from 0.9.29

The cloud AI reviewer (a Claude routine) stops when the owner's weekly plan limit is used up; from 2026-10-20 to
2026-10-24 nothing was reviewed. This App now keeps the low-risk problems reviewed for free:

- **What it reviews:** ordinary log errors (`log:…`) that are not critical, have no built-in fix and are not about
  firmware, Core, the OS, backups, safety sensors or a radio network (Zigbee, Z-Wave, Thread, Matter, Bluetooth,
  ESPHome). Everything else stays with the cloud reviewer and you.
- **Who answers:** the House Brain Companion's review route on Cloudflare Workers AI's free plan (Gemma 4 26B), with
  this App's own Broker key as its identity. One short call per problem, about 13 Neurons; at most 3,000 Neurons and
  60 calls a day, under the Companion's 8,000-Neuron self-cap. $0: past the free allowance Cloudflare refuses the
  call; it never bills.
- **Shadow:** every answer is kept as a draft and compared with the cloud review of the same problem when it comes.
  The weekly "still open" list shows the agreement.
- **Lockout mode (the default, `free_reviewer: lockout`):** when no cloud review has appeared for 24 hours, the
  drafts are posted on the tracking issue as review lines marked "free model", so the queue, the Messages page and
  the weekly list show them. **WATCH or IGNORE only**: a draft that says "escalate" is never posted. An unchanged
  problem that had a cloud verdict before gets that verdict again without any model call. A later cloud review of the
  same problem replaces the free one. Posting stops by itself when the free model disagreed with the cloud reviewer in
  more than 40 % of the compared cases.
- **Never:** "approve the offered fix", "needs a step by you", an update review, or anything that changes the house.
  Fixes still need your Approve; the reviewer watchdog still tells you when the cloud reviewer is silent.
- `free_reviewer: shadow` drafts and compares but never posts; `off` turns the lane off. `companion_url` is worked out
  from the Broker's Cloudflare account; set `off` to forbid the call.

## Self-healing: the safe fixes run without asking — from 0.9.45

You decided on 2026-11-01 that the obvious, safe fixes should just happen. With `auto_fix: safe` (the default) this
App, without a tap:
- reloads an integration that is stuck failing to start (not a pool, pump, irrigation, thermostat, cover, lock, alarm,
  vehicle or valve one: those still ask), waiting 30 minutes, then 2, 6 and 24 hours between tries, at most 3 a day,
  and hands it to you after four failures;
- runs your automatic backup again when the last one failed (your own backup settings), once a day;
- restarts an App that crashed, or starts one that should be running (not Z-Wave, Zigbee, Matter, Thread, Bluetooth or
  ESPHome: those still ask), at most twice a day per App.
Never more than 10 of these a day; none while this App is paused, a deploy runs, an update runs or Home Assistant just
restarted. Each one is written to the tracking issue like any result, and the morning summary says "Fixed for you
overnight (N)". If a fix did not take twice, that problem is yours again and your phone asks as before. A warning
that goes away within 15 minutes is never mentioned at all. `auto_fix: off` returns to asking for every fix.

From 0.9.47 an App that refuses to run **on purpose** (today: the House Brain Deployer when its own startup check
holds it, `HELD` / `STARTUP_REFUSED:<class>:<CODE>`) is never restarted, by this App or by a tap: you get one problem line with the
reason and the steps (its Log tab, its configuration, or a rollback). When the hold lifts it is an ordinary crashed
App again.

## When an integration needs a new login — from 0.9.49

A cloud integration whose login expired (Tuya / Smart Life, Govee, Ondilo, SmartThings, ecobee, Sense, ...) shows up
as one problem with the exact steps for that integration, written for the phone: for Tuya, the User Code from the
Smart Life app and the QR scan; for Govee, a new API key from the Govee Home app; for the others, Reconfigure and sign
in. Home Assistant's own repair card and the integration's log errors about the login are folded into that one
problem. You get one push per episode, never more than one a day per integration, and it waits for the morning in
quiet hours unless the integration controls equipment. This App never reloads an integration whose login failed: a
reload cannot fix a login and only burns the vendor's limits. When one integration needs a re-login twice or more in
90 days, the morning summary says so and points at the cloud-to-local audit on the tracking issue.

## Retired devices — from 0.9.45

Devices you have written off (your B-hyve timers, offline for weeks) are retired: never listed, queued or counted,
nothing changed in Home Assistant. If one reports online again, the morning summary says so once and the page offers
**Reactivate**; the option `unretire` (device names) does the same. The list is also kept in the repository.

From 0.9.47 a B-hyve timer is retired at whichever sweep it reaches two weeks offline (not only on the first sweep
after install), and each batch is posted once on the tracking issue. A device you brought back is never retired
again by itself.

## Retiring the two local rollback copies — 0.9.43

The local Engineering Observer (0.2.4) and the local Engineering Inspector (0.2.5) were kept stopped as rollback copies
when their store versions took over on 2026-10-13. A `RETIRE_LOCAL_APP` request (one per App, from a chat you trust)
asks your phone once: **retire the local Engineering Observer?** On Approve this App makes one backup of that App
alone (its settings and data), checks the backup lists it, uninstalls it, and checks the store version is still
running. If the local copy is running, the store one is stopped, or the backup does not hold the App, nothing is
removed and you are told why (a copy the Supervisor shows as `error` after its stop counts as stopped, from 0.9.44).
Nothing else is ever uninstalled.

## Rules-first updates: tiers, the evidence card, the weekly batch, the proven undo path and ESPHome stable — from 0.9.56

Your decision of 2026-11-08: updates should not freeze when the paid AI chats are out of tokens. With
`update_mode: tiers` this App decides small updates itself from **free public checks**, never from an AI's word.

- **Tier A, installs by itself:** patch updates of Apps and HACS cards/themes that this App's own review calls low
  risk, in the night window, after 3 approved updates went well, when the evidence card is clean. One line in the
  morning summary: "Updated by itself overnight".
- **Tier B, the weekly batch (from 0.9.57):** minor and major App updates, HACS integrations, Core x.y.1+ and the
  OS join one batch that **installs Saturday 03:00 unless you tap Hold**. You get one phone message when the batch
  forms (Approve = fine, Reject = Hold one week) and one reminder Friday evening; the Maintenance page lists each
  item with its install day, and you can still Approve or Decline any single item there. From 0.9.78 an unanswered
  weekly message on the page always lists what will really install: an update that failed here before, that you
  declined or that is on hold leaves it at the next check (about a minute). On Saturday each item is
  installed only on a clean evidence card checked right then; one that is not clean waits for the next batch.
- **Tier C, your tap only, never automatic:** device firmware, radio Apps (Z-Wave, Zigbee, Matter, Thread, Bluetooth,
  ESPHome), Apps that control equipment, Core `.0` releases and every beta or pre-release. A pre-release never rings
  the phone: it waits on the Maintenance page under *Needs your decision*.
- **The evidence card** checks, without any AI: how long the version has been offered (patch 3 days, minor 5; an
  unknown date counts as too new), the Home Assistant alerts feed (an open alert for an integration you run is a
  hard stop), this house's own history (a restore or failure of the same App in the last 90 days is a hard stop), and
  any HOLD or DECLINE from your AI reviewers. A feed that cannot be read counts as unknown, and nothing installs on
  an unknown check. The card is checked again right before the install, and each decided card is posted on the
  tracking issue.
- **The AI is advice now, not a gate.** A missing review never delays a tier A or B update and never sends it to your
  phone; a review can only add a hold.
- **Proven undo path (from 0.9.58).** Each App has a *reversibility score* from this house's own records: +1 for
  every update of it that went well or restore drill that brought it back, −3 for a failed restore, failed drill or
  an App that stopped running within 3 days of updating itself; only the last 90 days count. A minor or major App
  update installs by itself only at a score of 3; below that it waits on the Maintenance page for your Approve
  (each approved update that works adds a point). Every install that ran by itself is watched for 72 hours: an App
  that stops running is reported once, and its automatic updates are held for 90 days.
- **ESPHome: beta → stable (from 0.9.59, your decision "Switch to stable").** While the ESPHome Device Builder
  *beta* App is installed and the stable one is not, the phone asks once: "Switch ESPHome to the stable App?".
  Approve backs the beta up, installs the stable App from the store, copies its three settings, stops the beta
  (kept, not removed) and starts the stable App. Your device files are shared by both Apps, nothing is copied, and
  no device is flashed. Any problem puts the beta back automatically. Reject asks again in 30 days.
- **Monthly restore drill (option `restore_drill: monthly`, off by default).** Once a month this App asks on your
  phone to back up one App and restore it from that backup, proving the undo path really works (the App restarts
  once, its version does not change). Reject or no answer skips the month. The result is on the tracking issue.
- **More free checks from 0.9.57** (Core and OS): *held boards* (Home Assistant's stable feed per board: a version not
  handed to your board yet is a hard stop), *crowd regressions* (new GitHub issues of the last week naming the exact
  version: 5 or more is a hard stop; at most 25 searches a day, over the cap counts as unknown), and *security* (OSV,
  CISA KEV and EPSS: a known exploited or high-probability advisory on the version you run makes the fix urgent, so
  the release-age wait drops to zero; security never holds an update).
- **From 0.9.68 (the two-week review of tiers, your decision "Keep + fix"):**
  - *Crowd regressions* compare against the version you have: the issues naming the new version since its GitHub
    release are counted next to the issues that named your installed version in the same number of hours after *its*
    release (at most 7 days). It holds at 1.5 times that count plus 10 (never below 5). Busy projects such as Home
    Assistant Core no longer hold every release (2026.11.3 had 119 issues in a week against the old fixed 5). A
    release date, count or baseline that cannot be read is unknown, and the card waits. Release dates are read once
    (at most 20 reads a day) and kept.
  - *The weekly list shows only what still waits.* Before each announcement and reminder, rows that a newer version
    replaced, or that are no longer offered (already installed or withdrawn), leave the list; each is kept with its
    reason in the App's records. Only an up-to-date, complete read of the offers decides that, and the install itself
    still works only from the fresh exact offer, as before.
  - *One result per Saturday.* When the window closes, one post on the tracking issue lists every update that was on
    the list with what happened: installed and healthy, put back from the backup, kept back by its evidence card (with
    why), already done or replaced, or not reached, and whether it is still offered now.
  - *Marketplace warning.* Home Assistant refuses Marketplace (HACS) installs until you open the Marketplace once and
    accept its warning. Maintenance now recognises that answer, updates nothing (the backup it made is kept), stops
    retrying and shows one problem, "Marketplace (HACS) updates wait until you open the Marketplace once". Accepting
    the warning is your decision. It tries again once a week, or at once when you approve the update on the
    Maintenance page; the problem clears on the first install Home Assistant accepts.
  - *GoveeLife weather checks.* Before and after a GoveeLife update, the App reads three weather inputs (Govee units
    valid, thermal weather inputs valid, local weather disagreement). Any that was good before and is not after is
    named in the result. This is a report only: nothing is undone because of it, and the App changes none of them.

## Rules first, then the free model — from 0.9.42

From 0.9.50 the free model has two tiers: the everyday one (Gemma) for ordinary log errors, and a stronger one (Qwen3.8)
for App crashes, integration failures, backups, the radio networks and problems that keep coming back; the stronger
one may say "needs a step by you", but only once it has agreed with the cloud reviewer often enough for that kind of
problem (10 compared, 80 %). Each tier has its own share of the free daily allowance (1,200 and 1,800 Neurons); when
the Companion refuses or a share is spent, the rules keep working alone for the rest of the day. Whatever the model
cannot settle goes on a short "Needs you" list in the morning summary instead of waiting as a stalled review; the
reviewer watchdog speaks up when a problem has had no review of any kind for 26 hours, or when the internal reviewer
has not answered for 6 hours while problems waited. From 0.9.78 that message names the true reason and what fixes it
(the allowance is used up, the Companion refuses the house's data, the kill switch, the key, no answer, or a code
nobody has explained yet), and it changes when the reason changes.


- **Closed rules answer the obvious problems at once, for free.** An internet blip and its parts, several devices of
  one integration offline together, a low battery, a problem that came back three times in a week, a single error
  that was gone by the next check, an ESPHome device that dropped once: each gets a verdict from a fixed table
  (`hbm/rules.py`), shown as **Rule: …** on the Messages page. A rule may say "wait and watch", "harmless" or "needs a
  step by you" (for a low battery, or a problem that keeps coming back, with the lasting fix named); never "approve
  the offered fix". Rules never speak about a critical problem, a backup, an App, the Supervisor or anything with a
  one-tap fix: those keep going to the AI reviewers and to you.
- **The free lane posts rule verdicts** on the tracking issue together with its model drafts, marked by their source
  (`rule` or `model`), at most once an hour in `primary` mode and every six hours in `lockout` mode. A cloud or owner
  review of the same problem still replaces them.
- **`free_reviewer: primary`** posts without waiting for the cloud reviewer to be silent for a day. The default is
  still `lockout`; the owner switches when the model tiers arrive.

## Quieter, steadier problem keys — from 0.9.41

- **Device problems have stable, readable keys.** An offline or low-battery device is now `offline:<integration>:<h>`
  / `battery:<integration>:<h>` (for example `offline:zha:4f1c…`), where `<h>` is ten characters derived from the
  device under a secret this App makes once and keeps for itself. Posts on the tracking issue show the key readable
  (before, the raw device id was blanked to `[long-id]`, and a review written with it never counted). Problems already
  open are re-keyed in place: nothing is announced again.
- **One problem per internet blip.** When two or more integrations log "timed out", "cannot connect", "server
  disconnected" or an HTTP 502/503/504 within half an hour, you see one problem ("Internet blip at 13:57Z: 3
  integrations errored together") instead of one per integration. The blip and its parts carry a **Rule:** verdict
  ("wait and watch: internet blip; recovers by itself") on the Messages page; it is this App's own closed rule, never
  posted, never acted on, and a cloud or owner review still wins.
- **Supervisor busy is re-checked first.** A backup or check that failed only because "another job is running" is
  looked at again ten minutes later and mentioned only if it is still failing.
- **Every approved fix ends in a result.** If a fix stops with an error you see "not fixed" with the error's kind; if
  this App was restarted while a fix ran, the problem's message and the tracking issue get "fix result missing" within
  30 minutes, and the fix is offered again if the problem is still there.
- **When the AI reviewer is silent for days**, each morning summary says so ("AI reviewer silent for 3 days …"); with
  nothing else to report the line goes to the tracking issue only, not to your phone. Nothing installs by itself.

## When a Home Assistant update fails — from 0.9.77

On 2026-12-21 an approved Core update failed, the Supervisor put the old version back, and this App then restored a
backup over a Home Assistant that was running. A power cycle cut that restore and it was still reported as done.

- **It waits first.** After a failed or lost update call it waits until the Supervisor answers and no Home Assistant job
  runs. After an hour you get one "still busy" message; it keeps watching and changes nothing.
- **The update did not happen.** The Supervisor said no, Home Assistant answered the whole time, and neither the
  Supervisor's notices nor its log show a start or a roll-back: nothing is restored and that version is not blocked. It
  is tried again at most three times in all, a day apart; after that only **Approve** on the Maintenance page starts it.
- **The old version is back and well.** The same integrations as before, history recording if it was, no new database
  damage, not in safe or recovery mode: Home Assistant **keeps running** and the page asks **Keep running** or
  **Restore**. No answer keeps it running; the question ends after a week, or when another version runs. The failed
  version stays blocked. An integration that still tries to connect, or waits for a sign-in, is named in the question
  and is never a reason to switch the house off.
- **The old version is not well, or does not answer:** Home Assistant is restored from the backup by itself, as before.
- **Before any restore** one urgent phone message says not to unplug the Pi. The tracking issue gets the same text with
  a machine line (`house_brain_core_restore.v1`, with an end time) that a power-plug watchdog can read while Home
  Assistant is down. If Home Assistant is already down the phone message cannot go out; the post still does.
- **"Restored" needs a receipt:** the restore call's own OK, or the Supervisor's log line that this very restore is
  done. Without one you read "the restore may have been cut short", the backup's name and what the history database
  reports, and all work pauses. A restore is never run again by itself.
- **Undo** of a Core update uses the same warning, wait and receipt.
- **The weekly list** leaves out versions that failed here, that you declined or that are on hold.
- **New read-only routes, exactly these two:** `GET /jobs/info` (names of running jobs only) and `GET /supervisor/logs`
  (searched for the lines above; its text is never posted). No new power to change anything.

## "No longer reported" is not "fixed"; earlier problems are not blamed on an update — from 0.9.76

- **No longer reported (not confirmed fixed).** Some problems leave the list without anything fixing them: the damaged
  history database after its three-day hold, the nightly history gap after a night without one, a Home Assistant log
  error after a restart empties the log, a credential step replaced by the next one. Their message in the Messages list
  now reads "no longer reported (not confirmed fixed)" instead of "resolved", also where a summary names them. A problem
  that really cleared (the Supervisor is healthy again, the App runs again) still reads "resolved". Which one applies
  is the problem's own setting (`announce_clear`); nothing about which problems are raised or pushed changed.
- **In the bell.** An open problem's bell note goes away when it leaves the list, as before. An urgent (CRITICAL) one
  that left without a fix keeps its note for three more days, retitled "No longer reported (not confirmed fixed): …"
  with a first line that says what it may still mean, so an emergency never just disappears from the bell. Then the
  note is dismissed. Open problems always come first; the bell still shows at most 20 notes.
- **An update is not blamed for an older problem, for every kind.** 0.9.74 did this for log errors only. Now an App,
  repair or integration-entry problem that already had an episode in the 7 days before an install is not tagged
  `"after_update"` with that install, and the after-update report does not count it against that update. The 7 days
  count back from the install (the episode list is kept 8 days for this; the "3 times in 7 days" rule still counts 7).
- **What it never does.** It changes no problem, push, fix or install decision; it only changes words on the page and
  in the bell, and which update a problem is said to follow.

## A damaged history database is urgent at once — from 0.9.75

When Home Assistant's recorder finds its history database (`home-assistant_v2.db`) damaged, it renames it to
`home-assistant_v2.db.corrupt.<time>` and starts an empty one. History and energy totals from before then are then
missing from Home Assistant, though the set-aside file and the backups still hold them.

- **One urgent problem, at the first check.** The recorder's own messages ("… is corrupt or malformed", "The system
  will rename the corrupt database file …", "Unrecoverable sqlite3 database corruption detected …") become one
  CRITICAL problem, `recorder:set_aside:<id>`, "Home Assistant set the history database aside", with one phone message
  that comes through quiet hours. They are matched by the recorder's logger and its exact wording (Home Assistant
  2026.12.2), not by line number, so a Core update that moves the code changes nothing. They no longer appear as
  "Error from Recorder" warnings.
- **A stopped recorder too.** "The recorder backlog queue reached the maximum size …" becomes
  `recorder:stopped:<id>`, "Home Assistant stopped recording history" (nothing is recorded until Home Assistant
  restarts).
- **Once.** One push per damaged file: no four-hourly repeat and no "still not fixed after a week" push. A new damaged
  file (a new set-aside name, or a second rename in the same Home Assistant run) is a new problem with its own push.
- **Kept after a restart.** Home Assistant's log empties on restart, so Maintenance remembers each episode in its own
  `recorder_db` record (with the set-aside file's name and time, also written to its audit log as
  `RECORDER_DB_EPISODE`). The problem stays listed for three days after the last mention, then leaves without a
  "fixed" message.
- **No review can lower it.** The stored answer is a fixed rule ("needs a step by you: keep the set-aside file and the
  backups; recovery is tracked on the tracking issue"). A "watch" or "harmless" review of it is not counted, no other
  rule speaks about it and the free reviewer never drafts it, so it is never in the review queue.
- **What it never does.** It reads the log list only. It never deletes, moves or repairs a database file and never
  restarts anything. Putting the lost history back is a separate, owner-approved step (`tools/history_recovery`).

## Log errors keep their key across Home Assistant updates — from 0.9.74

A Home Assistant log error used to be keyed by where Home Assistant wrote it: `log:<logger>:<file>:<line>`. A Core
update that only moved that line made the same error look new (the 255-character state error was `core.py:2568` in
2026.11.3 and `core.py:2572` in 2026.12.2): it lost its review, its "came back 3 times" count and its "reported this
week" mark. Now the key is `log:<logger>:<file>:m<h>`, for example `log:homeassistant.core:core.py:mbf706d81b1`:

- **`<h>`** is ten characters from the logger, the file and the error's message *pattern*: the message with numbers,
  entity ids, addresses, quoted values, times and ids masked, plus the exception's name. The same error with other
  values is one problem; two different errors from one line stay two. A few Core messages whose first value is free
  text (the 255-character state error, "Error fetching … data", "Error doing job", "Error executing script") match by
  their exact wording from the Home Assistant source.
- **The same error from two lines is one problem**, its count the sum ("seen 10x"), and the problem's facts name each
  line (`sources`). The error-rate warning (`hk:log_flood:…`) uses the same key, the counts of its lines added up.
- **A small memory** (`/data/log_keys.json`, at most 400 lines kept, 60 days; a cache that rebuilds itself if lost)
  remembers which key each `file:line` got and which messages it showed. It keeps the key when Home Assistant rotates
  the five messages it keeps per line, and after a Home Assistant restart on the same version, whatever the message
  says (as before). After a Core update a line is matched again only by its message, never by its number (that line
  may now hold another error). A custom integration's update does not change the Core version, so a line it reuses
  keeps its key, as before.
- **Moving to the new keys:** at the first check after the update, every error open under its old `file:line` key
  moves to its new key with its first-seen time, alerted mark, "reported this week", fingerprint, AI and rule reviews,
  the review queue, the free reviewer's draft, its Messages entry and any "Known, leave it" mark. Nothing is said
  again. An error that comes back later under an old key that has not moved yet moves the same way. The audit file
  says `LOG_KEYS_MIGRATED`.
- **"After an update" is fairer:** a log error that already had an episode in the week before an update is no longer
  counted against that update's report.

Reading the tracking issue: a key named before 0.9.74 (`…:core.py:2572`) and its new one (`…:core.py:m…`) are the same
error; the line number is still in the problem's facts (`source`).

## Problems are followed until they are fixed — from 0.9.6

Live 2026-10-13: six "The unit of sensor.… has changed" repairs sat for two days, because the morning summary named
them once and never again. Now:

- **One-tap fix for statistics unit labels.** When a sensor's long-term statistics carry an old unit label and the
  sensor now reports a unit of a known kind (for example °F), your phone asks once for all of them: "relabel the
  history of 6 sensors to °F (numbers unchanged)". On Approve the stored label is changed, exactly like Home
  Assistant's own "Update the unit of the historic statistic values … without converting" choice, and read back.
  Home Assistant clears the repairs at its next check (within 5 minutes). Statistics are never deleted: the "Delete
  all old statistic data" choice is never used.
- **One reminder after a week.** A problem still open after 7 days gets one push.
- **Sunday list.** Every problem still open is listed on the tracking issue each Sunday after the summary hour, with
  its age, the AI review and the fix on offer.
- **AI review** (with `ai_review` on). The summary and the Sunday list name the problems without a review. An AI
  routine researches each one and posts a verdict: approve the offered fix, needs a step by you, wait and watch, or
  harmless. It is shown next to the problem and in the fix ask. It never fixes anything: fixes still need your
  Approve, and Home Assistant configuration (YAML) changes go through your approval and the Deployer.
- **Reviewer watchdog (0.9.12).** When an update or a problem waits more than 6 hours for its AI review (an update
  from when it was first offered, a problem from the first post that listed it), you get one problem: "The AI reviewer
  has not answered for over 6 hours", naming up to 5 of them. It is pushed once and is in the next morning summary;
  it clears by itself when the reviews arrive. Open the "House Brain Maintenance reviewers" chat, where the hourly
  reviewer runs. It says nothing while the reviews cannot be read from GitHub, and nothing with `ai_review` off.
- **After an update (0.9.12).** For 24 hours after an App update is installed, a new problem with that App, an App
  that needs it (Zigbee2MQTT needs Mosquitto) or an integration it provides (MQTT) carries `"after_update":
  "<item>"` in the review list, so the reviewer looks at the update first.

**AI problem reviews, from 0.9.19.**
- **A review only counts for the problem it was written about.** If what a problem says changes (for example the
  backup now misses a different App), the older review no longer counts, and the problem goes back for review.
  Changing numbers, like "ends in 12 days" and then "11 days", do not count as a change.
- **Every problem reaches the review the first time it is reported.** A short "problems waiting for AI review" post
  on the tracking issue names each one at most once an hour; it no longer waits for the Sunday list.
- After updating to 0.9.19, problems that were already open are reviewed once more.

**Free checks, from 0.9.26** (the AI reviewer now runs a few times a day, once a day while the owner's weekly plan
limit is used up):
- **Its own after-update result.** About a day after an update this App installed, it posts what it found: clean,
  problems about that update (and whether its after-update integration check passed), or not confirmed. No AI is
  needed for it; the AI reviewer no longer spends a run on it.
- **A needs-review count on every post** (a machine line right after the heading) and on the status sensor
  (`needs_review`: waiting updates and open problems without an AI review that counts). A reviewer reads one comment
  to know whether anything waits.
- **"The AI reviewer has not answered"** is said after 26 hours, not 6, so a once-a-day reviewer is not a problem.
- **"not growing".** Once the large history database gains 5 MB a day or less over a week, its problem says
  "(… GB; not growing)" and explains that the file shrinks only after the old rows age out and the monthly repack.

**Problem details for the AI reviewers, from 0.9.21.**
- What each open problem suggests (for the large database: the busiest sensors by entity id and rows a day, never
  their values) is posted to the tracking issue again, not only in its first report. A "problem details" post names
  problems whose suggestions are new or changed, at most once a day; the "waiting for AI review" post now carries
  the same lines.
- Only while AI problem reviews are on. A problem that clears and comes back is posted again.

## Moving the old Deployer's history — from 0.9.5

This is the Deployer history move (#985), steps M2 and M3 of its Pi test plan. The old local Deployer (0.3.6) stays
stopped and installed throughout. An assistant files two `LEGACY_STAGE` requests, and your phone asks once for each:

1. **Back up the old Deployer** (`phase: backup`). Only when the old Deployer is stopped and the store Deployer is
   not installing anything. A backup of that one App only is made. Its facts (name, date, size, exact contents) are
   recorded as its custody, and the result names a `custody_sha256`.
2. **Stage its history** (`phase: stage`, with that `custody_sha256`). Under the shared writer lock, this App:
   - checks the pinned backup again;
   - reads it through Home Assistant, in memory only;
   - takes out exactly the five history files (`ledger.json`, `installs.json`, `audit.jsonl`, `FROZEN.json`,
     `txn.json`).

   They are sealed in `/share/house_brain_legacy_stage_v1/stage-…/` for the Deployer's next step (M4). The old
   Deployer's settings inside the backup, including its old GitHub token, are never kept, shown or posted.

A strict reader checks the backup's App archive: only plain files and folders, version 0.3.6, stopped. Anything
unexpected stops it with a reason, and nothing is used. Nothing is ever uninstalled, restored or started here.

## Engineering Inspector from the store — from 0.9.9

The last step of the store move (owner pop-ups 2026-10-13 "Inspector 0.2.6 adds it", "Only in export mode").

1. Install "House Brain Engineering Inspector" (0.2.6) from the House Brain store. Do not start it and leave its
   settings empty: this App fills them in.
2. While your local Inspector exports entity snapshots (its live mode), your phone asks once: "use the store
   Engineering Inspector?". In other modes it is not offered.
3. On Approve: its 3 settings (Broker address, export mode, key) are copied and checked by fingerprint, the local
   Inspector is stopped (kept, never uninstalled), the store Inspector is started, and its log must show the Broker
   stored its entity snapshot (`ENTITY_SNAPSHOT_STORED`) within 15 minutes.
4. Done: the store Inspector is the Inspector from then on (key changes, store updates). No Start-on-boot setting is
   touched; both Inspectors start only manually, as before.

If the snapshot is not stored in time, the store Inspector is stopped and the local one started again. Reject is
final.

## Engineering Observer from the store — from 0.9.8

The second step of the store move (owner pop-ups 2026-10-12 "Scout first, then others" and 2026-10-13 "Observer to
the store", "One Approve does it all").

1. Install "House Brain Engineering Observer" from the House Brain store. Do not start it: this App starts it.
2. Your phone asks once: "use the store Engineering Observer?". Approve needs Face ID.
3. On Approve, in one go:
   - its 3 settings (Broker address, write key, publish interval) are copied to the store Observer and checked by
     fingerprint (the key is never logged);
   - the local Observer is set to manual start and stopped, so two Observers never publish at once and a reboot
     cannot bring it back (it is kept, never uninstalled);
   - the store Observer is started, and its log must show the Broker accepted its first report (a new session from
     sequence 1) within 10 minutes.
4. Done: the store Observer is the Observer from then on (key changes, health checks, store updates with review,
   backup, health watch and restore). This survives a restart.

If the store Observer is not accepted in time, everything is put back automatically: the store Observer is
stopped, and the local one is set to start at boot and started again (its data is untouched). If this App
restarts in the middle, it finishes the check first and undoes only when no report was accepted. Reject is final.

From 0.9.79 all three moves (Observer, Inspector, Inventory Scout) first check that the Broker address in the settings is
your own Broker, the exact host, over `https`. With any other address no key is copied and nothing is switched; the result
says so.

## Inventory Scout from the store — from 0.9.3

The Inventory Scout is now published in the House Brain store. Before, each new Scout version needed an assistant's
request and your tap to install it from GitHub. From the store, Scout updates come like every other store App
update (review, AI review, backup, health watch, automatic restore).

1. Install **House Brain Maintenance Inventory Scout** from the House Brain store (Settings → Apps → App store).
   Do not start it: this App runs it when needed.
2. Your phone asks once: **"Use the store Inventory Scout?"** (also on the Maintenance page under Needs your
   decision).
3. On Approve, the old Scout must be stopped. Its two settings (Broker address and key) are copied to the store
   Scout, and read back by fingerprint. The key never leaves Home Assistant and is never shown or logged. From then
   on this App runs the store Scout, also after a restart.

The old local Scout is kept, stopped; this App never uninstalls it. If the copy or the read-back fails, the old Scout
stays in use and nothing else changes. Reject is final. If the store Scout is uninstalled later, this App goes back
to the local one. Observer and Inspector follow later, one at a time, each with its own approval.

## Shared writer lock with the Deployer — from 0.9.1

The Deployer and this App share one lock file (`/share/house_brain_writer_v1/.house_brain_writer_v1.lock`; the
Deployer created it once, with your approval). This App holds it during every step that changes the Deployer App:

- an update of the Deployer;
- an undo or restore of the Deployer;
- the switch-over to the store Deployer;
- removing the old Deployer.

If the Deployer is busy, nothing is changed. The result says "the Deployer is writing right now", and the update is
asked again later.

**From 0.9.4:**
- **Identity on GitHub.** Once the lock folder exists, the App posts what it sees of the lock on `report_issue`
  ("shared writer lock": state, device, inode), only when that changes. It also shows it on the status sensor
  (`writer_lock`). It must match the Deployer's lock: device 8.1, inode 134848.
- **Two-way busy test (step E6).** An assistant may file a `WRITER_PROBE` request, and your phone asks once:
  - `operation: try` takes the lock once without waiting and lets it go at once. The result is `ACQUIRED` with the
    device and inode, or `WRITER_BUSY` when the Deployer holds it.
  - `operation: hold` keeps the lock 10 minutes (60 seconds until 0.9.7), checking every 5 seconds that it is still
    the same file, then lets it go. If the App is stopped or updated meanwhile, it lets the lock go at once.

  Neither touches anything else, and neither ever creates the lock. It counts toward `max_approval_requests_per_day`. This App never creates, repairs or removes the lock. While it does not exist, everything works as
in 0.9.0. At start the App logs one line, `HBM-NATIVE writer_lock state=enrolled dev=… ino=…`.

## Needs your decision: approve or decline on the page — from 0.9.0

You no longer wait for a missed ask to come back. Open the Maintenance page (tap the "Missed" push, or open the App
in Home Assistant): **Needs your decision** lists everything this App would ask you and that you have not answered:

- every ask that ended without your answer (marked *missed*): App, Core, OS, firmware and HACS updates, the OS
  reboot and roll-back, suggested fixes, the after-update reload or undo, the store move and the Broker key steps;
- every waiting update this App offers but has not asked yet (marked *waiting*), also before its AI review is posted
  or while a low-risk one waits for its night install. Held, rejected and failed versions are not listed.

Each row shows the AI review when there is one. Tap **Approve…** or **Decline…**, then confirm on the next screen
(it shows the AI's recommendation again, in red when it says hold or decline). Then:

- **Approve**: the App wakes at once and runs the item through exactly the same path as a phone Approve: every rule
  still applies (Core before the OS, a healthy Home Assistant, versions that failed before, never this App itself),
  with the usual backup, health watch and automatic restore. No new push is sent, and it does not count against
  `max_approval_requests_per_day`. A page Approve never installs a different version than the one listed.
- **Decline**: the same as Reject on the phone; that version is not offered again.

An open phone ask for the same item is answered by the page too. A decision that is not used within 24 hours (for
example the update disappeared) lapses. Missed asks stay listed for 7 days. One-off requests filed by a chat are
listed without buttons (they cannot be resumed; file them again). The audit records `channel: "inbox"`.

Who can decide: only your Home Assistant user, only through Home Assistant (ingress), POST only, with single-use
buttons and a single-use confirm step (10 minutes). The **Ask me again** button below is replaced by this list; its
route stays for old pages.

## Internal update reviews — from 0.9.51

When the cloud AI reviewer has been silent for a day (or in `free_reviewer: primary`), the free model reads a
waiting update's release notes through the House Brain Companion and gives advice: **approve**, **hold it for now** or
**decline**. It reads only closed, public sources: the App's changelog as the Supervisor serves it, and for Core the
release notes for your integrations and the known-issues feed. Updates without notes (OS, firmware, an App without a
changelog) are not guessed and keep the 48-hour path.

- **Advice only.** Your phone shows "Internal review (free model, from the release notes): …" and is always asked; an
  internal approve **never installs anything by itself**, even a low-risk update with `auto_low_risk`. This App's own
  review, the hold list and your standing rules still run first.
- **Your review wins.** A review you (or the cloud reviewer) post replaces the internal one at once.
- **$0.** At most 10 internal update reviews and 30 source reads a day inside the free model's everyday share;
  the counts are in the `updates` field of the status line. Each run posts one "internal update review" comment on the
  tracking issue with the verdicts and the sources read.

## Update review queue — from 0.8.9

- **Updates waiting list.** On the tracking issue, one table of every waiting App, Core, OS, HACS and firmware
  update, with this App's review, the AI review and why it is (not) asked yet. It is posted when something changes
  (at most hourly). Your phone gets one line when a new update appears.
- **AI review first.** An AI (a scheduled Claude routine, or a chat) reads the list, checks the real release notes
  and posts one review per update, with the machine line
  `<!-- house_brain_ai_update_review.v1 {"item": "app:<slug>@<version>", "verdict": "APPROVE", "summary": "..."} -->`.
  The item names come from the list's own machine line.
  - Only comments from the repository owner's account count.
  - A review cannot approve anything; your Approve tap still does.
- **What each verdict does:**
  - `APPROVE`: the usual path. Your phone asks, or a low-risk update installs by itself at night with
    `auto_low_risk`.
  - `HOLD` or `DECLINE`: nothing installs by itself. Your phone asks, showing the AI's recommendation.
  - No review after 48 hours: your phone asks anyway ("AI review: none"), and nothing installs by itself.
- `ai_review: false` switches the list and the gate off, and every update behaves as in 0.8.8.
- From 0.9.0 each read takes every page of the issue's comments (at most 1,000). In 0.8.9 the first read took only the
  oldest 100, so a review could be found hours late.
- From 0.9.16 new reviews are read on every poll, at most every 10 minutes, so the Maintenance page shows a posted
  review within about 10 minutes (before: at the next hourly update check). Asks and installs still wait for the
  update check.

## Updates waiting and "Ask me again" — from 0.7.2

The Maintenance page lists the updates that are waiting for you: asked and not answered (`waiting_reask`, with the
time it asks again), or a Core/OS review that is posted and waits for the release-note check hour
(`waiting_review_lead`). Rejected updates and versions that failed before are not listed. Each has an
**Ask me again** button.

**Ask me again approves nothing.** It only puts that update first in line: on the next poll (`poll_seconds`, default
5 minutes) your phone asks again, through exactly the same path as an `ASK_UPDATE_NOW` request, so every rule still
applies (Reject is final, the release-note hour for Core/OS, Core before the OS, a healthy Home Assistant, versions
that failed before, never this App itself) and the usual backup, update, health watch and automatic restore follow
your Approve. It counts against `max_approval_requests_per_day`; when today's limit is reached nothing is asked and
the result says so. Only your Home Assistant user can press it, only through Home Assistant (ingress), one at a
time; an unused one lapses after one hour. The result is posted on `report_issue` like other updates
(`asked_via: "page"`).

The status sensor `sensor.house_brain_maintenance_status` carries the same list: `pending_updates` (how many) and
`waiting_updates` (up to 10: kind `app`/`core`/`os`, slug for Apps, version, `asked_at`, `next_reask_at` in UTC,
state). Until 0.6.6 `pending_updates` was always 0.

From 0.9.78 it also carries eight small values for a session that can only read (counts, times and codes, never a log
message or an App name; a value that is not known is empty):

| Attribute | Meaning |
|---|---|
| `log_moves_open`, `log_moves_other` | Open problems, and entries in the other lists, moved to their lasting name since 0.9.74 (counted from this App's own audit file) |
| `log_lines_known` | Log lines the name memory holds now |
| `log_moves_last` | When the last move was (UTC) |
| `scout_last_result` | `pass` or `failed`: the Inventory Scout's last run, whoever started it |
| `scout_last_count` | How many Apps it listed (only after a pass) |
| `scout_last_reason` | Its reason code (only after a failure) |
| `scout_last_at` | When it ran (UTC) |

The Scout's result is read from its own log at most once an hour, and only for the time since the Pi last started.

## GitHub connection (no token to renew) — from 0.6.3

Open the Maintenance page and tap **GitHub connection** at the bottom. From 0.6.6 it takes three taps, also on
the iPhone:

1. **Connect to GitHub**: a new window opens and goes to GitHub with a ready-made private App "House Brain Maintenance Bot" (this
   repository only; Contents: Read, Issues: Read and write).
2. **Create GitHub App** (the green button). GitHub sends you back to this App's hand-off address, which keeps the
   key inside this App (you never see it) and opens the install page.
3. **Install**: only **home-assistant-whole-home** is selected already. A page says "Done"; go back to Home
   Assistant. Within one check the GitHub connection page says "signed in with the GitHub App".

The hand-off address is this App's port 8097 at the same address you use for Home Assistant (at home or over
Tailscale). It exists only while a Connect is pending (30 minutes after the page offers it, at most one hour after
you tap it) and answers nothing but GitHub's one-time return. Keep port 8097 in the App's **Network** section.

**The old token retires itself:** once the GitHub App has signed every call for 24 hours, this App revokes its old
hand-made token on GitHub (GitHub e-mails you that it was revoked) and never uses it again. Nothing to delete by
hand; clearing `github_token` in Configuration is optional. To keep the old token, set `retire_old_token` to
false before then.

If Connect does not work (for example port 8097 is not reachable): on GitHub open
**Settings › Developer settings › GitHub Apps › House Brain Maintenance Bot › Generate a private key**; the `.pem` file downloads. On this
page use **Upload key file** and pick it (type the App ID shown at the top of the GitHub page if asked).
Never paste the key anywhere else, and never screenshot the Configuration tab.

**Disconnect** deletes the key from this App only; delete the App on GitHub as well to stop it everywhere.
Passes last one hour and are limited to this repository; about 24 a day, at most 30 (then it stops until midnight
UTC; $0, GitHub Free).

## Credential warnings — from 0.6.3

Once a day this App checks GitHub sign-in for itself and for the Deployer (from the Deployer's status, never its
token). While an old hand-made token is still in use, it warns **30, 14, 7 and 1 days** before it expires: one push
per step, also in the morning summary and on the tracking issue. A failing GitHub App sign-in and "not connected"
are warned too. Once the GitHub App works, nothing is said about the old token any more.

It also reads the relay Worker's weekly self-test of its GitHub dispatch key (option `relay_credential_url`: leave it
empty and it is derived from `liveness_url`; `off` turns it off) and uses the same ladder; a failing key or a stopped self-test is a warning
with the exact fix path.

## Suspected leak? — from 0.9.13

If you think a key, token or password of the house was seen by someone else (a screenshot, a paste, a lost phone),
open the Maintenance page and tap **Suspected leak?** at the bottom. Nothing on that page shows a secret.

1. **Change the house keys now** (one tap): changes the Broker key of every App this App already changes by itself
   (Engineering Observer, Engineering Inspector, AI Access, Inventory Scout and this App's rotation key), one App at a
   time, each checked and undone by itself if it fails. The old key stops working within 24 hours. Nothing is asked
   on your phone; the result is posted on the report issue. Needs `key_rotation` on (no button otherwise).
2. **Change the rest by hand:** the page lists every other credential of the house with what to do, from the
   repository's credential list (read once a day). For a GitHub App key: **Disconnect** it on its GitHub connection
   page, delete that App on GitHub (github.com/settings/apps → the App → Advanced → Delete), then **Connect** again
   (3 taps).

Tell the AI which one you think leaked: it can file the changes it is allowed to make and give you the exact taps for
the rest.

## Backups you can trust — from 0.8.5

Every check reads the backup list it already reads; nothing is created, changed or deleted:
- **Complete:** your newest full backup contains every App that is running now, this App included (it holds
  the automatic-key state). Missing Apps are named in the morning summary.
- **Radio networks:** Zigbee2MQTT, Z-Wave JS, Matter, OpenThread and multiprotocol Apps were in a backup within
  7 days. Without one, a dead stick or SD card means re-pairing every device. (ZHA and Z-Wave in Home Assistant
  itself are part of every backup that includes Home Assistant.)
- **Automatic backups work:** if Home Assistant's last automatic backup did not finish, or a backup location
  reports an error, the morning summary says so.
- **Monthly backup report** (`backup_report`): newest full backup, its age, size, password protection, where
  its copies are, Apps included and missing, radio Apps and the automatic schedule. The first one comes right
  after you install 0.8.5.
- **Not checked:** whether your password opens a backup. This App never holds that password. Once a year, open
  one backup on another device to be sure.

## Housekeeping — from 0.8.7

Read-only checks of Home Assistant's own setup, in the morning summary like every other problem:
- **Failing automations:** the newest run of an automation ended in an error, and it failed at least twice in the
  runs Home Assistant keeps (5 by default). The summary shows Home Assistant's error text; open the automation,
  then **Traces**, to see the step. (An automation that cannot even load already shows up as a Home Assistant
  repair.)
- **Missing entities:** an automation refers to an entity that no longer exists, usually after a rename or a
  removed device. Checked once a day.
- **Error floods:** one error repeating 1,000 times a day or more.
- **Database size:** the history database is 2 GB or more, or grows 100 MB a day. The fix (keep fewer days,
  exclude chatty sensors) is a YAML change; the House Brain AI can prepare it for your approval.
- **Who fills the database** (from 0.9.2): while it is 2 GB or more, once a day the App counts how many history
  rows each sensor wrote in the last hour. The item then lists the 15 busiest sensors and the busiest sensor
  families (sensors sharing their last name word, for example `sensor.*_power`), each with an estimate per day.
  Only counts are kept; no sensor value is read into the report. An exclude list stops new rows and deletes nothing.
  Keeping fewer days deletes older history for good, so it is a separate decision.
- **Monthly housekeeping report** (`housekeeping`): automations and which fail, missing entities, automations
  turned on but not run in 90 days (seasonal ones are fine), the most repeated errors and the database size.

Nothing is changed: no automation is turned off, edited or run, and no history is purged.

## Pi health — from 0.8.6

Read-only checks of the Raspberry Pi itself, in the morning summary like every other problem:
- **Power and heat:** under-voltage and a CPU temperature of 80 °C or more. Under-voltage causes random restarts
  and corrupted disks: use the official power supply and a short cable; an SSD on USB can need a powered hub.
  From 0.8.8, under-voltage comes from the Pi's `rpi_volt` voltage sensor, because current Pi kernels no longer
  have the old throttle-flag file. A dip seen at any check stays on record for 7 days. Older kernels still give
  the full throttle flags. If a reading cannot be taken, the weekly score says why.
- **Disk:** new read/write errors reported by the system disk (SSD/USB disks; an SD card has no such counter and
  shows "not checked"), and how many GB a day are written.
- **App outliers:** an App at 90 % or more of its memory limit, or 90 % CPU, three reads in a row (at most every
  15 minutes). The fix is yours: restart it, check its log or look for an update.
- **App memory by day (from 0.9.77):** the same readings are kept for nine days, in MiB and as a percent of each App's
  own limit. After each UTC day (5 PM in Arizona) one table goes to the tracking issue: average, busy (95 %) and highest
  MiB per App, plus hour-by-hour averages for `tools/pi_app_memory_baseline.py --app-tables`. No phone message, no
  extra Supervisor call. Not measured: Home Assistant itself, the Supervisor, this App, the Inventory Scout, and swap.
  `pi_health: false` switches it off.
- **Weekly health score:** every Sunday after the morning-summary hour, 100 minus points for what is open
  (critical 15, Pi/backup 8, other warnings 5), with last week's score; on GitHub and one phone line.

**Pi firmware updates.** When the Pi's bootloader firmware has an update, the App posts one review and about an
hour later your phone asks "Update the Pi firmware?". One Approve (Face ID) covers the update and the one restart
it needs (Home Assistant is down for about 2 to 5 minutes): configuration check, firmware update, restart, then
the App checks the new firmware runs and reports the result. The Pi keeps a recovery copy of its bootloader.
Reject is final for that version; no answer asks again after `update_reask_hours`.

## Backup password watch — from 0.6.6

Backups hold every App's data, including the GitHub App keys. When the newest full backup (not this App's own
pre-update backups) is **not password-protected**, this App warns once with the fix: Google Drive Backup → Open web UI
→ Settings → backup password. It reads Home Assistant's "protected" flag and checks a backup's name only to recognise
a House Brain safety copy; it never reads a backup's contents and never keeps a name.

From 0.9.20 the Deployer's own safety copy before each install ("HBD … pre-deploy": Home Assistant settings only, no
password) counts as a partial backup. It never decides "not password-protected", "misses running Apps" or "no recent
full backup"; only your own full backups do (live 2026-10-18: the warning came back after every Deployer install).

## Deployer switch to the store — from 0.6.6

When the store **House Brain Deployer** is installed next to the old local one, this App asks once: "Switch the
Deployer to the store?". After **Approve** it:

1. copies the old Deployer's settings into the store Deployer (on the Pi; the old token too, which the new one
   retires by itself after its GitHub App works);
2. sets the old Deployer to start manually and stops it (it is kept);
3. starts the store Deployer and waits until it reports in (up to 20 minutes; an old Deployer counts as active for 15
   minutes after its last report).

Any problem puts the old Deployer back automatically. It never runs while the Deployer reports `DEPLOYING`. Seven
days later it asks separately whether to remove the stopped old Deployer. From 0.8.1 it keeps the old Deployer and does not ask while `keep_old_deployer` is on (the default; owner decision 2026-10-11). Then connect the store Deployer to GitHub
on its page (3 taps).

**A crash loop (from 0.9.79).** Once a minute the App notes whether Home Assistant answers. Three or more pieces of silence
that add up to about half an hour within the last hour count as "does not answer", also in the moments when it does. Ten
minutes of answers without a break end it, and the count starts again from nothing. Not counted: an update or a restore, a
restart, stop, start or rebuild that somebody asked for (you, the Deployer, this App), and minutes in which the Supervisor
itself does not answer. The Supervisor's own rescue of a crashed Home Assistant does count. When Home Assistant answered
between two pings, the Worker's 15 minutes start again, so two short restarts are not one long silence. If this App cannot
judge (for example because a file of its own is damaged), that counts as "not known" and ends after 15 minutes.

## History archive — from 0.9.54

Home Assistant keeps detailed history for 40 days. From 0.9.54 this App saves every day before it is deleted, compressed,
under `/share/house_brain_history_archive/` (one `.jsonl.xz` file per UTC day, a `.meta.json` next to it and
`index.json`). It runs once a night between 02:00 and 05:00, archives the oldest missing day first and needs no tap.
It reads Home Assistant read-only and never reads people, trackers, cameras, locks, alarm panels, zones, free-text
helpers or health sensors. A day is written whole or not at all, and never rewritten. Nothing is written while less
than 20 GB is free. Turn it off with the option `history_archive: false`. About 4–10 MB a day (estimate, to be
measured by the first run).

From 0.9.72 a sensor that did not change all day is kept. Home Assistant deletes even a sensor's only saved value
after 40 days, so a sensor steady for that long has no history left for the day. Such a sensor is copied from the
day before, as one value at midnight marked `carried_from`, only when Home Assistant shows the same value now and no
change during the day (a restart after the day ended does not stop it). A sensor that was in the day before, is
still in Home Assistant and has no history that cannot be carried is named in the day's `.meta.json`
(`gone_since_previous_day`), and the nightly result starts with `ENTITY_DROP <day>`; the upload copies these fields
and adds `entity_drop`.

From 0.9.73 the newest night's unexplained drop is also one warning in the problem list, the Messages list and the
morning summary (no phone message of its own; the usual one push after 7 days open still applies). It reads only the
archive folder's own records (`index.json` and the last 40 days' `.meta.json`, re-read only when `index.json`
changes), lists the first 5 names per day, and leaves by itself after the next night with no gap or once the newest
night is more than 48 hours old. A night when Home Assistant's current values could not be read has its own title.

**From 0.9.78:**

- **Hourly statistics are kept too.** Each day's file also holds that day's hourly long-term statistics (lines with
  `"p": "hour"`, next to the 5-minute lines with `"p": "5minute"`). Home Assistant keeps those for ever, but only in its
  one database. Before the day is finished, the App rebuilds the hourly series from the file alone and compares them with
  a second read from Home Assistant; the day's `.meta.json` has the result (`hourly_check`) and the night's log line says
  how many series match. Day files from before 0.9.78 stay as they are; they have no hourly lines.
- **A partial day is marked.** Home Assistant answers a full day with every sensor's value at the start of the day. If
  the first value of the whole house comes more than an hour later, its history database was new that day. The day's
  record gets `partial_day` (first value, hours covered, days before it without any copy), `index.json` gets
  `"partial": true`, and one warning stands in the problem list until the next whole night. No steady sensor is copied from
  the day before on such a day: "no history" then means "not known". What 0.9.78 does not see: a gap in the middle of a
  day (0.9.79 does, below).
- **Cost:** about 20 more reads a night for the copy and 20 for the check, and well under 1 MB a day (measured on this
  Pi on 2026-10-24: 1,001 series, 19,717 hourly rows, against 232,805 five-minute rows already kept).

**From 0.9.79, what the copy does not know:**

- **Left out on purpose.** Three small packages tell Home Assistant not to save some sensors. The App has a copy of these
  lists (`hbm/leftout.py`: "busy v1.4-R5", "climate v1.0-R1", "cooling v1.1-R2"). In the day file such a sensor's line is
  marked `left_out` (list and version) and `left_out_from` (seconds); the day's record counts them
  (`left_out_on_purpose`), and `gone_since_previous_day` names one that disappears under `left_out_ids`, not as
  unexplained. The summary for the AIs gives no average and no series for the hours in which it was not saved. If a
  sensor on a list has a new saved value after all, the App believes the value, treats it like any other sensor and says
  in the night's result that the list is not true for it. **When a list changes on the house, this App needs a release
  with the new list**; until then a newly left-out sensor gives the old "missing" warning once.
- **Only a starting value.** A line with `start_only` holds just the value from before the day. Home Assistant does not
  say how old it is. For a sensor that is saved this means "it did not change".
- **A hole.** More than an hour in which the whole house saved nothing gives `holes` in the day's record (start and end in
  seconds, to the minute), `"partial": true` in `index.json` and the same one warning as a partial day. It cannot tell a
  Home Assistant that was off from a database put back from an older copy; for the history both mean "not known". Nothing
  is copied from the day before on such a day, and the summaries do not draw a value through the hole.
- **The upload** copies all of this, puts `not_known` (from, to), `start_only` and `left_out` into each sensor's
  summary, and no longer calls a day marked partial an unexplained drop. The README of the data repository explains the
  marks and goes out once with the next day. Days already stored are not changed.

## Reading this App's own audit record (AUDIT_LOOKUP) and the summary timing line — from 0.9.63

An assistant can ask this App, through the request branch, to read its own audit file (`/data/audit.jsonl`) for
named events: job `AUDIT_LOOKUP` with `events` (one to five names like `PROBLEM_SUMMARY` or `ESPHOME_*`), `since`
and `until` (UTC, at most 7 days apart). It only reads; it asks you nothing and changes nothing. The result on the
tracking issue lists at most 200 matching records, each with secrets, addresses and long identifiers removed, plus a
count per event name.

The morning summary (on GitHub, not the phone push) also carries one timing line: the hour it was due (the option
`digest_hour`, default 8), when it was built, and how long before it the previous problem check ran. If your
summary comes later than you expect, this line says whether the hour setting or a late check is the cause.

## Results that never get lost — from 0.9.61

Every post this App makes on the tracking issue (results, morning summaries, update lists, batch posts) is kept on
the Pi until GitHub has it. If GitHub cannot be reached, the post waits in `/data/outbox.json` and is sent again
after 5 minutes, 30 minutes, 2 hours, then every 6 hours, and it is never thrown away. A post that arrives late says
"Sent late" at its end with the time it was written. Each post has a hidden id on its heading line, so a post GitHub already
has is not posted twice.

What you can see:

- the status entity: `posts_owed` and `posts_owed_oldest_hours` (0 when all is well), `update_mode`, `time_zone` and
  `time_zone_ok`;
- the morning summary: one line "This App runs with `update_mode: …`, time zone …; no post waiting to reach GitHub";
- one phone message a day if a post has waited more than 6 hours: check the GitHub page of this App.

A phone ask that nobody answered is reported as **no answer**, not as a decline: nothing was refused, and the item
waits on the Maintenance page as before.

After the update to 0.9.61 the App posts one "results check": results of the last 14 days that never reached the
tracking issue, and the posts its log says failed.

## History upload (for every AI) — from 0.9.60

The archive above stays on the Pi. From 0.9.60 this App can also copy each archived day, once, to a **private GitHub
repository of your own**, so every AI you allow (cloud chat AIs too) can read the history. It is off until you set it
up. Your main code repository stays read-only to the house: the upload has its own repository and its own token.

Setup (about 5 minutes, free):

1. On GitHub, create a new **private** repository, for example `nine95nine/house-brain-history`. Tick "Add a README"
   so it has a default branch.
2. GitHub → Settings → Developer settings → Fine-grained tokens → **Generate new token**. Repository access: **Only
   select repositories** → just the new history repository. Permissions → Repository permissions → **Contents: Read
   and write** (nothing else). Pick an expiry you are happy with and copy the token.
3. Settings → Apps → House Brain Maintenance → Configuration: set `history_upload_repo` to the repository name
   (`owner/name`) and paste the token into `history_upload_token`. Save. Do not use the main repository: it is refused.
4. Wait for the night (02:00–05:00), or ask an AI to send the job `HISTORY_UPLOAD` with `from`/`to` days for an
   immediate catch-up.

What lands there, one commit per day: `days/YYYY/MM/YYYY-MM-DD.jsonl.xz` (the full day with secrets scrubbed), its
`.meta.json`, the day's summary in 64 small files `summaries/YYYY/MM/DD/00.json.gz` … `63.json.gz` (averages, a
5-minute series, time in each state; an entity's file number is `int(sha256(entity_id)[:8 hex], 16) % 64`) with an
`index.json` beside them, and the repository's `index.json`; a `README.md` there explains the formats. Attribute keys such as `entity_picture`, `token`,
`api_key`, `password`, `secret` (and any key ending `_token`, `_key`, `_secret`) are removed, and text that looks like
a secret becomes `[redacted]`. At most 10 days are uploaded a night; a file over 50 MB is skipped with the reason.
If the upload fails (for example the token expired), a problem "The nightly history upload could not run" appears and
the App tries again the next night. To stop: empty `history_upload_repo`.

## Decide in one sitting: the Maintenance page first, one noon push — from 0.9.64

Your phone no longer asks about each item. Anything the Maintenance page can decide is listed there at once under
**Needs your decision** (approve or decline it there). At the summary hour (`digest_hour`, noon in this house) one
push says **"Maintenance: N to decide"** and opens the page; the summary on the tracking issue lists the same items
with their AI review verdict, and one line counts phone asks in 24 hours, page decisions in 7 days (median wait) and
how many still wait. From 0.9.79 the number leaves out what needs no answer: the weekly update ask and the updates on its
list, which install as planned without one. They stay on the page.

Your phone still asks at once for: a Core update that fixes a security advisory in the installed version, a safe fix
for a **critical** problem (from 0.9.67: until 3 of those asks in a row for the same problem go unanswered; then it
waits on the page and in the noon "to decide" list, and rings again only if the problem changes, clears and comes
back, or you start it), the reload or undo after an update broke something, the OS roll-back after a failed boot,
anything you start from the page ("Ask me again"), and asks the page cannot decide (staging a local App source, the
weekly batch, a restore drill, the ESPHome switch, moving an App to the store build).

**Known, leave it (30 days):** on an open problem in the Messages list that is not critical. It leaves the noon
summary and the weekly health score for 30 days and stays listed as "known, left alone until …". It comes back
earlier if the problem turns critical, and ends when the problem clears. It changes nothing in Home Assistant.

**Health score:** the weekly post shows the house score (known problems not counted) and a second number, "Waiting
on you: N decisions, oldest D days".

**Silent scheduled reports (`SENTINEL_SILENT`):** once an hour the App checks that the nightly main test suite report
("### Nightly main suite sentinel") appeared on #454 in the last 30 hours and the weekly Sense audit ("**Weekly Sense
audit") on #1261 in the last 8 days. A missing one is a warning in the problem list with what to look at; it clears
when the next report appears. It only reads GitHub.

From 0.9.71 the nightly report has a deadline instead: it must be posted by 7 AM Arizona time (14:00 UTC) by the
repository owner's account, and only a report created after 2 AM that day (09:00 UTC) counts. The App reads #454
once more right after 7 AM, and a missing report is pushed to the phone once ("Last night's code check didn't post
on #454 by 7 AM"; after more nights, "… for N nights"). It clears when the next report appears. The weekly Sense
audit keeps the 8-day rule and stays in the list only.

From 0.9.67 the extra lines of the noon summary ("Decide:", "Asks:", settings, "Timing:" and the like) have their
own heading, **Also in this report**, on the tracking issue, and their own block in the phone text, instead of
appearing under "Cleared since last report".

To go back to the old behaviour, install 0.9.63 from the store (no option switches page first off).
