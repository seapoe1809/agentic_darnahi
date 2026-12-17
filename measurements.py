"""Measurement tracker: chart geometry and plain-language insights for weight, blood pressure, and glucose.

Ranges follow general adult guidance (ACC/AHA 2017 blood pressure categories, ADA glucose
thresholds, WHO BMI bands). Insights are informational and never a diagnosis.
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timedelta
from math import ceil, floor, log10

KG_PER_LB = 0.45359237
MGDL_PER_MMOL = 18.016

KINDS = {
    'weight': 'Weight',
    'bp': 'Blood pressure',
    'glucose': 'Glucose',
}
GLUCOSE_CONTEXTS = {
    'fasting': 'Fasting',
    'before_meal': 'Before a meal',
    'after_meal': '2 hours after a meal',
    'bedtime': 'Bedtime',
    'random': 'Other time',
}
RANGES = {'7d': ('7 days', 7), '30d': ('30 days', 30), '90d': ('90 days', 90), '1y': ('1 year', 365), 'all': ('All time', None)}
RANGE_CHIPS = {'7d': '7D', '30d': '30D', '90d': '90D', '1y': '1Y', 'all': 'All'}
LIMITS = {
    'weight': (20, 400),        # kg
    'systolic': (60, 260),
    'diastolic': (30, 160),
    'glucose': (20, 600),       # mg/dL
}

WEEKDAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
EXERCISE_MINUTES = (15, 20, 30, 45, 60)
GI_FILE = Path(__file__).resolve().parent / 'darnabot' / 'glycemic_index.json'
WATER_TIP = ('Drink enough water through the day: at least 3–4 glasses, more in hot weather or when you are active. '
             'Reach for water instead of juice or soda.')
ACTIVITY_TIP = ('Aim for at least 150 minutes of moderate aerobic activity a week (or 75 minutes of vigorous activity, '
                'or a mix of both), plus muscle-strengthening exercises on 2 or more days.')
GI_TIP = ('Know the glycemic index of your foods: high-GI foods such as white bread, white rice, and potatoes raise '
          'blood sugar faster. Ask Darnabot below about a food.')

# Chart canvas in SVG user units. Phone-first: the viewBox scales to the card width.
WIDTH, HEIGHT = 360, 220
LEFT, RIGHT, TOP, BOTTOM = 38, 12, 14, 28


@dataclass
class Reading:
    id: int
    taken: datetime
    value: float
    value2: float | None = None
    context: str | None = None


def weight_display(kg, unit):
    return kg / KG_PER_LB if unit == 'lb' else kg


def fmt(number, places=0):
    text = f'{number:,.{places}f}'
    return text.rstrip('0').rstrip('.') if places and '.' in text else text


def stamp(moment):
    hour = moment.strftime('%I').lstrip('0') or '12'
    return f'{moment.strftime("%b")} {moment.day}, {moment.year} · {hour}:{moment.strftime("%M %p")}'


def nice_step(span, count=5):
    raw = span / max(count, 1)
    magnitude = 10 ** floor(log10(raw)) if raw > 0 else 1
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10 * magnitude


def chart(series, bands=(), unit='', y_fixed=None):
    """Build SVG geometry.

    series: [(label, css_class, [(datetime, value, title[, icon]), ...])]; bands: [(low, high, css_class, label)];
    y_fixed: (min, max, step, label_function) for a fixed scale such as hours of the day.
    """
    points = [point for _, _, values in series for point in values]
    if not points:
        return None
    tick_label = lambda value: fmt(value, 1 if step < 1 else 0)
    if y_fixed:
        y_min, y_max, step, tick_label = y_fixed
    else:
        values = [point[1] for point in points] + [edge for low, high, *_ in bands for edge in (low, high)]
        low, high = min(values), max(values)
        pad = max((high - low) * 0.12, 1 if high < 50 else 2)
        step = nice_step(high - low + 2 * pad)
        y_min, y_max = floor((low - pad) / step) * step, ceil((high + pad) / step) * step
        if y_min < 0 <= low:
            y_min = 0
    times = [point[0] for point in points]
    start, end = min(times), max(times)
    if end - start < timedelta(hours=12):
        start, end = start - timedelta(hours=12), end + timedelta(hours=12)
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x(moment):
        return round(LEFT + (moment - start) / (end - start) * plot_w, 1)

    def y(value):
        return round(TOP + (y_max - value) / (y_max - y_min) * plot_h, 1)

    lines = []
    for label, css, values in series:
        values = sorted(values, key=lambda point: point[0])
        coords = [(x(point[0]), y(point[1]), point[2], point[3] if len(point) > 3 else None) for point in values]
        path = 'M' + ' L'.join(f'{px},{py}' for px, py, *_ in coords)
        area = f'{path} L{coords[-1][0]},{TOP + plot_h} L{coords[0][0]},{TOP + plot_h} Z' if len(coords) > 1 else ''
        lines.append({'label': label, 'css': css, 'path': path, 'area': area,
                      'points': [{'x': px, 'y': py, 'title': title, 'icon': icon} for px, py, title, icon in coords]})
    y_ticks = []
    tick = y_min
    while tick <= y_max + step / 2:
        y_ticks.append({'y': y(tick), 'label': tick_label(tick)})
        tick += step
    span_days = (end - start).total_seconds() / 86400
    x_ticks = []
    for index in range(4):
        moment = start + (end - start) * (index / 3)
        label = moment.strftime('%b %-d') if span_days > 2 else moment.strftime('%-I %p')
        if span_days > 400:
            label = moment.strftime('%b %Y')
        x_ticks.append({'x': x(moment), 'label': label, 'anchor': ('start', 'middle', 'middle', 'end')[index]})
    shaded = [{'y': y(min(high_edge, y_max)), 'height': round(y(max(low_edge, y_min)) - y(min(high_edge, y_max)), 1),
               'css': css, 'label': label} for low_edge, high_edge, css, label in bands
              if high_edge > y_min and low_edge < y_max]
    return {'width': WIDTH, 'height': HEIGHT, 'left': LEFT, 'right': WIDTH - RIGHT, 'top': TOP,
            'bottom': TOP + plot_h, 'lines': lines, 'bands': shaded, 'y_ticks': y_ticks, 'x_ticks': x_ticks,
            'unit': unit}


def bp_category(systolic, diastolic):
    if systolic > 180 or diastolic > 120:
        return 'crisis', 'Hypertensive crisis'
    if systolic >= 140 or diastolic >= 90:
        return 'stage2', 'Stage 2 hypertension'
    if systolic >= 130 or diastolic >= 80:
        return 'stage1', 'Stage 1 hypertension'
    if systolic >= 120:
        return 'elevated', 'Elevated'
    return 'normal', 'Normal'


def slope_per_week(readings, pick=lambda reading: reading.value):
    """Least-squares change per week; None unless readings span at least 5 days."""
    if len(readings) < 3 or (readings[-1].taken - readings[0].taken) < timedelta(days=5):
        return None
    origin = readings[0].taken
    xs = [(reading.taken - origin).total_seconds() / 604800 for reading in readings]
    ys = [pick(reading) for reading in readings]
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    spread = sum((value - mean_x) ** 2 for value in xs)
    return sum((a - mean_x) * (b - mean_y) for a, b in zip(xs, ys)) / spread if spread else None


def insight(tone, text):
    return {'tone': tone, 'text': text}


def bp_view(readings):
    series = [('Systolic', 'line-systolic', [(r.taken, r.value, f'{fmt(r.value)}/{fmt(r.value2)} mmHg · {stamp(r.taken)}')
                                              for r in readings]),
              ('Diastolic', 'line-diastolic', [(r.taken, r.value2, f'{fmt(r.value)}/{fmt(r.value2)} mmHg · {stamp(r.taken)}')
                                                for r in readings])]
    # Normal is below 120 and below 80; the bands start at 90/60 so the two stay apart on the chart.
    bands = [(90, 120, 'band-normal', 'Normal systolic below 120'), (60, 80, 'band-normal', 'Normal diastolic below 80')]
    notes = []
    if readings:
        latest = readings[-1]
        tone, label = bp_category(latest.value, latest.value2)
        if tone == 'crisis':
            notes.append(insight('alert', f'Latest reading {fmt(latest.value)}/{fmt(latest.value2)} is in the hypertensive crisis range. '
                                          'Recheck after resting 5 minutes; if it stays this high or you have chest pain, '
                                          'shortness of breath, or vision changes, get urgent care.'))
        else:
            notes.append(insight('good' if tone == 'normal' else 'watch',
                                 f'Latest reading {fmt(latest.value)}/{fmt(latest.value2)} mmHg is in the {label[0].lower() + label[1:]} range.'))
            if latest.value < 90 or latest.value2 < 60:
                notes.append(insight('watch', 'This reading is on the low side (under 90/60). If you feel dizzy or faint, '
                                              'tell your care team.'))
        recent = readings[-7:]
        if len(recent) >= 3:
            systolic = sum(r.value for r in recent) / len(recent)
            diastolic = sum(r.value2 for r in recent) / len(recent)
            tone, label = bp_category(systolic, diastolic)
            notes.append(insight('good' if tone == 'normal' else 'watch',
                                 f'Average of your last {len(recent)} readings: {fmt(systolic)}/{fmt(diastolic)} mmHg ({label[0].lower() + label[1:]} range).'))
        normal = sum(bp_category(r.value, r.value2)[0] == 'normal' for r in readings)
        if len(readings) >= 3:
            notes.append(insight('good' if normal / len(readings) >= .7 else 'watch',
                                 f'{normal} of {len(readings)} readings ({round(100 * normal / len(readings))}%) are in the normal band.'))
        change = slope_per_week(readings)
        if change is not None and abs(change) >= 1:
            direction = 'down' if change < 0 else 'up'
            notes.append(insight('good' if change < 0 and readings[-1].value >= 120 else 'watch' if change > 0 else 'info',
                                 f'Systolic is trending {direction} about {fmt(abs(change), 1)} mmHg a week over this period.'))
    return series, bands, notes


BEFORE_MEAL = ('fasting', 'before_meal')


def glucose_target(context, diabetic):
    """Usual range (low, high) inclusive, in mg/dL, for a reading taken at this time."""
    if diabetic:
        return (90, 179) if context == 'after_meal' else (90, 130)
    return (70, 99) if context in BEFORE_MEAL else (70, 139)


def glucose_view(readings, diabetic=False):
    def title(r):
        return f'{fmt(r.value)} mg/dL · {GLUCOSE_CONTEXTS.get(r.context, "Other time").lower()} · {stamp(r.taken)}'
    series = [('Glucose', 'line-glucose', [(r.taken, r.value, title(r)) for r in readings])]
    if diabetic:
        bands = [(90, 180, 'band-normal-soft', 'After meals below 180'), (90, 130, 'band-normal', 'Target 90–130')]
    else:
        bands = [(70, 140, 'band-normal-soft', 'Normal after meals 70–139'), (70, 100, 'band-normal', 'Normal fasting 70–99')]
    notes = []
    if readings:
        latest = readings[-1]
        low, high = glucose_target(latest.context, diabetic)
        when = GLUCOSE_CONTEXTS.get(latest.context, 'Other time').lower()
        if latest.value < 54:
            notes.append(insight('alert', f'Latest reading {fmt(latest.value)} mg/dL is very low. Treat a low right away '
                                          'and contact your care team.'))
        elif latest.value < 70:
            notes.append(insight('alert', f'Latest reading {fmt(latest.value)} mg/dL is low (under 70).'))
        else:
            place = 'in' if low <= latest.value <= high else 'below' if latest.value < low else 'above'
            notes.append(insight('good' if place == 'in' else 'watch',
                                 f'Latest reading {fmt(latest.value)} mg/dL ({when}) is {place} the '
                                 f'{"target" if diabetic else "usual"} range '
                                 f'({"below " + str(high + 1) if diabetic and latest.context == "after_meal" else f"{low}–{high}"}).'))
        fasting = [r for r in readings if r.context in BEFORE_MEAL]
        if fasting:
            average = sum(r.value for r in fasting) / len(fasting)
            low, high = glucose_target('fasting', diabetic)
            if not diabetic:
                count = sum(r.value >= 126 for r in fasting)
                if count >= 2:
                    notes.append(insight('watch', f'{count} fasting readings are 126 mg/dL or higher. Two or more in this '
                                                  'range are worth discussing with your clinician.'))
            notes.append(insight('good' if low <= average <= high else 'watch',
                                 f'Fasting and before-meal average {fmt(average)} mg/dL across {len(fasting)} '
                                 f'reading{"s" if len(fasting) != 1 else ""} ({"target" if diabetic else "usual range"} {low}–{high}).'))
        after = [r for r in readings if r.context == 'after_meal']
        spikes = sum(r.value >= 180 for r in after)
        if spikes:
            notes.append(insight('watch', f'{spikes} after-meal reading{"s are" if spikes != 1 else " is"} 180 mg/dL or higher.'))
        lows = sum(r.value < 70 for r in readings)
        if lows and not latest.value < 70:
            notes.append(insight('watch', f'{lows} reading{"s were" if lows != 1 else " was"} under 70 mg/dL in this period.'))
        in_range = sum(glucose_target(r.context, diabetic)[0] <= r.value <= glucose_target(r.context, diabetic)[1]
                       for r in readings)
        if len(readings) >= 3:
            notes.append(insight('good' if in_range / len(readings) >= .7 else 'watch',
                                 f'{in_range} of {len(readings)} readings ({round(100 * in_range / len(readings))}%) are in '
                                 f'the {"target" if diabetic else "usual"} range.'))
    if diabetic:
        notes.append(insight('tip', GI_TIP))
    return series, bands, notes


def weight_view(readings, unit, height_cm):
    def title(r):
        return f'{fmt(weight_display(r.value, unit), 1)} {unit} · {stamp(r.taken)}'
    series = [('Weight', 'line-weight', [(r.taken, weight_display(r.value, unit), title(r)) for r in readings])]
    bands, notes = [], []
    if height_cm:
        metres = height_cm / 100
        low, high = 18.5 * metres ** 2, 25 * metres ** 2
        bands.append((weight_display(low, unit), weight_display(high, unit), 'band-normal',
                      f'Healthy BMI 18.5–24.9 ({fmt(weight_display(low, unit))}–{fmt(weight_display(high, unit))} {unit})'))
    if readings:
        latest = readings[-1]
        text = f'Latest weight {fmt(weight_display(latest.value, unit), 1)} {unit}.'
        tone = 'info'
        if height_cm:
            bmi = latest.value / (height_cm / 100) ** 2
            label = ('underweight' if bmi < 18.5 else 'in the healthy range' if bmi < 25
                     else 'in the overweight range' if bmi < 30 else 'in the obesity range')
            tone = 'good' if 18.5 <= bmi < 25 else 'watch'
            text += f' BMI {fmt(bmi, 1)} is {label}.'
        notes.append(insight(tone, text))
        if len(readings) >= 2:
            change = weight_display(latest.value, unit) - weight_display(readings[0].value, unit)
            days = max((latest.taken - readings[0].taken).days, 1)
            if abs(change) >= .05:
                notes.append(insight('info', f'{"Down" if change < 0 else "Up"} {fmt(abs(change), 1)} {unit} over {days} day{"s" if days != 1 else ""}.'))
        week = [r for r in readings if latest.taken - r.taken <= timedelta(days=7)]
        if len(week) >= 2 and week[-1].value - week[0].value >= 2:
            notes.append(insight('watch', 'Weight rose 2 kg (4.4 lb) or more within a week. If you also have swelling or '
                                          'shortness of breath, contact your care team.'))
        if not height_cm:
            notes.append(insight('info', 'Add your height to see BMI and a healthy-weight band.'))
    notes += [insight('tip', WATER_TIP), insight('tip', ACTIVITY_TIP)]
    return series, bands, notes


def view(kind, readings, weight_unit='kg', height_cm=None, diabetic=False):
    if kind == 'bp':
        series, bands, notes = bp_view(readings)
        unit = 'mmHg'
    elif kind == 'glucose':
        series, bands, notes = glucose_view(readings, diabetic)
        unit = 'mg/dL'
    else:
        series, bands, notes = weight_view(readings, weight_unit, height_cm)
        unit = weight_unit
    return chart(series, bands, unit), bands, notes


def glycemic_foods():
    return json.loads(GI_FILE.read_text())['foods']


def match_foods(question, limit=6):
    """Foods from the GI list named in the question, longest names first so 'brown rice' beats 'rice'."""
    text = question.casefold()
    found, taken = [], []
    names = sorted(((name.casefold(), food) for food in glycemic_foods() for name in [food['food'], *food['aliases']]),
                   key=lambda pair: -len(pair[0]))
    for name, food in names:
        match = re.search(rf'\b{re.escape(name)}\b', text)
        if match and food not in found and not any(a <= match.start() < b for a, b in taken):
            found.append(food)
            taken.append(match.span())
    entries = [{'food': food['food'], 'gi': food['gi'], 'swap': food['swap']} for food in found[:limit]]
    return entries or [{'food': food['food'], 'gi': food['gi'], 'swap': food['swap']}
                       for food in glycemic_foods() if food['gi'] >= 70][:8]


def gi_level(gi):
    return 'high' if gi >= 70 else 'medium' if gi >= 56 else 'low'


def glycemic_fallback(entries):
    return '\n'.join(f'{e["food"]}: GI about {e["gi"]} ({gi_level(e["gi"])}). {e["swap"]}.' for e in entries)


def exercise_skeleton(days, minutes):
    """Minutes and focus per chosen day: strength on two spread-out days, aerobic toward 150 minutes a week."""
    strength = {days[0], days[len(days) // 2]} if len(days) >= 2 else set()
    plan = []
    for day in days:
        if day in strength:
            lift = 20 if minutes >= 30 else minutes
            plan.append({'day': day, 'aerobic_minutes': minutes - lift, 'strength_minutes': lift})
        else:
            plan.append({'day': day, 'aerobic_minutes': minutes, 'strength_minutes': 0})
    return plan, sum(item['aerobic_minutes'] for item in plan)


def shortfall_tip(days, minutes, aerobic):
    """How to reach 150 aerobic minutes a week, or '' when the plan already does."""
    if aerobic >= 150:
        return ''
    extra = -(-(150 - aerobic) // len(days))
    if minutes + extra <= 60:
        tip = f'This gives {aerobic} aerobic minutes a week. Add about {extra} minutes on each day, or add another day, to reach 150.'
    else:
        tip = f'This gives {aerobic} aerobic minutes a week. Add more days to reach 150.'
    if aerobic >= 75:
        tip += ' Or make the aerobic sessions vigorous: 75 vigorous minutes count the same as 150 moderate.'
    return tip


def exercise_fallback(days, minutes):
    """A plan without the model, from the same skeleton the model is given."""
    plan, aerobic = exercise_skeleton(days, minutes)
    lines = []
    for item in plan:
        parts = []
        if item['aerobic_minutes']:
            parts.append(f'brisk walk or cycling {item["aerobic_minutes"]} min, moderate (you can talk but not sing)')
        if item['strength_minutes']:
            parts.append(f'muscle strengthening {item["strength_minutes"]} min (squats, wall push-ups, bands)')
        lines.append(f'{item["day"]}: ' + '; '.join(parts))
    lines.append(shortfall_tip(days, minutes, aerobic) or f'This gives {aerobic} aerobic minutes a week, meeting the 150-minute goal.')
    if len(days) < 2:
        lines.append('Add a second day so you can fit muscle strengthening twice a week.')
    lines.append('Start slowly, and check with a clinician about heart, joint, or other health concerns.')
    return '\n'.join(lines)
