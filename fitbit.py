"""Fitbit module: import a Fitbit Google Takeout export and show it with Darnahi's own charts.

Inspired by arpanghosh8453/fitbit-grafana, which pulls the Fitbit Web API into InfluxDB and Grafana. That API
is being retired, needs a developer app and tokens, and runs three containers. This module instead reads the
Takeout zip offline, in one streaming pass, and keeps daily values, hourly steps, 5-minute heart rate, sleep
stages, and exercises in the account. A new implementation: no code from that project. Informational only.

Takeout layouts differ between years, so files are recognized by name anywhere in the zip. Minute-level
heart rate, steps, calories, and distance are stored in UTC by Fitbit and are shifted to the profile's time zone.
"""
import csv
import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from math import ceil

from applehealth import ExportError, hours_text, insight, average, window
from measurements import BOTTOM, HEIGHT, LEFT, RIGHT, TOP, WIDTH, fmt

TABS = {'overview': 'Overview', 'activity': 'Activity', 'heart': 'Heart', 'sleep': 'Sleep', 'trends': 'Trends'}
PAGES = (*TABS, 'import')
MAX_UPLOAD = 8 * 1024 ** 3
MAX_MEMBER = 256 * 1024 ** 2
HEATMAP_DAYS = {'14d': 14, '28d': 28, '56d': 56}
TIMELINE_NIGHTS = {'14d': 14, '30d': 30, '60d': 60}
STEP_GOAL = 10000
SLOT_MINUTES = 5
SLOTS = 24 * 60 // SLOT_MINUTES

# name: (label, aggregate, group, unit)
CATALOG = {
    'StepCount': ('Steps', 'sum', 'activity', 'steps'),
    'Distance': ('Distance', 'sum', 'activity', 'km'),
    'CaloriesBurned': ('Calories burned', 'sum', 'activity', 'kcal'),
    'VeryActiveMinutes': ('Very active minutes', 'sum', 'activity', 'min'),
    'FairlyActiveMinutes': ('Fairly active minutes', 'sum', 'activity', 'min'),
    'LightlyActiveMinutes': ('Lightly active minutes', 'sum', 'activity', 'min'),
    'SedentaryMinutes': ('Sedentary minutes', 'sum', 'activity', 'min'),
    'ActiveZoneMinutes': ('Active Zone Minutes', 'sum', 'activity', 'min'),
    'HeartRate': ('Heart rate', 'mean', 'heart', 'bpm'),
    'RestingHeartRate': ('Resting heart rate', 'mean', 'heart', 'bpm'),
    'HeartRateVariabilityRMSSD': ('Heart rate variability (RMSSD)', 'mean', 'heart', 'ms'),
    'VO2Max': ('Cardio fitness (VO₂ max)', 'mean', 'heart', 'mL/kg/min'),
    'OxygenSaturation': ('Blood oxygen (SpO₂)', 'mean', 'vitals', '%'),
    'RespiratoryRate': ('Breathing rate', 'mean', 'vitals', 'breaths/min'),
    'SkinTemperature': ('Skin temperature change', 'mean', 'vitals', '°C'),
    'BodyMass': ('Weight', 'mean', 'body', 'kg'),
    'BodyMassIndex': ('Body mass index', 'mean', 'body', 'BMI'),
    'BodyFatPercentage': ('Body fat', 'mean', 'body', '%'),
    'SleepScore': ('Sleep score', 'mean', 'other', 'points'),
    'StressScore': ('Stress management score', 'mean', 'other', 'points'),
}
KEY_METRICS = ('StepCount', 'RestingHeartRate', 'HeartRateVariabilityRMSSD', 'SleepScore', 'ActiveZoneMinutes',
               'OxygenSaturation', 'RespiratoryRate', 'BodyMass')
DAILY_JSON = {  # file prefix: metric, how to read the value
    'resting_heart_rate': 'RestingHeartRate',
    'very_active_minutes': 'VeryActiveMinutes',
    'moderately_active_minutes': 'FairlyActiveMinutes',
    'lightly_active_minutes': 'LightlyActiveMinutes',
    'sedentary_minutes': 'SedentaryMinutes',
    'demographic_vo2_max': 'VO2Max',
}
MINUTE_JSON = {'steps': 'StepCount', 'calories': 'CaloriesBurned', 'distance': 'Distance'}
STAGES = ('deep', 'light', 'rem', 'wake')
STAGE_LABELS = {'deep': 'Deep', 'light': 'Light', 'rem': 'REM', 'wake': 'Awake'}
CLASSIC = {'asleep': 'light', 'restless': 'wake', 'awake': 'wake'}
INTENSITY = (('VeryActiveMinutes', 'Very active', 'int-high'), ('FairlyActiveMinutes', 'Fairly active', 'int-mid'),
             ('LightlyActiveMinutes', 'Lightly active', 'int-low'))
