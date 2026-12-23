# Changelog

Plain-words notes for each version of this App, newest first. Home Assistant shows them on the Update screen.

## 0.1.1 — 2026-12-23

**What changed:** Four small safety additions from the full review of 0.1.0. The App now keeps a harmless "canary" file next to its keys, so a backup can be checked to prove the keys really stay out of it. Tang now serves at most 16 connections at once and closes a connection that sits idle for 15 seconds. The start log shows how many days old the oldest key is, and the instructions now include how to rotate the keys and re-bind the MacBook (an owner step; nothing rotates by itself). The instructions also say plainly that port 7500 answers on every network the Pi is on.
**Why it helps:** Before the MacBook is bound to Tang, one real backup can be listed to prove the keys are not in it. A misbehaving device on the network can no longer fill the Pi with Tang processes. Old keys and stale package pins become visible before they cause trouble.
**Anything to watch:** The start log should say the backup canary was written and give the key age. The keys themselves are not touched. Testing: the release check is an emulated ARM64 build and Clevis round trip; not tested natively on the Pi before release. It still has no control of anything in the house, and port 7500 must never be forwarded on the router.

## 0.1.0 — 2026-11-08

**What changed:** First version. Runs Tang, a small key server, so the MacBook can unlock its encrypted disk by itself at start-up while it is on the home network (Clevis "network-bound" unlock). It uses Debian's own Tang and socat programs on port 7500; our code only prepares the key folder, starts the server and reports health on an internal-only page.
**Why it helps:** The MacBook can restart unattended at home without someone typing the disk password, while a disk taken out of the house still needs the password.
**Anything to watch:** Keys are made once on first start and are left out of Home Assistant backups on purpose; the MacBook's own disk password always stays as the fallback. Never forward port 7500 on the router. It has no control of anything in the house. The full test on the Raspberry Pi (ARM64) chip was not run before release; it was tested on a regular PC chip.

Earlier versions: see project records.
