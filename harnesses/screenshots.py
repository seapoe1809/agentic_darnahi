"""Take every README screenshot (records, Darnabot, notes, health modules, sharing, settings) from a throwaway instance.

Uses only the synthetic files in harnesses/samples, never the real data/, and deletes the instance after.

    .venv/bin/python harnesses/screenshots.py OUTPUT_DIR
"""
import argparse
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

from apple_health_sample import build as build_apple_health
from e2e_check import EXPECTED, PASSWORD, SAMPLES, Instance, Session, chromium_path, free_port, wait_for_analysis
from fitbit_sample import build as build_fitbit

PHONE = {'viewport': {'width': 390, 'height': 844}, 'device_scale_factor': 2, 'is_mobile': True, 'has_touch': True}
DESKTOP = {'viewport': {'width': 1280, 'height': 860}}
MODULES = ('Immunization_Tracker', 'Weight_Tracker', 'Ibs_Module', 'Anxiety_Module', 'Strep_Module', 'Applehealth', 'Fitbit')
HISTORY = 'Type 2 diabetes since 2019. Hypertension. Allergy: penicillin (rash).'


def seed(instance):
    admin = Session(instance)
    admin.login()
    names = sorted(EXPECTED)
    sent = admin.post('/upload', data={'Type': 'HL_File'}, files=[('File', (n, (SAMPLES / n).read_bytes())) for n in names])
    assert sent.status_code == 303, 'The samples did not upload.'
    for module in MODULES:
        admin.post('/execute_script', data={'module': module}, page=f'/install?app_name_file={module}')
    form = admin.client.get('/chart?edit=1').text

    def revision(text):
        return re.search(r'name="chart_revision" value="([^"]*)"', text).group(1)

    admin.post('/chart', page='/chart?edit=1', data={
        re.search(r'Date of birth <input name="([^"]+)"', form).group(1): '1960-05-01',
        re.search(r'Biological sex\s*<select name="([^"]+)"', form).group(1): '0',
        'history_past': HISTORY, 'add_medication': 'new', 'chart_revision': revision(form)})
    form = admin.client.get('/chart?edit=1').text
    medicine = {re.search(label + r' <input name="([^"]+)"', form).group(1): value for label, value in
                (('Medication', 'Metformin'), ('Strength', '500 mg'), ('Instructions', 'Twice a day with meals'))}
    admin.post('/chart', page='/chart?edit=1', data={**medicine, 'history_past': HISTORY, 'chart_revision': revision(form)})
    for title, body, day, clock, category in (
            ('Evening cramps', 'Cramps two hours after dinner, settled by 21:00.', '2026-12-02', '21:00', 'ibs_notes'),
            ('Bloating after lunch', 'Bloated after onion soup. Better after a walk.', '2026-12-05', '14:10', 'ibs_notes'),
            ('Sinus symptoms', 'Facial pressure and congestion for 5 days.', '2026-12-01', '09:30', 'general')):
        admin.post('/notes/new', data={'title': title, 'body': body, 'date': day, 'time': clock, 'category': category,
                                       'action': 'save'})
    for vaccine, kind, key, day in (('Influenza vaccine', 'immunization', 'flu', '2026-10-14'),
                                    ('Breast screening', 'wellness', 'mammogram', '2026-06-03')):
        admin.post('/modules/immunization', data={'action': 'done', 'vaccine': vaccine, 'kind': kind, 'given': day,
                                                  'recommendation': key})
    admin.post('/specialties/ibs', data={'action': 'enable'})
    seed_modules(admin, instance)
    wait_for_analysis(instance, names, 600)