FILE_NAME = re.compile(r'^([a-z_0-9]+?)-\d{4}-\d{2}-\d{2}\.json$')
MINUTE_SAMPLE = re.compile(rb'"dateTime"\s*:\s*"([^"]+)"\s*,\s*"value"\s*:\s*"?(-?[0-9.]+)"?')
HR_SAMPLE = re.compile(rb'"dateTime"\s*:\s*"([^"]+)"\s*,\s*"value"\s*:\s*\{\s*"bpm"\s*:\s*(\d+)')


def parse_when(text):
    """Fitbit uses '01/31/23 07:05:00' in JSON and ISO forms in CSV and sleep logs."""
    text = (text or '').strip()
    if len(text) >= 8 and text[2] == '/' and text[5] == '/':
        year = int(text[6:8]) + 2000
        clock = text[9:17] if len(text) >= 17 else '00:00:00'
        return datetime(year, int(text[0:2]), int(text[3:5]), int(clock[0:2]), int(clock[3:5]), int(clock[6:8]))
    if len(text) >= 10 and text[4] == '-':
        text = text.replace('Z', '+00:00').replace(' ', 'T', 1)
        moment = datetime.fromisoformat(text[:26] if '+' not in text[19:] else text)
        return moment.astimezone(timezone.utc).replace(tzinfo=None) if moment.tzinfo else moment
    raise ValueError(text)


class _Local:
    """UTC -> profile local time, with the offset cached per hour (millions of samples)."""

    def __init__(self, zone):
        self.zone, self.cache = zone, {}

    def __call__(self, moment):
        if self.zone is None:
            return moment
        key = (moment.toordinal(), moment.hour)
        offset = self.cache.get(key)
        if offset is None:
            offset = self.cache[key] = self.zone.utcoffset(moment.replace(tzinfo=timezone.utc).astimezone(self.zone).replace(tzinfo=None))
        return moment + offset


def load_zone(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name) if name else None
    except Exception:
        return None


