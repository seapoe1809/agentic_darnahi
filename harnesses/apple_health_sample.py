"""Build a synthetic Apple Health export.zip shaped like a real one (DTD preamble, iPhone + Watch steps,
sleep stages, a workout with WorkoutStatistics and a linked GPX route, Activity rings, a CDA decoy).

    .venv/bin/python harnesses/apple_health_sample.py OUT.zip [--days 30] [--heart-per-day 20] [--vary]

--vary adds seeded day-to-day variation and a run every few days, for screenshots; checks use the fixed values.

The last day is `end` (default today). Values are fixed so checks can assert exact numbers:
each day the Watch counts 8,000 steps and the iPhone 6,000 (Health shows ~8,000, not 14,000), weight is
154.3 lb, blood oxygen 0.97 (97%), and each night has 60 min deep, 240 core, 90 REM, and 20 awake.
Provider records (clinical-records/*.json) hold an HbA1c of 7.2 % on 2025-06-10, a penicillin allergy,
type 2 diabetes, metformin (DSTU2 MedicationOrder), a flu shot, and a Patient resource that must be skipped.
"""

CLINICAL = {
    'Observation-a1c.json': {'resourceType': 'Observation', 'id': 'a1c', 'status': 'final',
                             'code': {'coding': [{'system': 'http://loinc.org', 'code': '4548-4', 'display': 'Hemoglobin A1c'}]},
                             'effectiveDateTime': '2025-06-10T08:30:00-05:00',
                             'valueQuantity': {'value': 7.2, 'unit': '%'},
                             'interpretation': [{'text': 'High'}],
                             'referenceRange': [{'low': {'value': 4.0, 'unit': '%'}, 'high': {'value': 5.6, 'unit': '%'}}]},
    'Observation-bp.json': {'resourceType': 'Observation', 'id': 'bp', 'status': 'final', 'code': {'text': 'Blood pressure'},
                            'effectiveDateTime': '2024-02-01T09:00:00-05:00',
                            'component': [{'code': {'text': 'Systolic'}, 'valueQuantity': {'value': 142, 'unit': 'mmHg'}},
                                          {'code': {'text': 'Diastolic'}, 'valueQuantity': {'value': 91, 'unit': 'mmHg'}}]},
    'AllergyIntolerance-pcn.json': {'resourceType': 'AllergyIntolerance', 'id': 'pcn', 'recordedDate': '2019-04-02',
                                    'code': {'text': 'Penicillin'}, 'clinicalStatus': {'coding': [{'code': 'active'}]},
                                    'reaction': [{'manifestation': [{'text': 'Hives'}]}]},
    'Condition-dm.json': {'resourceType': 'Condition', 'id': 'dm', 'code': {'text': 'Type 2 diabetes mellitus'},
                          'onsetDateTime': '2021-09-15', 'clinicalStatus': {'text': 'Active'}},
    'MedicationOrder-met.json': {'resourceType': 'MedicationOrder', 'id': 'met', 'dateWritten': '2025-06-12',
                                 'medicationCodeableConcept': {'text': 'Metformin 500 MG Oral Tablet'}, 'status': 'active',
                                 'dosageInstruction': [{'text': 'Take 1 tablet twice daily with meals'}]},
    'Bundle-imm.json': {'resourceType': 'Bundle', 'type': 'collection', 'entry': [
        {'resource': {'resourceType': 'Immunization', 'id': 'flu', 'vaccineCode': {'text': 'Influenza vaccine'},
                      'occurrenceDateTime': '2025-10-01'}}]},
    'Patient-me.json': {'resourceType': 'Patient', 'id': 'me', 'name': [{'text': 'Synthetic Person'}],
                        'identifier': [{'value': 'MRN-000-SECRET'}]},
}
import argparse
import json
import math
import random
import zipfile
from datetime import date, datetime, timedelta

