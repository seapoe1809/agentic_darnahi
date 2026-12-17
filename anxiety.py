"""Anxiety module: SUDS distress tracking, GAD-7 screening, CBT basics, and SOS exercises.

The learning chapters come from the original Anxiety module's text, kept in install_module/Anxiety_Module/chapters.json. Scores and insights are for self-understanding, not diagnosis.
"""
import json
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from markupsafe import Markup, escape

from measurements import chart, slope_per_week, stamp

MODULE_DIR = Path(__file__).resolve().parent / 'install_module' / 'Anxiety_Module'
MEDIA_DIR = MODULE_DIR / 'uploads'
MEDIA = {'4_step.jpeg', '54321.png', 'anxiety.jpg', 'anxiety_normal.jpeg', 'boston_breath.webp'}

TABS = {'track': 'SUDS', 'gad7': 'GAD-7', 'tools': 'Tools', 'learn': 'Learn'}
SUDS_LEVELS = {
    0: 'Totally calm and relaxed',
    10: 'Alert and calm',
    20: 'A little tension, easy to ignore',
    30: 'Mild distress; you can still focus',
    40: 'Mild to moderate; uncomfortable',
    50: 'Moderate; hard to ignore',
    60: 'Moderate to strong; hard to focus',
    70: 'Strong; thinking is affected',
    80: 'Very strong; hard to function',
    90: 'Extreme; feels close to unbearable',
    100: 'The worst distress you can imagine',
}
HELPERS = {
    'breathing': ('Breathing', '🌬️'),
    'grounding': ('5-4-3-2-1', '🖐️'),
    'reframe': ('Reframing', '💭'),
    'movement': ('Walk or exercise', '🚶'),
    'talk': ('Talked to someone', '🗣️'),
    'distraction': ('Refocus on a task', '🎯'),
    'rest': ('Rest or sleep', '😴'),
}
GAD7_QUESTIONS = [
    'Feeling nervous, anxious, or on edge',
    'Not being able to stop or control worrying',
    'Worrying too much about different things',
    'Trouble relaxing',
    'Being so restless that it is hard to sit still',
    'Becoming easily annoyed or irritable',
    'Feeling afraid, as if something awful might happen',
]
GAD7_CHOICES = ['Not at all', 'Several days', 'More than half the days', 'Nearly every day']
CRISIS = re.compile(r'suicid|kill (?:my ?self|me)|end (?:my|it all)|self[- ]?harm|hurt (?:my ?self)|don.?t want to (?:live|be here)'
                    r'|better off dead', re.I)
CRISIS_TEXT = ('If you might act on thoughts of harming yourself, call or text 988 (Canada and the US) or your local '
               'emergency number now. You deserve help right away.')

THINKING_TRAPS = [
    ('Catastrophizing', 'Jumping to the worst outcome.', '“What is most likely to happen, and could I cope with it?”'),
    ('Fortune telling', 'Predicting the future as if it were fact.', '“What else could happen?”'),
    ('Mind reading', 'Assuming you know what others think.', '“What evidence do I have?”'),
    ('All-or-nothing', 'Seeing things as total success or failure.', '“Is there a middle ground?”'),
    ('Should statements', 'Rigid rules for yourself or others.', '“What would I tell a friend?”'),
    ('Emotional reasoning', '“I feel scared, so it must be dangerous.”', '“Feelings are real, but are they facts?”'),
]
CBT_STEPS = [
    ('Notice the situation', 'Where were you, and what was happening?'),
    ('Name the feeling', 'Anxious, scared, tense? Rate it on SUDS from 0 to 100.'),
    ('Catch the thought', 'What went through your mind? Write it down word for word.'),
    ('Check the thought', 'Look for a thinking trap. What is the evidence for and against it?'),
    ('Find a balanced thought', 'A kinder, more realistic way to see it.'),
    ('Re-rate', 'Rate your SUDS again. Even a 10-point drop is progress.'),
]
IARR = [
    ('Relabel', 'Call it what it is: “This is an anxious thought,” not a fact or a warning.'),
    ('Reattribute', 'It is the brain’s alarm misfiring: a chemical reaction, not a message about who you are.'),
    ('Refocus', 'Turn your attention to something useful for 15 minutes: a walk, a task, music, cooking.'),
    ('Revalue', 'Over time the thought loses its pull. You see it as noise rather than danger.'),
]
HABITS = [
    ('Worry time', 'Set aside 15 minutes a day to worry on purpose. When a worry shows up at other times, note it and save it for then.'),
    ('Small steps toward fears', 'List feared situations from easiest to hardest. Start with the easiest and stay until the anxiety eases (this is how exposure therapy works).'),
    ('Go easy on reassurance', 'Checking and asking for reassurance brings quick relief but keeps the worry loop going. Try waiting it out a little longer each time.'),
    ('Daily movement', '15–20 minutes of brisk walking, jogging, or yoga lifts mood and burns off stress hormones.'),
    ('Journal', 'Write down symptoms, triggers, and what helped. Keep a short “flight plan” of tools that work for you.'),
    ('Controlled release', 'When fight energy builds, punch a pillow, do jumping jacks, or shout into a cushion for a minute.'),
]
SOS_STEPS = [
    {'title': 'Step 1: Get present', 'image': '54321.png', 'seconds': 60,
     'steps': ['Find a comfortable spot.', 'Name 5 things you can see, 4 you can touch, 3 you can hear, 2 you can smell, and 1 you can taste.',
               'Take your time with each one.']},
    {'title': 'Step 2: Vagal breath', 'image': 'boston_breath.webp', 'seconds': 60,
     'steps': ['Lie down and breathe in deeply through your nose for 4 seconds.',
               'Breathe out against a gently closed throat, pushing your belly out, for 6–8 seconds, then let go.',
               'Repeat. Stop if you feel dizzy.']},
]
RESOURCES = [
    ('Free mindfulness audio and video (ACT Mindfully)', 'https://www.actmindfully.com.au/free-stuff/'),
    ('Fermented foods and mental health (Cleveland Clinic)', 'https://newsroom.clevelandclinic.org/2024/03/15/benefits-of-fermented-food-for-your-mental-health'),
    ('Omega-3s for anxiety (Harvard Health)', 'https://www.health.harvard.edu/mind-and-mood/omega-3s-for-anxiety'),
    ('Exercise can help treat anxiety (Harvard Health)', 'https://www.health.harvard.edu/blog/can-exercise-help-treat-anxiety-2019102418096'),
    ('Guided meditations (UCLA Mindful)', 'https://www.uclahealth.org/programs/uclamindful/free-guided-meditations/guided-meditations'),
]
CHAPTERS = [
    ('Introduction', 'Introduction', [('anxiety_normal.jpeg', 'Normal anxiety is a passing fear response; problem anxiety persists and interferes with life.'),
                                      ('anxiety.jpg', 'Common symptoms of an anxiety disorder.')]),
    ('Generalized anxiety, obsessions, and compulsions', 'worry_thoughts', [('4_step.jpeg', 'Relabel, reattribute, refocus, revalue: a method by Dr. Jeffrey Schwartz.')]),
    ('Build your skill set', 'Diagnosis_treatment', []),
]


