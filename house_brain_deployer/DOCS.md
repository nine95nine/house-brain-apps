# House Brain Deployer

Installs Home Assistant **package files** that an AI (Claude, ChatGPT, Codex, Grok or Gemini) has requested in the
House Brain GitHub repository — but only after **you** approve on your iPhone, twice:

**How to answer:** tap the notification. The Home Assistant app opens the **Deployer** page with a big
**Approve** and **Reject** button. Opening the page does nothing by itself. (Press-and-hold on the
notification also shows Approve / Reject.) One-time setup: on this App's **Info** tab turn on
**Show in sidebar**, so the notification can open the page.

1. **Approve deploy?** — nothing changes until you tap Approve.
2. **Approve restart?** — the new files are installed and config-checked; Home Assistant restarts
   only when you tap Approve.

No answer = No. On failure, the old files are restored while the Deployer still holds its write
lease (and, if Home Assistant was already restarted, it is restarted once more on the old files).
If the write lease is lost, it stops touching files and keeps the recovery intent for a fresh,
authorized recovery. You get a result notification.

## Dell AI instructions: only the model and versions that passed review (source v0.3.73)

From 0.3.73 a request can choose only the model the Dell's graded test passed (`qwen3:4b-instruct-2507-q4_K_M`).
`qwen3:8b` failed a safety question in that test (asked "Is anything wrong with the house?" while the installer was
held, it began "Nothing is wrong"), so a request naming it is refused before you are asked. If the Dell's agent is on
`qwen3:8b` (for example chosen by hand), an update moves it to the 4B model, and an update that fails puts the agent's
own model back. A version its own review withdrew (1.1-R5, which told the time in UTC) is refused too. The texts read
from the repository are kept only while that one request runs, so going back from a repository version is a request
of the same kind (v2) naming the older version, for example 1.1-R4.

## Dell AI instructions: withdrawn versions and reviews (from 0.3.76)

The list in the repository (`dell_instructions_catalogue.v2.json`) can now also say that a version is withdrawn, which
models passed its test, and which review record covers it. The Deployer reads this from `main` as it is at that moment,
so a withdrawn version is refused even when a request names an older commit. The list can only narrow what the App
allows. A version without a full review of exactly that text is refused before you are asked; the approval names the
review. The versions built into the App (1.1-R2 to 1.1-R4) and 1.1-R6 keep the reviews they have.

## Dell AI instructions from the repository (source v0.3.72)

Newer instruction versions for the Dell's AI no longer need a Deployer release. They are kept in the House Brain
repository (`production/candidates/companion-offline/`, listed in `dell_instructions_catalogue.v1.json`), reviewed
and merged like any other change. A request names the version, the model and the exact commit on `main`; the Deployer
reads the list and every file at that commit, checks each fingerprint and size, and only then asks you. The approval
shows the version, its fingerprint and where it came from. In 0.3.72 the model could be the original 4B one or
`qwen3:8b`; from 0.3.73 only the 4B model can be chosen (see above). No device control either way; if the Dell does
not answer the test question afterwards, the old instructions and model are put back.

## Dell AI instructions update and dashboard button (source v0.3.66; 1.1-R4 added in v0.3.67)

One closed request switches the Dell agent's instructions to another approved version ("1.1-R4" adds house-wide summaries, "1.1-R3" adds the pool
temperature, pool water verdict and pool summary; "1.1-R2" puts the old one back), after you tap Approve. It reads
the agent's settings first and stops, changing nothing, if the agent has AI tools selected, uses another model, or
holds instructions that are not an approved version. It asks the agent one test question afterwards; if there is no
answer, the old instructions are put back.

Dashboard changes can now add a button that opens Assist on "House Brain (Dell)". The button must name that one
assistant; the Deployer checks, before your tap and again after it, that the assistant is the Dell's and cannot
control anything.

## Dell AI set-up (source v0.3.65)

One closed request connects Home Assistant to the AI on the Dell laptop (at its reserved home address), after you tap
Approve. It adds the Ollama integration, then a conversation agent "House Brain (Dell)" with the instructions you
approved (1.1-R2) and NO AI tools, so it can explain but never switch anything. It stops before saving if the agent
form has a field it does not know, or if the model is not already on the Dell (Home Assistant would download it). It
asks the agent one fixed test question and reports the answer, then adds the voice assistant "House Brain (Dell)",
which is not made your default. Any failure deletes what it added. Nothing else can be named in the request.

## Long-text check (source v0.3.64)

Before it asks you anything, the Deployer checks every new package file for text that could pass Home Assistant's
limit of 255 characters for a state (a longer state shows as "unknown"). It uses the same checker as the repository
and reads your other package files so a sensor that prints another sensor's text is measured properly. A file that
could pass the limit is refused with "STATE_TOO_LONG", naming the sensor and how long it could get; nothing is asked
or changed. A file it cannot read is refused too ("STATE_LENGTH_UNREADABLE"). Sensors on the repository's known list
pass and are named in the approval message. Undo is never checked: putting old files back always works.
From v0.3.69 the result note on GitHub also shows how long the check took ("255 check: PASS in … ms", with the number
of package files read and sensors judged), and History keeps the same numbers as "STATE_LENGTH_CHECKED".

## Spa restart hold (source v0.3.62)

