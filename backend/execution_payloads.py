"""Compact model evidence without changing execution or the recorded raw result."""
from copy import deepcopy
from typing import Any


COMPACT_TOOLS = {
    'execution_status_summary', 'planning_job_status',
    'melting_curve_capture_status', 'start_melting_curve_capture',
    'start_temperature_routine', 'set_execution_view_mode',
    'load_system', 'restart_system', 'temperature_hold',
    'dashboard_wait_for_event', 'plan_move', 'plan_merge', 'plan_mix',
    'plan_isometric_split', 'add_droplets', 'update_droplet_targets',
    'update_droplet_target', 'pause_timeline', 'resume_timeline',
}


def _has_failure(value: Any) -> bool:
    if isinstance(value, list):
        return any(_has_failure(item) for item in value)
    if not isinstance(value, dict):
        return False
    if any(value.get(key) is False for key in ('ok', 'planning_success', 'worker_alive')):
        return True
    if any(value.get(key) is True for key in ('isError', 'is_error', 'timed_out', 'outcome_unknown', 'cancel_requested')):
        return True
    if value.get('status') in ('failed', 'error', 'cancelled', 'canceled', 'timed_out'):
        return True
    if value.get('error'):
        return True
    return any(_has_failure(item) for item in value.values())


def _queue_summary(value: Any) -> Any:
    if isinstance(value, list):
        return [_queue_summary(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _queue_summary(item) for key, item in value.items()}
    queues = result.get('queues')
    if isinstance(queues, dict):
        # Only drop known successful command timing; keep queue occupancy and
        # workers, plus any unknown fields that may carry new diagnostics.
        for queue in queues.values():
            if not isinstance(queue, dict) or queue.get('worker_alive') is not True:
                continue
            queue.pop('interval_ms', None)
            command = queue.get('last_command')
            if isinstance(command, dict) and command.get('ok') is True:
                queue['last_command'] = {
                    key: item for key, item in command.items()
                    if key not in {'queued_at', 'processed_at', 'priority'}
                }
    return result


def _unwrap(value: Any) -> Any:
    """Read common MCP envelopes without changing the recorded raw result."""
    if isinstance(value, dict):
        structured = value.get('structuredContent')
        if isinstance(structured, dict):
            return _unwrap(structured.get('result', structured))
        content = value.get('content')
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get('text'), str):
                    try:
                        return _unwrap(__import__('json').loads(part['text']))
                    except (ValueError, TypeError):
                        pass
        return value.get('result', value)
    if isinstance(value, str) and value.lstrip().startswith(('{', '[')):
        try:
            return __import__('json').loads(value)
        except ValueError:
            pass
    return value


