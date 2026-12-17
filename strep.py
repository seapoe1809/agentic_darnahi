"""Strep throat module: McIsaac (modified Centor) risk check, a sore-throat diary, and learning chapters.

Chapter text comes from the original Strep module, kept in install_module/Strep_Module/chapters.json.
The check estimates the chance of strep; it is informational and never a diagnosis or a prescription.
"""
import json
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from anxiety import markdown_html
from measurements import chart, stamp

MODULE_DIR = Path(__file__).resolve().parent / 'install_module' / 'Strep_Module'
MEDIA_DIR = MODULE_DIR / 'uploads'
MEDIA = {'impetigo.jpeg', 'rheumatic_fever.jpeg', 'strep_throat.jpg'}

TABS = {'check': 'Check', 'track': 'Diary', 'learn': 'Learn'}
AGES = {'0-2': ('Under 3', 0), '3-14': ('3 to 14 years', 1), '15-44': ('15 to 44 years', 0), '45+': ('45 or older', -1)}
CRITERIA = {
    'fever': 'Fever over 38 °C (100.4 °F)',
    'exudate': 'Swollen tonsils or white patches on them',
    'nodes': 'Tender, swollen glands at the front of the neck',
    'no_cough': 'No cough',
}
RED_FLAGS = {
    'breathing': 'Trouble breathing',
    'drooling': 'Drooling or can’t swallow saliva',
    'voice': 'Muffled “hot potato” voice',
    'neck': 'Stiff neck or can’t open the mouth fully',
}
HISTORY = 'Past rheumatic fever, or sudden tics, OCD, or anxiety after a strep infection'
RISK = {  # McIsaac score: (chance of strep, advice)
    0: ('1–2.5%', 'Strep is unlikely. A test or antibiotics are usually not needed; most sore throats are viral.'),
    1: ('5–10%', 'Strep is unlikely. A test or antibiotics are usually not needed; most sore throats are viral.'),
    2: ('11–17%', 'Consider a rapid strep test. Antibiotics only help if the test is positive.'),
    3: ('28–35%', 'A rapid strep test is advised. Antibiotics only help if the test is positive.'),
    4: ('51–53%', 'A strep test is strongly advised. See a clinician soon; they may treat right away.'),
}
DIARY_SYMPTOMS = {
    'sore_throat': ('Sore throat', '🗣️'),
    'swallowing': ('Painful swallowing', '😣'),
    'glands': ('Swollen glands', '🫧'),
    'patches': ('White patches', '⚪'),
    'cough': ('Cough', '😷'),
    'runny_nose': ('Runny nose', '🤧'),
    'rash': ('Sandpaper rash', '🔴'),
    'stomach': ('Stomach ache', '🤢'),
    'joints': ('Painful, swollen joints', '🦵'),
    'dark_urine': ('Dark or red urine', '🟤'),
}
TESTS = {'': 'No test', 'positive': 'Rapid test positive', 'negative': 'Rapid test negative'}
# Short, checked facts passed with every Darnabot question so answers stay accurate.
FACTS = [
    'Most sore throats are viral; about 1 in 10 adults and 3 in 10 children with a sore throat have strep.',
    'Symptoms start 2 to 5 days after exposure.',
    'Strep stops being contagious about 12 to 24 hours after starting antibiotics, not when the course is finished. '
    'Untreated, it can spread for 2 to 3 weeks.',
    'Only a rapid strep test or throat culture confirms strep.',
    'Rheumatic fever can follow 1 to 5 weeks after untreated strep and can damage heart valves.',
    'Get urgent care for trouble breathing, drooling, a muffled voice, or not being able to open the mouth.',
]
CHAPTERS = [
    ('Introduction', 'Introduction', [('strep_throat.jpg', 'Strep throat: a sore throat with swollen tonsils and white patches, sometimes with red spots on the palate.'),
                                      ('impetigo.jpeg', 'Impetigo: a contagious skin infection, also caused by group A strep, with red sores that spread quickly.')]),
    ('Rheumatic fever and other complications', 'Rheumatic_fever', [('rheumatic_fever.jpeg', 'Rheumatic fever: features that can appear a few weeks after an untreated strep infection.')]),
    ('What should I do?', 'Diagnosis_treatment', []),
]
TEST_LINKS = [
    ('Buy a strep test in the US', 'https://thedigitalhealthstore.com/products/strepaim-73025-strep-a-25-tests'),
    ('Buy a strep test elsewhere', 'https://www.doccheckshop.eu/laboratory/tests/more-tests/13924/stera-healthcare-stera-strep-a-quick-test'),
    ('Buy a strep test in India', 'https://www.ganeshdiagnostic.com/group-a-streptococcal-test'),
]
INFO_LINKS = [
    ('Understanding strep throat (CDC)', 'https://www.cdc.gov/group-a-strep/about/strep-throat.html'),
    ('Understanding rheumatic fever (CDC)', 'https://www.cdc.gov/group-a-strep/about/rheumatic-fever.html'),
    ('Centor score, McIsaac modification (MDCalc)', 'https://www.mdcalc.com/calc/104/centor-score-modified-mcisaac-strep-pharyngitis'),
]
CARE_TIPS = [
    'Rest, drink plenty of fluids, and try warm drinks, honey (not for babies under 1), or cold treats for the pain.',
    'Gargle with warm salt water, and use acetaminophen or ibuprofen as directed for pain and fever.',
    'If you take antibiotics, finish the whole course even after you feel better. That prevents rheumatic fever.',
    'Strep stops spreading about 12 hours after starting antibiotics. Stay home until then and the fever is gone.',
    'Replace your toothbrush, wash hands often, and don’t share cups or utensils.',
]


