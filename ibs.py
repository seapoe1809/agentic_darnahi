"""IBS tracker: food and symptom logs, FODMAP lookup, and plain-language patterns.

The FODMAP list is the bundled IBS module's fodmap_repo.json (high/low rating, FODMAP groups, safe serving).
Insights describe patterns in the user's own log; they are not a diagnosis.
"""
import json
import re
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from measurements import chart, stamp

MODULE_DIR = Path(__file__).resolve().parent / 'install_module' / 'Ibs_Module' / 'uploads'
FODMAP_FILE = MODULE_DIR / 'fodmap_repo.json'

TABS = {'food': 'Food', 'symptoms': 'Symptoms', 'checker': 'Food checker'}
MEALS = {
    'breakfast': ('Breakfast', '🍳'),
    'lunch': ('Lunch', '🥗'),
    'dinner': ('Dinner', '🍲'),
    'snack': ('Snack', '🍎'),
    'drink': ('Drink', '🥤'),
}
BRISTOL = {
    1: ('Separate hard lumps', 'Severe constipation'),
    2: ('Lumpy, sausage-shaped', 'Mild constipation'),
    3: ('Sausage with cracks', 'Normal'),
    4: ('Smooth, soft sausage', 'Normal'),
    5: ('Soft blobs with clear edges', 'Lacking fibre'),
    6: ('Mushy, fluffy pieces', 'Mild diarrhea'),
    7: ('Watery, no solid pieces', 'Severe diarrhea'),
}
SYMPTOMS = {
    'bloating': ('Bloating', '🎈'),
    'pain': ('Abdominal pain', '⚡'),
    'cramping': ('Cramping', '🌀'),
    'gas': ('Gas', '💨'),
    'nausea': ('Nausea', '🤢'),
    'heartburn': ('Heartburn', '🔥'),
    'incomplete': ('Incomplete emptying', '⏳'),
    'mucus': ('Mucus', '💧'),
    'fatigue': ('Tiredness', '😴'),
    'blood': ('Blood in stool', '🩸'),
}
GROUPS = ('oligos', 'fructose', 'polyols', 'lactose')
GROUP_NAMES = {'oligos': 'fructans/GOS', 'fructose': 'excess fructose', 'polyols': 'polyols', 'lactose': 'lactose'}
EXERCISES = [
    {'id': 'belly', 'title': 'Belly breathing', 'image': 'breathing2.webp', 'seconds': 60,
     'steps': ['Sit or lie somewhere quiet and comfortable.', 'Rest one hand on your belly.',
               'Breathe in through your nose and let your belly rise, then breathe out slowly.',
               'Follow the circle. Don’t force it; gentle is enough.']},
    {'id': 'paced', 'title': 'Paced breathing', 'image': 'breathing.webp', 'seconds': 60,
     'steps': ['Breathe in as the prompt says “breathe in”.', 'Breathe out a little longer than you breathed in.',
               'Keep your shoulders relaxed.']},
    {'id': 'vagal', 'title': 'Vagal gut exercise', 'image': 'boston_breath.webp', 'seconds': 60,
     'steps': ['Lie down and breathe in deeply.', 'Bear down gently with your throat closed for a few seconds, then let go.',
               'Breathe normally, then repeat. Skip this one if you have heart or blood pressure problems.']},
    {'id': 'clasp', 'title': 'Hand clasp', 'image': 'clasp.webp', 'seconds': 60,
     'steps': ['Clasp your fingers together as shown.', 'Pull your hands apart against the grip for 15 seconds.',
               'Let go and rest, then repeat. It shifts attention away from gut discomfort.']},
]
EXERCISE_IMAGES = {exercise['image'] for exercise in EXERCISES}
TIPS = [
    'Eat regular meals and take your time eating.',
    'Drink enough water through the day, and limit caffeine, alcohol, and fizzy drinks.',
    'Go easy on fatty, spicy, and processed foods if they bother you.',
    'Soluble fibre such as oats or psyllium often helps; add it slowly.',
    'Stay active: a daily walk can ease bloating and constipation.',
    'A low-FODMAP diet works best for a few weeks with a dietitian, then foods are added back one at a time.',
]
# Well-known low-FODMAP swaps (Monash University guidance) for frequently eaten high-FODMAP foods.
SWAPS = {
    'garlic': 'garlic-infused oil', 'onion': 'chives or the green part of spring onions', 'leek': 'the green leaves of leeks',
    'shallot': 'chives', 'wheat': 'sourdough spelt or gluten-free bread, rice, or oats', 'bread': 'sourdough spelt or gluten-free bread',
    'pasta': 'gluten-free or rice pasta', 'apple': 'orange, kiwi, or strawberries', 'pear': 'orange or grapes',
    'mango': 'pineapple or papaya', 'watermelon': 'cantaloupe or honeydew', 'milk': 'lactose-free milk or almond milk',
    'yogurt': 'lactose-free yogurt', 'ice cream': 'lactose-free ice cream or sorbet', 'honey': 'maple syrup',
    'cashew': 'peanuts or macadamias', 'pistachio': 'peanuts or walnuts', 'hummu': 'a small portion (about 2 tbsp) or baba ganoush',
    'bean': 'canned lentils (rinsed, small portion) or firm tofu', 'chickpea': 'canned chickpeas, rinsed, in a small portion',
    'mushroom': 'oyster mushrooms or canned champignons', 'cauliflower': 'broccoli heads or carrots', 'asparagus': 'green beans or zucchini',
    'avocado': 'a smaller portion (about 1/8 of an avocado)', 'cherry': 'blueberries or grapes', 'dried': 'a few grapes or a small banana',
}

