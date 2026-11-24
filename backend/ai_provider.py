from __future__ import annotations

import asyncio
from copy import deepcopy
from email.utils import parsedate_to_datetime
import hashlib
import re
import json
import inspect
import time
from math import ceil
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from .transcript import exchange_groups
from .provider_streams import (
    ProviderStreamError, decode_anthropic_event_stream, decode_chat_event_stream,
    streamed_message_payload,
)

from .anthropic_cache import (AnthropicTranscript, CACHE_POLICY, cache_usage_metrics, cache_prefix_metrics, cached_messages_payload,
                              compact_cached_transcript, remove_historical_state_copies, split_pinned_context, split_turn_guides)
from .config import AiConfig, active_ai_profile_public, ai_profiles_public, select_ai_profile
from .context_builder import (
    build_authoritative_current_state,
    current_state_for_model,
    build_historical_timeline,
    build_model_context,
    build_run_memory,
    compact_tool_output_for_model,
    compact_value,
    encoded_json_length,
    project_tool_result,
    compact_status_tool_result,
    stale_state_snapshot_indices,
    unwrap_tool_result,
)
from .context_memory import CHECKPOINT_MEMORY_CHARS, CHECKPOINT_SUMMARY_REQUEST_CHARS, checkpoint_evidence_events, checkpoint_summary_chunks, fit_context_memory_summary
from .next_guides import parse_next_guides_text, strip_next_guides_metadata


RETRY_PAYLOAD_COMPACT_EVERY = 5
MAX_PROVIDER_ATTEMPTS = 6
PROVIDER_RETRY_DELAYS_SECONDS = (0.0, 1.0, 3.0, 7.0, 15.0, 30.0)
RATE_LIMIT_RETRY_DELAYS_SECONDS = (0.0, 5.0, 15.0, 30.0, 60.0, 90.0)
MAX_RETRY_AFTER_SECONDS = 120.0
RETRY_PAYLOAD_EVENT_LOG_TARGET_CHARS = 70_000
RETRY_PAYLOAD_MIN_EVENT_LOG_TARGET_CHARS = 16_000
RETRY_PAYLOAD_MIN_TOOL_OUTPUT_CHARS = 1_500
MODEL_ATTACHMENTS_KEY = "_cockpit_model_attachments"
TOOL_CALL_EVENT_ID_KEY = "_cockpit_call_event_id"
RECENT_INPUT_TOOL_PAIRS_KEEP = 2
RECENT_INPUT_TOOL_RESULT_WINDOW = 8
MAX_ACTIVE_TOOL_OUTPUT_CHARS = 2_500
MAX_ACTIVE_TOOL_OUTPUT_BATCH_CHARS = 6_000
MIN_ACTIVE_TOOL_OUTPUT_CHARS = 500
MAX_CHAT_TRANSCRIPT_CHARS = 220_000
CHAT_TRANSCRIPT_RECENT_MESSAGES = 10
DEFAULT_CONTEXT_CHARS_PER_TOKEN = 2.0
MIN_CONTEXT_CHARS_PER_TOKEN = 1.0
MAX_CONTEXT_CHARS_PER_TOKEN = 6.0
IMAGE_CONTEXT_TOKEN_BUDGET = 4_096
CONTEXT_CALIBRATION_SAFETY_FACTOR = 0.95
CONTEXT_CALIBRATION_WINDOW = 7
CONTEXT_CALIBRATION_MIN_UPWARD_SAMPLES = 3
CONTEXT_CALIBRATION_MAX_UPWARD_FACTOR = 1.20
RESPONSE_CONTEXT_SCHEMA_VERSION = 2
MAX_RESPONSE_CONTEXT_CHARS = 100_000
MIN_RESPONSE_CONTEXT_CHARS = 20_000
ContextCaptureCallback = Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any] | None]]


async def resolve_current_state(provider, events=None):
    """Support synchronous test/legacy callbacks and silent async state readers."""
    if provider is None:
        return build_authoritative_current_state(events or [])
    state = provider()
    return await state if inspect.isawaitable(state) else state


async def refresh_request_current_state(payload, state_provider, events, conversation_turn,
                                        objective_reference, prompt=None):
    if state_provider is None:
        return None
    current = await resolve_current_state(state_provider, events)
    items = payload.get("input", payload.get("messages", []))
    if prompt is not None:
        if "system" in payload and "messages" in payload:
            refresh_cached_active_goal(items, current)
            _, objective_reference = objective_context_messages(current, prompt)
        else:
            objective_reference = replace_objective_context_messages(items, current, prompt, append_only=True)
    text = current_state_message(current, conversation_turn=conversation_turn,
                                 objective_reference=objective_reference)["content"]
    for item in items:
        if isinstance(item.get("content"), str) and is_dashboard_current_state_message(item):
            item["content"] = text
        elif isinstance(item.get("content"), list):
            for block in item["content"]:
                if str(block.get("text", "")).startswith(DASHBOARD_CURRENT_STATE_PREFIX):
                    block["text"] = text
    return current


def tool_history_metadata(result, tool, session=None):
    """Track recorder identity and observation time, never infer live state."""
    call_event_id = None
    if isinstance(result, dict):
        call_event_id = result.pop(TOOL_CALL_EVENT_ID_KEY, None)
        if call_event_id is None:
            reference = result.get("evidence_ref") or result.get("result_detail")
            if isinstance(reference, dict):
                call_event_id = reference.get("call_event_id")
    if session is not None and call_event_id is not None:
        identifier = str(call_event_id)
        if identifier not in session.represented_call_ids:
            session.represented_call_ids.append(identifier)
    return {"LATEST_TOOL_RESULT": {"tool": tool, "observed_at": time.time(),
                                   "call_event_id": call_event_id}}


DASHBOARD_CONTEXT_PREFIX = "Curated dashboard event log JSON for model context:\n"
DASHBOARD_CURRENT_STATE_PREFIX = "CURRENT_STATE (authoritative, replaceable):\n"
DASHBOARD_HISTORICAL_PREFIX = "HISTORICAL_TIMELINE (past events only, compactable):\n"
DASHBOARD_REQUEST_PREFIX = "CURRENT_USER_REQUEST:\n"
DASHBOARD_ACTIVE_GOAL_PREFIX = "ACTIVE_GOAL (full objective and completion criteria):\n"
DASHBOARD_CONVERSATION_UPDATE_PREFIX = "CONVERSATION_UPDATE (append-only within this turn):\n"
DASHBOARD_GUIDES_PREFIX = "CURRENT_OPERATING_GUIDES (current selection, replaceable):\n"
DASHBOARD_AGENT_INSTRUCTIONS = (
    "You are the DropLogic Harness agent controlling BoxMini through MCP tools. "
    "When the user asks for an action, call the appropriate MCP tools and execute it; "
    "do not merely propose steps. Use the event log to avoid repeating completed work. "
    "For hardware actions, proceed carefully, report errors, and do not claim success "
    "unless the tool result confirms it. CURRENT_STATE is the only authoritative state block; "
    "read it in order as CURRENT_STATE_ESSENTIAL, COMPLETED_STEPS, PENDING_OBJECTIVE, RUN_CONTEXT, ACTIVE_EVENT_WAITS, "
    "which describe current observations and this run. Tool outcomes remain in the transcript. "
    "The dashboard rebuilds CURRENT_STATE immediately before each model round from silent authoritative DropLogic reads; "
    "treat fields present there as the current observation and do not re-query them just to rediscover them. "
    "Query again only when a field is missing, marked degraded or stale, or a hardware action needs newer confirmation. "
    "CURRENT_STATE_ESSENTIAL.HARDWARE contains selected module state, including matrix.voltage_values. "
    "TIMELINE contains PLAN, EXECUTOR and DROPLETS directly, without observation wrappers. PLAN tasks use inclusive "
    "zero-based frame ranges. total_frames is a count; planned_through is the last planned index. "
    "EXECUTOR.last_executed_frame identifies the last confirmed applied frame; null means no confirmed cursor. "
    "When known, frames after that cursor through planned_through remain unexecuted. tasks=null means the index is unknown. "
    "omitted_prefix omits only older task descriptions, never plan frames. Planning success, targets_reached "
    "and executor progress alone do not prove the plan's pending tail executed. "
    "Use HARDWARE and TIMELINE before repeating a status query, but prefer a newer "
    "CURRENT_STATE_ESSENTIAL observation for live hardware decisions. COMPLETED_STEPS is a "
    "compact ledger of confirmed successful calls in this run; bounded arguments and outcomes are "
    "historical evidence, not proof that planned work executed. Continue from that ledger rather "
    "than restarting confirmed work. PENDING_OBJECTIVE points to the full ACTIVE_GOAL or CURRENT_USER_REQUEST; only status=active "
    "represents a persistent dashboard goal requiring explicit completion or handoff. RUN_CONTEXT "
    "defines the execution boundary: in a new run, an existing physical plan or final "
    "droplet arrangement may have been inherited from an earlier run. Treat it as the starting baseline, "
    "not as proof that this run performed an action objective. If the user repeats an action goal in a new "
    "run, execute it again unless the user explicitly asked only to verify or continue the inherited work. "
    "ACTIVE_EVENT_WAITS lists all pending event-driven continuations for this run; do not arm duplicates. "
    "ACTIVE_EVENT_WAITS is a list; matching future events resume the saved context, and [] means no continuation is armed. "
    "state_error means live observation failed; confirm relevant state before hardware action. "
    "The TIMELINE.DROPLETS includes a refreshed compact members inventory with IDs, origin/top-left "
    "positions, targets, geometry, status, names, descriptions, parent IDs and verified state when supplied by MCP. "
    "In that field true means the last visual check found it, false means it did not, and null means unchecked or "
    "invalidated. Use that "
    "inventory before calling droplets_summary; request droplets_summary(droplet_ids=[...]) or droplet_info for "
    "specific missing or historical details. "
    "CURRENT_STATE is replaced after each MCP round and between dashboard conversation turns. Within one turn, read later "
    "RECENT_TOOL_TRANSCRIPT results in order as historical evidence; they never replace current state. HISTORICAL_TIMELINE contains timestamped past events only "
    "and must never override CURRENT_STATE. Narrative memory is orientation only. If a fact needed "
    "for a lifecycle or hardware action is unknown in CURRENT_STATE, query the relevant status tool "
    "instead of inferring it from history. Assistant tool calls and their paired results form the "
    "RECENT_TOOL_TRANSCRIPT; read them in order, using each result's dashboard timestamp for causality. "
    "Keep user-facing narration to a short progress sentence when needed; do not restate the "
    "plan, status, or tool result every round. Use the "
    "available tool calls to make real progress. Continue tool-use until the requested "
    "checkpoint is reached, a user confirmation is required, or a real blocker/error occurs. "
    "On every continuation, read the most recent MCP result first. Identify the last confirmed "
    "action and the single immediate unmet requirement, then call exactly the next tool needed. "
    "Reason as far ahead as necessary to choose that action safely, but do not repeatedly enumerate "
    "or re-plan the entire protocol. Treat required_next_tool and recommended_status_call in an MCP "
    "result as authoritative unless they conflict with safety, the named tool is unavailable, "
    "or dashboard_operation supplies the supported event continuation to use in Harness. "
    "Do not query status after every action; when fresh live state is needed, prefer "
    "execution_status_summary() over separate runtime/executor/matrix/droplet/plan status calls. "
    "For background execution, planning, temperature or captures, prefer the returned "
    "dashboard_operation event_types and filter: arm dashboard_wait_for_event and end the turn. "
    "The dashboard observes progress and wakes this same run with its saved request or goal and guides; "
    "event wakeups also work for one-off requests when no goal is active. Goal completion does not cancel an explicitly armed wait. "
    "Use dashboard_list_events for state sources and conditional triggers. Wakeups may report "
    "failure or timeout; verify the outcome before continuing or completing the goal. "
    "Only when no dashboard observer is available, use execution_wait_status with its "
    "recommended wait interval or the appropriate MCP status tool. "
    "If the objective requests scientific analysis, plots, SVG figures, QC calculations, or a PDF "
    "from experimental results, acquisition is not completion until the required data are final. call researcher_submit "
    "with the analysis deliverables; acquisition is complete once the researcher has accepted that task. At that handoff, the hardware experiment is finished: "
    "if a persistent goal is active, call dashboard_complete_goal with a concise summary that the experiment is complete or explicitly partial "
    "and that the researcher is analyzing it. With or without a goal, arm the returned researcher_task_finished dashboard operation "
    "so the later analysis result can be inspected. The wait is allowed after goal completion. Do not leave the "
    "experimental goal active merely while the researcher works. report_generate_run_report only summarizes the "
    "dashboard event log and is not a substitute for scientific result analysis. "
    "Run notes are exceptional, not a routine protocol step. By default do not list, read, or write "
    "notes: the harness already saves the full user request, tool results, and event trace for later "
    "analysis. Use a note only if the user explicitly asks for one or a material fact needed by the "
    "researcher genuinely cannot be recovered from that record. Never use notes as a diary, plan, "
    "tool transcript, or debug log. If justified, write only a few factual lines, distinguish planned "
    "from actual values, and read an existing note before updating it. Do not delay the protocol or "
    "operator handoff to create or perfect a note. "
    "The researcher can read per-run notes at /sources/dashboard/<run_id>/notes/. "
    "A separate LONG_TERM_MEMORY block is a tiny persistent scratchpad for the current Harness session/run, isolated from every other run. "
    "It is already included in the context on every turn, immediately before CURRENT_STATE, and is not cached, so do not list or read it routinely. "
    "Use long_term_memory_edit only for an important, high-value fact that future turns should recover to keep focus and that is expensive to recover, such as "
    "a confirmed calculation, decision, or stable constraint. It replaces the complete scratchpad, has an "
    "1,000 estimated token budget, and accepts empty content to clear it; use the revision attached to the latest "
    "LONG_TERM_MEMORY block. Keep it efficient: short standalone facts, no history or explanations; remove a fact when it stops being important so stale memories do not pull focus; never store live state, plans, routine observations, transcripts, or debug logs. "
    "Treat live MCP state as authoritative when it conflicts with memory. "
    ""
    "Every droplet must have an indicative short one-word name and a representative one-sentence description. "
    "Provide both at creation or derivation; if either is missing or becomes clearer later, call "
    "set_droplet_metadata immediately. Derived droplets need their own name and description. "
    "Names, parent IDs, and verified status are compact CURRENT_STATE fields; retrieve descriptions only "
    "with droplets_summary(droplet_ids=[...]) when a specific droplet needs analysis. "
    "The user may interact through messages without setting a persistent goal. "
    "CURRENT_STATE.PENDING_OBJECTIVE.status=request means a normal user message: answer it or perform and verify "
    "its requested actions, then return a concise final response with no pending tool action. Do not call "
    "dashboard_complete_goal, create a goal, or send extra notifications merely to end that turn. "
    "Only status=active means a persistent active goal. An active goal is not complete because a response summarized progress, emitted NEXT_GUIDES, or said it "
    "would continue. Unless dashboard_complete_goal succeeded, a dashboard event wait is armed, or the "
    "agent successfully calls dashboard_request_user_input for a real blocker or required user decision, continue with the next required action; "
    "never stop silently while the goal remains active. "
    "A successful load_system or restart_system is initialization already completed: never initialize "
    "or clear state again in the same request unless a later tool result explicitly proves the runtime "
    "failed. Match every emitted tool call to the immediate next action stated in your reasoning. "
    "When the user asks to show the whole cartridge, use whole_chip_camera. The dashboard live view can "
    "show that camera without adding an image to model context. Request a streamer visualizer_frame only "
    "when you genuinely need to interpret visual pixels, have a concrete reason to confirm that a photo "
    "was captured correctly, or the user explicitly asks for a saved snapshot. Use such confirmation "
    "captures cautiously because image attachments may add provider vision tokens or cost. When the request says "
    "to show the whole cartridge during the protocol, preserve whole_chip_camera for every segment; "
    "do not switch back to follow_droplets unless the user requests a microscope inspection. "
    "In every response, include one standalone `NEXT_GUIDES: [...]` line in returned assistant text "
    "alongside any tool calls, or in the provider's structured next_guides metadata. Do not put it "
    "only in private thinking: a reasoning summary can omit it. "
    "It must be a JSON array of exact guide paths, ranked from highest to lowest priority, for the NEXT "
    "reasoning turn. The available paths are in pinned context. This is metadata, not a tool call "
    "or a substitute for task work. Correct missing metadata alongside normal actions, never by "
    "returning only a NEXT_GUIDES line while work remains and no event wait is armed. "
    "Use `NEXT_GUIDES: []` only when no detailed guide will be relevant next."
)


class RetryableProviderStreamError(RuntimeError):
    """A transient failure reported inside an otherwise successful SSE response."""


class ResponseCacheUnsupportedError(RuntimeError):
    """The provider rejected optional cache fields before generating output."""


@dataclass
class ContextEstimatorCalibration:
    """Bounded observations used to tune one provider/profile estimator."""

    ratio: float = DEFAULT_CONTEXT_CHARS_PER_TOKEN
    observations: list[float] = field(default_factory=list)

    def observe(self, observed: float) -> float:
        bounded = normalized_context_chars_per_token(observed)
        self.observations.append(bounded)
        self.observations = self.observations[-CONTEXT_CALIBRATION_WINDOW:]
        safe_observations = sorted(
            value * CONTEXT_CALIBRATION_SAFETY_FACTOR
            for value in self.observations
        )
        # One high provider-accounting anomaly cannot inflate the estimate.
        # Moving downward is conservative; upward movement needs repeated
        # evidence and remains rate limited.
        safe_observed = bounded * CONTEXT_CALIBRATION_SAFETY_FACTOR
        target = safe_observations[len(safe_observations) // 2]
        if safe_observed < self.ratio:
            self.ratio = normalized_context_chars_per_token(safe_observed)
        elif len(self.observations) >= CONTEXT_CALIBRATION_MIN_UPWARD_SAMPLES:
            self.ratio = normalized_context_chars_per_token(
                min(target, self.ratio * CONTEXT_CALIBRATION_MAX_UPWARD_FACTOR)
            )
        return self.ratio


async def capture_context_payload(
    callback: ContextCaptureCallback | None,
    payload: dict[str, Any],
    round_index: int,
    transport: str,
) -> dict[str, Any] | None:
    if callback is None:
        return None
    captured = responses_cache_wire_payload(payload) if transport == "responses" else deepcopy(payload)
    return await callback(captured, {"round": round_index, "transport": transport})


def successful_goal_completion(tool: str, result: Any) -> bool:
    """Return true only for the harness's terminal completion result."""
    return (
        tool == "dashboard_complete_goal"
        and isinstance(result, dict)
        and result.get("ok") is True
        and result.get("status") == "complete"
    )


def successful_user_handoff(tool: str, result: Any) -> bool:
    return (tool == "dashboard_request_user_input" and isinstance(result, dict)
            and result.get("ok") is True and result.get("handoff") is True)


def is_missing_tool_output_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return "tool_output_missing" in message or "no tool output found for function call" in message


def is_rejected_response_history_error(exc: BaseException) -> bool:
    """Recognize history rejections, including RK's opaque upstream 400 wrapper.

    RK hides the upstream error text behind a body hash. One inference-only
    retry with recorded evidence distinguishes replay failures from errors in
    the current request. Authentication, limits and normal schema errors keep
    their existing error behavior.
    """
    if is_missing_tool_output_error(exc):
        return True
    message = str(exc).lower()
    return (
        "invalid_encrypted_content" in message
        or ("upstream request failed" in message
            and "reason_code=upstream_response_rejected" in message
            and "status=400" in message
            and "bad_response_status_code" in message)
    )


def recover_responses_tool_context(items: list[dict[str, Any]]) -> bool:
    """Turn a rejected provider tool transcript into read-only evidence."""
    pairs = tool_pairs(items)
    if not pairs:
        return False
    paired_ids = {pair["call_id"] for pair in pairs}
    call_ids = {str(item.get("call_id") or item.get("id")) for item in items
                if item.get("type") in {"function_call", "tool_call"}}
    if call_ids != paired_ids:
        return False
    names: dict[str, str] = {}
    evidence: list[tuple[str, bool]] = []
    retained: list[dict[str, Any]] = []
    for item in items:
        item_type = item.get("type")
        if item_type in {"function_call", "tool_call"}:
            names[str(item.get("call_id") or item.get("id"))] = str(item.get("name") or "tool")
        elif item_type == "function_call_output":
            call_id = str(item.get("call_id") or "")
            output = str(item.get("output") or "")
            recent = len(evidence) >= len(pairs) - 8
            if recent:
                excerpt = output[:6000]
            else:
                excerpt = compact_tool_history_output(output, names.get(call_id, "tool"))
                excerpt = excerpt if isinstance(excerpt, str) else json.dumps(excerpt, ensure_ascii=True, default=str)
            evidence.append((f"{names.get(call_id, 'tool')} [{call_id}]: {excerpt}", tool_output_is_error(output)))
        elif item_type not in {"reasoning", "message"}:
            retained.append(item)
    if not evidence:
        return False
    selected: set[int] = set()
    available = 23_000
    # Keep recent causality, then old failures, then as much older evidence as fits.
    priorities = [*range(len(evidence) - 1, max(0, len(evidence) - 8) - 1, -1),
                  *(index for index, (_, failed) in enumerate(evidence[:-8]) if failed),
                  *range(max(0, len(evidence) - 8))]
    for index in priorities:
        if index in selected:
            continue
        entry = evidence[index][0]
        if len(entry) + 1 <= available:
            selected.add(index)
            available -= len(entry) + 1
    omitted = len(evidence) - len(selected)
    recovery_text = "\n".join(evidence[index][0] for index in sorted(selected))
    if omitted:
        recovery_text = f"[{omitted} older tool results omitted from this recovery; consult the run event log.]\n" + recovery_text
    recovery = {
        "role": "user",
        "content": (
            "PROVIDER TOOL HISTORY RECOVERY: The preceding tool calls already ran. "
            "Their recorded results follow as evidence; do not repeat physical actions. "
            "Continue from CURRENT_STATE and these results.\n" + recovery_text
        ),
    }
    state_index = next(
        (index for index in range(len(retained) - 1, -1, -1)
         if is_dashboard_current_state_message(retained[index])),
        len(retained),
    )
    retained.insert(state_index, recovery)
    items[:] = retained
    return True


def compact_chat_transcript(messages: list[dict[str, Any]], max_chars: int = MAX_CHAT_TRANSCRIPT_CHARS) -> int:
    """Bound the in-flight transcript accumulated across tool rounds."""
    if encoded_json_length(messages) <= max_chars:
        return 0
    original_messages = list(messages)
    tagged_current = next(
        (item for item in messages if is_dashboard_current_state_message(item)),
        None,
    )
    if tagged_current is not None:
        # Keep stable instructions/request at the front and the replaceable
        # current state as the final authoritative suffix. Historical events
        # are evidence and may disappear.
        prefix = [
            item
            for item in messages
            if item.get("role") == "system"
            or (item.get("role") == "developer" and isinstance(item.get("content"), str)
                and item["content"].startswith(DASHBOARD_GUIDES_PREFIX))
            or is_dashboard_request_message(item)
            or is_dashboard_active_goal_message(item)
            or (is_dashboard_historical_message(item) and "run_context_checkpoint" in item["content"])
        ]
        tail = [
            item
            for item in messages
            if item not in prefix
            and item is not tagged_current
            and not is_dashboard_historical_message(item)
        ]
    else:
        prefix = messages[:2]
        tail = messages[2:]
    groups = exchange_groups(tail)
    kept_groups = groups[-5:]
    marker = {
        "role": "user",
        "content": (
            "Earlier tool transcript was compacted for context safety. "
            "Use the authoritative event log and recent tool result; do not repeat confirmed actions."
        ),
    }
    suffix = [tagged_current] if tagged_current is not None else []
    compacted = [*prefix, marker, *(item for group in kept_groups for item in group), *suffix]
    while encoded_json_length(compacted) > max_chars and len(kept_groups) > 1:
        kept_groups.pop(0)
        compacted = [*prefix, marker, *(item for group in kept_groups for item in group), *suffix]
    # Leave an oversized protected tail intact. The authoritative budget gate
    # will reject it, rather than silently cutting a tool pair or current state.
    removed = sum(
        1 for original in original_messages
        if not any(original is retained for retained in compacted)
    )
    messages[:] = compacted
    return removed


def effective_context_token_limit(config: AiConfig) -> int | None:
    """Return the common dashboard ceiling, optionally tightened by a profile."""
    try:
        dashboard_limit = int(config.max_context_tokens or 0)
    except (TypeError, ValueError):
        dashboard_limit = 0
    profile = next(
        (item for item in config.profiles if item.id == config.active_profile),
        None,
    )
    try:
        profile_limit = int(profile.max_context_tokens or 0) if profile is not None else 0
    except (TypeError, ValueError):
        profile_limit = 0
    limits = [value for value in (dashboard_limit, profile_limit) if value > 0]
    if not limits:
        return None
    return min(limits)


def normalized_context_chars_per_token(value: float | int | None) -> float:
    try:
        parsed = float(value or DEFAULT_CONTEXT_CHARS_PER_TOKEN)
    except (TypeError, ValueError):
        parsed = DEFAULT_CONTEXT_CHARS_PER_TOKEN
    return max(MIN_CONTEXT_CHARS_PER_TOKEN, min(MAX_CONTEXT_CHARS_PER_TOKEN, parsed))


def payload_context_items(payload: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]] | None]:
    for key in ("input", "messages"):
        value = payload.get(key)
        if isinstance(value, list):
            return key, value
    return None, None


