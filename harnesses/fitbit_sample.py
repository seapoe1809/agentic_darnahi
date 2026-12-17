"""Build a synthetic Fitbit Google Takeout zip in the layout Takeout uses.

    .venv/bin/python harnesses/fitbit_sample.py OUT.zip [--days 30] [--vary]

--vary adds seeded day-to-day variation for screenshots; checks use the fixed values below.

Minute files are written in UTC, as Fitbit does; the profile time zone is America/New_York, so the morning walk
at 12:00-12:59 UTC is 7 AM local. Each day: 8,000 steps (6,000 at 7 AM, 2,000 at 5 PM local), resting heart rate
58, HRV 42.5 ms, SpO2 96.4%, breathing 14.8, sleep score 82, 35 Active Zone Minutes, and a night of 60 min deep,
240 light, 90 REM, 20 awake from 11 PM. Weight 154.3 with BMI 22.8 and height 175 cm (so the unit is lb).
"""
import argparse
import json
import random
import zipfile
from datetime import date, datetime, timedelta

ROOT = 'Takeout/Fitbit/'
DATA = ROOT + 'Global Export Data/'


def us(moment):
    return moment.strftime('%m/%d/%y %H:%M:%S')


def build(path, days=30, end=None, vary=False):
    end = end or date.today()
    rng = random.Random(11)

    def v(base, spread, digits=0):
        return base if not vary else round(base + rng.uniform(-spread, spread), digits)

    first = end - timedelta(days=days - 1)
    stamp_days = [first + timedelta(days=offset) for offset in range(days)]
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(ROOT + 'Your Profile/Profile.csv',
                         'id,full_name,height,weight,weight_unit,distance_unit,timezone\n'
                         'ABC123,Synthetic Person,175.0,70.0,POUND,US,America/New_York\n')
        steps, calories, distance, resting, very, fair, light, sedentary = [], [], [], [], [], [], [], []
        sleeps, weights = [], []
        hrv = ['timestamp,rmssd,nremhr,entropy']
        spo2 = ['timestamp,average_value,lower_bound,upper_bound']
        breathing = ['timestamp,daily_respiratory_rate']
        scores = ['sleep_log_entry_id,timestamp,overall_score,composition_score,revitalization_score,duration_score']
        azm = ['date_time,heart_zone_id,total_minutes']
        for day in stamp_days:
            midnight_utc = datetime.combine(day, datetime.min.time())
            beats = []
            weekend = day.weekday() >= 5
            walk_start = 12 * 60 if not vary else rng.choice((11, 12, 12, 13)) * 60 + rng.randint(0, 30) + (60 if weekend else 0)
            walk_end = walk_start + (60 if not vary else rng.randint(25, 75))
            evening = 22 * 60 if not vary else rng.randint(20, 24) * 60
            evening_end = evening + (40 if not vary else rng.randint(10, 60))
            level = 66.0
            for minute in range(10 * 60, 24 * 60 + (5 * 60 if vary else 0), 1):  # 5 AM to 7 PM local (to midnight with --vary)
                moment = midnight_utc + timedelta(minutes=minute, seconds=5)
                if vary:
                    level += rng.uniform(-1.2, 1.2) + (66 - level) * .05
                    bpm = round(level + (45 * min(1, (minute - walk_start) / 8) if walk_start <= minute < walk_end else 0)
                                + (25 if evening <= minute < evening_end else 0))
                else:
                    bpm = 110 if 12 * 60 <= minute < 13 * 60 else 64 + minute % 7
                beats.append({'dateTime': us(moment), 'value': {'bpm': bpm, 'confidence': 2}})
            archive.writestr(f'{DATA}heart_rate-{day.isoformat()}.json',
                             json.dumps(beats, indent=1).replace('":', '" :'))
            for minute in range(24 * 60):
                moment = midnight_utc + timedelta(minutes=minute)
                walking = walk_start <= minute < walk_end or evening <= minute < evening_end
                count = (100 if minute < walk_end else 50) if walking else 0
                if vary and not walking and 11 * 60 <= minute < 26 * 60 and rng.random() < .12:
                    count = rng.randint(5, 60)                # pottering about between walks
                steps.append({'dateTime': us(moment), 'value': str(count)})
                calories.append({'dateTime': us(moment), 'value': '1.5'})
                distance.append({'dateTime': us(moment), 'value': '7000' if walking else '0'})
            daily = us(midnight_utc)
            index = len(resting)
            resting.append({'dateTime': daily, 'value': {'date': day.strftime('%m/%d/%y'),
                                                         'value': 58.0 if not vary else round(60 - index / 20 + rng.uniform(-1.5, 1.5), 1), 'error': 6.1}})
            very.append({'dateTime': daily, 'value': str(v(20, 18))})
            fair.append({'dateTime': daily, 'value': str(v(15, 12))})
            light.append({'dateTime': daily, 'value': str(v(180, 70))})
            sedentary.append({'dateTime': daily, 'value': '700'})
            iso = day.isoformat()
            hrv.append(f'{iso}T00:00:00,{v(42.5, 9, 1)},61.2,2.9')
            spo2.append(f'{iso}T07:00:00,{v(96.4, 1.2, 1)},94.0,98.6')
            breathing.append(f'{iso}T07:00:00,{v(14.8, 1, 1)}')
            scores.append(f'{len(scores)},{iso}T07:00:00,{v(82, 9)},20,20,42')
            azm.append(f'{iso}T07:00,FAT_BURN,20')
            azm.append(f'{iso}T17:00,CARDIO,15')
            late = rng.choice((0, 0, 20, 45, 70)) if vary and day.weekday() in (4, 5) else 0
            bed = datetime.combine(day, datetime.min.time()) - timedelta(hours=1, minutes=v(0, 25) - late)
            plan = (('light', 30), ('deep', 60), ('light', 90), ('rem', 90), ('wake', 20), ('light', 120))
            if vary:  # four or five sleep cycles with shifting stage lengths and brief wakings
                plan = []
                for cycle in range(rng.choice((4, 5, 5))):
                    plan += [('light', rng.randint(15, 45)), ('deep', max(0, rng.randint(40, 70) - 15 * cycle)),
                             ('light', rng.randint(10, 30)), ('rem', rng.randint(10, 20) + 8 * cycle)]
                    if rng.random() < .45:
                        plan.append(('wake', rng.randint(2, 12)))
                plan = [(stage, minutes) for stage, minutes in plan if minutes]
            data, offset, totals = [], bed, {'deep': 0, 'light': 0, 'rem': 0, 'wake': 0}
            for level, minutes in plan:
                data.append({'dateTime': offset.strftime('%Y-%m-%dT%H:%M:%S.000'), 'level': level, 'seconds': minutes * 60})
                offset += timedelta(minutes=minutes)
                totals[level] += minutes
            asleep, in_bed = totals['deep'] + totals['light'] + totals['rem'], sum(totals.values())
            sleeps.append({'logId': int(day.strftime('%Y%m%d')), 'dateOfSleep': iso,
                           'startTime': bed.strftime('%Y-%m-%dT%H:%M:%S.000'), 'endTime': offset.strftime('%Y-%m-%dT%H:%M:%S.000'),
                           'duration': in_bed * 60000, 'minutesToFallAsleep': 0, 'minutesAsleep': asleep, 'minutesAwake': totals['wake'],
                           'timeInBed': in_bed, 'efficiency': round(asleep / in_bed * 100), 'type': 'stages', 'mainSleep': True,
                           'levels': {'summary': {stage: {'count': 1, 'minutes': minutes} for stage, minutes in totals.items()},
                                      'data': data}})
            weights.append({'logId': len(weights) + 1, 'weight': 154.3 if not vary else round(157 - index * .05 + rng.uniform(-.6, .6), 1), 'bmi': 22.8, 'date': day.strftime('%m/%d/%y'),
                            'time': '07:30:00', 'source': 'Aria'})
        month = stamp_days[0].isoformat()
        # Like Takeout: minute files hold about a month each, the daily ones about a year.
        for name, rows, size in (('steps', steps, 1440 * 30), ('calories', calories, 1440 * 30), ('distance', distance, 1440 * 30),
                                 ('resting_heart_rate', resting, 365), ('very_active_minutes', very, 365),
                                 ('moderately_active_minutes', fair, 365), ('lightly_active_minutes', light, 365),
                                 ('sedentary_minutes', sedentary, 365), ('sleep', sleeps, 30), ('weight', weights, 30)):
            for index in range(0, len(rows), size):
                chunk = rows[index:index + size]
                start = (stamp_days[0] + timedelta(days=index // (1440 if size >= 1440 else 1))).isoformat()
                archive.writestr(f'{DATA}{name}-{start}.json', json.dumps(chunk, indent=1).replace('":', '" :'))
        run = datetime.combine(end, datetime.min.time()) + timedelta(hours=7)
        archive.writestr(f'{DATA}exercise-{month}.json', json.dumps([{
            'logId': 1, 'activityName': 'Run', 'averageHeartRate': 148, 'calories': 320, 'duration': 1800000,
            'activeDuration': 1800000, 'steps': 4100, 'startTime': us(run), 'distance': 3.1, 'distanceUnit': 'Mile'}]))
        archive.writestr(ROOT + f'Heart Rate Variability/Daily Heart Rate Variability Summary - {month}.csv', '\n'.join(hrv) + '\n')
        archive.writestr(ROOT + f'Oxygen Saturation (SpO2)/Daily SpO2 - {month}-{end.isoformat()}.csv', '\n'.join(spo2) + '\n')
        archive.writestr(ROOT + f'Sleep/Daily Respiratory Rate Summary - {month}.csv', '\n'.join(breathing) + '\n')
        archive.writestr(ROOT + 'Sleep/sleep_score.csv', '\n'.join(scores) + '\n')
        archive.writestr(ROOT + f'Active Zone Minutes (AZM)/Active Zone Minutes - {month}.csv', '\n'.join(azm) + '\n')
        archive.writestr(ROOT + 'Global Export Data/badge.json', '[]')
    return path


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('out')
    parser.add_argument('--days', type=int, default=30)
    parser.add_argument('--vary', action='store_true')
    args = parser.parse_args()
    build(args.out, args.days, vary=args.vary)
