"""Project recorded observations into model evidence, independently of the UI log."""
from __future__ import annotations

import json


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


def project_external_event(event):
    from .ai_provider import MODEL_ATTACHMENTS_KEY, redact_image_wire_payload
    from .tool_payloads import canonical_tool_payload
    if is_calibration_event(event):
        return None
    evidence = {k: v for k, v in event.items()
                if k not in {'_model_attachments', MODEL_ATTACHMENTS_KEY, 'context_capture', 'dashboard_timing'}}
    if event.get('type') in {'mcp_tool_result', 'dashboard_tool_result'}:
        evidence['result'] = canonical_tool_payload(evidence.get('result'))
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
        evidence = imported_evidence(entry['wire']) if entry['category'] == 'history' else None
        if evidence is not None:
            projected = project_external_event(evidence)
            if projected is None:
                continue
            if projected != evidence:
                entry = {**entry, 'wire': text_wire('IMPORTED_HISTORICAL_EVIDENCE:\n' + compact_json(projected))}
        retained.append(entry)
    session.entries = retained
