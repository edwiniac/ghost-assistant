# Security Policy

## Scope and intended use

Ghost Assistant is a personal productivity tool that captures *your own* system
audio and screen on *your own* machine. The screen-capture defense exists to keep
a private overlay off a screen share you yourself are presenting. It is not a
tool for covertly recording other people, and it is not a guarantee of
invisibility — see the "Best-effort" note below.

## Reporting a vulnerability

If you discover a security issue — particularly one where the overlay leaks into
a screen capture, or where API keys or logs could be exposed — please report it
privately rather than opening a public issue:

1. Use GitHub's "Report a vulnerability" (Security Advisories) on the repository, or
2. Open an issue titled "Security — contact requested" with no sensitive details
   and a maintainer will arrange a private channel.

Please include the OS, display server (X11/Wayland), compositor, GPU, and the
meeting/capture tool you observed the issue with.

## Best-effort stealth

No software-only method can guarantee 100% invisibility against every capture
path. External HDMI capture cards, some Wayland compositors, kernel-level capture,
and virtualization can bypass the three-layer defense. Always test in your
specific meeting tool, and use the hide hotkeys (`Ctrl+Shift+H`, panic
`Ctrl+Shift+X`) when in doubt.

## Handling of secrets and data

- API keys live only in `config.yaml`, which is git-ignored. Never commit it.
- Audio is transcribed in-memory and via the Whisper API; it is not written to
  disk as audio.
- Session logs (`logs/meeting_log.json`) contain transcript text and AI
  responses in plaintext. Treat the `logs/` directory as sensitive.