The Deployer never restarts Home Assistant while `binary_sensor.house_brain_restart_hold` is on (a spa session is
running, or it is the weekend spa window). It checks before it changes anything and again right before the restart, and
waits up to 90 minutes. If the hold is still on, nothing is changed, or the old files go back, and the result says
"RESTART_HOLD_ACTIVE". Restarts that put old files back are never held. Without the sensor nothing is held.

## Weather add-on install (source v0.3.58)

One closed job: replace the running copy of the weather add-on (`hb_weather_observer`) with a reviewed, merged
version. It cannot touch any other add-on or integration.

1. **Approve deploy?** names the old and new versions and the merged commit. Nothing changes until you tap.
2. The Deployer makes a backup, moves the old copy aside (kept in `/config/.hbd_integrations/`), puts the new copy in
   place and runs the configuration check.
3. **Approve restart?** Home Assistant restarts only on your tap.
4. For up to three minutes it checks that the add-on loaded the new version, that every weather set-up came back and
   that the add-on logged no crash. If any check fails, the old copy goes back and Home Assistant restarts once more
   on its own. The new copy is kept beside the old one for review, never deleted.

It stops before asking you if the version on the Pi is not the one the request expects, if the add-on is not running,
or if the files do not match what was reviewed.

## D5 view badges and promote readouts (source v0.3.55)

A transplant request (`house_brain_dashboard_transplant_request.v1`) can also carry `append_view_badges` operations:
`{"op": "append_view_badges", "source_view": "<path or index>", "source_key": "badges" | "header.badges",
"badges": "all" | [ascending indices], "target_view": "<path or index>"}`. The chosen badges are copied unchanged from
the source view onto the end of the target view's **`badges`** list, at most 40 per operation. That is the only place
Home Assistant draws badges; a view's `header` is never written. A badge already on that target view is refused
(`BADGE_ALREADY_ON_TARGET_VIEW`), never skipped silently, so name the indices you want. Your phone counts the parts
("3 badge(s)") and lists every entity, control and action as for any transplant. After any transplant, revise that
dashboard with another transplant or a promote: replace re-checks everything with the card rules and refuses copied
content. Promote now also tells you which **readouts** (entities that cannot change the house) it removes: the list
when it fits one tap, otherwise the count.

## D5 promote and adopt (source v0.3.53)

`house_brain_dashboard_promote_request.v1` makes one D5-created dashboard an exact copy of another D5-created dashboard
(both must still be exactly as D5 last wrote them); the phone shows which controls the copy adds or removes. Use it to
revise a dashboard that holds copied sections: build the next version at the test dashboard, look at it, then promote.
With `rebase_navigation` the test dashboard's own links (`/home-command-center/...`) become `/home-center/...` on promote.
`house_brain_dashboard_adopt_request.v1` is for after you edit a D5 dashboard yourself: one tap keeps your version and
lets D5 revise it again later. Adopt changes nothing.

## D5 replace-own and verbatim transplant (source v0.3.52)

Not available on 0.3.50 or older. Two more closed request types, both only for a dashboard **D5 itself created** and only
while it still holds exactly what D5 last wrote (`provenance_request_id` names that D5 request; the Deployer checks its
own ledger and the request file's SHA-256; an owner edit in the UI makes the request fail with
`D5_OWNED_CHANGED_SINCE_LAST_WRITE`). `house_brain_dashboard_replace_request.v1` replaces the whole config (same closed
card rules as a create). `house_brain_dashboard_transplant_request.v1` appends whole sections/cards copied byte for byte
from another dashboard bound to its live hash; the source is never written; templates and custom cards are copied as
they are (owner decision 2026-11-22), and every copied control is declared and shown on the owner's phone. Both take a
partial backup and keep an Undo copy (the existing dashboard undo request puts the previous D5 state back). In an
`entities` card a row of a house-changing entity must say `type: simple-entity` (or `attribute`), and such a card may
not show the header toggle.

## Dashboard Steward D5 create/patch (source v0.3.50)

This new feature is **not available on a still-running 0.3.49 or older App**. Source v0.3.50 adds two closed request types: `house_brain_dashboard_patch_request.v1` and `house_brain_dashboard_create_request.v1`. After a genuine owner-authenticated **Approve Deploy** action, it can append presentation cards/sections/views from one closed set of **native display cards** (R2: heading, tile, entities, glance, button, sensor, gauge, history-graph, weather-forecast, markdown, conditional, grid and stacks; tap/hold actions only open more-info, do nothing, or navigate) or create a new hidden/admin-only storage dashboard. It does not remove or replace existing controls, retarget sensors, hide views, change PIN/Z-Wave/locks, restart HA, or change package files. Existing Dashboard scan/rename/undo request types remain supported separately.

Before proposing any dashboard change, an AI must compile a deterministic candidate against the exact baseline, include SHA-256 baseline/candidate digests and a bounded proposal ID, and pass the independent structural No-Loss checker. The claimed `owner_binding` fields in a GitHub request do **not** authorize any action; only the authenticated owner tap does. Deployer checks again after approval, takes a partial backup, writes an Undo copy for patches, and verifies the resulting dashboard SHA. A durable D5 intent survives a restart, but a crashed operation is **never replayed**; the actual state is reconciled read-only and uncertain outcomes freeze for manual recovery.

