"""What the host itself says about its clock (MB-FABRIC-232). Two reads, no call to anyone, nothing is ever set.

- Which boot this is: the kernel's own random id, new at each start of the Pi and the same in every App.
- Whether the clock is set from the network: the kernel's own error estimate, asked with an empty change request (which
  needs no right). Below 16 seconds it is set; after a start it reads 16 seconds until a time server answered. This is
  the rule behind the host's own `NTPSynchronized` (systemd, timedated.c).

An answer that cannot be read is said as such and never guessed: '' for the boot (each start then counts as a new one)
and None for the clock (then nothing is set aside on its word).

This file is the same in Systems AI and House Health AI (a test compares them).
"""
from pathlib import Path

BOOT_ID = Path('/proc/sys/kernel/random/boot_id')
SET_BELOW_US = 16_000_000


def boot(path=BOOT_ID):
    try:
        text = path.read_text().strip()
    except (OSError, ValueError):
        return ''
    return text if len(text) == 36 and set(text) <= set('0123456789abcdef-') else ''


def is_set(library=None):
    """True or False as the kernel says, None when it cannot be asked."""
    try:
        import ctypes
        asked = (ctypes.c_long * 32)()                  # struct timex on a 64-bit host, with room; all zero: only read
        if ctypes.sizeof(ctypes.c_long) != 8:
            return None
        if (library or ctypes.CDLL(None)).adjtimex(asked) < 0:
            return None
        return 0 <= asked[3] < SET_BELOW_US             # maxerror, in microseconds
    except (ImportError, OSError, AttributeError):
        return None
