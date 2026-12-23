"""Backup canary and key age (App 0.1.1, MB-FABRIC-151 A1 and A4).

The keys must stay out of Home Assistant backups (config.yaml `backup_exclude`). That promise rests on the
Supervisor's own matching, which no test here can run. So the App writes one harmless file, BACKUP_CANARY,
next to the keys. It holds no key and nothing secret. If a backup ever contains it, the same backup almost
certainly contains the keys too: `tools/tang_backup_canary_check.py` lists a backup and says so.

The canary is written once, as the Tang user, after the privilege drop: created only if absent, never through
a symlink, never opened for reading, never rewritten or deleted. Its name does not end in `.jwk`, so Tang's
own key loader skips it (upstream `load_keys()` takes only `*.jwk` files) and keys.active_keys() never counts
it. A failure to write it never stops Tang: the key server matters more than the check.

Key age is read from each active key file's modification time (`lstat`, never opening the file). Tang's own
`tangd-keygen` writes each key once, so that time is when the key was made. Rotation stays an explicit owner
step (DOCS "Rotating the keys"); the App only says the age.
"""
import os
from pathlib import Path
import stat

from . import keys

CANARY_NAME = 'BACKUP_CANARY'
CANARY_MODE = 0o600
CANARY_TEXT = (b'House Brain Tang backup canary. This file holds no key and nothing secret.\n'
               b'If you can see it inside a Home Assistant backup, the Tang keys next to it are in that backup too:\n'
               b'see DOCS.md "Before you bind Clevis".\n')
ROTATION_DUE_DAYS = 365
DAY_S = 86400


def write_canary(path=keys.KEY_DIR):
    """Create path/BACKUP_CANARY if absent. Returns 'written', 'present' or 'failed'; never raises."""
    target = Path(path) / CANARY_NAME
    try:
        if Path(path).is_symlink() or not Path(path).is_dir():
            return 'failed'
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        try:
            fd = os.open(target, flags, CANARY_MODE)
        except FileExistsError:
            info = os.lstat(target)
            return 'present' if stat.S_ISREG(info.st_mode) else 'failed'
        try:
            os.write(fd, CANARY_TEXT)
        finally:
            os.close(fd)
        return 'written'
    except OSError:
        return 'failed'


def oldest_key_age_days(path=keys.KEY_DIR, now=None):
    """Whole days since the oldest active key was made (None when there is none or it cannot be read)."""
    try:
        names = keys.active_keys(path)
        times = [os.lstat(Path(path) / name).st_mtime for name in names]
    except OSError:
        return None
    if not times or now is None:
        return None
    return max(0, int((now - min(times)) // DAY_S))


def age_line(days):
    """The start-log sentence for the key age; says when the owner's rotation runbook is due."""
    if days is None:
        return 'oldest active Tang key age unknown'
    line = f'oldest active Tang key is {days} days old'
    if days >= ROTATION_DUE_DAYS:
        line += (f' (over {ROTATION_DUE_DAYS}): rotation is due by DOCS "Rotating the keys"; an owner step,'
                 ' never automatic')
    return line