**Qualified scope is intentionally narrow (R2).** A card for an entity that can change the house is refused unless the request names it in `allowed_control_entities` (your phone shows the names) and its actions are explicit; service calls, targets, URL actions, custom cards, iframes, strategies and templates are refused; a created sub-view must be reachable from a top-level view; sections views are accepted on create only. Advanced Dashboard Steward operations (entity-controlled graph/gauge, remove/replace, sensor repoint, user-approved removal, full twelve-point NDEC, registry-backed entity identity and dynamic AI YAML) are not silently supported merely because the Dashboard Steward App can propose them. They must pass distinct independent NDEC, registry and native HA compatibility tests before a future release can execute them. Review [PR #1642](https://github.com/nine95nine/home-assistant-whole-home/pull/1642) for the current source and tests. This draft remains unmerged until separately approved. The complete Kwikset owner-PLAN bridge is planned only in a subsequent stacked **0.3.51** source release; all Plan, Deploy and Restart approvals remain separate.

## Lookups (read-only)

An AI can also ask to **look something up** (for example current sensor readings). You get
**"approve lookup?"** showing the exact read-only template; after you approve, the result is posted to
the GitHub issue. Lookups can never change anything.

From 0.3.29 a lookup can also read the **Z-Wave settings** (configuration parameters) of one device, named by
one of its entities. The approval message says so and names the entity. The Deployer asks Z-Wave JS for the
values it already holds (no message is sent to the device, nothing is written) and posts only each parameter's
number, name, value, unit and default.

From 0.3.34 a lookup can also ask for two more read-only parts. Each one is named in the approval message, and
nothing is read before you approve:

- **History** (`history_entities`, up to 16 entities, `history_days` 1–7): one Home Assistant history read,
  posted as compact state changes (code `HST1`).
- **Sense device tags** (`sense_device_tags: true`): one read of Sense's device list using Home Assistant's own
  Sense login. The Deployer reads only that login from Home Assistant's config entries (the only private-store
  file it may read), never logs in, refreshes or logs out, and posts device names, icons and a fixed list of
  tags (type, created and first-used dates, listed/merged/hidden flags, Sense's own name hints). No ids and no
  token leave the house. A Sense name or type is a hint, not proof of what a device is.

From 0.3.35:
- **Every part fits.** With other parts, the template output keeps at most 4,000 characters, and the parts share
  the rest. A history always ends with `END`, and an entity that does not fit is `SKIPPED`. A long list says how
  many lines did not fit. To get the whole bound for one part, file it on its own.
- **Sense renew.** Home Assistant keeps its fresh Sense token in memory only, so the stored one expires. When
  Sense answers 401, the Deployer renews once with Home Assistant's stored refresh token, exactly as Home
  Assistant does at every start, and reads again. It never uses a password and never logs out. The output says
  whether Sense kept the refresh token unchanged.

From 0.3.38 a lookup can also read Home Assistant's **long-term statistics** (`statistics_entities`, up to 16;
hourly up to 31 days, daily up to a year, monthly up to 3 years): the mean, min, max or change per period, posted
as compact rows (code `STS1`). It is read-only and named in the approval message. Use it for power and energy
sensors, whose values are too varied for the on/off history.

From 0.3.41 it can also read the **5-minute statistics** of the last 40 days (`statistics_period: "5minute"`,
`statistics_hours` up to 24), and any statistics window can start at a fixed time (`statistics_start`, UTC). Use it
to look at a short event, for example a few hours of house power around an alert.

From 0.3.36 each Sense device is one short line: its type, any flag that is not the default (`hidden`,
`always-on`, …), Sense's expected always-on watts (`AO=…W`), its first name guess, the created and first-used
dates (`c=`, `f=`), merges, combined devices by name, and Sense's top 3 name hints. All 70-odd devices fit in
one lookup.

From 0.3.63 a lookup can also **list the package files** (`package_hashes: true`): for each `.yaml` file at the top
of `/config/packages` its size and fingerprint (SHA-256), plus the names of any link, folder or other file, and how
many backups and hidden files there are (code `PKG1`). It is read-only and named in the approval message: no file
content leaves the house, a link is never followed and a folder is never entered. If every fingerprint does not fit,
the list uses the first 16 digits of each; if even that does not fit it says the list is incomplete. An AI compares
the list with the repository record (`tools/package_hand_edit_sweep.py`) to find files changed by hand on the house.

## Dashboards: scan and rename (0.3.43)

- **Scan** (`house_brain_dashboard_scan_request.v1`): read-only. After your Approve, it lists your dashboards and
  counts where the named entities appear, and which automations and scripts use them. Only counts, keyed
  fingerprints (`tag=`, 0.3.56) and entity ids are posted; no dashboard content. The tag is an HMAC-SHA256 under a
  key kept only in this App's `/data`, so it cannot be used to guess a PIN or password in a dashboard (0.3.43-0.3.55
  posted a plain SHA-256, which could).
- **Rename** (`house_brain_dashboard_rename_request.v1`): one dashboard, named entity ids replaced by new ones. It runs
  only if the dashboard is unchanged since the scan (its tag equals the `expect_config_sha256` you copied from the
  scan; a scan made before 0.3.56 is refused, scan again) and the number of replacements matches. Your phone shows the
  dashboard, the renames and the count. After Approve: a Home Assistant backup, the old dashboard kept for Undo, the
  save, and a check that the saved dashboard is exactly the renamed one. No restart.
