# Ohm1

[![CI](https://github.com/popimpin/ohm1/actions/workflows/ci.yml/badge.svg)](https://github.com/popimpin/ohm1/actions/workflows/ci.yml)

**Your phone, your PC, your coding agents.** Ohm1 lets you follow and steer the AI coding agents running on your own
PC from your phone - read what they did, answer their questions, approve or refuse their commands - and lets those
agents send each other messages.

Your code, keys and agent sign-ins stay on your PC. The phone talks only to your PC, over your own network.

> **Provided as-is. You are responsible for the security of your own hardware.**
> Ohm1 asks you how much each agent may do the first time it runs, and starts with the safest choices if you skip
> that. Read what you approve.

## What it does

- **One command, one scan.** Start Ohm1 on the PC, scan the 60-second single-use QR code with the phone app, done.
- **One conversation for all your agents** - Claude Code, Codex, agy (Antigravity) and local models through Ollama.
  Replies go to the agent you pick; you always see who gets a message before it is sent.
- **Approval cards.** When an agent wants to run a command, the phone shows exactly what will run, where, and why, in
  plain words. Nothing runs until you tap Approve. A card can be used once.
- **What changed.** See the files each turn changed and the diff, and reply to a single hunk.
- **Git from the phone.** Status, commit (all changes, with the list shown first) and push (with a confirm screen).
  If anything changed after you looked, Ohm1 refuses and shows you the new state. It never force-pushes.
- **Agents talking to each other.** A simple local message exchange between your agents (off until you turn it on).
- **Walk away without the agent getting stuck.** Choose *Free, except what you'd regret* for an agent and its
  routine work (reading, editing in the project folder, building, testing) runs without asking. It still stops and
  buzzes your phone, with the reason, before it deletes files or throws away work, pushes or publishes, sends anything
  off your PC or acts on another machine, spends money, changes your system or software, or writes outside the
  project folder. Your phone keeps watching in the background and buzzes for those asks, for questions, and when a
  job finishes. *The limit:* Ohm1 reads each command the agent asks to run; it cannot see inside a script the agent
  wrote and then runs.
- **First-run permissions.** Who can reach the PC, how free each agent is, whether agents may message each other.
  Change them any time in Settings -> Permissions.

## What it is not

- Not a cloud service: there is no Ohm1 server. Your phone connects to your PC directly (same PC or your Tailscale
  network).
- One PC at a time. No smart routing between machines, no message queue while the PC is offline.
- Bigger setups (several machines, an always-on companion, the Design Space editor) are part of
  [Agent Ohm](https://agent-ohm.com/), which is separate.

## Supported agents

| Agent | How Ohm1 drives it | Approvals on the phone |
|---|---|---|
| Codex | `codex app-server` | Commands and file changes, by the freedom you chose |
| Claude Code | the `ohm1-claude` away mode (below) | While away mode is on |
| agy (Antigravity) | its CLI, `agy acp` (or, on Windows, watching the IDE window) | Commands, through the CLI; edits inside the project folder run without asking |
| Local models | Ollama (or any OpenAI-style local server) | Chat only - they do not run commands |

## Quick start (PC)

Requires Python 3.10+ (standard library only) and the agents you want to use, installed and signed in.

```bash
python -m alnoe
```

That starts Ohm1 and prints a pairing QR code in the terminal. Until you choose what Ohm1 may do, it runs with the
safest settings; choose with:

```bash
python -m alnoe setup
```

Or the desktop window: `python -m alnoe.app` (needs Tk; Settings, pairing and paired phones are there).

Press Enter for a fresh QR code, Ctrl+C to stop. `--port` changes the port (default 8765); settings live in
`~/.ohm-alnoe`. To reach the PC from outside your home, use [Tailscale](https://tailscale.com) and choose
"My devices on Tailscale" in the permissions.

### Linux

```bash
sudo apt install openssl python3-tk     # python3-tk only for the desktop window
python3 -m alnoe
python3 -m alnoe setup
```

Codex on Linux: install it with npm (a snap build could chat but not run commands), and sign in without a browser:

```bash
npm install -g @openai/codex
codex login --device-auth
```

Choose a **project folder** - Codex and agy work there, and only start once one is set: `python -m alnoe setup`
asks for it (the desktop window has a folder picker too).

### agy (Antigravity)

In the permissions, "How do you use agy?": **Not used** (default), **agy CLI** (Ohm1 runs `agy acp` in your project
folder; run `agy` once in a terminal to sign in first), or **Antigravity window** (Windows only; Ohm1 watches the IDE
and cannot stop its commands). If agy's own settings say `"toolPermission": "always-proceed"`, agy runs commands
without asking and Ohm1 says so.

### Claude Code away mode

Start Claude Code with the mod, then hand control to the phone with `/away on` (and back with `/away off`):

```bash
claude --plugin-dir claude_mod/ohm1-claude
```

While away is on, Claude's tool permissions come to your phone as cards, following the freedom you chose for Claude.

## The phone app (Android)

Build it from source (Android Studio, or the command line with the Android SDK):

```bash
./gradlew assembleDebug          # Windows: gradlew.bat assembleDebug
# app/build/outputs/apk/debug/app-debug.apk -> install with: adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Android 8.0+ (minSdk 26). Pairing keys are kept in the phone's hardware-backed keystore. A signed release build will
be published later.

## Tests

```bash
python -m unittest discover -s tests -t .          # PC side
./gradlew testDebugUnitTest                         # phone app
claude plugin test claude_mod/ohm1-claude           # away mode
```

## License

[Apache-2.0](LICENSE).
