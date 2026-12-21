"""disc-autorip: rip DVDs and Blu-rays automatically on macOS or Linux when a disc is inserted.

Modules, roughly in the order a disc goes through them:
  config       paths, settings, logging, keychain, shared flags
  drive        the optical drive, MakeMKV info, hold_disc, eject
  detect       reading MakeMKV output, movie vs TV, disc names, library checks
  upgrade      asking before a better disc replaces a film's library copy
  run          what happens when a disc is inserted (movie flow, dispatch)
  tv           TV discs: episodes, splitting, numbering, filing
  recovery     ripping a title and the recovery ladder (tiers 1-4)
  tracks       which audio and subtitle languages to keep
  tmdb         optional episode lookup
  library      the library folder or SMB share, verified copies, review cleanup
  staging      leftover staging copies, cleared only after a verified library match
  progress     progress for the settings screen and menu-bar app
  notify       notifications (Mac, Home Assistant, menu-bar app hand-off)
  setup        --check and the background job
  selftest     --selftest
  diagnostics  --diagnostics
  app          the menu-bar app build and --set
  history      the rip history (state/history.jsonl)
  coverage     which episodes of each season are in the library
  mediaservers Plex and Emby library refreshes
  maintenance  overnight upkeep: checksums, integrity checks, HEVC compression
  archive      optional full-disc backups
  updates      the once-a-day check for a newer release
  host         the Linux versions of drive, keyring, notification and background-job calls
  cli          the command line
"""
from .config import __version__   # the single source of the version
__all__ = ["__version__"]
