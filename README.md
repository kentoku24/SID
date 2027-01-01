# SID

[![SID demo video (click to watch on YouTube)](https://img.youtube.com/vi/FhVtRFA5GEg/maxresdefault.jpg)](https://youtu.be/FhVtRFA5GEg)

An agent that operates an Android virtual machine and a virtual Linux PC with DeepSeek-V4.1-Flash-1214, plus a web UI to watch and control both from your tailnet.

- Android 15 (with Play Store) on the Android Emulator: inside Docker with QEMU/KVM on Linux, or directly on macOS with Hypervisor.framework
- Tool-calling agent that reads the UI tree and takes screenshots when it needs to see
- Live screen in the browser; tap, swipe, scroll and type (including Japanese) by hand
- Streaming view of the model's thinking, answers and tool calls, with Markdown rendering
- Long conversations are compacted into searchable notes

The web UI and the status messages are in Japanese. The agent replies in the language of your task.

## Requirements

Either:

- Linux x86_64 with `/dev/kvm` and Docker usable by your user, or
- macOS on Apple Silicon with Docker Desktop, `curl` and either `uv` or Python 3.13; Java is needed only for the first Android SDK setup. `uv` is used for the Python environment when available. An existing Android SDK in `/opt/homebrew/share/android-commandlinetools`, `/usr/local/share/android-commandlinetools` or `~/Library/Android/sdk` is reused; otherwise the SDK is downloaded into `sdk/`.

Also:

- Tailscale (the web UI is published only on the tailnet address)
- An OpenAI-compatible API that serves the model with tool calling, `reasoning_content`, streaming and image input

The macOS support is tested on Apple Silicon. Linux ARM64 is not supported because Android does not publish a Linux ARM64 emulator.

## Setup

Create `.env` next to `run.sh`:

```sh
SID_LLM_KEY=your-api-key
# Optional. Linux default: http://host.docker.internal:8101/v1
#           macOS default:  http://127.0.0.1:8101/v1
# SID_LLM_URL=http://127.0.0.1:8101/v1
# SID_MODEL=deepseek-v4.1-flash
```

Then:

```sh
./run.sh start    # also: stop | restart | status | logs
```

The first start builds the virtual-PC Docker image, prepares the Android SDK and creates the virtual device in `avd/`. It accepts the Android SDK licenses for you, so read them first. `run.sh` prints the URL of the web UI (port 8620). On macOS the web server and Android emulator run directly on the host; only the virtual PC runs in Docker.

| Variable | Default | Meaning |
|---|---|---|
| `SID_PORT` | `8620` | Web UI port |
| `SID_COMPACT_TOKENS` | `65536` | Compact the history above this size |
| `SID_ANDROID_HOME` | auto | Android SDK root used on macOS |
| `SID_EMULATOR_GPU` | `host` | Android emulator GPU mode on macOS |
| `SID_EMULATOR_PORT` | first free even port 5554-5584 | Android emulator console port on macOS |
| `SID_PCD_PORT` | `8765` | Loopback port for the virtual PC on macOS |

## Using the web UI

The phone is on the left and the chat with SID is on the right.

| Action on the screen | On the phone |
|---|---|
| Click | Tap |
| Drag | Swipe |
| Mouse wheel | Scroll |
| Right click | Back |
| Keyboard (after clicking the screen) | Type |

You can send more instructions while SID is working, stop it, or take over the screen yourself.

## Architecture

```
Linux:
browser ──tailnet──> container "sid" (only the web port is published)
                      ├ sid/server.py   screen streaming, manual control, chat
                      ├ sid/agent.py    agent loop ──> LLM API
                      ├ sid/device.py   gRPC (screen, touch) + adb
                      └ Android Emulator

macOS (Apple Silicon):
browser ──tailnet──> sid/server.py on the host ──> Android Emulator on the host
                          └── loopback token TCP ─> container "sid-pc"
```

| Directory | Contents |
|---|---|
| `sdk/` | Android SDK, when no existing SDK is reused |
| `avd/` | Virtual device. Apps and data survive restarts |
| `data/` | Logs, history (`history.jsonl`) and compacted notes (`memory/`) |

## How the model is used

- **Parallel tool calls:** several actions in one turn, such as tap, type and Enter.
- **Reasoning:** `reasoning_content` stays in the history so the model can follow multi-step work.
- **Vision on demand:** the model normally gets a numbered list of UI elements. A screenshot is sent at the start of a task, when the list is too poor, or when the model asks for one. The server used during development reuses its prefix cache only while the set of images stays the same, so sending fewer images made steps much faster.
- **Only what changed:** each screen (phone and PC) is sent in full once. After that SID waits for the screen to come to rest, compares it with what the model last saw, and sends only the changed rectangles with their positions (`sid/screen.py`). A full picture is sent again when most of the screen changed or the earlier pictures were compacted away. This applies to pictures; the phone's list of UI elements is still sent in full.
- **Mid-conversation system messages:** for instructions sent while a task runs and for manual takeovers.

## Compaction and search

Above `SID_COMPACT_TOKENS`, everything but the latest turns becomes a bullet list. The bullets and the original transcript are saved in `data/memory/`. SID can search them with its `search_memory` tool, and you can search them from the web UI, also after a restart. If summarizing fails, the bullets are extracted from the action history instead.

This has been tested with the real model at a threshold of 6000 tokens, not yet at the full 65536.

## Security

- **There is no authentication.** Anyone who can reach the port on your tailnet can see and control the phone. Keep this in mind before signing in to a Google account.
- The server checks the `Host` and `Origin` headers to block DNS rebinding and cross-site requests.
- `avd/` and `data/` hold the phone's data and your conversations. Do not commit or share them.

## Known issues

- On Linux the emulator has crashed with a segmentation fault from time to time, for example on Play Store pages. It runs there with `-gpu swangle -feature -Vulkan`. Eight tries on a failing page passed after the change, but the root cause is unknown. After a crash the container restarts by itself, the conversation is lost, and earlier emulator logs are kept in `data/`.
- On macOS a watchdog process restarts the emulator and the web server when they exit. Because the emulator allocates a new gRPC port and token on every start, the server is restarted along with it, and the conversation is lost either way, as on Linux. The watchdog logs to `data/watchdog.log` and is itself unsupervised; `./run.sh stop` stops it first.
- If the model server runs out of GPU memory, SID retries. If errors persist, check the model server.

## Virtual PC

A second container (`sid-pc`) runs an XFCE desktop (1280x800) with Blender, Firefox and a terminal. x86_64 uses the official Blender 4.5 LTS build; arm64 uses Ubuntu's Blender package because Blender does not yet publish a stable Linux arm64 build. The experimental Linux arm64 preview is not used. It is shown next to the phone in the web UI, and both can be used at the same time.

- SID can click and type on it, run shell commands (`pc_run`) and run Python inside the open Blender window (`blender_python`).
- Files live in `pchome/`, which is `/home/sid` inside the PC.
- Rendering is done on the CPU (Mesa llvmpipe, Cycles on CPU). The container is limited to 16 CPUs and 32 GB by default, capped to what Docker reports as available; override with `SID_PC_CPUS` and `SID_PC_MEMORY` in `.env`.
- On Linux SID reaches it over a Unix socket in `data/pcsock/`, so it publishes no port. On macOS Unix sockets cannot cross the Docker Desktop VM boundary, so it listens on `127.0.0.1:8765` with a random bearer token in `data/pcd.token` instead.
- **The agent can run any command inside this container**, which has network access, including to services on the host that listen on all interfaces. Nothing from the host is mounted except `pchome/` and the socket directory.
- `./run.sh restart` leaves a running PC alone. Use `./run.sh restart-pc` to recreate it (unsaved work is lost). On macOS the host server is restarted only when the PC port or token actually changed, so the conversation usually survives `restart-pc`.