class _Reader:
    def __init__(self, progress):
        self.progress = progress
        self.sums = defaultdict(float)
        self.means = {}
        self.hr = {}                                     # day -> (sums[288], counts[288], low, high)
        self.hourly = defaultdict(lambda: [0] * 24)      # day -> steps per hour
        self.sleep = {}
        self.exercises = {}
        self.weights = []
        self.files = 0
        self.samples = 0
        self.first = self.last = None
        self.local = _Local(None)
        self.profile = {}

    def seen(self, day):
        if self.first is None or day < self.first:
            self.first = day
        if self.last is None or day > self.last:
            self.last = day

    def add(self, name, day, value):
        self.seen(day)
        if CATALOG[name][1] == 'sum':
            self.sums[name, day] += value
            return
        slot = self.means.get((name, day))
        if slot is None:
            self.means[name, day] = [value, 1, value, value]
        else:
            slot[0] += value
            slot[1] += 1
            slot[2] = min(slot[2], value)
            slot[3] = max(slot[3], value)

    def tick(self, count=1):
        before = self.samples
        self.samples += count
        if self.samples // 200000 != before // 200000:
            self.progress(self.samples)

    # --- JSON files ---
    def heart_rate(self, data):
        matches = (match.groups() for match in HR_SAMPLE.finditer(data))
        if not HR_SAMPLE.search(data):
            try:
                matches = [(row['dateTime'].encode(), str(row['value']['bpm']).encode()) for row in json.loads(data)]
            except (ValueError, KeyError, TypeError):
                return
        count = 0
        for stamp, bpm in matches:
            count += 1
            try:
                moment = self.local(parse_when(stamp.decode()))
                value = int(bpm)
            except ValueError:
                continue
            if not 25 <= value <= 250:
                continue
            day = moment.date()
            entry = self.hr.get(day)
            if entry is None:
                entry = self.hr[day] = [[0] * SLOTS, [0] * SLOTS, value, value]
                self.seen(day)
            slot = (moment.hour * 60 + moment.minute) // SLOT_MINUTES
            entry[0][slot] += value
            entry[1][slot] += 1
            if value < entry[2]:
                entry[2] = value
            if value > entry[3]:
                entry[3] = value
        self.tick(count)

    def minute_series(self, name, data):
        """Scan minute rows without building JSON objects: a month of minutes is ~43,000 rows per file."""
        count = 0
        for match in MINUTE_SAMPLE.finditer(data):
            count += 1
            try:
                value = float(match.group(2))
                moment = self.local(parse_when(match.group(1).decode()))
            except ValueError:
                continue
            if not value:
                continue
            if name == 'Distance':
                value /= 100000                          # centimeters -> km
            self.add(name, moment.date(), value)
            if name == 'StepCount':
                self.hourly[moment.date()][moment.hour] += int(value)
        self.tick(count)

    def daily_series(self, name, rows):
        for row in rows:
            try:
                day = parse_when(row['dateTime']).date()
                value = row['value']
                if isinstance(value, dict):
                    value = value.get('value', value.get('demographicVO2Max'))
                value = float(value)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if value or name == 'SedentaryMinutes':
                self.add(name, day, value)

    def sleep_logs(self, rows):
        for row in rows:
            try:
                start = parse_when(row['startTime'])
                end = parse_when(row['endTime'])
                night = date.fromisoformat(row.get('dateOfSleep') or end.date().isoformat())
            except (ValueError, KeyError, TypeError):
                continue
            levels = row.get('levels') or {}
            summary = levels.get('summary') or {}
            stages = {stage: 0.0 for stage in STAGES}
            for key, value in summary.items():
                stage = key if key in STAGES else CLASSIC.get(key)
                if stage and isinstance(value, dict):
                    stages[stage] += float(value.get('minutes') or 0)
            segments = []
            for item in levels.get('data') or []:
                try:
                    level = item['level'] if item['level'] in STAGES else CLASSIC.get(item['level'], 'light')
                    offset = (parse_when(item['dateTime']) - start).total_seconds() / 60
                    segments.append([round(offset, 1), round(float(item['seconds']) / 60, 1), level])
                except (KeyError, ValueError, TypeError):
                    continue
            self.sleep[row.get('logId') or (start, end)] = {
                'night': night, 'start': start, 'end': end, 'main': bool(row.get('mainSleep', True)),
                'asleep': float(row.get('minutesAsleep') or 0), 'awake': float(row.get('minutesAwake') or 0),
                'in_bed': float(row.get('timeInBed') or 0), 'efficiency': row.get('efficiency'),
                'stages': stages, 'segments': segments}
            self.seen(night)

    def exercise_logs(self, rows):
        for row in rows:
            try:
                start = parse_when(row['startTime'])
            except (ValueError, KeyError, TypeError):
                continue
            distance = row.get('distance')
            unit = str(row.get('distanceUnit') or '').lower()
            km = float(distance) * (1.609344 if unit.startswith('mile') else 1) if distance else None
            self.exercises[row.get('logId') or start] = {
                'activity': str(row.get('activityName') or 'Exercise')[:80], 'start': start,
                'minutes': float(row.get('activeDuration') or row.get('duration') or 0) / 60000,
                'distance_km': km or None, 'energy_kcal': float(row['calories']) if row.get('calories') else None,
                'heart_rate': float(row['averageHeartRate']) if row.get('averageHeartRate') else None,
                'steps': int(row['steps']) if row.get('steps') else None}

    def weight_logs(self, rows):
        for row in rows:
            try:
                day = parse_when(row.get('date') or row['dateTime']).date()
                self.weights.append((day, float(row['weight']), float(row.get('bmi') or 0) or None,
                                     float(row.get('fat') or 0) or None))
            except (ValueError, KeyError, TypeError):
                continue

    # --- CSV files ---
    def csv_file(self, name, rows):
        lower = name.lower()
        for row in rows:
            row = {(key or '').strip().lower(): (value or '').strip() for key, value in row.items()}
            stamp = row.get('timestamp') or row.get('date') or row.get('date_time') or row.get('sleep_end') or ''
            try:
                day = parse_when(stamp).date()
            except (ValueError, IndexError):
                continue

            def number(*keys):
                for key in keys:
                    try:
                        return float(row[key])
                    except (KeyError, ValueError):
                        continue
                return None

            if 'heart rate variability' in lower and (value := number('rmssd')):
                self.add('HeartRateVariabilityRMSSD', day, value)
            elif 'spo2' in lower and 'minute' not in lower and (value := number('average_value', 'value')):
                self.add('OxygenSaturation', day, value)
            elif 'respiratory rate' in lower and (value := number('daily_respiratory_rate', 'full_sleep_breathing_rate',
                                                                    'breathing_rate')):
                self.add('RespiratoryRate', day, value)
            elif 'sleep_score' in lower.replace(' ', '_') and (value := number('overall_score')):
                self.add('SleepScore', day, value)
            elif 'stress score' in lower and (value := number('stress_score')):
                self.add('StressScore', day, value)
            elif 'active zone minutes' in lower and (value := number('total_minutes')) is not None:
                self.add('ActiveZoneMinutes', day, value)
            elif 'computed temperature' in lower and (value := number('nightly_temperature')) is not None \
                    and (base := number('baseline_relative_nightly_standard_deviation', 'baseline_relative_sample_sum')) is not None:
                self.add('SkinTemperature', day, round(base, 2))
        self.tick()


