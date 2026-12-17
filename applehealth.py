"""Apple Health module: import an iPhone Health export (export.zip) and chart it inside Darnahi.

Adapted from the idea of k0rventen/apple-health-grafana, which loads the export into InfluxDB and shows it in
Grafana with Docker. Here nothing extra runs: the export is streamed once with expat straight out of the zip
(nothing is unpacked, memory stays flat), reduced to daily values, sleep nights, and workouts, and stored in
the account. That keeps it light enough for a Raspberry Pi or the Darnahi container. Informational only.
"""
import json
import math
import re
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from math import ceil
from pyexpat import ExpatError, ParserCreate

from measurements import HEIGHT, LEFT, RIGHT, TOP, BOTTOM, WIDTH, chart, fmt

TABS = {'overview': 'Overview', 'metrics': 'Metrics', 'sleep': 'Sleep', 'workouts': 'Workouts', 'import': 'Import'}
SLEEP_RANGES = {'7d': ('7 nights', 7), '30d': ('30 nights', 30), '90d': ('90 nights', 90)}
WORKOUT_RANGES = {'30d': ('30 days', 30), '90d': ('90 days', 90), '1y': ('1 year', 365), 'all': ('All time', None)}
MAX_UPLOAD = 4 * 1024 ** 3          # a zipped export of 10+ years is usually well under 1 GB
MAX_ROUTE_FILE = 64 * 1024 ** 2     # one GPX file, uncompressed
MAX_ROUTES = 3000
ROUTE_POINTS = 240                  # points kept per route after thinning
CHUNK = 1 << 20
ROOT_TAG = b'<HealthData'

GROUPS = {'activity': 'Activity', 'heart': 'Heart', 'vitals': 'Vitals', 'body': 'Body', 'mobility': 'Mobility',
          'nutrition': 'Nutrition', 'other': 'Other'}
# name: (label, aggregate, group, unit label for counts)
CATALOG = {
    'StepCount': ('Steps', 'sum', 'activity', 'steps'),
    'DistanceWalkingRunning': ('Walking + running distance', 'sum', 'activity', None),
    'DistanceCycling': ('Cycling distance', 'sum', 'activity', None),
    'DistanceSwimming': ('Swimming distance', 'sum', 'activity', None),
    'FlightsClimbed': ('Flights climbed', 'sum', 'activity', 'floors'),
    'ActiveEnergyBurned': ('Active energy', 'sum', 'activity', None),
    'BasalEnergyBurned': ('Resting energy', 'sum', 'activity', None),
    'AppleExerciseTime': ('Exercise minutes', 'sum', 'activity', None),
    'AppleStandTime': ('Stand minutes', 'sum', 'activity', None),
    'AppleStandHour': ('Stand hours', 'sum', 'activity', 'hours'),
    'TimeInDaylight': ('Time in daylight', 'sum', 'activity', None),
    'HeartRate': ('Heart rate', 'mean', 'heart', None),
    'RestingHeartRate': ('Resting heart rate', 'mean', 'heart', None),
    'WalkingHeartRateAverage': ('Walking heart rate', 'mean', 'heart', None),
    'HeartRateVariabilitySDNN': ('Heart rate variability', 'mean', 'heart', None),
    'HeartRateRecoveryOneMinute': ('Heart rate recovery', 'mean', 'heart', None),
    'VO2Max': ('Cardio fitness (VO₂ max)', 'mean', 'heart', None),
    'OxygenSaturation': ('Blood oxygen', 'mean', 'vitals', None),
    'RespiratoryRate': ('Respiratory rate', 'mean', 'vitals', 'breaths/min'),
    'BloodPressureSystolic': ('Blood pressure, systolic', 'mean', 'vitals', None),
    'BloodPressureDiastolic': ('Blood pressure, diastolic', 'mean', 'vitals', None),
    'BodyTemperature': ('Body temperature', 'mean', 'vitals', None),
    'AppleSleepingWristTemperature': ('Wrist temperature in sleep', 'mean', 'vitals', None),
    'BloodGlucose': ('Blood glucose', 'mean', 'vitals', None),
    'BodyMass': ('Weight', 'mean', 'body', None),
    'BodyMassIndex': ('Body mass index', 'mean', 'body', 'BMI'),
    'BodyFatPercentage': ('Body fat', 'mean', 'body', None),
    'LeanBodyMass': ('Lean body mass', 'mean', 'body', None),
    'Height': ('Height', 'mean', 'body', None),
    'WaistCircumference': ('Waist', 'mean', 'body', None),
    'WalkingSpeed': ('Walking speed', 'mean', 'mobility', None),
    'WalkingStepLength': ('Step length', 'mean', 'mobility', None),
    'WalkingAsymmetryPercentage': ('Walking asymmetry', 'mean', 'mobility', None),
    'WalkingDoubleSupportPercentage': ('Double support time', 'mean', 'mobility', None),
    'AppleWalkingSteadiness': ('Walking steadiness', 'mean', 'mobility', None),
    'SixMinuteWalkTestDistance': ('Six-minute walk', 'mean', 'mobility', None),
    'StairAscentSpeed': ('Stair speed up', 'mean', 'mobility', None),
    'StairDescentSpeed': ('Stair speed down', 'mean', 'mobility', None),
    'EnvironmentalAudioExposure': ('Environmental sound', 'mean', 'other', None),
    'HeadphoneAudioExposure': ('Headphone audio', 'mean', 'other', None),
    'MindfulSession': ('Mindful minutes', 'sum', 'other', None),
    'DietaryWater': ('Water', 'sum', 'nutrition', None),
    'RingMove': ('Move ring', 'sum', 'activity', None),
    'RingExercise': ('Exercise ring', 'sum', 'activity', None),
    'RingStand': ('Stand ring', 'sum', 'activity', 'hours'),
}
SUM_PREFIXES = ('Dietary', 'Distance', 'Number', 'Push', 'Swimming', 'Insulin', 'Inhaler', 'Nike', 'Flights',
                'Active', 'Basal', 'Step', 'Time', 'UnderwaterDepth')
HIDDEN = ('Goal',)
# Typical ranges drawn as a green band, in display units that do not depend on the export.
BANDS = {
    'OxygenSaturation': (95, 100, 'Typical 95–100%'),
    'RestingHeartRate': (60, 100, 'Typical adult range 60–100 bpm'),
    'RespiratoryRate': (12, 20, 'Typical adult range 12–20 per minute'),
    'BloodPressureSystolic': (90, 120, 'Normal systolic below 120'),
    'BloodPressureDiastolic': (60, 80, 'Normal diastolic below 80'),
}
KEY_METRICS = ('StepCount', 'AppleExerciseTime', 'ActiveEnergyBurned', 'RestingHeartRate',
               'HeartRateVariabilitySDNN', 'BodyMass', 'VO2Max', 'OxygenSaturation')
