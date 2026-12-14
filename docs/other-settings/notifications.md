# Webhooks and Telegram

The Harness can send experiment updates to an external service and receive operator messages through its included Telegram adapter. Both connections are optional and disabled by default.

<div class="dl-context-tabs dl-selection-tabs" markdown="1">

<div class="dl-context-tab-list" aria-label="Notification channels" hidden>
<button type="button" id="notifications-tab-webhook" data-context-tab="webhooks" aria-controls="notifications-panel-webhook">Webhook</button>
<button type="button" id="notifications-tab-telegram" data-context-tab="telegram" aria-controls="notifications-panel-telegram">Telegram</button>
</div>

<section id="notifications-panel-webhook" class="dl-context-tab-panel" markdown="1">

## Webhooks

A webhook sends an **HTTPS notification** containing the experiment, its status, the current step and a short message. It can report progress, completion, an error or a request for operator input.

<div class="dl-settings-flow" aria-label="Notification flow">
<span>Experiment update</span><span aria-hidden="true">→</span><span>Harness notification</span><span aria-hidden="true">→</span><span>Your HTTPS receiver</span>
</div>

### Set up the destination

1. Set the receiver URL and signing secret in the existing `[protocol_webhook]` section of your private `config.toml`, then restart the Harness.
2. Open **Tools → Settings → Notifications** to review notification options.
3. Use **Send test notification** to check delivery. This sends a real request to your receiver.

```toml
[protocol_webhook]
enabled = true
url = "https://your-service.example/hooks/droplogic"
secret_env = "PROTOCOL_WEBHOOK_SECRET"
automatic_events_enabled = false
```

Set `PROTOCOL_WEBHOOK_SECRET` in the environment that starts the Harness, or use `secret` in the private configuration. The receiver verifies the request body with the HMAC-SHA256 signature in `X-Webhook-Signature`. Each request also includes `X-Request-ID`.

### Choose what is sent

| Mode | Behavior |
| --- | --- |
| **Explicit updates — default** | The agent sends selected updates using `dashboard_send_protocol_update`. |
| **Automatic forwarding — optional** | Enable `automatic_events_enabled`, then choose start, major steps, errors, completion and operator-input notifications. |

The automatic categories do not suppress explicit updates. A notification can include a saved local snapshot when one is supplied; image data is handled by the notification worker and does not enter the model context. `handoff_reminder_seconds` controls reminders while operator input is outstanding.

</section>

<section id="notifications-panel-telegram" class="dl-context-tab-panel" markdown="1">

## Telegram

Telegram provides a **conversation with the agent in the active experiment**. The Harness can send agent responses, images, protocol updates and requests for operator input; incoming messages and replies are routed back to the active run.

### Connect your private chat

1. Create a bot with Telegram's **@BotFather**, then open a private conversation with your bot and send `/start`.
2. Open **Tools → Settings → Notifications**. Enter the bot token and your numeric, positive private chat ID, then enable Telegram.
3. Select **Send test message** to send a test message, then **Save & apply**. The connection updates immediately.

<div class="dl-settings-flow" aria-label="Telegram conversation flow">
<span>Your private chat</span><span aria-hidden="true">↔</span><span>Harness adapter</span><span aria-hidden="true">↔</span><span>Active experiment</span>
</div>

The adapter accepts messages only from the configured user in that private chat. It uses long polling, so it needs no public endpoint; the bot must not have a Telegram webhook registered. Keep its token in your private configuration. You can also edit the existing section manually and restart the Harness:

```toml
[telegram]
enabled = true
bot_token = "YOUR_BOT_TOKEN"
chat_id = "YOUR_CHAT_ID"
```

The Harness command handlers support:

| Command | Action |
| --- | --- |
| `/status`, `/matrix` | Read run status or request the current matrix image. |
| `/runs` | List the five most recent experiments. |
| `/model` | View or change the agent model. |
| `/goal` | View the goal; `/goal <objective>` sets it and starts or queues the agent. |
| `/new <name>` | Create an experiment when the system is idle. |
| Plain messages and replies | Send instructions or answer the agent's request in the active experiment. |

A reply associated with an earlier run is rejected instead of being applied to the current one. See [Harness MCP tools](harness-tools.md) for how notifications, operator questions and event waits fit into agent operation.

</section>

</div>