STOPWORDS = frozenset('about after again also and any are bad before can does eat eating food foods for good have '
                      'high how into ate low much safe should some than that the them then this what when which '
                      'with would your fodmap fodmaps okay ok is it a an of to in on my me i or'.split())


def singular(word):
    if len(word) > 3 and word.endswith('ies'):
        return word[:-3] + 'y'
    if len(word) > 3 and word.endswith('oes'):
        return word[:-2]
    if len(word) > 3 and word.endswith('s') and not word.endswith(('ss', 'us', 'is')):
        return word[:-1]
    return word


def words(text):
    return [singular(word) for word in re.findall(r"[a-z]+", text.casefold())]


@lru_cache(maxsize=1)
def fodmap_foods():
    foods = []
    for item in json.loads(FODMAP_FILE.read_text()):
        details = item.get('details') or {}
        keys = []
        name = item['name']
        examples = re.search(r'\be\.g\.\s*(.*)', name)
        aliases = name.split('/') + (examples.group(1).split(',') if examples and '(' not in name else [])
        for alias in aliases:
            key = words(re.sub(r'\(.*?\)|e\.g\..*', '', alias))
            if key:
                keys.append(tuple(key))
        foods.append({'name': item['name'], 'fodmap': item['fodmap'], 'category': item['category'],
                      'groups': [group for group in GROUPS if details.get(group)], 'serving': item.get('qty'),
                      'keys': keys})
    return foods


def match_fodmap(text, limit=8):
    """FODMAP entries named in text: whole names first, then single words that appear in food names."""
    tokens = words(text)
    used, found = set(), []
    candidates = sorted(((key, food) for food in fodmap_foods() for key in food['keys']), key=lambda pair: -len(pair[0]))
    for key, food in candidates:
        for start in range(len(tokens) - len(key) + 1):
            span = set(range(start, start + len(key)))
            if tuple(tokens[start:start + len(key)]) == key and not span & used:
                used |= span
                if food not in found:
                    found.append(food)
                break
    exact = list(found)
    for index, token in enumerate(tokens):
        if index in used or len(token) < 4 or token in STOPWORDS:
            continue
        related = sorted((food for food in fodmap_foods() if any(token in key for key in food['keys'])),
                         key=lambda food: len(food['name']))
        found += [food for food in related[:3] if food not in found]
    return found[:limit], exact