SLEEP_STAGES = {'InBed': 'in_bed', 'Asleep': 'asleep', 'AsleepUnspecified': 'asleep', 'AsleepCore': 'core',
                'AsleepDeep': 'deep', 'AsleepREM': 'rem', 'Awake': 'awake'}
STAGE_LABELS = {'deep': 'Deep', 'core': 'Core', 'rem': 'REM', 'asleep': 'Asleep', 'awake': 'Awake'}

LENGTH = {'m': 1, 'km': 1000, 'cm': .01, 'mm': .001, 'mi': 1609.344, 'ft': .3048, 'in': .0254, 'yd': .9144}
MASS = {'kg': 1, 'g': .001, 'mg': 1e-6, 'mcg': 1e-9, 'lb': .45359237, 'oz': .028349523125, 'st': 6.35029318}
ENERGY = {'kcal': 1, 'Cal': 1, 'cal': .001, 'kJ': .239005736, 'J': .000239005736}
TIME = {'ms': 1 / 60000, 's': 1 / 60, 'min': 1, 'hr': 60, 'h': 60, 'd': 1440}
VOLUME = {'mL': 1, 'L': 1000, 'dL': 100, 'fl_oz_us': 29.5735295625, 'fl_oz_imp': 28.4130625, 'cup_us': 236.5882365,
          'cup_imp': 284.130625, 'pt_us': 473.176473, 'pt_imp': 568.26125}
TABLES = (LENGTH, MASS, ENERGY, TIME, VOLUME)
UNIT_LABELS = {'count/min': 'bpm', 'degC': '°C', 'degF': '°F', 'mL/(kg·min)': 'mL/kg/min', 'dBASPL': 'dB',
               'fl_oz_us': 'fl oz', 'fl_oz_imp': 'fl oz', 'hr': 'h', 'km/hr': 'km/h', 'mi/hr': 'mph', 'count': '',
               'events': 'events'}


class ExportError(ValueError):
    pass


def convert(value, source, target):
    """Convert between Apple Health unit strings; None when the units measure different things."""
    if source == target:
        return value
    if source.startswith('mmol') and target == 'mg/dL':
        return value * 18.016
    if source == 'mg/dL' and target.startswith('mmol'):
        return value / 18.016
    if {source, target} == {'degC', 'degF'}:
        return value * 9 / 5 + 32 if target == 'degF' else (value - 32) * 5 / 9
    for table in TABLES:
        if source in table and target in table:
            return value * table[source] / table[target]
    if '/' in source and '/' in target:
        (top, bottom), (top2, bottom2) = source.split('/', 1), target.split('/', 1)
        upper, lower = convert(1.0, top, top2), convert(1.0, bottom, bottom2)
        if upper is not None and lower:
            return value * upper / lower
    return None


def label_for(name):
    if name in CATALOG:
        return CATALOG[name][0]
    words = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', ' ', name).lower()
    return words[:1].upper() + words[1:]


def unit_label(name, unit):
    count_label = CATALOG.get(name, (None, None, None, None))[3]
    if count_label and (unit in ('', 'events', 'hr') or unit.startswith('count')):
        return count_label
    if unit.startswith('mmol'):
        return 'mmol/L'
    return UNIT_LABELS.get(unit, unit)


def aggregate_for(name, category=False):
    if name in CATALOG:
        return CATALOG[name][1]
    return 'sum' if category or name.startswith(SUM_PREFIXES) else 'mean'


def group_for(name):
    return CATALOG[name][2] if name in CATALOG else 'nutrition' if name.startswith('Dietary') else 'other'


def local_time(text):
    """'2024-03-01 07:15:00 -0500' -> naive local datetime (the phone's clock at the time)."""
    return datetime(int(text[0:4]), int(text[5:7]), int(text[8:10]), int(text[11:13]), int(text[14:16]),
                    int(text[17:19]))


def utc_time(text):
    moment = local_time(text)
    offset = text[20:25].strip()
    if len(offset) == 5:
        sign = -1 if offset[0] == '-' else 1
        moment -= sign * timedelta(hours=int(offset[1:3]), minutes=int(offset[3:5]))
    return moment


def night_of(moment):
    """A night is named by the morning it ends on; naps from noon to 6 PM join the night before."""
    return (moment + timedelta(hours=6)).date()


def activity_label(raw):
    name = raw.removeprefix('HKWorkoutActivityType') or 'Other'
    words = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', name).lower()
    return words[:1].upper() + words[1:]


def haversine_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(min(1, math.sqrt(h)))


class _SkipPreamble:
    """Some exports carry a broken DTD; feed expat only from <HealthData on, like the original sed fix."""

    def __init__(self, stream):
        self.stream, self.found, self.tail = stream, False, b''

    def chunks(self):
        yield b'<?xml version="1.0" encoding="UTF-8"?>\n'
        while True:
            block = self.stream.read(CHUNK)
            if not block:
                return
            if not self.found:
                block = self.tail + block
                start = block.find(ROOT_TAG)
                if start < 0:
                    self.tail = block[-len(ROOT_TAG):]
                    continue
                self.found, block = True, block[start:]
            yield block


