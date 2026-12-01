# Reach your PC from anywhere (phone on mobile data) — with Tailscale

Ohm1 talks to the Ohm server on your PC. At home over USB that just works. When your phone is on mobile data or
another Wi-Fi, it needs a private route to your PC. Ohm1 Standalone (free) uses **your own Tailscale account** for
this: nothing passes through Ohm's servers, and Ohm adds no networking of its own.

Your connection stays protected twice: Tailscale encrypts the route, and Ohm1 still pins your PC's certificate and
signs every request on top of it.

## 1. Install Tailscale on both devices

1. On the PC: install Tailscale for Windows from tailscale.com/download and sign in.
2. On the phone: install Tailscale from the Play Store and sign in **with the same account**.
3. On the phone, switch Tailscale on. Both devices now appear in your Tailscale admin page.

## 2. Find your PC's Tailscale address

On the PC, open a terminal and run:

```
tailscale ip -4
```

It prints an address that starts with `100.` (keep it to yourself, like a house number).

## 3. Start the Ohm server on that address

```
python -m alnoe.server --tailscale --codex-cwd <your project folder>
```

`--tailscale` finds the PC's Tailscale IPv4 address and uses it in both the listening address and pairing QR code.

The server refuses to listen anywhere except your own PC unless encryption is on, and encryption is on by default.
Do not use `--insecure-http` with a Tailscale address; the server will refuse it.

## 4. Pair the phone

The server shows a pairing QR code that is valid for 60 seconds. In Ohm1, tap **Scan QR Code** and scan it.
The QR carries the address and your PC's certificate fingerprint, so the phone only ever trusts this PC.

You pair once. Afterwards Ohm1 reconnects by itself whenever Tailscale is on, wherever the phone is.

## If it does not connect

| What Ohm1 shows | What it means | What to do |
|---|---|---|
| `PC offline` | The phone cannot reach the PC | Check Tailscale is switched on, on both devices, and the server is running |
| `Connection intercepted` | Something on the PC replaced its certificate | Antivirus web protection (for example Norton Web Shield) can do this. Add an exception for the Ohm server, then retry |
| `PC doesn't know this phone` | The PC no longer lists this phone | Re-pair: tap Re-pair and scan a new QR |
| `Not your PC` | A different machine answered at that address | Check you started the server on the right PC |

Removing a lost phone: run `python -m alnoe.devices list`, then `python -m alnoe.devices remove <id>`
(arrives in sprint 16).
