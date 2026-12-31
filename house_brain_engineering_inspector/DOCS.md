# House Brain Engineering Inspector

Version 0.2.40. The house's read-only "eyes" for the owner's AI helpers.

## What it does

Every 5 minutes, in export mode, it reads Home Assistant, removes private details and sends one summary (a "snapshot")
to the owner's private House Brain mailbox. ChatGPT and Claude read that mailbox through the read-only House Brain
connection. The mailbox keeps only the newest snapshot.

It never switches, changes, restarts or installs anything in Home Assistant. Every Home Assistant request it makes is a
read. The only thing it sends out is the snapshot, and only to the address in its settings.

## What is in a snapshot

- **Sensor values** (and a short, exact list of thermostat, weather, switch, light, helper and timer values). Which ones
  is decided by the owner-reviewed read rules, `contracts/house_brain_entity_read_policy.v1.json`. Never: people,
  phones, cameras, locks, alarms, presence, health data, location, or anything whose name or text looks private.
- **Which House Brain Apps run** (from 0.2.39): `apps_running` and `apps_other` of `sensor.house_brain_family_status`. The
  first names the Apps that run, the second every other App with one word (stopped, error, unknown and so on). Both come
  from Systems AI's list, which Maintenance passes on at most every 30 minutes; `digest_at` says how old it is, and a
  list older than two hours reads "not shown". Systems AI
  itself, the Family Map and the pool bridge are not on that list.
- **Up to 24 hours of changes** for a short list of sensors (at most 60). From 0.2.40 this includes the 13 weather advisory sensors (hb_weather_*) and the garden and patio Bluetooth, Weather Underground publishing and own-station quality statuses.
- **Bluetooth health:** the name, type and free slots of each scanner. No device addresses.
- **Storage health** (read once an hour): operating system version, disk space, and whether Home Assistant calls the
  system healthy.
- **Pool panel readings** from Home Assistant's own Jandy iAquaLink diagnostics: every 15 minutes, every 5 minutes while
  the spa is in use. No serial number, account or address.
- **Home Assistant's version number**, as `sensor.house_brain_home_assistant_core_version`. That name exists only in the
  snapshot; you will not find it in Home Assistant.

Names of people become neutral labels ("bedroom 1"). A text that still looks private is left blank and counted.

## Settings

| Setting | Meaning |
|---|---|
| `entity_snapshot_mode` | `off` (default): one count of entities and package files, then it stops. `dry_run`: lists in the log which sensors would be sent, sends nothing. `export`: sends a snapshot every 5 minutes. |
| `broker_entity_url`, `entity_write_key` | The mailbox address and its key. Needed for `export`. The key is never shown in the log. |
| `family_light_pilot` and its two settings | A separate one-time report of two living-room fan lights. Off by default. It needs its own key and `entity_snapshot_mode: off`. |

If the settings file cannot be read, the App stops and its log says `ENTITY_SENDER_OPTIONS_UNREADABLE` or
`ENTITY_SENDER_OPTIONS_INVALID`. Save the settings again on the Configuration tab.

## What it keeps

One small file per spa session (a few KB) in its own private folder, `/data/spa_sessions`: the newest pool panel reading
of that session. It is read again after a restart. A newer reading of the same session replaces the older one; the file of
an earlier session is never changed or deleted. Home Assistant's backups of this App include the folder.

## Reading the log

One line per snapshot, with counts and codes only, never a value, a name or the key.

| Field | Meaning |
|---|---|
| `status` | `ENTITY_SNAPSHOT_STORED` is good. "not sent: the previous send is still running" means the send before it has not ended; only one runs at a time, and `sends_skipped` counts them. If it keeps growing, restart the App. |
| `body_bytes`, `max_body_bytes` | The size of this snapshot and the most that fits. |
| `history_status`, `history_row_cap` | `ENTITY_HISTORY_INCLUDED` is good. `ENTITY_HISTORY_TRIMMED` means the changes were shortened to fit, to the newest `history_row_cap` per sensor. |
| `spa_capture` | `saved` or `loaded` is good; `failed` or `refused` means that reading is only in memory. |
| `diag_words_blanked` | How many Bluetooth or storage words were left blank by the privacy filter. |

## Going back

Reinstall the previous version from the backup Home Assistant makes before an update. An older version ignores the
`spa_sessions` folder.