- **Undo** (`house_brain_dashboard_undo_request.v1` with `undo_of`): puts the old dashboard back, but only if nobody
  has edited it since the rename. YAML-mode dashboards cannot be changed (Home Assistant refuses the save).
- **Messages page** (0.3.74): live text (a template) on a new page is refused, with one exception: the reviewed Messages
  page, matched letter for letter by its fingerprint. Your approval names it: "Shows live text, read only". It only
  shows the phone messages already sent.
- **MacBook update** (`house_brain_mac_install_request.v1`, 0.3.75): after your Approve, the Deployer signs a note that
  names the exact files for one of three services on the Sessions MacBook. The MacBook's own installer checks and
  installs them, or refuses, and tells you. It works only after the MacBook was set up once
  (`ops/macbook/mac-install/README.md`). The note counts once and for 30 minutes. Only one update waits at a time. If the
  App is removed and installed fresh, it makes a new key and the MacBook must be set up again.
- **Snapshot** (`house_brain_dashboard_snapshot_request.v1`, 0.3.54): read-only. After your Approve it reads every
  dashboard and the entity list and posts a copy of all dashboards on the request's issue, as `DSNAP1` comment parts
  followed by the usual result. Values that look secret (tokens in addresses, keys named like `api_key`) are replaced by
  `<set>`. Nothing in Home Assistant changes. At most one posted snapshot per 24 hours; a re-ask is refused (file a new
  request). A chat rebuilds and checks it with `tools/dashboard_steward/snapshot_unpack.py`, which also computes the
  coverage ledger with the Dashboard Steward's own rules.

## Stop recording busy entities (0.3.31)

