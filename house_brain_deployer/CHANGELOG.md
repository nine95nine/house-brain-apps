# Changelog

## 0.3.78 — 2026-12-30: dashboard updates work again on Home Assistant 2026.12.4

**What changed.** Before it changes a dashboard, the Deployer checks that your Home Assistant version is one it has
been checked against. Home Assistant updated on December 30 from 2026.12.2 to 2026.12.4 (2026.12.3 failed here on
December 21 and was skipped). 2026.12.4 wasn't on the list, so every dashboard change stopped safely without doing
anything. This update adds 2026.12.4. It was compared line by line with 2026.12.2: the parts the Deployer uses to read
and save dashboards are exactly the same.

**Why it helps you.** Once this Deployer update is installed, dashboard updates (like the Home Center changes) work
again on the Home Assistant version you run now.

**Anything to watch.**
- Nothing changes until you send a dashboard update and tap Approve on your phone, the same as before.
- It works on 2026.12.4 and on every version already on the list. Any other version is still refused before anything
  is written, and a later version needs its own check. A dashboard update that was refused before this update needs a
  new request.
- No restart of Home Assistant and no new settings.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DEPLOYER_0_3_78_CORE_2026_12_4_DESIGN_REVIEW_2026-12-30.md`. Part of the owner's approved Home Assistant
update work of 2026-12-30 (MB-HOME-29, MB-HOME-34).
- `hbd/dashboard_d5_runner.QUALIFIED_CORE_VERSIONS` gains `2026.12.4` (now nine tags); the exact set is pinned by
  `tests/test_hbd_dashboard_d5_mimic.py`, which refuses 2026.12.5, 2027.1.0 and the near-miss strings
  `"2026.12.4 "`, `"2026.12.4.0"` and `"2026.12.40"`, keeping the earlier 2026.12.3 near-miss strings.
- Evidence (blobless fetch of `home-assistant/core` tags, read twice: `tools/core_d5_fence.py qualify` and by hand):
  2026.12.4 (`cd52891c`) keeps `lovelace/dashboard.py`, `const.py`, `websocket.py` and `helpers/collection.py`
  byte-identical to 2026.12.2 (`9bb855bb`); the whole `components/lovelace` tree is unchanged; the only
  `components/hassio` change is `update.py` (+5 lines, the Supervisor update entity after a failed update), and
  `hassio/services.py` (the `backup_partial` service the Deployer calls) is unchanged. Matrix record:
  `docs/validation/DASHBOARD_D5_CORE_VERSION_QUALIFICATION_MATRIX_2026-11-13.md` (2026-12-30 addition).
- The custody list keeps only published releases (adds 0.3.76 and 0.3.77, both published to the store).
- No other source change: no new outcome, ledger field, history file or option (rollback-safe to 0.3.77).

</details>

## 0.3.77 — 2026-12-27: tells the truth after a power cut, and can tidy up old backups

**What changed.** A power cut can take the Deployer's newest notes. It then looks for its own results on GitHub, and
until now it read three of them wrong. A question you had simply missed was called "already done", although nothing was
installed; now you are asked again. If a safety pause was on, it is back before anything else can run. And the message
says in plain words what happened that time: installed, taken off again with Undo, refused, or you tapped Reject.
There is also one new job for later: about 240 old backup copies in the packages folder can move into one dated archive
folder. This update does not start it. It has to be filed first, and then it asks you once.

**Why it helps you.** A missed update no longer disappears without a word, and a problem that needed your eyes cannot
be skipped because the power went out. A missed question that you answered later with "Try again" is not asked, and not
installed, a second time. The packages folder can become readable again, and no copy is lost.

**Anything to watch.** Nothing on a normal day. If you ever get "paused again for safety", the message says which line
to fill in under the app's Configuration after an AI chat has checked the files.
The tidy-up copies and checks every file before the first old one is taken away, deletes nothing, restarts nothing, and
leaves the backups that an Undo still needs where they are.

<details><summary>Technical details</summary>

- MB-FABRIC-236. `hbd/reported.py` reads all results of one change together: its own, those of its re-asks ("Re-ask of"
  line) and of its Undo. Who may count is unchanged from 0.3.76: only unedited comments of this Deployer's own GitHub
  App, only their fixed first lines. `TIMED_OUT` counts only when there is no other result; then the request is asked as
  before. A read that stops half way after a missed ask is no answer: nothing is asked until the next check.
- `FAILED_MANUAL` writes the freeze first and the ledger entry second. Every id the history does not know is looked up
  before the first one is asked (25 per check), so no other request can run before a lost freeze is back. After a power
  cut the ten newest known ids are looked up too, for a lost Undo or "Try again". A freeze that `clear_freeze_for`
  already names is not set again.
- `clear_freeze_for` with an install's id now also clears the freeze of that install's failed Undo. Before, that freeze
  was named `<id>#undo`, which the Configuration page refuses, so it could not be cleared.
- Every freeze is announced on the phone, not only the first one in the history's life.
- A moved-history request is never looked up; its own path records what the restart applied.
- MB-FABRIC-35, new closed request `house_brain_package_archive_request.v1` (`hbd/package_archive.py`). It names no path or
  file. One name rule decides: a plain file directly in `/config/packages` ending in `.bak` or `.backup` plus at most four
  digits. All are copied into `/config/.hbd_integrations/package_backups_<date>_<request id>` with an index of SHA-256
  values and read back; only then are the originals removed. The approved list is kept in `/data`, so a power cut goes on
  with the same list and no new ask. If Home Assistant's check complains afterwards, every file is put back.
- For the lost results the ledger still gets only `REFUSED`; a comment never creates an approval, a success or a re-ask. No new option, port,
  permission or stored field: 0.3.76 reads everything this version writes. Record
  `docs/validation/DEPLOYER_0_3_77_DESIGN_REVIEW_2026-12-27.md`. Built on 0.3.76.

</details>

## 0.3.76 — 2026-12-26: asks once more before an Undo

**What changed.** "Undo this install" now opens a question first. It names the install, says when it was installed and
what happens to each file. Nothing starts until you tap "Undo it". The restart question that follows starts with "Undo"
and names the install too. After a power cut, the Deployer first looks for its own result on GitHub, so it does not ask
you again for something it already did. Every result now says how full the Deployer's own history is, and you get one
message when it reaches 80 percent.

**Why it helps you.** One wrong tap can no longer take an update off the house. You are asked less after a power cut.
The history can no longer fill up and stop an install without a warning.

**Anything to watch.** An Undo is now two taps on the page, then the restart question on your phone as before. If you
ever see "already done, not asked again" but the change is missing in the house, tell an AI chat to file it again.
New instructions for the Dell's AI are now refused, before you are asked, when they have no full review.

<details><summary>Technical details</summary>

- MB-FABRIC-227: `POST /undo` `choice=undo` only returns the question; `choice=confirm` needs the question's own
  single-use code (one install, 10 minutes, dropped when that install is no longer offered); `choice=keep` closes it.
- MB-FABRIC-121 (`hbd/reported.py`): for an id the ledger does not know, up to 5 pages of the tracking issue's comments
  are read. Only unedited comments of this Deployer's own GitHub App count (bot name and App number), only their fixed
  first lines. Found: ledger `REFUSED` (never the earlier outcome), audit `ALREADY_REPORTED`, one push. Any doubt or
  failed read: asked as before. Not in practice mode.
- MB-FABRIC-81: `Journal.usage()`; "History size" on each result, `history_size` on `sensor.house_brain_deployer_status`,
  a push at 80, 85, 90 and 95 percent of 20,000 lines or 8 MiB. The caps are unchanged; nothing is ever deleted.
- MB-FABRIC-120 and 122: `dell_instructions_catalogue.v2.json` may mark a version `withdrawn`, name its
  `eligible_models` and its `review`. These are read from `main` as it is now, not at the request's commit, and can only
  narrow the App's own lists. The review record must name the version, hold the text's SHA-256 and have all twelve
  sections; 1.1-R6 keeps its older record for exactly its bytes. The v1 list is still read where v2 does not exist.
- No new ledger outcome or field, so 0.3.75 reads everything this version writes. No new option, port or permission.
  Record `docs/validation/DEPLOYER_0_3_76_DESIGN_REVIEW_2026-12-26.md`. Built on 0.3.75.

</details>

## 0.3.75 — 2026-12-24: updates for the MacBook server with one Approve tap

**What changed.** The Deployer can now ask you about an update for three services on your Sessions MacBook: research,
the maintenance investigator and the Pi watch. You see what changes and tap Approve, the same way as for Home
Assistant. The MacBook then checks every file, installs it, watches the service for 90 seconds, and puts the old
version back by itself if it does not run well. You get one message with the result.

**Why it helps you.** No more opening the SSH app, pasting a command and typing your MacBook password for these
updates.

**Anything to watch.** Nothing happens until the MacBook has been set up once, which is a separate step with your yes.
Installing this update changes nothing on the MacBook. The Deployer's page shows one new line, "MacBook key words".
Everything else on the MacBook still needs your password.
If you remove the Deployer and install it fresh, the MacBook has to be set up once more.

<details><summary>Technical details</summary>

New closed request kind `house_brain_mac_install_request.v1` (`hbd/mac_install.py`, shared rules in `hbd/mac_note.py`):
service (one of three), commit, installed commit and review record; no path, content or command. The files are read from
`main`; after Approve one Ed25519-signed note names each file by SHA-256, for one machine, one use and 30 minutes. It is
shown on `sensor.house_brain_deployer_status` as attribute `mac_install` (public key, its words, note, signature). The
private key is made on the Pi, stays in `/data/mac_install` (mode 600) and is never shown. The Deployer never contacts
the MacBook. A service file may change only in restart, timing, limit and description lines. No new option, port or
permission. Records `docs/validation/MACBOOK_PASSWORD_FREE_INSTALL_DESIGN_REVIEW_2026-12-23.md` and
`docs/validation/MACBOOK_PHONE_INSTALL_BUILD_DESIGN_REVIEW_2026-12-24.md` (MB-COORD-141). Built on 0.3.74.

</details>

## 0.3.74 — 2026-12-23: may install your new Messages page

**What changed.** The Deployer can now create one new page in Home Assistant: **Messages**. It lists the phone messages
House Brain sent you, newest first, with the full text. Until now the Deployer refused every page that shows live text.
It still does, except for this one page, which was reviewed and is matched letter for letter.

**Why it helps you.** A tap on a phone message can open this page, so a message no longer disappears before you have
read it, and you can look back at older ones.

**Anything to watch.** Updating this App does not add the page and changes nothing else. The page comes as its own
request, with a backup and your Approve tap. The page only shows text; it cannot control anything.

<details><summary>Technical details</summary>

`dashboard_d5.LIVE_MARKDOWN`: a closed map of SHA-256 to label. A Markdown card whose whole `content` hashes to an entry
passes the "no templates" rule of `_r2_card`; its other fields are still checked, and every other template is refused as
before (`ACTIVE_CONTENT`). The approval text names it ("Shows live text, read only: ..."). The one entry is
`production/candidates/dashboards/phone_messages/messages_card_v1.md.jinja`. No new option, permission, request kind or
reason code. Record `docs/validation/MORNING_MESSAGE_FITS_THE_PHONE_DESIGN_REVIEW_2026-12-23.md` (MB-HOST-11). Built on
0.3.73.

</details>

## 0.3.73 — 2026-12-22: the full review of 0.3.70 to 0.3.72, its findings built in

**What changed.** Your full improvement prompt (R3) was run on what 0.3.70, 0.3.71 and 0.3.72 changed (start after a
power cut, the folder key, and Dell instructions from the repository). Five things it found are fixed here:
the Dell's AI can no longer be switched to `qwen3:8b`, the model that failed a safety question in the Dell's graded
test (0.3.72 still offered it as "reviewed"); the withdrawn instructions 1.1-R5 can no longer be asked for; texts read
from the repository are forgotten as soon as their one request ends; a repository list that disagrees with a version
built into this App is refused; and a start that went on under your folder key now says so every time.

**Why it helps you.** An approval can no longer offer you a model or a version that its own review turned down, and
your folder key, which you chose to leave on, is never silent: the status shows when it was used.

**Anything to watch.** Nothing to set and nothing changes on the house by itself. Keep `adopt_recreated_folder` as it
is. The status entity gains one attribute, `adopted_folder`. Going back from a repository version of the Dell's
instructions is now always a request of the newer kind (v2).

<details><summary>Technical details</summary>

`ha.DELL_SELECTABLE_MODELS = (DELL_MODEL,)`: a v2 request's `model` must be in it (`PATTERN model`); `DELL_MODELS`
(4B, `qwen3:8b`) still decides what an agent may hold, what the body guard admits and what an undo puts back.
`ha.DELL_WITHDRAWN = {"1.1-R5"}`: a v2 request naming it is refused (`PATTERN instructions`). `dell_ai_update.run`
clears the registered catalogue texts in a `finally` (one run only, as the 0.3.72 design said). `load_catalogue`
refuses `CATALOGUE_TEXT_HASH` when an entry for a pinned label has other bytes. `deployer_working_journal`:
`set_adoption` uses `fullmatch`; `adopted()` returns the key the last start check used; `main` puts it on the STARTED
status (`adopted_folder`, only when set), in `health()` (always) and in the `APP_STARTED` audit line. No new reason
code, option, permission or AppArmor change. Record
`docs/validation/DEPLOYER_0_3_73_FULL_R3_DESIGN_REVIEW_2026-12-22.md` (MB-FABRIC-119). Built on 0.3.72.

</details>

## 0.3.72 — 2026-12-22: Dell instruction updates without a new Deployer release