def _profile(archive):
    for info in archive.infolist():
        if info.filename.lower().endswith('profile.csv'):
            with archive.open(info) as raw:
                rows = list(csv.DictReader(io.TextIOWrapper(raw, encoding='utf-8-sig', errors='replace')))
            if rows:
                return {(key or '').strip().lower(): (value or '').strip() for key, value in rows[0].items()}
    return {}


def parse_export(path, progress=lambda count: None, server_zone=None):
    if not zipfile.is_zipfile(path):
        raise ExportError('Upload the zip file from Google Takeout (Fitbit).')
    reader = _Reader(progress)
    with zipfile.ZipFile(path) as archive:
        reader.profile = _profile(archive)
        zone_name = reader.profile.get('timezone') or server_zone
        reader.local = _Local(load_zone(zone_name))
        for info in archive.infolist():
            base = info.filename.rsplit('/', 1)[-1]
            lower = base.lower()
            if info.is_dir() or info.file_size > MAX_MEMBER or '__macosx' in info.filename.lower():
                continue
            if lower.endswith('.json'):
                match = FILE_NAME.match(lower)
                prefix = match.group(1) if match else ''
                if prefix not in ('heart_rate', 'sleep', 'exercise', 'weight', *DAILY_JSON, *MINUTE_JSON):
                    continue
                with archive.open(info) as stream:
                    data = stream.read()
                reader.files += 1
                if prefix == 'heart_rate':
                    reader.heart_rate(data)
                    continue
                if prefix in MINUTE_JSON:
                    reader.minute_series(MINUTE_JSON[prefix], data)
                    continue
                try:
                    rows = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(rows, list):
                    continue
                if prefix in DAILY_JSON:
                    reader.daily_series(DAILY_JSON[prefix], rows)
                elif prefix == 'sleep':
                    reader.sleep_logs(rows)
                elif prefix == 'exercise':
                    reader.exercise_logs(rows)
                elif prefix == 'weight':
                    reader.weight_logs(rows)
            elif lower.endswith('.csv') and any(key in lower for key in (
                    'heart rate variability summary', 'spo2', 'respiratory rate', 'sleep_score', 'stress score',
                    'active zone minutes', 'computed temperature')):
                with archive.open(info) as raw:
                    rows = csv.DictReader(io.TextIOWrapper(raw, encoding='utf-8-sig', errors='replace'))
                    reader.csv_file(base, rows)
                reader.files += 1
    if not reader.files:
        raise ExportError('No Fitbit data was found. Choose Fitbit in Google Takeout and upload the zip it makes.')
    return _finish(reader, zone_name if reader.local.zone else None)


def weight_unit(reader):
    """Fitbit writes weight in the account's unit; BMI and height tell which, else the profile setting."""
    height = None
    try:
        height = float(reader.profile.get('height') or 0) / 100 or None
    except ValueError:
        pass
    for _, weight, bmi, _ in reader.weights:
        if bmi and height:
            kg = bmi * height * height
            return 'lb' if abs(weight / 2.20462 - kg) < abs(weight - kg) else 'kg'
    setting = (reader.profile.get('weight_unit') or '').upper()
    return 'lb' if setting in ('POUND', 'US', 'EN_US', 'STONE') else 'kg'