def describe(food):
    groups = ', '.join(GROUP_NAMES[group] for group in food['groups'])
    text = f'{food["name"]}: {food["fodmap"]} FODMAP'
    if groups:
        text += f' ({groups})'
    if food['serving']:
        text += f'; serving checked: {food["serving"]}'
    return text


def swap_for(food):
    names = ' '.join(' '.join(key) for key in food['keys'])
    return next((swap for word, swap in SWAPS.items() if word in names), None)


def prompt_entries(foods):
    """Compact entries for the model; high-FODMAP foods carry a known swap when there is one."""
    entries = []
    for food in foods:
        entry = {'food': food['name'], 'fodmap': food['fodmap'],
                 'groups': [GROUP_NAMES[group] for group in food['groups']]}
        if food['serving']:
            entry['serving'] = food['serving']
        if food['fodmap'] == 'high' and swap_for(food):
            entry['swap'] = swap_for(food)
        entries.append(entry)
    return entries


def checker_fallback(foods):
    if not foods:
        return 'That food isn’t in the FODMAP list. Try a simpler name, such as “onion” or “apple”.'
    lines = []
    for food in foods:
        swap = swap_for(food) if food['fodmap'] == 'high' else None
        lines.append(describe(food) + (f'. Try {swap} instead.' if swap else '.'))
    return '\n'.join(lines)


def short_name(name):
    """'Wheat foods e.g. Bread, cereal, pasta' -> 'Wheat foods (bread, cereal, pasta)'; 'Hummus / houmous' -> 'Hummus'."""
    examples = re.search(r'\s*\be\.g\.\s*(.*)', name)
    if examples and '(' not in name:
        return f'{name[:examples.start()]} ({examples.group(1).lower()})'
    return name.split(' / ')[0].strip()


def food_flags(text):
    """High-FODMAP foods named in a logged meal (whole-name matches only)."""
    return [short_name(food['name']) for food in match_fodmap(text)[1] if food['fodmap'] == 'high']


def hour_label(hour):
    hour = int(hour) % 24
    return '12 AM' if hour == 0 else '12 PM' if hour == 12 else f'{hour % 12} {"AM" if hour < 12 else "PM"}'


def food_chart(entries):
    """Meals by time of day: icons on a day-by-hour grid; high-FODMAP meals ringed."""
    series = []
    for level, css in (('Low or unknown FODMAP', 'scatter food-low'), ('Contains high FODMAP', 'scatter food-high')):
        points = [(entry.taken, entry.taken.hour + entry.taken.minute / 60,
                   f'{MEALS[entry.meal][0]}: {entry.food} · {stamp(entry.taken)}', MEALS[entry.meal][1])
                  for entry in entries if bool(food_flags(entry.food)) == (css.endswith('high'))]
        if points:
            series.append((level, css, points))
    return chart(series, y_fixed=(0, 24, 6, hour_label))


def symptom_chart(entries, view):
    """Stool type over time with the usual 3-4 band, or overall symptom severity 0-10."""
    if view == 'severity':
        rated = [entry for entry in entries if entry.severity is not None]
        series = [('Severity', 'line-severity', [
            (entry.taken, entry.severity, f'Severity {entry.severity}/10'
             f'{" · " + ", ".join(SYMPTOMS[key][0].lower() for key in entry.symptom_keys) if entry.symptom_keys else ""}'
             f' · {stamp(entry.taken)}') for entry in rated])] if rated else []
        bands = [(0, 3, 'band-normal', 'Mild 0–3')]
        return chart(series, bands, y_fixed=(0, 10, 2, str)) if series else None, bands
    typed = [entry for entry in entries if entry.bristol]
    series = [('Stool type', 'line-bristol', [
        (entry.taken, entry.bristol, f'Type {entry.bristol}: {BRISTOL[entry.bristol][0].lower()}'
         f'{" · urgent" if entry.urgency else ""} · {stamp(entry.taken)}') for entry in typed])] if typed else []
    bands = [(2.6, 4.4, 'band-normal', 'Usual stool types 3–4')]
    return chart(series, bands, y_fixed=(0, 8, 1, lambda value: str(value) if 1 <= value <= 7 else '')) if series else None, bands


