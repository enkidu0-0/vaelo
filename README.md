# Vaelo: an encrypted Mac cloud drive that stores your files in your own Telegram account

**Vaelo** turns your Telegram account into a private, end-to-end encrypted cloud drive that lives in the **macOS Finder
sidebar**, like iCloud Drive or Dropbox. You don't need a storage plan or a server. Files are encrypted on your Mac with
AES-256-GCM before anything is uploaded, so Telegram only ever stores random-looking chunks.

<p align="center"><img src="docs/demo.gif" width="760" alt="Vaelo demo: a file uploads to Telegram, then Finder's right-click Previous Versions restores an older copy"></p>

> **Status: early / experimental (v0.1).** It works end to end on macOS 15 (Apple Silicon), but it has only been tested on
> the author's Macs. Keep another copy of anything important.

**Keywords:** Telegram cloud storage for Mac · encrypted Finder drive · macOS File Provider · free Google Drive / Dropbox
alternative · zero-knowledge storage · Python + Swift

## Features
- **A real Finder drive.** Vaelo uses Apple's File Provider framework, so it sits in Finder's sidebar under Locations.
  Copy files in, open them, rename, move, delete, and use Put Back from the Trash.
- **Encrypted on your Mac.** Each file is split into 512 KiB chunks, and every chunk is sealed with AES-256-GCM. Every file has
  its own key, and every chunk has its own nonce and is bound to its position. A missing, swapped or altered chunk is detected. Telegram only sees files named
  like `3f9a…c1.bin`.
- **Files are freed from your Mac once they're safe.** After a file is uploaded, its local copy is released, and it
  downloads again when you open it.
- **Big files.** Telegram limits one upload to 2 GB, so larger files are stored as several parts and still look like one
  file. A big upload picks up where it stopped after a restart or a lost connection.
- **Fast uploads.** Files are encrypted piece by piece while they upload, with no temporary encrypted copy on disk. A
  shared pool of connections means small files go up in about a second, even while a big one is uploading.
- **Previous versions.** Right-click a file in Finder and choose **Previous Versions…** to open, restore or save a copy of
  an older version. Restoring is instant because nothing is uploaded again.
- **Import from Telegram (optional).** Bring files you already keep in Saved Messages, chats, groups and channels into the
  drive. Telegram copies them itself, so nothing is downloaded or re-uploaded. **Imported files are not encrypted**: they were
  already readable in Telegram and stay that way, in a folder called `From Telegram (not encrypted)`. Editing one encrypts
  the new version.
- **Upload speed limit**, so uploads don't use up your internet during calls.
- **Upload problems are never silent.** A file that can't upload gets a red badge in Finder, a notification, and a
  **try again now** button in the menu bar. Losing the internet for a while is not treated as a failure.
- **Trash and backup.** Deleted files go to a trash you can restore from. The folder index is backed up, encrypted, to your
  Telegram, and **Verify backup** checks that the drive could be restored on a new Mac with your recovery key.
- **Menu-bar app** showing progress, pause/resume, settings, and light and dark mode.

## How it works
```
Finder ──> File Provider extension (Swift) ──local socket──> Vaelo engine (Python)
                                                              ├─ encrypts / decrypts 512 KiB chunks (AES-256-GCM)
                                                              ├─ SQLite index of folders, names, keys
                                                              └─ Telethon ──> a private "Vaelo Storage" group in YOUR Telegram
```
- Nothing runs on anyone else's server: your Telegram account is the storage.
- Your **recovery key** (52 characters) is the only way to open your files on a new Mac. Nobody can recover it for you.
  Anyone who has the key **and** access to your Telegram account can read your files.
- The older FUSE-T drive is still in the code as a fallback, but the native Finder drive is the main one.

## Requirements
- A Mac with Apple Silicon running macOS 13 or newer (developed and tested on macOS 15)
- A Telegram account
- Python 3.12 and the Xcode command-line tools (`xcode-select --install`) to build it. Full Xcode is not needed.
- A free Telegram API ID and hash from <https://my.telegram.org> → *API development tools*

## Build and run from source
```bash
git clone https://github.com/<you>/vaelo.git && cd vaelo
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
echo 'TGDRIVE_API_ID=123456'  >  .env          # your own pair from my.telegram.org (.env is git-ignored)
echo 'TGDRIVE_API_HASH=abc…'  >> .env
.venv/bin/python -m pytest -q                  # ~270 tests, no Telegram needed (they use a fake one)
.venv/bin/python tools/build_app.py --dev      # builds dist/VaeloDev.app (separate folders from a release build)
```
Copy the app to `/Applications` and open it. The setup window walks you through logging in to Telegram, saving your
recovery key and creating your private storage group. The first time, macOS asks you to switch the drive on once in
**System Settings**.

The app is signed ad hoc, without an Apple Developer ID, so macOS may say it "can't be opened". If so, use **System Settings →
Privacy & Security → Open Anyway**.

## Windows (early: passes CI on Windows, not yet tried on a real PC)
A Windows version is in the code: a Setup `.exe` that installs Vaelo, [WinFsp](https://winfsp.dev) (the small open-source driver
that shows a drive in Explorer) and a tray icon. Your drive appears as **V:**. It is built on GitHub's Windows runner
(`.github/workflows/windows.yml`), never on a Mac. There the tests run, the drive mounts through WinFsp and passes file checks
with a fake Telegram, the background process starts and stops, the packaged app shows its first screen, and the installer
installs and uninstalls. Logging in with a real Telegram account on Windows has not been tried yet.
What it does not have yet: Explorer status icons, a right-click "previous versions", Mac-style names that Windows forbids
(`:` `?` …), and a signed installer (Windows SmartScreen will say "unknown publisher" until it is signed). Needs Windows
10 (2004) or newer, 64-bit, with the Edge WebView2 runtime (already on Windows 11). To build it yourself, add `TGDRIVE_API_ID`
and `TGDRIVE_API_HASH` as repository secrets and push to the `windows` branch (or re-run its last *windows-installer* run).

## Honest limits
- **Speed depends on your internet and on Telegram.** On a typical home line: about 3–4 MB/s up and 2 MB/s down.
- **One computer per drive, for now.** Don't open the same drive on two computers at once yet: they don't sync with
  each other, and one can free space the other still uses.
- **Telegram's terms apply.** Telegram may slow down or restrict accounts that move very large amounts of data. Use it at
  your own risk.
- **Not audited.** The encryption code is small and well tested, but nobody independent has reviewed it.
- **Not yet done:** a guided first-run screen for the System Settings switch, a signed and notarized download, and a tested
  restore on a second Mac.
- On the Mac: Apple Silicon only, for now.

## Remove everything
1. Settings → **log out**. This ends the Telegram session and deletes the saved keys; your files stay in Telegram.
2. Quit Vaelo and delete it from Applications.
3. Optionally, delete the "Vaelo Storage" group in Telegram. That deletes your files.

## Contributing
Issues and pull requests are welcome, especially testing on other Macs, Intel support and a security review of
`tgdrive/crypto.py`. Please run the tests before sending a change.

## License
Copyright (C) 2026 Enkidu (Afif). Released under the [GPL-3.0](LICENSE). You may use, study, change and share Vaelo. If you share a changed version, it must stay open source under
the same license.

*Vaelo is not affiliated with Telegram.*