def _finish(reader, zone_name):
    unit_weight = weight_unit(reader) if reader.weights else 'kg'
    for day, weight, bmi, fat in reader.weights:
        reader.add('BodyMass', day, weight)
        if bmi:
            reader.add('BodyMassIndex', day, bmi)
        if fat:
            reader.add('BodyFatPercentage', day, fat)
    distance_mi = (reader.profile.get('distance_unit') or '').upper() in ('US', 'MILE', 'EN_US') or unit_weight == 'lb'
    for day, (sums, counts, low, high) in reader.hr.items():
        total, count = sum(sums), sum(counts)
        if count:
            reader.means['HeartRate', day] = [total, count, low, high]
    days = defaultdict(dict)
    for (name, day), total in reader.sums.items():
        if name == 'Distance' and distance_mi:
            total /= 1.609344
        days[name][day] = (total, None, None, 1)
    for (name, day), (total, count, low, high) in reader.means.items():
        days[name][day] = (total / count, low, high, count)
    rows, metrics = [], []
    for name, by_day in days.items():
        label, agg, group, unit = CATALOG[name]
        unit = 'mi' if name == 'Distance' and distance_mi else unit_weight if name == 'BodyMass' else unit
        rows += [{'metric': name, 'day': day, 'value': value, 'low': low, 'high': high, 'samples': samples}
                 for day, (value, low, high, samples) in by_day.items()]
        metrics.append({'metric': name, 'label': label, 'unit': unit, 'agg': agg, 'group': group, 'days': len(by_day),
                        'first': min(by_day), 'last': max(by_day)})
    intraday = []
    for day in sorted(set(reader.hr) | set(reader.hourly)):
        heart = None
        if day in reader.hr:
            sums, counts = reader.hr[day][0], reader.hr[day][1]
            heart = json.dumps([round(total / count) if count else None for total, count in zip(sums, counts)],
                               separators=(',', ':'))
        steps = json.dumps(reader.hourly[day], separators=(',', ':')) if day in reader.hourly else None
        intraday.append({'day': day, 'heart': heart, 'steps': steps})
    nights = {}
    for log in reader.sleep.values():
        key = log['night']
        current = nights.get(key)
        if current is None or (log['main'], log['asleep']) > (current['main'], current['asleep']):
            nights[key] = {**log, 'naps': current['naps'] + (0 if current['main'] else 1) if current else 0}
        else:
            current['naps'] += 1
    sleep = [{'night': log['night'], 'start': log['start'], 'end': log['end'], 'asleep': log['asleep'],
              'awake': log['awake'], 'in_bed': log['in_bed'],
              'efficiency': float(log['efficiency']) if log['efficiency'] is not None else None,
              **{stage: log['stages'][stage] for stage in STAGES}, 'naps': log.get('naps', 0),
              'segments': json.dumps(log['segments'], separators=(',', ':')) if log['segments'] else None}
             for log in nights.values()]
    exercises = list(reader.exercises.values())
    summary = {'files': reader.files, 'samples': reader.samples, 'metrics': len(metrics), 'days': len(intraday),
               'nights': len(sleep), 'exercises': len(exercises), 'zone': zone_name,
               'first': reader.first.isoformat() if reader.first else None,
               'last': reader.last.isoformat() if reader.last else None}
    return {'metrics': metrics, 'days': rows, 'intraday': intraday, 'sleep': sleep, 'exercises': exercises,
            'summary': summary}


# ---------- Views ----------

def heat_level(value, top):
    """Five sequential steps of one hue; 0 stays empty so idle hours read as blank."""
    if not value:
        return 0
    return min(5, 1 + int(4 * value / top)) if top else 1


def steps_heatmap(rows, days):
    """Hour-of-day by day grid. rows: [(day, [24 hourly steps])] oldest first."""
    rows = rows[-days:]
    if not rows:
        return None
    values = sorted(value for _, hours in rows for value in hours if value)
    top = values[int(len(values) * .95)] if values else 0
    cell_w, cell_h, left, top_pad = 13.5, max(6, min(12, 300 / len(rows))), 46, 16
    cells, labels = [], []
    for row_index, (day, hours) in enumerate(rows):
        y = round(top_pad + row_index * cell_h, 1)
        if label_row(row_index, len(rows)):
            labels.append({'y': round(y + cell_h / 2 + 3, 1), 'label': day.strftime('%b %-d')})
        for hour, value in enumerate(hours):
            cells.append({'x': round(left + hour * cell_w, 1), 'y': y, 'level': heat_level(value, top),
                          'title': f'{day.strftime("%a %b %-d")}, {clock_hour(hour)}: {fmt(value)} steps'})
    hours = [{'x': round(left + hour * cell_w + cell_w / 2, 1), 'label': clock_hour(hour, short=True)} for hour in (0, 6, 12, 18)]
    totals = [0] * 24
    for _, hour_values in rows:
        for hour, value in enumerate(hour_values):
            totals[hour] += value
    busiest = max(range(24), key=lambda hour: totals[hour])
    return {'width': left + 24 * cell_w + 4, 'height': round(top_pad + len(rows) * cell_h + 4, 1), 'cell_w': cell_w - 2,
            'cell_h': round(cell_h - 2, 1), 'cells': cells, 'days': labels, 'hours': hours, 'top': top,
            'busiest': clock_hour(busiest), 'average': {hour: totals[hour] / len(rows) for hour in range(24)}}


