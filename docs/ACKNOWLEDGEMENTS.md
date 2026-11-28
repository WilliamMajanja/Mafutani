# Acknowledgements

Mafutani is built on the shoulders of projects, foundations and people
the operator is glad to thank, formally and in public.

## Raspberry Pi Foundation

For the hardware at the heart of the PiNet cluster: the Raspberry Pi
Zero, Pi 5, and the ecosystem of affordable, open single-board computers
that make SBC-first mining possible at all. The PiNet cluster's reward
ladder is a deliberate statement that *distribution beats capital* —
and that statement only exists because the Foundation makes
Pi-class hardware cheap enough for anyone to join. Raspberry Pi is a
trademark of Raspberry Pi Ltd; this project is not affiliated with,
endorsed by, or sponsored by the Raspberry Pi Foundation or Raspberry
Pi Ltd.

## AvNet — Research & Development

For research and development assistance that informed parts of this
project's architecture and hardening work. The operator records the
contribution formally: thank you.

## The open-source stack Mafutani stands on

| Project | Used for |
|---|---|
| Python (PSF) | the entire stdlib-only runtime |
| NautilusTrader | open-source execution engine (edge worker) |
| QuestDB | hot tick time-series storage (optional) |
| Hailo / hailort | NPU runtime for the Hailo-10H |
| KDE Plasma, Mesa (v3dv), Wine, Box64 | the desktop/gaming rig |
| unimatrix (will8211) | the katakana Matrix rain |
| FastAPI / uvicorn | optional edge gateway |
| Tailscale | cluster transport and onboarding |
| Netlify + Neon | hosted deployment |
| GitHub (CodeQL) | continuous security scanning |

Every one of these is used within its own license; Mafutani's core
remains stdlib-only and imports none of them at runtime.

*This page thanks people and projects. It does not transfer or grant
any right, endorsement, partnership, sponsorship, or affiliation.*
