"""Take the README screenshots of records, Darnabot, sharing and settings from a throwaway instance.

Uses only the synthetic files in harnesses/samples, never the real data/, and deletes the instance after.

    .venv/bin/python harnesses/screenshots.py OUTPUT_DIR
"""
import argparse
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from e2e_check import EXPECTED, PASSWORD, SAMPLES, Instance, Session, chromium_path, free_port, wait_for_analysis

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
    wait_for_analysis(instance, names, 600)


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
                ('settings-mobile', '/settings', None)):
            shot(phone, name, path, top)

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
        ask(desk, 'What was my hemoglobin A1c in my lab results?')
        shot(desk, 'ask', top='h1')

        dark = signed_in({**PHONE, 'color_scheme': 'dark'})
        shot(dark, 'dark-mobile', '/')
        browser.close()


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