class _Reader:
    """Expat callbacks that reduce millions of samples to per-day numbers in one pass."""

    def __init__(self, progress):
        self.progress = progress
        self.records = 0
        self.sums = defaultdict(float)                   # (metric, day, source) -> total
        self.means = {}                                  # (metric, day) -> [total, count, low, high]
        self.units = {}                                  # metric -> stored unit (the first one seen)
        self.unit_votes = defaultdict(Counter)           # metric -> raw units, to pick the display unit
        self.categories = set()
        self.sleep = {}                                  # (night, source) -> stage minutes and bounds
        self.workouts = []
        self.workout = None
        self.sources = Counter()
        self.first = self.last = None
        self.clinical = 0
        self.clinical_sources = {}                       # clinical-records file name -> health system
        self.skipped = 0

    def start(self, tag, attrs):
        if tag == 'Record':
            self.record(attrs)
        elif tag == 'Workout':
            self.workout = self.start_workout(attrs)
        elif self.workout is not None and tag == 'WorkoutStatistics':
            self.workout_statistic(attrs)
        elif self.workout is not None and tag == 'FileReference':
            self.workout['route_file'] = attrs.get('path', '').lstrip('/')
        elif tag == 'ActivitySummary':
            self.rings(attrs)
        elif tag == 'ClinicalRecord':
            self.clinical += 1
            path = attrs.get('resourceFilePath', '')
            if path:
                self.clinical_sources[path.rsplit('/', 1)[-1]] = attrs.get('sourceName', '')[:120]

    def end(self, tag):
        if tag == 'Workout' and self.workout is not None:
            self.workouts.append(self.workout)
            self.workout = None

    def tick(self):
        self.records += 1
        if self.records % 50000 == 0:
            self.progress(self.records)

    def record(self, attrs):
        kind = attrs.get('type', '')
        start_text = attrs.get('startDate', '')
        if len(start_text) < 19:
            return
        self.tick()
        try:
            start = local_time(start_text)
        except ValueError:
            self.skipped += 1
            return
        source = attrs.get('sourceName', 'Unknown')[:120]
        self.sources[source] += 1
        day = start.date()
        if self.first is None or day < self.first:
            self.first = day
        if self.last is None or day > self.last:
            self.last = day
        if kind.startswith('HKQuantityTypeIdentifier'):
            name = kind[24:]
            unit = attrs.get('unit', '')
            try:
                value = float(attrs.get('value', ''))
            except ValueError:
                self.skipped += 1
                return
            if unit == '%':
                value *= 100
            self.add(name, day, source, value, unit)
        elif kind.startswith('HKCategoryTypeIdentifier'):
            name = kind[24:]
            value = attrs.get('value', '')
            if name == 'SleepAnalysis':
                self.sleep_segment(attrs, start, source, value)
            elif name == 'AppleStandHour':
                self.add(name, day, source, 1.0 if value.endswith('Stood') else 0.0, 'hr', category=True)
            elif name == 'MindfulSession':
                minutes = self.minutes(start, attrs.get('endDate', ''))
                self.add(name, day, source, minutes, 'min', category=True)
            else:
                self.add(name, day, source, 1.0, 'events', category=True)

    @staticmethod
    def minutes(start, end_text):
        try:
            return max((local_time(end_text) - start).total_seconds() / 60, 0)
        except (ValueError, IndexError):
            return 0.0

    def add(self, name, day, source, value, unit, category=False):
        if category:
            self.categories.add(name)
        stored = self.units.setdefault(name, unit)
        if unit != stored:
            value = convert(value, unit, stored)
            if value is None:
                self.skipped += 1
                return
        self.unit_votes[name][unit] += 1
        if aggregate_for(name, name in self.categories) == 'sum':
            self.sums[name, day, source] += value
        else:
            slot = self.means.get((name, day))
            if slot is None:
                self.means[name, day] = [value, 1, value, value]
            else:
                slot[0] += value
                slot[1] += 1
                if value < slot[2]:
                    slot[2] = value
                if value > slot[3]:
                    slot[3] = value

    def sleep_segment(self, attrs, start, source, value):
        stage = SLEEP_STAGES.get(value.removeprefix('HKCategoryValueSleepAnalysis'))
        if stage is None:
            return
        try:
            end = local_time(attrs.get('endDate', ''))
        except (ValueError, IndexError):
            return
        minutes = (end - start).total_seconds() / 60
        if not 0 < minutes < 24 * 60:
            return
        night = self.sleep.setdefault((night_of(start), source), defaultdict(float))
        night[stage] += minutes
        if stage != 'awake':
            night['start'] = min(night.get('start', start.timestamp()), start.timestamp())
            night['end'] = max(night.get('end', end.timestamp()), end.timestamp())

    def start_workout(self, attrs):
        self.tick()
        try:
            start = local_time(attrs.get('startDate', ''))
            start_utc = utc_time(attrs.get('startDate', ''))
            end = local_time(attrs.get('endDate', ''))
        except (ValueError, IndexError):
            self.skipped += 1
            return None
        minutes = None
        if attrs.get('duration'):
            try:
                minutes = convert(float(attrs['duration']), attrs.get('durationUnit', 'min'), 'min')
            except ValueError:
                pass
        workout = {'activity': activity_label(attrs.get('workoutActivityType', '')), 'start': start,
                   'start_utc': start_utc, 'end_utc': start_utc + (end - start),
                   'minutes': minutes if minutes is not None else (end - start).total_seconds() / 60,
                   'distance_km': None, 'energy_kcal': None, 'heart_rate': None,
                   'source': attrs.get('sourceName', 'Unknown')[:120], 'route_file': None}
        for value_key, unit_key, field, target in (('totalDistance', 'totalDistanceUnit', 'distance_km', 'km'),
                                                    ('totalEnergyBurned', 'totalEnergyBurnedUnit', 'energy_kcal', 'kcal')):
            try:
                amount = convert(float(attrs[value_key]), attrs.get(unit_key, ''), target) if attrs.get(value_key) else None
            except ValueError:
                amount = None
            if amount:
                workout[field] = amount
        return workout

    def workout_statistic(self, attrs):
        kind = attrs.get('type', '').removeprefix('HKQuantityTypeIdentifier')
        unit = attrs.get('unit', '')
        try:
            if kind.startswith('Distance') and attrs.get('sum') and not self.workout['distance_km']:
                self.workout['distance_km'] = convert(float(attrs['sum']), unit, 'km')
            elif kind == 'ActiveEnergyBurned' and attrs.get('sum') and not self.workout['energy_kcal']:
                self.workout['energy_kcal'] = convert(float(attrs['sum']), unit, 'kcal')
            elif kind == 'HeartRate' and attrs.get('average'):
                self.workout['heart_rate'] = float(attrs['average'])
        except ValueError:
            pass

    def rings(self, attrs):
        try:
            day = date.fromisoformat(attrs.get('dateComponents', ''))
        except ValueError:
            return
        for name, value_key, goal_key, unit in (('RingMove', 'activeEnergyBurned', 'activeEnergyBurnedGoal', 'kcal'),
                                                ('RingExercise', 'appleExerciseTime', 'appleExerciseTimeGoal', 'min'),
                                                ('RingStand', 'appleStandHours', 'appleStandHoursGoal', 'hr')):
            try:
                value, goal = float(attrs.get(value_key) or 0), float(attrs.get(goal_key) or 0)
            except ValueError:
                continue
            if value or goal:
                if unit == 'kcal' and attrs.get('activeEnergyBurnedUnit'):
                    value = convert(value, attrs['activeEnergyBurnedUnit'], 'kcal') or value
                    goal = convert(goal, attrs['activeEnergyBurnedUnit'], 'kcal') or goal
                self.add(name, day, 'Activity', value, unit)
                self.add(name + 'Goal', day, 'Activity', goal, unit)


def _export_member(archive):
    """The main export XML: the largest .xml outside the routes, ECG, and clinical folders, whatever its language."""
    candidates = [info for info in archive.infolist() if info.filename.lower().endswith('.xml')
                  and not info.filename.lower().endswith('_cda.xml') and '__MACOSX' not in info.filename
                  and not any(part in info.filename for part in ('workout-routes/', 'electrocardiograms/', 'clinical-records/'))]
    if not candidates:
        raise ExportError('This zip has no export.xml. In the Health app, use Export All Health Data and upload that zip.')
    return max(candidates, key=lambda info: info.file_size)


