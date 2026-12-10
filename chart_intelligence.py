"""Read the LForms fields used by the original Darnahi analyzer."""
import json
import re


TOPICS = {
    'medications': 'What medications are listed in my chart?',
    'history': 'What is my past medical history?',
    'allergies': 'What allergies are listed in my chart?',
    'overview': 'Summarize my chart',
}

SECTION_LABELS = {
    'medications': 'Medications',
    'history': 'Past medical history',
    'allergies': 'Allergies',
}

TOPIC_WORDS = {
    'medications': r'\b(?:medications?|meds|medicines?|prescriptions?)\b|\bwhat (?:am i taking|do i take)\b',
    'history': r'\b(?:past (?:medical |health )?history|medical history|health history|pmh|surgeries|procedures)\b',
    'allergies': r'\b(?:allerg(?:y|ies|ic)|reactions?)\b',
}


def chart_topics(question):
    text = question.strip().casefold().rstrip('?.')
    if text in {'summarize my chart', 'show my chart', 'my chart', 'chart summary'}:
        return tuple(SECTION_LABELS)
    if not re.search(r'\b(?:my|me|i|chart|listed|recorded)\b', text):
        return tuple(topic for topic in TOPIC_WORDS if re.fullmatch(TOPIC_WORDS[topic], text))
    if re.search(r'\b(?:dose adjustment|increase|decrease|stop|start|safe|interact|interactions|side effects|treat|should|can i)\b', text):
        return ()
    return tuple(topic for topic in TOPIC_WORDS if re.search(TOPIC_WORDS[topic], text))


def demographic_fields(nodes):
    fields = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        label = _key(node)
        if label in {'date of birth', 'biological sex'}:
            fields.setdefault(label, node)
        for key, field in demographic_fields(_entries(node)).items():
            fields.setdefault(key, field)
    return fields


def read_chart(path):
    with path.open('rb') as source:
        data = json.loads(source.read(2_000_001))
    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        raise ValueError('Invalid chart')
    history = data.get('darnahiHistory', {})
    labels = {'past': 'Past medical history', 'surgical': 'Surgical history', 'other': 'Other history'}
    additions = []
    if isinstance(history, dict):
        for key, label in labels.items():
            section = history.get(key)
            if isinstance(section, dict) and isinstance(section.get('text'), str) and section['text'].strip():
                additions.append({'linkId': '/conditions', 'items': [
                    {'questionCode': 'condition', 'value': f'{label}: {section["text"].strip()}'},
                ]})
    return [*data['items'], *additions]


def _value(item):
    value = item.get('value')
    if isinstance(value, dict):
        value = value.get('text') or value.get('display')
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()
    return ''


def _key(item):
    label = item.get('question', '')
    return label.strip().rstrip(':').casefold() if isinstance(label, str) else ''


def _entries(item):
    children = item.get('items')
    return (child for child in children if isinstance(child, dict)) if isinstance(children, list) else ()


def _row(item, fields):
    values = {}
    for child in _entries(item):
        code = child.get('questionCode')
        name = fields.get(code if isinstance(code, str) else '') or fields.get(_key(child))
        if name and (value := _value(child)):
            values[name] = value
    return values


def chart_facts(nodes):
    facts = {section: [] for section in SECTION_LABELS}
    for item in nodes:
        if not isinstance(item, dict):
            continue
        label = _key(item)
        if label == 'medications' or item.get('linkId') == '/medications':
            entry = _row(item, {
                'med_name': 'name', 'medications': 'name', 'medication': 'name',
                'med_strength': 'strength', 'strength': 'strength',
                'med_instructions': 'instructions', 'instructions': 'instructions',
                'med_resupply': 'resupply', 'resupply': 'resupply',
            })
            if entry:
                facts['medications'].append(entry)
        elif label == 'past medical history' or item.get('linkId') == '/conditions':
            entry = _row(item, {'condition': 'name', 'past medical history': 'name',
                                'cond_started': 'started', 'started': 'started'})
            if entry:
                facts['history'].append(entry)
        elif label == 'allergies' or item.get('questionCode') == 'allergies':
            for child in _entries(item):
                group = child if _key(child) == 'allergies and other dangerous reactions' else item
                entry = _row(group, {'allergy_name': 'name', 'name': 'name',
                                     'allergy_comment': 'comment', 'comment': 'comment'})
                if entry and entry not in facts['allergies']:
                    facts['allergies'].append(entry)
    return facts


def render_chart_facts(facts, topics):
    sections = []
    for topic in topics:
        entries = facts[topic]
        lines = [SECTION_LABELS[topic]]
        if not entries:
            lines.append('No entries recorded in Chartit.')
        for entry in entries:
            details = [entry.get('name', 'Name not recorded')]
            details.extend(f'{field.capitalize()}: {value}' for field, value in entry.items() if field != 'name')
            lines.append('• ' + ' · '.join(details))
        sections.append('\n'.join(lines))
    return '\n\n'.join(sections)
