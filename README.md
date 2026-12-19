## Motivation

Since [Brikwerk](https://github.com/Brikwerk) is no longer active in github nowadays. I intend to maintain this project on this branch to ensure its continued development.

The windows support is roughly validated works now. I'll update when I have time !!!

## Plans

My plan is to commence by maintaining a fork of the project. Upon reaching a sufficient scale and independence, I will establish it as a standalone repository.

- [ ] Clean the code
- [ ] Use pyproject.toml and uv to manage the package and requirements
- [ ] Fix webapp unexpected behaviors
- [ ] Use [bumble](https://github.com/google/bumble) to rewrite the repo
- [ ] Add windows support to generic USB drivers through [zadig](https://zadig.akeo.ie/), such as [WinUSB](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/introduction-to-winusb-for-developers)

## Welcomes

Welcome everybody to share your ideas or contribute by issue and pr

## Thanks

Lots of thanks to the original author [Brikwerk](https://github.com/Brikwerk)

## Getting Started

The original readme can be found [here](https://github.com/typenoob/nxbt/blob/master/README.old.md)

### Qt connection diagnostics

The desktop app automatically writes one JSON record per line to
`nxbt-qt-diagnostics.log` in Qt's application data folder. On Windows, open
`%LOCALAPPDATA%\NXBT Desktop`. On Linux, look under
`${XDG_DATA_HOME:-~/.local/share}/NXBT Desktop`. The app keeps three rotated
files of up to 5 MiB each in addition to the current log.

After a pairing failure, a freeze, an unstable reconnect, or delayed input,
keep the current log and any rotated file covering the same time. Use
`run`, `controller`, `adapter` and `monotonic` to correlate events.
Compare `qt.input`, `controller.tx` and `bumble.tx` to see where timing
changes. The Bumble ACL counters describe host-to-adapter flow control.
The log excludes input payloads and pairing keys.