def _feed(stream, reader):
    parser = ParserCreate()
    parser.StartElementHandler = reader.start
    parser.EndElementHandler = reader.end
    parser.buffer_text = False
    skip = _SkipPreamble(stream)
    try:
        for block in skip.chunks():
            parser.Parse(block, False)
        parser.Parse(b'', True)
    except ExpatError as issue:
        if reader.records == 0:
            raise ExportError('The export could not be read. Export it again from the Health app.') from issue
        return f'The export ended early (line {issue.lineno}); everything before that point was imported.'
    if not skip.found:
        raise ExportError('This file is not an Apple Health export.')
    return None


def parse_route(stream):
    """Read one GPX route: [(time_utc, lat, lon)], thin enough to store."""
    points, current = [], {}
    parser = ParserCreate()
    text = []

    def start(tag, attrs):
        if tag.endswith('trkpt'):
            try:
                current.clear()
                current.update(lat=float(attrs['lat']), lon=float(attrs['lon']))
            except (KeyError, ValueError):
                current.clear()
        elif tag.endswith('time'):
            text.clear()

    def data(chunk):
        text.append(chunk)

    def end(tag):
        if tag.endswith('time') and current:
            current['time'] = ''.join(text).strip()
        elif tag.endswith('trkpt') and current:
            points.append((current.get('time', ''), current['lat'], current['lon']))
            current.clear()

    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, data
    try:
        while block := stream.read(CHUNK):
            parser.Parse(block, False)
        parser.Parse(b'', True)
    except ExpatError:
        pass
    return points


def route_summary(points):
    coords = [(lat, lon) for _, lat, lon in points if -90 <= lat <= 90 and -180 <= lon <= 180]
    if len(coords) < 2:
        return None
    distance = sum(haversine_km(a, b) for a, b in zip(coords, coords[1:]))
    step = max(1, ceil(len(coords) / ROUTE_POINTS))
    kept = coords[::step]
    if kept[-1] != coords[-1]:
        kept.append(coords[-1])
    start_time = None
    if points[0][0]:
        try:
            start_time = datetime.fromisoformat(points[0][0].replace('Z', '+00:00')).astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            pass
    return {'points': [[round(lat, 5), round(lon, 5)] for lat, lon in kept], 'km': distance, 'start_utc': start_time}


def _attach_routes(archive, workouts):
    members = [info for info in archive.infolist() if 'workout-routes/' in info.filename
               and info.filename.lower().endswith('.gpx') and info.file_size <= MAX_ROUTE_FILE][:MAX_ROUTES]
    by_name = {info.filename.split('workout-routes/', 1)[1]: info for info in members}
    unmatched = []
    attached = 0
    for workout in workouts:
        name = (workout.get('route_file') or '').split('workout-routes/', 1)[-1]
        info = by_name.pop(name, None) if name else None
        if info is None:
            continue
        with archive.open(info) as stream:
            route = route_summary(parse_route(stream))
        if route:
            workout['route'], workout['route_km'] = route['points'], route['km']
            attached += 1
    # Older exports do not link routes; match them to the workout they fall inside.
    for info in by_name.values():
        with archive.open(info) as stream:
            route = route_summary(parse_route(stream))
        if route and route['start_utc']:
            unmatched.append(route)
    for route in unmatched:
        for workout in workouts:
            if 'route' not in workout and workout['start_utc'] - timedelta(minutes=5) <= route['start_utc'] <= workout['end_utc']:
                workout['route'], workout['route_km'] = route['points'], route['km']
                attached += 1
                break
    return attached


def parse_export(path, include_routes=True, progress=lambda count: None, include_clinical=True):
    """Read an export.zip (or a bare export.xml) and return everything the module stores."""
    reader = _Reader(progress)
    routes, clinical = 0, []
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            with archive.open(_export_member(archive)) as stream:
                warning = _feed(stream, reader)
            if include_routes:
                routes = _attach_routes(archive, [w for w in reader.workouts if w])
            if include_clinical:
                clinical = clinical_documents(read_clinical(archive, reader.clinical_sources))
    else:
        with open(path, 'rb') as stream:
            warning = _feed(stream, reader)
    if reader.records == 0 and not clinical:
        raise ExportError('No health records were found in this export.')
    result = _finish(reader, warning, routes)
    result['clinical'] = clinical
    return result


def _finish(reader, warning, routes):
    days = defaultdict(dict)                             # metric -> day -> (value, low, high, samples)
    best = {}
    for (name, day, source), total in reader.sums.items():
        # iPhone and Watch both count steps; Health shows one. The source with the larger total stands in for both.
        if total > best.get((name, day), (-1,))[0]:
            best[name, day] = (total, source)
    for (name, day), (total, _) in best.items():
        days[name][day] = (total, None, None, 1)
    for (name, day), (total, count, low, high) in reader.means.items():
        days[name][day] = (total / count, low, high, count)
    metrics = []
    rows = []
    for name, by_day in days.items():
        stored = reader.units[name]
        votes = reader.unit_votes[name]
        display = max(votes, key=lambda unit: (convert(1.0, stored, unit) is not None, votes[unit])) if votes else stored
        if convert(1.0, stored, display) is None:
            display = stored
        agg = aggregate_for(name, name in reader.categories)
        for day, (value, low, high, samples) in by_day.items():
            rows.append({'metric': name, 'day': day, 'value': convert(value, stored, display),
                         'low': convert(low, stored, display) if low is not None else None,
                         'high': convert(high, stored, display) if high is not None else None, 'samples': samples})
        metrics.append({'metric': name, 'label': label_for(name), 'unit': unit_label(name, display), 'agg': agg,
                        'group': group_for(name), 'days': len(by_day), 'first': min(by_day), 'last': max(by_day)})
    nights = {}
    for (night, source), stages in reader.sleep.items():
        asleep = sum(stages.get(key, 0) for key in ('asleep', 'core', 'deep', 'rem'))
        score = (asleep, stages.get('in_bed', 0))
        if night not in nights or score > nights[night][0]:
            nights[night] = (score, source, stages)
    sleep = [{'night': night, 'source': source,
              'start': datetime.fromtimestamp(stages['start']) if 'start' in stages else None,
              'end': datetime.fromtimestamp(stages['end']) if 'end' in stages else None,
              **{key: round(stages.get(key, 0), 1) for key in ('in_bed', 'asleep', 'core', 'deep', 'rem', 'awake')}}
             for night, (_, source, stages) in nights.items()]
    workouts = [{'activity': w['activity'], 'start': w['start'], 'minutes': w['minutes'],
                 'distance_km': w['distance_km'], 'energy_kcal': w['energy_kcal'], 'heart_rate': w['heart_rate'],
                 'source': w['source'], 'route': json.dumps(w['route']) if w.get('route') else None,
                 'route_km': w.get('route_km')} for w in reader.workouts if w]
    summary = {'records': reader.records, 'metrics': len(metrics), 'nights': len(sleep), 'workouts': len(workouts),
               'routes': routes, 'first': reader.first.isoformat() if reader.first else None,
               'last': reader.last.isoformat() if reader.last else None, 'sources': len(reader.sources),
               'clinical': reader.clinical, 'skipped': reader.skipped, 'warning': warning}
    return {'metrics': metrics, 'days': rows, 'sleep': sleep, 'workouts': workouts, 'summary': summary}