def seed_modules(admin, instance):
    """Fill the trackers with two to four weeks of made-up entries."""
    today = datetime.now().replace(minute=0, second=0, microsecond=0)

    def add(path, days, hour, **data):
        """Save one entry; skips times later today, which have not happened yet."""
        taken = (today - timedelta(days=days)).replace(hour=hour)
        if taken <= datetime.now():
            saved = admin.post(f'/modules/{path}', data={'taken': taken.isoformat(timespec='minutes'), **data})
            assert saved.status_code == 303, f'{path} did not save {data} ({saved.status_code}).'

    pressures = ((150, 95), (147, 93), (148, 92), (143, 91), (145, 92), (140, 88), (141, 90), (137, 87), (138, 86),
                 (134, 86), (135, 85), (131, 84), (132, 84))
    for index, (high, low) in enumerate(pressures):
        add('measurements?kind=bp', 1 + 2 * (len(pressures) - 1 - index), 8, action='add', value=high, value2=low)
    for index, value in enumerate((128, 141, 119, 134, 126, 112, 131, 122, 108, 125, 117, 121)):
        add('measurements?kind=glucose', 1 + 2 * (11 - index), 7, action='add', value=value, unit='mg/dL', context='fasting')
    admin.post('/modules/measurements?kind=glucose', data={'action': 'diabetes', 'diabetic': '1'})
    for index in range(6):
        add('measurements?kind=weight', 1 + 5 * (5 - index), 7, action='add', value=round(79 - index * .4, 1), unit='kg')
    admin.post('/modules/measurements?kind=weight', data={'action': 'height', 'height': '175', 'height_unit': 'cm'})

    lunches = ('Garlic bread and onion soup', 'Rice, chicken and carrots', 'Salmon with potatoes', 'Hummus and wheat bread')
    for day in range(1, 8):
        rich = day % 4 in (0, 3)
        add('ibs?tab=food', day, 8, action='food', meal='breakfast', food='Eggs and oats')
        add('ibs?tab=food', day, 12, action='food', meal='lunch', food=lunches[day % 4])
        add('ibs?tab=food', day, 19, action='food', meal='dinner', food='Pasta with garlic sauce' if day == 5 else 'Rice and firm tofu')
        add('ibs?tab=symptoms', day, 18, action='symptom', bristol='6' if rich else '4',
            symptoms=['bloating', 'cramping'] if rich else [], severity='6' if rich else '1')
    for day, stool in ((9, '3'), (11, '4'), (13, '2'), (16, '3'), (19, '5')):
        add('ibs?tab=symptoms', day, 18, action='symptom', bristol=stool, symptoms=[], severity='2')

    triggers = ('work email', 'crowded store', 'poor sleep', 'phone call')
    for index, (before, after) in enumerate(((70, 40), (60, 40), (70, 50), (50, 30), (60, 30), (40, 20), (50, 20), (40, 20), (30, 10))):
        add('anxiety?tab=track', 1 + 2 * (8 - index), 17, action='suds', suds=before, suds_after=after,
            trigger=triggers[index % 4], helpers=['breathing'])
    for days, hour, celsius, pain, dose in ((5, 9, 39.0, 8, ''), (5, 19, 38.8, 8, '1'), (4, 9, 38.5, 7, '1'), (4, 19, 38.2, 6, '1'),
                                            (3, 9, 37.8, 5, '1'), (3, 19, 37.6, 4, '1'), (2, 9, 37.2, 3, '1'), (1, 9, 36.9, 2, '1')):
        add('strep?tab=track', days, hour, action='log', temp=celsius, unit='C', pain=pain, symptoms=['sore_throat'],
            test='positive' if days == 5 and hour == 19 else '', **({'antibiotic': dose} if dose else {}))

    for module, table, build in (('applehealth', 'apple_health_import', build_apple_health), ('fitbit', 'fitbit_import', build_fitbit)):
        sample = instance.root / f'{module}.zip'
        # Ends yesterday, so the last day is complete whatever time this runs.
        build(sample, days=60, end=today.date() - timedelta(days=1), vary=True)
        page = f'/modules/{module}?tab=import'
        with sample.open('rb') as handle:
            admin.post(page, data={'action': 'upload', 'routes': '1'}, files={'export': (sample.name, handle, 'application/zip')}, page=page)
        deadline = time.monotonic() + 180
        while (state := instance.query(f'SELECT state, message FROM {table}')[0])[0] != 'ready':
            assert state[0] != 'failed' and time.monotonic() < deadline, f'The {module} import did not finish: {state}'
            time.sleep(1)