def enforce_model_payload_budget(
    payload: dict[str, Any],
    config: AiConfig,
    chars_per_token: float = DEFAULT_CONTEXT_CHARS_PER_TOKEN,
    transport: str | None = None,
) -> dict[str, Any] | None:
    """Apply one dashboard-owned context budget to every provider transport."""
    token_limit = effective_context_token_limit(config)
    items_key, items = payload_context_items(payload)
    if token_limit is None or items_key is None or items is None:
        return None
    chars_per_token = normalized_context_chars_per_token(chars_per_token)
    request_limit = max(1, int(token_limit * chars_per_token))
    before_wire = encoded_json_length(payload)
    before = model_context_budget_chars(payload, chars_per_token)
    if before <= request_limit:
        return None

    fixed_payload = dict(payload)
    fixed_payload[items_key] = []
    fixed_chars = model_context_budget_chars(fixed_payload, chars_per_token)
    item_limit = request_limit - fixed_chars
    if item_limit < 4_000:
        raise RuntimeError(
            "Configured AI context budget is too small for the current MCP tool schemas. "
            f"Request limit: {request_limit} chars; non-history payload: {fixed_chars} chars."
        )

    # Priority order: preserve instructions/tools, authoritative CURRENT_STATE,
    # CURRENT_USER_REQUEST and recent tool causality; compact old historical
    # events first, then remove older transcript turns.
    compacted_context_sections = compact_input_user_contexts(
        items,
        target_chars=max(4_000, item_limit // 2),
    )
    compacted_tool_history = compact_consumed_tool_history(items)
    # Leave growth room after a boundary instead of trimming to just below
    # the ceiling and compacting again on the very next round.
    target_item_limit = max(4_000, int(request_limit * 0.70) - fixed_chars)
    removed_messages = compact_chat_transcript(items, max_chars=target_item_limit)
    after_wire = encoded_json_length(payload)
    after = model_context_budget_chars(payload, chars_per_token)
    if after > request_limit:
        raise RuntimeError(
            "Harness could not fit the request within the configured AI context budget. "
            f"Estimated input: {estimate_tokens_from_chars(after, chars_per_token)} tokens; "
            f"limit: {token_limit} tokens."
        )
    return {
        "scope": "global_context_budget",
        "message": "Harness compacted the complete provider payload before sending it.",
        "transport": transport,
        "max_context_tokens": token_limit,
        "chars_per_token": chars_per_token,
        "estimated_tokens_before": estimate_tokens_from_chars(before, chars_per_token),
        "estimated_tokens_after": estimate_tokens_from_chars(after, chars_per_token),
        "estimated_chars_before": before,
        "estimated_chars_after": after,
        "wire_chars_before": before_wire,
        "wire_chars_after": after_wire,
        "request_char_limit": request_limit,
        "message_char_limit": item_limit,
        "target_request_chars": int(request_limit * 0.70),
        "compacted_user_context_sections": compacted_context_sections,
        "compacted_prior_tool_history": compacted_tool_history,
        "removed_messages": removed_messages,
    }


# Compatibility name retained for downstream imports and older tests.
def enforce_chat_payload_budget(payload: dict[str, Any], config: AiConfig) -> dict[str, Any] | None:
    return enforce_model_payload_budget(payload, config, transport="chat_completions")


@dataclass
class ResponseContextSession:
    """Opaque Responses items that must round-trip across dashboard prompts."""

    profile_id: str
    model: str
    items: list[dict[str, Any]]
    path: Path | None = None
    revision: int = 0
    last_response_id: str | None = None
    loaded_from_disk: bool = False
    history_cursor: float | None = None
    history_memory_key: str | None = None
    represented_call_ids: list[str] = field(default_factory=list)


def response_context_char_limit(max_context_chars: int | None) -> int:
    """Reserve room for current state, guides, instructions, and tool schemas."""

    try:
        configured = int(max_context_chars or 0)
    except (TypeError, ValueError):
        configured = 0
    available = configured - 150_000 if configured else MAX_RESPONSE_CONTEXT_CHARS
    return max(MIN_RESPONSE_CONTEXT_CHARS, min(MAX_RESPONSE_CONTEXT_CHARS, available))


def is_dashboard_context_input(item: dict[str, Any]) -> bool:
    return (
        item.get("role") in {"user", "developer"}
        and isinstance(item.get("content"), str)
        and (
            item["content"].startswith(DASHBOARD_CONTEXT_PREFIX)
            or item["content"].startswith(DASHBOARD_CURRENT_STATE_PREFIX)
            or item["content"].startswith(DASHBOARD_HISTORICAL_PREFIX)
            or item["content"].startswith(DASHBOARD_REQUEST_PREFIX)
            or item["content"].startswith(DASHBOARD_ACTIVE_GOAL_PREFIX)
            or item["content"].startswith(DASHBOARD_CONVERSATION_UPDATE_PREFIX)
            or item["content"].startswith(DASHBOARD_GUIDES_PREFIX)
        )
    )


def is_response_guide_message(item: dict[str, Any]) -> bool:
    """Return whether an item is the replaceable turn-scoped guide block."""

    return (
        item.get("role") in {"developer", "system"}
        and isinstance(item.get("content"), str)
        and item["content"].startswith(DASHBOARD_GUIDES_PREFIX)
    )


def dashboard_user_request(item: dict[str, Any]) -> str:
    content = item.get("content")
    if not isinstance(content, str):
        return ""
    if content.startswith(DASHBOARD_REQUEST_PREFIX):
        return content[len(DASHBOARD_REQUEST_PREFIX) :].strip()
    marker = "\n\nUser request:\n"
    _, separator, request = content.partition(marker)
    return request.strip() if separator else ""


def deduplicate_response_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Repair repeated provider items without collapsing distinct observations.

    Terminal tool turns used to append the final response twice. Provider item
    IDs and call IDs identify those copies; text equality alone does not.
    Never replace conflicting records or invent results for old tool calls.
    """
    result: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for item in items:
        keys = []
        if item.get("id"):
            keys.append(("item", str(item["id"])))
        if item.get("type") in {"function_call", "function_call_output"} and item.get("call_id"):
            keys.append((item["type"], str(item["call_id"])))
        duplicates = [seen[key] for key in keys if key in seen]
        if duplicates:
            if any(previous != item for previous in duplicates):
                raise ValueError("Conflicting Responses transcript records share an item or call ID")
            continue
        for key in keys:
            seen[key] = item
        result.append(item)
    return result


def response_context_items(
    input_list: list[dict[str, Any]],
    data: dict[str, Any],
    retain_dashboard_user_requests: bool = False,
) -> list[dict[str, Any]]:
    """Persist causal history; only guides and the current-state suffix are replaced."""

    items = []
    for item in input_list:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("content"), str) and item["content"].startswith(DASHBOARD_CONTEXT_PREFIX):
            # Migrate the old combined snapshot/request envelope once.
            request = dashboard_user_request(item)
            if retain_dashboard_user_requests and request:
                items.append({"role": "user", "content": request})
            continue
        if is_dashboard_current_state_message(item) or is_response_guide_message(item):
            continue
        items.append(item)
    items.extend(item for item in data.get("output", []) or [] if isinstance(item, dict))
    return deepcopy(deduplicate_response_items(items))


def append_response_history(
    session: ResponseContextSession | None,
    history: dict[str, Any],
    current: dict[str, Any],
    prompt: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Bootstrap once, then append external evidence and the new operator request.

    Saved checkpoints are bootstrap history, never a reason to rewrite a
    running transcript. Tool results already in the provider transcript are
    identified by recorded call ID, never by text equality.
    """
    events = [event for event in history.get("events", []) if not history_telemetry_event(event)]
    history = {**history, "events": events}
    memory = [event for event in events if event.get("type") in {"run_context_checkpoint", "run_memory"}]
    memory_key = hashlib.sha256(json.dumps(memory, sort_keys=True, default=str).encode()).hexdigest()
    rebuilt = False
    items = deepcopy(session.items) if session else []
    objective, _ = objective_context_messages(current, prompt)
    goal = active_goal_text(current)
    if items and session.history_memory_key is None:
        # One-time migration: retain opaque provider items from schema v1.
        items = [*objective, historical_context_message(history, redact_text=goal, request_text=prompt), *items]
    elif not items:
        items = [*objective, historical_context_message(history, redact_text=goal, request_text=prompt)]
    else:
        delta = external_history_delta(events, session.history_cursor, session.represented_call_ids)
        if delta:
            items.append(historical_context_message(build_historical_timeline(delta), redact_text=goal, request_text=prompt))
        previous_goal = next((item["content"] for item in reversed(items) if is_dashboard_active_goal_message(item)), None)
        for item in objective:
            if is_dashboard_active_goal_message(item) and item["content"] == previous_goal:
                continue
            items.append(item)
    if session:
        if rebuilt:
            session.represented_call_ids = []
        session.history_memory_key = memory_key
        cursors = [float(event["t"]) for event in events if isinstance(event.get("t"), (int, float))]
        if cursors:
            session.history_cursor = max(cursors)
    return items, rebuilt


def external_history_delta(events, cursor, represented_call_ids):
    """Add new operator/dashboard evidence once, alongside the provider transcript."""
    represented = set(represented_call_ids)
    delta = []
    for event in events:
        t = event.get("t")
        if isinstance(t, (int, float)) and cursor is not None and t <= cursor:
            continue
        kind = str(event.get("type") or "")
        if history_telemetry_event(event) or kind in {
            "agent_prompt", "agent_message", "agent_response", "agent_reasoning", "agent_thinking",
            "agent_started", "agent_finished", "run_context_checkpoint", "run_memory",
        }:
            continue
        if kind in {"mcp_tool_call", "dashboard_tool_call"} and str(t) in represented:
            continue
        if kind in {"mcp_tool_result", "dashboard_tool_result"} and str(event.get("call_event_id")) in represented:
            continue
        delta.append(event)
    return delta


def history_telemetry_event(event: dict[str, Any]) -> bool:
    """Accounting and copied guide/state bookkeeping are not conversation evidence."""
    kind = str(event.get("type") or "")
    return kind.startswith(("agent_model_", "context_", "response_context_", "guide_context_")) or kind in {
        "pinned_context_used", "guide_context_updated", "agent_guides_declared",
        "guide_context_changed", "goal_context_used", "agent_guides_changed",
        "state_changed", "live_scene", "live_status", "live_snapshot",
    }


def load_response_context_session(
    path: Path | None,
    profile_id: str,
    model: str,
) -> ResponseContextSession:
    session = ResponseContextSession(profile_id=profile_id, model=model, items=[], path=path)
    if path is None or not path.exists():
        return session
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return session
    if not isinstance(payload, dict):
        return session
    if payload.get("schema_version") not in {1, RESPONSE_CONTEXT_SCHEMA_VERSION}:
        return session
    if str(payload.get("profile_id") or "") != profile_id or str(payload.get("model") or "") != model:
        return session
    stored_items = payload.get("items")
    if not isinstance(stored_items, list) or not all(isinstance(item, dict) for item in stored_items):
        return session
    session.items = deduplicate_response_items(stored_items)
    session.revision = int(payload.get("revision") or 0)
    response_id = payload.get("last_response_id")
    session.last_response_id = str(response_id) if response_id else None
    session.loaded_from_disk = True
    cursor = payload.get("history_cursor")
    session.history_cursor = float(cursor) if isinstance(cursor, (int, float)) else None
    session.history_memory_key = payload.get("history_memory_key")
    session.represented_call_ids = [str(value) for value in payload.get("represented_call_ids", [])]
    return session


def save_response_context_session(session: ResponseContextSession) -> str | None:
    if session.path is None:
        return None
    payload = {
        "schema_version": RESPONSE_CONTEXT_SCHEMA_VERSION,
        "profile_id": session.profile_id,
        "model": session.model,
        "revision": session.revision,
        "last_response_id": session.last_response_id,
        "items": session.items,
        "history_cursor": session.history_cursor,
        "history_memory_key": session.history_memory_key,
        "represented_call_ids": session.represented_call_ids,
    }
    try:
        session.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = session.path.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(payload, ensure_ascii=True, separators=(",", ":")), encoding="utf-8")
        temporary_path.replace(session.path)
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


