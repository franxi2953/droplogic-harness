"""Portable append-only context, typed resources and explicit epoch compaction."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any

from .context_stack import compact_json, token_estimate


BASE_TOOL_NAMES = ('load_system', 'emergency_stop', 'stop_plan', 'execution_status_summary', 'read_context_file')
SEARCH_TOOL = {
    'name': 'search_tools',
    'description': 'Discover Harness tools by task or exact name. Returns up to three full schemas by default, maximum five. Load the Harness guide for hardware procedures.',
    'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 5, 'default': 3}},
        'required': ['query'], 'additionalProperties': False},
}
CALL_TOOL = {
    'name': 'call_tool',
    'description': 'Execute a discovered Harness tool. Arguments are validated by the host against its registered schema. Never call a tool whose schema is not loaded.',
    'inputSchema': {'type': 'object', 'properties': {'name': {'type': 'string'}, 'arguments': {'type': 'object'}},
                    'required': ['name', 'arguments'], 'additionalProperties': False},
}


def resource_hash(value: Any) -> str:
    return hashlib.sha256(compact_json(value).encode()).hexdigest()


class HeapSession:
    def __init__(self, identity: dict[str, Any], path: Path | None = None):
        self.identity, self.path = identity, path
        self.entries: list[dict[str, Any]] = []
        self.resources: dict[str, dict[str, Any]] = {}
        self.base: list[str] = []
        self.pending: list[str] = []
        self.system = ''
        # These values are fixed when the run's first HEAP request is built.
        # The initial goal occupies part of SYSTEM even when later goal updates
        # replace its text in the same stable slot.
        self.system_base_token_limit: int | None = None
        self.system_goal_tokens: int = 0
        self.system_token_limit: int | None = None
        self.initial_tools: list[dict[str, Any]] = []
        self.fixed_guides: list[dict[str, Any]] | None = None
        self.epoch = 0
        self.turn = 0
        self.sequence = 0
        self.checkpoint = ''
        self.previous_stack = None
        self.event_cursor = 0
        self.responses_replay_mode = 'native'
        if path and path.exists():
            saved = json.loads(path.read_text(encoding='utf-8'))
            if saved.get('identity') != identity:
                raise RuntimeError('Saved HEAP belongs to a different model/profile. Select a new Harness session; history was not discarded.')
            for field in ('entries', 'resources', 'base', 'pending', 'system',
                          'system_base_token_limit', 'system_goal_tokens', 'system_token_limit',
                          'initial_tools', 'epoch', 'turn', 'sequence', 'checkpoint',
                          'previous_stack', 'event_cursor', 'responses_replay_mode', 'fixed_guides'):
                if field in saved:
                    setattr(self, field, saved[field])

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        snapshot = {key: deepcopy(getattr(self, key)) for key in (
            'identity', 'entries', 'resources', 'base', 'pending', 'system',
            'system_base_token_limit', 'system_goal_tokens', 'system_token_limit',
            'initial_tools', 'epoch', 'turn', 'sequence', 'checkpoint',
            'previous_stack', 'event_cursor', 'responses_replay_mode', 'fixed_guides')}
        temp = self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        temp.replace(self.path)

    def add(self, category: str, wire: list[dict[str, Any]], *, group: str = '', resource: str = '', label: str = '', defined_resources=None):
        self.sequence += 1
        entry = {'entry_id': f'e{self.sequence}', 'category': category, 'wire': deepcopy(wire), 'group': group,
                 'resource': resource, 'label': label or category.replace('_', ' ').title(),
                 'defined_resources': list(defined_resources) if defined_resources is not None else
                     resource.split('|') if category in {'tool_schema', 'harness_guide', 'memory'} and resource else []}
        self.entries.append(entry)
        return entry

    def register(self, kind: str, name: str, content: Any) -> tuple[str, bool]:
        key = f'{kind}:{name}:{resource_hash(content)}'
        fresh = key not in self.resources
        if fresh:
            self.resources[key] = {'category': kind, 'name': name, 'content': deepcopy(content), 'score': 0,
                                   'tokens': token_estimate(content), 'version': resource_hash(content)}
        self.resources[key]['score'] += 1
        return key, fresh

    def score_tool(self, name: str):
        for resource in self.resources.values():
            if resource['category'] == 'tool_schema' and resource['name'] == name:
                resource['score'] += 1

    def active_resource_keys(self) -> set[str]:
        # A dependency/reference is not a definition. In particular, a recent
        # call cannot keep an old schema available after its discovery is gone.
        return set(self.base) | {key for entry in self.entries for key in self.defined_resources(entry)}

    @staticmethod
    def defined_resources(entry):
        return entry.get('defined_resources', entry.get('resource', '').split('|')
                         if entry['category'] in {'tool_schema', 'harness_guide', 'memory'} else [])

    def search(self, catalog: dict[str, dict], arguments: dict) -> tuple[dict, list[str]]:
        import re
        query = str(arguments.get('query') or '').strip()
        terms = set(re.findall(r'[a-z0-9]+', query.casefold()))
        if not terms:
            return {'ok': False, 'error': 'Supply a task or exact tool name.'}, []
        limit = min(5, max(1, int(arguments.get('limit', 3))))
        def relevance(item):
            name = item['name'].casefold()
            words = set(re.findall(r'[a-z0-9]+', name + ' ' + item.get('description', '').casefold()))
            name_words = set(re.findall(r'[a-z0-9]+', name))
            return 1000 * (query.casefold() == name) + 10 * len(terms & name_words) + len(terms & words)
        ranked = sorted(catalog.values(), key=lambda tool: (-relevance(tool), tool['name']))
        selected = [item for item in ranked if relevance(item) > 0][:limit]
        loaded, schemas, refs, keys = self.active_resource_keys(), [], [], []
        for tool in selected:
            definition = {k: deepcopy(tool[k]) for k in ('name', 'description', 'inputSchema') if k in tool}
            key, _ = self.register('tool_schema', tool['name'], definition)
            keys.append(key)
            if key in loaded:
                refs.append({'name': tool['name'], 'version': self.resources[key]['version'], 'already_loaded': True})
            else:
                schemas.append(definition)
        return {'ok': True, 'schemas': schemas, 'loaded': refs,
                'hint': 'Use call_tool(name, arguments) for a discovered tool; definitions above describe its arguments.'}, keys

    def resource_text(self, key):
        resource = self.resources[key]
        prefix = {'harness_guide': 'HARNESS_GUIDE', 'tool_schema': 'TOOL_SCHEMA', 'memory': 'LONG_TERM_MEMORY_SNAPSHOT'}[resource['category']]
        content = resource['content'] if isinstance(resource['content'], str) else compact_json(resource['content'])
        return f'{prefix}: {resource["name"]}\n{content}'

    def context_items(self, text_wire, *, include_memory=True):
        items, hints = [], {}
        def append(wire, category, label, entry_id='', resource=''):
            for item in wire:
                i = len(items)
                items.append(deepcopy(item))
                hint = {'category': category, 'label': label, 'region': 'messages_heap', 'entry_id': entry_id}
                if resource and resource in self.resources:
                    hint.update({'version': self.resources[resource]['version'], 'score': self.resources[resource]['score']})
                hints[str(i)] = hint
        for key in self.base:
            resource = self.resources[key]
            if not include_memory and resource['category'] == 'memory':
                continue
            append(text_wire(self.resource_text(key)), resource['category'],
                   {'harness_guide': 'Harness guide', 'tool_schema': 'Tool schema', 'memory': 'Long-term memory scratchpad'}[resource['category']] + ' · ' + resource['name'], key, key)
        if self.checkpoint:
            append(text_wire('HEAP_CHECKPOINT (historical evidence, not live state):\n' + self.checkpoint), 'checkpoint', 'Checkpoint')
        for entry in self.entries:
            if not include_memory and entry['category'] == 'memory':
                continue
            append(entry['wire'], entry['category'], entry['label'], entry['entry_id'], entry.get('resource', ''))
        return items, hints

    def compaction_candidate(self, recent_rounds=5, guide_budget=12000, schema_budget=8000, required_resources=()):
        groups = list(dict.fromkeys(e['group'] for e in self.entries if e.get('group')))
        protected_groups = set(groups[-recent_rounds:])
        split = next((i for i, e in enumerate(self.entries) if e.get('group') in protected_groups), len(self.entries))
        # Preserve a complete chronological suffix, including user steering and
        # resources interleaved with those tool exchanges.
        old, recent = self.entries[:split], self.entries[split:]
        if not old:
            return None
        bodies_in_recent = {key for e in recent for key in self.defined_resources(e)}
        required = {key for e in recent for key in e.get('resource', '').split('|') if key} | set(required_resources)
        candidates = self.active_resource_keys() - bodies_in_recent
        # Definitions needed by the retained suffix are independently promoted
        # when their original causal discovery exchange is retired.
        selected = required - bodies_in_recent
        latest = {(r['category'], r['name']): key for key, r in self.resources.items()}
        candidates = {key for key in candidates if latest[(self.resources[key]['category'], self.resources[key]['name'])] == key}
        budgets = {'harness_guide': guide_budget, 'tool_schema': schema_budget}
        for kind, budget in budgets.items():
            ordered = sorted((key for key in candidates if self.resources[key]['category'] == kind),
                             key=lambda key: (-self.resources[key]['score'], self.resources[key]['tokens'], key))
            used = sum(self.resources[key]['tokens'] for key in selected if self.resources[key]['category'] == kind)
            proposal = []
            for key in ordered:
                if key in selected:
                    continue
                cost = self.resources[key]['tokens']
                if used + cost <= budget:
                    proposal.append(key); used += cost
            prior = [key for key in self.base if key in candidates and key not in selected and self.resources[key]['category'] == kind]
            old_utility = sum(self.resources[key]['score'] for key in prior)
            new_utility = sum(self.resources[key]['score'] for key in proposal)
            mandatory_cost = sum(self.resources[key]['tokens'] for key in selected if self.resources[key]['category'] == kind)
            if mandatory_cost + sum(self.resources[key]['tokens'] for key in prior) <= budget and prior and new_utility <= old_utility * 1.1:
                proposal = prior
            selected.update(proposal)
        base = [key for key in self.base if key in selected]
        for entry in old:
            for key in entry.get('resource', '').split('|'):
                if key in selected and key not in base:
                    base.append(key)
        base.extend(sorted(selected - set(base)))
        # Compact only at an epoch boundary. Keep each resource family together
        # and keep the surviving order within it, regardless of changing scores.
        # The native recent exchanges remain chronological and untouched.
        family_order = {'tool_schema': 0, 'harness_guide': 1, 'memory': 2}
        base.sort(key=lambda key: family_order[self.resources[key]['category']])
        # Resource bodies are already represented in the retained base. The
        # compactor needs causal decisions/results, not another copy of guides.
        evidence = [e for e in old if e['category'] not in {'harness_guide', 'tool_schema', 'memory'}]
        return {'base': base, 'recent': deepcopy(recent), 'evidence': evidence,
                'removed_entries': len(old), 'prior_checkpoint': self.checkpoint}

    def commit_compaction(self, candidate, checkpoint):
        if self.pending:
            raise RuntimeError('Cannot compact pending tool calls.')
        if not checkpoint.strip() or token_estimate(checkpoint) > 3000:
            raise ValueError('Compaction did not return a non-empty checkpoint within 3000 tokens.')
        old = deepcopy((self.base, self.entries, self.checkpoint, self.epoch, self.resources))
        try:
            self.base, self.entries = candidate['base'], candidate['recent']
            self.checkpoint = checkpoint.strip()
            self.epoch += 1
            retained = self.active_resource_keys()
            self.resources = {key: {**resource, 'score': 0} for key, resource in self.resources.items() if key in retained}
            self.save()
        except Exception:
            self.base, self.entries, self.checkpoint, self.epoch, self.resources = old
            raise
