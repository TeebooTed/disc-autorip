#!/usr/bin/env python3
"""disc-autorip: rip DVDs and Blu-rays automatically on macOS when a disc is inserted.

Movies: the main feature is ripped with MakeMKV and saved as "Title (Year)/Title (Year).mkv".
TV discs: every episode is ripped; bundled episodes are split losslessly with mkvmerge.
Damaged discs: up to four recovery tiers (retry, slow drive, ddrescue image, error-tolerant salvage).
Output goes to an SMB share or any folder, is verified, and you get a notification (macOS and/or Home Assistant).

Usage:
  autorip.py --settings           # open the settings screen (setup, recovery tiers, TV disc naming)
  autorip.py --clear-staged-copies [--dry-run]  # leftover staging copies whose library files are verified
  autorip.py --trigger            # called by the background job (mount event / poll)
  autorip.py --check [--json]     # setup and dependency check, no disc needed
  autorip.py --install-agent | --uninstall-agent | --build-hold
  autorip.py --live-once          # one supervised real rip, ignoring enabled/dry_run
  autorip.py --dry-run-title "The Matrix" [--library DIR]   # test title matching only
  autorip.py --parse-info FILE [--overrides FILE]  # classify + plan from saved `makemkvcon -r info` output

License: MIT. See LICENSE.
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from disc_autorip.cli import main   # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