def _pick(value: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {key: deepcopy(value[key]) for key in fields if key in value}


def _shape(value: Any) -> Any:
    if not isinstance(value, list) or not value:
        return deepcopy(value)
    try:
        points = {tuple(item) for item in value if isinstance(item, (list, tuple)) and len(item) == 2}
        if len(points) != len(value):
            return deepcopy(value)
        rows = sorted({point[0] for point in points})
        cols = sorted({point[1] for point in points})
        if rows == list(range(rows[0], rows[-1] + 1)) and cols == list(range(cols[0], cols[-1] + 1)) and len(points) == len(rows) * len(cols):
            return {'rectangle': [len(rows), len(cols)], 'offset': [rows[0], cols[0]]}
    except (TypeError, ValueError, IndexError):
        return deepcopy(value)
    return {'cells': deepcopy(value)}


def _droplet_rows(value: Any, *, include_description: bool = True) -> list[dict[str, Any]]:
    if not isinstance(value, dict):
        return []
    candidates = value.get('droplets') or value.get('active_droplets') or []
    if not isinstance(candidates, list):
        return []
    rows = []
    for item in candidates:
        if not isinstance(item, dict) or item.get('active') is False:
            continue
        row = _pick(item, ('id', 'droplet_id', 'name', 'active', 'description', 'parent_ids',
                           'vital_space', 'executed_position', 'planned_target',
                           'current_position', 'target_position', 'verified',
                           'verified_at_executed_position'))
        if not include_description:
            row.pop('description', None)
            row.pop('parent_ids', None)
        if 'shape' in item:
            row['shape'] = _shape(item['shape'])
        elif any(key in item for key in ('width', 'height')):
            row.update(_pick(item, ('width', 'height', 'shape_size')))
        if row.get('current_position') == row.get('registered_position'):
            row.pop('registered_position', None)
        rows.append(row)
    return rows


def _failed_or_unknown(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    return payload.get('ok') is False or payload.get('isError') is True or payload.get('outcome_unknown') is True or bool(payload.get('error'))


def _compact_execution_status(value: Any) -> dict[str, Any]:
    """Keep the cursor needed for continuation, without replaying a snapshot."""
    if not isinstance(value, dict):
        return {}
    return _pick(value, (
        'execution_id', 'operation_id', 'is_executing', 'running', 'completed',
        'current_frame', 'total_frames', 'frames_executed', 'progress',
        'breakpoint_reached', 'ok', 'error', 'reason', 'timed_out',
    ))


def compact_execute_segment_result(payload: Any, *, detail_ref: dict[str, Any] | None = None) -> Any:
    """Project ``execute_segment_to_breakpoint`` for the next model turn.

    The raw MCP response remains in the event log.  The model only needs the
    execution cursor, breakpoint/wait contract, continuation instructions and
    an evidence reference.  Plan geometry, stage coordinates, view payloads,
    and droplet inventories are replaceable CURRENT_STATE or on-demand data.
    """
    clean = _unwrap(payload)
    if not isinstance(clean, dict):
        return payload

    fields = (
        'ok', 'isError', 'reason', 'error', 'message', 'action', 'wait_mode',
        'background_wait_started', 'started_wait', 'breakpoint_frame',
        'recommended_wait_seconds', 'next_check_after_seconds', 'next',
        'required_next_tool', 'recommended_status_call', 'execution_id',
        'operation_id', 'running', 'completed', 'timed_out', 'cancel_requested',
    )
    result = _pick(clean, fields)
    for key in ('reason', 'error', 'message', 'next'):
        if isinstance(result.get(key), str) and len(result[key]) > 600:
            result[key] = result[key][:597] + '...'

    # Keep only identifiers and frame metadata from the plan.  The actual plan
    # and its trajectories are already represented by CURRENT_STATE or can be
    # requested with plan_summary when needed.
    plan = clean.get('plan')
    if isinstance(plan, dict):
        compact_plan = _pick(plan, ('plan_id', 'frame_count', 'planning_success'))
        if compact_plan:
            result['plan'] = compact_plan

    for key in ('execution_status', 'executor_status'):
        status = _compact_execution_status(clean.get(key))
        if status:
            result['execution_status'] = status
            break

    wait = clean.get('wait_status')
    if isinstance(wait, dict):
        compact_wait = _pick(wait, (
            'wait_id', 'execution_id', 'operation_id', 'running', 'completed',
            'ok', 'reason', 'error', 'timed_out', 'cancel_requested',
            'status', 'return_reason',
        ))
        if compact_wait:
            result['wait_status'] = compact_wait

    operation = clean.get('dashboard_operation')
    if isinstance(operation, dict):
        compact_operation = _pick(operation, ('operation_id', 'event_types', 'filter'))
        if compact_operation:
            result['dashboard_operation'] = compact_operation

    wait_estimate = clean.get('wait_estimate')
    if isinstance(wait_estimate, dict):
        estimate = _pick(wait_estimate, (
            'estimated_seconds', 'timeout_seconds', 'remaining_frames',
            'target_frame', 'current_frame',
        ))
        if estimate:
            result['wait_estimate'] = estimate

    if detail_ref is not None:
        result['result_detail'] = deepcopy(detail_ref)
    return result or {'ok': clean.get('ok', True)}


def _phase(payload: dict[str, Any]) -> str:
    if payload.get('outcome_unknown'):
        return 'unknown'
    if payload.get('timed_out'):
        return 'timed_out'
    if payload.get('running') is True or payload.get('is_executing') is True:
        return 'running'
    if payload.get('ok') is False or payload.get('error'):
        return 'failed'
    if payload.get('cancel_requested'):
        return 'cancel_requested'
    if payload.get('completed') is True:
        return 'completed'
    return 'observed'


def _compact_status(tool: str, payload: dict[str, Any], ref: dict[str, Any]) -> dict[str, Any]:
    out = {'status': _phase(payload), 'scope': tool}
    out.update(_pick(payload, ('ok', 'isError', 'reason', 'error', 'message', 'updated_at',
                          'last_error', 'required_next_tool', 'recommended_status_call',
                          'recommended_wait_seconds', 'job_id', 'routine_id', 'operation_id',
                          'execution_id', 'running', 'completed', 'cancel_requested',
                          'timed_out', 'current_frame', 'total_frames', 'frames_executed',
                          'progress', 'breakpoint_reached', 'frame_count', 'planning_success')))
    system = payload.get('system')
    if isinstance(system, dict):
        out['system'] = _pick(system, ('loaded', 'system', 'name', 'session_id', 'last_error'))
    executor = payload.get('executor')
    if isinstance(executor, dict):
        out['executor'] = _pick(executor, ('execution_id', 'is_executing', 'current_frame',
                                           'total_frames', 'frames_executed', 'progress',
                                           'breakpoint_reached', 'stage_tracking_mode',
                                           'fixed_stage_position', 'last_stage_target_position',
                                           'last_applied_frame'))
        if isinstance(executor.get('last_frame'), dict):
            out['executor']['last_frame'] = _pick(executor['last_frame'], ('index', 'ok', 'error', 'duration_seconds'))
    plan = payload.get('plan')
    if isinstance(plan, dict):
        out['plan'] = _pick(plan, ('plan_id', 'available', 'frame_count', 'planning_success',
                                   'active_droplet_ids', 'targets_reached', 'event_count',
                                   'breakpoints', 'transport_warnings'))
    job = payload.get('planning_job')
    if isinstance(job, dict):
        out['planning_job'] = _pick(job, ('job_id', 'method', 'running', 'completed', 'ok', 'error'))
    wait = payload.get('execution_wait') or payload.get('wait')
    if isinstance(wait, dict):
        out['wait'] = _pick(wait, ('execution_id', 'wait_id', 'wait_scope', 'target_frame',
                                   'running', 'completed', 'ok', 'reason', 'error',
                                   'cancel_requested', 'timed_out'))
    droplets = payload.get('droplets')
    if isinstance(droplets, dict):
        out['droplets'] = {
            **_pick(droplets, ('active_droplet_ids', 'inventory_available', 'position_semantics',
                               'frame_index', 'planned_frame_index', 'inventory_complete',
                               'inventory_omitted_ids')),
            'rows': _droplet_rows(droplets, include_description=tool != 'execution_status_summary'),
        }
    if tool == 'execution_status_summary':
        views = payload.get('state_views')
        if isinstance(views, dict):
            out['state_views'] = {
                name: _pick(view, ('frame_index', 'inventory_available', 'position_semantics', 'active_droplet_ids'))
                for name, view in views.items() if isinstance(view, dict)
            }
    if tool in {'melting_curve_capture_status', 'start_melting_curve_capture', 'start_temperature_routine'}:
        out = _pick(payload, ('routine_id', 'protocol', 'running', 'completed', 'ok',
                              'capture_mode', 'expected_capture_count', 'completed_capture_count',
                              'completed_steps', 'requested_steps', 'active_step',
                              'current_step_index', 'finished_at', 'error', 'metadata_path'))
        last = payload.get('last_result')
        if isinstance(last, dict):
            out['last_step'] = _pick(last, ('index', 'target_c', 'hold_seconds', 'ok', 'warning'))
            if isinstance(last.get('hold'), dict):
                out['last_step']['hold'] = _pick(last['hold'], ('target_c', 'final_temperature_c',
                    'hold_seconds', 'hold_policy', 'settled', 'tolerance_c',
                    'final_within_tolerance', 'in_tolerance_seconds', 'excursion_count',
                    'minimum_temperature_c', 'maximum_temperature_c', 'warning', 'ok'))
            capture = last.get('capture')
            if isinstance(capture, dict):
                out['last_capture'] = _pick(capture, ('ok', 'error', 'image_count', 'path',
                                                       'metadata_path', 'temperature_label',
                                                       'capture_mode', 'source'))
        if isinstance(payload.get('last_capture'), dict):
            out.setdefault('last_capture', _pick(payload['last_capture'], ('ok', 'error', 'image_count',
                'path', 'metadata_path', 'temperature_label', 'capture_mode', 'source')))
    elif tool == 'temperature_hold':
        out = _pick(payload, ('target_c', 'target_temperature_c', 'hold_seconds', 'hold_policy',
                              'settled', 'tolerance_c', 'final_temperature_c',
                              'final_within_tolerance', 'in_tolerance_seconds', 'excursion_count',
                              'minimum_temperature_c', 'maximum_temperature_c', 'warning', 'ok', 'error'))
    elif tool == 'set_execution_view_mode':
        out = _pick(payload, ('ok', 'mode', 'stage_tracking_mode', 'fixed_stage_position', 'error'))
        actions = payload.get('actions')
        if isinstance(actions, list):
            moves = [item.get('move_stage') for item in actions if isinstance(item, dict) and isinstance(item.get('move_stage'), dict)]
            if moves:
                out['stage'] = _pick(moves[-1], ('motion_complete', 'actual_position', 'target_position', 'error'))
        visualizers = payload.get('visualizers')
        if isinstance(visualizers, dict):
            out['visualizers'] = {name: _pick(value, ('available', 'is_running', 'source', 'window_mode', 'error')) for name, value in visualizers.items() if isinstance(value, dict)}
    elif tool in {'load_system', 'restart_system'}:
        out = _pick(payload, ('ok', 'status', 'session_id', 'error', 'restore_required'))
        out['system'] = _pick(payload.get('system'), ('loaded', 'system', 'session_id', 'last_error'))
        out['restore'] = _pick(payload.get('experiment_state'), ('available', 'can_restore', 'restore_required'))
        if isinstance(executor, dict):
            out['executor'] = _pick(executor, ('execution_id', 'is_executing', 'current_frame', 'total_frames'))
        if isinstance(plan, dict):
            out['plan'] = _pick(plan, ('plan_id', 'available', 'frame_count', 'planning_success'))
    out['evidence_ref'] = deepcopy(ref)
    return out


def execution_result_for_model(tool: str, payload: Any, *, detail_ref: dict[str, Any]) -> Any:
    """Compact model evidence without changing the recorded raw result.

    The caller records the original payload in events.jsonl and supplies an
    exact causal reference. Existing native HEAP entries are never rewritten.
    """
    if tool in {'execute_segment_to_breakpoint', 'start_execute_until_breakpoint'}:
        return compact_execute_segment_result(payload, detail_ref=detail_ref)
    if tool in COMPACT_TOOLS and isinstance(payload, dict):
        clean = _unwrap(payload)
        if isinstance(clean, dict) and not _failed_or_unknown(clean):
            if tool != 'execute_segment_to_breakpoint':
                return _compact_status(tool, clean, detail_ref)
    return payload