def capture(instance, out):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chromium_path())

        def signed_in(options):
            page = browser.new_context(**options).new_page()
            page.goto(instance.base + '/login')
            page.fill('input[name=username]', 'ADMIN')
            page.fill('input[name=password]', PASSWORD)
            page.press('input[name=password]', 'Enter')
            page.wait_for_url(instance.base + '/')
            return page

        def shot(page, name, path=None, top=None):
            """Open a path, optionally scroll an element to the top, and save the visible screen."""
            if path:
                page.goto(instance.base + path)
            page.wait_for_load_state('networkidle')
            if top:
                page.evaluate('([s]) => window.scrollBy(0, document.querySelector(s).getBoundingClientRect().top - 16)', [top])
            page.wait_for_timeout(400)
            page.screenshot(path=str(out / f'{name}.png'))
            print(name, flush=True)

        def ask(page, question, attachment=None):
            page.goto(instance.base + '/ask')
            page.fill('.composer textarea', question)
            if attachment:
                page.set_input_files('.composer input[type=file]', str(SAMPLES / attachment))
            page.click('.composer button.primary', no_wait_after=True)
            page.wait_for_function('n => document.querySelectorAll(".conversation > li").length > n',
                                   arg=page.locator('.conversation > li').count(), timeout=120_000)

        login = browser.new_context(**DESKTOP).new_page()
        login.goto(instance.base + '/login')
        shot(login, 'login')
        phone, desk = signed_in(PHONE), signed_in(DESKTOP)
        for name, path in (('home', '/'), ('records', '/summary/'), ('upload', '/upload'), ('chart', '/chart'),
                           ('modules', '/pi'), ('specialties', '/specialties'), ('settings', '/settings'), ('share', '/share')):
            shot(desk, name, path)
        for name, path, top in (
                ('home-mobile', '/', None), ('chart-mobile', '/chart', None), ('upload-mobile', '/upload', None),
                ('records-mobile', '/summary/', '#results-title'), ('record-view-mobile', '/summary/lab_results_2026-11-03.pdf', None),
                ('record-search-mobile', '/summary/?search=amoxicillin', '.search'),
                ('handwriting-mobile', '/summary/handwritten_prescription.jpg', '.section'),
                ('note-mobile', '/notes/new', None), ('wellness-mobile', '/modules/immunization', None),
                ('settings-mobile', '/settings', None), ('backup-mobile', '/settings', '#backup'),
                ('record-delete-mobile', '/summary/chest_xray_report_2026-10-28.txt', '.text-preview')):
            shot(phone, name, path, top)

        phone.goto(instance.base + '/settings')
        phone.evaluate("() => scrollBy(0, document.querySelector('#restore').getBoundingClientRect().bottom - innerHeight + 80)")
        shot(phone, 'restore-mobile')

        phone.goto(instance.base + '/notes/new')
        phone.fill('[name=title]', 'Fever and chills')
        phone.fill('[name=body]', 'Temperature 38.4 C at 08:00 with chills since last night. No cough. Paracetamol helped.')
        phone.click('[value=draft]', no_wait_after=True)
        phone.wait_for_selector('[name=draft]', timeout=120_000)
        shot(phone, 'note-draft-mobile', top='#local-draft-heading')

        phone.goto(instance.base + '/specialties/ibs')
        phone.click('[value=review]')
        phone.click('[value=summarize]', no_wait_after=True)
        phone.wait_for_selector('.panel h3', timeout=120_000)
        shot(phone, 'specialty-mobile', top='#approved-entries')

        phone.goto(instance.base + '/share')
        for name in ('lab_results_2026-11-03.pdf', 'handwritten_prescription.jpg'):
            phone.check(f'[value="{name}"]')
        phone.click('[value=review]')
        shot(phone, 'share-review-mobile')

        shot(phone, 'ask-mobile', '/ask')
        for name, question, attachment in (
                ('ask-lab-mobile', 'What was my hemoglobin A1c in my lab results?', None),
                ('ask-safety-mobile', 'Do my records show a conflict between my allergies and any prescribed medication?', None),
                ('ask-photo-mobile', 'Which medication is prescribed in this attached photo?', 'handwritten_prescription.jpg')):
            ask(phone, question, attachment)
            shot(phone, name, top='.conversation > li:last-child')
        # The passages behind an answer: the files it cited, and the others it looked at.
        ask(phone, 'What was my hemoglobin A1c in my lab results?')
        phone.evaluate("document.querySelectorAll('.conversation > li:last-child details').forEach(d => d.open = true)")
        shot(phone, 'rag-sources-mobile', top='.conversation > li:last-child')
        capture_modules(phone, shot)
        ask(desk, 'What was my hemoglobin A1c in my lab results?')
        shot(desk, 'ask', top='h1')

        dark = signed_in({**PHONE, 'color_scheme': 'dark'})
        shot(dark, 'dark-mobile', '/')
        browser.close()


