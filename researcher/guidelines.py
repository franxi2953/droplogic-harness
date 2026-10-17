"""Stable scientific instructions owned and shipped by the Researcher service."""
import json
from pathlib import Path


def load_core_researcher_context():
    root = Path(__file__).parent / "context" / "core_researcher"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    sections = ["# Shared Core Researcher guidelines"]
    for name in manifest["attachments"]:
        content = (root / name).read_text(encoding="utf-8").strip()
        sections.append(f"## {name}\n\n{content}")
    return "\n\n".join(sections)
