# FRIDAY

A voice assistant for your Mac that you can talk to like a person. Say **"Hey Friday"** and just talk: it answers in a natural voice,
lets you interrupt it, and can actually do things on your Mac: open and quit apps, find and move files, read web pages, set
reminders, message people on WhatsApp, and more. Anything big (sending a message, deleting a file) asks you first.

> **Status:** 1.0 for macOS. **Windows is in beta**: it works on GitHub's Windows test machines and is being tried on real PCs.

## Download and install

1. Go to **[Releases](https://github.com/AnalaAbhishek/Jarvis/releases/latest)** and download the zip for your Mac:
   - `FRIDAY-…-mac-arm64.zip` for Apple Silicon (M1, M2, M3, M4…)
   - `FRIDAY-…-mac-x64.zip` for Intel Macs
   (Not sure? Apple menu → About This Mac. "Chip: Apple …" means arm64.)
2. Unzip it and drag **FRIDAY.app** into your **Applications** folder. Updates only work from there.
3. Open it once. macOS will say it can't check the app, because FRIDAY isn't paid-registered with Apple.
   Open **System Settings → Privacy & Security**, scroll down, and press **Open Anyway** next to FRIDAY. You only do this once.
4. A setup window walks you through the rest (about three minutes):
   - your name
   - a **free Google Gemini key** ([get one here](https://aistudio.google.com/apikey)): this is FRIDAY's brain and voice
   - optionally a Fish Audio key for a different voice
   - an emergency stop phrase
   - the macOS permissions (microphone, speech recognition, accessibility, automation, contacts)

The first launch downloads FRIDAY's Python runtime (about 100 MB, once). After that it starts in a few seconds.

**Requirements:** macOS 14 Sonoma or newer, an internet connection, and your own Gemini key (Google's free tier is enough for
normal use; heavy use may need a paid key).

## Windows (beta)

1. From **[Releases](https://github.com/AnalaAbhishek/Jarvis/releases/latest)** download `FRIDAY-…-win-x64.zip` (64-bit Windows 10 or 11).
2. Right-click it → **Extract All…**, and extract it into a folder of your own, for example type `%LOCALAPPDATA%\Programs` as
   the destination. Not into Program Files: FRIDAY can't update itself there.
3. Open **FRIDAY\FRIDAY.exe**. Windows will say **"Windows protected your PC"**, because FRIDAY isn't paid-registered with
   Microsoft: press **More info → Run anyway**. You only do this once.
4. The setup window asks for your name, a free Gemini key and a stop phrase, opens the microphone settings, and lets you import
   your contacts: in Google Contacts choose **Export → vCard (.vcf)**, then import that file. FRIDAY uses it to message people
   by name.
5. FRIDAY lives in the notification area next to the clock (it may be behind the **^** arrow).

**Works on Windows:** live conversation, "Hey Friday" (Windows' own offline speech recognition: it needs the English speech
pack, which most PCs have), double-clap, opening and quitting apps, files and the Recycle Bin, web pages and search, volume and
media keys, battery, WhatsApp messages and calls (WhatsApp from the Microsoft Store), Telegram, memory, automatic updates.
**Not on Windows yet:** calendar, reminders and notes, clicking and typing inside other apps, shell commands, Telegram voice
notes. Shortcuts are `Ctrl+Alt+J` (wake) and `Ctrl+Alt+Shift+K` (kill switch). Keys are kept in Windows Credential Manager and
data in `%APPDATA%\JARVIS`.

## Using it

| | |
|---|---|
| Wake | say "Hey Friday", double-clap, press `⌘⌥J`, or click the orb |
| Talk | just talk; you don't need the wake word again until the conversation ends. Interrupt any time |
| End a conversation | "bye", "that's all", or stay quiet |
| Approve or refuse | a card appears for anything big; nothing is sent or deleted without it |
| **Kill switch** | `⌘⌥⇧K`, the menu-bar item, or your spoken stop phrase: stops everything and cuts FRIDAY off the internet |

Some things to try: *"what's my battery?"*, *"open Safari"*, *"find the PDF I downloaded yesterday"*, *"remind me at 6 to call
mum"*, *"message Sam on WhatsApp that I'm running late"*, *"call Sam on WhatsApp"*, *"what's on my calendar?"*,
*"read this page and summarise it"*, *"remember that my locker code is at the back of my notebook"*.

### What asks first and what doesn't

- **Just happens:** opening and quitting apps, reading, clicking and typing in apps you named, files (except deleting), reminders,
  notes, browser tabs, reading a page you named.
- **Asks you first:** messages and calls to other people, moving files to the Bin, buttons that send/pay/delete/publish,
  shell commands that change things, links you didn't name.
- **Never:** typing into password, code or card fields.

### Telegram (optional)

Control FRIDAY from your phone: make a bot with **@BotFather** in Telegram, then in FRIDAY open **Settings → Connected**, paste
the bot token, press **Get a link code** and send that code to your bot. Only your own Telegram account is obeyed.

## Updates

FRIDAY checks this repository for new versions every few hours and downloads them in the background. When one is ready, the
menu-bar item shows **Restart to update**. Every update is:

- signed with a private key that never leaves the developer's Mac, and checked against a public key built into the app,
- checked against its signed SHA-256 checksum, and
- checked to carry the same code-signing certificate as the copy you have, so your macOS permissions keep working.
  (Windows has no free code signing, so there the signed checksum is the proof, plus a check that the download is FRIDAY at the
  exact version the signed description names.)

If any check fails, the update is thrown away. You can switch automatic updates off in the menu-bar item, check by hand, and
**go back to the previous version** from the same menu.

## Privacy: what leaves your Mac

| Goes to | What | When |
|---|---|---|
| Google (Gemini) | what you say in a conversation, and the text FRIDAY needs to answer (e.g. a page you asked it to read) | while you talk to it |
| Fish Audio | the text of FRIDAY's replies | only if you added a Fish key |
| Telegram | messages between you and your own bot | only if you linked it |
| GitHub | a check for new versions | every few hours, unless switched off |

Everything else stays on your Mac: "Hey Friday" is detected on-device by Apple's speech recognition, your keys are in the
macOS **Keychain**, and FRIDAY's memory, settings and action log are in `~/Library/Application Support/JARVIS`. Nothing is
sent to the developer. FRIDAY has a network allowlist: it can only reach the services it needs.

## Removing FRIDAY

Quit it from the menu-bar item, delete FRIDAY.app, and delete `~/Library/Application Support/JARVIS` and
`~/Library/Application Support/FRIDAY`. To remove the saved keys, open **Keychain Access** and delete the items named **JARVIS**.

On Windows: quit FRIDAY from its tray icon, delete the FRIDAY folder (and `FRIDAY.previous` beside it, if there is one), and
delete `%APPDATA%\JARVIS` and `%APPDATA%\friday`. The keys are under **Credential Manager → Windows Credentials**, named
**JARVIS**.

## Building from source

You need Node 20+, the Xcode command-line tools (`xcode-select --install`) and [uv](https://docs.astral.sh/uv/).

```bash
npm install
npm test              # app tests
npm run brain:test    # brain tests
npm run package       # builds dist/FRIDAY-<version>-mac-<arch>.zip
```

`npm run package` signs with a local certificate named "JARVIS Local Signing" if you have one, otherwise ad-hoc. A build you make
yourself never receives updates from this repository (its signature is different), which is on purpose.

The code is in two parts: `src/` is the Electron app (menu bar, window, microphone), and `brain/` is a Python service that does
the thinking, tools and safety checks. It listens only on `127.0.0.1` with a per-run token.

### Add-ons

Python files or packages in `~/Library/Application Support/JARVIS/addons/` are loaded at start-up. An add-on defines
`setup(brain)` and returns optional hooks: `brief` and `greeting` (extra lines for the morning brief and the greeting), and
`orders` / `runners` (autopilot jobs). Add-ons run with FRIDAY's full rights: install only ones you wrote or trust.
`JARVIS_ADDONS=0` turns them off.

## Releasing (maintainer)

```bash
npm run hooks                                  # once: blocks pushes that fail the leak check
npm run release -- patch "What changed"       # leak check, tests, build both chips, sign, tag, GitHub Release
```

## Licence and names

MIT, see [LICENSE](LICENSE). FRIDAY is an independent hobby project. It is not affiliated with or endorsed by Marvel, Disney
or anyone else; the name is a nod, not a claim. It is provided as is: it can control your computer, so read what each approval
card says before you press Allow.