**What changed.** New instructions for the house computer (the Dell's AI) can now come straight from the House
Brain repository: the AI writes them, they go through review and are merged, and you approve the switch on your
phone. Before, each new version needed a new Deployer release and an Update tap first (the 1.1-R4 switch took three).
The switch can also move the Dell to a stronger reviewed model, qwen3:8b, which is already on the Dell and answered
every house test question right.

**Why it helps you.** Better answers reach you faster, with one Approve tap instead of an update plus an approval.

**Anything to watch.** Still no device control: the Dell's AI explains and cannot switch anything. The approval
names the version, its fingerprint and where it came from. If the Dell does not answer the test question afterwards,
the old instructions and model are put back by themselves.

<details><summary>Technical details</summary>

`hbd/dell_ai_update.py`: request `house_brain_dell_ai_update_request.v2` = label (`1.1-R<n>`), `model` (one of
`ha.DELL_MODELS`) and `catalogue_commit` (40-hex, must be on `main`). Before asking, the Deployer reads
`production/candidates/companion-offline/dell_instructions_catalogue.v1.json` and every file it lists at that commit:
path pattern `house_brain_offline_instructions_v1_1_R<n>.jinja` matching the label, SHA-256 match, at most 16 KB, UTF-8,
at most 12 entries; any mismatch refuses before asking. Texts are registered for the run only
(`ha.register_dell_texts`); pinned versions keep the App's bytes and cannot be overridden. `ha._body_guard` accepts
only the reconfigure body built from a pinned or registered version and a reviewed model. v1 requests are unchanged.
Record `docs/validation/DELL_INSTRUCTIONS_FROM_REPO_DESIGN_REVIEW_2026-12-22.md`. Built on 0.3.71.

</details>

## 0.3.71 — 2026-12-22: the held start says which folder changed, and a safe way to go on

**What changed.** 0.3.70 held the start with "DIRECTORY_REPLACED:inode": one of the Deployer's two saved folders
(its own history folder, or Home Assistant's packages folder) is a different folder since the power cut, though
nothing was installed. Now the held message names the folder and its old and new folder numbers, and the log shows
the folder report even when the start is held. A new setting, **adopt_recreated_folder**, lets the start go on for
that one exact change, but only with the exact key the Deployer chat gives you.

**Why it helps you.** The chat can see exactly what changed instead of guessing, and the Deployer can be brought back
without loosening its safety checks: everything it saved (backups, history) is still checked byte for byte.

**Anything to watch.** Leave adopt_recreated_folder empty unless the chat gives you a key. A wrong or made-up key is
ignored. Nothing else to approve.

<details><summary>Technical details</summary>

`deployer_working_journal._same_roots`: inode changes raise `DIRECTORY_REPLACED:inode:<journal|packages>:<saved>><live>`
(both joined by `;`), a device change with an inode change `DIRECTORY_REPLACED:device:<key>`; malformed or non-integer
records `DIRECTORY_REPLACED`. `set_adoption` takes only a key matching
`^(journal|packages):[0-9]{1,20}>[0-9]{1,20}(;packages:[0-9]{1,20}>[0-9]{1,20})?$`; the check accepts only an exact
match on the same device (or a whole-disk renumber), logs a warning, and `resolve` then runs every later check
unchanged (backups, baseline, history kept, `qualify`, drift, `_same`). `main.apply_adoption_option` reads the option
straight from the options file before the start check (a bad value is ignored and logged, never a refusal);
`config.yaml` option + schema. `selfreport.log_report` now runs once, before the start check (DO_NOT_REGRESS line
INTENTIONALLY MODIFIED). Tests: `test_owner_key_adopts_exactly_one_recreated_folder` (real resolve path; wrong keys
refuse; a bad backup still refuses after adoption; mutant without adoption killed), the `_same_roots` cases,
`test_folder_report_and_owner_key_come_before_the_start_check`, `test_a_bad_key_is_ignored_never_refused`. Record
`docs/validation/DEPLOYER_0_3_71_RECREATED_FOLDER_DESIGN_REVIEW_2026-12-22.md`. Built on 0.3.70.

</details>

## 0.3.70 — 2026-12-22: fix — the Deployer starts again after a power cut

**What changed.** After the Pi lost power on 21 December the Deployer refused every start with
"DIRECTORY_REPLACED". When it starts it checks that its two working folders are the same ones it saved, by an ID
made of a folder number and a disk number. A restart can give the same disk a new number. The Deployer now
accepts a new disk number only when both folders moved to the same new number together; the folder numbers must
still match exactly.

**Why it helps you.** The Deployer can run again, so waiting jobs (the Dell's 1.1-R4 instructions) can go ahead.
If a start check like this ever refuses again, the App no longer just shows "Error": its page says "Held" with
the reason and your phone gets one notice.

**Anything to watch.** If it still says DIRECTORY_REPLACED, the message now ends in ":inode" or ":device" so the
cause is plain; send me the log line. Nothing new to approve.

<details><summary>Technical details</summary>

`hbd/migration/deployer_working_journal.py` `_same_roots`: the completion record's `journal_identity` and
`packages_identity` ([st_dev, st_ino]) must match by inode; st_dev may differ only when both recorded roots shared
one st_dev and both live roots share one st_dev (whole-disk renumbering). A single root on another device, any inode
change or a malformed record still refuses (`DIRECTORY_REPLACED:device`, `:inode`, `DIRECTORY_REPLACED`). Live
evidence: App log 2026-12-21 16:10:59 and 16:53:55 Arizona. Test `test_reboot_renumbered_disk_still_starts`; the old
exact check fails it (mutant killed). `hbd/main.py`: any other `WorkingError` refusal now holds like a startup hold
(page line + one push via `report_startup_held` with `WORKING_REFUSED_NOTE`; `HBD_ONCE=1` still exits 2) instead of a
bare exit; test `tests/house_brain_deployer/test_working_refusal_holds.py` (old exit fails it). Built on 0.3.69 (the check-time release, PR #2663).

</details>

## 0.3.69 — 2026-12-21: the long-text check says how long it took

**What changed.** The long-text check added in 0.3.64 now records how long it took on your Raspberry Pi, every time
a package is installed. The result note the Deployer posts on GitHub shows one extra line, for example "255 check:
PASS in 3650 ms (92 live files read, 0 not read, 4 entities judged)", and the Deployer's History keeps the same
numbers.

**Why it helps you.** Until now that time could only be guessed from the gap between two other History entries, and
only on the Pi itself. With the line in the result note, the AIs can read the real time from GitHub and tell whether
the check is fast enough (the goal is 10 seconds or less), without asking you to open anything.

**Anything to watch.** Nothing changes in what is installed, refused or asked. The line holds numbers only, never a
file name or file text. The first install after the App starts also loads the check's libraries, so that one can be
a little slower; the line says so ("first check since the App started").

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DEPLOYER_0_3_69_CHECK_TIME_DESIGN_REVIEW_2026-12-21.md` (MB-FABRIC-57, from the MB-FABRIC-44
review finding A4). Built on 0.3.68 (drafted as 0.3.66, then renumbered 0.3.67 and 0.3.68, before the Dell lane took each of
those numbers; never published under any of them).
- `hbd/state_length.py`: `measured()` runs `check()` unchanged and returns `(outcome, refusal, timing)`; `timing`
  has exactly `elapsed_ms` (monotonic clock, whole call including the estate read and, on the first call, the
  library import), `live_files_read`, `live_files_unread`, `entities_judged`, `result` (`PASS` or the refusal code)
  and `loaded_checker`. A refusal keeps the counts it reached (`CheckRefused.outcome`).
- `hbd/engine.py` `prepare`: one `STATE_LENGTH_CHECKED` audit event per package request whose check ran, pass or
  refusal, written before a refusal is raised; one log line; `facts["state_length_check"]` on the result, also on a
  refusal after the check (other refusals keep an empty Facts block, as before). Undo, rollbacks, the HTTP repair,
  the package tidy and the weather add-on job never run the check and write no event.
- `hbd/main.py` `report_markdown`: a "255 check" line above the Facts block (the block is cut at 6,000 characters and
  the key sorts last).
- Tests: `tests/house_brain_deployer/test_state_length_check.py` class E (6): one event on pass and on refusal with
  the same numbers in the result comment, numbers only, no event when the check does not run, exact milliseconds with
  a fake clock, the line survives a long Facts block.

</details>

## 0.3.68 — 2026-12-21: fix — the Dell instructions update now recognises what Home Assistant saved

**What changed.** The switch to the Dell's new instructions stopped safely with "INSTRUCTIONS_NOT_RECOGNISED" and
changed nothing. Home Assistant saves the instructions without their final blank line, so the Deployer did not
recognise the approved version it had installed itself. It now accepts the approved text exactly as Home Assistant
keeps it, and nothing looser.

**Why it helps you.** The switch to version 1.1-R4 (more house facts) can go ahead.

**Anything to watch.** Nothing new to approve: the same Approve tap as before.

<details><summary>Technical details</summary>

`hbd/ha.py` `dell_instructions_version`: a pinned version matches the exact pinned bytes, or those bytes with
leading/trailing whitespace removed (core `helpers/template` `Template.__init__` strips the template string). The mimic
now stores prompts stripped like core. Tests: `test_live_stripped_r2_is_recognised`; the old exact-only check fails it
(mutant killed). Live evidence: #561 result for `2026-12-21-dell-ai-update-r4`. Built on 0.3.67.

</details>

## 0.3.67 — 2026-12-21: the Dell learns more about the house

**What changed.** New Dell instructions (version 1.1-R4) can be switched on after your Approve. Besides the pool, the
Dell is now told the house's overall status, the weather, the warmest and coolest spots, energy right now (solar, home
use, export), outages, climate advice, the spa, irrigation and maintenance, all from summaries Home Assistant already
has.

**Why it helps you.** You can ask the Dell "is the solar working?", "is the power out?" or "is the spa on?" and get a
real answer instead of "I don't have that reading".

**Anything to watch.** Nothing changes until you approve the switch. Earlier versions stay available to switch back to.

<details><summary>Technical details</summary>

Review: `docs/validation/DELL_INSTRUCTIONS_1_1_R4_DESIGN_REVIEW_2026-12-21.md` (Q1–Q8). Built on 0.3.66.
- `hbd/ha.py`: `DELL_INSTRUCTIONS` adds "1.1-R4" (`hbd/dell_ai_instructions_v1_1_R4.txt`, SHA-256 `a33acb2a…62ec`,
  byte-identical to the reviewed candidate) as current; 1.1-R3 and 1.1-R2 stay pinned for Undo.
- Tests: `tests/test_dell_ai_v4_1.py`, `tests/house_brain_deployer/test_dell_ai_update.py::test_r3_to_r4`.

</details>

## 0.3.66 — 2026-12-21: a dashboard button for the Dell's AI, and the Dell learns about the pool

**What changed.**
- The Deployer can now add a button to a dashboard that opens Assist straight on "House Brain (Dell)", so you tap
  once instead of typing "Ask the Dell". It only allows a button for that one assistant, and only while that
  assistant cannot control anything.
- New Dell instructions (version 1.1-R3) can be switched on after your Approve. The Dell now gets the pool water
  temperature, the pool water verdict and the pool summary. It says "I don't have that reading" for something it is
  not told, and includes pool problems when you ask whether anything is wrong.

**Why it helps you.** On December 21 the Dell said the pool temperature was "unavailable" (it was never told it) and
said nothing was wrong while the pool sanitizer was very low. Both are fixed by giving it those facts.

**Anything to watch.**
- Each change still asks you first: one Approve for the new instructions, one for the button.
- If the Dell's assistant ever gets device control, the button is refused, and the instructions update stops.
- If the Dell does not answer its test question after the update, the old instructions are put back by themselves.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Review (R3, two passes):
`docs/validation/DELL_BUTTON_AND_MORE_HOUSE_DATA_DESIGN_REVIEW_2026-12-21.md` (MB-HOST-11). Built on 0.3.65.
- D5 (`hbd/dashboard_d5.py`): one more action, `assist`, shape exactly `{"action": "assist", "pipeline_id":
  <26 lower-case letters/digits>}` plus an optional boolean `start_listening`. "last_used" and "preferred" are refused.
  `dashboard_d5_runner._assist_check` reads the live pipelines before the tap and again after it: every assist
  pipeline the change adds must be named "House Brain (Dell)" and its agent must not report the CONTROL feature
  (`ASSIST_PIPELINE_NOT_THE_DELL`, `ASSIST_AGENT_CAN_CONTROL`). The owner's tap text says what the button opens.
- New closed request kind `house_brain_dell_ai_update_request.v1` (`hbd/dell_ai_update.py`): keys `schema`,
  `request_id`, `requested_by`, `tracking_issue`, `instructions` ("1.1-R3", or "1.1-R2" to undo). It finds the one
  Ollama conversation agent titled "House Brain (Dell)", reads Home Assistant's re-configure form first (known
  fields, model downloaded, no AI tools selected, the current instructions one of the pinned versions), saves the
  pinned body with no `llm_hass_api`, checks CONTROL off and asks the fixed question; on failure it saves the version
  it found back. Outcomes `DELL_AI_UPDATE_DONE`, `DELL_AI_UPDATE_FAILED`, `DELL_AI_ALREADY_CURRENT` (history admission
  in this release).
- `hbd/ha.py`: `DELL_INSTRUCTIONS` pins 1.1-R2 (`148029f5…be87`) and 1.1-R3 (`35a91e06…be91`, shipped as
  `hbd/dell_ai_instructions_v1_1_R3.txt`, byte-identical to the reviewed candidate); a new set-up uses 1.1-R3.
  `_body_guard` admits the re-save body of either pinned version and nothing else.
- Tests: `tests/house_brain_deployer/test_dell_ai_update.py`, `tests/test_hbd_dashboard_d5_assist.py`; the core
  fence test now declares `conversation.process` (added in 0.3.65 without a declaration).

</details>

## 0.3.65 — 2026-12-21: connect Home Assistant to the AI on the Dell laptop, in one tap

**What changed.** The Deployer can now connect Home Assistant to the AI running on your Dell laptop. After you tap
Approve, it adds the Ollama connection for the Dell, sets up one assistant called "House Brain (Dell)" with the
instructions you approved, asks it one test question, and adds a voice assistant of the same name. Nothing else can
be asked for in the request: the Dell's address, the model, the instructions and the names are fixed in the App.

**Why it helps you.** House Brain can then answer your questions with the house's own computer, so answers keep
working when the internet or the cloud AI is down. Like the cloud assistant, it can explain but it cannot switch,
lock, open or change anything.

**Anything to watch.**
- It stops, and deletes what it added, if the model is not already on the Dell (Home Assistant would otherwise start
  a large download), if the set-up form has changed in a way it does not know, if the assistant could control
  devices, or if it gives no answer to the test question.
- The new voice assistant is not made your default. Pick "House Brain (Dell)" in Assist to try it.
- The Dell must be on and at its reserved home address. If that address ever changes, the set-up stops with
  "DELL_UNREACHABLE"; reserving the address in the Orbi prevents that.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DELL_P3_HA_OLLAMA_AGENT_DESIGN_REVIEW_2026-12-20.md` (MB-HOST-11, findings G1, G2, G11); build
review: `docs/validation/DEPLOYER_DELL_AI_SETUP_DESIGN_REVIEW_2026-12-21.md`. Built on 0.3.64.
- New closed request kind `house_brain_dell_ai_setup_request.v1` (`hbd/dell_ai_setup.py`): keys `schema`,
  `request_id`, `requested_by`, `tracking_issue` only.
- `hbd/ha.py`: literals `DELL_URL_SHA256`, `DELL_MODEL`, agent and pipeline names; the approved instructions ship as
  `hbd/dell_ai_instructions_v1_1_R2.txt` and are pinned by SHA-256 `148029f5…be87` (any other bytes refuse
  before asking). `_body_guard` admits the Ollama flow start, exactly `{"url": <the pinned Dell URL>}`, a NEW conversation
  subentry, the one Dell agent body (no `llm_hass_api` key), and one `conversation.process` call with a fixed text
  to a conversation entity. The pipeline create admits the Dell pipeline name.
- Before saving the agent it reads the form: only the 8 known fields (core `ollama/config_flow.py`, 2026.12.3 = dev),
  `name` and `model` required, and the pinned model listed as "(downloaded)". After saving: no CONTROL feature, a
  non-empty answer to the fixed question. Any failure after the entry is created deletes that entry.
- History admission: `DELL_AI_SETUP_DONE`, `DELL_AI_SETUP_FAILED`, `DELL_AI_ALREADY_SET_UP` added to
  `migration/qualify_deployer_history.OUTCOMES` in this release (the 0.3.33 lesson).
- Tests: `tests/house_brain_deployer/test_dell_ai_setup.py` (16, L1 + L4 against the mimic, which now plays the Dell's
  Ollama); 6/6 hand mutants killed.
- The public store refuses a home-network address in App code, so the request carries `dell_url` and only the URL
  whose SHA-256 is `ha.DELL_URL_SHA256` is accepted (the 0.3.30 Companion pattern). The instructions ship as `.txt`
  (the store's allowed types), byte-identical to the reviewed `.jinja` candidate.

</details>

## 0.3.64 — 2026-12-20: refuse a package whose text could be too long for Home Assistant

**What changed.** Before it asks you to approve an install, the Deployer now checks every new package file for a
sensor whose text could pass 255 characters. Home Assistant cannot store a longer state and shows "unknown" instead.
A file like that is refused before anything is asked or changed, and the result names the sensor and how long its
text could get.

**Why it helps you.** From December 13 the pool advice read "unknown" every cold morning for a week, because its cold
water note made the text too long. The repository already checks for this; now the Deployer checks too, at the last
step before your house, so a file that skipped the repository check (or was built on a branch) cannot bring it back.

**Anything to watch.**
- An install can now be refused with "STATE_TOO_LONG". The fix is in the file (shorter text, or the long text in an
  attribute); ask the AI that sent it.
- Sensors already on the known long-text list still install; the approval message names them.
- If the Deployer cannot read one of your other package files (a link, a folder, a broken file), the approval message
  names it. The install can still go ahead.
- Undo is never checked, so putting old files back always works.
- The App now includes three widely used libraries (PyYAML, Jinja2, MarkupSafe), pinned to exact files.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DEPLOYER_STATE_255_CHECK_DESIGN_REVIEW_2026-12-20.md` (MB-FABRIC-32; source MB-FABRIC-27 findings
A5, N5). Built on 0.3.63.
- `hbd/ha_state_length.py` is `tools/ha_state_length.py` shipped as is; `hbd/ha_state_length_baseline.v1.json` is the
  App's copy of `contracts/ha_state_length_baseline.v1.json` (limit, assumptions, known list).
- `hbd/state_length.py` runs it in `Engine.prepare` after the content policy: estate = top-level live package files
  (`O_NOFOLLOW`, regular files, 2 MiB each, at most 1,000 entries and 64 MiB) minus the request's targets and retired
  files, plus the request's new bytes; only the request's entities are judged. `over`, `unbounded` or `invalid` and
  not on the known list: `STATE_TOO_LONG` (at most five named, the rest counted; names and numbers, never file text).
- Fail closed: request file not one YAML mapping or checker cannot finish: `STATE_LENGTH_UNREADABLE`; checker or
  known-list copy cannot load: `STATE_LENGTH_CHECK_UNAVAILABLE`; packages folder cannot be listed:
  `STATE_LENGTH_ESTATE_UNREADABLE`. A live file that cannot be read is named in the approval message and counts at
  the 96-character assumption.
- New pinned wheels (hashes match PyPI): PyYAML 6.0.3 and MarkupSafe 3.0.3 (cp314 musllinux aarch64), Jinja2 3.1.6.
  No new AppArmor rule, Home Assistant call or GitHub permission. Undo, the HTTP repair, the package tidy and the
  weather add-on job are not checked.
- Rollback-safe to 0.3.63: nothing is stored; an older Deployer simply does not check.

</details>

## 0.3.63 — 2026-12-20: find package files that were changed by hand

**What changed.** The Deployer can now make a read-only list of the package files on your house: each file's name,
size and fingerprint (a SHA-256 number that changes if even one letter of the file changes). An AI compares that
list with the repository and tells you which files no longer match what was installed.

**Why it helps you.** On December 20 an install stopped because one file had been edited by hand on the house, and
nothing had noticed it before. With this list, a file changed by hand shows up within the week, before an install
trips over it.

**Anything to watch.**
- Nothing is read until you tap Approve. The approval message says it lists the package files.
- It only reads. It changes no file, restarts nothing and sends no file content anywhere: only names, sizes and
  fingerprints go to the private GitHub issue the Deployer already posts its results to.
- It does not follow links or look inside folders; it lists them by name so the AI can say what it could not check.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DEPLOYER_0_3_63_PACKAGE_HASH_SWEEP_DESIGN_REVIEW_2026-12-20.md`. Owner reply 2026-12-20 04:20Z
"All 5" (front desk backlog round, pick 3, MB-FABRIC-29).
- `house_brain_lookup_request.v1` gains one optional boolean, `package_hashes`. Without it, lookup behaviour is
  unchanged byte for byte. Built on 0.3.62; no D5 or restart-hold code touched.
- `PKG1` block: one row per top-level entry of the packages root, sorted; `A <sha256> <size> <name>` for
  `.yaml`/`.yml`, `O` for other regular files, `L`/`D`/`S` names only for links, folders and special files, `E <code>`
  when a file is not fingerprinted (`TOO_LARGE` over 16 MiB, `TOTAL_CAP` past 64 MiB for the whole list, `LINK`,
  `NOT_REGULAR`, `UNREADABLE`), `U` for a name outside the inventory's name rule (shown escaped). Backups and hidden
  names are counted only. At most 1,000 entries.
- Each file is opened with `O_NOFOLLOW` and checked with `fstat` as a regular file; nothing is written, no new
  AppArmor rule, no new Home Assistant call.
- Output bound: full hashes when the whole list fits; otherwise 16-digit prefixes for every row; otherwise whole rows
  and a line saying the census is INCOMPLETE. Always ends with `END`.
- Offline compare: `tools/package_hand_edit_sweep.py` (accepts only the Deployer App's own comment on #561).
- Version order: numbered 0.3.63 and built on 0.3.62 (spa restart hold, which carries the 0.3.60 Core 2026.12.3
  fence); first drafted as 0.3.61, never published. Rollback-safe to 0.3.62: an older Deployer refuses the new key
  as `UNKNOWN_KEY`, reading nothing.

</details>

## 0.3.62 — 2026-12-20: installs never restart Home Assistant during a spa session

**What changed.** Before it changes anything, and again right before it restarts Home Assistant, the Deployer now looks
at Home Assistant's own "House Brain Restart Hold". That hold is on while a spa session runs, and on Saturday and Sunday
from 10 minutes before the spa start until 10 minutes after All Off. While it is on, the Deployer waits.

**Why it helps you.** On Saturday, December 19 an install restarted Home Assistant at 7:33 PM. The spa's safety rule
for a restart then turned everything off, and the spa hour ended 25 minutes early. This cannot happen from an install
any more.

**Anything to watch.**
- If you tap Approve during a spa session, nothing changes until it ends. The install then goes on and asks for the
  restart as usual.
- If the hold is still on after 90 minutes, nothing is changed (or the old files go back) and the result says why.
  You can ask again after the spa session.
- Putting old files back after a failed install is never held: that restart still happens at once.
- Until the House Brain Restart Hold is installed (`spa_session_helpers.yaml`), the Deployer behaves exactly as before.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/SPA_SESSION_HELPERS_AND_DEPLOYER_0_3_62_RESTART_HOLD_DESIGN_REVIEW_2026-12-20.md`. Owner reply
2026-12-20 "Build both" (MB-HOME-22 follow-ups: salt-cell spa temperature and restart guard).
- `Engine.wait_restart_hold()` reads `binary_sensor.house_brain_restart_hold` (read-only GET). Only the exact state
  `on` holds; missing, `unknown`, `unavailable`, a 502 while Core starts, or any other value never blocks (fail-open:
  a missing package can never strand an install). The reason shown is one of two fixed phrases, never text from Home
  Assistant. Polls at `poll`, honours stop, gives up after `Timing.restart_hold_max` (5400 s).
- Package installs and the weather add-on install check before the backup (held at the deadline: `ABORTED`, nothing
  written) and again after the restart Approve (held at the deadline: old files back, no restart). Tidy (no restart)
  and every rollback restart are never held.
- Audit events `RESTART_HELD`, `RESTART_HOLD_CLEARED`, `RESTART_HOLD_GAVE_UP`. No new ledger field, history file,
  WebSocket call or AppArmor rule.
- Built on 0.3.60 (Core 2026.12.3 fence). First drafted as 0.3.59, which was never published; 0.3.61 is held by MB-FABRIC-29.
- Rollback-safe to 0.3.60: the older Deployer simply ignores the hold.

</details>

## 0.3.60 — 2026-12-20: dashboard updates keep working after the next Home Assistant update

**What changed.** Before it changes a dashboard, the Deployer checks that your Home Assistant version is one it has
been checked against. Home Assistant 2026.12.3 came out on December 19 and can install with the Saturday December 26
update batch. It wasn't on the list yet, so after that update every dashboard change would have stopped safely
without doing anything. This update adds 2026.12.3. It was compared line by line with 2026.12.2: the parts the
Deployer uses to read and save dashboards are exactly the same.

**Why it helps you.** Dashboard updates (like the Home Center changes) keep working after the December 26 update,
with no wait for a fix.

**Anything to watch.**
- Nothing changes until you send a dashboard update and tap Approve on your phone, the same as before.
- It works on the version you have now and on 2026.12.3. Any other version is still refused before anything is
  written, and a later version needs its own check.
- No restart of Home Assistant and no new settings. Version 0.3.59 is a separate update still being built (it makes
  installs wait while the spa is running); it isn't part of this one.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DEPLOYER_0_3_60_CORE_2026_12_3_DESIGN_REVIEW_2026-12-20.md`. Owner reply 2026-12-20 "All 5"
(MB-HOME-34, front desk backlog round).
- `hbd/dashboard_d5_runner.QUALIFIED_CORE_VERSIONS` gains `2026.12.3` (now eight tags); the exact set is pinned by
  `tests/test_hbd_dashboard_d5_mimic.py`, which refuses 2026.12.4, 2027.1.0 and the near-miss strings
  `"2026.12.3 "`, `"2026.12.3.0"` and `"2026.12.30"`.
- Evidence (blobless fetch of `home-assistant/core` tags, read twice: `tools/core_d5_fence.py qualify` and by hand):
  2026.12.3 (`88cf139e`) keeps `lovelace/dashboard.py`, `const.py`, `websocket.py` and `helpers/collection.py`
  byte-identical to 2026.12.2 (`9bb855bb`); the whole `components/lovelace` tree is unchanged; the only
  `components/hassio` change is `update.py` (+5 lines, the Supervisor update entity after a failed update), and
  `hassio/services.py` (the `backup_partial` service the Deployer calls) is unchanged. Matrix record:
  `docs/validation/DASHBOARD_D5_CORE_VERSION_QUALIFICATION_MATRIX_2026-11-13.md` (2026-12-20 addition).
- Numbered 0.3.60 because 0.3.59 is claimed by the spa restart-hold release (Work Board #2029 comment 7880423096).
  The custody list keeps only published releases (adds 0.3.58), so a never-published 0.3.59 is not listed.
- No other source change: no new outcome, ledger field, history file or option (rollback-safe to 0.3.58).

</details>

## 0.3.58 — 2026-12-14: the weather add-on can be updated without manual copying

**What changed.** Your weather add-on (`hb_weather_observer`, the Bluetooth bridge for the garden and patio weather
stations) used to be updated by copying 15 files by hand in Studio Code. The Deployer can now do that one job for you.
An AI files the request; you get the same two taps as for any install: Approve the copy, then Approve the restart.

**Why it helps you.** No manual file copying. If the add-on does not load after the restart, the old copy goes back on
its own and Home Assistant restarts once more, without you doing anything.

**Anything to watch.**
- Nothing changes until you tap Approve. A backup is made first. The old copy is kept, never deleted.
- It works only for the weather add-on. It cannot install, change or remove any other add-on or integration.
- It only replaces the copy that is running now. If the version on the Pi is not the one the request expects, it
  stops before asking you and says which version it found.
- If the weather add-on is not running at the time, it stops without changing anything, because it could not tell
  afterwards whether the new copy works.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DEPLOYER_0_3_58_INTEGRATION_INSTALL_DESIGN_REVIEW_2026-12-14.md`. Owner reply 2026-12-14 "Go with
your pics" (front desk list item: build the Deployer route, and let weather 0.3.2 wait for it).
- New closed request kind `house_brain_integration_install_request.v1` (`hbd/integration_install.py`): one domain,
  the 15 files `build_observer.py` archives, read from the named merged commit (must be on `main`), checked against
  `tree_sha256` and `version`, each `.py` compiled and each `.json` parsed before any prompt.
- Staging, previous and failed copies live in `/homeassistant/.hbd_integrations/` (outside `custom_components`, so
  Home Assistant never loads them; same filesystem, so each move is one rename). Nothing is ever deleted.
- Health after the restart: Core `RUNNING`; `manifest/get` reports the new version; every config entry that was
  loaded before is loaded again; no error with a traceback from the add-on's own logger and no loader or set-up error
  naming the domain. Any miss restores the old copy and restarts once more.
- Intent file `integration_install_pending.json` survives a Deployer restart. Recovery never moves forward: it either
  finishes the health check it was in or restores the old copy.
- `ha.py` WebSocket allowlist gains exactly `manifest/get` and `config_entries/get`, pinned to this one domain.
  AppArmor gains read/write on `/homeassistant/custom_components/hb_weather_observer/**` and
  `/homeassistant/.hbd_integrations/**`, and listing on `/homeassistant/custom_components/` only.
- Request maker: `tools/supplementary_weather/make_install_request.py`. Re-ask (Try again) is refused for this kind.
- Rollback-safe to 0.3.57: an older Deployer ignores the new intent file, and the new kind is refused as unknown.

</details>

## 0.3.57 — 2026-12-13: dashboard updates work again on your current Home Assistant

**What changed.** Before it changes a dashboard, the Deployer checks that your Home Assistant version is one it has
been checked against. Your house now runs Home Assistant 2026.11.3, which wasn't on that list yet, so the first Home
Center badge update stopped safely before asking you anything. This update adds 2026.11.3, and also 2026.12.2, the
version planned for the December 19 update batch. Both were compared line by line with versions already on the list:
the parts the Deployer uses to read and save dashboards are the same.

**Why it helps you.** The 24 status chips from your old Home, Environmental and Engineering dashboards can now be
copied onto Home Center, and dashboard updates keep working after the December 19 Home Assistant update.

**Anything to watch.**
- Nothing changes until you send a dashboard update and tap Approve on your phone, the same as before.
- Any other Home Assistant version is still refused before anything is written. A later version needs its own check.
- No restart and no new settings.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3):
`docs/validation/DEPLOYER_0_3_57_CORE_FENCE_DESIGN_REVIEW_2026-12-13.md`. Owner reply 2026-12-13 "Yes, build it".
- `hbd/dashboard_d5_runner.QUALIFIED_CORE_VERSIONS` gains `2026.11.3` and `2026.12.2` (now seven tags); the exact set
  is pinned by `tests/test_hbd_dashboard_d5_mimic.py`, which refuses 2026.11.4, 2026.12.0, 2026.12.1 and 2026.12.3.
- Evidence (blobless fetch of `home-assistant/core` tags): 2026.11.3 (`92da9f15`) has an empty diff from 2026.11.2
  over `components/lovelace`, `components/hassio` and `helpers/collection.py`. 2026.12.2 (`9bb855bb`) keeps
  `lovelace/dashboard.py`, `lovelace/websocket.py` and `helpers/collection.py` byte-identical; `lovelace/const.py` only
  adds a `LovelaceService` enum; `lovelace/__init__.py` removes the legacy `lovelace: mode:` option (deprecated since
  2026.8), which storage dashboards do not use. Matrix record:
  `docs/validation/DASHBOARD_D5_CORE_VERSION_QUALIFICATION_MATRIX_2026-11-13.md` (2026-12-13 addition).
- No other source change: no new outcome, ledger field, history file or option (rollback-safe to 0.3.56).

</details>

## 0.3.56 — 2026-11-29: dashboard scans no longer give away hints about PINs or passwords

**What changed.** When the Deployer looks through your dashboards (a "scan"), it posts a short summary on GitHub. Until
now that summary included a plain fingerprint of each dashboard. If a dashboard held a short secret, such as an alarm
PIN, someone could use that fingerprint to work the secret out by trying guesses. The fingerprint is now locked with a
private key that never leaves this App, so it can't be used to guess anything. The same fix covers three other places
that showed the fingerprint: rename results, the "dashboard changed" message and the "save check failed" message.

**Why it helps you.** Secrets inside your dashboards stay private, and renaming entities in a dashboard still checks
that the dashboard hasn't changed since you scanned it.

**Anything to watch.**
- If you scanned a dashboard **before** this update and then ask for a rename, it will say "Scan again" and change
  nothing. Just run the scan again (one read-only tap) and use the new result.
- Undo of a rename made before this update still works.
- Nothing else changes: no restart and no new settings.

<details><summary>Technical details</summary>

Not merged, published, installed or live qualified merely because this changelog is present. Design review (R3 v3):
`docs/validation/DEPLOYER_0_3_56_SCAN_HASH_DESIGN_REVIEW_2026-11-29.md`. Owner pop-ups 2026-11-29 "Design and build
now", "Build it (Recommended)", "Merge after #1961 (Recommended)". Finding P1 (High, since 0.3.43).
- Scan lines are `DBS2 … tag=<HMAC-SHA256 of the canonical config>` (were `DBS1 … sha=<plain SHA-256>`). Key: 32 random
  bytes in `/data/dashboard_tag_key` (0600), created on first use, replaced when damaged, never posted, logged or
  journalled.
- A rename binds to the tag (`expect_config_sha256`, name and shape unchanged); a pre-0.3.56 value refuses as stale,
  with no migration window and no different reply.
- Facts `config_tag_before/after` (were `config_sha256_*`); stale and read-back reasons carry tags or an error code.
  Undo copy shape unchanged; no new outcome, ledger field or history file (rollback-safe).
- Tests `tests/house_brain_deployer/test_dashboard_scan_tag_0356.py`; mutants ST01-ST08
  (`tests/house_brain_deployer/mutation_scan_tag_0356.py`); `mutation.py` DB01-DB11 unchanged and killed.

</details>

## 0.3.55 — 2026-11-23 (D5 view badges appended verbatim; promote tap states removed readouts; SOURCE ONLY; built on 0.3.54)

**In plain words.** This update lets the House Brain copy the small status chips (for example "Indoor", "Outdoor",
"Hottest") from your old Home, Environmental and Engineering dashboards onto Home Center, so you can later delete those
old dashboards without losing anything.
- The chips are copied exactly as they are and shown in the normal badge row at the top of the Home Center page.
- On the old dashboards they were saved in a spot Home Assistant never draws, so you may be seeing them for the first
  time.
- Nothing is copied until you approve it on your phone. Each copy keeps a backup and an Undo.
- When a dashboard is replaced by a newer test version, your phone now also lists the sensor readings that would
  disappear, not only the controls.
- This update also includes 0.3.54, which was never released on its own. It lets an AI ask for a read-only copy of
  every dashboard (with secrets blanked out), posted to GitHub only after you tap Approve, at most once a day. It
  changes nothing in your house.
- **Watch for:** nothing changes by itself. The first chip copy to Home Center will arrive as a separate request on
  your phone.

**Not merged, published, installed or live qualified merely because this changelog is present.** Design review (R3 v3)
before the build: `docs/validation/DEPLOYER_0_3_55_BADGE_APPEND_DESIGN_REVIEW_2026-11-23.md`. Owner pop-ups 2026-11-23
"Separate small update" and "Visible badge row (Recommended)".
- **`append_view_badges`**, a third op of the transplant request: copies view badges unchanged from a source view's
  `badges` or `header.badges` onto the end of a D5-owned target view's `badges`. The pinned frontend (`113f90eb`)
  draws badges only from `view.badges`, so `header` is never written (finding R-1). Each badge is one copied part with
  its own pointer, so source hash binding, D5 ownership, the owner's tap (entities, controls, actions), backup, Undo,
  re-check after the tap, per-part read-back and restart recovery are the transplant's, unchanged. Refused:
  `BADGE_SOURCE_KEY`, `SOURCE_BADGES_NOT_FOUND`, `BADGE_SELECTION`, `TOO_MANY_BADGES` (over 40 per op),
  `TARGET_BADGES_SHAPE`, `TARGET_VIEW_IMMUTABLE`, `SOURCE_BADGE_SHAPE`, `BADGE_ALREADY_ON_TARGET_VIEW` (never skipped),
  `TRANSPLANT_DUPLICATE`.
- **NDEC:** view `badges` may be added or extended, the old list kept as an exact prefix (`NDEC_BADGES_TYPE`,
  `NDEC_BADGE_REMOVED`, `NDEC_BADGE_CHANGED_OR_MOVED`). `header` and every other view key stay frozen.
- **Tap text:** a transplant with badges counts its parts ("1 section(s), 22 badge(s)"); a section/card-only transplant
  shows the 0.3.54 text byte for byte. New fact `copied_badges`.
- **Promote** (brief item f): the tap also states the readouts it removes (the list, or the count when the list does not
  fit one tap; never a cut list). Facts `readouts_removed_total`, `readouts_removed` (first 60).
- No new outcome, WebSocket method, permission or request schema. Tests:
  `tests/test_hbd_dashboard_d5_badge_append.py` (incl. a composition run on the three archived live configs and the
  Steward ledger); mutants M55-01 to M55-15 in `tests/house_brain_deployer/mutation_d5_0352.py`.

## 0.3.54 — 2026-11-23 (read-only dashboard snapshot posted as issue comments; SOURCE ONLY; built on 0.3.53)

**Not merged, published, installed or live qualified merely because this changelog is present.** Record:
`docs/validation/DASHBOARD_SNAPSHOT_KIND_2026-11-23.md` (design D-A, owner pop-up 2026-11-23 "Build D-A"); Home Center
deep dive R2 build 1.
- **Snapshot** (`house_brain_dashboard_snapshot_request.v1`, new `hbd/dashboard_snapshot.py`): read-only, lookup
  allowance, the owner's Approve first like every lookup. Reads `lovelace/dashboards/list`, `lovelace/config` (force
  false) for each dashboard and `config/entity_registry/list`: all three were already allowed, with their guards
  unchanged. **No new WebSocket or HTTP method; no write.** Posts every dashboard's config, redacted, with its live and
  exported SHA-256, as `DSNAP1` comment parts (canonical JSON, zlib, base64, 58,000 characters a part, per-part and
  whole sha256) on the tracking issue, then the result with the summary. The request has no field that steers what is
  read.
- **Why comments (finding F1):** this App's GitHub permissions stay `contents: read`, `issues: write`. A file on
  `deploy/requests` would have needed `contents: write`, which reaches every branch.
- **Redaction:** new `hbd/dashboard_redact.py` is a byte-identical copy of the Dashboard Steward's `redact.py`
  (test-enforced), so the snapshot and the Steward export hash alike; `net.redact` also runs over the JSON.
- **Bounds:** one posted snapshot per 24 hours (checked before asking); at most 16 parts, else no part posted; a part
  that fails stops the run; 32 MiB of JSON; the 0.3.43 limits of 64 dashboards and 3 MiB per config; listed
  dashboards it cannot take are counted (`dashboards_not_read`).
- **Rollback-safe outcomes** (owner pop-up 2026-11-23 "Reuse scan results", R3 review N2): the snapshot records only
  `DASHBOARD_SCAN_OK` / `DASHBOARD_SCAN_FAILED`, admitted since 0.3.44, so reinstalling 0.3.53 or older after a
  snapshot still starts. The failure kind is the first word of the first reason (`SNAPSHOT_DAILY_LIMIT`,
  `SNAPSHOT_READ_FAILED`, `SNAPSHOT_TOO_LARGE`, `SNAPSHOT_PARTIAL`). A snapshot re-ask is refused `REASK_LOOKUP`, like a
  scan.
- **No hash oracle:** the unredacted config hash is posted only when nothing was redacted (independent review R1).
- Tests: `tests/house_brain_deployer/test_dashboard_snapshot.py`; mutants SN01–SN11 in `mutation.py`.

## 0.3.53 — 2026-11-23 (D5 promote and adopt: revise a dashboard that holds copied sections, and let the owner's own edits back in; SOURCE ONLY; built on 0.3.52)

**Not merged, published, installed or live qualified merely because this changelog is present.** Design review run 2,
`docs/validation/HOME_CENTER_DESIGN_REVIEW_2026-11-23.md` (B1, B2, B3). Owner pop-up "All of the above" (2026-11-23).
- **Promote** (`house_brain_dashboard_promote_request.v1`, B1): makes a D5-owned dashboard a byte-for-byte copy of another
  D5-owned dashboard (typically the test dashboard `/home-command-center` → `/home-center`). Both ownerships are proven
  as in 0.3.52 and both live hashes must equal what D5 last wrote; the result hash must equal the source hash. Every byte
  of a D5-owned dashboard was either checked by the R2 card guard (create/replace) or approved by the owner's tap
  (transplant/adopt), so promote admits nothing new; the tap shows the **control difference** (controls added and
  removed, new actions), which must equal the request's declared lists. Backup, hash-bound Undo, exact read-back,
  `FAILED_MANUAL` on uncertainty, read-only restart reconcile. Needed because 0.3.52 replace re-checks the whole new
  config with the R2 guard and so refuses any dashboard that holds transplanted content (reproduced).
- **Navigation rebase in promote** (R3 worker finding, 2026-11-23): the test dashboard's own buttons and `back_path`s must
  point at the test dashboard while the owner reviews it, and at the main address after promote. An optional
  `rebase_navigation` may only be `{"from": "/<source>/", "to": "/<target>/"}`; it rewrites only `navigation_path` and
  `back_path` values under that prefix (never text, templates or other keys), must be exactly reversible
  (`REBASE_AMBIGUOUS` otherwise) and must rewrite something. The tap says how many paths were rebased and how many other
  mentions of the source address were kept. The candidate hash is the rebased config.
- **Adopt** (`house_brain_dashboard_adopt_request.v1`, B2): after the owner edits a D5 dashboard in the UI, one tap records
  the live config as D5's own. **No write, no backup needed.** Only for an address the ledger proves D5 owned, only when
  the live hash differs from D5's last write, and bound to the exact live hash.
- **Shorter, denser phone text (B3):** controls grouped by domain (`input_number: a, b; script: c`); a transplant lists only
  the controls **new** to the target (the rest are counted); fixed text shortened. Long lists are still refused, never cut.
- Startup history admits `D5_DASHBOARD_PROMOTED` and `D5_DASHBOARD_ADOPTED`; custody list gains 0.3.52.
- **Workflow composition test** (`tests/test_hbd_dashboard_d5_promote_adopt.py::WorkflowComposition`): the planned sequence
  transplant → (replace refused) → promote → owner edit → (replace refused) → adopt → replace → Undo, end to end.
- Mutants M53-01…M53-14 added to `tests/house_brain_deployer/mutation_d5_0352.py` (43 in total, all killed).

## 0.3.52 — 2026-11-22 (D5 replaces its own dashboard at a stable address, copies old sections verbatim, and a named control row can no longer toggle on one tap; SOURCE ONLY; built on 0.3.50)

**Not merged, published, installed or live qualified merely because this changelog is present.** 0.3.51 stays reserved
for the Kwikset authenticated PLAN bridge (#1637) and is not part of this build. Deep dive:
`docs/validation/HOME_CENTER_MAIN_DASHBOARD_DEEP_DIVE_2026-11-22.md` (findings A2, A3, A4; section 6).
- **Replace own dashboard** (`house_brain_dashboard_replace_request.v1`, A2): replaces the whole config of a dashboard that
  **D5 itself created**, so `/home-center` keeps its address across revisions. The request names the D5 request whose
  result the dashboard still holds (`provenance_request_id`); the Deployer proves it from its own ledger (an owning
  outcome: created, replaced or transplanted, never a dry run or a patch) and the exact request file on
  `deploy/requests` (its SHA-256 must equal the recorded digest). The live hash must equal what D5 last wrote: an owner
  edit in the UI refuses it (`D5_OWNED_CHANGED_SINCE_LAST_WRITE`). The 0.3.50 creation of `/home-center`
  (`2026-11-22-home-center-r2-create-01`, hash `3b17e874…c12d`) is proven this way; no adoption step is needed. The new
  config passes the same closed R2 card guard as a create. Same owner tap, Core fence, partial backup, hash-bound Undo
  copy (the existing dashboard undo request), exact read-back, `FAILED_MANUAL` on uncertainty, read-only restart reconcile.
- **Verbatim transplant** (`house_brain_dashboard_transplant_request.v1`, A3): appends whole sections or cards, byte for
  byte, from a source dashboard bound to `expect_source_config_sha256` (re-read live, never written) to the end of a
  D5-created target bound to its current hash. Owner decision 2026-11-22 (pop-up "A: copy as-is"): copied subtrees keep
  their templates and custom cards as they are. Every house-changing entity in the copy (templates scanned too) must be
  declared in `expect_control_entities` and is listed on the owner's phone with the actions it can run and whether it
  holds templates/custom cards; a list too long for one tap is refused, never cut. Read-back checks the target hash, the
  canonical JSON of every copied part, and reports whether the source is unchanged. The result (copied control and
  entity ids) is posted on the tracking issue.
- **A4 fix**: in an `entities` card, a row whose entity can change the house must say `type: simple-entity` or
  `attribute` (Home Assistant frontend `create-row-element.ts` `DOMAIN_TO_ELEMENT_TYPE` renders a typeless row as a
  live toggle/slider/run button), and such a card may not show the header toggle-all switch (`hui-entities-card.ts`
  `computeShowHeaderToggle`: on when `show_header_toggle` is true, or when titled and unset). Frontend `dev` `9eb51a8c`.
- New outcomes `D5_DASHBOARD_REPLACED` and `D5_DASHBOARD_TRANSPLANTED` are admitted by the startup history check.
  Custody list gains 0.3.50 (published and installed 2026-11-22).
- Mutants M52-01…M52-26 (25 run, all killed; M52-18 dropped as equivalent), `tests/house_brain_deployer/mutation_d5_0352.py`.

## 0.3.50 — 2026-11-18 (Dashboard Steward D5 owner-approved dashboard create/patch, native display cards; SOURCE ONLY; built on 0.3.49)

**Not merged, published, installed or live qualified merely because this changelog is present.** First written as
0.3.47 (ChatGPT, 2026-11-13) and re-stamped 0.3.50 after the owner moved the 0.3.49 hang fix first (2026-11-17/18).
The original Dashboard Steward D0–D3 App PR #1605 stays separate and unmodified.

- Closed create/patch schemas for storage-mode dashboards. **R1** admitted only additive static Markdown; **R2** (ported
  from the Dashboard Steward lane, 2026-11-14) admits one closed set of native display cards (heading, tile, entities,
  glance, button, sensor, gauge, history-graph, weather-forecast, markdown, conditional, grid, vertical/horizontal stack)
  and **sections** views on create. Card actions may only open more-info, do nothing, or navigate to an absolute path.
  An entity whose domain can change the house is refused unless the request names it in `allowed_control_entities`
  (the owner's phone shows those names) and its tap/hold actions are explicit; service calls, targets, url actions,
  custom cards, iframes, strategies and templates stay refused. A created subview must be reachable by navigation.
  On an existing dashboard repoint, removal, replacement, reordering and subview changes stay refused.
- Candidate plan compiled deterministically against a SHA-256-pinned exact baseline. A model-supplied
  `owner_binding` is an untrusted consistency claim, NOT owner consent. Deployer's genuine owner-authenticated
  `DEPLOY` action, a partial backup, post-approval drift checks and the global writer lock are required.
- Fail-closed writes, exact readback, undo snapshot and conservative no-clobber rollback; uncertain post-write
  state triggers `FAILED_MANUAL` and preserves any concurrent owner's edits. New-dashboard cleanup requires
  a matching exact raw registry ID and unchanged empty configuration.
- Durable post-approval D5 intent enables *read-only* restart reconciliation. No write is replayed after
  interruption; unknown content/identity freezes the workflow for recovery. Original dashboard scan/rename/
  undo and history migration are maintained.
- Runs on 0.3.49: the page, snapshot, loop bound and last-run verdict are unchanged by D5; a D5 owner tap waits through
  the same `should_stop` heartbeat as every other approval.
- **Native target-HA WebSocket qualification (the installed Core's version), ARM64 app release, full 12-point Dashboard Steward
  NDEC/registry-backed validation and owner exact-head merge/install signoff remain separate release gates.**
- Sequence: 0.3.49 hang fix, then this D5 source (0.3.50), then the Kwikset authenticated PLAN bridge as 0.3.51.
  Each upgrade requires its own approval. Kitchen installation still requires distinct Plan, Deploy, and Restart owner actions.

## 0.3.49 — 2026-11-18 (the Deployer never leaves an empty page again; a stuck start or loop is visible and bounded)

Live on 2026-11-17 the Deployer's page showed 502 and the App looked dead. Cause read from code: the page was the last
thing started (after the Journal and the startup recovery, which can wait hours for a phone tap), a held start exited
without ever serving it, the loop's last-resort handler read the Journal unguarded, and every page view read the Journal
on the page thread. No install or Journal format changed; Deploy and Restart still need their own two taps.
- **Page first.** The page starts before anything else. While the App starts it says "Starting" (with the retry count if a
  start failed); if the start is deliberately held (`STARTUP_*` / `FORWARD_*`) the App now **stays up** with the page
  saying "Held" and the code (status `HELD` and one push are still sent once; Stop or Restart the App to leave). The page
  shows no approval control for a start. An unexpected start failure is tried 3 times, 60 s apart, then the App exits
  (code 2) as before; a refused configuration still exits at once.
- **The loop cannot die silently, and cannot spin.** The last-resort handler can no longer raise (an unreadable
  Journal is logged instead). A loop-level error backs off 5 / 15 / 30 / 60 s; 20 in a row exit with code 3 so the
  Supervisor or the owner restarts it. A poll that fails is handled as before.
- **The page reads a snapshot.** The main loop reads the Journal (open install? release status) and the page only shows
  the last answer, so a slow or locked Journal can no longer stall the page. If the loop has not reported for 15
  minutes the page says so. Page connections time out after 30 s.
- **Liveness without opening the page.** The status entity (while no install is open) gains `heartbeat_at`, `started_at`,
  `loop_errors`, `page_ok` (the page thread answers a loopback connection) and `previous_run`.
- **How the last run ended.** `/data/last_run.json` says `clean_stop`, `held:CODE`, `refused:...`, `loop_failed:...`,
  `crashed:Class[:CODE]` or `killed_or_power_loss` (the file still said "running" at the next start). A bad ending
  is audited (`PREVIOUS_RUN_UNCLEAN`) and pushed at most once per 6 hours. `crash_trace.txt` (fatal signals) and
  `hang_trace.txt` (all thread stacks after 15 minutes without a heartbeat; it only writes, it never restarts anything)
  are kept in the data folder; they hold no values, only code locations.
- A page that cannot start (port taken, denied) is logged and never stops the App. `HBD_ONCE=1` still makes a held start
  report and exit 2 at once. A held start's only new writes are the three diagnostic files above.
- Not in this version: no Maintenance change (it still lists only stopped Apps as held; owner gate), no GitHub comment at
  startup, no page-side approval of the startup recovery question (it stays on the phone), no `watchdog:` URL.
- Tests `test_page_first.py` (22; all fail on 0.3.46); changed: `test_page_banner_and_busy_probe`, `test_release_status.py`
  (3), `test_startup_held_report.py` and `test_l4_legacy_migrate.py` (a held start now stays up); mutants P01–P14, R20 re-anchored.

## 0.3.46 — 2026-11-02 (Try again works for a dashboard rename or undo)

Live on 2026-11-02 (#561 6578409740), the page's **Try again** for a timed-out dashboard rename was REFUSED
`manifest: MISSING_KEY`: the re-ask path read every original as a package install. Nothing changed.
- A re-ask (page Try again or a filed `house_brain_reask_request.v1`) of a dashboard **rename or undo** now runs the
  dashboard path under the re-ask's id, with the same guards as a re-asked install: the original is pinned to its
  ledger digest, at most 2 tries, Reject stays final, the daily install limit applies and it is linked to its original.
  The rename stays bound to the scan (config SHA-256 and replacement count), asks the owner again, makes the backup
  and keeps its own Undo copy (`undo_of` = the re-ask id).
- A re-ask of a dashboard **scan** is refused `REASK_LOOKUP`, like a lookup (file the scan again).
- Startup recovery treats a dashboard re-ask like a dashboard request: no files changed, nothing to recover.
- Tests `test_dashboards.py` `ReaskDashboard` (6; the 5 behaviour tests fail on 0.3.45); mutants RD01–RD05.

## 0.3.45 — 2026-11-02 (an active "Allow more today" no longer holds a start; owner "dig deep and figure it out")

0.3.44 named the live cause: `STARTUP_REFUSED:HistoryError:ACTIVE_SOURCE_LIMIT_GRANT`. On 2026-11-01 at 10:50 (Arizona)
the daily install limit was lifted until midnight ("Allow more today"). The startup re-check of the moved history ran the
migration rule "a still-active limit lift must not travel with a history moved in from elsewhere" on the Deployer's own
history, so every start before midnight was held: first the 0.3.43 update (an approved Cooling install waiting for its
preconditions was stopped by it), then every Start after it.
- The startup re-check of the Deployer's own history (`deployer_working_journal`, `qualify(..., own_history=True)`) no
  longer applies that rule; the owner's current lift keeps working (`Journal.limit_lifted_until`). A history moved in
  from elsewhere (Prepare/Select, imports, recovery merges) still refuses an active lift, and `own_history` is refused
  for any merge (`OWN_HISTORY_SCOPE`). Mutants LG01–LG04.
- Before 0.3.45, a restart on a day with an active lift simply had to wait until local midnight.
- **Daily install limit up to 24** (owner 2026-11-02: "I would increase that from 12 to 24"): the option
  `max_approval_requests_per_day` now accepts 1 to 24 (was 1 to 12). The default stays 4; the owner's own setting is
  changed in the App's Configuration.

## 0.3.44 — 2026-11-02 (a held start names its cause; dashboard outcomes admitted; owner "dig deep and figure it out")

Live 2026-11-01 22:30Z: the owner updated 0.3.42 to 0.3.43 while an approved install (the Cooling chat's
`2026-11-01-cooling-r20-diagnostics-r4-install-01`) was waiting for its preconditions. The App logged "stop requested
while waiting (PRECONDITIONS)", and every start of 0.3.43 since then was held with a bare `STARTUP_REFUSED`. That code
hid the underlying error, so the cause could not be read from the log.
- **A refused moved-history start names its cause:** `STARTUP_REFUSED:<class>[:<CODE>]`, e.g.
  `STARTUP_REFUSED:HistoryError:LEDGER_SCHEMA` or `STARTUP_REFUSED:FileNotFoundError:ENOENT`. Only the exception class and
  a fixed upper-case code or errno name are shown; never a message, path or data. Same for the startup authorization.
- **The 0.3.43 dashboard outcomes are admitted** by the startup history check (`DASHBOARD_SCAN_OK`,
  `DASHBOARD_SCAN_FAILED`, `DASHBOARD_RENAMED`, `DASHBOARD_RENAME_FAILED`, `DASHBOARD_UNDONE`, `DASHBOARD_UNDO_FAILED`).
  Without this, the first dashboard result would have held every later start, the same failure as 0.3.33. No dashboard
  request had run, so this was not the cause of the live hold. The existing guard test
  (`tests/test_qualify_deployer_history.py`) would have caught it, but it was not run before the 0.3.43 merge.
- Nothing else changes; every other startup check is unchanged.

## 0.3.43 — 2026-11-01 (dashboards: read-only scan and owner-approved rename; owner "Build it")

The replacement Ondilo probe reports on `sensor.tonto_ln_pool_*_2`; the old names stay for the spa, so the dashboards
had to be re-pointed and nothing in House Brain could write a dashboard (#158).
- **Dashboard scan** (`house_brain_dashboard_scan_request.v1`, read-only, asks first like a lookup): for up to 16
  entity ids, every dashboard's url path, mode, config SHA-256 and whole-name counts, plus the automations, scripts,
  scenes and groups that use each id (`search/related`). No dashboard content leaves the house.
- **Dashboard rename** (`house_brain_dashboard_rename_request.v1`, asks first, DEPLOY allowance): in one
  storage-mode dashboard, whole-name renames of up to 16 entity ids, only if the dashboard still hashes to the
  scanned SHA-256 and the replacement count matches. After Approve: a partial Home Assistant backup, the old config
  kept in `/data/dashboard_undo`, `lovelace/config/save`, then a read-back that must match (else the old config is
  saved back). No package file changes, no restart.
- **Dashboard undo** (`house_brain_dashboard_undo_request.v1`, asks first): puts the kept config back, only while
  the dashboard is exactly what the rename wrote.
- The WebSocket allowlist gains exactly `lovelace/dashboards/list`, `lovelace/config` (no force),
  `lovelace/config/save` (a dict of at most 3 MB) and `search/related` (one entity id). Mutants DB01–DB11.

## 0.3.42 — 2026-11-01 (startup recovery on the moved history can read the original request; owner "fix it")

Live 2026-11-01: the Deployer restarted at 03:41Z in the middle of the owner-approved install
`2026-11-01-aquarite-spa-aware-1-3-r1`. On the moved history its start held. After the owner's recovery tap it stopped
with `MANIFEST_CUSTODY`, and the page showed 502. The owner-tap recovery (#985) requires the exact original request,
but production passed a reader that always said "unavailable", so that recovery could never finish.
- **Startup recovery reads the original request**, read-only: `deploy/requests/<id>/manifest.json` at the requests
  branch head, through this App's own GitHub connection (its key store is in `/data`, outside the moved history).
  A re-ask resolves to its original under the re-ask's id; a lookup has nothing to recover. Every recovery check
  stays: the request must still hash to the interrupted install's digest. Any failure returns nothing, and the start
  holds as before. The reader never retires a token.
- After the owner's tap the old files are put back and the App stops once more (by design); the next Start runs
  normally.

## 0.3.41 — 2026-10-31 (5-minute statistics and a fixed window; owner "Yes, build 0.3.40")

- Built as 0.3.40 and renumbered: the Deployer lane merged its own 0.3.40 first (#1401, missed approvals + Try again).

- The statistics part of a lookup can also read Home Assistant's **5-minute short-term statistics**:
  - `statistics_period: "5minute"` with `statistics_hours` 1–24 (instead of `statistics_days`);
  - the guard refuses a 5-minute window that is longer than 24 h, starts more than 40 days ago (the short-term
    statistics are purged with the states) or ends in the future.
- Any statistics window can start at a fixed UTC time: `statistics_start` (`YYYY-MM-DDTHH:MM:SSZ`). A window that
  would end in the future is refused before any read. The approval message names the window.
- Same `STS1` rows and budget rules; the header says "short-term statistics" for 5-minute reads.
- Without the new fields, a request behaves exactly as in 0.3.40. No new outcome; AppArmor and every other part unchanged.
- 0.3.39 is held by the draft pool-inspector overlay (#1371) and is not published.

## 0.3.40

Missed approvals stay on the page (owner 2026-10-26: "I really don't like that I only get 15 minutes to approve…
if I do miss something, I can just go back to the list and hit approve"; pop-ups "Also restart wait to 60 min" and,
on 2026-10-31, "Mine becomes 0.3.40", because 0.3.39 is the ChatGPT pool-inspector draft #1371).
- **Missed (last 24 hours):** every deploy or restart approval that expired unanswered (ledger `TIMED_OUT`, or
  `ROLLED_BACK` with `restart_timed_out`) is listed on the page with an owner-only **Try again**. A tap runs the
  unchanged re-ask path as a re-ask by the owner, under the id `<original>-again<N>`. The original manifest is
  pinned to its ledger digest at the branch head, the approvals are fresh, and the limits are those of a filed re-ask
  (at most 2, Reject final, lookups refused, the daily install limit). No GitHub file is written. No new ledger
  field (the startup history check accepts a closed set): recovery rebuilds the re-ask from its id and its
  original's `reasked_by`. A filed file of the same id still wins. A request a re-ask was refused for is not offered.
  Practice mode offers nothing.
- **Coming up:** the page lists, read-only, up to 10 requests waiting on GitHub behind the current one.
- **Restart approval wait:** `restart_approval_timeout_minutes` 2–60, default 60 (was 2–30, default 10). An
  existing install keeps its saved value. In 16 days, 5 restart approvals expired unanswered and no deploy approval
  did.

## 0.3.38 — 2026-10-25 (read-only Recorder statistics lookup; owner "All of the above and any other method")

- Built as 0.3.37 and renumbered by owner pop-up "Mine becomes 0.3.38": the Deployer lane released 0.3.37 first (#1301).

- New optional lookup part, named in the approval message and read only after Approve:
  - `statistics_entities` (≤ 16), with `statistics_period` (hour/day/month, default hour), `statistics_days` (hour
    ≤ 31, day ≤ 366, month ≤ 1,096) and `statistics_types` (mean/min/max/change; default mean/min/max).
  - It makes one WebSocket `recorder/statistics_during_period` read of the long-term statistics already recorded and
    posts it as `STS1` rows, with the same budget rules as `HST1` (SKIPPED whole, `END` always kept).
  - The guard admits only the message the lookup builds: exactly six fields, ids, period, types and a bounded window.
- Sense `NameUserGuess` is a true/false flag and is now shown as `name-guessed` (0.3.36 printed "guess true").
- No new outcome. AppArmor, the Sense renew and every other part are unchanged.

## 0.3.37 — 2026-10-25 (Go back retired on the moved history; owner pop-up "Retire it", after #985 M9 passed)

- #985 M9 passed: one clean week on the moved history (2026-10-18 → 2026-10-25), and the old local Deployer is being
  removed. The page's "Go back to the previous history" pointed at the history as it stood at Select (2026-10-17): it
  lacks every later result and Undo record, and 37 request folders filed since would look new again.
- The page now offers Go back only while a selection waits for the restart (an exact undo). On the moved history it is
  never offered, and a tap from a page rendered before the restart is refused (logged, nothing changed).
- Unchanged: Unselect requests, the emergency option `return_to_previous_history` (its log line now says what is not in
  the previous history), Prepare/Select/Reset, startup on the moved history.
- Tests: `test_go_back_is_retired_once_running_on_the_moved_history` replaces the old moved-history Go back test;
  mutants RT01–RT02 (LM27 removed with the code path it guarded).

## 0.3.36 — 2026-10-25 (more Sense tags, compact line; owner "Build it")

- The Sense device list adds four tags, each bounded:
  - Sense's expected always-on watts (`AO=…W`, a number 0–5,000 rounded to 1 W, else left out);
  - its always-on flag (`always-on`);
  - the first name guess (`guess …`, ≤ 40 characters);
  - combined devices (`combines …`), by name only: never an id, at most 5 plus a count.
- The line shows exceptions, not defaults:
  - `type=` once, with `(Sense: …)` only when Sense's default type differs;
  - `hidden`, `revoked`, `pending`, `virtual`, `no-timeline` and `renamed` only when set;
  - `was …` only for a changed original name;
  - dates as `c=` / `f=`.
  - The live 73-device list now takes about 9,000 characters instead of more than 20,000, so nothing is left out.
- Unchanged: the read path, the one renew after a 401, never a password login or logout, the `.storage` boundary,
  redaction, output budget, outcomes and AppArmor.

## 0.3.35 — 2026-10-24 (lookup output budget; Sense renew like Home Assistant; owner "fix the bug ... dive deep", "Approve renew-like-HA")

- Live faults on 0.3.34 (#561):
  - `2026-10-24-sense-history-7d-r1` lost its `END` line (6390402021). The history budget did not count its SKIPPED
    lines, its header or `END`, and the final 20,000-character cut fell mid-line.
  - `2026-10-24-sense-device-tags-r1` ended `SENSE_TOKEN_REFUSED` (6390505216). Home Assistant's Sense library renews
    its token in memory and Home Assistant never writes it back, so the stored token goes stale.
- Output budget, so no lookup loses its end:
  - with other parts, the template part keeps at most 4,000 characters, and the Z-Wave, history and Sense parts share
    the rest equally;
  - history reserves its header, the SKIPPED lines still to come and `END`;
  - Z-Wave and Sense lists keep whole lines and say how many did not fit;
  - Sense puts the "Other tag keys" line first;
  - `scrub()` cuts on a line boundary.
- Sense renew like Home Assistant:
  - only after a 401, and only once, the Deployer renews with the stored `user_id` and refresh token, as Home Assistant
    does at every start, then reads once more;
  - the new tokens stay in memory and are registered for redaction;
  - the output says whether Sense kept the refresh token unchanged;
  - a 403, a refused renew (`SENSE_RENEW_REFUSED`) or a second refusal ends the read;
  - it never authenticates with a password and never logs out.
- `net.request` gains an optional form body (the renew is a form POST in Home Assistant's library).
- No new outcome: still `LOOKUP_OK` / `LOOKUP_FAILED`. AppArmor unchanged.

## 0.3.34 — 2026-10-24 (read-only Sense device-tags and history lookups; owner "This chat builds 0.3.34")

- New optional lookup parts, each named in the approval message and read only after Approve:
  - `history_entities` (≤ 16) + `history_days` (1–7): one `GET /api/history/period` window with
    `minimal_response` and `no_attributes`, posted as `HST1` compact state changes. An entity that does not fit the
    output bound is listed as `SKIPPED`, never cut silently.
  - `sense_device_tags: true`: Home Assistant's own Sense login is read from `.storage/core.config_entries`; only the
    single Sense entry's token, device id and monitor id are kept in memory. One GET to Sense
    `app/monitors/<id>/devices/overview`. Never authenticate, renew, refresh or logout. Output: names, icons and
    allowlisted tags (plus key names of other tags), no ids or tokens.
- AppArmor: read of exactly `/homeassistant/.storage/core.config_entries`; write, lock and link stay denied on all of
  `.storage`, and every other `.storage` path stays unreadable. Owner-approved boundary (§4 of
  `docs/architecture/SENSE_DEVICE_TAGS_LOOKUP_DEPLOYER_PROPOSAL_R1.md`).
- No new outcome: the parts report `LOOKUP_OK` / `LOOKUP_FAILED` like every lookup.

## 0.3.33 — 2026-10-19 (startup hotfix: the moved history admits the Companion outcomes; owner "fix it")

- Live fault: from the 0.3.31 update (2026-10-19 21:25Z) every start was held with `STARTUP_REFUSED` (#454 log reads
  `log-deployer-2026-10-19-crash`, `-crash-b`), also on 0.3.32. Nothing in Home Assistant changed; no request ran.
- Cause: 0.3.30 added the Companion outcomes `COMPANION_KEY_READY`, `COMPANION_SETUP_DONE`, `COMPANION_SETUP_FAILED`
  and `COMPANION_ALREADY_SET_UP` but not to the history validator (`migration/qualify_deployer_history.OUTCOMES`). Its own
  requests wrote two of them into the moved history (#561 `2026-10-19-companion-key`, `-key-2`, `-setup-1`), and the
  moved-history startup re-validates the whole history, so every later start refused it.
- Fix: the four outcomes are admitted. Nothing else in the validator changed; any other unknown outcome still refuses.
- Guard: a test parses every `Result(<outcome>, ...)` in the App and requires each outcome to be in the validator's
  list, so a future request kind cannot hold the Deployer the same way.

## 0.3.32 — 2026-10-19 (Companion set-up: config flow ids are ULIDs; owner pop-up "0.3.32, after 0.3.31")

- Why: the first live set-up (`2026-10-19-companion-setup-1`, #561 6275794350) stopped at its first step with
  `FLOW_ID_SHAPE`, and nothing was created. Core's `ConfigEntriesFlowManager.async_init` (2026.10.1
  `homeassistant/config_entries.py:1610`) makes config flow ids with `ulid_now()`, which is 26 characters. Only the base
  `FlowManager`, which subentry flows use, makes the 32-hex `random_uuid_hex()`. 0.3.30 allowed 32 hex for both.
- The config-flow step path and the set-up check now take exactly a 26-character upper-case ULID. The subentry-flow step
  path keeps exactly 32 hex. Each shape is refused on the other path. The refusal names the type and length it saw.
- The mimic now uses Core's two shapes, and it reproduced the live `FLOW_ID_SHAPE` before the fix.
- Nothing else changed. The 0.3.31 recorder-exclude release comes first (stacked).
## 0.3.31 — 2026-10-19 (recorder exclude packages; owner pop-ups "Teach the Deployer to do it", "Build as 0.3.31")

- Why: the history database is 7.7 GB (#454 hk:db_large). The owner approved to stop recording 4 busy entities
  (about 74,000 rows a day) and chose to have the Deployer apply it instead of a hand edit of configuration.yaml.
- A package may now carry top-level `recorder` in exactly one shape: the whole file is
  `recorder: exclude: entities: [...]` and/or `entity_globs: [...]` in block style, each item one entity id or
  glob, at most 200. Home Assistant merges those lists into the root recorder exclude, so it only stops new rows.
- Every other recorder key stays refused (`purge_keep_days`, `include`, `db_url`, `auto_purge`, `commit_interval`,
  `exclude: domains/event_types` ...), as does any other shape (flow style, empty or repeated sections, uneven
  lists, quoted items, another top-level key in the same file): `DENIED_KEY:recorder`, before any ask.
- The approval text lists what stops being recorded: "REVIEW: <file> stops recording N entities (deletes nothing):
  ...". Undo is the usual Undo or a retire of the file. Both phone taps, the strict config check, the partial
  backup, rollback on failure and the log scan are unchanged.
- Tests: `test_recorder_exclude.py` (shape, flag, 30 refused shapes, mimic prompt and refusal); mutants RX01–RX07, RX09.
- Stacked on 0.3.30 (Companion set-up); nothing of 0.3.30 changes.

## 0.3.30 — 2026-10-19 (House Brain Companion set-up; owner pop-ups "Yes, one tap" and "Pi makes it, nobody sees it")

- Why: the owner asked that the AI do the Companion set-up so they have no steps left. The Home Assistant part was
  the llama.cpp integration (URL, key, model, control off) and a voice assistant, done by hand in the UI.
- `house_brain_companion_key_request.v1`: makes a 48-hex key in `/data/companion_key` (0600) when there is none and
  reports only its SHA-256 (`companion_key_sha256`). No Home Assistant call, no approval (lookup allowance).
  `rotate: true` makes a new key after an approval.
- `house_brain_companion_setup_request.v1` (owner approval, install allowance): Home Assistant's own config flow for
  `llama_cpp` with the Companion URL (carried by the request, accepted only if its SHA-256 equals the pinned
  `COMPANION_URL_SHA256`, because the public store refuses a concrete Cloudflare host) and the Pi key; the Companion model; then the conversation subentry is
  re-saved as exactly `{"recommended": true, "chat_model": "house-brain-companion"}` (no `llm_hass_api`, so no device
  control) and the agent must stop reporting the CONTROL feature within 30 s; then one Assist pipeline "House Brain
  Companion" with that agent (language/voice copied from the preferred pipeline, no wake word, Home Assistant's own
  sentence matching off). Any failure after the entry exists deletes that entry. An existing entry for the URL:
  `COMPANION_ALREADY_SET_UP`, nothing changed.
- Allowlist: five pinned HTTP paths (config flow, its steps, subentry flow, its steps, DELETE of one entry id), each
  with a pinned body (`_body_guard`); four WebSocket commands (`config_entries/subentries/list`,
  `config/entity_registry/list`, `assist_pipeline/pipeline/list`, `assist_pipeline/pipeline/create` with the exact
  Companion field set). Options flows, other integrations, other subentry types, pipeline update/delete stay refused.
- The key is registered as a secret for redaction and never appears in a comment, push, status or audit line (tested).
- Tests: L1 parse/guards/key file; L4 mimic of the real poll loop (set-up, control removed and verified, nothing
  without the owner, failure undoes the entry, wrong key or unreachable Worker creates nothing, second set-up finds it).
  Hand mutants 12/13 (the survivor: the re-save result check, backed by the independent CONTROL-feature check).

## 0.3.29 — 2026-10-18 (read-only Z-Wave configuration lookup; owner pop-up "This chat builds it")

- Why: the evap auto-off design (#912) needs the ZEN16 timer parameters 6–11 and 15–20. Home Assistant exposes
  no configuration entities for it (lookup #140 6198135273 found none), and no record holds the values.
- An owner-approved lookup (`house_brain_lookup_request.v1`) may add `zwave_config_entity` (an entity id). After the
  owner's Approve, and only then, the Deployer resolves that entity's device through the read-only template
  `device_id()` and sends exactly one WebSocket command, `zwave_js/get_config_parameters`, for that device.
  Z-Wave JS answers from the values it already holds: no radio traffic, no write.
- The WebSocket allowlist gains only that command, with exactly `type` and one 32-hex `device_id`. Every Z-Wave
  write or refresh command stays refused (`set_config_parameter`, `set_raw_config_parameter`,
  `refresh_node_values`, ...).
- Output is projected to parameter number (and sub-key), label, value, unit and default; descriptions and all
  other metadata are dropped; at most 200 parameters. The approval message names the entity.
- Unknown entity: reported as "no device found", no Z-Wave read. Without the new field a lookup is exactly 0.3.28.
- Tests: L1 guard/parse/projection, L4 mimic (approved read changes nothing; reject, no answer and a forged user
  read nothing; unknown entity reads nothing); mutants ZC01–ZC07.

## 0.3.28 — 2026-10-17 (AppArmor reads for the history move; owner pop-up "Build 0.3.28")

- M4 attempt 3 on 0.3.27 passed every history check and the owner's Approve, then ended
  `LEGACY_FAILED: LEGACY:RootBindingError` before writing the copy (#561 6168580600).
- Cause: the folder binding (used by Prepare, Select, the moved-history startup and the interrupted-install
  recovery) walks each path from "/" and reads each held folder's mount id from `/proc/<pid>/fdinfo/<n>`. The
  AppArmor profile allowed neither. Two read-only rules are added: `/ r,` (the root directory itself, not its
  contents) and `/proc/[0-9]*/fdinfo/[0-9]* r,`. Nothing is writable that was not before.
- A failed binding now reports its fixed code and the OS error, e.g. `LEGACY:RootBindingError:ROOT_UNAVAILABLE:EACCES`,
  never a path.
- New confined L5 test runs the real binding inside the enforced AppArmor container; L4 test for the report;
  mutants RG01–RG02.

## 0.3.27 — 2026-10-14 (history migration accepts every shape published versions wrote; owner pop-up "Build 0.3.27, all 7")

- The M4 retry on 0.3.26 refused with `LEGACY_HISTORY:APPROVAL_SCHEMA` (#561 6161027304), before asking and with
  nothing written. A sweep of every Deployer version from 0.1.0 to 0.3.26 found seven record shapes that real
  versions wrote and the migration validator (`hbd/migration/qualify_deployer_history.py`) rejected:
  1. approval decisions without `channel` (0.1.0);
  2. a recovered Undo stored with the rebuilt manifest's sha256 (0.3.3+);
  3. digest `unknown` after restart recovery (all versions);
  4. `restart_timed_out` on an `#undo` key (0.3.11+);
  5. a refused re-ask of a re-ask, recorded with its link (0.3.8+);
  6. a recovery during dry run carrying `restart_timed_out` on its `#dry` key;
  7. `undone_at` earlier than `at` after the Pi's clock stepped back.
  All seven are now accepted, exactly and nothing wider (a present `channel` must be a string; digests are still
  sha256, `undo`, `undo:<time>` or `unknown`; the flag is still exactly `true` with `ROLLED_BACK`). These records are
  history only and never approve anything; the live re-ask check still refuses running a re-ask of a re-ask.
- Tests: an end-to-end Prepare of an old history holding all seven shapes (it refuses on 0.3.26); the validator's
  unit tests changed on purpose for these shapes; mutants QS01–QS07 killed.

## 0.3.26 — 2026-10-14 (history migration: overlap rule; owner pop-up 2026-10-14 "Keep newer, save old")

- Pi step M4 (Prepare) refused on the real histories with `LEGACY_HISTORY:LEDGER_CONFLICT` (#561 6159321794): the
  same request ids are in both Deployers' histories with different entries (each Deployer stamps its own time).
  It refused before asking and wrote nothing.
- Now, for a result or install that is in both histories with a different entry, the store Deployer's entry is kept
  and the old Deployer's entry is saved unchanged in `hbd-generations-v1/LEGACY-OVERLAP-<run>.json` (0600, next to
  the PREPARED record; written at Prepare and again at Select). Equal entries are not overlaps; with no overlap the
  merge and every fingerprint are exactly as in 0.3.25. The id stays handled either way, so nothing can run again.
- The Prepare and Select asks say how many results and installs overlapped; the results report `overlap` counts and
  the side file's `overlap_sha256`. A different overlap between the ask and the lock refuses (`LEGACY_DRIFT`).
- A freeze that differs between the two histories still refuses (`FREEZE_CONFLICT`).
- Tests: 3 new L4 tests (23 in `test_l4_legacy_migrate.py`); mutants LM31–LM37 killed.

## 0.3.25 — 2026-10-13 (migration polish; owner pop-ups 2026-10-13; renumbered above the 0.3.24 package tidy)

- Installs that came from the old Deployer are kept and shown, but get no Undo button after the switch (owner:
  "Not offered by default"); Undo on such a record is also refused if asked some other way. If the list of old
  installs cannot be read, every Undo button is hidden, never extra ones shown.
- The status (`history` attribute) and the page show which history is in use: previous, prepared (Select within 7
  days), selected (takes over at the next restart), moved, or moved and set aside.
- New `house_brain_legacy_reset_request.v1`: after a Select that did not finish, one owner Approve renames the
  half-made working copy aside (kept, never deleted) so Select can be sent again. Refused while a selection exists.
- Owner-only "Go back to the previous history" button on the page while a selection exists (single-use code, owner
  account only). It sets the selection aside like Unselect / `return_to_previous_history`; the change applies at the
  next restart.
## 0.3.24 — package tidy: rename the one space-named backup (owner pop-up 2026-10-13)

- New fixed request `house_brain_package_tidy_request.v1` with one operation, `rename_space_named_backup`. It renames
  `/config/packages/house_energy_brain_v1_1.yaml copy.bak` to `house_energy_brain_v1_1.yaml.copy.bak`. Both names are
  literals in `hbd/package_tidy.py`; a request names neither (no path, no YAML, no files). An optional
  `expect_current_sha256` pins the old file's bytes.
- Same safety path as every install: one Approve tap, partial backup, configuration checks before and after, the
  existing link → verify → unlink rename steps, automatic rollback on any failure. The bytes are kept under the new
  name, never edited or deleted.
- No restart: Home Assistant does not load `.bak` files, so the job ends after the configuration check (no second
  tap). The result must show the old name gone and the new name holding the old bytes, or it rolls back
  (`TIDY_RESULT_NOT_VERIFIED`). It is not offered to the page's Undo; the bytes stay in the new name.
- The moved-history file layer (0.3.23) admits exactly that one space-named name, so the tidy works in both modes.
- Tests: `test_package_tidy.py` (17), mutants PT01–PT07 killed.

## 0.3.23 — expanded candidate preparation (NOT INSTALL READY; was 0.3.13, 0.3.16, 0.3.17, 0.3.19, 0.3.20, 0.3.21; renumbered above main's 0.3.22)

- Composes published 0.3.19 (one-tap writer lock enrollment), 0.3.20 (temporary folder-create rule removed; approval
  ask/answer log lines), 0.3.21 (writer lock probe; read-only legacy stage folder) and 0.3.22 (10-minute probe hold).
  The writer lock exists on the Pi (#561 comment 6125839870), and the E6 two-way busy test passed on 2026-10-13
  (#561 6138174545; #454 6138024149).
- Moving the old Deployer's history (#985 plan steps M4/M5; owner pop-ups 2026-10-13 "Build both",
  "Yes, /data only", "Re-merge at Select", "7 days", "No tap after Select"):
  - `house_brain_legacy_prepare_request.v1` reads Maintenance's stage read-only with a pinned copy of
    Maintenance's own reader, merges it with the live history and, after Approve and under the shared lock, writes a
    sealed copy and export inside `/data` only. Nothing is selected.
  - `house_brain_legacy_select_request.v1` (within 7 days) merges again with the latest live history and, after
    Approve, prepares the working copy and publishes `MIGRATED_STARTUP.json`. Other requests wait until the restart.
  - `house_brain_legacy_unselect_request.v1` sets the selection aside (kept) before a restart; the new option
    `return_to_previous_history` does the same at startup.
  - Normal startup on the moved history with no tap: the Select-approved selection is the authority, re-checked at
    every start with its folders and the lock.
  - Fixes found on the way: the selection reader refused the installed `/data` (0755, accepted 2026-10-12); the
    history checker refused outcomes published since 0.3.19 (`WRITER_*`).
- A busy writer lock probe now names the lock it found busy (`dev`/`ino` from a plain `stat`; the lock is never opened
  or created for this). E6 showed the Deployer's busy result could not name its inode (#561 6138174545).

- Explicit directory bindings now carry through selected Journal reads/writes, package staging,
  forward Service, recovery and initial migration publication. Each effect requires the current
  writer lease and fresh phase authority; package directory permissions are preserved.
- Losing the writer lease leaves recovery intent untouched, including audit and freeze files.
  History pruning preserves the newest Undo tombstones and pending/frozen provenance.
- The installed capture/provider/issuer, selected-backup custody, actual shared-writer enrollment
  and Maintenance's separate staging authority remain unfinished. Local mimic results do not
  qualify native installation or genuine migration/Undo/restore.
- The installed-instance reader accepts this candidate's own version (it still allowed only the
  retired 0.3.13 draft label, so a renumbered candidate could not observe itself) plus published
  0.3.14/0.3.15/0.3.16/0.3.18/0.3.19/0.3.20. 0.3.13 and 0.3.17 were never published and are refused. Compatibility only, never qualification.
- Owner-tap recovery session (owner pop-up 2026-10-12, design R1 option A; not wired into startup yet):
  one authenticated phone Approve opens a recovery-only session for one exact interrupted install, at most
  2 hours. Every step re-checks the session; a changed binding, lost lock, App restart or expiry holds. The
  old 30-second grant could not cover a real Core restart wait or the restart re-ask. Never authorizes
  forward work, initial import or Maintenance staging.
- Installed `/data` is 0755 (native 0.3.16 self-report, #454 6117189087); the migration root rule required
  0700 and would have refused the real install. Owner pop-up 2026-10-12 "Accept 0755 as observed": the data
  root may be 0700 or 0755 exactly as observed, never chmod-ed, pinned for the run; every migration folder
  inside it stays 0700 and is checked on every open. All other private roots stay 0700.
- Layout R1, Deployer half (owner pop-up 2026-10-12 "Approve R1 for #985"): `/share` mapped read-write, and
  AppArmor allows only the shared writer directory and its lock file. Creating them stays a separate
  enrollment action. The Maintenance half belongs to its own lane.
- Startup adapter for the owner-tap session (owner "Build on #985 now"): `owner_recovery_authorize` plugs the
  issuer into `startup_hold`'s recovery provider, and `installed_root_specs` takes every root mode exactly as
  observed. Not yet constructed by `main`: that needs the enrolled writer lock and the pending request's
  manifest source.
- Selected-backup custody: one Supervisor partial backup holding only the stopped legacy App, pinned by its
  Supervisor metadata and re-verified before use. It never deletes, restores or downloads; the archive bytes
  are not hashed, because this App cannot read them.
- Startup wiring (owner "all of the above", 2026-10-12): `build_service` builds the owner-tap provider only when no
  explicit provider is given. With no selection marker nothing new runs. With a v2 marker, the installed roots
  are opened from observed modes and the enrolled lock is taken without creating it. A missing piece keeps today's
  `STARTUP_PROVIDER_UNAVAILABLE` hold, and nothing is asked. Migrated recovery has no manifest source, so it takes
  the existing conservative path (old files restored).
- Writer enrollment (plan R1, step E1):
  - `WriterLease(create=False)` refuses a missing lock (`WRITER_NOT_ENROLLED`); the installed forward path uses it.
  - `enroll_writer()` creates only an absent 0700 directory and an absent empty 0600 lock.
  - It refuses foreign, partial or mismatched shapes before creating anything, and never repairs them.

- D6 safety items (Claude, hand-off 6110157412; owner decisions 2026-10-11), each for joint review:
  - a migrated-runtime refusal holds this App run in memory (no write through the shared journal; page shows "Held");
  - a lost write lease never rolls files back: the install stays as it is, the transaction is kept, FAILED_MANUAL
    with the exact remedy (owner: "Freeze, don't touch files");
  - an unusable migration start file is reported once (HELD status, never over an open install's marker, plus one
    push) and the App stays stopped: no service, no migration;
  - install history is capped at 500 records; only Undo-resolved records are pruned, otherwise recording fails closed.
- Composed on top of published 0.3.18 (0.3.14 approval link, 0.3.15 restart recovery, 0.3.16 read-only
  startup self-report and 0.3.18 AppArmor read rules kept).

- Three-way composition retains published0.3.11 restart-timeout re-ask behavior and draft985 approval routing, defaults, complete install history, bounded audit cache, honest qualification display and inactive writer/migration pathways.
- Source preparation only; production provider/issuer/startup integration and native/live acceptance remain unfinished. Historical0.3.10 carrier/test seals do not qualify these changed bytes. No0.3.13 carrier or store publication. Current-main composition preserves the accepted0.3.12 request-backlog hotfix before the poll cap.

- Private startup selection and recovery-only startup hold are source-tested; authentic installed publisher/provider and forward startup remain unfinished.
## 0.3.22 — 2026-10-13

The lock test's `hold` now lasts 10 minutes instead of 60 seconds (owner pop-up 2026-10-13 "Longer hold"). In three live
tries the Maintenance App's prompt arrived minutes after the Deployer's, so its `try` never fell inside a 60-second hold.
Holding only makes the other App wait; nothing is created or changed. Everything else in 0.3.21 is unchanged; draft
PR #985 moves to 0.3.23.

## 0.3.21 — 2026-10-13

A one-tap test of the shared writer lock, and read-only access to the legacy history stage (owner pop-up 2026-10-13
"Small 0.3.21 first"; #985 enrollment plan R1 step E6 and Pi test plan M4 groundwork). Everything in 0.3.20 is
unchanged; draft PR #985 moves to 0.3.22.

- **Lock test:** an AI can file `house_brain_writer_probe_request.v1` with `operation` `try` or `hold`. After your Approve
  the Deployer either takes the shared lock once and lets it go (`ACQUIRED`, or `WRITER_BUSY` when the Maintenance App
  holds it), or holds it for a fixed 60 seconds so the Maintenance App's own test must report busy. It never creates
  the lock, writes nothing and reports only the lock's device/inode. Together with the Maintenance App's `WRITER_PROBE`
  job (0.9.4) this proves the two Apps can never write at the same time.
- **Legacy stage:** AppArmor adds read-only `/share/house_brain_legacy_stage_v1/` and its contents, the folder the
  Maintenance App (0.9.5) fills with the old Deployer's history. Nothing in this release reads it yet.
- **Unchanged:** every install, lookup, re-ask, HTTP and enrollment path, and the approval log lines.

## 0.3.20 — 2026-10-12

Removes the temporary folder-create permission and logs each approval ask (owner pop-up 2026-10-12 "E5 + ask/answer
log"; #985 enrollment plan R1 step E5). Contains everything in 0.3.19 unchanged otherwise. Draft PR #985 moves to
0.3.21.

- **Why:** the shared writer lock now exists on the Pi (#561 comment 6125839870), so the folder-create rule is no
  longer needed. On 2026-10-12, nobody could tell from the log when the enrollment prompt went out.
- **Change:**
  - `apparmor.txt` drops `/share/house_brain_writer_v1/ w,`. The folder and lock rules stay as they were.
  - The log gets two lines for every approval: `approval asked: <request> stage=<stage> expires in <N> min`, then
    `approval answered: <request> stage=<stage> outcome=<APPROVE|REJECT|TIMEOUT|UNAVAILABLE|STOPPED> channel=<push|page|->`.
    They hold the request id and stage only, never the message text.
- **Unchanged:** every install, lookup, re-ask, HTTP and enrollment path. A repeat enrollment request still reports
  the existing folder and lock without changing them.

## 0.3.19 — 2026-10-12

One-tap creation of the shared writer lock (owner pop-up 2026-10-12 "Build it now"; #985 enrollment plan R1 step
E3). Contains everything in 0.3.18 unchanged. Draft PR #985 moves to 0.3.20.

- **Why:** the Deployer and the Maintenance App must never write at the same time. They will share one lock file
  in `/share/house_brain_writer_v1/`. Neither App could create that folder until now.
- **Change:**
  - `/share` is mapped. AppArmor allows only that one folder and its lock file, plus a **temporary** rule that lets
    the folder be created. The next release removes that rule.
  - A new request, `house_brain_writer_enroll_request.v1`, can be filed by an AI. It names no path. After your
    Approve, the Deployer creates only the empty private folder (0700) and the empty lock file (0600). Anything
    already there in another shape is left as it is and reported.
  - The startup self-report then shows both paths.
- **Unchanged:** every install, lookup, re-ask and HTTP path. Nothing else in `/share` is readable or writable.

## 0.3.18 — 2026-10-12

Two read-only AppArmor rules so the startup self-report can see its own mounts and AppArmor label (owner pop-up
2026-10-12 "Small release now"). Contains everything in 0.3.16 unchanged; draft PR #985 moves to 0.3.19.

- **Why:** on the Pi, 0.3.16 reported `apparmor=EACCES` and `mountinfo=EACCES` (#454 comment 6117189087). The
  existing `/proc/self/** r` rule does not match, because AppArmor checks the resolved `/proc/<pid>/` path.
- **Change:** `apparmor.txt` adds read access to `/proc/[0-9]*/mountinfo` and `/proc/[0-9]*/attr/{current,
  apparmor/current}`. The App's code is unchanged.
- **Unchanged:** no write, mapping, port, option or other permission. The profile compiles with
  `apparmor_parser`.

## 0.3.16 — 2026-10-12

A read-only startup self-report (owner pop-up 2026-10-12 "Self-report = 0.3.16"). Contains everything in 0.3.15
unchanged; draft PR #985 moves to 0.3.17.

- **Why:** the shared-writer layout proposal for the expanded Deployer needs facts only the running App can see:
  effective user/group, umask and capabilities, AppArmor label, Python/arch, and mode/owner/inode/mount facts for
  `/data`, `/homeassistant/packages`, `/share` and `/share/house_brain_writer_v1`.
- **Change:** after the "started" line, about ten `HBD-NATIVE` lines are logged once (each under 300 characters,
  readable through the Maintenance `APP_LOG_WINDOW` job).
- **Unchanged:** no write, chmod, directory creation, lock, network call, option or permission. A refused or failing
  probe logs its reason (for example `st=EACCES`), and the report can never stop the App from starting.

## 0.3.15 — 2026-10-11

Recovery never records an install as done when Home Assistant was not restarted (owner pop-up 2026-10-11 "Ask
restart again"). Found by a test that failed about 5 in 10 runs on `main`; it was a real bug, not a flaky test.
Contains everything in 0.3.14 unchanged.

- **Why:** after your restart Approve, the Deployer writes "restarting" to its journal and then asks Home Assistant
  to restart. If the App was stopped or killed between those two steps, the next start ran the health checks on the
  still-running, un-restarted Home Assistant and recorded **SUCCEEDED**. The new files stayed on disk without being
  loaded or checked, until some later restart.
- **Change:** recovery first checks the Deployer's restart marker. If Home Assistant did not restart, you get the
  restart approval again ("The Deployer stopped before it could restart Home Assistant"). Approve runs the usual
  pre-restart checks, restart and health checks. Reject or no answer puts the old files back (`ROLLED_BACK`; a
  no-answer can be asked again by a chat, as in 0.3.11). If the request changed meanwhile, the old files go back
  without asking. If Home Assistant did restart, nothing is asked and the health checks run as before.
- **Unchanged:** it never restarts without a fresh tap; every other path. The checks between Approve and restart are
  now one shared step for the normal path and recovery (same checks, same order).

## 0.3.14 — 2026-10-11

The approval link opens the running Deployer, not the old local copy. Ported from draft PR #985 (ChatGPT
Deployer chat, credited) under the owner's 2026-10-11 split ("take whatever makes it faster"); #985 keeps 0.3.13
and renumbers when it composes main. Contains everything in 0.3.12 unchanged.

- **Why:** every approval push said "Tap to open the approval page" with a fixed link to
  `local_house_brain_deployer`. Since the store install (`fa119045_house_brain_deployer`), that link opened the
  stopped legacy copy's panel, not the Deployer that is asking.
- **Change:** the link is built from this App's own container name (`<local|8-hex>-house-brain-deployer` →
  `homeassistant://navigate/<slug>?server=default`). Any other name gives no link, and the push then says
  "Use notification actions or Open Web UI." The native Approve/Reject buttons work as before.
- **Unchanged:** a tap only opens the page and never approves; approval, nonces, unlock and every other behaviour.

## 0.3.12 — 2026-10-10

Request backlog fix (owner pop-up 2026-10-10 "Small hotfix now"; draft PR #985 moves to 0.3.13). Contains
everything in 0.3.11 unchanged.

- **Why:** each check read only the first 10 request folders in `deploy/requests/` (sorted by name), counting
  folders that were already handled. Once 10 old folders were there, every newer request was never read: not
  asked, not held, not reported, and the page said "All clear". Live example 2026-10-10:
  `2026-10-10-ac-insight-1-1-r1` (11th folder) and `2026-10-10-evap-v23-5-r5-tiebreak-next-hour-r1` (13th).
- **Change:** requests not yet handled are read first, then handled ones (still read for the changed-manifest
  check), then the limit of 10 applies. Same fix as the Maintenance App (finding R2).
- **Unchanged:** one change per check, handled ids are never run again, a changed manifest under a used id is
  refused, the daily install limit, every approval.

## 0.3.11 — 2026-10-10

Re-ask after a restart approval timed out (owner pop-ups 2026-10-10 "Build 0.3.10" and "0.3.11 on main"; 0.3.10 is
draft PR #985). Contains everything in 0.3.9 unchanged.

- **Why:** a request whose files were installed but whose **restart** approval expired unanswered ends `ROLLED_BACK`
  (the old files are put back). 0.3.8 only re-asked `TIMED_OUT`, so this case needed a whole new request.
  Live example: `2026-10-10-evap-v23-5-r4-morning-report-r1` (17:05Z).
- **Change:** when the restart approval gets no answer (no tap, or a tap from anyone but the owner) and the files
  are back without a restart, the ledger entry is marked `restart_timed_out`. A re-ask
  (`house_brain_reask_request.v1`) accepts `TIMED_OUT` or that marked `ROLLED_BACK`. It runs the original again
  from the start: a fresh deploy approval, a new backup, then a fresh restart approval.
- **Still final:** a Reject of the deploy or of the restart, a failed config check, an install rolled back after
  Home Assistant restarted anyway (`ROLLED_BACK_RESTARTED`), a failed health check, `FAILED_MANUAL`. All limits are
  unchanged: at most 2 re-asks, no re-ask of a re-ask, counted against the daily install limit, never automatic.

## 0.3.9 — 2026-10-08 candidate (#981; NOT INSTALLED)

- Shared ChatGPT/Claude `house_brain_http_cleanup_request.v1`: approved hash-only inspection and fixed, locally generated removal of the obsolete literal Tailscale HTTP YAML block.
- Confirm stable Network proxy equivalence, original/candidate/UI hashes and migration warning before changes; separate deploy/restart approvals. No generic root YAML, HTTP configure/promote or repair-ignore authority.
- Preserve non-HTTP bytes and file mode; independent exclusive copy backup, conflict-safe atomic replacement and journal rollback. External edits are retained and freeze the Deployer for review.
- Use the running Core's config check for this repair, avoiding a second Core on the Pi. Detailed root check errors stay in Home Assistant. Require unchanged UI fingerprint, exact candidate and repair disappearance after restart.
- Target ARM64 image/AppArmor qualification and installation are pending. Existing package operations, credentials, provider list and re-ask behavior are retained. Deterministic candidate carrier `hbd-0.3.9.tar`; store release remains a separate gate.

## 0.3.8 — 2026-10-08

Re-ask by reference (owner pop-ups 2026-10-08 "A: Deployer re-ask (0.3.8)" and "C: Allow Grok and Gemini").
Contains everything in 0.3.7 unchanged.

- **Ask again after no answer:** a request whose deploy approval expired unanswered (`TIMED_OUT`) can be asked again
  by a new request `house_brain_reask_request.v1` that names it (`reask_of`). The Deployer re-reads the original
  manifest, requires the exact same bytes (SHA-256 recorded the first time) and runs it through the normal checks
  and a fresh approval marked **ASKED AGAIN**. A re-ask never approves anything.
- **Limits:** only `TIMED_OUT` (Reject is final), at most 2 re-asks per request, no re-ask of a re-ask or of a
  read-only lookup, counted by the daily install limit, never automatic. Each refusal names its reason
  (`REASK_UNKNOWN`, `REASK_NOT_TIMED_OUT`, `REASK_LIMIT`, `REASK_OF_REASK`, `REASK_ORIGINAL_CHANGED`, `REASK_LOOKUP`).
- **Requesters:** `grok`, `gemini` and `codex` may file requests, lookups and re-asks (with `claude`, `chatgpt`,
  `owner`).
- The result names the original (`Re-ask of`) and the original's ledger entry lists its re-asks.
- Fallback carrier `hbd-0.3.8.tar` (the store stays the normal way to update).

## 0.3.7 — 2026-10-07

Credential Autopilot R2 (owner pop-ups 2026-10-07). Contains everything in 0.3.6 and 0.3.5 unchanged.

- **Now from the House Brain store**: install and update it like any other App, without Studio Code Server or
  Terminal. The Maintenance App switches the old local Deployer over with one Approve. The carrier
  `hbd-0.3.7.tar` stays as a fallback.
- **Never two Deployers at once:** while another Deployer is active (it wrote the status in the last 15 minutes
  and did not say STOPPED), this one waits in standby and changes nothing. The status now names its instance,
  and a clean stop says STOPPED.
- **Connect to GitHub in 3 taps** (hand-off port 8096, open only during a Connect) and **old token retires itself**
  after 24 hours of GitHub App sign-ins, as in Maintenance 0.6.6.

## 0.3.6 — 2026-10-06

Credential Autopilot (owner decisions 2026-10-06, pop-ups: two GitHub Apps; Connect button with key-file upload
fallback; one update that carries 0.3.5 too). Contains everything in 0.3.5 unchanged (installing 0.3.6 installs 0.3.5's
fixes and the base refresh as well).

- **GitHub sign-in without a hand-made token.** The Deployer page has a new **GitHub connection** page (link at the
  bottom). **Connect to GitHub** creates a private GitHub App "House Brain Deployer Bot" with fixed permissions
  (Contents: Read, Issues: Read and write, Metadata: Read; no webhook, no events) and GitHub hands its key straight to
  this App. The key is kept only in `/data/github_app/key.pem` (0600), never in the options, so other Apps cannot read
  it through the options API (finding F2). The App signs a 9-minute JWT with it and gets one-hour passes limited to
  this repository and those permissions; about 24 a day, at most 30 (then it stops until midnight UTC). After a failed
  sign-in it waits 5 minutes before asking GitHub again (the real reason stays visible). The key never expires.
- **Fallback:** upload the `.pem` file GitHub downloads (Generate a private key) on the same page. **Disconnect**
  deletes the key from this App.
- **New option `github_auth`** (`auto`, default): the GitHub App when connected, else the old `github_token`. If the
  GitHub App cannot sign in, the old token stands in and the reason is shown. `github_app` = never the token;
  `pat` = the old behaviour exactly. `github_token` is now optional.
- **Clock guard:** the Pi has no clock battery; nothing is signed before the clock is past 2026-10-01 (waits for
  network time).
- **New reason codes** `GITHUB_APP_*` with plain-English fixes on the page and in the push; the 401 fix now
  recommends the GitHub App first.
- **Status entity** `sensor.house_brain_deployer_status` carries `github_auth` (mode, which credential is used,
  the old token's expiry DATE from GitHub's header, GitHub App connected/installed, last reason code; never a value).
  The Maintenance App's daily credential check reads it.
- New hash-pinned dependency `cryptography` 50.0.2 (+ `cffi` 2.1.1, `pycparser` 3.0), musllinux aarch64 wheels, for
  RS256 signing (GitHub's own documented example uses it).
- Tests: 53 GitHub App cases (+1 reason-text case) against an independent GitHub mimic (JWT verified with the public key and with openssl,
  cache, budget, clock, uninstall, revoked key, new ~520-character `ghs_` token format, redaction, Connect round trip,
  owner binding, upload, page CSP, failure back-off); 25 new mutants (all killed); L5 aarch64 container suite 7/7.

## 0.3.5 — 2026-10-06

Owner-approved 2026-10-06 (P1–P6 from `DEPLOYER_RECOVERED_AFTER_CRASH_ANALYSIS_2026-10-05.md`, plus the base
refresh). The design rule is unchanged: recovery only rolls back or finishes the health check.

- **P1 — says why an install was interrupted.** Every start records `APP_STARTED` (version, host kernel
  `boot_id`, run id). A stop signal records `STOP_REQUESTED` with the phase. A new transaction remembers the
  run and boot that opened it. A recovery result adds "interruption: ... during <PHASE>", naming one of:
  - the App was stopped (App update, options save or restart);
  - the App ended without a stop signal (killed or crashed);
  - the host rebooted;
  - an internal error <Type>;
  - unknown, for a journal written by an older version.
- **P2 — internal errors are recorded and one is closed.** An exception that ends a poll while an install is
  open is recorded as `TXN_EXCEPTION` (type, phase). `http.client.HTTPException` (`IncompleteRead`,
  `LineTooLong`, `BadStatusLine`, ...) is now a network error, so waiting for Home Assistant to come back
  after a restart no longer ends the poll.
- **P3 — a stop is clean.** The approval wait, the precondition wait and the health check (waiting for
  RUNNING and the settle loop) notice a stop request. They leave the journal exactly as it is (nothing is
  undone or approved), and the App exits within seconds instead of being killed after 30 s.
- **P4 — warning while an install is open.** The status entity (state DEPLOYING) carries a `warning`
  attribute, and the approval page shows "Install in progress": updating, restarting or reconfiguring the
  Deployer now rolls the install back.
- **P5 — recovery facts in the #561 result:** `recovery` = phase, cause, journal age in seconds, whether Home
  Assistant had restarted (marker gone), when the stop was requested, and when this App run started.
- **P6:** L1/L3/L4 tests for each case and 23 new mutants (all killed).
- **Base refresh (D8/H4, due 2026-10-31):** `base-python:3.14-alpine3.24-2026.08.0` (digest-pinned, the same
  base as the other House Brain Apps), was `2026.06.1`.

## 0.3.4 — 2026-10-01

Owner-approved (options A + C, upper limit 12 h): a deploy request can wait hours for the owner's tap.

- **Longer hold for the deploy approval.**
  - `approval_timeout_minutes` now allows 2–720 (was 2–60). The default is 360 (6 h, was 15).
  - Read-only lookups use the same option.
  - An option you have already saved is kept. To get 6 h, set 360 in the App's Configuration.
  - `restart_approval_timeout_minutes` is **unchanged** (default 10, max 30). The new files are on disk while it waits, so that window stays short.
- **A lost connection no longer ends the wait.** This covers a Core restart, an update or a network blip after the push was sent.
  - The approval page keeps deciding.
  - Every 30 s the Deployer tries to re-subscribe, which brings the push buttons back.
  - The loss is recorded in the audit `detail`. Without the page, a lost connection still fails closed.
- **The page countdown reads in hours**, for example "Expires in 5 h 59 min".
- **Unchanged:**
  - single-use code and owner-only checks;
  - no answer = Reject;
  - after approval, the re-checks that the files are unchanged, preconditions hold and the strict config check passes;
  - one request at a time (others wait until this one is decided or expires).

## 0.3.3 — 2026-09-29

Owner-approved.

- **Undo a recent install from the Deployer page.** Every successful install is recorded (files, hashes before and after, backup names, safety checks).
  - The page lists up to 5 recent installs with an **Undo this install** button.
  - An install is offered only if it is the newest install of each of its files, and every file is still exactly as it left it.
  - The owner's tap is the deploy approval: Supervisor ingress peer, owner login, single-use code, offered id only. The restart still asks.
  - The reverse install uses the hash-verified `.bak` copies on disk and runs the normal engine: partial backup, journaled no-clobber steps, strict config check, health, automatic restore. Crash recovery rebuilds the undo from its record.
  - The undone version is kept as `<file>.undone_<tag>.bak`. A created file is renamed, never deleted.
  - Undo never counts against the daily limit, and nothing an AI files can start one.
- **Optional `summary`** in deploy requests (≤ 160 characters, sanitized). Shown in the approval as `AI summary: "…"`.

## 0.3.2 — 2026-09-29

Owner-approved (options 1 and 3) after a correction day ran out of approvals.

- **The daily limit counts installs, not prompts.**
  - The restart approval of an install already approved does not count; a rollback-restart approval does not either.
  - Read-only lookups have their own, separate allowance of the same size. Flood protection stays.
  - `max_approval_requests_per_day` keeps its name and range (1–12).
- **"Allow more today".** When a request is held by the daily limit, the Deployer page shows a button that lifts the limit until local midnight.
  - Same protections as an approval: Supervisor ingress peer only, the owner's login only, and a single-use code.
  - The lift is recorded in the audit log (`LIMIT_LIFTED`) and survives App restarts.
  - Every change still needs the owner's deploy and restart approvals.
- **Wording:**
  - An expired approval now says what actually happened: deploy → nothing changed; restart → files put back; lookup → nothing read or changed.
  - The limit message no longer suggests raising a limit that is already at 12.
  - The status entity reports `installs_asked_last_24h`, `lookups_asked_last_24h` and `limit_lifted_until`.

## 0.3.1 — 2026-09-29

Owner request after a request sat silently behind the daily approval limit: always say why.

- Every hold or failure now has a plain-English reason and a "what to do". This covers:
  - daily approval limit, including when it frees up;
  - safety freeze, and how to clear it;
  - recovery of an interrupted install;
  - a changed request id;
  - an unreadable manifest;
  - practice mode;
  - GitHub problems: token rejected/expired, missing access, branch or repository not found, GitHub or
    API rate limit, DNS/internet/TLS/timeout, GitHub outage;
  - Home Assistant problems: owner login not found, notify service missing, access denied, Core
    unreachable;
  - approval pushes that could not be delivered;
  - approvals that expired.
- Where the reasons appear:
  - the Deployer page (**"Why nothing is happening"**, last check time, last result, or "All clear");
  - `sensor.house_brain_deployer_status` (`OK`/`HELD`/`ERROR` with `reasons`, `last_check`,
    `next_check`, approvals used / limit, `last_result`);
  - the log, once per change, plus a `settings:` summary at start-up.
- A held request is announced once by push and once on its tracking issue.
- An error lasting ~15 minutes is pushed once per episode.
- Result reports lead with the explanation (e.g. "the approval request could not be sent to the phone:
  notify.… failed").
- No decision, gate, endpoint or permission changed. The status entity is still never written while
  an install is pending.

## 0.3.0 — 2026-09-28

- Owner-approved **read-only lookups** (`house_brain_lookup_request.v1`): an AI files a Home Assistant
  template; the owner sees the exact template and approves; the Deployer renders it through Core's
  read-only `POST /api/template` (the only new allowlisted endpoint) and posts the scrubbed output
  (secret-shaped strings redacted, 20 000-character cap) to the tracking issue. Works in dry-run mode
  too. No writes, backups, restarts or service calls. Shares the daily approval cap.

## 0.2.1 — 2026-09-28

- Tapping the push now uses the Companion deep link `homeassistant://navigate/local_house_brain_deployer?server=default`
  (0.2.0's relative path opened Safari at the internal URL on iOS).
- Result facts: Supervisor version read from the `/info` `supervisor` key (was null); successful
  deployments also report `post_sha256` of every touched file.

## 0.2.0 — 2026-09-28

- Tap-to-open approval page (owner request after two accidental taps in the 0.1.0 practice run):
  tapping the push opens the Deployer's page inside the Home Assistant app with large Approve /
  Reject buttons. Opening the page never approves. Served only through Home Assistant ingress
  (Supervisor proxy 172.30.32.2, admin-only panel); the decision must come from the owner's
  Supervisor-supplied user id with the live single-use code. Press-and-hold buttons still work.

## 0.1.0 — 2026-09-28

- First candidate. Pull-based requests from `deploy/requests`; allowlisted `/config/packages/<slug>.yaml`
  targets; blob or SHA-enforced recipe sources; partial backup; strict Supervisor + Core config check;
  separate phone-unlock approvals for deploy and restart; journaled no-clobber file steps with
  automatic rollback; health check (versions, unchanged entities, log scan); ledger, audit log,
  status sensor and GitHub issue comments; dry-run default; persisted freeze on FAILED_MANUAL;
  restart-marker detection of Core restarts during a transaction (owner asked to finish rollback);
  starts on boot so crash recovery runs after a power loss.