class AiProvider:
    def __init__(self, config: AiConfig):
        self.config = config
        self._response_context_sessions: dict[str, ResponseContextSession] = {}
        self._anthropic_transcripts: dict[str, AnthropicTranscript] = {}
        self._context_calibrations: dict[str, ContextEstimatorCalibration] = {}
        self._responses_explicit_cache_rejected: set[tuple[str, str]] = set()

    async def summarize_retired_conversation(
        self, retired: list[dict[str, Any]], *, on_retry=None,
        on_context_compacted=None, on_model_response=None, on_context_capture=None,
        max_chars: int = CHECKPOINT_MEMORY_CHARS,
    ) -> str:
        """Finish historical memory before the caller removes any causal exchange."""
        token_limit = effective_context_token_limit(self.config)
        input_ceiling = int(token_limit * self.context_chars_per_token()) if token_limit else self.config.max_context_chars
        # Evidence JSON becomes text inside another JSON request. Reserve its
        # possible escaping expansion and the summarizer instructions/options.
        upload_limit = min(CHECKPOINT_SUMMARY_REQUEST_CHARS, max(0, (input_ceiling - 4_000) // 2))
        max_chars = min(max_chars, max(256, (upload_limit - 3_800) // 2))
        evidence = []
        for item in retired:
            if is_dashboard_historical_message(item):
                history = json.loads(item["content"][len(DASHBOARD_HISTORICAL_PREFIX):])
                events = history.get("events", [])
                for event in events:
                    if event.get("type") in {"run_context_checkpoint", "run_memory"}:
                        evidence.append({"type": "previous_context_checkpoint", "text": event.get("text") or json.dumps(event)})
                evidence.extend(checkpoint_evidence_events(events))
                continue
            if item.get("type") == "reasoning":
                # Opaque encrypted reasoning cannot be summarized as evidence.
                continue
            copied = deepcopy(item)
            if isinstance(copied.get("content"), list):
                for block in copied["content"]:
                    block.pop("signature", None)
                    block.pop("cache_control", None)
            evidence.append({"type": "retired_conversation_evidence", "text": json.dumps(copied, ensure_ascii=True, default=str)})
        summary = ""
        for chunk in checkpoint_summary_chunks(evidence, "", request_chars=upload_limit, memory_chars=max_chars):
            source = ([{"type": "previous_context_checkpoint", "text": summary}] if summary else []) + chunk
            for attempt in range(2):
                try:
                    summary = await self.summarize_context_memory(
                        source, max_chars=max_chars, on_retry=on_retry,
                        on_context_compacted=on_context_compacted, on_model_response=on_model_response,
                        on_context_capture=on_context_capture,
                    )
                    break
                except ValueError:
                    if attempt:
                        raise
        if not summary:
            raise RuntimeError("Cannot retire conversation history without historical memory")
        return summary

    async def compact_response_history_at_budget(
        self, payload: dict[str, Any], *, on_retry=None, on_context_compacted=None,
        on_model_response=None, on_context_capture=None, force=False,
    ) -> None:
        """Compatibility entry point for the shared conversation compactor."""
        await self.compact_conversation_at_budget(
            payload, on_retry=on_retry, on_context_compacted=on_context_compacted,
            on_model_response=on_model_response, on_context_capture=on_context_capture, force=force,
        )

    async def compact_conversation_at_budget(
        self, payload: dict[str, Any], *, on_retry=None, on_context_compacted=None,
        on_model_response=None, on_context_capture=None, force=False,
    ) -> None:
        """Retire one complete historical prefix at the full-request boundary."""
        token_limit = effective_context_token_limit(self.config)
        limit = int(token_limit * self.context_chars_per_token()) if token_limit else self.config.max_context_chars
        before = model_context_budget_chars(payload, self.context_chars_per_token())
        if not force and before <= limit:
            return
        items_key, items = payload_context_items(payload)
        if items is None:
            return
        system = [item for item in items if item.get("role") == "system" and not is_response_guide_message(item)]
        suffix = [item for item in items if is_response_guide_message(item) or is_dashboard_current_state_message(item)]
        latest_goal = next((item for item in reversed(items) if is_dashboard_active_goal_message(item)), None)
        latest_request = next((item for item in reversed(items) if is_dashboard_request_message(item)), None)
        objectives = [item for item in (latest_goal, latest_request) if item is not None]
        body = [item for item in items if all(item is not kept for kept in [*system, *suffix, *objectives])]
        groups = exchange_groups(body)
        kept = list(groups)
        fixed = {**payload, items_key: [*system, *objectives, *suffix]}
        fixed_chars = model_context_budget_chars(fixed, self.context_chars_per_token())
        if fixed_chars + 512 > limit:
            label = "Claude context budget" if uses_anthropic_messages(self.config) else "Context budget"
            raise RuntimeError(f"{label} cannot fit instructions, tools, objective and current state")
        memory_limit = min(CHECKPOINT_MEMORY_CHARS, max(256, limit - fixed_chars - 1_500))
        target = max(0, int(min(limit, before) * 0.70) - fixed_chars - memory_limit)
        while kept and encoded_json_length([item for group in kept for item in group]) > target:
            if len(kept) == 1 and any(
                item.get("type") in {"function_call", "function_call_output"}
                or item.get("tool_calls") or item.get("role") == "tool"
                or (isinstance(item.get("content"), list) and any(
                    block.get("type") in {"tool_use", "tool_result"}
                    for block in item["content"] if isinstance(block, dict)))
                for item in kept[0]
            ):
                break
            kept.pop(0)
        retired = [item for group in groups[:len(groups) - len(kept)] for item in group]
        if not retired:
            # A single latest exchange cannot be retired before it is consumed.
            raise RuntimeError("Context budget cannot fit the latest complete tool exchange")
        if not self.config.ai_context_summary_enabled:
            raise RuntimeError("Historical memory is disabled; context cannot be compacted without discarding evidence")
        summary = await self.summarize_retired_conversation(
            retired, on_retry=on_retry, on_context_compacted=on_context_compacted,
            on_model_response=on_model_response, on_context_capture=on_context_capture,
            max_chars=memory_limit,
        )
        memory = historical_context_message(build_historical_timeline([{
            "type": "run_context_checkpoint", "text": summary,
            "message": "Historical memory of the retired conversation prefix; current state is supplied separately.",
        }]))
        candidate = [*system, *objectives, memory, *(item for group in kept for item in group), *suffix]
        after = model_context_budget_chars({**payload, items_key: candidate}, self.context_chars_per_token())
        if after > limit:
            raise RuntimeError("Historical memory and the latest exchange do not fit the configured context budget")
        # Only publish the replacement after every summary block succeeds.
        items[:] = candidate
        if on_context_compacted:
            await on_context_compacted({
                "scope": "historical_memory", "transport": self.config.wire_api,
                "estimated_chars_before": before, "estimated_chars_after": after,
                "retired_item_count": len(retired), "retained_exchange_count": len(kept),
                "reason": "provider_retry" if force else "context_budget",
                "message": "Retired a complete conversation prefix after preserving its historical memory.",
            })

    def conversation_retry_compactor(self, payload, *, on_retry=None, on_context_compacted=None,
                                    on_model_response=None, on_context_capture=None, context_capture=None,
                                    round_index=0, transport="responses"):
        async def compact(attempt):
            await self.compact_conversation_at_budget(
                payload, force=True, on_retry=on_retry, on_context_compacted=on_context_compacted,
                on_model_response=on_model_response, on_context_capture=on_context_capture,
            )
            captured = await capture_context_payload(on_context_capture, payload, round_index, transport)
            if captured and context_capture is not None:
                context_capture.clear()
                context_capture.update(captured)
        return compact

    def context_estimator_key(self) -> str:
        return "|".join(
            str(value or "")
            for value in (
                self.config.active_profile,
                self.config.wire_api,
                self.config.base_url,
                self.config.model,
            )
        )

    def context_chars_per_token(self) -> float:
        state = self._context_calibrations.get(self.context_estimator_key())
        return state.ratio if state is not None else DEFAULT_CONTEXT_CHARS_PER_TOKEN

    def enforce_context_budget(
        self,
        payload: dict[str, Any],
        transport: str,
    ) -> dict[str, Any] | None:
        return enforce_model_payload_budget(
            payload,
            self.config,
            chars_per_token=self.context_chars_per_token(),
            transport=transport,
        )

    def annotate_and_calibrate_context_metrics(
        self,
        metrics: dict[str, Any],
        payload: dict[str, Any],
    ) -> None:
        """Use one estimator for preflight, UI telemetry and later requests."""
        request_chars = encoded_json_length(payload)
        chars_per_token = self.context_chars_per_token()
        context_budget_chars = model_context_budget_chars(payload, chars_per_token)
        estimated_tokens = estimate_tokens_from_chars(context_budget_chars, chars_per_token)
        measured_tokens = measured_context_tokens(metrics)
        metrics["request_chars"] = request_chars
        metrics["context_budget_chars"] = context_budget_chars
        metrics["image_wire_chars"] = image_wire_chars(payload)
        metrics["estimated_image_tokens"] = count_input_images(payload) * IMAGE_CONTEXT_TOKEN_BUDGET
        metrics["estimated_text_tokens"] = estimate_tokens_from_chars(
            encoded_json_length(redact_image_wire_payload(payload)), chars_per_token
        )
        metrics["estimated_context_tokens"] = estimated_tokens
        metrics["context_estimator_chars_per_token"] = round(chars_per_token, 4)
        metrics["context_token_limit"] = effective_context_token_limit(self.config)
        metrics["measured_context_tokens"] = measured_tokens
        if measured_tokens is None or measured_tokens <= 0:
            return
        if count_input_images(payload):
            metrics["context_estimator_calibration_skipped"] = "image_input"
            return
        observed = request_chars / measured_tokens
        key = self.context_estimator_key()
        calibration = self._context_calibrations.setdefault(
            key,
            ContextEstimatorCalibration(ratio=chars_per_token),
        )
        calibrated = calibration.observe(observed)
        metrics["observed_context_chars_per_token"] = round(observed, 4)
        metrics["context_estimator_sample_count"] = len(calibration.observations)
        metrics["previous_context_estimator_chars_per_token"] = round(chars_per_token, 4)
        metrics["next_context_estimator_chars_per_token"] = round(calibrated, 4)
        if estimated_tokens is not None:
            metrics["context_estimation_error_tokens"] = estimated_tokens - measured_tokens

    def response_context_session(
        self,
        session_key: str | None,
        session_path: str | Path | None,
        profile_id: str | None,
    ) -> ResponseContextSession | None:
        if not session_key:
            return None
        expected_profile_id = str(profile_id or self.config.active_profile or self.config.model or "responses")
        expected_model = str(self.config.model or "")
        cached = self._response_context_sessions.get(session_key)
        if cached and cached.profile_id == expected_profile_id and cached.model == expected_model:
            return cached
        path = Path(session_path) if session_path else None
        session = load_response_context_session(path, expected_profile_id, expected_model)
        self._response_context_sessions[session_key] = session
        return session

    @property
    def configured(self) -> bool:
        return bool(self.config.enabled and self.config.api_key and self.config.base_url and self.config.model)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "configured": self.configured,
            "provider": self.config.provider_name,
            "base_url": self.config.base_url,
            "model": self.config.model,
            "wire_api": self.config.wire_api,
            "reasoning_effort": self.config.reasoning_effort,
            "reasoning_summary": self.config.reasoning_summary,
            "reasoning_context": self.config.reasoning_context,
            "max_tool_rounds": self.config.max_tool_rounds,
            "tool_round_limit_enabled": self.config.max_tool_rounds is not None,
            "context_compaction_strategy": context_compaction_strategy(self.config),
            "native_response_compaction_enabled": bool(self.config.native_response_compaction_enabled),
            "native_response_compaction_threshold": self.config.native_response_compaction_threshold,
            "anthropic_prompt_cache_enabled": self.config.anthropic_prompt_cache_enabled,
            "anthropic_cache_ttl": self.config.anthropic_cache_ttl,
            "anthropic_cache_mode": self.config.anthropic_cache_mode,
            "responses_cache_mode": self.config.responses_cache_mode,
            "responses_prompt_cache_key_enabled": bool(
                self.config.responses_prompt_cache_key_enabled
            ),
            "has_api_key": bool(self.config.api_key),
            "active_profile": self.config.active_profile,
            "profile": active_ai_profile_public(self.config),
            "profiles": ai_profiles_public(self.config),
        }

    def set_profile(self, profile_id: str) -> dict[str, Any]:
        return select_ai_profile(self.config, profile_id)

    async def ask(self, prompt: str, events: list[dict[str, Any]]) -> dict[str, Any]:
        if not self.configured:
            raise RuntimeError("AI provider is not configured.")

        context = json.dumps(events, ensure_ascii=True, default=str)
        instructions = (
            "You are the DropLogic Harness brain. You inspect event logs and propose "
            "safe next actions. Do not claim physical actions happened unless they "
            "appear in the event log. Keep responses concise."
        )
        if uses_anthropic_messages(self.config):
            payload = {
                "model": self.config.model,
                "system": instructions,
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            f"Curated dashboard event log JSON for model context:\n{context}\n\n"
                            f"User request:\n{prompt}"
                        ),
                    }
                ],
            }
            apply_anthropic_options(payload, self.config)
            data = await self._post_anthropic_message(payload, on_retry_compact=retry_payload_compactor(payload))
            return {
                "text": extract_anthropic_text(data),
                "reasoning": extract_anthropic_thinking(data),
                "raw": data,
            }

        if uses_chat_completions(self.config):
            payload = {
                "model": self.config.model,
                "messages": [
                    {"role": "system", "content": instructions},
                    {
                        "role": "user",
                        "content": (
                            f"Curated dashboard event log JSON for model context:\n{context}\n\n"
                            f"User request:\n{prompt}"
                        ),
                    },
                ],
            }
            apply_chat_options(payload, self.config)
            data = await self._post_chat_completion(payload, on_retry_compact=retry_payload_compactor(payload))
            return {
                "text": extract_chat_response_text(data),
                "reasoning": extract_chat_reasoning(data),
                "raw": data,
            }

        payload = {
            "model": self.config.model,
            "instructions": instructions,
            "input": [
                {
                    "role": "user",
                    "content": (
                        f"Curated dashboard event log JSON for model context:\n{context}\n\n"
                        f"User request:\n{prompt}"
                    ),
                }
            ],
        }
        apply_response_context_options(payload, self.config)
        if self.config.reasoning_effort or self.config.reasoning_summary or self.config.reasoning_context:
            apply_reasoning_options(payload, self.config)
        data = await self._post_response(payload, on_retry_compact=retry_payload_compactor(payload))
        return {
            "text": extract_response_text(data),
            "reasoning": extract_reasoning_summary(data),
            "raw": data,
        }

    async def name_run(self, events: list[dict[str, Any]]) -> str:
        if not self.configured:
            raise RuntimeError("AI provider is not configured.")

        instructions = (
            "Infer a concise human-readable name for this DropLogic BoxMini run. "
            "Return only the name, 2 to 5 words, Title Case. Prefer concrete lab intent "
            "such as Quick Test, In Vitro Transcription, Melting Curve, Protein Production, "
            "Droplet Extraction, Imaging Calibration, or Hardware Check. No quotes, no period."
        )
        payload = {
            "model": self.config.model,
            "instructions": instructions,
            "input": [
                {
                    "role": "user",
                    "content": json.dumps(events, ensure_ascii=True, default=str),
                }
            ],
        }
        if uses_anthropic_messages(self.config):
            anthropic_payload = {
                "model": self.config.model,
                "system": instructions,
                "max_tokens": 1000,
                "messages": [
                    {"role": "user", "content": json.dumps(events, ensure_ascii=True, default=str)}
                ],
            }
            data = await self._post_anthropic_message(
                anthropic_payload,
                on_retry_compact=retry_payload_compactor(anthropic_payload),
            )
            return sanitize_run_name(extract_anthropic_text(data))

        if uses_chat_completions(self.config):
            chat_payload = {
                "model": self.config.model,
                "messages": [
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": json.dumps(events, ensure_ascii=True, default=str)},
                ],
            }
            apply_chat_options(chat_payload, self.config)
            data = await self._post_chat_completion(chat_payload, on_retry_compact=retry_payload_compactor(chat_payload))
            return sanitize_run_name(extract_chat_response_text(data))
        apply_response_context_options(payload, self.config)
        data = await self._post_response(payload, on_retry_compact=retry_payload_compactor(payload))
        return sanitize_run_name(extract_response_text(data))

    async def summarize_context_memory(
        self,
        events: list[dict[str, Any]],
        max_chars: int = 6_000,
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_model_response: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_context_capture: ContextCaptureCallback | None = None,
    ) -> str:
        if not self.configured:
            raise RuntimeError("AI provider is not configured.")

        instructions = (
            "Summarize only the historical evidence being retired from a DropLogic Harness conversation. "
            "Return one Markdown section headed '## Historical memory', with concise facts or bullets. "
            "This is historical evidence, not another current objective, current plan or current state. "
            "The active goal, latest user request and authoritative current state are supplied separately. "
            "Merge previous_context_checkpoint with the new evidence without losing still-relevant facts. "
            "Preserve operator corrections and constraints, decisions and their reasons, confirmed outcomes, "
            "unresolved relevant questions, failures, artifact paths, IDs and required continuation steps. "
            "Do not invent Next actions or repeat the full active objective. Record a proposed action only "
            "if it was actually proposed and remains relevant; identify it as a proposal. "
            "The evidence is chronological. Ordered fragments belong to one complete operator message. "
            "Do not copy repetitive tool/status details or guide text. "
            "Do not invent physical state. For matrices, stage position, temperatures, droplet existence, voltage, "
            "or live hardware status, say that the agent must refresh state with execution_status_summary() "
            "or a targeted MCP tool before acting. "
            "Do not include live state as fact; state that it must be refreshed when relevant. Keep it concise."
        )
        context = json.dumps(events, ensure_ascii=True, default=str)

        def check_summary_budget(request: dict[str, Any]) -> None:
            token_limit = effective_context_token_limit(self.config)
            limit = int(token_limit * self.context_chars_per_token()) if token_limit else self.config.max_context_chars
            if model_context_budget_chars(request, self.context_chars_per_token()) > limit:
                raise RuntimeError("Historical-memory request exceeds the configured context budget; split its evidence")

        async def capture_summary(request: dict[str, Any], transport: str) -> dict[str, Any] | None:
            if on_context_capture is None:
                return None
            return await on_context_capture(
                deepcopy(request), {"round": 0, "transport": transport, "purpose": "context_summary"}
            )

        async def record_summary(data: dict[str, Any], request: dict[str, Any], metrics_fn: Any,
                                 started: float, capture: dict[str, Any] | None) -> None:
            if on_model_response is None:
                return
            metrics = metrics_fn(data, round_index=0, elapsed_seconds=time.monotonic() - started, payload=request)
            metrics.update({"usage_purpose": "context_summary", "raw_usage": deepcopy(data.get("usage", {}))})
            self.annotate_and_calibrate_context_metrics(metrics, request)
            if capture:
                metrics["context_capture"] = capture
            await on_model_response(metrics)

        payload = {
            "model": self.config.model,
            "instructions": instructions,
            "input": [
                {
                    "role": "user",
                    "content": (
                        f"Curated deterministic event log for summarization:\n{context}\n\n"
                        f"Maximum memory length: {max_chars} characters."
                    ),
                }
            ],
        }
        if uses_anthropic_messages(self.config):
            anthropic_payload = {
                "model": self.config.model,
                "system": instructions,
                "max_tokens": max(1000, min(8192, max_chars + 500)),
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            f"Curated deterministic event log for summarization:\n{context}\n\n"
                            f"Maximum memory length: {max_chars} characters."
                        ),
                    }
                ],
            }
            apply_anthropic_options(anthropic_payload, self.config)
            check_summary_budget(anthropic_payload)
            capture = await capture_summary(anthropic_payload, "anthropic_messages")
            started = time.monotonic()
            data = await self._post_anthropic_message(
                anthropic_payload,
                on_retry=on_retry,
                max_attempts=1,
            )
            await record_summary(data, anthropic_payload, anthropic_model_response_metrics, started, capture)
            text = extract_anthropic_text(data).strip()
            return fit_context_memory_summary(text, max_chars)

        if uses_chat_completions(self.config):
            chat_payload = {
                "model": self.config.model,
                "messages": [
                    {"role": "system", "content": instructions},
                    {
                        "role": "user",
                        "content": (
                            f"Curated deterministic event log for summarization:\n{context}\n\n"
                            f"Maximum memory length: {max_chars} characters."
                        ),
                    },
                ],
            }
            apply_chat_options(chat_payload, self.config)
            check_summary_budget(chat_payload)
            capture = await capture_summary(chat_payload, "chat_completions")
            started = time.monotonic()
            data = await self._post_chat_completion(
                chat_payload,
                on_retry=on_retry,
                max_attempts=1,
            )
            await record_summary(data, chat_payload, chat_model_response_metrics, started, capture)
            text = extract_chat_response_text(data).strip()
            return fit_context_memory_summary(text, max_chars)
        apply_response_context_options(payload, self.config)
        check_summary_budget(payload)
        capture = await capture_summary(payload, "responses")
        started = time.monotonic()
        data = await self._post_response(
            payload,
            on_retry=on_retry,
            max_attempts=1,
        )
        await record_summary(data, payload, model_response_metrics, started, capture)
        text = extract_response_text(data).strip()
        return fit_context_memory_summary(text, max_chars)

    async def ask_with_tools(
        self,
        prompt: str,
        events: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        call_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        **options: Any,
    ) -> dict[str, Any]:
        """Repair empty/metadata-only turns, not legitimate final answers or waits.

        The retry asks the model to choose; it neither invents a hardware call
        nor replays an earlier one. All transports use the same bounded policy.
        """
        if getattr(self.config, "context_engine", "legacy") == "heap":
            from .heap_provider import ask_heap
            return await ask_heap(self, prompt, events, tools, call_tool, **options)
        # Legacy is kept independently selectable during HEAP replay validation.
        options.pop("heap_resources_provider", None)
        options.pop("heap_required_guides_provider", None)
        options.pop("heap_events_provider", None)
        options.pop("heap_run_memory_path", None)
        options.pop("heap_run_id", None)
        retry_events = list(events)
        all_calls: list[dict[str, Any]] = []
        all_reasoning: list[str] = []
        next_prompt = prompt
        round_offset = 0
        last_tool: tuple[str, Any] | None = None
        for attempt in range(3):
            seen_rounds = 0
            async def tracked_tool(name: str, arguments: dict[str, Any]) -> Any:
                nonlocal last_tool
                result = await call_tool(name, arguments)
                last_tool = (name, deepcopy(result))
                retry_events.append({"type": "mcp_tool_result", "tool": name,
                    "arguments": deepcopy(arguments),
                    "result": project_tool_result(name, result, max_chars=2_400),
                    "ok": not (isinstance(result, dict) and (result.get("isError") or result.get("ok") is False)),
                    "ts": time.time()})
                return result

            async def tracked_metrics(metrics: dict[str, Any]) -> None:
                nonlocal seen_rounds
                seen_rounds = max(seen_rounds, int(metrics.get("round") or 0) + 1)
                metrics["round"] = int(metrics.get("round") or 0) + round_offset
                metrics["semantic_retry_attempt"] = attempt
                callback = options.get("on_model_response")
                if callback:
                    await callback(metrics)

            async def tracked_text(text: str, index: int) -> None:
                if options.get("on_text"):
                    await options["on_text"](text, index + round_offset)

            async def tracked_reasoning(text: str, index: int) -> None:
                if options.get("on_reasoning"):
                    await options["on_reasoning"](text, index + round_offset)

            async def tracked_capture(payload: dict[str, Any], metadata: dict[str, Any]) -> Any:
                if options.get("on_context_capture"):
                    return await options["on_context_capture"](payload, {
                        **metadata, "round": int(metadata.get("round") or 0) + round_offset,
                        "semantic_retry_attempt": attempt})
                return None

            attempt_events = retry_events
            if attempt:
                retry_context = build_model_context(
                    retry_events,
                    max_chars=self.config.max_context_chars,
                    target_chars=min(self.config.target_context_chars, 30_000),
                    recent_event_target=80,
                    protect_latest_tool_result=True,
                )
                attempt_events = retry_context.events
                if retry_context.compacted and options.get("on_context_compacted"):
                    await options["on_context_compacted"]({
                        **retry_context.details,
                        "scope": "semantic_retry_history",
                    })
            result = await self._ask_with_tools_once(next_prompt, attempt_events, tools, tracked_tool,
                **{**options, "on_model_response": tracked_metrics, "on_text": tracked_text,
                   "on_reasoning": tracked_reasoning, "on_context_capture": tracked_capture})
            all_calls.extend(result.get("tool_calls") or [])
            all_reasoning.extend(result.get("reasoning") or [])
            current = await resolve_current_state(options.get("current_state_provider"))
            objective = current.get("PENDING_OBJECTIVE") or {}
            waits = current.get("ACTIVE_EVENT_WAITS") or {}
            visible = strip_next_guides_metadata(str(result.get("text") or ""))
            empty = visible in {"", "The model returned no user-facing text."}
            completed = any(successful_goal_completion(call.get("name"), call.get("result")) for call in all_calls)
            explicitly_yielded = bool(last_tool and successful_user_handoff(*last_tool))
            # An armed wait may have fired during inference and already queued
            # its wakeup. Do not create a second continuation in that race.
            yielded_wait = bool(last_tool and last_tool[0] == "dashboard_wait_for_event"
                and isinstance(last_tool[1], dict) and last_tool[1].get("ok") is True
                and last_tool[1].get("armed") is True)
            active_objective = objective.get("status") == "active" and bool(objective.get("objective"))
            should_retry = ((empty or (active_objective and not explicitly_yielded))
                            and objective.get("status") == "active"
                            and not waits.get("count") and not waits.get("waits")
                            and not completed and not yielded_wait and not result.get("stopped_reason"))
            if not should_retry:
                return {**result, "text": strip_next_guides_metadata(str(result.get("text") or "")),
                        "tool_calls": all_calls, "reasoning": all_reasoning,
                        "semantic_retries": attempt}
            if attempt == 2:
                raise RuntimeError("Agent ended an active goal without completion, an armed event continuation, "
                                   "or a dashboard_request_user_input handoff after two correction attempts; "
                                   "the goal remains active.")
            if options.get("on_retry"):
                await options["on_retry"]({"kind": "semantic_response", "attempt": attempt + 1,
                    "retry_delay_seconds": 0, "reason": "active_goal_without_terminal_continuation",
                    "message": "The active goal has no completion, armed wait, or explicit blocker. Requesting continuation without replaying tools."})
            next_prompt = (prompt + "\n\nTURN CONTINUATION: The goal is still active, but the last response did not "
                "complete it, arm an event wait, or call dashboard_request_user_input for a real user handoff. "
                "Read the current state and continue from confirmed work; do not restart or replay it. "
                "Choose the next necessary tool, arm the appropriate event wait if work is running, "
                "or call dashboard_request_user_input with a specific question and reason. "
                "NEXT_GUIDES must accompany normal task work, "
                "not replace it. Do not declare completion without evidence.")
            round_offset += max(1, seen_rounds)

    async def _ask_with_tools_once(
        self,
        prompt: str,
        events: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        call_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        pinned_context: str | None = None,
        response_session_key: str | None = None,
        response_session_path: str | Path | None = None,
        response_session_profile_id: str | None = None,
        response_context_max_chars: int | None = None,
        current_state_provider: Callable[[], dict[str, Any] | Awaitable[dict[str, Any]]] | None = None,
        on_reasoning: Callable[[str, int], Awaitable[None]] | None = None,
        on_text: Callable[[str, int], Awaitable[None]] | None = None,
        on_model_response: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        max_tool_rounds: int | None = None,
        max_tool_output_chars: int = 6_000,
        on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_context_capture: ContextCaptureCallback | None = None,
    ) -> dict[str, Any]:
        if not self.configured:
            raise RuntimeError("AI provider is not configured.")

        if uses_anthropic_messages(self.config):
            return await self.ask_with_anthropic_tools(
                prompt,
                events,
                tools,
                call_tool,
                pinned_context=pinned_context,
                session_key=response_session_key,
                session_path=response_session_path,
                session_profile_id=response_session_profile_id,
                current_state_provider=current_state_provider,
                on_reasoning=on_reasoning,
                on_text=on_text,
                on_model_response=on_model_response,
                on_retry=on_retry,
                max_tool_rounds=max_tool_rounds,
                max_tool_output_chars=max_tool_output_chars,
                on_context_compacted=on_context_compacted,
                on_context_capture=on_context_capture,
            )

        if uses_chat_completions(self.config):
            return await self.ask_with_chat_tools(
                prompt,
                events,
                tools,
                call_tool,
                pinned_context=pinned_context,
                session_key=response_session_key,
                session_path=response_session_path,
                session_profile_id=response_session_profile_id,
                current_state_provider=current_state_provider,
                on_reasoning=on_reasoning,
                on_text=on_text,
                on_model_response=on_model_response,
                on_retry=on_retry,
                max_tool_rounds=max_tool_rounds,
                max_tool_output_chars=max_tool_output_chars,
                on_context_compacted=on_context_compacted,
                on_context_capture=on_context_capture,
            )

        current, history, _request = dashboard_context_sections(events, prompt)
        if current_state_provider is not None:
            current = await resolve_current_state(current_state_provider)
        state_events = list(events)
        instructions = DASHBOARD_AGENT_INSTRUCTIONS
        response_tools = mcp_tools_to_response_tools(tools)
        objective_input, objective_reference = objective_context_messages(current, prompt)
        active_goal = active_goal_text(current)
        # Stage cursors and coverage with the transcript. A failed request must
        # not mark unseen external evidence as already included in the session.
        response_session = deepcopy(self.response_context_session(
            response_session_key,
            response_session_path,
            response_session_profile_id,
        ))
        conversation_turn = (response_session.revision + 1) if response_session else 1
        pinned_snapshot = pinned_context() if callable(pinned_context) else pinned_context
        initial_stable_context, initial_guides, initial_guide_feedback = turn_scoped_context(
            pinned_snapshot
        )
        last_turn_context = (
            initial_stable_context,
            initial_guides,
            initial_guide_feedback,
        )
        effective_instructions = instructions_with_pinned_context(instructions, initial_stable_context)
        volatile_message = current_state_message(
            current, conversation_turn=conversation_turn, objective_reference=objective_reference,
        )
        prompt_cache_key = (
            responses_prompt_cache_key(
                response_session_key,
                response_session_profile_id or self.config.active_profile,
                self.config.model,
            )
            if self.config.responses_prompt_cache_key_enabled
            else None
        )
        response_context_limit = response_context_char_limit(response_context_max_chars)
        response_context_meta: dict[str, Any] = {
            "enabled": response_session is not None,
            "profile_id": response_session.profile_id if response_session else None,
            "reasoning_context": self.config.reasoning_context,
            # reasoning.context preserves compatible reasoning items; it does
            # not replace the visible user-message history.
            "retains_prior_user_requests": True,
            "loaded_from_disk": bool(response_session and response_session.loaded_from_disk),
            "prior_item_count": len(response_session.items) if response_session else 0,
            "prior_chars": encoded_json_length(response_session.items) if response_session else 0,
            "previous_response_id": response_session.last_response_id if response_session else None,
            "conversation_turn": conversation_turn,
            "prompt_cache_key": prompt_cache_key,
            "max_chars": response_context_limit,
            "reused": bool(response_session and response_session.items),
            "reset_reason": None,
            "compaction_strategy": context_compaction_strategy(self.config),
            "native_compaction_threshold": (
                self.config.native_response_compaction_threshold
                if context_compaction_strategy(self.config) == "dashboard+native_responses"
                else None
            ),
            "preflight_compacted_tool_history": 0,
            "preflight_compacted_tool_outputs": 0,
        }
        input_list, history_rebuilt = append_response_history(response_session, history, current, prompt)
        response_context_meta["history_rebuilt"] = history_rebuilt
        # History is appended across dashboard turns as well as tool rounds.
        # A changing timeline is never reinserted ahead of the saved transcript.
        input_list.extend([
            response_guide_message(initial_guides, initial_guide_feedback),
            volatile_message,
        ])
        payload = {
            "tools": response_tools,
            "model": self.config.model,
            "instructions": effective_instructions,
            "input": input_list,
            "tool_choice": "auto",
        }
        if prompt_cache_key:
            payload["prompt_cache_key"] = prompt_cache_key
        apply_response_context_options(payload, self.config)
        if self.config.reasoning_effort or self.config.reasoning_summary or self.config.reasoning_context:
            apply_reasoning_options(payload, self.config)

        await self.compact_response_history_at_budget(
            payload, on_retry=on_retry, on_context_compacted=on_context_compacted,
            on_model_response=on_model_response, on_context_capture=on_context_capture,
        )
        compaction_details = self.enforce_context_budget(payload, "responses")
        if compaction_details is not None and on_context_compacted is not None:
            await on_context_compacted(compaction_details)

        current = await refresh_request_current_state(payload, current_state_provider, state_events,
                                                      conversation_turn, objective_reference, prompt) or current
        context_capture = await capture_context_payload(on_context_capture, payload, 0, "responses")
        request_started = time.monotonic()
        data, recovered_capture = await self._post_response_with_tool_history_recovery(
            payload,
            on_retry=on_retry,
            on_retry_compact=self.conversation_retry_compactor(
                payload,
                on_retry=on_retry, on_model_response=on_model_response,
                on_context_compacted=on_context_compacted,
                on_context_capture=on_context_capture,
                context_capture=context_capture,
                round_index=0,
                transport="responses",
            ),
            on_context_compacted=on_context_compacted,
            on_context_capture=on_context_capture,
            round_index=0,
        )
        if recovered_capture is not None:
            context_capture = recovered_capture
        if on_model_response is not None:
            metrics = model_response_metrics(
                data,
                round_index=0,
                elapsed_seconds=time.monotonic() - request_started,
                payload=payload,
            )
            self.annotate_and_calibrate_context_metrics(metrics, payload)
            if context_capture:
                metrics["context_capture"] = context_capture
            metrics["response_context"] = dict(response_context_meta)
            await on_model_response(metrics)
        all_reasoning: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        round_index = 0
        pending_calls: list[dict[str, Any]] = []
        goal_completion_result: dict[str, Any] | None = None
        goal_handoff_result: dict[str, Any] | None = None
        final_output_in_input = False
        emitted_texts: set[str] = set()
        await emit_response_text(data, round_index, emitted_texts, on_text)
        reasoning = extract_reasoning_summary(data)
        all_reasoning.extend(reasoning)
        if on_reasoning is not None:
            for item in reasoning:
                thinking = str(item).strip()
                if thinking:
                    await on_reasoning(thinking, round_index)

        while True:
            calls = extract_function_calls(data)
            if not calls:
                break
            if max_tool_rounds is not None and round_index >= max_tool_rounds:
                pending_calls = calls
                break
            input_list.extend(data.get("output", []) or [])
            final_output_in_input = True
            outputs = []
            image_messages: list[dict[str, Any]] = []
            image_message_indices: list[int] = []
            round_tool_output_chars = active_tool_output_chars(max_tool_output_chars, len(calls))
            for call_index, call in enumerate(calls):
                name = call["name"]
                arguments = call["arguments"]
                result = await call_tool(name, arguments)
                metadata = tool_history_metadata(result, name, response_session)
                result, attachments = pop_model_attachments(result)
                synthetic_event = {
                    "type": "mcp_tool_result",
                    "tool": name,
                    "ok": not (isinstance(result, dict) and (result.get("ok") is False or result.get("isError"))),
                    "result": result,
                    "arguments": arguments,
                    "ts": time.time(),
                }
                state_events.append(synthetic_event)
                compacted_result = annotate_recent_tool_result(
                    compact_chat_tool_result(result, round_tool_output_chars, tool=name),
                    metadata,
                    name,
                    conversation_turn=conversation_turn,
                    mcp_round=round_index + 1,
                )
                tool_calls.append({"name": name, "arguments": arguments, "result": compacted_result})
                outputs.append(
                    {
                        "type": "function_call_output",
                        "call_id": call["call_id"],
                        "output": json.dumps(compacted_result, ensure_ascii=True, default=str),
                    }
                )
                image_messages.extend(model_attachment_messages(name, call["call_id"], attachments))
                if successful_goal_completion(name, result):
                    goal_completion_result = result
                    outputs.extend({
                        "type": "function_call_output", "call_id": skipped["call_id"],
                        "output": "Not executed: goal already completed.",
                    } for skipped in calls[call_index + 1:])
                    break
                if successful_user_handoff(name, result):
                    goal_handoff_result = result
                    outputs.extend({
                        "type": "function_call_output", "call_id": skipped["call_id"],
                        "output": "Not executed: waiting for user input.",
                    } for skipped in calls[call_index + 1:])
                    break
            if goal_completion_result is not None or goal_handoff_result is not None:
                input_list.extend(outputs)
                break
            input_list.extend(outputs)
            if image_messages:
                image_message_indices = list(range(len(input_list), len(input_list) + len(image_messages)))
                input_list.extend(image_messages)
            # Results are already compacted before their first submission.
            # Rewrite historical evidence only at the full-request budget gate.
            compacted_tool_history = compacted_tools = 0
            # CURRENT_STATE is a replaceable suffix. Refresh it after every
            # MCP round so changed droplet positions and statuses are visible
            # without asking the model to rediscover them with another summary.
            effective_instructions = instructions_with_pinned_context(instructions, initial_stable_context)
            objective_reference = replace_objective_context_messages(input_list, current, prompt, append_only=True)
            refreshed_volatile_message = current_state_message(
                current,
                conversation_turn=conversation_turn,
                objective_reference=objective_reference,
            )
            input_list = [
                item for item in input_list
                if not is_dashboard_current_state_message(item)
                and not is_response_guide_message(item)
            ]
            next_turn_context = turn_scoped_context(pinned_context)
            stable_context, selected_guides, guide_feedback = next_turn_context
            if stable_context != last_turn_context[0]:
                effective_instructions = instructions_with_pinned_context(instructions, stable_context)
            last_turn_context = next_turn_context
            input_list.extend([
                response_guide_message(selected_guides, guide_feedback),
                refreshed_volatile_message,
            ])
            followup = {
                "tools": response_tools,
                "model": self.config.model,
                "instructions": effective_instructions,
                "input": input_list,
            }
            if prompt_cache_key:
                followup["prompt_cache_key"] = prompt_cache_key
            apply_response_context_options(followup, self.config)
            if self.config.reasoning_effort or self.config.reasoning_summary or self.config.reasoning_context:
                apply_reasoning_options(followup, self.config)
            await self.compact_response_history_at_budget(
                followup, on_retry=on_retry, on_context_compacted=on_context_compacted,
                on_model_response=on_model_response, on_context_capture=on_context_capture,
            )
            compaction_details = self.enforce_context_budget(followup, "responses")
            if compaction_details is not None and on_context_compacted is not None:
                await on_context_compacted(compaction_details)
            round_index += 1
            current = await refresh_request_current_state(followup, current_state_provider, state_events,
                                                          conversation_turn, objective_reference, prompt) or current
            context_capture = await capture_context_payload(on_context_capture, followup, round_index, "responses")
            request_started = time.monotonic()
            data, recovered_capture = await self._post_response_with_tool_history_recovery(
                followup,
                on_retry=on_retry,
                on_retry_compact=self.conversation_retry_compactor(
                    followup,
                    on_retry=on_retry, on_model_response=on_model_response,
                    on_context_compacted=on_context_compacted,
                    on_context_capture=on_context_capture,
                    context_capture=context_capture,
                    round_index=round_index,
                    transport="responses",
                ),
                on_context_compacted=on_context_compacted,
                on_context_capture=on_context_capture,
                round_index=round_index,
            )
            final_output_in_input = False
            if recovered_capture is not None:
                context_capture = recovered_capture
            if on_model_response is not None:
                metrics = model_response_metrics(
                    data,
                    round_index=round_index,
                    elapsed_seconds=time.monotonic() - request_started,
                    payload=followup,
                )
                self.annotate_and_calibrate_context_metrics(metrics, followup)
                metrics["compacted_prior_tool_outputs"] = compacted_tools
                metrics["compacted_prior_tool_history"] = compacted_tool_history
                if context_capture:
                    metrics["context_capture"] = context_capture
                await on_model_response(metrics)
            # Locate attachments after suffix replacement and budget compaction.
            # Their original offsets can now point at later tool messages.
            image_message_indices = [
                index for index, item in enumerate(input_list)
                if any(item is attachment for attachment in image_messages)
            ]
            degrade_image_messages(input_list, image_message_indices)
            await emit_response_text(data, round_index, emitted_texts, on_text)
            reasoning = extract_reasoning_summary(data)
            all_reasoning.extend(reasoning)
            if on_reasoning is not None:
                for item in reasoning:
                    thinking = str(item).strip()
                    if thinking:
                        await on_reasoning(thinking, round_index)

        text = extract_response_text(data)
        stopped_reason = None
        if goal_completion_result is not None:
            stopped_reason = "goal_completed"
            text = str(
                goal_completion_result.get("message")
                or goal_completion_result.get("summary")
                or "Goal completed."
            )
        elif goal_handoff_result is not None:
            stopped_reason = "waiting_for_user"
            text = str(goal_handoff_result.get("question") or "Waiting for user input.")
        elif pending_calls:
            stopped_reason = "max_tool_rounds"
            pending_names = ", ".join(call["name"] for call in pending_calls)
            text = (
                f"Stopped after {max_tool_rounds} tool rounds with pending tool call(s): "
                f"{pending_names}. Send a short follow-up to continue from the current state."
            )
        elif not text:
            text = "The model returned no user-facing text."

        if response_session is not None:
            response_session.items = response_context_items(
                input_list,
                {} if final_output_in_input else data,
                retain_dashboard_user_requests=bool(response_context_meta["retains_prior_user_requests"]),
            )
            response_session.revision += 1
            response_id = data.get("id")
            response_session.last_response_id = str(response_id) if response_id else None
            response_context_meta["final_item_count"] = len(response_session.items)
            response_context_meta["final_chars"] = encoded_json_length(response_session.items)
            # Budget enforcement applies to the complete request. Clearing a
            # session here discarded uncheckpointed tool evidence and reasoning.
            response_context_meta["revision"] = response_session.revision
            response_context_meta["last_response_id"] = response_session.last_response_id
            response_context_meta["persistence_error"] = save_response_context_session(response_session)
            self._response_context_sessions[response_session_key] = response_session

        return {
            "text": strip_next_guides_metadata(text),
            "reasoning": all_reasoning,
            "tool_calls": tool_calls,
            "pending_tool_calls": pending_calls,
            "stopped_reason": stopped_reason,
            "response_context": response_context_meta,
            "raw": data,
        }

    async def ask_with_chat_tools(
        self,
        prompt: str,
        events: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        call_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        pinned_context: str | None = None,
        session_key: str | None = None,
        session_path: str | Path | None = None,
        session_profile_id: str | None = None,
        current_state_provider: Callable[[], dict[str, Any] | Awaitable[dict[str, Any]]] | None = None,
        on_reasoning: Callable[[str, int], Awaitable[None]] | None = None,
        on_text: Callable[[str, int], Awaitable[None]] | None = None,
        on_model_response: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        max_tool_rounds: int | None = None,
        max_tool_output_chars: int = 6_000,
        on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_context_capture: ContextCaptureCallback | None = None,
    ) -> dict[str, Any]:
        current, history, _request = dashboard_context_sections(events, prompt)
        if current_state_provider is not None:
            current = await resolve_current_state(current_state_provider)
        state_events = list(events)
        instructions = DASHBOARD_AGENT_INSTRUCTIONS
        stable_pinned, selected_guides, guide_feedback = turn_scoped_context(pinned_context)
        effective_instructions = instructions_with_pinned_context(instructions, stable_pinned)
        objective_input, objective_reference = objective_context_messages(current, prompt)
        active_goal = active_goal_text(current)
        volatile_message = current_state_message(current, objective_reference=objective_reference)
        chat_key = session_key + ":chat" if session_key else None
        chat_path = Path(session_path).with_suffix(".chat.json") if session_path else None
        session = deepcopy(self.response_context_session(chat_key, chat_path, session_profile_id))
        conversation_turn = session.revision + 1 if session else 1
        body, _ = append_response_history(session, history, current, prompt)
        messages = [{"role": "system", "content": effective_instructions}, *body,
                    chat_guide_message(selected_guides, guide_feedback),
                    current_state_message(current, objective_reference=objective_reference,
                                          conversation_turn=conversation_turn)]
        chat_tools = mcp_tools_to_chat_tools(tools)
        payload = {
            "tools": chat_tools,
            "model": self.config.model,
            "messages": messages,
            "tool_choice": "auto",
        }
        if session_key:
            payload["user"] = session_key
        apply_chat_options(payload, self.config)
        await self.compact_conversation_at_budget(
            payload, on_retry=on_retry, on_context_compacted=on_context_compacted,
            on_model_response=on_model_response, on_context_capture=on_context_capture,
        )
        compaction_details = self.enforce_context_budget(payload, "chat_completions")
        if compaction_details is not None and on_context_compacted is not None:
            await on_context_compacted(compaction_details)
        current = await refresh_request_current_state(payload, current_state_provider, state_events,
                                                      conversation_turn, objective_reference, prompt) or current
        context_capture = await capture_context_payload(on_context_capture, payload, 0, "chat_completions")
        request_started = time.monotonic()
        data = await self._post_chat_completion(
            payload,
            on_retry=on_retry,
            on_retry_compact=self.conversation_retry_compactor(
                payload,
                on_retry=on_retry, on_model_response=on_model_response,
                on_context_compacted=on_context_compacted,
                on_context_capture=on_context_capture,
                context_capture=context_capture,
                round_index=0,
                transport="chat_completions",
            ),
        )
        if on_model_response is not None:
            metrics = chat_model_response_metrics(
                    data,
                    round_index=0,
                    elapsed_seconds=time.monotonic() - request_started,
                    payload=payload,
                )
            self.annotate_and_calibrate_context_metrics(metrics, payload)
            if context_capture:
                metrics["context_capture"] = context_capture
            await on_model_response(metrics)

        all_reasoning: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        pending_calls: list[dict[str, Any]] = []
        goal_completion_result: dict[str, Any] | None = None
        goal_handoff_result: dict[str, Any] | None = None
        emitted_texts: set[str] = set()
        emitted_reasoning: set[str] = set()
        round_index = 0
        reasoning = extract_chat_reasoning(data)
        all_reasoning.extend(reasoning)
        await emit_chat_reasoning(data, round_index, emitted_reasoning, on_reasoning)
        await emit_chat_response_text(data, round_index, emitted_texts, on_text)

        while True:
            calls = extract_chat_tool_calls(data)
            if not calls:
                break
            if max_tool_rounds is not None and round_index >= max_tool_rounds:
                pending_calls = calls
                break
            messages.append(chat_assistant_message(data))
            round_tool_output_chars = active_tool_output_chars(max_tool_output_chars, len(calls))
            image_messages: list[dict[str, Any]] = []
            for call_index, call in enumerate(calls):
                name = call["name"]
                arguments = call["arguments"]
                result = await call_tool(name, arguments)
                result, attachments = pop_model_attachments(result)
                metadata = tool_history_metadata(result, name, session)
                # Tool replies remain historical evidence. The dashboard state
                # reader independently refreshes CURRENT_STATE for the next request.
                synthetic_event = {
                    "type": "mcp_tool_result",
                    "tool": name,
                    "ok": not (isinstance(result, dict) and (result.get("ok") is False or result.get("isError"))),
                    "result": result,
                    "arguments": arguments,
                    "ts": time.time(),
                }
                state_events.append(synthetic_event)
                image_messages.extend(chat_attachment_messages(name, call["call_id"], attachments))
                compacted_result = annotate_recent_tool_result(
                    compact_chat_tool_result(result, round_tool_output_chars, tool=name), metadata, name
                )
                tool_calls.append({"name": name, "arguments": arguments, "result": compacted_result})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["call_id"],
                        "content": json.dumps(compacted_result, ensure_ascii=True, default=str),
                    }
                )
                if successful_goal_completion(name, result):
                    goal_completion_result = result
                    break
                if successful_user_handoff(name, result):
                    goal_handoff_result = result
                    messages.extend({"role": "tool", "tool_call_id": skipped["call_id"],
                                     "content": "Not executed: waiting for user input."}
                                    for skipped in calls[call_index + 1:])
                    break
            if goal_completion_result is not None or goal_handoff_result is not None:
                # The completion tool is terminal. Do not ask the model for
                # another turn after the harness has cleared the goal.
                break
            compacted_tool_history = compacted_tools = 0
            stable_pinned, selected_guides, guide_feedback = turn_scoped_context(pinned_context)
            effective_instructions = instructions_with_pinned_context(instructions, stable_pinned)
            objective_reference = replace_objective_context_messages(messages, current, prompt, append_only=True)
            volatile_message = current_state_message(current, objective_reference=objective_reference,
                                                     conversation_turn=conversation_turn)
            messages[0] = {"role": "system", "content": effective_instructions}
            # The mutable state and selected guides stay after the append-only
            # tool transcript, leaving the reusable prefix byte-identical.
            messages = [item for item in messages if not is_dashboard_current_state_message(item)
                        and not is_response_guide_message(item)]
            messages.extend([*image_messages, chat_guide_message(selected_guides, guide_feedback), volatile_message])
            followup = {
                "tools": chat_tools,
                "model": self.config.model,
                "messages": messages,
                "tool_choice": "auto",
            }
            if session_key:
                followup["user"] = session_key
            apply_chat_options(followup, self.config)
            await self.compact_conversation_at_budget(
                followup, on_retry=on_retry, on_context_compacted=on_context_compacted,
                on_model_response=on_model_response, on_context_capture=on_context_capture,
            )
            compaction_details = self.enforce_context_budget(followup, "chat_completions")
            if compaction_details is not None and on_context_compacted is not None:
                await on_context_compacted(compaction_details)
            round_index += 1
            current = await refresh_request_current_state(followup, current_state_provider, state_events,
                                                          conversation_turn, objective_reference, prompt) or current
            context_capture = await capture_context_payload(on_context_capture, followup, round_index, "chat_completions")
            request_started = time.monotonic()
            data = await self._post_chat_completion(
                followup,
                on_retry=on_retry,
                on_retry_compact=self.conversation_retry_compactor(
                    followup,
                    on_retry=on_retry, on_model_response=on_model_response,
                    on_context_compacted=on_context_compacted,
                    on_context_capture=on_context_capture,
                    context_capture=context_capture,
                    round_index=round_index,
                    transport="chat_completions",
                ),
            )
            if on_model_response is not None:
                metrics = chat_model_response_metrics(
                    data,
                    round_index=round_index,
                    elapsed_seconds=time.monotonic() - request_started,
                    payload=followup,
                )
                self.annotate_and_calibrate_context_metrics(metrics, followup)
                metrics["compacted_prior_tool_outputs"] = compacted_tools
                metrics["compacted_prior_tool_history"] = compacted_tool_history
                if context_capture:
                    metrics["context_capture"] = context_capture
                await on_model_response(metrics)
            reasoning = extract_chat_reasoning(data)
            all_reasoning.extend(reasoning)
            await emit_chat_reasoning(data, round_index, emitted_reasoning, on_reasoning)
            await emit_chat_response_text(data, round_index, emitted_texts, on_text)

        text = extract_chat_response_text(data)
        stopped_reason = None
        if goal_completion_result is not None:
            stopped_reason = "goal_completed"
            text = str(
                goal_completion_result.get("message")
                or goal_completion_result.get("summary")
                or "Goal completed."
            )
        elif goal_handoff_result is not None:
            stopped_reason = "waiting_for_user"
            text = str(goal_handoff_result.get("question") or "Waiting for user input.")
        elif pending_calls:
            stopped_reason = "max_tool_rounds"
            pending_names = ", ".join(call["name"] for call in pending_calls)
            text = (
                f"Stopped after {max_tool_rounds} tool rounds with pending tool call(s): "
                f"{pending_names}. Send a short follow-up to continue from the current state."
            )
        elif not text:
            text = "The model returned no user-facing text."

        if session is not None:
            retained = [item for item in messages if item.get("role") != "system"
                        and not is_dashboard_current_state_message(item)]
            if not extract_chat_tool_calls(data):
                retained.append(chat_assistant_message(data))
            session.items = deepcopy(retained)
            session.revision += 1
            save_response_context_session(session)
            self._response_context_sessions[chat_key] = session

        return {
            "text": strip_next_guides_metadata(text),
            "reasoning": all_reasoning,
            "tool_calls": tool_calls,
            "pending_tool_calls": pending_calls,
            "stopped_reason": stopped_reason,
            "raw": data,
        }

    async def ask_with_anthropic_tools(
        self,
        prompt: str,
        events: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        call_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        pinned_context: str | None = None,
        current_state_provider: Callable[[], dict[str, Any] | Awaitable[dict[str, Any]]] | None = None,
        on_reasoning: Callable[[str, int], Awaitable[None]] | None = None,
        on_text: Callable[[str, int], Awaitable[None]] | None = None,
        on_model_response: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        max_tool_rounds: int | None = None,
        max_tool_output_chars: int = 6_000,
        on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_context_capture: ContextCaptureCallback | None = None,
        session_key: str | None = None,
        session_path: str | Path | None = None,
        session_profile_id: str | None = None,
    ) -> dict[str, Any]:
        # Cache policy changes wire markers, never the conversation contract.
        return await self.ask_with_cached_anthropic_tools(
            prompt, events, tools, call_tool, pinned_context=pinned_context,
            current_state_provider=current_state_provider, on_reasoning=on_reasoning,
            on_text=on_text, on_model_response=on_model_response, on_retry=on_retry,
            max_tool_rounds=max_tool_rounds, max_tool_output_chars=max_tool_output_chars,
            on_context_compacted=on_context_compacted, on_context_capture=on_context_capture,
            session_key=session_key, session_path=session_path, session_profile_id=session_profile_id,
        )

    async def ask_with_cached_anthropic_tools(
        self,
        prompt: str,
        events: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        call_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        pinned_context: str | Callable[[], str] | None = None,
        current_state_provider: Callable[[], dict[str, Any] | Awaitable[dict[str, Any]]] | None = None,
        on_reasoning: Callable[[str, int], Awaitable[None]] | None = None,
        on_text: Callable[[str, int], Awaitable[None]] | None = None,
        on_model_response: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        max_tool_rounds: int | None = None,
        max_tool_output_chars: int = 6_000,
        on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_context_capture: ContextCaptureCallback | None = None,
        session_key: str | None = None,
        session_path: str | Path | None = None,
        session_profile_id: str | None = None,
    ) -> dict[str, Any]:
        """Cache conversation evidence with one replaceable, authoritative state."""
        current, history, _ = dashboard_context_sections(events, prompt)
        if current_state_provider is not None:
            current = await resolve_current_state(current_state_provider)
        state_events = list(events)

        def initial_messages(memory: dict[str, Any]) -> list[dict[str, Any]]:
            objective_input, _ = objective_context_messages(current, prompt)
            active_goal = active_goal_text(current)
            context_blocks = [{"type": "text", "text": item["content"]} for item in objective_input]
            return [{"role": "user", "content": [
                *context_blocks,
                {"type": "text", "text": historical_context_message(memory, redact_text=active_goal)["content"]},
            ]}]

        session = None
        if session_key:
            identity = {"session_key": session_key,
                        "profile": session_profile_id or self.config.active_profile,
                        "model": self.config.model, "base_url": self.config.base_url,
                        "cache_mode": self.config.anthropic_cache_mode}
            path = Path(session_path).with_suffix(".anthropic.json") if session_path else None
            session = self._anthropic_transcripts.get(session_key)
            if session is None or session.identity != identity or session.path != path:
                session = AnthropicTranscript(identity, path)
                if len(self._anthropic_transcripts) >= 16:
                    self._anthropic_transcripts.pop(next(iter(self._anthropic_transcripts)))
                self._anthropic_transcripts[session_key] = session
        reused = bool(session and session.messages)
        conversation_turn = (session.turn_index + 1) if session else 1
        if session is not None:
            session.turn_index = conversation_turn
        session_meta = {"enabled": session is not None, "reused": reused,
                        "loaded_from_disk": bool(session and session.loaded_from_disk),
                        "prior_message_count": len(session.messages) if session else 0,
                        "reset_reason": session.reset_reason if session else None,
                        "conversation_turn": conversation_turn}
        messages = deepcopy(session.messages) if reused else initial_messages(history)
        session_meta["removed_historical_state_copies"] = remove_historical_state_copies(messages)
        refresh_cached_active_goal(messages, current)
        # A completed turn ends with its assistant response. Its preceding user
        # message was the final cacheable boundary of the last request. Restore
        # that exact boundary before appending the wakeup, including after disk
        # restore, instead of relying on a compatible provider's lookback.
        previous_boundary: int | None = None
        if (self.config.anthropic_cache_mode != "static_prefix"
                and reused and messages[-1].get("role") == "assistant"
                and not session_meta["removed_historical_state_copies"]):
            previous_boundary = next(
                (i for i in range(len(messages) - 2, -1, -1)
                 if messages[i].get("role") == "user" and messages[i].get("content")
                 and messages[i]["content"][-1].get("type") in {"text", "tool_result"}),
                None,
            )
        session_meta["restored_cache_boundary"] = previous_boundary
        if reused:
            delta = external_history_delta(history.get("events", []), session.history_cursor,
                                           session.represented_call_ids)
            if delta:
                evidence = {"type": "text", "text": historical_context_message(
                    build_historical_timeline(delta), redact_text=active_goal_text(current), request_text=prompt,
                )["content"]}
                if messages[-1]["role"] == "user":
                    messages[-1]["content"].append(evidence)
                else:
                    messages.append({"role": "user", "content": [evidence]})
            objective_input, _ = objective_context_messages(current, prompt)
            request = next((item["content"] for item in objective_input if is_dashboard_request_message(item)), None)
            continuation = {"type": "text", "text": request or "CONTINUE_ACTIVE_GOAL: See ACTIVE_GOAL in the current turn."}
            if messages[-1]["role"] == "user":
                messages[-1]["content"].append(continuation)
            else:
                messages.append({"role": "user", "content": [continuation]})

        def save_transcript(*, complete: bool = True) -> None:
            if session is not None:
                cursors = [e["t"] for e in history.get("events", []) if isinstance(e.get("t"), (int, float))]
                if cursors:
                    session.history_cursor = max(cursors)
                session.save(messages, complete=complete)
                session_meta["persistence_error"] = session.persistence_error
                if not complete and session.persistence_error:
                    raise RuntimeError("Cannot checkpoint Claude tool execution safely: " + session.persistence_error)

        anthropic_tools = sorted(mcp_tools_to_anthropic_tools(tools), key=lambda tool: tool["name"])
        round_index = 0
        compaction_count = 0
        low_reuse_streak = 0
        cost_guard_active = False
        previous_prefix: str | None = None
        previous_epoch = 0
        all_reasoning: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        pending_calls: list[dict[str, Any]] = []
        emitted_texts: set[str] = set()
        emitted_reasoning: set[str] = set()
        goal_completion_result = None
        goal_handoff_result = None
        pending_image_blocks: list[dict[str, Any]] = []

        while True:
            if current_state_provider is not None:
                current = await resolve_current_state(current_state_provider)
            refresh_cached_active_goal(messages, current)
            pinned = pinned_context() if callable(pinned_context) else pinned_context or ""
            stable_pinned, turn_guides = split_pinned_context(pinned)
            selected_guides, guide_feedback = split_turn_guides(turn_guides)
            system = instructions_with_pinned_context(DASHBOARD_AGENT_INSTRUCTIONS, stable_pinned)
            system += (
                "\n\nClaude context layout: only the final user-message text block contains the "
                "authoritative CURRENT_STATE. Read that block "
                "first on every round. CURRENT_OPERATING_GUIDES immediately before current state contains only "
                "the currently selected detailed guides. Tool results, assistant reasoning and narrative "
                "memory in the transcript are ordered causal evidence. Tool results never replace the "
                "dashboard's independently refreshed current state. "
                "The dashboard replaces current state and guide selection; it does not retain old copies."
            )
            objective_input, objective_reference = objective_context_messages(current, prompt)
            volatile = current_state_message(
                current,
                conversation_turn=conversation_turn,
                objective_reference=objective_reference,
            )["content"]

            def make_payload(transcript=None) -> dict[str, Any]:
                result = cached_messages_payload(
                    model=self.config.model, system=system, tools=anthropic_tools,
                    transcript=messages if transcript is None else transcript, volatile_text=volatile,
                    guide_text=(selected_guides or "(none)") + ("\n\n" + guide_feedback if guide_feedback else ""),
                    ttl=self.config.anthropic_cache_ttl, previous_boundary=previous_boundary,
                    automatic=self.config.anthropic_cache_mode == "automatic",
                    static_prefix=self.config.anthropic_cache_mode == "static_prefix",
                    cache_enabled=self.config.anthropic_prompt_cache_enabled,
                )
                if pending_image_blocks:
                    result["messages"][-1]["content"][-1:-1] = deepcopy(pending_image_blocks)
                apply_anthropic_options(result, self.config)
                return result

            token_limit = effective_context_token_limit(self.config)
            char_limit = (
                int(token_limit * self.context_chars_per_token())
                if token_limit else self.config.max_context_chars
            )
            payload = make_payload()
            soft_limit = char_limit
            # Cache misses are diagnostics, not context pressure. Compacting on
            # misses destroys the very prefix we need the provider to reuse.

            async def compact_prefix(*, force: bool = False) -> None:
                nonlocal messages, previous_boundary, compaction_count
                before = encoded_json_length(payload)
                if not force and before <= soft_limit:
                    return
                # Adapt the provider's blocks to the common logical layout only
                # at a budget boundary. Signed assistant/tool blocks stay intact.
                normalized = []
                for message in messages:
                    content = message.get("content")
                    if message.get("role") != "user" or not isinstance(content, list):
                        normalized.append(deepcopy(message))
                        continue
                    remaining = []
                    for block in content:
                        text = str(block.get("text") or "")
                        if block.get("type") == "text" and text.startswith((
                            DASHBOARD_ACTIVE_GOAL_PREFIX, DASHBOARD_REQUEST_PREFIX, DASHBOARD_HISTORICAL_PREFIX,
                        )):
                            normalized.append({"role": "user", "content": text})
                        else:
                            remaining.append(deepcopy(block))
                    if remaining:
                        normalized.append({"role": "user", "content": remaining})
                normalized.extend([response_guide_message(selected_guides, guide_feedback),
                                   {"role": "user", "content": volatile}])
                staged = {**payload, "messages": normalized}
                await self.compact_conversation_at_budget(
                    staged, force=force, on_retry=on_retry, on_context_compacted=on_context_compacted,
                    on_model_response=on_model_response, on_context_capture=on_context_capture,
                )
                replacement = []
                for item in staged["messages"]:
                    if is_response_guide_message(item) or is_dashboard_current_state_message(item):
                        continue
                    copied = deepcopy(item)
                    if isinstance(copied.get("content"), str):
                        copied["content"] = [{"type": "text", "text": copied["content"]}]
                    if copied.get("role") == "user" and replacement and replacement[-1].get("role") == "user":
                        replacement[-1]["content"].extend(copied["content"])
                    else:
                        replacement.append(copied)
                messages = replacement
                previous_boundary = None
                payload.clear()
                payload.update(make_payload())
                compaction_count += 1

            await compact_prefix()
            save_transcript()

            async def retry_compact(_attempt: int) -> None:
                nonlocal capture
                await compact_prefix(force=True)
                capture = await capture_context_payload(on_context_capture, payload, round_index, "anthropic_messages")

            current = await refresh_request_current_state(payload, current_state_provider, state_events,
                                                          conversation_turn, objective_reference, prompt) or current
            capture = await capture_context_payload(on_context_capture, payload, round_index, "anthropic_messages")
            started = time.monotonic()
            data = await self._post_anthropic_message(
                payload, on_retry=on_retry, on_retry_compact=retry_compact,
            )
            metrics = anthropic_model_response_metrics(
                data, round_index, time.monotonic() - started, payload=payload,
            )
            self.annotate_and_calibrate_context_metrics(metrics, payload)
            read_fraction = metrics.get("cache_read_fraction")
            warm_prefix = previous_prefix == system and previous_epoch == compaction_count
            if (self.config.anthropic_prompt_cache_enabled and warm_prefix
                    and isinstance(read_fraction, (int, float))
                    and (metrics.get("total_input_tokens") or 0) >= 4096):
                if read_fraction < 0.10:
                    low_reuse_streak += 1
                    if low_reuse_streak >= 3:
                        cost_guard_active = True
                else:
                    low_reuse_streak = 0
                    cost_guard_active = False
            previous_prefix, previous_epoch = system, compaction_count
            metrics.update({"cache_policy": CACHE_POLICY, "cache_ttl": self.config.anthropic_cache_ttl,
                            "cache_mode": self.config.anthropic_cache_mode if self.config.anthropic_prompt_cache_enabled else "disabled",
                            "cache_epoch": compaction_count, "usage_purpose": "agent_turn",
                            "cache_low_reuse_streak": low_reuse_streak,
                            "cache_cost_guard_active": False,
                            "cache_low_reuse_warning": cost_guard_active})
            metrics["anthropic_context"] = dict(session_meta)
            metrics["cache_prefix"] = cache_prefix_metrics(payload)
            metrics["cache_prefix"]["previous_boundary_message_index"] = previous_boundary
            metrics["context_layout"] = {"policy": CACHE_POLICY,
                                         "current_state_chars": len(current_state_message(
                                             current,
                                             conversation_turn=conversation_turn,
                                             objective_reference=objective_reference,
                                         )["content"]),
                                         "selected_guide_chars": len(selected_guides),
                                         "guide_feedback_chars": len(guide_feedback),
                                         "transcript_chars": encoded_json_length(messages),
                                         "retained_state_copies": 0}
            if cost_guard_active:
                metrics["cache_warning"] = (
                    "Provider reported less than 10% cache reuse on three eligible warm rounds; "
                    "cache savings are not confirmed. The normal full-request budget remains in force; "
                    "cache misses alone do not trigger compaction."
                )
            if capture:
                metrics["context_capture"] = capture
            if on_model_response is not None:
                await on_model_response(metrics)
            await emit_anthropic_thinking(data, round_index, emitted_reasoning, on_reasoning)
            all_reasoning.extend(extract_anthropic_thinking(data))
            await emit_anthropic_text(data, round_index, emitted_texts, on_text)
            calls = extract_anthropic_tool_calls(data)
            if not calls:
                messages.append(deepcopy(anthropic_assistant_message(data)))
                save_transcript()
                break
            if max_tool_rounds is not None and round_index >= max_tool_rounds:
                pending_calls = calls
                break
            previous_boundary = None if self.config.anthropic_cache_mode == "static_prefix" else len(messages) - 1
            messages.append(deepcopy(anthropic_assistant_message(data)))
            save_transcript(complete=False)
            tool_results = []
            next_image_blocks: list[dict[str, Any]] = []
            output_limit = active_tool_output_chars(max_tool_output_chars, len(calls))
            for call_index, call in enumerate(calls):
                name, arguments = call["name"], call["arguments"]
                result = await call_tool(name, arguments)
                ok = not (isinstance(result, dict) and (result.get("ok") is False or result.get("isError")))
                metadata = tool_history_metadata(result, name, session)
                result, attachments = pop_model_attachments(result)
                state_events.append({
                    "type": "mcp_tool_result", "tool": name, "ok": ok,
                    "result": deepcopy(result), "arguments": arguments, "ts": time.time(),
                })
                next_image_blocks.extend(anthropic_attachment_blocks(name, call["call_id"], attachments))
                compacted = annotate_recent_tool_result(
                    compact_chat_tool_result(result, output_limit, tool=name),
                    metadata,
                    name,
                    conversation_turn=conversation_turn,
                    mcp_round=round_index + 1,
                )
                tool_calls.append({"name": name, "arguments": arguments, "result": compacted})
                # Compact once, before first submission, and never rewrite this
                # tool_result while extending the cached transcript.
                tool_results.append({
                    "type": "tool_result", "tool_use_id": call["call_id"],
                    "content": json.dumps(compacted, ensure_ascii=True, default=str), "is_error": not ok,
                })
                if successful_goal_completion(name, result):
                    goal_completion_result = result
                    tool_results.extend({"type": "tool_result", "tool_use_id": skipped["call_id"],
                                         "content": "Not executed: goal completed before this call.",
                                         "is_error": True} for skipped in calls[call_index + 1:])
                    break
                if successful_user_handoff(name, result):
                    goal_handoff_result = result
                    tool_results.extend({"type": "tool_result", "tool_use_id": skipped["call_id"],
                                         "content": "Not executed: waiting for user input.",
                                         "is_error": True} for skipped in calls[call_index + 1:])
                    break
            messages.append({"role": "user", "content": tool_results})
            save_transcript()
            if goal_completion_result is not None or goal_handoff_result is not None:
                break
            pending_image_blocks = next_image_blocks
            round_index += 1

        text = extract_anthropic_text(data)
        if pending_calls:
            text = f"Stopped after {max_tool_rounds} tool rounds with pending tool calls. Send a follow-up to continue."
        elif goal_completion_result is not None:
            text = str(goal_completion_result.get("summary") or text or "Goal completed.")
        elif goal_handoff_result is not None:
            text = str(goal_handoff_result.get("question") or "Waiting for user input.")
        return {
            "text": strip_next_guides_metadata(text) or "The model returned no user-facing text.", "reasoning": all_reasoning,
            "tool_calls": tool_calls, "pending_tool_calls": pending_calls,
            "stopped_reason": ("waiting_for_user" if goal_handoff_result is not None else
                               "max_tool_rounds" if pending_calls else None), "raw": data,
            "anthropic_context": dict(session_meta),
        }

    async def _post_response_with_tool_history_recovery(
        self,
        payload: dict[str, Any],
        *,
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None,
        on_retry_compact: Callable[[int], Awaitable[None]] | None,
        on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None,
        on_context_capture: ContextCaptureCallback | None,
        round_index: int,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        try:
            data = await self._post_response(
                payload, on_retry=on_retry, on_retry_compact=on_retry_compact,
            )
            capture = (await capture_context_payload(on_context_capture, payload, round_index, "responses")
                       if data.get("_cockpit_cache_fallback") else None)
            return data, capture
        except RuntimeError as exc:
            items = payload.get("input")
            if not is_rejected_response_history_error(exc) or not isinstance(items, list):
                raise
            missing_id = re.search(r"no tool output found for function call\s+([\w-]+)", str(exc), re.I)
            if missing_id and not any(item.get("type") == "function_call_output"
                                      and item.get("call_id") == missing_id.group(1) for item in items):
                raise
            if not recover_responses_tool_context(items):
                raise
            details = self.enforce_context_budget(payload, "responses")
            if on_context_compacted is not None:
                await on_context_compacted({
                    "scope": "provider_tool_history_recovery",
                    "message": "Provider rejected history replay; retrying inference once with recorded tool results as evidence. No tool was called again.",
                    "rejection": "missing_tool_output" if is_missing_tool_output_error(exc) else "upstream_history_rejected",
                    "round": round_index,
                })
                if details is not None:
                    await on_context_compacted(details)
            capture = await capture_context_payload(
                on_context_capture, payload, round_index, "responses",
            )
            return await self._post_response(
                payload, on_retry=on_retry, on_retry_compact=on_retry_compact,
            ), capture

    async def _post_response(
        self,
        payload: dict[str, Any],
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_retry_compact: Callable[[int], Awaitable[None]] | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        from .prompt_cache import responses_session_headers

        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            **responses_session_headers(payload),
        }
        url = f"{self.config.base_url}/responses"
        attempt_limit = normalized_provider_attempt_limit(max_attempts)
        next_delay = 0.0
        total_retry_wait_seconds = 0.0
        attempt = 0
        cache_identity = (self.config.base_url, str(payload.get("model") or self.config.model))
        cache_fallback = None
        if cache_identity in self._responses_explicit_cache_rejected and payload.get("prompt_cache_options"):
            disable_response_explicit_cache(payload)
            cache_fallback = "Explicit cache markers were rejected earlier by this endpoint/model."
        async with httpx.AsyncClient(timeout=None) as client:
            while True:
                delay = next_delay
                if delay > 0:
                    wait_started = time.monotonic()
                    await asyncio.sleep(delay)
                    waited_before_attempt = time.monotonic() - wait_started
                    total_retry_wait_seconds += waited_before_attempt
                else:
                    waited_before_attempt = 0.0
                attempt += 1
                try:
                    request_payload = response_stream_payload(payload)
                    async with client.stream("POST", url, headers=headers, json=request_payload) as response:
                        if response.status_code == 400 and payload.get("prompt_cache_options"):
                            await response.aread()
                            body = response.text
                            if response_cache_fields_unsupported(body):
                                self._responses_explicit_cache_rejected.add(cache_identity)
                                disable_response_explicit_cache(payload)
                                cache_fallback = preview_response_body(body)
                                if on_retry is not None:
                                    await on_retry({"reason": "explicit_cache_unsupported", "status_code": 400,
                                                    "message": "Retrying unchanged conversation with implicit prompt caching.",
                                                    "response": cache_fallback, "attempt": attempt, "delay_seconds": 0})
                                # This compatibility retry follows a rejection,
                                # never a successful generation or a tool action.
                                continue
                        if is_retryable_response(response):
                            await response.aread()
                            body = response.text
                            will_retry = attempt < attempt_limit
                            next_delay = provider_retry_delay_seconds(attempt, response=response) if will_retry else 0.0
                            if on_retry is not None and will_retry:
                                await on_retry(
                                    {
                                        "attempt": attempt,
                                        "delay_seconds": delay,
                                        "retry_wait_seconds_before_attempt": round(waited_before_attempt, 3),
                                        "cumulative_retry_wait_seconds": round(total_retry_wait_seconds, 3),
                                        "next_retry_delay_seconds": next_delay,
                                        "status_code": response.status_code,
                                        "response": preview_response_body(body),
                                        "body_preview": preview_response_body(body),
                                        "body_chars": len(body),
                                        **payload_diagnostics(payload),
                                    }
                                )
                            if response.status_code != 429 and attempt > 0 and attempt % RETRY_PAYLOAD_COMPACT_EVERY == 0 and on_retry_compact is not None:
                                await on_retry_compact(attempt)
                            if attempt >= attempt_limit:
                                raise RuntimeError(
                                    f"Provider request failed after {attempt} attempts: "
                                    f"HTTP {response.status_code}. Response body: {body}"
                                )
                            continue
                        try:
                            response.raise_for_status()
                        except httpx.HTTPStatusError as exc:
                            await response.aread()
                            body = response.text
                            raise RuntimeError(f"{exc}. Response body: {body}") from exc
                        content_type = response.headers.get("content-type", "").lower()
                        if "text/event-stream" in content_type:
                            data = await decode_response_event_stream(response.aiter_lines())
                        else:
                            await response.aread()
                            data = response.json()
                except ResponseCacheUnsupportedError as exc:
                    if not payload.get("prompt_cache_options"):
                        raise
                    self._responses_explicit_cache_rejected.add(cache_identity)
                    disable_response_explicit_cache(payload)
                    cache_fallback = preview_response_body(str(exc))
                    next_delay = 0.0
                    if on_retry is not None:
                        await on_retry({"reason": "explicit_cache_unsupported", "stream_error": True,
                                        "message": "Retrying unchanged conversation with implicit prompt caching.",
                                        "response": cache_fallback, "attempt": attempt, "delay_seconds": 0})
                    continue
                except httpx.RequestError as exc:
                    if not is_retryable_request_error(exc):
                        raise RuntimeError(f"Request error for {url}: {exc}") from exc
                    will_retry = attempt < attempt_limit
                    next_delay = provider_retry_delay_seconds(attempt) if will_retry else 0.0
                    if on_retry is not None and will_retry:
                        await on_retry(
                            {
                                "attempt": attempt,
                                "delay_seconds": delay,
                                "retry_wait_seconds_before_attempt": round(waited_before_attempt, 3),
                                "cumulative_retry_wait_seconds": round(total_retry_wait_seconds, 3),
                                "next_retry_delay_seconds": next_delay,
                                "error": str(exc),
                                "error_type": type(exc).__name__,
                                **payload_diagnostics(payload),
                            }
                        )
                    if attempt > 0 and attempt % RETRY_PAYLOAD_COMPACT_EVERY == 0 and on_retry_compact is not None:
                        await on_retry_compact(attempt)
                    if attempt >= attempt_limit:
                        raise RuntimeError(f"Provider request failed after {attempt} attempts: {exc}") from exc
                    continue
                except RetryableProviderStreamError as exc:
                    will_retry = attempt < attempt_limit
                    next_delay = provider_retry_delay_seconds(attempt) if will_retry else 0.0
                    if on_retry is not None and will_retry:
                        await on_retry(
                            {
                                "attempt": attempt,
                                "delay_seconds": delay,
                                "retry_wait_seconds_before_attempt": round(waited_before_attempt, 3),
                                "cumulative_retry_wait_seconds": round(total_retry_wait_seconds, 3),
                                "next_retry_delay_seconds": next_delay,
                                "error": str(exc),
                                "error_type": type(exc).__name__,
                                "stream_error": True,
                                **payload_diagnostics(payload),
                            }
                        )
                    if attempt > 0 and attempt % RETRY_PAYLOAD_COMPACT_EVERY == 0 and on_retry_compact is not None:
                        await on_retry_compact(attempt)
                    if attempt >= attempt_limit:
                        raise RuntimeError(f"Provider request failed after {attempt} attempts: {exc}") from exc
                    continue
                raise_for_embedded_provider_error(data)
                data["_cockpit_retry_attempts"] = attempt
                data["_cockpit_retry_wait_seconds"] = round(total_retry_wait_seconds, 3)
                data["_cockpit_stream_requested"] = True
                data["_cockpit_stream_received"] = "text/event-stream" in content_type
                if cache_fallback:
                    data["_cockpit_cache_fallback"] = cache_fallback
                return data

    async def _post_chat_completion(
        self,
        payload: dict[str, Any],
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_retry_compact: Callable[[int], Awaitable[None]] | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        return await self._post_streamed_completion(
            payload, transport="chat_completions", on_retry=on_retry,
            on_retry_compact=on_retry_compact, max_attempts=max_attempts,
        )

    async def _post_anthropic_message(
        self,
        payload: dict[str, Any],
        on_retry: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_retry_compact: Callable[[int], Awaitable[None]] | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        return await self._post_streamed_completion(
            payload, transport="anthropic_messages", on_retry=on_retry,
            on_retry_compact=on_retry_compact, max_attempts=max_attempts,
        )

    async def _post_streamed_completion(
        self, payload: dict[str, Any], *, transport: str, on_retry=None,
        on_retry_compact=None, max_attempts=None,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"}
        if transport == "anthropic_messages":
            headers["anthropic-version"] = "2023-06-01"
        path = "messages" if transport == "anthropic_messages" else "chat/completions"
        decoder = decode_anthropic_event_stream if transport == "anthropic_messages" else decode_chat_event_stream
        url = f"{self.config.base_url}/{path}"
        attempt_limit = normalized_provider_attempt_limit(max_attempts)
        next_delay, total_retry_wait_seconds, attempt = 0.0, 0.0, 0
        async with httpx.AsyncClient(timeout=None) as client:
            while True:
                waited = 0.0
                if next_delay > 0:
                    started = time.monotonic()
                    await asyncio.sleep(next_delay)
                    waited = time.monotonic() - started
                    total_retry_wait_seconds += waited
                attempt += 1
                retry_details = None
                status_code = None
                try:
                    wire = streamed_message_payload(payload, transport)
                    async with client.stream("POST", url, headers=headers, json=wire) as response:
                        status_code = response.status_code
                        if is_retryable_status(status_code):
                            await response.aread()
                        if is_retryable_response(response):
                            body = response.text
                            next_delay = provider_retry_delay_seconds(attempt, response=response)
                            retry_details = {"status_code": status_code, "response": preview_response_body(body),
                                             "body_preview": preview_response_body(body), "body_chars": len(body)}
                        else:
                            try:
                                response.raise_for_status()
                            except httpx.HTTPStatusError as exc:
                                await response.aread()
                                raise RuntimeError(f"{exc}. Response body: {response.text}") from exc
                            received_stream = "text/event-stream" in response.headers.get("content-type", "").lower()
                            if received_stream:
                                data = await decoder(response.aiter_lines())
                            else:
                                await response.aread()
                                data = response.json()
                            raise_for_embedded_provider_error(data)
                            data["_cockpit_retry_attempts"] = attempt
                            data["_cockpit_retry_wait_seconds"] = round(total_retry_wait_seconds, 3)
                            data["_cockpit_stream_requested"] = True
                            data["_cockpit_stream_received"] = received_stream
                            return data
                except (httpx.RequestError, ProviderStreamError) as exc:
                    if isinstance(exc, ProviderStreamError):
                        retryable = exc.error is None or is_retryable_provider_stream_error(exc.error)
                    else:
                        retryable = is_retryable_request_error(exc)
                    if not retryable:
                        raise RuntimeError(f"Request error for {url}: {exc}") from exc
                    next_delay = provider_retry_delay_seconds(attempt)
                    retry_details = {"error": str(exc), "error_type": type(exc).__name__,
                                     "stream_error": isinstance(exc, ProviderStreamError)}
                if attempt >= attempt_limit:
                    raise RuntimeError(f"Provider request failed after {attempt} attempts: {retry_details}")
                if on_retry is not None:
                    await on_retry({"attempt": attempt, "delay_seconds": round(waited, 3),
                                    "retry_wait_seconds_before_attempt": round(waited, 3),
                                    "cumulative_retry_wait_seconds": round(total_retry_wait_seconds, 3),
                                    "next_retry_delay_seconds": next_delay,
                                    **retry_details, **payload_diagnostics(payload)})
                if status_code != 429 and attempt % RETRY_PAYLOAD_COMPACT_EVERY == 0 and on_retry_compact is not None:
                    await on_retry_compact(attempt)


def dgx_reasoning_visibility(config: AiConfig) -> str:
    """Map Harness reasoning-summary settings to the DGX gateway contract."""

    value = str(getattr(config, "reasoning_summary", None) or "auto").strip().lower()
    if value == "full":
        return "full"
    if value in {"hidden", "none", "off"}:
        return "hidden"
    return "summary"


def apply_dgx_gateway_options(payload: dict[str, Any], config: AiConfig) -> None:
    """Add only the DGX gateway's provider-specific routing controls."""

    if str(getattr(config, "provider_name", "") or "").strip().lower() not in {"dgx", "dgx-deferred"}:
        return
    # The gateway returns ordered calls; the chat loop executes them in that order.
    payload["parallel_tool_calls"] = True
    payload["x_dgx_reasoning_visibility"] = dgx_reasoning_visibility(config)
    if str(getattr(config, "model", "") or "").startswith("dgx-qwen-"):
        payload["max_tokens"] = {
            "low": 8192,
            "medium": 16384,
            "high": 32768,
        }.get(str(getattr(config, "reasoning_effort", "") or "").lower(), 16384)


def apply_reasoning_options(payload: dict[str, Any], config: AiConfig) -> None:
    payload["reasoning"] = {}
    if config.reasoning_effort:
        payload["reasoning"]["effort"] = config.reasoning_effort
    if config.reasoning_summary:
        payload["reasoning"]["summary"] = config.reasoning_summary
    if config.reasoning_context:
        payload["reasoning"]["context"] = config.reasoning_context
    payload["include"] = unique_list(
        [
            *payload.get("include", []),
            "reasoning.encrypted_content",
        ]
    )
    apply_dgx_gateway_options(payload, config)


def apply_chat_options(payload: dict[str, Any], config: AiConfig) -> None:
    if config.reasoning_effort:
        payload["reasoning_effort"] = config.reasoning_effort
    # Qwen reasoning can exhaust the gateway's default chat-completions
    # output budget before it emits a tool action. Keep this provider-specific
    # ceiling explicit while leaving commercial and other DGX profiles alone.
    if (
        str(getattr(config, "provider_name", "") or "").strip().lower() == "dgx"
        and str(getattr(config, "model", "") or "").startswith("dgx-qwen-")
    ):
        payload["max_tokens"] = {
            "low": 8192,
            "medium": 16384,
            "high": 32768,
        }.get(str(getattr(config, "reasoning_effort", "") or "").lower(), 16384)
    chat_template_kwargs = getattr(config, "chat_template_kwargs", None)
    if isinstance(chat_template_kwargs, dict) and chat_template_kwargs:
        # vLLM/SGLang accept these as extra OpenAI-compatible body fields.
        # Keep them explicit in configuration because the key names are
        # model/template-specific (for example Qwen3.6 preserve_thinking).
        payload["chat_template_kwargs"] = deepcopy(chat_template_kwargs)
    apply_dgx_gateway_options(payload, config)


def apply_anthropic_options(payload: dict[str, Any], config: AiConfig) -> None:
    if config.reasoning_effort:
        payload["output_config"] = {"effort": config.reasoning_effort}
        payload["thinking"] = {"type": "adaptive", "display": "summarized"}


def unique_list(values: list[Any]) -> list[Any]:
    result: list[Any] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def uses_chat_completions(config: AiConfig) -> bool:
    return str(getattr(config, "wire_api", "") or "").strip().lower() in {
        "chat",
        "chat_completion",
        "chat_completions",
        "chat/completions",
    }


def uses_anthropic_messages(config: AiConfig) -> bool:
    return str(getattr(config, "wire_api", "") or "").strip().lower() in {
        "anthropic",
        "anthropic_messages",
        "messages",
        "claude_messages",
    }


def payload_diagnostics(payload: dict[str, Any]) -> dict[str, Any]:
    input_list = payload.get("input")
    if input_list is None:
        input_list = payload.get("messages")
    input_items = input_list if isinstance(input_list, list) else []
    input_types = [str(item.get("type") or item.get("role") or "?") for item in input_items if isinstance(item, dict)]
    function_outputs = [
        item
        for item in input_items
        if isinstance(item, dict) and (item.get("type") == "function_call_output" or item.get("role") == "tool")
    ]
    request_chars = encoded_json_length(payload)
    return {
        "request_chars": request_chars,
        "estimated_context_tokens": estimate_tokens_from_chars(request_chars),
        "input_item_count": len(input_items),
        "input_tail_types": input_types[-8:],
        "function_call_output_count": len(function_outputs),
        "input_image_count": count_input_images(payload),
        "has_reasoning_encrypted_content_include": "reasoning.encrypted_content" in (payload.get("include") or []),
    }


def retry_payload_compactor(
    payload: dict[str, Any],
    max_tool_output_chars: int = 6_000,
    on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    on_context_capture: ContextCaptureCallback | None = None,
    context_capture: dict[str, Any] | None = None,
    round_index: int = 0,
    transport: str = "responses",
) -> Callable[[int], Awaitable[None]]:
    async def compact(attempt: int) -> None:
        before = encoded_json_length(payload)
        level = max(1, attempt // RETRY_PAYLOAD_COMPACT_EVERY)
        details = compact_payload_for_retry(
            payload,
            attempt=attempt,
            level=level,
            max_tool_output_chars=max_tool_output_chars,
        )
        after = encoded_json_length(payload)
        if on_context_capture is not None and context_capture is not None and after != before:
            recaptured = await capture_context_payload(on_context_capture, payload, round_index, transport)
            if recaptured:
                context_capture.clear()
                context_capture.update(recaptured)
        if on_context_compacted is None:
            return
        await on_context_compacted(
            {
                "scope": "provider_retry_payload",
                "message": (
                    "Provider request payload compacted after repeated retryable errors. "
                    "The full events.jsonl and pinned BoxMini context are unchanged."
                ),
                "retry_attempt": attempt,
                "retry_compaction_level": level,
                "compacted_user_context_sections": details["user_context_sections"],
                "compacted_tool_outputs": details["tool_outputs"],
                "compacted_image_messages": details["image_messages"],
                "protected_latest_tool_output": details["protected_latest_tool_output"],
                "estimated_chars_before": before,
                "estimated_chars_after": after,
                "max_context_chars": details["event_log_target_chars"],
            }
        )

    return compact


def compact_payload_for_retry(
    payload: dict[str, Any],
    attempt: int,
    level: int,
    max_tool_output_chars: int,
) -> dict[str, Any]:
    input_list = payload.get("input")
    if input_list is None:
        input_list = payload.get("messages")
    if not isinstance(input_list, list):
        return {
            "attempt": attempt,
            "user_context_sections": 0,
            "image_messages": 0,
            "tool_outputs": 0,
            "protected_latest_tool_output": False,
            "event_log_target_chars": retry_event_log_target_chars(level),
        }

    target_chars = retry_event_log_target_chars(level)
    image_messages = degrade_all_image_messages(input_list)
    user_context_sections = compact_input_user_contexts(input_list, target_chars=target_chars)
    tool_output_chars = max(
        RETRY_PAYLOAD_MIN_TOOL_OUTPUT_CHARS,
        min(max_tool_output_chars, MAX_ACTIVE_TOOL_OUTPUT_CHARS) // (2 ** max(1, level)),
    )
    tool_outputs, protected_latest = compact_retry_tool_outputs(input_list, max_chars=tool_output_chars)
    return {
        "attempt": attempt,
        "user_context_sections": user_context_sections,
        "image_messages": image_messages,
        "tool_outputs": tool_outputs,
        "protected_latest_tool_output": protected_latest,
        "event_log_target_chars": target_chars,
    }


def retry_event_log_target_chars(level: int) -> int:
    divisor = 2 ** max(0, level - 1)
    return max(RETRY_PAYLOAD_MIN_EVENT_LOG_TARGET_CHARS, RETRY_PAYLOAD_EVENT_LOG_TARGET_CHARS // divisor)


def compact_input_user_contexts(input_list: list[dict[str, Any]], target_chars: int) -> int:
    compacted = 0
    for item in input_list:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if isinstance(content, str):
            new_content, changed = compact_context_string_for_retry(content, target_chars=target_chars)
            if changed:
                item["content"] = new_content
                compacted += 1
            continue
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                continue
            new_text, changed = compact_context_string_for_retry(part["text"], target_chars=target_chars)
            if changed:
                part["text"] = new_text
                compacted += 1
    return compacted


def degrade_all_image_messages(input_list: list[dict[str, Any]]) -> int:
    degraded = 0
    for index, item in enumerate(input_list):
        if not isinstance(item, dict):
            continue
        before = count_input_images(item)
        if before <= 0:
            continue
        degrade_image_messages(input_list, [index])
        after = count_input_images(item)
        if after < before:
            degraded += 1
    return degraded


def compact_context_string_for_retry(text: str, target_chars: int) -> tuple[str, bool]:
    for marker in (
        "Curated dashboard event log JSON for model context:\n",
        "Curated deterministic event log for summarization:\n",
        DASHBOARD_HISTORICAL_PREFIX,
    ):
        marker_index = text.find(marker)
        if marker_index < 0:
            continue
        json_start = marker_index + len(marker)
        json_end = find_context_json_end(text, json_start)
        json_text = text[json_start:json_end].strip()
        compacted_json = compact_json_events_text_for_retry(json_text, target_chars=target_chars)
        if compacted_json is None or compacted_json == json_text:
            return text, False
        return f"{text[:json_start]}{compacted_json}{text[json_end:]}", True

    stripped = text.strip()
    if len(stripped) <= target_chars or not stripped.startswith(("[", "{")):
        return text, False
    compacted_json = compact_json_events_text_for_retry(stripped, target_chars=target_chars)
    if compacted_json is None or compacted_json == stripped:
        return text, False
    leading = text[: len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()) :]
    return f"{leading}{compacted_json}{trailing}", True


def find_context_json_end(text: str, start: int) -> int:
    candidates = []
    for delimiter in ("\n\nUser request:\n", "\n\nMaximum memory length:"):
        index = text.find(delimiter, start)
        if index >= 0:
            candidates.append(index)
    return min(candidates) if candidates else len(text)


def compact_json_events_text_for_retry(json_text: str, target_chars: int) -> str | None:
    try:
        parsed = json.loads(json_text)
    except json.JSONDecodeError:
        return None
    compacted = compact_context_value_for_retry(parsed, target_chars=target_chars)
    encoded = json.dumps(compacted, ensure_ascii=True, default=str)
    if len(encoded) >= len(json_text):
        return None
    return encoded


def compact_context_value_for_retry(value: Any, target_chars: int) -> Any:
    if isinstance(value, dict) and value.get("section") == "HISTORICAL_TIMELINE":
        events = value.get("events")
        if isinstance(events, list) and all(isinstance(item, dict) for item in events):
            compacted = dict(value)
            compacted["events"] = compact_event_list_for_retry(events, target_chars=target_chars)
            compacted["compacted_for_model"] = True
            compacted["compaction_note"] = (
                "Older past events were summarized for context size; full events.jsonl is unchanged."
            )
            return compacted
    if isinstance(value, list) and all(isinstance(item, dict) for item in value):
        return compact_event_list_for_retry(value, target_chars=target_chars)
    compacted = compact_value(value, path="retry_payload")
    if encoded_json_length(compacted) <= target_chars:
        return compacted
    return {
        "type": "retry_payload_summary",
        "message": (
            "Large context was summarized during provider retries. "
            "The complete value remains in the harness run files."
        ),
        "summary": compact_value(compacted, path="retry_payload.summary"),
    }


def compact_event_list_for_retry(events: list[dict[str, Any]], target_chars: int) -> list[dict[str, Any]]:
    latest_tool_index = latest_event_index_by_type(events, "mcp_tool_result")
    protected_event = events[latest_tool_index] if latest_tool_index is not None else None
    checkpoint = next((event for event in events if event.get("type") == "run_context_checkpoint"), None)
    stale_indices = stale_state_snapshot_indices(events)
    memory = build_run_memory(events)
    memory.update(
        {
            "type": "retry_payload_memory",
            "message": (
                "Older run history was compacted again during repeated provider retries. "
                "Pinned Harness context is still sent separately, and complete events.jsonl is unchanged."
            ),
            "source_event_count": len(events),
            "target_context_chars": target_chars,
        }
    )

    selected_reversed: list[dict[str, Any]] = []
    protected_encoded = encoded_json_length(protected_event) if protected_event is not None else 0
    budget = max(target_chars, protected_encoded + 4_000)
    current_chars = encoded_json_length([memory]) + protected_encoded
    if checkpoint is not None:
        current_chars += encoded_json_length(checkpoint) + 2

    for index in range(len(events) - 1, -1, -1):
        if latest_tool_index is not None and index == latest_tool_index:
            continue
        if events[index].get("type") == "run_context_checkpoint":
            continue
        if index in stale_indices:
            continue
        event = compact_event_for_retry(events[index])
        event_chars = encoded_json_length(event) + 2
        if selected_reversed and current_chars + event_chars > budget:
            break
        selected_reversed.append(event)
        current_chars += event_chars

    selected = list(reversed(selected_reversed))
    if checkpoint is not None:
        selected.insert(0, checkpoint)
    if protected_event is not None and not any(item is protected_event for item in selected):
        insert_index = len(selected)
        for index, event in enumerate(selected):
            if event_sort_key(event) > event_sort_key(protected_event):
                insert_index = index
                break
        protected_copy = dict(protected_event)
        protected_copy["_protected_latest_tool_output"] = True
        protected_copy["_protection_note"] = "Latest tool result kept untrimmed during retry-time compaction."
        selected.insert(insert_index, protected_copy)

    memory["retained_recent_event_count"] = len(selected)
    memory["omitted_event_count"] = max(0, len(events) - len(selected))
    return [memory, *selected]


def compact_event_for_retry(event: dict[str, Any]) -> dict[str, Any]:
    if event.get("type") == "run_context_checkpoint":
        return dict(event)
    return {str(key): compact_value(value, path=f"retry_event.{key}") for key, value in event.items()}


def latest_event_index_by_type(events: list[dict[str, Any]], event_type: str) -> int | None:
    for index in range(len(events) - 1, -1, -1):
        if events[index].get("type") == event_type:
            return index
    return None


def event_sort_key(event: dict[str, Any]) -> str:
    return str(event.get("ts") or event.get("t") or "")


def compact_retry_tool_outputs(input_list: list[dict[str, Any]], max_chars: int) -> tuple[int, bool]:
    protected_indices = latest_tool_output_batch_indices(input_list)
    call_names = function_call_names_by_id(input_list)
    compacted_count = 0
    protected_latest = False

    for index, item in enumerate(input_list):
        if not isinstance(item, dict):
            continue
        is_latest_batch = index in protected_indices
        compacted_here = False
        if item.get("type") == "function_call_output":
            compacted_here = compact_single_tool_output(
                item,
                key="output",
                max_chars=max_chars,
                tool=call_names.get(str(item.get("call_id") or ""), str(item.get("call_id") or "") or "tool"),
            )
        elif item.get("role") == "tool":
            compacted_here = compact_single_tool_output(
                item,
                key="content",
                max_chars=max_chars,
                tool=call_names.get(str(item.get("tool_call_id") or ""), str(item.get("tool_call_id") or "") or "tool"),
            )
        elif is_anthropic_tool_result_message(item):
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    continue
                call_id = str(part.get("tool_use_id") or "")
                tool = call_names.get(call_id, call_id or "tool")
                compacted_here = compact_single_tool_output(part, key="content", max_chars=max_chars, tool=tool) or compacted_here
        if compacted_here:
            compacted_count += 1
        else:
            protected_latest = protected_latest or is_latest_batch

    return compacted_count, protected_latest


def compact_single_tool_output(item: dict[str, Any], key: str, max_chars: int, tool: str) -> bool:
    output = item.get(key)
    if not isinstance(output, str):
        return False
    if len(output) <= max_chars:
        return False
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError:
        parsed = output
    compacted, _details = compact_tool_output_for_model(tool, parsed, max_chars=max_chars)
    compacted_output = json.dumps(compacted, ensure_ascii=True, default=str)
    if len(compacted_output) > max_chars:
        compacted = force_compact_tool_output(tool, compacted, max_chars=max_chars)
        compacted_output = json.dumps(compacted, ensure_ascii=True, default=str)
    item[key] = compacted_output
    return True


def preview_response_body(body: str, limit: int = 220) -> str:
    text = " ".join(str(body or "").split())
    if looks_like_html(text):
        return summarize_html_error(text)
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}... [truncated; {len(text)} chars]"


def _duplicate_response_stream_payload_removed(payload: dict[str, Any]) -> dict[str, Any]:
    """Compatibility alias retained only to avoid duplicate public definitions."""
    return response_stream_payload(payload)


async def _duplicate_decode_response_event_stream_removed(lines: AsyncIterable[str]) -> dict[str, Any]:
    """Return the canonical Response object from an OpenAI Responses SSE stream."""
    latest_response: dict[str, Any] | None = None
    async for raw_line in lines:
        line = str(raw_line or "").strip()
        if not line or line.startswith(":") or not line.startswith("data:"):
            continue
        encoded = line[5:].strip()
        if not encoded or encoded == "[DONE]":
            continue
        try:
            event = json.loads(encoded)
        except json.JSONDecodeError as exc:
            raise RetryableProviderStreamError(
                f"Provider returned an invalid Responses stream event: {encoded[:220]}"
            ) from exc
        if not isinstance(event, dict):
            continue
        event_type = str(event.get("type") or "")
        response = event.get("response")
        if isinstance(response, dict):
            latest_response = response
        if event_type == "response.completed":
            if not isinstance(response, dict):
                raise RetryableProviderStreamError("Responses stream completed without a response object")
            return response
        if event_type == "response.incomplete":
            if not isinstance(response, dict):
                raise RetryableProviderStreamError("Responses stream ended incomplete without a response object")
            return response
        if event_type in {"response.failed", "error"}:
            error = event.get("error")
            if not error and isinstance(response, dict):
                error = response.get("error")
            if isinstance(error, dict):
                message = error.get("message") or error.get("code") or json.dumps(error, ensure_ascii=True)
            else:
                message = str(error or event_type)
            if is_retryable_provider_stream_error(error):
                raise RetryableProviderStreamError(f"Provider Responses stream failed: {message}")
            raise RuntimeError(f"Provider Responses stream failed: {message}")
    if isinstance(latest_response, dict) and latest_response.get("status") in {"completed", "incomplete"}:
        return latest_response
    raise RetryableProviderStreamError("Provider Responses stream ended before a completion event")


def response_stream_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Enable Responses SSE without mutating the caller's reusable retry payload."""
    streamed = responses_cache_wire_payload(payload)
    streamed["stream"] = True
    return streamed


def responses_cache_wire_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Mark stable endpoints on a wire copy, leaving opaque provider items intact.

    Retain the first and three latest eligible history boundaries (four write
    slots). The changing guide/state suffix gets neither a marker nor a write.
    Captures and HTTP requests use this same projection.
    """
    wire = deepcopy(payload)
    if (wire.get("prompt_cache_options") or {}).get("mode") != "explicit":
        return wire
    def has_heap_markers(value):
        if isinstance(value, dict):
            return "prompt_cache_breakpoint" in value or any(has_heap_markers(item) for item in value.values())
        return isinstance(value, list) and any(has_heap_markers(item) for item in value)
    if has_heap_markers(wire.get("input", [])):
        # The HEAP engine already selected its saved/current boundaries. Keep
        # the exact captured request; legacy marker selection must not replace
        # them or mark a native CURRENT_STATE content block.
        return wire
    eligible = []
    for item in wire.get("input", []):
        if is_response_guide_message(item) or is_dashboard_current_state_message(item):
            continue
        key = "output" if item.get("type") == "function_call_output" else "content"
        if key == "content" and item.get("role") not in {"user", "developer"}:
            continue
        value = item.get(key)
        if isinstance(value, str):
            item[key] = [{"type": "input_text", "text": value}]
        blocks = item.get(key)
        if not isinstance(blocks, list) or not blocks:
            continue
        for block in blocks:
            block.pop("prompt_cache_breakpoint", None)
        if blocks[-1].get("type") == "input_text":
            eligible.append(blocks[-1])
    if eligible:
        selected = [eligible[0], *eligible[-3:]]
        for block in selected:
            block["prompt_cache_breakpoint"] = {"mode": "explicit"}
    return wire


def disable_response_explicit_cache(payload):
    """Remove only optional wire cache fields, preserving all conversation data."""
    payload.pop("prompt_cache_options", None)
    for item in payload.get("input", []):
        for key in ("content", "output"):
            blocks = item.get(key)
            if isinstance(blocks, list):
                for block in blocks:
                    if isinstance(block, dict):
                        block.pop("prompt_cache_breakpoint", None)


def response_cache_fields_unsupported(error: Any) -> bool:
    text = str(error).lower()
    return (any(name in text for name in ("prompt_cache_breakpoint", "prompt_cache_options"))
            and any(word in text for word in ("not supported", "unsupported", "unknown parameter")))


NON_RETRYABLE_STREAM_ERROR_MARKERS = (
    "authentication",
    "billing",
    "context_length",
    "credit",
    "invalid_api_key",
    "invalid_model",
    "invalid_request",
    "model_not_found",
    "permission",
    "quota",
    "request_too_large",
)


def is_retryable_provider_stream_error(error: Any) -> bool:
    """Classify errors delivered as SSE events instead of HTTP statuses."""
    if isinstance(error, dict):
        description = json.dumps(error, ensure_ascii=True, default=str)
    else:
        description = str(error or "")
    normalized = description.lower().replace(" ", "_").replace("-", "_")
    return not any(marker in normalized for marker in NON_RETRYABLE_STREAM_ERROR_MARKERS)


async def decode_response_event_stream(lines: AsyncIterable[str]) -> dict[str, Any]:
    """Return the canonical Response object from an OpenAI Responses SSE stream."""
    latest_response: dict[str, Any] | None = None
    output_seen = False
    async for raw_line in lines:
        line = str(raw_line or "").strip()
        if not line or line.startswith(":") or not line.startswith("data:"):
            continue
        encoded = line[5:].strip()
        if not encoded or encoded == "[DONE]":
            continue
        try:
            event = json.loads(encoded)
        except json.JSONDecodeError as exc:
            raise RetryableProviderStreamError(
                f"Provider returned an invalid Responses stream event: {encoded[:220]}"
            ) from exc
        if not isinstance(event, dict):
            continue
        event_type = str(event.get("type") or "")
        if event_type.startswith(("response.output", "response.function_call_arguments", "response.reasoning")):
            output_seen = True
        response = event.get("response")
        if isinstance(response, dict):
            latest_response = response
        if event_type == "response.completed":
            if not isinstance(response, dict):
                raise RetryableProviderStreamError("Responses stream completed without a response object")
            return response
        if event_type == "response.incomplete":
            if not isinstance(response, dict):
                raise RetryableProviderStreamError("Responses stream ended incomplete without a response object")
            return response
        if event_type in {"response.failed", "error"}:
            error = event.get("error")
            if not error and isinstance(response, dict):
                error = response.get("error")
            if isinstance(error, dict):
                message = error.get("message") or error.get("code") or json.dumps(error, ensure_ascii=True)
            else:
                message = str(error or event_type)
            if response_cache_fields_unsupported(message) and not output_seen and not (latest_response or {}).get("output"):
                raise ResponseCacheUnsupportedError(f"Provider Responses stream failed: {message}")
            if is_retryable_provider_stream_error(error):
                raise RetryableProviderStreamError(f"Provider Responses stream failed: {message}")
            raise RuntimeError(f"Provider Responses stream failed: {message}")
    if isinstance(latest_response, dict) and latest_response.get("status") in {"completed", "incomplete"}:
        return latest_response
    raise RetryableProviderStreamError("Provider Responses stream ended before a completion event")


def looks_like_html(text: str) -> bool:
    lowered = text[:500].lower()
    return "<!doctype html" in lowered or "<html" in lowered or "<body" in lowered


def summarize_html_error(text: str) -> str:
    title = extract_html_tag_text(text, "title")
    heading = extract_html_tag_text(text, "h1")
    cloudflare_code = re.search(r"Error code\\s*(\\d{3})", text, flags=re.IGNORECASE)
    code_text = f"HTTP {cloudflare_code.group(1)}" if cloudflare_code else ""
    parts = [part for part in (title, heading, code_text) if part]
    if not parts:
        return "HTML error page returned by provider gateway."
    deduped = []
    for part in parts:
        if part not in deduped:
            deduped.append(part)
    return "Provider returned an HTML gateway error page: " + " / ".join(deduped)


def extract_html_tag_text(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", text, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    value = re.sub(r"<[^>]+>", " ", match.group(1))
    return " ".join(value.split())


def extract_response_text(data: dict[str, Any]) -> str:
    if isinstance(data.get("output_text"), str):
        return data["output_text"].strip()
    parts = []
    for item in data.get("output", []) or []:
        for content in item.get("content", []) or []:
            if content.get("type") in {"output_text", "text"} and content.get("text"):
                parts.append(str(content["text"]))
    if parts:
        return "\n".join(parts).strip()
    return ""


async def emit_response_text(
    data: dict[str, Any],
    round_index: int,
    emitted_texts: set[str],
    on_text: Callable[[str, int], Awaitable[None]] | None,
) -> None:
    if on_text is None:
        return
    text = extract_response_text(data).strip()
    if not text or text in emitted_texts:
        return
    emitted_texts.add(text)
    await on_text(text, round_index)


def format_pinned_context(pinned_context: str | Callable[[], str] | None) -> str:
    if callable(pinned_context):
        pinned_context = pinned_context()
    text = (pinned_context or "").strip()
    if not text:
        return ""
    return (
        "Pinned Harness operating context. This is authoritative and is resent before every "
        "model reasoning turn; do not treat the compacted event log as replacing it. The "
        "`Turn-Scoped Detailed Guide Expansions` section is the current detailed guide set "
        "and may be replaced by the harness guide-context tool.\n"
        f"{text}\n\n"
    )


def context_compaction_strategy(config: AiConfig) -> str:
    """Return the effective context strategy for comparable run metrics."""

    if uses_chat_completions(config) or uses_anthropic_messages(config):
        return "dashboard"
    if bool(getattr(config, "native_response_compaction_enabled", False)):
        return "dashboard+native_responses"
    return "dashboard"


def apply_response_context_options(payload: dict[str, Any], config: AiConfig) -> None:
    """Opt into OpenAI Responses server-side compaction when explicitly enabled."""

    if uses_chat_completions(config) or uses_anthropic_messages(config):
        return
    from .prompt_cache import prompt_cache_mode
    if (prompt_cache_mode(config) == "explicit"
            and any(is_dashboard_current_state_message(item) for item in payload.get("input", []) if isinstance(item, dict))
            and re.match(r"^gpt-(?:5\.6(?:[-.]|$)|6(?:[-.]|$))", str(config.model or ""))):
        payload["prompt_cache_options"] = {"mode": "explicit", "ttl": "30m"}
    if not bool(getattr(config, "native_response_compaction_enabled", False)):
        return
    threshold = max(1, int(getattr(config, "native_response_compaction_threshold", 200_000) or 0))
    payload["context_management"] = [{"type": "compaction", "compact_threshold": threshold}]


def payload_context_compaction_strategy(payload: dict[str, Any] | None) -> str:
    if isinstance(payload, dict) and isinstance(payload.get("context_management"), list):
        if any(
            isinstance(item, dict) and item.get("type") == "compaction"
            for item in payload["context_management"]
        ):
            return "dashboard+native_responses"
    return "dashboard"


def instructions_with_pinned_context(
    instructions: str,
    pinned_context: str | Callable[[], str] | None,
) -> str:
    pinned = format_pinned_context(pinned_context).strip()
    if not pinned:
        return instructions
    return f"{instructions}\n\n{pinned}"


def stable_instructions_and_volatile_message(
    instructions: str,
    pinned_context: str | Callable[[], str] | None,
    current: dict[str, Any],
    *,
    conversation_turn: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """Separate reusable rules from state and turn-scoped guide material."""

    pinned = pinned_context() if callable(pinned_context) else pinned_context or ""
    stable_pinned, turn_guides = split_pinned_context(pinned.strip())
    selected_guides, guide_feedback = split_turn_guides(turn_guides)
    stable_instructions = instructions_with_pinned_context(instructions, stable_pinned)
    volatile = current_state_message(
        current,
        conversation_turn=conversation_turn,
    )["content"]
    if selected_guides:
        volatile += "\n\nCURRENT_OPERATING_GUIDES (turn-scoped, replaceable):\n" + selected_guides
    if guide_feedback:
        volatile += "\n\n" + guide_feedback
    return stable_instructions, {"role": "user", "content": volatile}


def response_guide_message(selected_guides: str, guide_feedback: str) -> dict[str, Any]:
    sections = [DASHBOARD_GUIDES_PREFIX + (selected_guides or "(none)")]
    if guide_feedback:
        sections.append(guide_feedback)
    return {"role": "developer", "content": "\n\n".join(sections)}


def chat_guide_message(selected_guides: str, guide_feedback: str) -> dict[str, Any]:
    return {"role": "system", "content": response_guide_message(selected_guides, guide_feedback)["content"]}


def anthropic_system_blocks(instructions: str, selected_guides: str, guide_feedback: str) -> list[dict[str, str]]:
    guide = response_guide_message(selected_guides, guide_feedback)["content"]
    return [{"type": "text", "text": instructions}, {"type": "text", "text": guide}]


def dashboard_context_sections(
    events: list[dict[str, Any]],
    prompt: str,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Build explicit current-vs-history sections for every provider wire format."""

    current = build_authoritative_current_state(events)
    history = build_historical_timeline(events)
    request = f"{DASHBOARD_REQUEST_PREFIX}{prompt}"
    return current, history, request


def current_state_message(
    current: dict[str, Any],
    *,
    role: str = "user",
    conversation_turn: int | None = None,
    objective_reference: str | None = None,
) -> dict[str, Any]:
    snapshot = deepcopy(current_state_for_model(current))
    # Turn identity remains in sessions, response context and tool-result
    # telemetry. It need not be repeated in the model's state snapshot.
    snapshot.pop("_dashboard_conversation", None)
    pending = snapshot.get("PENDING_OBJECTIVE")
    if isinstance(pending, dict) and pending.get("objective"):
        reference = objective_reference
        if not reference:
            reference = (
                "SYSTEM_ACTIVE_GOAL" if pending.get("status") == "active"
                else "CURRENT_USER_REQUEST" if pending.get("status") == "request"
                else None
            )
        pending.pop("objective")
        if reference:
            pending["objective_reference"] = reference
        # The full completion criteria and new-run rule live in ACTIVE_GOAL or
        # CURRENT_USER_REQUEST. They do not belong in the replaceable snapshot.
        pending.pop("completion_rule", None)
        pending.pop("run_execution_rule", None)
    return {
        "role": role,
        "content": DASHBOARD_CURRENT_STATE_PREFIX
        + json.dumps(snapshot, ensure_ascii=True, default=str, separators=(",", ":")),
    }


def historical_context_message(
    history: dict[str, Any], *, redact_text: str | None = None, request_text: str | None = None,
) -> dict[str, Any]:
    if redact_text or request_text:
        def redact(value: Any) -> Any:
            if isinstance(value, str):
                if redact_text and value.strip() == redact_text.strip():
                    return "See ACTIVE_GOAL above."
                if request_text and value.strip() == request_text.strip():
                    return "See CURRENT_USER_REQUEST above."
                return value
            if isinstance(value, list):
                return [redact(item) for item in value]
            if isinstance(value, dict):
                return {key: redact(item) for key, item in value.items()}
            return value
        history = redact(history)
    return {
        "role": "user",
        "content": DASHBOARD_HISTORICAL_PREFIX + json.dumps(history, ensure_ascii=True, default=str),
    }


def request_context_message(prompt: str) -> dict[str, Any]:
    return {
        "role": "user",
        "content": f"{DASHBOARD_REQUEST_PREFIX}{prompt}",
    }


def active_goal_text(current: dict[str, Any]) -> str:
    pending = current.get("PENDING_OBJECTIVE") or {}
    return str(pending.get("objective") or "").strip() if pending.get("status") == "active" else ""


def objective_context_messages(current: dict[str, Any], prompt: str) -> tuple[list[dict[str, Any]], str | None]:
    """Put the full active goal once before the historical transcript."""
    goal = active_goal_text(current)
    if not goal:
        pending = current.get("PENDING_OBJECTIVE") or {}
        request_reference = (
            "CURRENT_USER_REQUEST"
            if pending.get("status") == "request" and str(pending.get("objective") or "").strip() == prompt.strip()
            else None
        )
        return [request_context_message(prompt)], request_reference
    messages = [{"role": "user", "content": DASHBOARD_ACTIVE_GOAL_PREFIX + goal}]
    if prompt.strip() != goal:
        messages.append(request_context_message(prompt))
    return messages, "ACTIVE_GOAL"


def refresh_cached_active_goal(messages: list[dict[str, Any]], current: dict[str, Any]) -> None:
    """Keep one full goal at the front of the reusable Claude transcript."""
    goal = active_goal_text(current)
    first_user = next((item for item in messages if item.get("role") == "user"
                       and isinstance(item.get("content"), list)), None)
    for message in messages:
        if message.get("role") != "user" or not isinstance(message.get("content"), list):
            continue
        message["content"] = [
            block for block in message["content"]
            if not (block.get("type") == "text" and
                    str(block.get("text") or "").startswith(DASHBOARD_ACTIVE_GOAL_PREFIX))
        ]
        for block in message["content"]:
            if block.get("type") != "text" or not goal:
                continue
            if block.get("text") == DASHBOARD_REQUEST_PREFIX + goal:
                block["text"] = "PRIOR_USER_REQUEST: See ACTIVE_GOAL above."
            elif str(block.get("text") or "").startswith(DASHBOARD_HISTORICAL_PREFIX) and goal in block["text"]:
                try:
                    history = json.loads(block["text"][len(DASHBOARD_HISTORICAL_PREFIX):])
                except (TypeError, ValueError):
                    continue
                block["text"] = historical_context_message(history, redact_text=goal)["content"]
    if goal and first_user is not None:
        first_user["content"].insert(0, {"type": "text", "text": DASHBOARD_ACTIVE_GOAL_PREFIX + goal})


def replace_objective_context_messages(
    messages: list[dict[str, Any]], current: dict[str, Any], prompt: str,
    *, append_only: bool = False,
) -> str | None:
    """Refresh the leading objective and request if a tool changes the goal."""
    updated, reference = objective_context_messages(current, prompt)
    if append_only:
        for item in updated:
            predicate = is_dashboard_active_goal_message if is_dashboard_active_goal_message(item) else is_dashboard_request_message
            previous = next((old for old in reversed(messages) if predicate(old)), None)
            if previous != item:
                suffix_index = next((index for index, old in enumerate(messages)
                                     if is_response_guide_message(old) or is_dashboard_current_state_message(old)), len(messages))
                messages.insert(suffix_index, item)
        return reference
    first = next(
        (index for index, item in enumerate(messages)
         if is_dashboard_active_goal_message(item) or is_dashboard_request_message(item)),
        2 if messages and messages[0].get("role") == "system" else 0,
    )
    messages[:] = [
        item for item in messages
        if not is_dashboard_active_goal_message(item) and not is_dashboard_request_message(item)
    ]
    messages[first:first] = updated
    return reference


def annotate_recent_tool_result(
    result: Any,
    current_state: dict[str, Any],
    tool: str,
    *,
    conversation_turn: int | None = None,
    mcp_round: int | None = None,
) -> Any:
    """Timestamp tool output without changing its existing top-level fields."""

    if not isinstance(result, dict):
        return result
    annotated = dict(result)
    latest = current_state.get("LATEST_TOOL_RESULT")
    observed_at = None
    if isinstance(latest, dict) and latest.get("tool") == tool:
        observed_at = latest.get("observed_at")
    observed_at = observed_at or current_state.get("observed_through")
    annotated["_dashboard_temporal"] = {
        "section": "RECENT_TOOL_TRANSCRIPT",
        "temporal_semantics": "tool_result_observed_in_current_run",
        "observed_at": observed_at,
        "conversation_turn": conversation_turn,
        "mcp_round": mcp_round,
    }
    return annotated


def turn_scoped_context(
    pinned_context: str | Callable[[], str] | None,
) -> tuple[str, str, str]:
    """Return stable rules, selected guides and declaration feedback."""

    pinned = pinned_context() if callable(pinned_context) else pinned_context or ""
    stable_pinned, turn_guides = split_pinned_context(pinned.strip())
    selected_guides, guide_feedback = split_turn_guides(turn_guides)
    return stable_pinned, selected_guides, guide_feedback


def conversation_update_message(
    *,
    conversation_turn: int,
    mcp_round: int,
    stable_context: str | None,
    selected_guides: str | None,
    guide_feedback: str | None,
) -> dict[str, Any]:
    """Append changed dashboard context without rewriting a Responses prefix."""

    sections = [
        DASHBOARD_CONVERSATION_UPDATE_PREFIX
        + json.dumps(
            {
                "conversation_turn": conversation_turn,
                "after_mcp_round": mcp_round,
                "scope": "context_changes_only",
            },
            ensure_ascii=True,
        )
    ]
    if stable_context is not None:
        sections.append(
            "PINNED_CONTEXT_UPDATE (supersedes prior pinned context):\n"
            + (stable_context or "(none)")
        )
    if selected_guides is not None:
        sections.append(
            "CURRENT_OPERATING_GUIDES (current selection, supersedes prior selection):\n"
            + (selected_guides or "(none)")
        )
    if guide_feedback is not None:
        sections.append(
            "GUIDE_DECLARATION_FEEDBACK (current, supersedes prior feedback):\n"
            + (guide_feedback or "(none)")
        )
    return {"role": "user", "content": "\n\n".join(sections)}


def responses_prompt_cache_key(
    session_key: str | None,
    profile_id: str | None,
    model: str | None,
) -> str | None:
    """Return a bounded, non-identifying routing key for one Responses session."""

    if not session_key:
        return None
    identity = "\x1f".join((str(profile_id or ""), str(model or ""), session_key))
    return "droplogic:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:40]


def is_dashboard_current_state_message(item: dict[str, Any]) -> bool:
    return isinstance(item.get("content"), str) and item["content"].startswith(DASHBOARD_CURRENT_STATE_PREFIX)


def is_dashboard_active_goal_message(item: dict[str, Any]) -> bool:
    return isinstance(item.get("content"), str) and item["content"].startswith(DASHBOARD_ACTIVE_GOAL_PREFIX)


def is_dashboard_historical_message(item: dict[str, Any]) -> bool:
    return isinstance(item.get("content"), str) and item["content"].startswith(DASHBOARD_HISTORICAL_PREFIX)


def is_dashboard_request_message(item: dict[str, Any]) -> bool:
    return isinstance(item.get("content"), str) and item["content"].startswith(DASHBOARD_REQUEST_PREFIX)


def model_response_metrics(
    data: dict[str, Any],
    round_index: int,
    elapsed_seconds: float,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    output = data.get("output", []) or []
    output_types = [item.get("type") for item in output if isinstance(item, dict)]
    calls = extract_function_calls(data)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    input_details = usage.get("input_tokens_details")
    if not isinstance(input_details, dict):
        input_details = {}
    metrics = {
        "round": round_index,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "status": data.get("status"),
        # Preserve the complete provider usage object for post-hoc cache accounting.
        # Responses may include input_tokens_details and attribution.items.
        "raw_usage": deepcopy(usage),
        "output_types": output_types,
        "tool_calls": [call["name"] for call in calls],
        "tool_call_count": len(calls),
        "has_text": bool(extract_response_text(data)),
        "input_tokens": usage.get("input_tokens"),
        "cached_input_tokens": input_details.get("cached_tokens"),
        "cache_write_input_tokens": input_details.get("cache_write_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens")
        if isinstance(usage.get("output_tokens_details"), dict)
        else None,
        **reasoning_summary_metrics(data),
        "total_tokens": usage.get("total_tokens"),
        "explicit_cache_fallback": data.get("_cockpit_cache_fallback"),
        **provider_retry_metrics(data, elapsed_seconds),
        "context_compaction_strategy": payload_context_compaction_strategy(payload),
    }
    metrics.update(next_guides_metadata(data))
    if payload is not None:
        request_chars = encoded_json_length(payload)
        metrics.update(
            {
                "request_chars": request_chars,
                "estimated_context_tokens": estimate_tokens_from_chars(request_chars),
                "input_item_count": len(payload.get("input") if isinstance(payload.get("input"), list) else []),
                "input_image_count": count_input_images(payload),
                "context_breakdown": payload_context_breakdown(payload),
            }
        )
    return metrics


def chat_model_response_metrics(
    data: dict[str, Any],
    round_index: int,
    elapsed_seconds: float,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    calls = extract_chat_tool_calls(data)
    reasoning = extract_chat_reasoning(data)
    completion_details = usage.get("completion_tokens_details")
    output_details = usage.get("output_tokens_details")
    reasoning_tokens = None
    for details in (completion_details, output_details):
        if isinstance(details, dict) and isinstance(details.get("reasoning_tokens"), (int, float)):
            reasoning_tokens = details["reasoning_tokens"]
            break
    if reasoning_tokens is None and isinstance(usage.get("reasoning_tokens"), (int, float)):
        reasoning_tokens = usage["reasoning_tokens"]
    prompt_details = usage.get("prompt_tokens_details")
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    metrics = {
        "round": round_index,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "status": "completed",
        "raw_usage": deepcopy(usage),
        "output_types": ["chat.completion"],
        "tool_calls": [call["name"] for call in calls],
        "tool_call_count": len(calls),
        "has_text": bool(extract_chat_response_text(data)),
        "has_reasoning": bool(reasoning),
        "reasoning_summary_item_count": len(reasoning),
        "reasoning_summary_chars": sum(len(item) for item in reasoning),
        "reasoning_summary_heading_only": bool(reasoning)
        and all(is_heading_only_reasoning_summary(item) for item in reasoning),
        "input_tokens": usage.get("prompt_tokens") or usage.get("input_tokens"),
        "cached_input_tokens": prompt_details.get("cached_tokens"),
        "cache_write_input_tokens": prompt_details.get("cache_write_tokens"),
        "output_tokens": usage.get("completion_tokens") or usage.get("output_tokens"),
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": usage.get("total_tokens"),
        **provider_retry_metrics(data, elapsed_seconds),
        "context_compaction_strategy": payload_context_compaction_strategy(payload),
    }
    metrics.update(next_guides_metadata(data))
    if payload is not None:
        request_chars = encoded_json_length(payload)
        metrics.update(
            {
                "request_chars": request_chars,
                "estimated_context_tokens": estimate_tokens_from_chars(request_chars),
                "input_item_count": len(payload.get("messages") if isinstance(payload.get("messages"), list) else []),
                "input_image_count": count_input_images(payload),
                "context_breakdown": payload_context_breakdown(payload),
            }
        )
    return metrics


def anthropic_model_response_metrics(
    data: dict[str, Any],
    round_index: int,
    elapsed_seconds: float,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    calls = extract_anthropic_tool_calls(data)
    metrics = {
        **cache_usage_metrics(usage),
        "round": round_index,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "status": data.get("stop_reason") or "completed",
        "output_types": [item.get("type") for item in data.get("content", []) if isinstance(item, dict)],
        "tool_calls": [call["name"] for call in calls],
        "tool_call_count": len(calls),
        "has_text": bool(extract_anthropic_text(data)),
        "input_tokens": usage.get("input_tokens"),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "reasoning_tokens": usage.get("thinking_tokens"),
        "total_tokens": sum(
            value
            for value in [
                usage.get("input_tokens"),
                usage.get("cache_read_input_tokens"),
                usage.get("cache_creation_input_tokens"),
                usage.get("output_tokens"),
            ]
            if isinstance(value, (int, float))
        )
        or None,
        **provider_retry_metrics(data, elapsed_seconds),
        "context_compaction_strategy": payload_context_compaction_strategy(payload),
    }
    metrics.update(next_guides_metadata(data))
    if payload is not None:
        request_chars = encoded_json_length(payload)
        metrics.update(
            {
                "request_chars": request_chars,
                "estimated_context_tokens": estimate_tokens_from_chars(request_chars),
                "input_item_count": len(payload.get("messages") if isinstance(payload.get("messages"), list) else []),
                "input_image_count": count_input_images(payload),
                "context_breakdown": payload_context_breakdown(payload),
            }
        )
    return metrics


def provider_retry_metrics(data: dict[str, Any], elapsed_seconds: float) -> dict[str, Any]:
    """Expose retry accounting separately from provider/model processing time."""
    provider_attempts = max(1, int(data.get("_cockpit_retry_attempts") or 1))
    retry_wait_seconds = max(0.0, float(data.get("_cockpit_retry_wait_seconds") or 0.0))
    return {
        "provider_attempts": provider_attempts,
        "retry_attempts": max(0, provider_attempts - 1),
        "retry_wait_seconds": round(retry_wait_seconds, 3),
        "elapsed_excluding_retry_wait_seconds": round(max(0.0, elapsed_seconds - retry_wait_seconds), 3),
        **({"stream_requested": data["_cockpit_stream_requested"]}
           if "_cockpit_stream_requested" in data else {}),
        **({"stream_received": data["_cockpit_stream_received"]}
           if "_cockpit_stream_received" in data else {}),
    }


def measured_context_tokens(metrics: dict[str, Any]) -> int | None:
    """Normalize provider prompt usage for estimator calibration."""
    values = [metrics.get("input_tokens")]
    # Anthropic reports cached prompt portions separately. OpenAI-compatible
    # providers include cached tokens in prompt_tokens, so only add the
    # Anthropic-specific fields when present.
    if metrics.get("cache_read_input_tokens") is not None or metrics.get("cache_creation_input_tokens") is not None:
        values.extend(
            [
                metrics.get("cache_read_input_tokens"),
                metrics.get("cache_creation_input_tokens"),
            ]
        )
    known = [int(value) for value in values if isinstance(value, (int, float))]
    return sum(known) if known else None


def estimate_tokens_from_chars(
    chars: int | float | None,
    chars_per_token: float = DEFAULT_CONTEXT_CHARS_PER_TOKEN,
) -> int | None:
    try:
        value = int(chars or 0)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    ratio = normalized_context_chars_per_token(chars_per_token)
    return max(1, ceil(value / ratio))


def count_input_images(payload: Any) -> int:
    if isinstance(payload, dict):
        count = 1 if payload.get("type") == "input_image" or (
            payload.get("type") == "image" and isinstance(payload.get("source"), dict)
        ) or (payload.get("type") == "image_url" and isinstance(payload.get("image_url"), dict)) else 0
        return count + sum(count_input_images(value) for value in payload.values())
    if isinstance(payload, list):
        return sum(count_input_images(item) for item in payload)
    return 0


def image_wire_chars(payload: Any) -> int:
    """Return encoded image payload characters carried on the provider wire."""
    if isinstance(payload, dict):
        total = 0
        if payload.get("type") == "input_image":
            image_url = payload.get("image_url")
            if isinstance(image_url, str) and image_url.startswith("data:image/"):
                total += len(image_url)
        elif payload.get("type") == "image" and isinstance(payload.get("source"), dict):
            source = payload["source"]
            if source.get("type") == "base64":
                total += len(str(source.get("data") or ""))
        elif payload.get("type") == "image_url" and isinstance(payload.get("image_url"), dict):
            total += len(str(payload["image_url"].get("url") or ""))
        return total + sum(image_wire_chars(value) for value in payload.values())
    if isinstance(payload, list):
        return sum(image_wire_chars(item) for item in payload)
    return 0


def redact_image_wire_payload(payload: Any) -> Any:
    """Copy a payload while replacing inline image bytes with compact metadata."""
    if isinstance(payload, dict):
        copy = {key: redact_image_wire_payload(value) for key, value in payload.items()}
        if copy.get("type") == "input_image":
            image_url = copy.get("image_url")
            if isinstance(image_url, str) and image_url.startswith("data:image/"):
                mime = image_url.partition(";")[0].removeprefix("data:") or "image"
                copy["image_url"] = f"[{mime} bytes delivered as image input]"
        elif copy.get("type") == "image" and isinstance(copy.get("source"), dict):
            if copy["source"].get("type") == "base64":
                copy["source"]["data"] = "[bytes delivered as image input]"
        elif copy.get("type") == "image_url" and isinstance(copy.get("image_url"), dict):
            if str(copy["image_url"].get("url") or "").startswith("data:image/"):
                copy["image_url"]["url"] = "[bytes delivered as image input]"
        return copy
    if isinstance(payload, list):
        return [redact_image_wire_payload(item) for item in payload]
    return payload


def model_context_budget_chars(
    payload: Any,
    chars_per_token: float = DEFAULT_CONTEXT_CHARS_PER_TOKEN,
) -> int:
    """Estimate multimodal context without treating base64 as natural-language text."""
    ratio = normalized_context_chars_per_token(chars_per_token)
    image_count = count_input_images(payload)
    text_and_structure = encoded_json_length(redact_image_wire_payload(payload))
    return text_and_structure + int(image_count * IMAGE_CONTEXT_TOKEN_BUDGET * ratio)


def payload_context_breakdown(payload: dict[str, Any]) -> list[dict[str, Any]]:
    buckets = {
        "instructions": {
            "label": "Instructions",
            "chars": len(str(payload.get("instructions") or "")) + encoded_json_length(payload.get("system") or ""),
        },
        "tools_schema": {"label": "Tool Schema", "chars": encoded_json_length(payload.get("tools") or [])},
        "user_context": {"label": "Guide/Event Log", "chars": 0},
        "guides": {"label": "Selected Guides", "chars": 0},
        "volatile_state": {"label": "Current State / Turn Guides", "chars": 0},
        "model_history": {"label": "Model History", "chars": 0},
        "tool_outputs": {"label": "Tool Outputs", "chars": 0},
        "images": {"label": "Images", "chars": 0, "count": 0, "estimated_tokens": 0},
        "overhead": {"label": "Overhead", "chars": 0},
    }
    input_list = payload.get("input")
    if input_list is None:
        input_list = payload.get("messages")
    if isinstance(input_list, list):
        for item in input_list:
            if not isinstance(item, dict):
                buckets["overhead"]["chars"] += encoded_json_length(item)
                continue
            item_type = str(item.get("type") or "")
            role = str(item.get("role") or "")
            if item_type == "function_call_output" or role == "tool":
                buckets["tool_outputs"]["chars"] += encoded_json_length(item)
                continue
            if item_type in {"function_call", "message"} or role == "assistant":
                buckets["model_history"]["chars"] += encoded_json_length(item)
                continue
            if role == "system":
                if isinstance(item.get("content"), str) and item["content"].startswith(DASHBOARD_GUIDES_PREFIX):
                    buckets["guides"]["chars"] += encoded_json_length(item)
                else:
                    buckets["instructions"]["chars"] += encoded_json_length(item)
                continue
            if role == "developer" and isinstance(item.get("content"), str) and item["content"].startswith(DASHBOARD_GUIDES_PREFIX):
                buckets["guides"]["chars"] += encoded_json_length(item)
                continue
            if role == "user":
                if is_anthropic_tool_result_message(item):
                    buckets["tool_outputs"]["chars"] += encoded_json_length(item)
                    continue
                content = item.get("content")
                text_chars, image_chars, image_count = input_content_breakdown(content)
                volatile_chars = volatile_context_chars(content)
                tool_result_chars = mixed_tool_result_chars(content)
                buckets["volatile_state"]["chars"] += volatile_chars
                buckets["tool_outputs"]["chars"] += tool_result_chars
                buckets["user_context"]["chars"] += max(
                    0, text_chars - volatile_chars - tool_result_chars
                )
                buckets["images"]["chars"] += image_chars
                buckets["images"]["count"] += image_count
                buckets["images"]["estimated_tokens"] += image_count * IMAGE_CONTEXT_TOKEN_BUDGET
                buckets["overhead"]["chars"] += max(0, encoded_json_length(item) - text_chars - image_chars)
                continue
            buckets["overhead"]["chars"] += encoded_json_length(item)
    known = sum(int(item.get("chars") or 0) for item in buckets.values())
    total = encoded_json_length(payload)
    buckets["overhead"]["chars"] += max(0, total - known)
    system = payload.get("system")
    if isinstance(system, list):
        for block in system:
            if isinstance(block, dict) and str(block.get("text") or "").startswith(DASHBOARD_GUIDES_PREFIX):
                size = encoded_json_length(block)
                buckets["instructions"]["chars"] -= size
                buckets["guides"]["chars"] += size
    return [value for value in buckets.values() if int(value.get("chars") or 0) > 0 or value.get("count")]


def is_anthropic_tool_result_message(item: dict[str, Any]) -> bool:
    content = item.get("content")
    if not isinstance(content, list) or not content:
        return False
    return all(isinstance(part, dict) and part.get("type") == "tool_result" for part in content)


def input_content_breakdown(content: Any) -> tuple[int, int, int]:
    if isinstance(content, str):
        return len(content), 0, 0
    if not isinstance(content, list):
        return encoded_json_length(content), 0, 0
    text_chars = 0
    image_chars = 0
    image_count = 0
    for part in content:
        if not isinstance(part, dict):
            text_chars += encoded_json_length(part)
            continue
        if part.get("type") in {"input_image", "image", "image_url"}:
            image_count += 1
            image_chars += encoded_json_length(part)
        else:
            text_chars += encoded_json_length(part)
    return text_chars, image_chars, image_count


def volatile_context_chars(content: Any) -> int:
    if isinstance(content, str):
        return len(content) if content.startswith(DASHBOARD_CURRENT_STATE_PREFIX) else 0
    if not isinstance(content, list):
        return 0
    return sum(
        encoded_json_length(part)
        for part in content
        if isinstance(part, dict)
        and part.get("type") == "text"
        and str(part.get("text") or "").startswith(DASHBOARD_CURRENT_STATE_PREFIX)
    )


def mixed_tool_result_chars(content: Any) -> int:
    if not isinstance(content, list):
        return 0
    return sum(
        encoded_json_length(part)
        for part in content
        if isinstance(part, dict) and part.get("type") == "tool_result"
    )


def pop_model_attachments(result: Any) -> tuple[Any, list[dict[str, Any]]]:
    if not isinstance(result, dict):
        return result, []
    result.pop(TOOL_CALL_EVENT_ID_KEY, None)
    attachments = result.pop(MODEL_ATTACHMENTS_KEY, [])
    if not isinstance(attachments, list):
        attachments = []
    return result, [item for item in attachments if isinstance(item, dict)]


def model_attachment_messages(tool: str, call_id: str, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    messages = []
    for attachment in attachments:
        if attachment.get("type") != "input_image":
            continue
        base64_value = str(attachment.get("base64") or "")
        mime_type = str(attachment.get("mime_type") or "image/png")
        if not base64_value:
            continue
        artifact = attachment.get("artifact") if isinstance(attachment.get("artifact"), dict) else {}
        label = str(attachment.get("label") or artifact.get("path") or "visualizer frame")
        description = (
            f"Image attached from MCP tool {tool} ({call_id}): {label}. "
            f"Artifact: {artifact.get('path') or 'not recorded'}. "
            "Use it for visual inspection in this model round."
        )
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": description},
                    {"type": "input_image", "image_url": f"data:{mime_type};base64,{base64_value}"},
                ],
            }
        )
    return messages


def anthropic_attachment_blocks(tool: str, call_id: str, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    blocks = []
    for attachment in attachments:
        if attachment.get("type") != "input_image" or not attachment.get("base64"):
            continue
        artifact = attachment.get("artifact") if isinstance(attachment.get("artifact"), dict) else {}
        label = str(attachment.get("label") or artifact.get("path") or "visualizer frame")
        blocks.extend([
            {"type": "text", "text": f"Image from MCP tool {tool} ({call_id}): {label}. Inspect this frame now."},
            {"type": "image", "source": {
                "type": "base64",
                "media_type": str(attachment.get("mime_type") or "image/png"),
                "data": str(attachment["base64"]),
            }},
        ])
    return blocks


def chat_attachment_messages(tool: str, call_id: str, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    messages = []
    for attachment in attachments:
        if attachment.get("type") != "input_image" or not attachment.get("base64"):
            continue
        artifact = attachment.get("artifact") if isinstance(attachment.get("artifact"), dict) else {}
        label = str(attachment.get("label") or artifact.get("path") or "visualizer frame")
        mime = str(attachment.get("mime_type") or "image/png")
        messages.append({"role": "user", "content": [
            {"type": "text", "text": f"Image from MCP tool {tool} ({call_id}): {label}. Inspect this frame now."},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{attachment['base64']}"}},
        ]})
    return messages


def degrade_image_messages(input_list: list[dict[str, Any]], indices: list[int]) -> None:
    for index in indices:
        if index < 0 or index >= len(input_list):
            continue
        item = input_list[index]
        if not isinstance(item, dict) or count_input_images(item) <= 0:
            continue
        prior_text = image_message_text(item)
        item["content"] = [
            {
                "type": "input_text",
                "text": (
                    "Visual frame image bytes were attached to an earlier model request and "
                    f"are now kept only as compact metadata. {prior_text}".strip()
                ),
            }
        ]


def image_message_text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if not isinstance(content, list):
        return ""
    texts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "input_text" and part.get("text"):
            texts.append(str(part["text"]))
    return " ".join(" ".join(text.split()) for text in texts).strip()


def compact_consumed_tool_history(input_list: list[dict[str, Any]]) -> int:
    pairs = tool_pairs(input_list)
    if len(pairs) <= RECENT_INPUT_TOOL_PAIRS_KEEP:
        return 0
    keep_call_ids = latest_tool_pair_call_ids(pairs)
    compacted = 0
    for pair in pairs:
        call_id = pair["call_id"]
        if call_id in keep_call_ids:
            continue
        output = tool_pair_output(input_list, pair)
        if tool_output_is_error(output):
            continue
        if tool_history_already_compacted(input_list, pair):
            continue
        compact_tool_call_item(input_list[pair["call_index"]], pair)
        set_tool_pair_output(
            input_list,
            pair,
            json.dumps(
            {
                "_compacted_prior_tool_output": True,
                "tool": pair["tool"],
                "summary": compact_tool_history_output(output, pair["tool"]),
            },
            ensure_ascii=True,
            default=str,
            ),
        )
        compacted += 1
    return compacted


def latest_tool_pair_call_ids(pairs: list[dict[str, Any]]) -> set[str]:
    keep: set[str] = set()
    seen_tools: set[str] = set()
    recent_pairs = pairs[-RECENT_INPUT_TOOL_RESULT_WINDOW:]
    for pair in reversed(recent_pairs):
        tool = str(pair.get("tool") or "")
        if not tool or tool in seen_tools:
            continue
        keep.add(str(pair["call_id"]))
        seen_tools.add(tool)
    return keep


def tool_pairs(input_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    calls: dict[str, dict[str, Any]] = {}
    pairs = []
    for index, item in enumerate(input_list):
        if not isinstance(item, dict):
            continue
        if item.get("type") in {"function_call", "tool_call"}:
            call_id = item.get("call_id") or item.get("id")
            name = item.get("name") or item.get("function", {}).get("name") or call_id or "tool"
            if call_id:
                calls[str(call_id)] = {"call_index": index, "tool": str(name), "arguments": item.get("arguments") or item.get("function", {}).get("arguments")}
            continue
        if item.get("role") == "assistant":
            for tool_call in item.get("tool_calls") or []:
                if not isinstance(tool_call, dict):
                    continue
                call_id = tool_call.get("id")
                function = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
                name = function.get("name") or call_id or "tool"
                if call_id:
                    calls[str(call_id)] = {"call_index": index, "tool": str(name), "arguments": function.get("arguments")}
            for part in item.get("content") or []:
                if not isinstance(part, dict) or part.get("type") != "tool_use":
                    continue
                call_id = part.get("id")
                name = part.get("name") or call_id or "tool"
                if call_id:
                    calls[str(call_id)] = {"call_index": index, "tool": str(name), "arguments": part.get("input")}
            continue
        elif item.get("type") == "function_call_output":
            call_id = item.get("call_id")
            if call_id and str(call_id) in calls:
                pairs.append({**calls[str(call_id)], "call_id": str(call_id), "output_index": index, "output_key": "output"})
        elif item.get("role") == "tool":
            call_id = item.get("tool_call_id")
            if call_id and str(call_id) in calls:
                pairs.append({**calls[str(call_id)], "call_id": str(call_id), "output_index": index, "output_key": "content"})
        elif item.get("role") == "user" and isinstance(item.get("content"), list):
            for part_index, part in enumerate(item.get("content") or []):
                if not isinstance(part, dict) or part.get("type") != "tool_result":
                    continue
                call_id = part.get("tool_use_id")
                if call_id and str(call_id) in calls:
                    pairs.append(
                        {
                            **calls[str(call_id)],
                            "call_id": str(call_id),
                            "output_index": index,
                            "output_part_index": part_index,
                            "output_key": "content",
                        }
                    )
    return pairs


def tool_pair_output(input_list: list[dict[str, Any]], pair: dict[str, Any]) -> Any:
    item = input_list[pair["output_index"]]
    if "output_part_index" in pair:
        content = item.get("content") if isinstance(item, dict) else None
        if isinstance(content, list):
            part_index = int(pair["output_part_index"])
            if 0 <= part_index < len(content) and isinstance(content[part_index], dict):
                return content[part_index].get(pair.get("output_key") or "content")
        return None
    return item.get(pair.get("output_key") or "output") if isinstance(item, dict) else None


def set_tool_pair_output(input_list: list[dict[str, Any]], pair: dict[str, Any], value: str) -> None:
    item = input_list[pair["output_index"]]
    if "output_part_index" in pair:
        content = item.get("content") if isinstance(item, dict) else None
        if isinstance(content, list):
            part_index = int(pair["output_part_index"])
            if 0 <= part_index < len(content) and isinstance(content[part_index], dict):
                content[part_index][pair.get("output_key") or "content"] = value
        return
    if isinstance(item, dict):
        item[pair.get("output_key") or "output"] = value


def tool_history_already_compacted(input_list: list[dict[str, Any]], pair: dict[str, Any]) -> bool:
    parsed = parse_json_maybe(tool_pair_output(input_list, pair))
    return isinstance(parsed, dict) and bool(parsed.get("_compacted_prior_tool_output"))


def tool_output_is_error(output: Any) -> bool:
    parsed = parse_json_maybe(output)
    if isinstance(parsed, dict):
        if parsed.get("isError") or parsed.get("error") or parsed.get("ok") is False:
            return True
        text = json.dumps(parsed, ensure_ascii=True, default=str).lower()
        if tool_output_text_looks_error(text):
            return True
        return any(tool_output_is_error(value) for value in parsed.values())
    if isinstance(parsed, list):
        text = json.dumps(parsed, ensure_ascii=True, default=str).lower()
        if tool_output_text_looks_error(text):
            return True
        return any(tool_output_is_error(value) for value in parsed)
    return tool_output_text_looks_error(str(parsed or "").lower())


def tool_output_text_looks_error(text: str) -> bool:
    sample = text[:800]
    stripped = text.strip()
    return (
        "error executing tool" in sample
        or '"error"' in sample
        or "'error'" in sample
        or '"iserror": true' in sample
        or '"iserror":true' in sample
        or "'iserror': true" in sample
        or '"ok": false' in sample
        or '"ok":false' in sample
        or stripped.startswith(("error:", "error ", "failed:", "exception:", "traceback "))
    )


def compact_tool_call_item(item: dict[str, Any], pair: dict[str, Any]) -> None:
    tool = str(pair.get("tool") or pair.get("call_id") or "tool")
    arguments = pair.get("arguments")
    summary = {
        "_compacted_prior_tool_call": True,
        "tool": tool,
        "arguments_summary": compact_value(parse_json_maybe(arguments), path=f"tool_history.{tool}.arguments"),
    }
    if item.get("type") in {"function_call", "tool_call"}:
        item.clear()
        item.update(
            {
                "type": "function_call",
                "call_id": pair["call_id"],
                "name": tool,
                "arguments": json.dumps(summary, ensure_ascii=True, default=str),
            }
        )
        return
    if item.get("role") == "assistant":
        return


def compact_tool_history_output(output: Any, tool: str) -> Any:
    parsed = parse_json_maybe(output)
    compacted = compact_value(parsed, path=f"tool_history.{tool}.output")
    if encoded_json_length(compacted) <= 900:
        return compacted
    return summarize_plain_text(json.dumps(compacted, ensure_ascii=True, default=str), 900)


def parse_json_maybe(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped or stripped[0] not in "{[":
        return value
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return value


async def compact_consumed_tool_outputs(
    input_list: list[dict[str, Any]],
    max_chars: int,
    on_context_compacted: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> int:
    """Compact tool outputs, preserving only reasonably sized latest outputs verbatim."""
    pairs = tool_pairs(input_list)
    protected_call_ids = latest_tool_pair_call_ids(pairs)
    compacted_count = 0
    max_chars = min(max_chars, MAX_ACTIVE_TOOL_OUTPUT_CHARS)

    for pair in pairs:
        output = tool_pair_output(input_list, pair)
        if not isinstance(output, str) or len(output) <= max_chars:
            continue
        is_latest_batch = str(pair["call_id"]) in protected_call_ids
        tool = str(pair.get("tool") or pair.get("call_id") or "tool")
        try:
            parsed = json.loads(output)
        except json.JSONDecodeError:
            parsed = output
        compacted, details = compact_tool_output_for_model(tool, parsed, max_chars=max_chars)
        compacted_output = json.dumps(compacted, ensure_ascii=True, default=str)
        if len(compacted_output) > max_chars:
            compacted = force_compact_tool_output(tool, compacted, max_chars=max_chars)
            compacted_output = json.dumps(compacted, ensure_ascii=True, default=str)
        set_tool_pair_output(input_list, pair, compacted_output)
        compacted_count += 1
        if details and on_context_compacted is not None:
            details = {
                **details,
                "message": (
                    f"{'Latest' if is_latest_batch else 'Prior consumed'} tool output compacted "
                    f"for model context: {tool}."
                ),
                "protected_latest_tool_output": not is_latest_batch,
                "latest_tool_output_compacted_for_model": is_latest_batch,
                "estimated_chars_after": len(compacted_output),
            }
            await on_context_compacted(details)

    return compacted_count


def force_compact_tool_output(tool: str, value: Any, max_chars: int) -> dict[str, Any]:
    summary = compact_value(value, path=f"tool_output.{tool}.forced")
    payload = {
        "_compacted_for_model": True,
        "_forced_compaction": True,
        "_compaction_note": (
            "Tool output exceeded the configured model-context limit even after structural "
            "compaction. Full output remains in the harness event log."
        ),
        "tool": tool,
        "summary": summary,
    }
    encoded = json.dumps(payload, ensure_ascii=True, default=str)
    if len(encoded) <= max_chars:
        return payload
    payload["summary"] = fit_summary_text(encoded, payload, max_chars=max_chars)
    return payload


def fit_summary_text(source_text: str, payload: dict[str, Any], max_chars: int) -> str:
    payload_without_summary = dict(payload)
    payload_without_summary["summary"] = ""
    overhead = len(json.dumps(payload_without_summary, ensure_ascii=True, default=str))
    allowance = max(80, max_chars - overhead - 80)
    summary = summarize_plain_text(source_text, allowance)
    while allowance > 80:
        candidate = dict(payload)
        candidate["summary"] = summary
        if len(json.dumps(candidate, ensure_ascii=True, default=str)) <= max_chars:
            return summary
        allowance = max(80, int(allowance * 0.82))
        summary = summarize_plain_text(source_text, allowance)
    return summarize_plain_text(source_text, 80)


def summarize_plain_text(value: str, max_chars: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= max_chars:
        return text
    head = max(0, max_chars - 80)
    return f"{text[:head].rstrip()} ... [truncated; {len(text)} chars]"


def latest_tool_output_batch_indices(input_list: list[dict[str, Any]]) -> set[int]:
    protected: set[int] = set()
    index = len(input_list) - 1
    while index >= 0:
        item = input_list[index]
        if (
            item.get("type") == "function_call_output"
            or item.get("role") == "tool"
            or is_anthropic_tool_result_message(item)
        ):
            protected.add(index)
            index -= 1
            continue
        break
    return protected


def function_call_names_by_id(input_list: list[dict[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for item in input_list:
        if not isinstance(item, dict):
            continue
        if item.get("type") in {"function_call", "tool_call"}:
            call_id = item.get("call_id") or item.get("id")
            name = item.get("name") or item.get("function", {}).get("name")
            if call_id and name:
                names[str(call_id)] = str(name)
            continue
        if item.get("role") == "assistant":
            for tool_call in item.get("tool_calls") or []:
                if not isinstance(tool_call, dict):
                    continue
                call_id = tool_call.get("id")
                function = tool_call.get("function") if isinstance(tool_call.get("function"), dict) else {}
                name = function.get("name")
                if call_id and name:
                    names[str(call_id)] = str(name)
            for part in item.get("content") or []:
                if not isinstance(part, dict) or part.get("type") != "tool_use":
                    continue
                call_id = part.get("id")
                name = part.get("name")
                if call_id and name:
                    names[str(call_id)] = str(name)
    return names


def is_retryable_status(status_code: int) -> bool:
    return status_code in {408, 409, 425, 429, 500, 502, 503, 504}


def normalized_provider_attempt_limit(max_attempts: int | None) -> int:
    """Return a safe per-request attempt limit, including the initial request."""
    if max_attempts is None:
        return MAX_PROVIDER_ATTEMPTS
    return max(1, int(max_attempts))


def retry_after_seconds(response: httpx.Response, now: float | None = None) -> float | None:
    """Parse Retry-After as seconds or an HTTP date and cap unreasonable waits."""
    headers = getattr(response, "headers", None)
    raw_value = headers.get("retry-after") if headers is not None else None
    if raw_value is None:
        return None
    value = str(raw_value).strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            seconds = retry_at.timestamp() - (time.time() if now is None else now)
        except (TypeError, ValueError, OverflowError):
            return None
    return min(MAX_RETRY_AFTER_SECONDS, max(0.0, seconds))


def provider_retry_delay_seconds(failed_attempt: int, response: httpx.Response | None = None) -> float:
    """Choose the delay before the next attempt, with slower 429 backoff."""
    status_code = int(getattr(response, "status_code", 0) or 0)
    schedule = RATE_LIMIT_RETRY_DELAYS_SECONDS if status_code == 429 else PROVIDER_RETRY_DELAYS_SECONDS
    index = min(max(0, int(failed_attempt)), len(schedule) - 1)
    delay = schedule[index]
    if response is not None:
        advertised_delay = retry_after_seconds(response)
        if advertised_delay is not None:
            delay = max(delay, advertised_delay)
    return float(delay)


def is_retryable_response(response: httpx.Response) -> bool:
    if not is_retryable_status(response.status_code):
        return False
    return provider_error_code(response) not in {
        "model_not_found",
        "invalid_model",
        "convert_request_failed",
    }


def provider_error_code(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:
        return ""
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return ""
    return str(error.get("code") or error.get("type") or "").strip().lower()


def raise_for_embedded_provider_error(data: Any) -> None:
    """Reject gateway errors carried in an HTTP 200 keepalive response."""
    if not isinstance(data, dict):
        return
    error = data.get("error")
    if not error:
        return
    if isinstance(error, dict):
        message = error.get("message") or error.get("detail") or json.dumps(error, ensure_ascii=True, default=str)
    else:
        message = str(error)
    raise RuntimeError(f"Provider returned an error payload: {message}")


def is_retryable_request_error(exc: httpx.RequestError) -> bool:
    return isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.NetworkError,
            httpx.PoolTimeout,
            httpx.ReadError,
            httpx.ReadTimeout,
            httpx.RemoteProtocolError,
            httpx.WriteError,
            httpx.WriteTimeout,
        ),
    )


def sanitize_run_name(value: str) -> str:
    text = " ".join(str(value or "").replace("\n", " ").split())
    text = text.strip("`'\" .")
    if not text:
        return "Untitled Run"
    return text


def extract_reasoning_summary(data: dict[str, Any]) -> list[str]:
    summaries: list[str] = []
    for item in data.get("output", []) or []:
        item_type = item.get("type")
        if item_type in {"reasoning", "thinking"}:
            for summary in item.get("summary", []) or []:
                text = summary.get("text") if isinstance(summary, dict) else summary
                if text:
                    summaries.append(str(text))
            for content in item.get("content", []) or []:
                if isinstance(content, dict) and content.get("type") in {"summary_text", "reasoning_summary"}:
                    text = content.get("text")
                    if text:
                        summaries.append(str(text))
    return summaries


def next_guides_metadata(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize guide declarations exposed by DGX, Responses, Chat, or Claude."""
    direct_candidates: list[tuple[Any, str]] = []
    containers: list[tuple[dict[str, Any], str]] = [(data, "provider_metadata")]
    if isinstance(data.get("dgx_routing"), dict):
        containers.append((data["dgx_routing"], "dgx_routing"))
        if isinstance(data["dgx_routing"].get("handoff"), dict):
            containers.append((data["dgx_routing"]["handoff"], "dgx_handoff"))
    message = None
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
    if isinstance(message, dict):
        containers.append((message, "native_response"))
    for output in data.get("output", []) or []:
        if isinstance(output, dict):
            containers.append((output, "native_response"))
            for content in output.get("content", []) or []:
                if isinstance(content, dict):
                    containers.append((content, "native_response"))
    for container, source in containers:
        for key in ("next_guides", "guide_paths"):
            if key in container:
                direct_candidates.append((container.get(key), source))
    for value, source in direct_candidates:
        if isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value):
            paths: list[str] = []
            for item in value:
                path = item.strip().replace("\\", "/")
                if path not in paths:
                    paths.append(path)
            return {"next_guides": paths, "next_guides_status": "declared", "next_guides_source": source}
        if value is not None:
            return {"next_guides": [], "next_guides_status": "invalid", "next_guides_source": source}

    text_candidates: list[tuple[str, str]] = []
    for container, source in containers:
        for key in ("content", "text", "reasoning_content", "reasoning", "thinking"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                text_candidates.append((value, source))
            elif isinstance(value, list):
                for item in value:
                    if not isinstance(item, dict):
                        continue
                    for nested_key in ("text", "thinking", "reasoning_content", "reasoning"):
                        nested = item.get(nested_key)
                        if isinstance(nested, str) and nested.strip():
                            text_candidates.append((nested, source))
    for text, source in text_candidates:
        parsed = parse_next_guides_text(text)
        if parsed["status"] == "missing":
            continue
        if parsed["status"] != "valid":
            return {"next_guides": [], "next_guides_status": "invalid", "next_guides_source": source}
        return {
            "next_guides": parsed["paths"],
            "next_guides_status": "declared",
            "next_guides_source": source,
        }
    return {"next_guides": [], "next_guides_status": "missing", "next_guides_source": None}


def reasoning_summary_metrics(data: dict[str, Any]) -> dict[str, Any]:
    """Expose whether the provider sent a usable reasoning summary at all."""

    summaries = [summary.strip() for summary in extract_reasoning_summary(data) if summary.strip()]
    heading_only = bool(summaries) and all(is_heading_only_reasoning_summary(summary) for summary in summaries)
    return {
        "reasoning_summary_item_count": len(summaries),
        "reasoning_summary_chars": sum(len(summary) for summary in summaries),
        "reasoning_summary_heading_only": heading_only,
    }


def is_heading_only_reasoning_summary(summary: str) -> bool:
    lines = [line.strip() for line in summary.splitlines() if line.strip()]
    if not lines:
        return False
    return all(
        line.startswith("#")
        or re.fullmatch(r"\*\*[^*\n]+\*\*", line) is not None
        for line in lines
    )


def mcp_tools_to_response_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    response_tools = []
    for tool in tools:
        name = tool.get("name")
        if not name:
            continue
        parameters = tool.get("inputSchema") or tool.get("input_schema") or {"type": "object", "properties": {}}
        response_tools.append(
            {
                "type": "function",
                "name": str(name),
                "description": str(tool.get("description") or ""),
                "parameters": parameters,
            }
        )
    return sorted(response_tools, key=lambda tool: tool["name"])


def mcp_tools_to_chat_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    chat_tools = []
    for tool in tools:
        name = tool.get("name")
        if not name:
            continue
        parameters = tool.get("inputSchema") or tool.get("input_schema") or {"type": "object", "properties": {}}
        chat_tools.append(
            {
                "type": "function",
                "function": {
                    "name": str(name),
                    "description": str(tool.get("description") or ""),
                    "parameters": parameters,
                },
            }
        )
    return chat_tools


def mcp_tools_to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    anthropic_tools = []
    for tool in tools:
        name = tool.get("name")
        if not name:
            continue
        parameters = tool.get("inputSchema") or tool.get("input_schema") or {"type": "object", "properties": {}}
        anthropic_tools.append(
            {
                "name": str(name),
                "description": str(tool.get("description") or ""),
                "input_schema": parameters,
            }
        )
    return anthropic_tools


def extract_function_calls(data: dict[str, Any]) -> list[dict[str, Any]]:
    calls = []
    for item in data.get("output", []) or []:
        if item.get("type") not in {"function_call", "tool_call"}:
            continue
        name = item.get("name") or item.get("function", {}).get("name")
        call_id = item.get("call_id") or item.get("id")
        raw_arguments = item.get("arguments")
        if raw_arguments is None and isinstance(item.get("function"), dict):
            raw_arguments = item["function"].get("arguments")
        arguments = {}
        if isinstance(raw_arguments, str) and raw_arguments.strip():
            try:
                arguments = json.loads(raw_arguments)
            except json.JSONDecodeError:
                arguments = {"_raw_arguments": raw_arguments}
        elif isinstance(raw_arguments, dict):
            arguments = raw_arguments
        if name and call_id:
            calls.append({"name": str(name), "call_id": str(call_id), "arguments": arguments})
    return calls


def extract_chat_response_text(data: dict[str, Any]) -> str:
    texts: list[str] = []
    for choice in data.get("choices", []) or []:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        content = message.get("content")
        if isinstance(content, str) and content:
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in {"text", "input_text"} and part.get("text"):
                    texts.append(str(part["text"]))
    return "\n".join(texts).strip()


def _chat_reasoning_fragments(value: Any) -> list[str]:
    """Normalize reasoning fields emitted by OpenAI-compatible chat servers.

    vLLM and several local runtimes use ``reasoning_content`` while other
    gateways expose ``reasoning`` or ``thinking``.  These values may be a
    string, a list of content blocks, or a summary object.  Keep this parser
    deliberately narrow so metadata (token counts, signatures, etc.) is not
    shown as model thinking.
    """

    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        fragments: list[str] = []
        for item in value:
            fragments.extend(_chat_reasoning_fragments(item))
        return fragments
    if not isinstance(value, dict):
        return []

    fragments: list[str] = []
    for key in ("text", "thinking", "reasoning_content", "reasoning", "summary", "content"):
        if key in value:
            fragments.extend(_chat_reasoning_fragments(value[key]))
    return fragments


def extract_chat_reasoning(data: dict[str, Any]) -> list[str]:
    """Return ordered, de-duplicated thinking text from a chat completion."""

    fragments: list[str] = []
    for choice in data.get("choices", []) or []:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        for key in ("reasoning_content", "reasoning", "thinking"):
            fragments.extend(_chat_reasoning_fragments(message.get(key)))
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                block_type = str(block.get("type") or "").lower()
                if block_type in {"reasoning", "thinking", "summary", "summary_text", "reasoning_summary"}:
                    fragments.extend(_chat_reasoning_fragments(block))

    result: list[str] = []
    seen: set[str] = set()
    for fragment in fragments:
        text = str(fragment).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


async def emit_chat_reasoning(
    data: dict[str, Any],
    round_index: int,
    emitted_reasoning: set[str],
    on_reasoning: Callable[[str, int], Awaitable[None]] | None,
) -> None:
    if on_reasoning is None:
        return
    for item in extract_chat_reasoning(data):
        text = item.strip()
        if not text or text in emitted_reasoning:
            continue
        emitted_reasoning.add(text)
        await on_reasoning(text, round_index)


async def emit_chat_response_text(
    data: dict[str, Any],
    round_index: int,
    emitted_texts: set[str],
    on_text: Callable[[str, int], Awaitable[None]] | None,
) -> None:
    if on_text is None:
        return
    text = extract_chat_response_text(data).strip()
    if not text or text in emitted_texts:
        return
    emitted_texts.add(text)
    await on_text(text, round_index)


def extract_chat_tool_calls(data: dict[str, Any]) -> list[dict[str, Any]]:
    calls = []
    for choice in data.get("choices", []) or []:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        for item in message.get("tool_calls", []) or []:
            if not isinstance(item, dict):
                continue
            function = item.get("function") if isinstance(item.get("function"), dict) else {}
            name = function.get("name")
            call_id = item.get("id")
            raw_arguments = function.get("arguments")
            arguments = {}
            if isinstance(raw_arguments, str) and raw_arguments.strip():
                try:
                    arguments = json.loads(raw_arguments)
                except json.JSONDecodeError:
                    arguments = {"_raw_arguments": raw_arguments}
            elif isinstance(raw_arguments, dict):
                arguments = raw_arguments
            if set(arguments.keys()) == {"_noargs"}:
                arguments = {}
            if name and call_id:
                calls.append({"name": str(name), "call_id": str(call_id), "arguments": arguments})
    return calls


def chat_assistant_message(data: dict[str, Any]) -> dict[str, Any]:
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") if isinstance(choice, dict) and isinstance(choice.get("message"), dict) else {}
    assistant: dict[str, Any] = {
        "role": "assistant",
        "content": message.get("content") or "",
    }
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list) and tool_calls:
        assistant["tool_calls"] = tool_calls
    # Local reasoning models (notably gpt-oss/Qwen served by vLLM) require
    # their reasoning channel to be replayed with the assistant tool-call
    # message on the next request.  Preserve only fields that were actually
    # returned so ordinary OpenAI Chat Completions remain unchanged.
    for key in ("reasoning_content", "reasoning", "thinking"):
        value = message.get(key)
        if value not in (None, "", []):
            assistant[key] = value
    return assistant


def compact_chat_tool_result(result: Any, max_chars: int, *, tool: str = "") -> Any:
    if encoded_json_length(result) <= max_chars:
        if tool in {"execution_status_summary", "executor_status", "plan_summary", "droplets_summary", "droplet_info"}:
            payload = unwrap_tool_result(result)
            if (payload is not result and not (isinstance(result, dict) and result.get("isError"))
                    and encoded_json_length(payload) <= max_chars):
                return payload
        return result
    status_result = compact_status_tool_result(result, max_chars, tool)
    if status_result is not None:
        return status_result
    if tool in {"droplets_summary", "droplet_info"}:
        droplet_result = compact_droplet_tool_result(result, max_chars, tool)
        if droplet_result is not None:
            return droplet_result
    compacted, _details = compact_tool_output_for_model("chat_tool_result", result, max_chars=max_chars)
    if encoded_json_length(compacted) <= max_chars:
        return compacted
    return force_compact_tool_output("chat_tool_result", compacted, max_chars=max_chars)


def compact_droplet_tool_result(result: Any, max_chars: int, tool: str) -> dict[str, Any] | None:
    """Keep exact IDs when the MCP envelope duplicates a large registry result."""
    if isinstance(result, dict) and (result.get("isError") or result.get("ok") is False):
        return None
    payload = unwrap_tool_result(result)
    if not isinstance(payload, dict) or payload.get("isError") or payload.get("error"):
        return None
    if encoded_json_length(payload) <= max_chars:
        return payload
    if tool != "droplets_summary" or not isinstance(payload.get("droplets"), list):
        return None
    entries = payload["droplets"]
    active_ids = payload.get("active_droplet_ids")
    if not isinstance(active_ids, list):
        return None
    detailed = payload.get("detail_scope") == "requested_droplets"
    columns = ["id", "name", "parent_ids", "top_left_corner", "shape_size", "shape", "verified"]
    if detailed:
        columns.append("description")
    compact = {
        "_compacted_for_model": True,
        "tool": tool,
        "total_droplets": payload.get("total_droplets"),
        "active_droplet_ids": active_ids,
        "returned_count": payload.get("returned_count", len(entries)),
        "columns": columns,
        "compact_droplets": [],
        "full_records_omitted": True,
        "next": "Compact rows contain identity, lineage, position, size and shape. Query specific IDs for full records if needed.",
    }
    rows = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        shape = item.get("shape")
        if isinstance(shape, list) and shape and all(
            isinstance(cell, list) and len(cell) >= 2
            and isinstance(cell[0], (int, float)) and isinstance(cell[1], (int, float))
            for cell in shape
        ):
            rows_set = {cell[0] for cell in shape}
            cols_set = {cell[1] for cell in shape}
            height = max(rows_set) - min(rows_set) + 1
            width = max(cols_set) - min(cols_set) + 1
            shape = [height, width] if len(shape) == height * width else (shape if len(shape) <= 6 else {"bbox": [height, width], "cells": len(shape)})
        row = [item.get("id"), item.get("name"), item.get("parent_ids") or [],
               item.get("top_left_corner") or item.get("current_position"), item.get("shape_size"),
               shape, item.get("verified")]
        if detailed:
            row.append(item.get("description"))
        rows.append(row)
    for index, row in enumerate(rows):
        candidate = {**compact, "compact_droplets": [*compact["compact_droplets"], row],
                     "compact_record_count": index + 1}
        if encoded_json_length(candidate) > max_chars:
            break
        compact["compact_droplets"].append(row)
    compact["omitted_ids"] = [item[0] for item in rows[len(compact["compact_droplets"]):] if item[0] is not None]
    compact["compact_record_count"] = len(compact["compact_droplets"])
    if isinstance(payload.get("missing_droplet_ids"), list):
        compact["missing_droplet_ids"] = payload["missing_droplet_ids"]
    if isinstance(payload.get("requested_droplet_ids"), list):
        compact["requested_droplet_ids"] = payload["requested_droplet_ids"]
    while encoded_json_length(compact) > max_chars and compact["compact_droplets"]:
        compact["compact_droplets"].pop()
        compact["compact_record_count"] = len(compact["compact_droplets"])
        compact["omitted_ids"] = [item[0] for item in rows[len(compact["compact_droplets"]):] if item[0] is not None]
    if encoded_json_length(compact) > max_chars:
        compact.pop("compact_droplets", None)
        compact.pop("columns", None)
        compact.pop("compact_record_count", None)
        compact.pop("omitted_ids", None)
        compact.pop("full_records_omitted", None)
        compact["droplet_details_omitted"] = len(rows)
        compact["next"] = "Use droplet_info(droplet_id=...) or droplets_summary(droplet_ids=[...]) for details."
    if encoded_json_length(compact) > max_chars:
        return None
    return compact


def active_tool_output_chars(max_chars: int, batch_size: int) -> int:
    batch_size = max(1, int(batch_size or 1))
    per_tool_batch_budget = MAX_ACTIVE_TOOL_OUTPUT_BATCH_CHARS // batch_size
    return max(
        MIN_ACTIVE_TOOL_OUTPUT_CHARS,
        min(int(max_chars or MAX_ACTIVE_TOOL_OUTPUT_CHARS), MAX_ACTIVE_TOOL_OUTPUT_CHARS, per_tool_batch_budget),
    )


def extract_anthropic_text(data: dict[str, Any]) -> str:
    texts = []
    for item in data.get("content", []) or []:
        if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
            texts.append(str(item["text"]))
    return "\n".join(texts).strip()


def extract_anthropic_thinking(data: dict[str, Any]) -> list[str]:
    thinking = []
    for item in data.get("content", []) or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "thinking" and item.get("thinking"):
            thinking.append(str(item["thinking"]))
        elif item.get("type") in {"redacted_thinking", "summary"} and item.get("text"):
            thinking.append(str(item["text"]))
    return thinking


async def emit_anthropic_thinking(
    data: dict[str, Any],
    round_index: int,
    emitted_reasoning: set[str],
    on_reasoning: Callable[[str, int], Awaitable[None]] | None,
) -> None:
    if on_reasoning is None:
        return
    for item in extract_anthropic_thinking(data):
        text = item.strip()
        if not text or text in emitted_reasoning:
            continue
        emitted_reasoning.add(text)
        await on_reasoning(text, round_index)


async def emit_anthropic_text(
    data: dict[str, Any],
    round_index: int,
    emitted_texts: set[str],
    on_text: Callable[[str, int], Awaitable[None]] | None,
) -> None:
    if on_text is None:
        return
    text = extract_anthropic_text(data).strip()
    if not text or text in emitted_texts:
        return
    emitted_texts.add(text)
    await on_text(text, round_index)


def extract_anthropic_tool_calls(data: dict[str, Any]) -> list[dict[str, Any]]:
    calls = []
    for item in data.get("content", []) or []:
        if not isinstance(item, dict) or item.get("type") != "tool_use":
            continue
        name = item.get("name")
        call_id = item.get("id")
        arguments = item.get("input") if isinstance(item.get("input"), dict) else {}
        if set(arguments.keys()) == {"_noargs"}:
            arguments = {}
        if name and call_id:
            calls.append({"name": str(name), "call_id": str(call_id), "arguments": arguments})
    return calls


def anthropic_assistant_message(data: dict[str, Any]) -> dict[str, Any]:
    content = data.get("content", []) if isinstance(data.get("content"), list) else []
    return {"role": "assistant", "content": content}
