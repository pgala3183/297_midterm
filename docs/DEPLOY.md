# Running it always-on

The daemon is one process: `python -m harness run --no-console`. It keeps no state in memory, so "always on" only needs something to start it at boot and restart it if it exits. Pick the section for your machine.

Before you start:

- Choose a brain in `harness.toml` and make sure it can authenticate non-interactively. For `claude-sdk`, set `ANTHROPIC_API_KEY` (or another auth method the Agent SDK supports). For `claude-cli`, run `claude setup-token` once on the server.
- Leave `channels.web.host = "127.0.0.1"` unless you have set `channels.web.token`.
- Turn on a channel that reaches you away from the machine. Telegram is built in (see below).

## Linux: systemd

```bash
sudo useradd --system --create-home --home-dir /opt/pilot-light pilot
sudo -u pilot git clone <your repo> /opt/pilot-light/app
sudo cp /opt/pilot-light/app/deploy/pilot-light.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pilot-light
journalctl -u pilot-light -f          # live log
```

`Restart=always` brings it back after crashes. Pending events and timers resume from the database.

## Docker

```bash
cd deploy
docker compose up -d --build
docker compose logs -f
docker compose exec harness python -m harness status
```

`data/` and `workspace/` are named volumes, so they survive rebuilds. The dashboard is published on `127.0.0.1:8765` of the host only. For the Claude brains, uncomment the install lines in `deploy/Dockerfile`.

## Windows: scheduled task (starts at log-on, restarts on failure)

```powershell
powershell -ExecutionPolicy Bypass -File deploy\install-windows-task.ps1
Start-ScheduledTask -TaskName PilotLight
Get-ScheduledTask -TaskName PilotLight | Get-ScheduledTaskInfo
```

Remove it with `Unregister-ScheduledTask -TaskName PilotLight`.

## macOS

Use a `launchd` agent with `KeepAlive`, running `python3 -m harness run --no-console` in the project folder. It is the same pattern as the systemd unit.

## Reaching it from your phone

**Telegram (built in).**

1. Create a bot with @BotFather and copy the token.
2. Send your bot a message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `message.chat.id`.
3. Set the environment variables `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` for the service, and set `[channels.telegram] enabled = true`.

The bot ignores every chat except yours. Approval requests arrive with **Approve / Always / Deny** buttons.

**Dashboard.** Keep it on localhost and reach it through a private network:

- an SSH tunnel: `ssh -L 8765:127.0.0.1:8765 server`, then open http://127.0.0.1:8765
- Tailscale: `tailscale serve 8765`, reachable only on your tailnet

If it must listen on a public interface, set `channels.web.token` and open `http://host:8765/?token=...`.

## Health checks

- `python -m harness status` shows the heartbeat age, queue sizes, the next timer and pending approvals.
- `data/harness.log` holds the full log. `data/history/YYYY-MM-DD.md` is the day's transcript.
- A heartbeat older than a few seconds means the daemon is down. The dashboard's flame turns grey.
