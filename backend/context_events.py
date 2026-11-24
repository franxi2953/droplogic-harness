"""Project recorded observations into model evidence, independently of the UI log."""
from __future__ import annotations

import json


EXTERNAL_PROJECTION_VERSION = 1


def is_calibration_event(event):
    """Use explicit provenance and operation names; never inspect prose."""
    if not isinstance(event, dict):
        return False
    provenance = event.get('provenance') or {}
    result = event.get('result')
    nested = result.get('provenance') or {} if isinstance(result, dict) else {}
    return (str(event.get('tool') or '').startswith('calibration_')
            or 'calibration' in (event.get('via'), event.get('source'),
                                 provenance.get('source'), nested.get('source')))


def tool_context_audience(value='model'):
    """Separate supervisor logging from observations delivered to the model."""
    if value not in ('model', 'audit'):
        raise ValueError('context_audience must be model or audit.')
    return value


def project_external_event(event, call_event=None):
    from .ai_provider import MODEL_ATTACHMENTS_KEY, redact_image_wire_payload
    from .tool_payloads import canonical_tool_payload
    if is_calibration_event(event):
        return None
    if event.get('type') in {'mcp_tool_result', 'dashboard_tool_result'}:
        # Polling/evaluation stays in the complete event log, including errors.
        # Ordinary UI operations default to model-visible evidence. This is an
        # explicit audience chosen by the caller, not a tool-name heuristic.
        if event.get('context_audience', (call_event or {}).get('context_audience')) == 'audit':
            return None
        from .execution_payloads import execution_result_for_model
        evidence = {key: event[key] for key in (
            'type', 't', 'tool', 'via', 'call_event_id', 'ok', 'error', 'arguments',
            'dashboard_actual_tool', 'dashboard_actual_arguments',
        ) if key in event}
        if call_event is not None and 'arguments' in call_event:
            evidence['arguments'] = call_event['arguments']
        ref = event.get('evidence_ref') or {
            'path': 'events.jsonl', 'event_type': event['type'],
            **({'call_event_id': event['call_event_id']} if 'call_event_id' in event
               else {'event_t': event.get('t')}),
        }
        if 'result' in event:
            payload = canonical_tool_payload(event['result'])
            evidence['result'] = execution_result_for_model(event.get('tool'), payload, detail_ref=ref)
            # Extra MCP observations are evidence, even for a compactable tool.
            if isinstance(payload, dict) and '_mcp_additional_content' in payload:
                evidence['result'] = {**evidence['result'],
                                      '_mcp_additional_content': payload['_mcp_additional_content']}
        if not isinstance(evidence.get('result'), dict) or 'evidence_ref' not in evidence['result']:
            evidence['evidence_ref'] = ref
        return redact_image_wire_payload(evidence)
    evidence = {k: v for k, v in event.items()
                if k not in {'_model_attachments', MODEL_ATTACHMENTS_KEY, 'context_capture', 'dashboard_timing'}}
    return redact_image_wire_payload(evidence)


def imported_evidence(wire):
    """Recognize only the host's explicit historical-evidence envelope."""
    for item in wire:
        content = item.get('content')
        texts = [content] if isinstance(content, str) else [
            b.get('text') for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        for text in texts:
            if isinstance(text, str) and text.startswith('IMPORTED_HISTORICAL_EVIDENCE:\n'):
                try:
                    value = json.loads(text.split('\n', 1)[1])
                except ValueError:
                    continue
                if isinstance(value, dict):
                    return value
    return None


def clean_imported_history(session, text_wire):
    """Migrate already saved raw imports without rewriting native tool history."""
    from .context_stack import compact_json
    retained = []
    for entry in session.entries:
        if entry.get('external_projection_version') == EXTERNAL_PROJECTION_VERSION:
            retained.append(entry)
            continue
        evidence = imported_evidence(entry['wire']) if entry['category'] == 'history' else None
        if evidence is not None:
            projected = project_external_event(evidence)
            if projected is None:
                continue
            entry = {**entry, 'external_projection_version': EXTERNAL_PROJECTION_VERSION,
                     'wire': text_wire('IMPORTED_HISTORICAL_EVIDENCE:\n' + compact_json(projected))}
        retained.append(entry)
    session.entries = retained