def gad7_severity(score):
    if score <= 4:
        return 'minimal', 'Minimal anxiety'
    if score <= 9:
        return 'mild', 'Mild anxiety'
    if score <= 14:
        return 'moderate', 'Moderate anxiety'
    return 'severe', 'Severe anxiety'


def suds_tone(value):
    return 'calm' if value <= 30 else 'moderate' if value <= 60 else 'high'


def markdown_html(text):
    """The small Markdown subset the module's chapters use: headings, bold, italics, bullets, rules, paragraphs."""
    html, items = [], []

    def inline(line):
        line = str(escape(line.strip()))
        line = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', line)
        return re.sub(r'(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])', r'<em>\1</em>', line)

    def flush():
        if items:
            html.append('<ul>' + ''.join(f'<li>{item}</li>' for item in items) + '</ul>')
            items.clear()

    for raw in text.replace('\\n', '\n').splitlines():
        line = raw.strip()
        if not line or set(line) <= {'-'}:
            flush()
            continue
        if line.startswith('*') and not line.startswith('**') or line.startswith('* '):
            items.append(inline(line.lstrip('* ')))
            continue
        flush()
        heading = re.match(r'(#{1,4})\s*(.+)', line)
        if heading:
            level = min(len(heading.group(1)) + 2, 5)
            html.append(f'<h{level}>{inline(heading.group(2).strip("* "))}</h{level}>')
        elif line.rstrip(':').lower() == 'summary':
            html.append('<p class="chapter-summary">In short:</p>')
        else:
            html.append(f'<p>{inline(line)}</p>')
    flush()
    return Markup('\n'.join(html).replace('</ul>\n<ul>', ''))


@lru_cache(maxsize=1)
def chapters():
    texts = json.loads((MODULE_DIR / 'chapters.json').read_text())
    result = []
    for title, name, figures in CHAPTERS:
        body = texts.get(name, '')
        body = re.sub(r'\*{3}Take the self assessment.*', '', body)
        body = body.split('**Important Note**')[0]
        result.append({'title': title, 'html': markdown_html(body), 'figures': figures})
    return result


def suds_chart(entries):
    if not entries:
        return None
    before = [(entry.taken, entry.suds, f'Distress {entry.suds}{" → " + str(entry.suds_after) if entry.suds_after is not None else ""}'
               f'{" · " + entry.trigger if entry.trigger else ""} · {stamp(entry.taken)}') for entry in entries]
    series = [('Distress', 'line-suds', before)]
    after = [(entry.taken, entry.suds_after, f'After coping: {entry.suds_after} · {stamp(entry.taken)}')
             for entry in entries if entry.suds_after is not None]
    if after:
        series.append(('After coping', 'scatter line-after', after))
    return chart(series, [(0, 30, 'band-normal', 'Calm to mild 0–30')], y_fixed=(0, 100, 20, str))