def insight(tone, text):
    return {'tone': tone, 'text': text}


def symptom_insights(symptoms, foods):
    notes = []
    if any('blood' in entry.symptom_keys for entry in symptoms):
        notes.append(insight('alert', 'You logged blood in your stool. Contact your care team; this needs checking.'))
    types = [entry.bristol for entry in symptoms if entry.bristol]
    if types:
        usual = sum(3 <= value <= 4 for value in types)
        hard = sum(value <= 2 for value in types)
        loose = sum(value >= 6 for value in types)
        notes.append(insight('good' if usual / len(types) >= .6 else 'watch',
                             f'{usual} of {len(types)} bowel movements ({round(100 * usual / len(types))}%) were the usual types 3–4.'))
        if hard / len(types) >= .25 and loose / len(types) >= .25:
            notes.append(insight('watch', 'You log both hard (types 1–2) and loose (types 6–7) stools often: a mixed pattern.'))
        elif hard / len(types) >= .25:
            notes.append(insight('watch', f'{hard} were hard (types 1–2), which leans toward constipation. Water, '
                                          'soluble fibre, and movement can help.'))
        elif loose / len(types) >= .25:
            notes.append(insight('watch', f'{loose} were loose (types 6–7), which leans toward diarrhea. Keep up fluids.'))
        days = {entry.taken.date() for entry in symptoms if entry.bristol}
        span = max((max(days) - min(days)).days + 1, 1)
        notes.append(insight('info', f'About {len(types) / span:.1f} bowel movements a day over {span} day{"s" if span != 1 else ""}.'))
    counts = Counter(key for entry in symptoms for key in entry.symptom_keys if key != 'blood')
    if counts:
        top = ', '.join(f'{SYMPTOMS[key][0].lower()} ({count})' for key, count in counts.most_common(3))
        notes.append(insight('info', f'Most logged symptoms: {top}.'))
    notes += trigger_insights(symptoms, foods)
    return notes


def trigger_insights(symptoms, foods):
    """High-FODMAP foods that were followed within 24 hours by a rough symptom entry, at least twice."""
    rough = [entry for entry in symptoms if (entry.severity or 0) >= 5 or (entry.bristol or 0) >= 6]
    followed, eaten = Counter(), Counter()
    for entry in foods:
        for name in set(food_flags(entry.food)):
            eaten[name] += 1
            if any(timedelta(hours=1) <= symptom.taken - entry.taken <= timedelta(hours=24) for symptom in rough):
                followed[name] += 1
    notes = []
    for name, count in followed.most_common(3):
        if count >= 2:
            notes.append(insight('watch', f'Symptoms followed {count} of {eaten[name]} meals with {name.lower()} '
                                          'within a day. A dietitian can help you test whether it is a trigger.'))
    return notes


def food_insights(foods):
    notes = []
    if not foods:
        return notes
    flagged = [entry for entry in foods if food_flags(entry.food)]
    notes.append(insight('good' if len(flagged) / len(foods) < .3 else 'watch',
                         f'{len(flagged)} of {len(foods)} logged meals included a high-FODMAP food.'))
    common = Counter(name for entry in flagged for name in set(food_flags(entry.food))).most_common(3)
    if common:
        notes.append(insight('info', 'High-FODMAP foods you log most: ' +
                             ', '.join(f'{name.lower()} ({count})' for name, count in common) + '. Check swaps in Food checker.'))
    days = {entry.taken.date() for entry in foods}
    meals = [entry for entry in foods if entry.meal in ('breakfast', 'lunch', 'dinner')]
    if len(days) >= 3 and len(meals) / len(days) < 2.5:
        notes.append(insight('tip', 'Regular meals help IBS. You log fewer than three main meals on most days.'))
    return notes