def capture_modules(phone, shot):
    def submit(button, result):
        phone.click(button, no_wait_after=True)
        phone.wait_for_selector(result, timeout=120_000)

    for name, path in (('bp', 'measurements?kind=bp'), ('glucose', 'measurements?kind=glucose'), ('ibs-food', 'ibs?tab=food&range=7d'),
                       ('ibs-symptoms', 'ibs?tab=symptoms'), ('anxiety', 'anxiety?tab=track'), ('strep-diary', 'strep?tab=track'),
                       ('applehealth', 'applehealth'), ('applehealth-sleep', 'applehealth?tab=sleep'),
                       ('fitbit-activity', 'fitbit?tab=activity'), ('fitbit-heart', 'fitbit?tab=heart'), ('fitbit-sleep', 'fitbit?tab=sleep')):
        shot(phone, f'{name}-mobile', f'/modules/{path}')
    phone.goto(phone.url.split('/modules')[0] + '/modules/applehealth?tab=workouts')
    phone.goto(phone.locator('a[href*="workout="]').first.evaluate('a => a.href'))
    shot(phone, 'applehealth-workout-mobile')

    base = phone.url.split('/modules')[0] + '/modules/'
    phone.goto(base + 'ibs?tab=symptoms')
    phone.click('.add-reading > summary')
    shot(phone, 'ibs-add-mobile')
    phone.goto(base + 'ibs?tab=checker')
    phone.fill('[name=question]', 'Can I eat garlic bread or hummus?')
    submit('#coach button.primary', '.coach-reply')
    shot(phone, 'ibs-checker-mobile', top='#coach')
    phone.goto(base + 'measurements?kind=weight')
    for day in ('Monday', 'Thursday', 'Saturday'):
        phone.locator(f'[name=days][value={day}]').check(force=True)
    phone.fill('#coach [name=note]', 'sore knees')
    submit('#coach button.primary', '.coach-reply')
    shot(phone, 'weight-coach-mobile', top='.coach-reply')
    phone.goto(base + 'anxiety?tab=gad7')
    for index, score in enumerate((2, 2, 1, 2, 1, 1, 1)):
        phone.select_option(f'[name=q{index}]', str(score))
    submit('button.primary', '#gad-result')
    shot(phone, 'gad7-mobile', top='#gad-result')
    shot(phone, 'anxiety-tools-mobile', '/modules/anxiety?tab=tools', '#box-title')
    phone.goto(base + 'strep?tab=check')
    phone.locator('[name=age][value="15-44"]').check(force=True)
    for sign in ('fever', 'exudate', 'nodes', 'no_cough'):
        phone.locator(f'[name=criteria][value={sign}]').check(force=True)
    submit('button.primary', '#result')
    shot(phone, 'strep-mobile', top='#result')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    instance = Instance(free_port(3103))
    instance.env['DARNAHI_LAN_IP'] = '192.0.2.10'  # keeps this computer's address out of the QR codes
    try:
        instance.start()
        seed(instance)
        capture(instance, args.output.resolve())
    finally:
        instance.stop()


if __name__ == '__main__':
    sys.exit(main())
