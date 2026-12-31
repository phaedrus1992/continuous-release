# Changelog

## [0.1.0] - 2026-12-31

### Added

- read versions and the project configuration (ccfadcc)
- pick the next version from git history (c50d436)
- plan the releases, the cuts, and the ends (cc71a71)
- write the changelog and the version files (c37753d)
- leave out a change that a later commit reverts (041020e)
- talk to GitHub through one interface (6134dcb)
- release one branch, and continue a stopped run (897a039)
- add the cr command (feced6b)

### Fixed

- replace a stored login, and raise a git failure (c962dac)
- count only runs and pushes of this repo and its app (99d8226)
- keep a release going, and stop with a reason (e38d4a4)
- raise an alert even when cr isn't installed (84d68a9)
- cover runs that a person or a push interrupts (e940e9d)
- ignore a released change that goes and comes back (9c15bac)
- warn about a merged version PR with no version commit (37af2a5)
- use a version again when its merged PR has no green CI (cbb0ec8)