def gad7_chart(results):
    if not results:
        return None
    points = [(result.taken, result.score, f'GAD-7 {result.score}: {gad7_severity(result.score)[1].lower()} · {stamp(result.taken)}')
              for result in results]
    return chart([('GAD-7', 'line-gad', points)], [(0, 4.5, 'band-normal', 'Minimal 0–4')], y_fixed=(0, 21, 5, str))


def insight(tone, text):
    return {'tone': tone, 'text': text}


def part_of_day(hour):
    return 'morning' if 5 <= hour < 12 else 'afternoon' if hour < 17 else 'evening' if hour < 22 else 'night'


def suds_insights(entries, last_gad7):
    notes = []
    if not entries:
        return notes
    latest = entries[-1]
    if latest.suds >= 70:
        notes.append(insight('alert', f'Your latest distress was {latest.suds}. Try the 2-step SOS in Tools, and reach out '
                                      'to someone you trust if it stays high.'))
    average = sum(entry.suds for entry in entries) / len(entries)
    notes.append(insight('good' if average <= 30 else 'watch', f'Average distress {average:.0f} across {len(entries)} '
                                                               f'entr{"ies" if len(entries) != 1 else "y"}.'))
    change = slope_per_week(entries, lambda entry: entry.suds)
    if change is not None and abs(change) >= 3:
        notes.append(insight('good' if change < 0 else 'watch',
                             f'Distress is trending {"down" if change < 0 else "up"} about {abs(change):.0f} points a week.'))
    by_part = defaultdict(list)
    for entry in entries:
        by_part[part_of_day(entry.taken.hour)].append(entry.suds)
    busy = {part: values for part, values in by_part.items() if len(values) >= 2}
    if len(busy) >= 2:
        part, values = max(busy.items(), key=lambda item: sum(item[1]) / len(item[1]))
        notes.append(insight('info', f'Distress tends to be highest in the {part} (average {sum(values) / len(values):.0f}).'))
    drops = defaultdict(list)
    for entry in entries:
        if entry.suds_after is not None:
            for key in entry.helper_keys:
                drops[key].append(entry.suds - entry.suds_after)
    ranked = sorted(((sum(values) / len(values), key, len(values)) for key, values in drops.items()), reverse=True)
    if ranked and ranked[0][0] > 0:
        drop, key, count = ranked[0]
        notes.append(insight('good', f'{HELPERS[key][0]} helped most: distress dropped {drop:.0f} points on average '
                                     f'({count} time{"s" if count != 1 else ""}).'))
    triggers = Counter(entry.trigger.strip().casefold() for entry in entries if entry.trigger and entry.trigger.strip())
    repeated = [(text, count) for text, count in triggers.most_common(2) if count >= 2]
    if repeated:
        notes.append(insight('info', 'Repeated triggers: ' + ', '.join(f'{text} ({count})' for text, count in repeated) + '.'))
    if last_gad7 is None or (entries[-1].taken - last_gad7.taken).days >= 14:
        notes.append(insight('tip', 'Take the GAD-7 every two weeks to see how you are doing overall.'))
    return notes


def gad7_insights(results):
    notes = []
    if not results:
        return notes
    latest = results[-1]
    level, label = gad7_severity(latest.score)
    notes.append(insight('good' if level == 'minimal' else 'watch' if level in ('mild', 'moderate') else 'alert',
                         f'Latest GAD-7 score {latest.score} of 21: {label.lower()}.'))
    if latest.score >= 10:
        notes.append(insight('watch', 'A score of 10 or more is worth discussing with a clinician. CBT and other '
                                      'treatments work well for anxiety.'))
    if len(results) >= 2:
        difference = latest.score - results[-2].score
        if difference:
            notes.append(insight('good' if difference < 0 else 'watch',
                                 f'{"Down" if difference < 0 else "Up"} {abs(difference)} point{"s" if abs(difference) != 1 else ""} since your last check.'))
    return notes


def gad7_fallback(score):
    level, label = gad7_severity(score)
    text = (f'Your score of {score} suggests {label.lower()}. The GAD-7 is a screening check, not a diagnosis.\n\n'
            'Try this now:\n1. Acknowledge: “I am feeling anxious right now.”\n'
            '2. Identify: “This worry is an anxious thought, not a fact.”\n'
            '3. Depersonalize: “This is my body’s alarm, a chemical reaction. It will pass.”\n'
            '4. Refocus: breathe in for 4, out for 6, five times, then start one small task.')
    if score >= 10:
        text += '\n\nWith a score of 10 or more, consider talking with a clinician.'
    return text


def reframe_fallback(thought):
    return ('Let’s look at this thought together.\n'
            '1. Which thinking trap might this be? Catastrophizing, fortune telling, and mind reading are common.\n'
            '2. What is the evidence for and against it?\n'
            '3. What would you say to a friend who had this thought?\n'
            '4. Write one balanced thought, then pick one small step you can take in the next hour.')