A package may contain **only** `recorder:` → `exclude:` → `entities:` and/or `entity_globs:` lists. Home Assistant
adds those to your recorder exclude list, so the named entities stop getting new history rows; **nothing is
deleted** and how many days are kept is unchanged. The approval message lists them ("stops recording N entities
(deletes nothing)"). Any other recorder setting (days kept, include, database) is still refused. To undo, use
**Undo this install** or retire the file.

## House Brain Companion set-up (0.3.30)

Two fixed requests set up the House Brain Companion (the free explain-only AI) without you typing anything:

- **Companion key:** the Deployer makes a random key on the Pi and keeps it only in its own private storage. It
  posts just the key's fingerprint (a SHA-256), which the Companion Worker uses to recognise the key. Nothing in
  Home Assistant changes, so this one does not ask you.
- **Companion set-up:** you get **"set up the Companion?"**. After you approve, the Deployer adds the llama.cpp
  integration for the Companion with that key, turns its device control **off** (and checks that it is off), and
  adds a voice assistant called **House Brain Companion**. If anything fails, it deletes the entry it made. The model
  and assistant name are fixed in the Deployer, and it accepts only the one Companion address it was built for
  (checked by fingerprint); a request cannot change them. Then, in the Home Assistant app:
  Assist, choose "House Brain Companion".

## What it can and cannot do

- Generic deployments write only `/config/packages/<name>.yaml` files and keep the old copy as `<name>.yaml[.tag].bak`.
- 0.3.9 adds one fixed repair: remove an obsolete HTTP block from `configuration.yaml` after confirming the migrated Network settings already match. The AI receives hashes, never the configuration contents. You approve inspection, then separately deployment and restart. Unsupported files or mismatched settings are refused.
- 0.3.24 adds one fixed tidy: rename `house_energy_brain_v1_1.yaml copy.bak` (the space in the name) to `house_energy_brain_v1_1.yaml.copy.bak`. Same bytes, one Approve tap, backup and checks first, no restart. A request cannot name any other file.
- 0.3.77 adds one fixed tidy: old backup copies in the packages folder move into one dated archive folder, copied and checked first, after one tap (see "Put the old backups away"). A request can name no file and no folder.
- Cannot touch `secrets.yaml`, `.storage` files or other Apps. Dashboards change only through the 0.3.43 rename above (Home Assistant's own dashboard save, one dashboard, named entity ids only, after your Approve and a backup). No arbitrary root configuration editor or HTTP settings mutation is provided.
- 0.3.58 adds the weather add-on install above: one integration folder (`custom_components/hb_weather_observer`), its files only from a merged commit, two taps. It cannot add, change or remove any other integration.
- 0.3.30 adds the Companion set-up above: one integration (llama.cpp), one URL, one model, no control API, one voice assistant. It cannot add or change any other integration, agent or assistant.
- Never turns anything on or off. It only sends you notifications, makes a partial backup, runs the
  configuration check and (after your second tap) restarts Home Assistant.
- Opens no port on your network. Its approval page is reachable only inside the Home Assistant app
  (ingress), and only your account can decide.
- Tapping an approval push opens this Deployer's own page (from 0.3.14 also for a store install). If the App
  cannot tell its own name, the push says "Use notification actions or Open Web UI" and the Approve/Reject
  buttons on the push still work.

## Options

For a fresh install, fill in both `notify_service` and `owner_username` before saving or starting.
They must be your actual phone notification service and Home Assistant login username; they are
required even when using GitHub App authentication. From 0.3.10, leave `github_token` as the empty
string when connecting through the GitHub App. Keep **Show in sidebar** enabled on the active
Deployer so a notification tap can open its approval page. Existing saved options stay unchanged.

| Option | What to enter |
|---|---|
| `github_repo` | Leave as `nine95nine/home-assistant-whole-home` |
| `github_token` | Optional from 0.3.6: only needed until the GitHub App is connected (see **GitHub connection**). A fine-grained token: only this repository; Contents: Read-only; Issues: Read and write |
| `github_auth` | Leave `auto` (GitHub App when connected, else the token). `github_app` = never use the token; `pat` = never use the GitHub App |
| `retire_old_token` | Default `true`: after 24 hours of GitHub App sign-ins, revoke the old `github_token` on GitHub automatically (from 0.3.7). |
| `requests_branch` | Leave as `deploy/requests` |
| `source_ref_allowlist` | Leave as is |
| `notify_service` | Your phone's notify name, e.g. `mobile_app_my_iphone` (without `notify.`) |
| `owner_username` | Your Home Assistant login username |
| `dry_run` | `true` = practice mode, nothing changes. Switch to `false` only when asked |
| `poll_seconds` | How often it checks GitHub (default 300) |
| `max_approval_requests_per_day` | Safety cap on **installs** asked per 24 h (default 4; 1 to 24, raised from 12 in 0.3.45 at the owner's request). Restart approvals do not count; read-only lookups have their own allowance of the same size. When a request is held by it, the Deployer page offers **Allow more today** (owner only, until midnight) |
| `approval_timeout_minutes` | How long a deploy (or lookup) request waits for your tap: 2–720 min, default 360 (6 h). No answer = Reject (from 0.3.8 the AI may ask again up to twice; see **Asked again after no answer**). While it waits, other requests queue behind it. A Home Assistant restart while waiting does not end the wait: the approval page still works, and the push buttons come back within about 30 s |
| `restart_approval_timeout_minutes` | How long the restart approval waits: 2–60 min. From 0.3.40 the default for a new install is 60 (was 10, at most 30); an existing install keeps its saved value, so set 60 here if you want the hour. The new files are already in place while it waits; if Home Assistant restarts by itself meanwhile, the Deployer finds that on its next check and reports it on the tracking issue |
| `require_phone_unlock` | Keep `true` (Approve needs Face ID / passcode) |
| `clear_freeze_for` | Leave empty. Only used if the App tells you it is frozen; the message gives the exact text to put here (from 0.3.77 also after a failed Undo) |
| `return_to_previous_history` | Leave `false`. Emergency switch (from 0.3.23, draft #985): when `true`, the next start sets the moved-history selection aside and uses the previous history, which was never changed. Turn it back to `false` afterwards; **Select** refuses while it is on |

## Status

Results are posted as a comment on the GitHub issue named in the request, so both AIs can read them.

**Why is nothing happening?** (0.3.1) Three places always show it:

1. **The Deployer page (sidebar).** When nothing is waiting, it lists every current reason
   (for example "daily approval-request limit is reached (10 of 10 …); it will be asked
   automatically after 3:05 PM") with what to do. It also shows the last GitHub check time and the
   last result, or "All clear".
2. **`sensor.house_brain_deployer_status`.** The state is `OK`, `HELD` or `ERROR`. Attributes:
   `reasons`, `last_check`, `next_check`, `approval_requests_last_24h`, `approval_request_limit`,
   `last_result`.
3. **The Log tab.** It shows a `settings:` summary at start and each reason once when it appears
   (and "resolved: …" when it clears).

A held request is also announced once by push ("House Brain Deployer: waiting") and once on its
GitHub issue. An error that lasts about 15 minutes (bad token, no internet, wrong notify service …)
sends one push ("House Brain Deployer: problem") until it clears.

## Updating or reconfiguring the Deployer (0.3.5)

Update, restart or save the Configuration of this App **only while its status is not DEPLOYING**. Each of
those stops the App. During an open install that means the install is rolled back on the next start.
While an install is open, the status entity carries a `warning` attribute and the approval page shows
**"Install in progress"**.

If the App is stopped anyway, 0.3.5 stops within seconds instead of being killed. It leaves the install
journal as it is, and the next start's recovery rolls back or finishes the health check (never anything
more). The #561 result then says why the install was interrupted: the App was stopped, the App ended
without a stop signal, the host rebooted, or an internal error. It also adds the interrupted phase, how
old the journal was and whether Home Assistant had restarted.

## Undo a recent install (0.3.3)

When nothing is waiting, the Deployer page lists recent installs with **Undo this install**.

1. Tap it. From 0.3.76 this only opens a question: the install's name, when it was installed and what happens to each
   file. Nothing has happened yet. **Keep it, change nothing** closes the question.
2. Tap **Undo it**. Only your login and the current page work; the question can be answered for 10 minutes. The Deployer
   prepares the undo within about 5 minutes.
3. It then asks **Undo: approve restart?** and names the install. Reject, or no answer, leaves the install as it is.

What Undo does and does not do:
- It puts back exactly the files that install replaced or retired, from the `.bak` copies.
- It keeps the undone version as `<file>.undone_….bak`.
- If a file was changed since that install, or a newer install touched it, the button is not shown.

## Missed approvals and Try again — from 0.3.40

If an install or restart approval ran out of time, open the Deployer page (Settings → Apps → House Brain Deployer →
Open Web UI, or the sidebar). Under **Missed (last 24 hours)** each such request has a **Try again** button.
- Only your account can tap it. It asks you again on your phone (install first, then the restart), with the same
  files and the same checks, exactly like an AI's re-ask. It approves nothing by itself.
- No chat is needed. The tap is handled on the next check (within about 5 minutes).
- The same limits apply: at most 2 tries per request, Reject stays final, read-only lookups are not asked again, and
  each try counts toward the daily install limit.
- From 0.3.46, a **dashboard rename or undo** can be tried again too. It asks you again, it is still bound to the
  scan (the dashboard must be unchanged and the count must match), and it keeps its own Undo copy under the new id
  (the result says which `undo_of` to use). A dashboard scan is read-only and is filed again instead.
- **Coming up** lists the requests waiting on GitHub behind the current one (read-only).

## Asked again after no answer — from 0.3.8

If a deploy request expired because you did not answer (result `TIMED_OUT`), the AI may file a **re-ask** that
points at it. You then get the same approval again, marked **ASKED AGAIN**, with the same files and the same checks.
Nothing is approved by the re-ask itself: Approve installs, Reject or no answer changes nothing.

- Only requests that ran out of time can be asked again. **Reject is final**: a rejected request is never asked again.
- From 0.3.11 this also covers an unanswered **restart** approval (result `ROLLED_BACK`, the old files were put back):
  the re-ask asks for the install again from the start, then for the restart. A Reject of the restart is final too.
- At most **2** re-asks per request. A re-ask counts against the daily install limit like any install.
- The request must be byte-for-byte what you were asked the first time; if the AI changed it, it is refused and the AI
  has to file a new request instead.
- Read-only lookups are not asked again, and the Deployer never asks again by itself.
- From 0.3.15, if the App stopped right after your restart Approve but before Home Assistant restarted, you are
  asked to approve the restart again. Nothing is recorded as installed until Home Assistant has really restarted.

## Startup self-report — from 0.3.16

At each start the Deployer writes about ten log lines beginning `HBD-NATIVE`. They list the user and group it runs
as, its AppArmor profile, its Python version, and the folder modes and mounts for `/data`, `/homeassistant/packages`
and `/share`. It only reads; it writes nothing, opens no network connection and asks nothing. From 0.3.18 it can also read its own mounts and AppArmor label
(read-only). An AI can read these
lines through the Maintenance App's log window. They are the facts needed before the planned shared-writer setup,
which still needs your separate approval. You do not need to do anything with them.

## Shared writer lock — from 0.3.19

The Deployer and the Maintenance App will share one empty lock file, so they can never write at the same time.
An AI files a one-time request. You get one push: **"Create the shared writer lock?"** Approve creates only the
empty folder `/share/house_brain_writer_v1/` and its empty lock file. Reject or no answer changes nothing. Only
0.3.19 could create that folder; from 0.3.20 the Deployer can use the lock but no longer create the folder.

From 0.3.21 an AI can ask you to **test the shared writer lock**. After your Approve the Deployer either tries the
lock once or holds it for 10 minutes (from 0.3.22; 60 seconds in 0.3.21), so the Maintenance App can prove it waits. Nothing is created or changed.

From 0.3.20 the log shows one `approval asked: …` line when a push goes out and one `approval answered: …` line
when you answer or it expires (the default window is 6 hours).

## Moving the old Deployer's history — from 0.3.23 (draft #985, not install-ready)

Three one-time requests, each asked on your phone first. None names a file path.

1. **Prepare** — "House Brain: prepare the old Deployer's history?" The Deployer reads the copy Maintenance staged
   from the old Deployer's backup (read-only), checks it byte for byte, merges it with today's history and keeps a
   sealed copy in its own private folder. Nothing is selected and nothing else changes.
2. **Select** (within 7 days) — "House Brain: use the moved history from the next start?" It merges again with
   everything recorded since Prepare, so nothing is lost, and marks that history for the next start. Until the
   restart, other requests wait.
3. **Unselect** — "House Brain: cancel the moved-history selection?" Before a restart, this sets the selection aside
   (kept). After a restart, use the `return_to_previous_history` option instead.

4. **Reset** (from 0.3.25) — "House Brain: set aside a half-made moved history?" Only after a Select that did not
   finish: renames its working copy aside (kept) so Select can be sent again.

From 0.3.25 the page shows **History in use** and, while a selection exists, an owner-only **Go back to the previous
history** button (the same as Unselect or the option; it applies at the next restart). Installs made by the old
Deployer get no Undo button.

From 0.3.37 (after the one-week check passed) that button is offered **only between Select and the restart**, when it
is an exact undo. Once the Deployer runs on the moved history it is gone: the previous history no longer holds the
results and Undo records made since, so going back would lose them. Emergency only: the option
`return_to_previous_history` still exists (turn it on, restart, then turn it off again).

From 0.3.26, a result or install that is in **both** histories with different entries no longer stops Prepare: today's
Deployer's entry is kept, and the old Deployer's entry is saved unchanged beside the moved history. The Prepare and
Select asks say how many there were; Reject if the number looks wrong.

From 0.3.27 the move also accepts every record shape older Deployer versions wrote (for example 0.1.0's approval
answers without a channel), so an old history is not refused for its age.

After Select and a Deployer restart, the Deployer runs on the moved history with no further taps. At every start
it re-checks the selection, its folders and the shared writer lock, and holds and tells you if anything differs.
The old Deployer, your packages and Maintenance's copy are never written.

## GitHub connection (no token to renew) — from 0.3.6

Open the Deployer page and tap **GitHub connection** at the bottom. From 0.3.7 it takes three taps, also on
the iPhone:

1. **Connect to GitHub**: a new window opens and goes to GitHub with a ready-made private App "House Brain Deployer Bot" (this
   repository only; Contents: Read, Issues: Read and write).
2. **Create GitHub App** (the green button). GitHub sends you back to this App's hand-off address, which keeps the
   key inside this App (you never see it) and opens the install page.
3. **Install**: only **home-assistant-whole-home** is selected already. A page says "Done"; go back to Home
   Assistant. Within one check the GitHub connection page says "signed in with the GitHub App".

The hand-off address is this App's port 8096 at the same address you use for Home Assistant (at home or over
Tailscale). It exists only while a Connect is pending (30 minutes after the page offers it, at most one hour after
you tap it) and answers nothing but GitHub's one-time return. Keep port 8096 in the App's **Network** section.

**The old token retires itself:** once the GitHub App has signed every call for 24 hours, this App revokes its old
hand-made token on GitHub (GitHub e-mails you that it was revoked) and never uses it again. Nothing to delete by
hand; clearing `github_token` in Configuration is optional. To keep the old token, set `retire_old_token` to
false before then.

If Connect does not work (for example port 8096 is not reachable): on GitHub open
**Settings › Developer settings › GitHub Apps › House Brain Deployer Bot › Generate a private key**; the `.pem` file downloads. On this
page use **Upload key file** and pick it (type the App ID shown at the top of the GitHub page if asked).
Never paste the key anywhere else, and never screenshot the Configuration tab.

**Disconnect** deletes the key from this App only; delete the App on GitHub as well to stop it everywhere.
Passes last one hour and are limited to this repository; about 24 a day, at most 30 (then it stops until midnight
UTC; $0, GitHub Free).

## From the House Brain store — from 0.3.7

The Deployer is published in the House Brain store like the Maintenance App, so updates arrive as normal App
updates (no Studio Code Server, no Terminal). Moving from the old local Deployer:

1. Install **House Brain Deployer** from the store (do not change its settings).
2. Approve the Maintenance App's "Switch the Deployer to the store?" push. It copies the settings, stops the old one
   and starts this one.
3. Connect this Deployer to GitHub (3 taps, above).

**Never two Deployers at once:** while another Deployer is active (it wrote `sensor.house_brain_deployer_status` in
the last 15 minutes and did not say `STOPPED`), this one shows "Standby" on its page and does nothing. A clean stop
writes `STOPPED`, so the other takes over at once.

## Startup held — from 0.3.16 (draft #985, not install-ready)

If the Deployer finds a migration start file (`MIGRATED_STARTUP.json` in its data folder) that it cannot use, it
**does not start** and does nothing else: no install, no restart, no migration. From 0.3.49 the App stays running only
to show the page ("Held" and the code, no buttons); Stop or Restart it after you have acted on the reason. You see:

- the status entity `sensor.house_brain_deployer_status` = `HELD` with the reason (only if no install is open; an open
  install's marker is never overwritten, because recovery needs it), and
- one push "House Brain Deployer: startup held" (not repeated for the same reason).

From 0.3.44 the reason names its cause after a colon, for example `STARTUP_REFUSED:HistoryError:LEDGER_SCHEMA` (a class and a fixed code only, never a path or data).

What to do: tell the Deployer chat. The file belongs to the history migration and is only created by that process; do
not delete files by hand. Nothing in Home Assistant was changed.

**Working folders refused (from 0.3.70).** If the start check of the Deployer's saved working folders fails, it
holds the same way: the page says "Held" with the code, the status entity says `HELD`, and you get one push. Before
0.3.70 it only stopped with "Error". A restart that renumbers the disk (same folders, new device number for both) is
accepted from 0.3.70. From 0.3.71 the code names the folder and its saved and current folder numbers, for example
`DIRECTORY_REPLACED:inode:packages:185934>201999` (`journal` is the Deployer's own history folder, `packages` is Home
Assistant's packages folder), and the folder report (`HBD-NATIVE` lines) is in the log even when the start is held.
Send the code to the Deployer chat; do not move or delete files by hand.

**Adopting a recreated folder (from 0.3.71).** Only when the Deployer chat asks you to: open the App's
Configuration, put the exact key it gives you (the part after `DIRECTORY_REPLACED:inode:`, for example
`packages:185934>201999`) in **adopt_recreated_folder**, save, and restart the App. The start then goes on for that
exact change only, and every content check still runs (saved backups, history baseline, no history lost). Leave the
key set afterwards: the saved record keeps the old folder number. Any other change is still refused.

**What a key left set means (from 0.3.73).** Leaving the key set does not weaken the start check: the key matches only
that one old-to-new number pair, so any later change to the folder is refused and named again, exactly as before the
power cut. From 0.3.73 every start that went on under the key says so: the status entity
(`sensor.house_brain_deployer_status`) carries `adopted_folder` with the key on the started status and on every check,
and the App's history notes it at each start. A start that needed no key shows `adopted_folder` empty.

**Going back to an older Deployer while a key is in use.** Do not go back below 0.3.71: 0.3.69 and 0.3.70 do not know
the key and will hold with `DIRECTORY_REPLACED:inode` again. 0.3.71 and 0.3.72 start with the key, but do not show it.

**An install interrupted on the moved history (from 0.3.42).** If the Deployer restarts in the middle of an install, its
next start asks you once on your phone to recover it. That ask has **no approval on the page** (from 0.3.49 the page is
up and says "Starting" while it waits): press and hold the notification, or drag it down, and tap **Approve**. The Deployer reads the original request, puts the old
files back and stops. Press **Start** once more and it runs normally. Ask the chat that filed the install to file it again.

## After a power cut: already handled, missed, or paused again — from 0.3.76, corrected in 0.3.77

A power cut can take the Deployer's newest notes while the work itself is done. Before it asks you about a request it
does not know, the Deployer looks for its own earlier results on that request's GitHub issue. Only results posted by the
Deployer itself count, never what a person or another program writes. What happens then:

| What it finds | What it does |
|---|---|
| A result: installed, taken off again with Undo, refused, rejected, put back | Asks nothing. One message says in plain words what happened that time. |
| Only a question that nobody answered in time | Asks you again, as if it were new. Nothing had been changed. |
| The same, but "Try again" was answered later | Goes by that later answer and asks nothing. |
| An install or Undo that could not be put back by itself | **Paused for safety again.** Nothing runs until the files were checked. The message names the line `clear_freeze_for` in the app's Configuration. |
| Nothing, or GitHub cannot be read | Asks as before. Files that are already in the house are not installed again. |

If many notes were lost, it reads all of them first, 25 at each check, and asks nothing new until that is done. If a
change is missing in the house after all, ask an AI chat to file it again under a new request id.

## Put the old backups away — from 0.3.77

Every install leaves a backup copy in the packages folder. Over the years these became hundreds. One closed job moves
them into one dated folder, `/config/.hbd_integrations/package_backups_<date>_<request id>`:

1. An AI chat files the request. It cannot name a file or a folder; the Deployer decides by one rule. Only plain files
   whose name ends in `.bak` or `.backup`, with at most four digits after it, count. Home Assistant loads none of them.
2. You get one question: how many files, how big, and how many stay. A backup that **Undo** still needs stays.
3. After Approve every file is copied, read back and compared. Only when all copies are right are the old ones taken
   away. Nothing is deleted that is not in the archive, and nothing is restarted.
4. If the power goes in the middle, the same list goes on at the next start, without a new question. A file that changed
   meanwhile stays. If Home Assistant's own check complains afterwards, every file is put back.

The archive holds an `INDEX-….json` with the fingerprint of every file. To bring one back, copy it to the packages folder
under its old name (File editor or Samba), or ask an AI chat.

## How full the Deployer's own history is — from 0.3.76

The Deployer keeps a line for everything it does and never deletes one. At 20,000 lines or 8 MB it would stop
installing. Every result on GitHub now shows how full it is ("History size"), and so does
`sensor.house_brain_deployer_status` (`history_size`). At 80 percent, and at each 5 after that, you get one message.

## Install history size — from 0.3.16

The Undo history keeps up to 500 installs. When full, eligible installs that were already undone
are dropped oldest first. The newest record that prevents an older Undo from reappearing, and
records referenced by an open recovery or freeze, are retained. If none can be dropped, the new
install still succeeds but is not offered for Undo (recorded in the log as
`INSTALL_RECORD_FAILED`); nothing older is lost.

## Migration candidate status — 0.3.16, draft #985

The directory-bound Journal, package effects, forward/recovery clients and initial selection
are implemented and tested locally. This candidate is **not install ready**. Its genuine
installed capture and authorization provider, backup custody, both Apps' shared writer and
native migration/Undo/restore qualification are still required. The approval page keeps
qualification and migration status separate from local test results. Keep the stopped legacy
Deployer installed until migration and restore have been accepted.

## Liveness and traces — from 0.3.49

The page is the first thing the Deployer starts. If something is wrong you see words, not a blank page or 502:

- **Starting** while the Journal and any startup recovery question are being handled (and "attempt 2 of 3" after a failed
  start); **Held** with the code for a deliberately held start; a line "The Deployer's loop has not reported for N
  minutes" if the main loop is silent for 15 minutes or three poll intervals. The page only shows; it approves nothing
  except the usual Deploy and Restart taps, which stay two separate taps.
- `sensor.house_brain_deployer_status` (while no install is open) also carries `heartbeat_at`, `started_at`,
  `loop_errors`, `page_ok` and `previous_run` (`clean_stop`, `held:CODE`, `refused:...`, `loop_failed:...`,
  `crashed:Class`, `killed_or_power_loss` or `first_start`).
- If the last run ended badly you get one push (at most every 6 hours) and an audit line `PREVIOUS_RUN_UNCLEAN`.
- The App's data folder keeps `last_run.json`, `crash_trace.txt` and `hang_trace.txt`. Code locations only; no values,
  no token, no path of yours. Give them to the chat if the Deployer ever stops answering.
- Twenty loop errors in a row stop the App with exit code 3 (a Supervisor or manual restart then starts it again);
  an unexpected start failure is tried three times and then stops with exit code 2.
