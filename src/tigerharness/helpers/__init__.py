"""Several computers on one project, through GitHub (ADR 0015).

:mod:`.github` is what both sides share: the calls to GitHub, the markers,
the trust file and the check for what must not leave the computer.
:mod:`.helper` is a helper's side: ``tigerharness helper ...``. Standard
library only, and no systemd or ``/proc``: a helper may be a Mac.
"""