def score(age, criteria):
    """McIsaac score: one point per Centor criterion, plus 1 for ages 3-14, minus 1 for 45 and older."""
    value = AGES[age][1] + sum(1 for key in CRITERIA if key in criteria)
    return value


def assess(age, criteria, history, red_flags):
    points = score(age, criteria)
    chance, advice = RISK[min(max(points, 0), 4)]
    level = 'low' if points <= 1 else 'moderate' if points <= 3 else 'high'
    notes = []
    if red_flags:
        notes.append('Warning signs: ' + ', '.join(RED_FLAGS[key].lower() for key in red_flags) +
                     '. Get urgent care now or call your local emergency number.')
    if age == '0-2':
        notes.append('Strep throat is uncommon under age 3. A clinician should check any young child who seems unwell.')
    if history:
        notes.append('Because of past rheumatic fever or strep-related symptoms, get tested whatever the score.')
        if level == 'low':
            level = 'moderate'
    return {'score': points, 'chance': chance, 'advice': advice, 'level': level, 'notes': notes,
            'urgent': bool(red_flags)}


@lru_cache(maxsize=1)
def chapters():
    texts = json.loads((MODULE_DIR / 'chapters.json').read_text())
    result = []
    for title, name, figures in CHAPTERS:
        body = texts.get(name, '').replace('***Take the self assessment test to assess your risk!***', '')
        body = body.split('**Important Note**')[0]
        result.append({'title': title, 'html': markdown_html(body), 'figures': figures})
    return result


def to_f(celsius):
    return celsius * 9 / 5 + 32


def temperature_text(celsius, unit):
    return f'{to_f(celsius):.1f} °F' if unit == 'F' else f'{celsius:.1f} °C'


