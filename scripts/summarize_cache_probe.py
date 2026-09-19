"""Compare measured event-probe usage; keep every request and cold miss visible."""
import argparse
import json
from pathlib import Path
from statistics import median


def summarize(path):
    report = json.loads(path.read_text(encoding='utf-8'))
    rows = report['requests']
    total = sum(row.get('total_input_tokens') or 0 for row in rows)
    read = sum(row.get('cache_read_input_tokens') or 0 for row in rows)
    return {
        'report': str(path), 'policy': report.get('cache_policy'),
        'continuity_passed': report.get('passed'), 'error': report.get('error'),
        'requests': len(rows), 'input_tokens': total, 'cache_read_tokens': read,
        'weighted_cache_read_fraction': read / total if total else None,
        'output_tokens': sum(row.get('output_tokens') or 0 for row in rows),
        'median_response_seconds': median(row['elapsed_seconds'] for row in rows) if rows else None,
        'provider_retries': sum(row.get('retry_attempts') or 0 for row in rows),
        'wake_delays_seconds': [wake['idle_seconds'] for wake in report['wakes']],
        'hardware_calls': report['hardware_calls'],
        'per_request': [{'phase': row['phase'], 'input_tokens': row['total_input_tokens'],
                         'cache_read_fraction': row.get('cache_read_fraction'),
                         'response_seconds': row['elapsed_seconds']} for row in rows],
        'note': 'Includes initial cold requests and all subsequent misses. Provider-reported usage, not independently verified billing.',
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reports', type=Path, nargs='+')
    args = parser.parse_args()
    print(json.dumps([summarize(path) for path in args.reports], indent=2))