# ---------- Views ----------

def visible(metric):
    return not metric.metric.endswith(HIDDEN)


def bucket(rows, agg):
    """Keep charts readable: daily up to ~120 points, then weekly, then monthly averages."""
    if len(rows) <= 120:
        return [(datetime.combine(row.day, datetime.min.time()), row.value, row.day.strftime('%b %-d, %Y'))
                for row in rows], 'day'
    span = (rows[-1].day - rows[0].day).days
    weekly = span <= 120 * 7
    groups = defaultdict(list)
    for row in rows:
        key = row.day - timedelta(days=row.day.weekday()) if weekly else row.day.replace(day=1)
        groups[key].append(row.value)
    points = []
    for key in sorted(groups):
        values = groups[key]
        label = f'Week of {key.strftime("%b %-d, %Y")}' if weekly else key.strftime('%B %Y')
        points.append((datetime.combine(key, datetime.min.time()), sum(values) / len(values), label))
    return points, 'week' if weekly else 'month'


def places(values):
    if all(abs(value - round(value)) < 1e-6 for value in values):
        return 0
    top = max((abs(value) for value in values), default=0)
    return 0 if top >= 1000 else 1 if top >= 10 else 2


def value_text(value, unit, digits=None):
    digits = places([value]) if digits is None else digits
    return f'{fmt(value, digits)}{" " + unit if unit and unit != "%" else unit}'


def metric_chart(metric, rows):
    if not rows:
        return None, None
    points, step = bucket(rows, metric.agg)
    digits = places([value for _, value, _ in points])
    per = {'day': '', 'week': ' a day (weekly average)', 'month': ' a day (monthly average)'}[step]
    series = [(metric.label, 'line-apple', [(moment, value, f'{value_text(value, metric.unit, digits)}{per} · {label}')
                                            for moment, value, label in points])]
    band = BANDS.get(metric.metric)
    bands = [(band[0], band[1], 'band-normal', band[2])] if band else []
    return chart(series, bands), bands


def stats(rows):
    values = [row.value for row in rows]
    if not values:
        return None
    return {'average': sum(values) / len(values), 'low': min(values), 'high': max(values), 'days': len(values),
            'latest': rows[-1], 'digits': places(values)}


def sparkline(values, width=120, height=32):
    values = [value for value in values if value is not None]
    if len(values) < 2:
        return None
    low, high = min(values), max(values)
    spread = (high - low) or 1
    step = width / (len(values) - 1)
    return 'M' + ' L'.join(f'{round(index * step, 1)},{round(height - 3 - (value - low) / spread * (height - 6), 1)}'
                           for index, value in enumerate(values))


def window(rows, end, days):
    start = end - timedelta(days=days - 1)
    return [row for row in rows if start <= row.day <= end]


def average(rows):
    return sum(row.value for row in rows) / len(rows) if rows else None


def key_cards(metrics, rows_by_metric, anchor, names=KEY_METRICS):
    cards = []
    for name in names:
        metric = metrics.get(name)
        rows = rows_by_metric.get(name, [])
        if not metric or not rows:
            continue
        recent, month = window(rows, anchor, 7), window(rows, anchor, 30)
        if recent:
            value, caption = average(recent), 'Daily average, last 7 days' if metric.agg == 'sum' else 'Average, last 7 days'
        else:
            value, caption = rows[-1].value, f'Latest · {rows[-1].day.strftime("%b %-d, %Y")}'
        month_avg = average(month)
        cards.append({'metric': name, 'label': metric.label, 'value': value_text(value, metric.unit), 'caption': caption,
                      'compare': f'30-day average {value_text(month_avg, metric.unit)}' if month_avg is not None and recent else '',
                      'spark': sparkline([row.value for row in window(rows, anchor, 30)] or [row.value for row in rows[-30:]])})
    return cards


def insight(tone, text):
    return {'tone': tone, 'text': text}


def overview_insights(metrics, rows_by_metric, nights, anchor):
    notes = []
    steps = window(rows_by_metric.get('StepCount', []), anchor, 30)
    if len(steps) >= 7:
        avg = average(steps)
        tone = 'good' if avg >= 7000 else 'watch' if avg < 5000 else 'info'
        notes.append(insight(tone, f'You averaged {fmt(avg)} steps a day over the last 30 days. '
                                   + ('Around 7,000 or more a day is linked with better long-term health.' if avg < 7000
                                      else 'That is in the range linked with better long-term health.')))
    exercise = window(rows_by_metric.get('AppleExerciseTime', []), anchor, 7)
    if exercise:
        total = sum(row.value for row in exercise)
        notes.append(insight('good' if total >= 150 else 'watch',
                             f'{fmt(total)} exercise minutes in the last 7 days. The goal is at least 150 minutes '
                             'of moderate activity a week.'))
    resting = rows_by_metric.get('RestingHeartRate', [])
    recent, before = window(resting, anchor, 30), window(resting, anchor - timedelta(days=30), 90)
    if len(recent) >= 5:
        avg = average(recent)
        text = f'Resting heart rate averaged {fmt(avg)} bpm over the last 30 days'
        tone = 'info'
        if len(before) >= 10:
            change = avg - average(before)
            if abs(change) >= 3:
                text += f', {fmt(abs(change))} bpm {"higher" if change > 0 else "lower"} than the 3 months before'
                tone = 'watch' if change > 0 else 'good'
        if avg > 100:
            tone, text = 'watch', text + '. A resting rate over 100 is worth mentioning to your clinician'
        notes.append(insight(tone, text + '.'))
    week = [night for night in nights if anchor - timedelta(days=30) < night.night <= anchor and night.total_asleep]
    if len(week) >= 5:
        avg = sum(night.total_asleep for night in week) / len(week)
        notes.append(insight('good' if avg >= 420 else 'watch',
                             f'You slept {hours_text(avg)} a night on average over the last 30 nights. '
                             'Adults need 7 or more hours.'))
    weight = rows_by_metric.get('BodyMass', [])
    if len(weight) >= 2 and (weight[-1].day - weight[0].day).days >= 14:
        recent = [row for row in weight if row.day >= weight[-1].day - timedelta(days=90)]
        if len(recent) >= 2 and recent[0] is not recent[-1]:
            change = recent[-1].value - recent[0].value
            unit = metrics['BodyMass'].unit
            span = f'between {recent[0].day.strftime("%b %-d")} and {recent[-1].day.strftime("%b %-d, %Y")}'
            notes.append(insight('info', f'Weight stayed about the same {span}.' if abs(change) < .5 else
                                         f'Weight changed by {"+" if change > 0 else "−"}{fmt(abs(change), 1)} {unit} {span}.'))
    oxygen = window(rows_by_metric.get('OxygenSaturation', []), anchor, 30)
    if len(oxygen) >= 3 and average(oxygen) < 95:
        notes.append(insight('watch', f'Blood oxygen averaged {fmt(average(oxygen), 1)}% over 30 days, below the '
                                      'typical 95–100%. Watch readings can run low; check with your clinician if you feel unwell.'))
    move, goal = window(rows_by_metric.get('RingMove', []), anchor, 7), {row.day: row.value for row in window(rows_by_metric.get('RingMoveGoal', []), anchor, 7)}
    if move and goal:
        closed = sum(1 for row in move if goal.get(row.day) and row.value >= goal[row.day])
        notes.append(insight('good' if closed >= 5 else 'info', f'Move ring closed on {closed} of the last {len(move)} days.'))
    return notes


