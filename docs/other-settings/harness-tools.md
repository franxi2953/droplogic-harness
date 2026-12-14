# Harness MCP tools

<div class="dl-harness-tools" markdown="1">

The Harness adds tools for **managing the experiment around the hardware operations**: asking the operator, waiting for events, recording notes, sending updates and submitting results for analysis.

These tools are implemented by the Harness and appear alongside [DropLogic](https://github.com/franxi2953/DropLogic/tree/main)'s MCP tools in the agent's catalog. They are not added to the standalone [DropLogic MCP server](https://github.com/franxi2953/DropLogic/tree/main). In normal HEAP mode, the agent discovers them through the same [tool discovery](../model-context/guide-and-tool-selection.md#tool-discovery) mechanism.

## Goals and operator input

| Tool | Purpose |
| --- | --- |
| `dashboard_complete_goal` | Mark the active goal complete with a summary of the outcome. Available when there is an active goal. |
| `dashboard_request_user_input` | Ask for a specific decision or physical intervention, such as reagent loading. |

An operator question hands control back to the user; it does not mark the experiment complete. These goal-related tools are added when an active goal is present.

## Waiting for events

Long operations do not need repeated model requests just to check whether they have finished. The agent can **arm a wait and resume when an event arrives**, with fresh state for the next turn.

<div class="dl-settings-flow" aria-label="Event continuation flow">
<span>Start an operation</span><span aria-hidden="true">→</span><span>Wait for its event</span><span aria-hidden="true">→</span><span>Resume the agent</span>
</div>

| Tool | Purpose |
| --- | --- |
| `dashboard_list_events` | List supported events and the run's active waits. |
| `dashboard_wait_for_event` | Resume on a matching event or observed state condition. |
| `dashboard_cancel_event_wait` | Cancel a subscription without cancelling the hardware operation. |

For example, the agent can wait for analysis to finish or for a temperature condition to be observed. Arming the wait is not evidence of completion. The detailed behavior is documented in [Event observers](../model-context/event-observers.md).

## Notifications and images

| Tool | Purpose |
| --- | --- |
| `dashboard_send_protocol_update` | Send a concise status update through configured notification channels. |
| `dashboard_capture_visualizer_snapshot` | Save a matrix or camera snapshot for a notification; return its path and metadata. |
| `dashboard_list_images` | List saved images belonging to the current experiment. |
| `dashboard_send_image` | Show a current view or saved experiment image in the dashboard conversation and connected Telegram chat. |

Delivery depends on the configured channel. See [Webhooks and Telegram](notifications.md).

## Notes and memory

| Tools | Purpose |
| --- | --- |
| `run_note_list`, `run_note_read`, `run_note_write` | Keep short, experiment-specific notes available to the analysis agent. |
| `long_term_memory_edit` | Replace the current run’s small scratchpad (up to 1,000 estimated tokens). |

Run notes can preserve essential preparation details or an operator-requested annotation. They are separate from the recorded event history. The run-local scratchpad is for durable facts and preferences; [Context construction](../model-context/context-construction.md#memory) explains its place in the context.

## Reports and analysis

| Tool | Purpose |
| --- | --- |
| `report_generate_run_report` | Generate a standard report from the run's recorded events. |
| `researcher_submit` | Send a scientific analysis task to the separate Docker agent, when Results Analysis is enabled. |

The standard report summarizes the record. The Researcher can perform image analysis, calculations and plotting using the recorded data. Its sources are mounted read-only and its outputs go to a separate workspace. See [Results Analysis setup](../getting-started/results-analysis.md) and [using the analysis interface](../getting-started/visual-user-guide.md#analyze-saved-results).

</div>
