# S13 30-second screenshot sequence

The sequence is a UI tour built from actual screenshots of the working app.
`demo-30s.gif` plays six frames, five seconds each, for 30 seconds total.

| Time | Frame | Screen | What it proves |
| --- | --- | --- | --- |
| 0-5s | `01-hub.png` | SESSION HUB | React frontend is served by FastAPI on one port |
| 5-10s | `02-asset-grid.png` | ASSET GRID | Asset table with scope and evidence |
| 10-15s | `03-asset-graph.png` | ASSET GRAPH | Evidence-backed relation graph |
| 15-20s | `04-tool-rack.png` | AUTO TOOLS | Built-in/external tools and GitHub onboarding |
| 20-25s | `05-live-session.png` | SESSION WORKSPACE | The S13 P01 live demo (verifier accepted) |
| 25-30s | `06-failure-vault.png` | FAILURE VAULT | Log-derived failures and replay links |

The hub frame was captured from the single-port S13 server. The session frame
is the actual S13 live P01 run `sess-20261219-145251-d0e94a` after a target VM
reset. This sequence is a visual tour, not a substitute for a live run.