def diary_chart(entries, unit):
    with_temp = [entry for entry in entries if entry.temp_c is not None]
    if with_temp:
        convert = to_f if unit == 'F' else (lambda value: value)
        points = [(entry.taken, convert(entry.temp_c), f'{temperature_text(entry.temp_c, unit)}'
                   f'{" · pain " + str(entry.pain) + "/10" if entry.pain is not None else ""} · {stamp(entry.taken)}')
                  for entry in with_temp]
        band = (convert(36.1), convert(37.9), 'band-normal', f'No fever (below {temperature_text(38, unit)})')
        scale = (95, 105, 2, str) if unit == 'F' else (35, 41, 1, str)
        return chart([('Temperature', 'line-temp', points)], [band], y_fixed=scale), [band]
    rated = [entry for entry in entries if entry.pain is not None]
    if rated:
        points = [(entry.taken, entry.pain, f'Throat pain {entry.pain}/10 · {stamp(entry.taken)}') for entry in rated]
        band = (0, 3, 'band-normal', 'Mild pain 0–3')
        return chart([('Throat pain', 'line-pain', points)], [band], y_fixed=(0, 10, 2, str)), [band]
    return None, []


def insight(tone, text):
    return {'tone': tone, 'text': text}


def diary_insights(entries, last_check, unit):
    notes = []
    if any('joints' in entry.symptom_keys or 'dark_urine' in entry.symptom_keys for entry in entries):
        notes.append(insight('alert', 'Painful swollen joints or dark urine after a sore throat can be a sign of rheumatic '
                                      'fever or a kidney problem. See a clinician promptly.'))
    if not entries:
        return notes
    temps = [entry for entry in entries if entry.temp_c is not None]
    if temps:
        latest = temps[-1]
        feverish = latest.temp_c >= 38
        notes.append(insight('watch' if feverish else 'good',
                             f'Latest temperature {temperature_text(latest.temp_c, unit)}: '
                             f'{"a fever" if feverish else "no fever"}.'))
        if latest.temp_c >= 40:
            notes.append(insight('alert', 'A temperature of 40 °C (104 °F) or more needs prompt medical advice.'))
        fever = [entry for entry in temps if entry.temp_c >= 38]
        if len(fever) >= 2 and fever[-1].taken - fever[0].taken >= timedelta(days=3):
            notes.append(insight('watch', 'Fever has lasted 3 days or more. See a clinician if you have not already.'))
    pains = [entry.pain for entry in entries if entry.pain is not None]
    if len(pains) >= 2:
        change = pains[-1] - pains[0]
        notes.append(insight('good' if change < 0 else 'watch' if change > 0 else 'info',
                             f'Throat pain went from {pains[0]} to {pains[-1]} out of 10.'))
    tests = [entry for entry in entries if entry.test]
    if tests:
        test = tests[-1]
        notes.append(insight('watch' if test.test == 'positive' else 'info',
                             f'Last rapid strep test ({stamp(test.taken)}): {test.test}.'
                             + (' A clinician can prescribe antibiotics.' if test.test == 'positive' else
                                ' A negative rapid test in a child may be checked with a throat culture.')))
    doses = [entry for entry in entries if entry.antibiotic]
    if doses:
        day = (entries[-1].taken.date() - doses[0].taken.date()).days + 1
        notes.append(insight('tip', f'Day {day} of antibiotics. Finish the whole course (often 10 days) even if you feel better.'))
        after = [entry for entry in temps if entry.taken - doses[0].taken >= timedelta(hours=48) and entry.temp_c >= 38]
        if after:
            notes.append(insight('watch', 'Still feverish 48 hours after starting antibiotics. Check in with your clinician.'))
    if last_check is None:
        notes.append(insight('tip', 'Use the Check tab to estimate the chance this is strep.'))
    return notes


def check_fallback(result):
    text = f'Your score of {result["score"]} means about a {result["chance"]} chance of strep. {result["advice"]}'
    text += ('\n\nStrep throat is a bacterial infection that antibiotics cure. Treating it prevents rare but serious '
             'complications such as rheumatic fever, which can affect the heart and joints a few weeks later.')
    return text + '\n\nPlease see a doctor for advice. This is informational only.'