PREAMBLE = '''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE HealthData [
<!ELEMENT HealthData (ExportDate,Me,(Record|Correlation|Workout|ActivitySummary|ClinicalRecord)*)>
<!ATTLIST HealthData locale CDATA #REQUIRED>
]>
'''


def stamp(moment):
    return moment.strftime('%Y-%m-%d %H:%M:%S -0500')


def record(kind, moment, value, unit, source='Apple Watch', minutes=1):
    unit_attr = f' unit="{unit}"' if unit else ''
    return (f'<Record type="{kind}" sourceName="{source}" sourceVersion="10.0"{unit_attr} '
            f'creationDate="{stamp(moment)}" startDate="{stamp(moment)}" endDate="{stamp(moment + timedelta(minutes=minutes))}" '
            f'value="{value}"/>\n')


def gpx(start_utc, points=120, shape=0):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1"><trk><name>Route</name><trkseg>']
    for index in range(points):
        angle = index / points * 2 * math.pi
        wobble = 1 + (.25 * math.sin(3 * angle + shape) + .12 * math.cos(5 * angle + 2 * shape) if shape else 0)
        lat, lon = 40.0 + .004 * wobble * math.sin(angle), -75.0 + .005 * wobble * math.cos(angle) * (1 + .3 * (shape % 3))
        moment = (start_utc + timedelta(seconds=15 * index)).strftime('%Y-%m-%dT%H:%M:%SZ')
        lines.append(f'<trkpt lon="{lon:.6f}" lat="{lat:.6f}"><ele>10.0</ele><time>{moment}</time></trkpt>')
    lines.append('</trkseg></trk></gpx>\n')
    return ''.join(lines)


