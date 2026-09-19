"""Offline compatibility check against the actual AutoCache injector binary."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.autocache_probe_adapter import transform, without_markers

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--helper', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError('Fresh evidence file required')
    source = json.loads(args.source.read_text(encoding='utf-8'))
    result, diagnostic = transform(source, args.helper)
    diagnostic['adapter_preserves_request'] = without_markers(source) == without_markers(result)
    args.output.write_text(json.dumps({'diagnostic': diagnostic, 'adapted_payload': result}, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in diagnostic.items() if k not in ('helper_stderr', 'estimated_metadata_not_measured_usage')}))