def label_row(index, count):
    """About seven date labels down a grid: always the last row, and never one crowding it."""
    every = max(1, count // 7)
    if index == count - 1:
        return True
    return index % every == 0 and count - 1 - index >= max(2, every // 2)


def clock_hour(hour, short=False):
    suffix = 'a' if hour < 12 else 'p'
    value = hour % 12 or 12
    return f'{value}{suffix}' if short else f'{value} {"AM" if hour < 12 else "PM"}'


def daily_bars(rows, goal=None, css='bar-fill'):
    """Bars per day for a daily total, with an optional goal line."""
    if not rows:
        return None
    top = max(max(row.value for row in rows), goal or 0) * 1.08
    step = nice(top)
    top = ceil(top / step) * step
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    slot = plot_w / len(rows)
    width = max(1.5, round(slot - 2, 1))

    def y(value):
        return round(TOP + plot_h - value / top * plot_h, 1)

    bars = [{'x': round(LEFT + index * slot + (slot - width) / 2, 1), 'y': y(row.value), 'width': width,
             'height': round(y(0) - y(row.value), 1), 'met': bool(goal and row.value >= goal),
             'title': f'{row.day.strftime("%a %b %-d")}: {fmt(row.value)} steps'} for index, row in enumerate(rows)]
    return {'width': WIDTH, 'height': HEIGHT, 'left': LEFT, 'right': WIDTH - RIGHT, 'top': TOP, 'bottom': TOP + plot_h,
            'bars': bars, 'y_ticks': [{'y': y(value), 'label': short_number(value)} for value in frange(0, top, step)],
            'x_ticks': edge_ticks([row.day for row in rows], slot), 'guide': y(goal) if goal else None}


def stacked_minutes(rows_by_metric, days):
    """Very, fairly, and lightly active minutes per day as stacked bars."""
    dates = sorted({row.day for name, _, _ in INTENSITY for row in rows_by_metric.get(name, [])})[-days:]
    if not dates:
        return None
    lookup = {name: {row.day: row.value for row in rows_by_metric.get(name, [])} for name, _, _ in INTENSITY}
    totals = [sum(lookup[name].get(day, 0) for name, _, _ in INTENSITY) for day in dates]
    top = max(max(totals), 60) * 1.08
    step = nice(top)
    top = ceil(top / step) * step
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    slot = plot_w / len(dates)
    width = max(1.5, round(slot - 2, 1))

    def y(value):
        return round(TOP + plot_h - value / top * plot_h, 1)

    bars = []
    for index, day in enumerate(dates):
        base, parts, detail = 0, [], []
        for name, label, css in INTENSITY:
            minutes = lookup[name].get(day, 0)
            if minutes:
                gap = 1 if parts else 0                  # a thin surface gap between stacked segments
                parts.append({'css': css, 'y': y(base + minutes), 'height': max(0.5, round(y(base) - y(base + minutes) - gap, 1))})
                detail.append(f'{label.lower()} {fmt(minutes)}')
            base += minutes
        bars.append({'x': round(LEFT + index * slot + (slot - width) / 2, 1), 'width': width, 'parts': parts,
                     'title': f'{day.strftime("%a %b %-d")}: {fmt(base)} active minutes' + (f' ({", ".join(detail)})' if detail else '')})
    return {'width': WIDTH, 'height': HEIGHT, 'left': LEFT, 'right': WIDTH - RIGHT, 'top': TOP, 'bottom': TOP + plot_h,
            'bars': bars, 'y_ticks': [{'y': y(value), 'label': fmt(value)} for value in frange(0, top, step)],
            'x_ticks': edge_ticks(dates, slot)}


def nice(top):
    for step in (5, 10, 15, 30, 60, 120, 250, 500, 1000, 2000, 2500, 5000, 10000):
        if top / step <= 5:
            return step
    return 20000


def frange(start, stop, step):
    value = start
    while value <= stop + step / 2:
        yield value
        value += step


def short_number(value):
    return f'{fmt(value / 1000, 1)}k' if value >= 1000 else fmt(value)


def edge_ticks(dates, slot):
    count = len(dates)
    picks = sorted({0, count // 2, count - 1})
    return [{'x': round(LEFT + index * slot + slot / 2, 1), 'label': dates[index].strftime('%b %-d'),
             'anchor': 'start' if index == 0 else 'end' if index == count - 1 else 'middle'} for index in picks]


def heart_day_chart(values, day, resting=None):
    """5-minute average heart rate across one day (midnight to midnight). The line breaks where the
    tracker was off the wrist for more than 15 minutes."""
    readings = [(index, value) for index, value in enumerate(values) if value]
    if len(readings) < 2:
        return None
    top = max(120, ceil(max(value for _, value in readings) / 20) * 20)
    low = min(40, (min(value for _, value in readings) // 10) * 10)
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x(index):
        return round(LEFT + index / (SLOTS - 1) * plot_w, 1)

    def y(value):
        return round(TOP + (top - value) / (top - low) * plot_h, 1)

    path, points, previous = [], [], None
    for index, value in readings:
        command = 'L' if previous is not None and index - previous <= 3 else 'M'
        path.append(f'{command}{x(index)},{y(value)}')
        previous = index
        moment = datetime.combine(day, datetime.min.time()) + timedelta(minutes=index * SLOT_MINUTES)
        points.append({'x': x(index), 'y': y(value), 'title': f'{value} bpm · {moment.strftime("%-I:%M %p")}', 'icon': None})
    bands = []
    if resting:
        bands.append({'y': y(resting + 3), 'height': round(y(resting - 3) - y(resting + 3), 1), 'css': 'band-normal',
                      'label': f'Resting heart rate {fmt(resting)} bpm'})
    return {'width': WIDTH, 'height': HEIGHT, 'left': LEFT, 'right': WIDTH - RIGHT, 'top': TOP, 'bottom': TOP + plot_h,
            'lines': [{'label': 'Heart rate', 'css': 'line-heart', 'path': ' '.join(path), 'area': '', 'points': points}],
            'bands': bands, 'y_ticks': [{'y': y(value), 'label': fmt(value)} for value in frange(low, top, 20)],
            'x_ticks': [{'x': x(hour * 60 // SLOT_MINUTES), 'label': clock_hour(hour, short=True), 'anchor': 'start' if hour == 0 else 'middle'}
                        for hour in (0, 6, 12, 18)] + [{'x': x(SLOTS - 1), 'label': '12a', 'anchor': 'end'}],
            'dense': True}


def heart_summary(values):
    readings = [value for value in values if value]
    if not readings:
        return None
    return {'low': min(readings), 'high': max(readings), 'average': round(sum(readings) / len(readings)),
            'coverage': round(len(readings) / SLOTS * 100)}


def sleep_timeline(nights):
    """Sleep regularity: one row per night from 8 PM to noon, each stage drawn where it happened."""
    if not nights:
        return None
    left, width, row_h, top = 46, 300, 11, 16
    span = 16 * 60                                       # 8 PM to noon

    def x(moment, night):
        origin = datetime.combine(night - timedelta(days=1), datetime.min.time()) + timedelta(hours=20)
        minutes = min(max((moment - origin).total_seconds() / 60, 0), span)
        return round(left + minutes / span * width, 1)

    rows = []
    for index, night in enumerate(nights):
        y = top + index * row_h
        segments = []
        if night.segment_list:
            for offset, minutes, stage in night.segment_list:
                start = night.start + timedelta(minutes=offset)
                x1, x2 = x(start, night.night), x(start + timedelta(minutes=minutes), night.night)
                if x2 > x1:
                    segments.append({'x': x1, 'width': round(max(x2 - x1, .6), 1), 'css': f'stage-{stage}'})
        else:
            x1, x2 = x(night.start, night.night), x(night.end, night.night)
            segments.append({'x': x1, 'width': round(max(x2 - x1, .6), 1), 'css': 'stage-light'})
        rows.append({'y': y, 'segments': segments,
                     'label': night.night.strftime('%b %-d') if label_row(index, len(nights)) else '',
                     'title': f'Night to {night.night.strftime("%a %b %-d")}: {night.start.strftime("%-I:%M %p")} to '
                              f'{night.end.strftime("%-I:%M %p")}, {hours_text(night.asleep)} asleep'})
    ticks = [{'x': round(left + hours * 60 / span * width, 1), 'label': label, 'anchor': 'end' if hours == 16 else 'middle'}
             for hours, label in ((0, '8p'), (4, '12a'), (8, '4a'), (12, '8a'), (16, '12p'))]
    return {'width': left + width + 8, 'height': top + len(nights) * row_h + 4, 'rows': rows, 'ticks': ticks,
            'left': left, 'right': left + width, 'top': top, 'row_h': row_h - 3}


def sleep_stats(nights):
    slept = [night for night in nights if night.asleep]
    if not slept:
        return None
    avg = sum(night.asleep for night in slept) / len(slept)
    staged = [night for night in slept if night.deep or night.rem]
    shares = {}
    if staged:
        total = sum(night.deep + night.light + night.rem for night in staged) or 1
        shares = {stage: round(sum(getattr(night, stage) for night in staged) / total * 100) for stage in ('deep', 'light', 'rem')}

    def after_noon(moment):
        return ((moment.hour * 60 + moment.minute) - 720) % 1440

    starts = [after_noon(night.start) for night in slept]
    ends = [after_noon(night.end) for night in slept]
    mean = sum(starts) / len(starts)
    spread = (sum((value - mean) ** 2 for value in starts) / len(starts)) ** .5
    efficiency = [night.efficiency for night in slept if night.efficiency]
    return {'average': hours_text(avg), 'average_minutes': avg, 'nights': len(slept), 'shares': shares,
            'bedtime': clock_after_noon(mean), 'wake': clock_after_noon(sum(ends) / len(ends)), 'spread': round(spread),
            'efficiency': round(sum(efficiency) / len(efficiency)) if efficiency else None,
            'short': sum(1 for night in slept if night.asleep < 420)}


def clock_after_noon(minutes):
    return (datetime(2000, 1, 1, 12) + timedelta(minutes=minutes)).strftime('%-I:%M %p')


def sleep_insights(summary, scores):
    if not summary:
        return []
    notes = [insight('good' if summary['average_minutes'] >= 420 else 'watch',
                     f'You slept {summary["average"]} a night on average; {summary["short"]} of {summary["nights"]} nights '
                     'were under 7 hours. Adults need 7 or more.')]
    notes.append(insight('good' if summary['spread'] <= 45 else 'watch',
                         f'Bedtime varies by about {summary["spread"]} minutes. Keeping it within 30–45 minutes helps.'))
    if summary['efficiency']:
        notes.append(insight('good' if summary['efficiency'] >= 85 else 'watch',
                             f'Sleep efficiency averaged {summary["efficiency"]}% (time asleep while in bed); 85% or more is typical.'))
    if scores:
        avg = sum(scores) / len(scores)
        notes.append(insight('good' if avg >= 80 else 'info' if avg >= 60 else 'watch',
                             f'Fitbit sleep score averaged {fmt(avg)}. 80–100 is excellent, 60–79 good to fair.'))
    return notes


def overview_insights(rows, nights, anchor):
    notes = []
    steps = window(rows.get('StepCount', []), anchor, 30)
    if len(steps) >= 7:
        avg = average(steps)
        tone = 'good' if avg >= 7000 else 'watch' if avg < 5000 else 'info'
        notes.append(insight(tone, f'You averaged {fmt(avg)} steps a day over the last 30 days. Around 7,000 or more a '
                                   'day is linked with better long-term health.'))
    azm = window(rows.get('ActiveZoneMinutes', []), anchor, 7)
    active = [window(rows.get(name, []), anchor, 7) for name in ('VeryActiveMinutes', 'FairlyActiveMinutes')]
    if azm:
        total = sum(row.value for row in azm)
        notes.append(insight('good' if total >= 150 else 'watch', f'{fmt(total)} Active Zone Minutes in the last 7 days. '
                                                                  'The goal is 150 a week.'))
    elif any(active):
        total = sum(row.value for series in active for row in series)
        notes.append(insight('good' if total >= 150 else 'watch', f'{fmt(total)} fairly and very active minutes in the '
                                                                  'last 7 days. The goal is at least 150 a week.'))
    resting = rows.get('RestingHeartRate', [])
    recent, before = window(resting, anchor, 30), window(resting, anchor - timedelta(days=30), 90)
    if len(recent) >= 5:
        avg = average(recent)
        text, tone = f'Resting heart rate averaged {fmt(avg)} bpm over 30 days', 'info'
        if len(before) >= 10 and abs(avg - average(before)) >= 3:
            change = avg - average(before)
            text += f', {fmt(abs(change))} bpm {"higher" if change > 0 else "lower"} than the 3 months before'
            tone = 'watch' if change > 0 else 'good'
        notes.append(insight(tone, text + '.'))
    hrv = rows.get('HeartRateVariabilityRMSSD', [])
    recent, before = window(hrv, anchor, 14), window(hrv, anchor - timedelta(days=14), 60)
    if len(recent) >= 5 and len(before) >= 10:
        change = (average(recent) - average(before)) / average(before) * 100
        if abs(change) >= 10:
            notes.append(insight('good' if change > 0 else 'watch',
                                 f'Heart rate variability is {fmt(abs(change))}% {"higher" if change > 0 else "lower"} than '
                                 'usual over the last 2 weeks. Lower HRV often follows poor sleep, illness, stress, or alcohol.'))
    oxygen = window(rows.get('OxygenSaturation', []), anchor, 30)
    if len(oxygen) >= 3 and average(oxygen) < 95:
        notes.append(insight('watch', f'Overnight SpO₂ averaged {fmt(average(oxygen), 1)}%, below the typical 95–100%. '
                                      'Mention it to your clinician, especially with snoring or daytime sleepiness.'))
    slept = [night for night in nights if night.asleep]
    if len(slept) >= 5:
        avg = sum(night.asleep for night in slept) / len(slept)
        notes.append(insight('good' if avg >= 420 else 'watch', f'You slept {hours_text(avg)} a night over the last '
                                                                f'{len(slept)} nights. Adults need 7 or more hours.'))
    return notes