def build(path, days=30, heart_per_day=20, end=None, vary=False):
    end = end or date.today()
    rng = random.Random(7)

    def v(base, spread, digits=0):
        return base if not vary else round(base + rng.uniform(-spread, spread), digits)

    first = end - timedelta(days=days - 1)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        with archive.open('apple_health_export/export.xml', 'w') as raw:
            write = lambda text: raw.write(text.encode())
            write(PREAMBLE)
            write('<HealthData locale="en_US">\n<ExportDate value="2026-12-01 08:00:00 -0500"/>\n<Me HKCharacteristicTypeIdentifierBiologicalSex="HKBiologicalSexNotSet"/>\n')
            for offset in range(days):
                day = first + timedelta(days=offset)
                morning = datetime.combine(day, datetime.min.time()) + timedelta(hours=9)
                for hour in range(8):
                    watch = v(1000, 650)
                    write(record('HKQuantityTypeIdentifierStepCount', morning + timedelta(hours=hour), watch, 'count'))
                    write(record('HKQuantityTypeIdentifierStepCount', morning + timedelta(hours=hour, minutes=5), round(watch * .75), 'count', 'iPhone'))
                for index in range(heart_per_day):
                    write(record('HKQuantityTypeIdentifierHeartRate', morning + timedelta(minutes=37 * index),
                                 60 + index % 20 if not vary else rng.randint(58, 96), 'count/min'))
                write(record('HKQuantityTypeIdentifierRestingHeartRate', morning, 58 if not vary else round(59 - offset / 15 + rng.uniform(-2, 2)), 'count/min'))
                write(record('HKQuantityTypeIdentifierAppleExerciseTime', morning, v(25, 20), 'min'))
                write(record('HKQuantityTypeIdentifierActiveEnergyBurned', morning, v(450, 180), 'kcal'))
                write(record('HKQuantityTypeIdentifierBodyMass', morning, 154.3 if not vary else round(158 - offset * .06 + rng.uniform(-.5, .5), 1), 'lb', 'Health'))
                write(record('HKQuantityTypeIdentifierOxygenSaturation', morning, v(0.97, .012, 3), '%'))
                write(record('HKCategoryTypeIdentifierAppleStandHour', morning, 'HKCategoryValueAppleStandHourStood', ''))
                # Blood pressure arrives as a correlation that wraps two records.
                write(f'<Correlation type="HKCorrelationTypeIdentifierBloodPressure" sourceName="Omron" startDate="{stamp(morning)}" endDate="{stamp(morning)}">\n')
                write(record('HKQuantityTypeIdentifierBloodPressureSystolic', morning, v(118, 8), 'mmHg', 'Omron'))
                write(record('HKQuantityTypeIdentifierBloodPressureDiastolic', morning, v(76, 5), 'mmHg', 'Omron'))
                write('</Correlation>\n')
                bed = datetime.combine(day, datetime.min.time()) - timedelta(hours=1, minutes=v(0, 50))  # ~11 PM the evening before
                for stage, minutes in (('AsleepCore', v(120, 30)), ('AsleepDeep', v(60, 20)), ('AsleepREM', v(90, 30)),
                                       ('Awake', v(20, 12)), ('AsleepCore', v(120, 40))):
                    write(record('HKCategoryTypeIdentifierSleepAnalysis', bed, f'HKCategoryValueSleepAnalysis{stage}', '', minutes=minutes))
                    bed += timedelta(minutes=minutes)
                write(f'<ActivitySummary dateComponents="{day.isoformat()}" activeEnergyBurned="450" activeEnergyBurnedGoal="400" '
                      'activeEnergyBurnedUnit="kcal" appleExerciseTime="25" appleExerciseTimeGoal="30" appleStandHours="10" appleStandHoursGoal="12"/>\n')
            routes = []
            for back in (range(0, days, 3) if vary else (0,)):
                run = datetime.combine(end - timedelta(days=back), datetime.min.time()) + timedelta(hours=7)
                route = f'route_{run.date().isoformat()}_7.00am.gpx'
                minutes, miles = (30, 3.1) if not vary else (rng.randint(22, 55), round(rng.uniform(2.2, 5.8), 1))
                kind = 'Running' if not vary or back % 2 == 0 else rng.choice(('Walking', 'Cycling', 'Running'))
                write(f'<Workout workoutActivityType="HKWorkoutActivityType{kind}" duration="{minutes}" durationUnit="min" sourceName="Apple Watch" '
                      f'startDate="{stamp(run)}" endDate="{stamp(run + timedelta(minutes=minutes))}">\n'
                      f'<WorkoutStatistics type="HKQuantityTypeIdentifierDistanceWalkingRunning" sum="{miles}" unit="mi"/>\n'
                      f'<WorkoutStatistics type="HKQuantityTypeIdentifierActiveEnergyBurned" sum="{v(320, 120)}" unit="kcal"/>\n'
                      f'<WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" average="{v(148, 15)}" minimum="90" maximum="170" unit="count/min"/>\n'
                      f'<WorkoutRoute sourceName="Apple Watch"><FileReference path="/workout-routes/{route}"/></WorkoutRoute>\n</Workout>\n')
                routes.append((route, run, back + 1 if vary else 0))
            for name in CLINICAL:
                write(f'<ClinicalRecord type="HKClinicalTypeIdentifierLabResultRecord" identifier="{name}" '
                      f'sourceName="Synthetic Health System" fhirVersion="4.0.1" receivedDate="{stamp(run)}" '
                      f'resourceFilePath="/clinical-records/{name}"/>\n')
            write('</HealthData>\n')
        for name, resource in CLINICAL.items():
            archive.writestr(f'apple_health_export/clinical-records/{name}', json.dumps(resource))
        for route, run, shape in routes:
            archive.writestr(f'apple_health_export/workout-routes/{route}', gpx(run + timedelta(hours=5), shape=shape))
        archive.writestr('apple_health_export/export_cda.xml', '<?xml version="1.0"?><ClinicalDocument/>' + ' ' * 10_000_000)
    return path


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('out')
    parser.add_argument('--days', type=int, default=30)
    parser.add_argument('--heart-per-day', type=int, default=20)
    parser.add_argument('--vary', action='store_true')
    args = parser.parse_args()
    build(args.out, args.days, args.heart_per_day, vary=args.vary)