def hours_text(minutes):
    minutes = round(minutes)
    return f'{minutes // 60} h {minutes % 60:02d} min'


def sleep_chart(nights):
    """Stacked bars per night: deep at the bottom, then core, REM, unspecified sleep, and awake."""
    if not nights:
        return None
    totals = [max(night.total_asleep + night.awake, night.in_bed) for night in nights]
    top = max(10, ceil(max(totals) / 60))
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    slot = plot_w / len(nights)
    width = max(1.2, round(slot * .7, 1))

    def y(minutes):
        return round(TOP + plot_h - minutes / 60 / top * plot_h, 1)

    bars = []
    for index, night in enumerate(nights):
        x = round(LEFT + index * slot + (slot - width) / 2, 1)
        base = 0
        parts = []
        stages = [(key, getattr(night, key)) for key in ('deep', 'core', 'rem', 'asleep', 'awake')]
        if not any(value for _, value in stages):
            stages = [('in_bed', night.in_bed)]
        for key, minutes in stages:
            if minutes <= 0:
                continue
            parts.append({'css': f'stage-{key}', 'y': y(base + minutes), 'height': round(y(base) - y(base + minutes), 1)})
            base += minutes
        title = f'Night to {night.night.strftime("%a %b %-d")}: {hours_text(night.total_asleep)} asleep'
        detail = ', '.join(f'{STAGE_LABELS[key]} {hours_text(getattr(night, key))}' for key in ('deep', 'core', 'rem', 'awake')
                           if getattr(night, key))
        bars.append({'x': x, 'width': width, 'parts': parts, 'title': title + (f' ({detail})' if detail else '')})
    step = 2
    y_ticks = [{'y': y(hours * 60), 'label': f'{hours}h'} for hours in range(0, top + 1, step)]
    x_ticks = []
    for index in sorted({0, len(nights) // 3, 2 * len(nights) // 3, len(nights) - 1}):
        x_ticks.append({'x': round(LEFT + index * slot + slot / 2, 1), 'label': nights[index].night.strftime('%b %-d'),
                        'anchor': 'start' if index == 0 else 'end' if index == len(nights) - 1 else 'middle'})
    return {'width': WIDTH, 'height': HEIGHT, 'left': LEFT, 'right': WIDTH - RIGHT, 'top': TOP, 'bottom': TOP + plot_h,
            'bars': bars, 'y_ticks': y_ticks, 'x_ticks': x_ticks, 'guide': y(420)}


def clock(minutes_after_noon):
    moment = datetime(2000, 1, 1, 12) + timedelta(minutes=minutes_after_noon)
    return moment.strftime('%-I:%M %p')


def sleep_stats(nights):
    slept = [night for night in nights if night.total_asleep]
    if not slept:
        return None
    avg = sum(night.total_asleep for night in slept) / len(slept)
    staged = [night for night in slept if night.deep or night.core or night.rem]
    shares = {}
    if staged:
        total = sum(night.total_asleep for night in staged)
        shares = {key: round(sum(getattr(night, key) for night in staged) / total * 100) for key in ('deep', 'core', 'rem')}
    starts = [((night.start - datetime.combine(night.start.date(), datetime.min.time())).total_seconds() / 60 - 720) % 1440
              for night in slept if night.start]
    ends = [((night.end - datetime.combine(night.end.date(), datetime.min.time())).total_seconds() / 60 - 720) % 1440
            for night in slept if night.end]
    spread = None
    if len(starts) >= 3:
        mean = sum(starts) / len(starts)
        spread = (sum((value - mean) ** 2 for value in starts) / len(starts)) ** .5
    return {'average': hours_text(avg), 'average_minutes': avg, 'nights': len(slept), 'shares': shares,
            'bedtime': clock(sum(starts) / len(starts)) if starts else None,
            'wake': clock(sum(ends) / len(ends)) if ends else None,
            'spread': round(spread) if spread is not None else None,
            'short': sum(1 for night in slept if night.total_asleep < 420)}


def sleep_insights(summary):
    if not summary:
        return []
    notes = [insight('good' if summary['average_minutes'] >= 420 else 'watch',
                     f'{summary["short"]} of {summary["nights"]} nights were under 7 hours.')]
    if summary['spread'] is not None:
        notes.append(insight('good' if summary['spread'] <= 45 else 'watch',
                             f'Your bedtime varies by about {summary["spread"]} minutes. A steady bedtime, within '
                             'about 30–45 minutes, helps sleep quality.'))
    if summary['shares'].get('deep') is not None and summary['shares']['deep'] < 10:
        notes.append(insight('info', 'Deep sleep was under 10% of the night. Watch stage estimates are rough; '
                                     'alcohol, late caffeine, and irregular hours can reduce deep sleep.'))
    return notes


def route_path(points, width=300, height=180, pad=8):
    """Project a route onto an SVG box (equirectangular, fine at city scale). No map tiles are fetched."""
    if not points or len(points) < 2:
        return None
    mid = math.cos(math.radians(sum(lat for lat, _ in points) / len(points)))
    xs = [lon * mid for _, lon in points]
    ys = [-lat for lat, _ in points]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1e-9
    scale = min((width - 2 * pad) / ((max(xs) - min(xs)) or span), (height - 2 * pad) / ((max(ys) - min(ys)) or span))
    off_x = (width - (max(xs) - min(xs)) * scale) / 2
    off_y = (height - (max(ys) - min(ys)) * scale) / 2
    coords = [(round(off_x + (x - min(xs)) * scale, 1), round(off_y + (y - min(ys)) * scale, 1)) for x, y in zip(xs, ys)]
    return {'d': 'M' + ' L'.join(f'{x},{y}' for x, y in coords), 'start': coords[0], 'end': coords[-1],
            'width': width, 'height': height}


def distance_unit(metrics):
    """Miles when the export itself uses US units."""
    return 'mi' if any(metric.unit in ('mi', 'lb', '°F', 'mph') for metric in metrics.values()) else 'km'


def distance_text(km, unit):
    if km is None:
        return None
    return f'{fmt(km / 1.609344, 2)} mi' if unit == 'mi' else f'{fmt(km, 2)} km'


def weekly_minutes(workouts, anchor, weeks=12):
    """Bar geometry for total workout minutes per week, oldest to newest."""
    monday = anchor - timedelta(days=anchor.weekday())
    starts = [monday - timedelta(weeks=index) for index in range(weeks - 1, -1, -1)]
    totals = {start: 0.0 for start in starts}
    for workout in workouts:
        day = workout.start.date()
        key = day - timedelta(days=day.weekday())
        if key in totals:
            totals[key] += workout.minutes or 0
    top = max(150, max(totals.values()))
    step = 60 if top <= 360 else 120 if top <= 720 else 300
    top = ceil(top / step) * step
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    slot = plot_w / weeks
    width = round(slot * .62, 1)

    def y(minutes):
        return round(TOP + plot_h - minutes / top * plot_h, 1)

    bars = [{'x': round(LEFT + index * slot + (slot - width) / 2, 1), 'y': y(total), 'width': width,
             'height': round(y(0) - y(total), 1), 'met': total >= 150,
             'title': f'Week of {start.strftime("%b %-d")}: {fmt(total)} minutes'}
            for index, (start, total) in enumerate(totals.items())]
    x_ticks = [{'x': round(LEFT + index * slot + slot / 2, 1), 'label': starts[index].strftime('%b %-d'),
                'anchor': 'start' if index == 0 else 'end' if index == weeks - 1 else 'middle'}
               for index in (0, weeks // 2, weeks - 1)]
    return {'width': WIDTH, 'height': HEIGHT, 'left': LEFT, 'right': WIDTH - RIGHT, 'top': TOP, 'bottom': TOP + plot_h,
            'bars': bars, 'y_ticks': [{'y': y(value), 'label': fmt(value)} for value in range(0, int(top) + 1, step)],
            'x_ticks': x_ticks, 'guide': y(150)}


def workout_totals(workouts):
    totals = defaultdict(lambda: {'count': 0, 'minutes': 0.0, 'km': 0.0})
    for workout in workouts:
        entry = totals[workout.activity]
        entry['count'] += 1
        entry['minutes'] += workout.minutes or 0
        entry['km'] += workout.distance_km or 0
    return sorted(totals.items(), key=lambda item: -item[1]['minutes'])


def overview_fallback(notes):
    if not notes:
        return 'There is not enough recent data for a summary yet. Import a newer export to see trends.'
    return ' '.join(note['text'] for note in notes) + ' This is informational only; talk with your clinician about any concerns.'


def pace_text(minutes, km, unit):
    if not minutes or not km:
        return None
    per = minutes / (km / 1.609344 if unit == 'mi' else km)
    whole = int(per)
    seconds = round((per - whole) * 60)
    if seconds == 60:
        whole, seconds = whole + 1, 0
    return f'{whole}:{seconds:02d} /{unit}'


# ---------- Provider health records (clinical-records/*.json, FHIR DSTU2 or R4) ----------

CLINICAL_FOLDER = 'apple_health_records'
CLINICAL_SECTIONS = {
    'AllergyIntolerance': 'Allergies', 'Condition': 'Conditions', 'MedicationRequest': 'Medications',
    'MedicationOrder': 'Medications', 'MedicationStatement': 'Medications', 'MedicationDispense': 'Medications',
    'Observation': 'Lab results and vital signs', 'DiagnosticReport': 'Reports', 'Immunization': 'Immunizations',
    'Procedure': 'Procedures', 'Encounter': 'Visits', 'DocumentReference': 'Documents', 'CarePlan': 'Care plans',
    'Goal': 'Goals', 'Coverage': 'Coverage',
}
SKIPPED_RESOURCES = {'Patient', 'Practitioner', 'Organization', 'Location', 'PractitionerRole', 'Provenance', 'Device'}
MAX_CLINICAL_FILE = 8 * 1024 ** 2
MAX_CLINICAL_RECORDS = 50000
PART_CHARACTERS = 40000     # the analyzer reads up to 48,000 characters of a text file
TAGS = re.compile(r'<[^>]+>')


def concept(node):
    if isinstance(node, list):
        return '; '.join(filter(None, (concept(item) for item in node)))
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ''
    if node.get('text'):
        return str(node['text'])
    for coding in node.get('coding') or []:
        if isinstance(coding, dict) and (coding.get('display') or coding.get('code')):
            return str(coding.get('display') or coding.get('code'))
    return str(node.get('display') or '')


def quantity(node):
    if not isinstance(node, dict) or node.get('value') is None:
        return ''
    value = node['value']
    value = fmt(value, 2) if isinstance(value, float) else str(value)
    return f'{node.get("comparator", "")}{value} {node.get("unit") or node.get("code") or ""}'.strip()


def observed_value(node):
    for key in ('valueQuantity', 'valueString', 'valueCodeableConcept', 'valueBoolean', 'valueInteger', 'valueRatio',
                'valueDateTime'):
        if key in node:
            value = node[key]
            if key == 'valueQuantity':
                return quantity(value)
            if key == 'valueRatio' and isinstance(value, dict):
                return f'{quantity(value.get("numerator"))}/{quantity(value.get("denominator"))}'
            return concept(value) if isinstance(value, (dict, list)) else str(value)
    return ''


def when(node, *keys):
    for key in keys:
        value = node.get(key)
        if isinstance(value, dict):
            value = value.get('start') or value.get('end')
        if isinstance(value, str) and len(value) >= 4:
            return value[:10]
    return ''


def narrative(node):
    div = (node.get('text') or {}).get('div') if isinstance(node.get('text'), dict) else ''
    return re.sub(r'\s+', ' ', TAGS.sub(' ', div or '')).strip()[:600]


def describe_resource(resource):
    """One readable line for a FHIR resource, or None for administrative ones. Returns (date, section, text)."""
    kind = resource.get('resourceType', '')
    if kind in SKIPPED_RESOURCES or not kind:
        return None
    section = CLINICAL_SECTIONS.get(kind, 'Other records')
    status = concept(resource.get('clinicalStatus') or resource.get('status') or '')
    if kind == 'Observation':
        date_text = when(resource, 'effectiveDateTime', 'effectivePeriod', 'issued')
        parts = [concept(resource.get('code')) or 'Observation']
        value = observed_value(resource)
        components = [f'{concept(item.get("code"))} {observed_value(item)}'.strip()
                      for item in resource.get('component') or [] if isinstance(item, dict)]
        if value:
            parts.append(value)
        if components:
            parts.append(', '.join(components))
        flag = concept(resource.get('interpretation'))
        if flag:
            parts.append(f'({flag})')
        ranges = resource.get('referenceRange') or []
        if ranges and isinstance(ranges[0], dict):
            low, high = quantity(ranges[0].get('low')), quantity(ranges[0].get('high'))
            reference = ranges[0].get('text') or (f'{low} to {high}' if low and high else low or high)
            if reference:
                parts.append(f'[reference {reference}]')
        text = ' '.join(parts)
    elif kind == 'Condition':
        date_text = when(resource, 'onsetDateTime', 'onsetPeriod', 'recordedDate', 'dateRecorded', 'assertedDate')
        text = f'{concept(resource.get("code")) or "Condition"}' + (f' ({status})' if status else '')
    elif kind in ('MedicationRequest', 'MedicationOrder', 'MedicationStatement', 'MedicationDispense'):
        date_text = when(resource, 'authoredOn', 'dateWritten', 'effectiveDateTime', 'effectivePeriod', 'dateAsserted',
                         'whenHandedOver')
        name = concept(resource.get('medicationCodeableConcept')) or \
            (resource.get('medicationReference') or {}).get('display', '') or 'Medication'
        dosage = resource.get('dosageInstruction') or resource.get('dosage') or []
        dose = dosage[0].get('text', '') if dosage and isinstance(dosage[0], dict) else ''
        text = name + (f', {dose}' if dose else '') + (f' ({status})' if status else '')
    elif kind == 'AllergyIntolerance':
        date_text = when(resource, 'recordedDate', 'onsetDateTime', 'onset', 'recordedDate')
        substance = concept(resource.get('code') or resource.get('substance')) or 'Allergy'
        reactions = [concept(manifestation) for reaction in resource.get('reaction') or [] if isinstance(reaction, dict)
                     for manifestation in [reaction.get('manifestation')]]
        text = f'Allergy: {substance}' + (f', reaction {", ".join(filter(None, reactions))}' if any(reactions) else '') + \
            (f' ({status})' if status else '')
    elif kind == 'Immunization':
        date_text = when(resource, 'occurrenceDateTime', 'date')
        text = concept(resource.get('vaccineCode')) or 'Immunization'
    elif kind == 'Procedure':
        date_text = when(resource, 'performedDateTime', 'performedPeriod')
        text = concept(resource.get('code')) or 'Procedure'
    elif kind == 'DiagnosticReport':
        date_text = when(resource, 'effectiveDateTime', 'effectivePeriod', 'issued')
        results = ', '.join(item.get('display', '') for item in resource.get('result') or [] if isinstance(item, dict)
                            and item.get('display'))
        text = (concept(resource.get('code')) or 'Report') + (f': {resource["conclusion"]}' if resource.get('conclusion') else '') + \
            (f' (results: {results})' if results else '')
        if not resource.get('conclusion') and narrative(resource):
            text += f'. {narrative(resource)}'
    else:
        date_text = when(resource, 'effectiveDateTime', 'date', 'period', 'created', 'authoredOn', 'issued')
        text = concept(resource.get('code') or resource.get('type')) or narrative(resource) or kind
    return date_text, section, re.sub(r'\s+', ' ', text).strip()


def clinical_documents(entries, exported=None):
    """Group readable lines into one text file per year (split when long), so each file carries one period of care."""
    by_year = defaultdict(list)
    for date_text, section, text, source in entries:
        by_year[date_text[:4] if date_text[:4].isdigit() else 'undated'].append((date_text, section, text, source))
    documents = []
    for year in sorted(by_year):
        rows = sorted(set(by_year[year]), key=lambda row: (row[1], row[0], row[2]))
        dates = sorted(row[0] for row in rows if row[0])
        sources = sorted({row[3] for row in rows if row[3]})
        header = [f'Health records from providers, {year if year != "undated" else "without dates"}',
                  'Imported from the Apple Health export (clinical records shared by health systems).']
        if sources:
            header.append('Source: ' + ', '.join(sources))
        if dates:
            header.append(f'Dates: {dates[0]} to {dates[-1]}')
        parts, lines, section, size = [], [], None, 0
        for date_text, row_section, text, _ in rows:
            if row_section != section:
                line = f'\n{row_section}'
                section = row_section
            else:
                line = None
            entry = f'- {date_text or "date unknown"}: {text}'
            added = len(entry) + (len(line) if line else 0) + 2
            if lines and size + added > PART_CHARACTERS:
                parts.append(lines)
                lines, size = [f'\n{row_section} (continued)'], 0
                line = None
            if line:
                lines.append(line)
            lines.append(entry)
            size += added
        if lines:
            parts.append(lines)
        for index, body in enumerate(parts, start=1):
            suffix = f'_part{index}' if len(parts) > 1 else ''
            title = header[0] + (f' (part {index} of {len(parts)})' if len(parts) > 1 else '')
            text = '\n'.join([title, *header[1:], '', *body]).strip() + '\n'
            documents.append({'name': f'{CLINICAL_FOLDER}/provider_records_{year}{suffix}.txt', 'text': text})
    return documents


def read_clinical(archive, sources):
    """Readable entries from clinical-records/*.json in the zip. sources maps file name -> health system."""
    entries = []
    members = [info for info in archive.infolist() if 'clinical-records/' in info.filename
               and info.filename.lower().endswith('.json') and 0 < info.file_size <= MAX_CLINICAL_FILE][:MAX_CLINICAL_RECORDS]
    for info in members:
        try:
            with archive.open(info) as stream:
                resource = json.load(stream)
        except (ValueError, OSError, zipfile.BadZipFile):
            continue
        resources = [entry.get('resource') for entry in resource.get('entry') or [] if isinstance(entry, dict)] \
            if isinstance(resource, dict) and resource.get('resourceType') == 'Bundle' else [resource]
        source = sources.get(info.filename.rsplit('/', 1)[-1], '')
        for item in resources:
            if isinstance(item, dict):
                described = describe_resource(item)
                if described and described[2]:
                    entries.append((*described, source))
    return entries
