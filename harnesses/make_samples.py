"""Generate the synthetic health-record samples used by harnesses/e2e_check.py.

Every person, number and identifier here is invented. The samples cover the formats a patient
collects: a text lab PDF, a scanned (image-only) discharge PDF, a C-CDA XML export, a FHIR JSON
bundle, two handwritten notes photographed on a phone, a CSV glucose log, a radiology text report
and a DICOM image. Handwriting uses OFL/Apache fonts passed with --hand-font (not bundled).

    .venv/bin/python harnesses/make_samples.py --hand-font Caveat.ttf --script-font HomemadeApple.ttf
"""
import argparse
import json
import random
import shutil
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

PATIENT = 'Jordan Sample'
DOB = '1968-04-12'
MRN = 'SYN-000142'
OUT = Path(__file__).resolve().parent / 'samples'

LABS = [
    ('Complete blood count', [
        ('WBC', '7.2', '10^3/uL', '4.0-11.0', ''),
        ('Hemoglobin', '12.9', 'g/dL', '13.5-17.5', 'L'),
        ('Platelets', '251', '10^3/uL', '150-400', ''),
    ]),
    ('Comprehensive metabolic panel', [
        ('Glucose, fasting', '148', 'mg/dL', '70-99', 'H'),
        ('Creatinine', '1.31', 'mg/dL', '0.70-1.30', 'H'),
        ('eGFR', '61', 'mL/min/1.73m2', '>60', ''),
        ('Potassium', '4.6', 'mmol/L', '3.5-5.1', ''),
        ('ALT', '38', 'U/L', '7-56', ''),
    ]),
    ('Lipid panel', [
        ('Total cholesterol', '231', 'mg/dL', '<200', 'H'),
        ('LDL cholesterol', '162', 'mg/dL', '<100', 'H'),
        ('HDL cholesterol', '41', 'mg/dL', '>40', ''),
        ('Triglycerides', '190', 'mg/dL', '<150', 'H'),
    ]),
    ('Diabetes monitoring', [
        ('Hemoglobin A1c', '7.8', '%', '<5.7', 'H'),
        ('Urine albumin/creatinine ratio', '42', 'mg/g', '<30', 'H'),
    ]),
]


def lab_pdf(path):
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    y = 54
    page.insert_text((54, y), 'Riverbend Community Laboratory (synthetic)', fontsize=15, fontname='hebo')
    y += 20
    for line in (f'Patient: {PATIENT}    DOB: {DOB}    MRN: {MRN}',
                 'Collected: 2026-11-03 07:42    Reported: 2026-11-03 15:10',
                 'Ordering provider: Dr. Avery Placeholder, Internal Medicine'):
        page.insert_text((54, y), line, fontsize=10)
        y += 14
    y += 10
    for panel, rows in LABS:
        page.insert_text((54, y), panel, fontsize=12, fontname='hebo')
        y += 16
        page.insert_text((54, y), 'Test', fontsize=9, fontname='hebo')
        for x, label in ((260, 'Result'), (330, 'Flag'), (370, 'Units'), (470, 'Reference')):
            page.insert_text((x, y), label, fontsize=9, fontname='hebo')
        y += 13
        for name, value, unit, reference, flag in rows:
            for x, text in ((54, name), (260, value), (330, flag), (370, unit), (470, reference)):
                page.insert_text((x, y), text, fontsize=9)
            y += 13
        y += 10
    page.insert_text((54, y + 6), 'Comment: A1c above goal. LDL above goal for a patient with diabetes. '
                     'Repeat in 3 months.', fontsize=9)
    doc.save(path)


DISCHARGE = f"""MERCY VALLEY HOSPITAL - DISCHARGE SUMMARY (SYNTHETIC)
Patient: {PATIENT}   DOB: {DOB}   MRN: {MRN}
Admitted: 2026-09-14   Discharged: 2026-09-18
Attending: Dr. Morgan Example, Hospital Medicine

Principal diagnosis: Community acquired pneumonia, right lower lobe.
Secondary: Type 2 diabetes mellitus, hypertension.

Hospital course: Presented with fever 39.1 C, cough and shortness of
breath. Chest x-ray showed right lower lobe consolidation. Treated with
ceftriaxone and azithromycin, then oral cefpodoxime. Oxygen weaned to
room air on day 3. Glucose managed with insulin sliding scale.

Discharge medications:
  Cefpodoxime 200 mg by mouth twice daily for 3 more days
  Metformin 500 mg by mouth twice daily
  Lisinopril 10 mg by mouth daily

Allergies: Penicillin (hives).
Follow up: Primary care in 1 week. Repeat chest x-ray in 6 weeks.
"""


def text_image(text, size=(1700, 2200), font_size=34, mono=True):
    image = Image.new('L', size, 250)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype('DejaVuSansMono.ttf' if mono else 'DejaVuSans.ttf', font_size)
    y = 110
    for line in text.splitlines():
        draw.text((110, y), line, fill=25, font=font)
        y += int(font_size * 1.45)
    return image


def scanned_pdf(path):
    random.seed(7)
    page = text_image(DISCHARGE).rotate(0.8, fillcolor=245, resample=Image.BICUBIC)
    noise = Image.effect_noise(page.size, 10).point(lambda value: value // 12)
    page = Image.eval(Image.blend(page, noise.convert('L'), 0.06), lambda value: value).filter(
        ImageFilter.GaussianBlur(0.6))
    staged = path.with_suffix('.jpg')
    page.save(staged, quality=70)
    doc = pymupdf.open()
    sheet = doc.new_page(width=612, height=792)
    sheet.insert_image(sheet.rect, filename=str(staged))
    doc.save(path)
    staged.unlink()


def ccd_xml(path):
    def entry(code, system, name):
        return f'<code code="{code}" codeSystem="{system}" displayName="{name}"/>'

    problems = [('44054006', 'Type 2 diabetes mellitus', '2019-03-01'),
                ('38341003', 'Essential hypertension', '2017-06-10'),
                ('55822004', 'Hyperlipidemia', '2020-01-15')]
    meds = [('860975', 'Metformin 500 MG Oral Tablet', 'Take 1 tablet twice daily with meals'),
            ('314076', 'Lisinopril 10 MG Oral Tablet', 'Take 1 tablet daily'),
            ('617312', 'Atorvastatin 40 MG Oral Tablet', 'Take 1 tablet at bedtime')]
    sections = []
    sections.append('<section><title>Problems</title><text><list>' + ''.join(
        f'<item>{name} (onset {onset})</item>' for _, name, onset in problems) + '</list></text>' + ''.join(
        f'<entry><observation classCode="OBS" moodCode="EVN">{entry(code, "2.16.840.1.113883.6.96", name)}'
        f'<effectiveTime><low value="{onset.replace("-", "")}"/></effectiveTime></observation></entry>'
        for code, name, onset in problems) + '</section>')
    sections.append('<section><title>Medications</title><text><list>' + ''.join(
        f'<item>{name}: {sig}</item>' for _, name, sig in meds) + '</list></text>' + ''.join(
        f'<entry><substanceAdministration classCode="SBADM" moodCode="INT"><consumable><manufacturedProduct>'
        f'<manufacturedMaterial>{entry(code, "2.16.840.1.113883.6.88", name)}</manufacturedMaterial>'
        f'</manufacturedProduct></consumable></substanceAdministration></entry>' for code, name, _ in meds)
        + '</section>')
    sections.append('<section><title>Allergies</title><text><list><item>Penicillin - reaction: hives - '
                    'severity: moderate</item></list></text><entry><observation classCode="OBS" moodCode="EVN">'
                    f'{entry("7980", "2.16.840.1.113883.6.88", "Penicillin G")}</observation></entry></section>')
    sections.append('<section><title>Results</title><text><table><tbody>'
                    '<tr><td>Hemoglobin A1c</td><td>7.8 %</td><td>2026-11-03</td></tr>'
                    '<tr><td>LDL cholesterol</td><td>162 mg/dL</td><td>2026-11-03</td></tr>'
                    '<tr><td>Hemoglobin A1c</td><td>7.1 %</td><td>2026-05-20</td></tr>'
                    '</tbody></table></text></section>')
    body = ''.join(f'<component>{section}</component>' for section in sections)
    path.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<ClinicalDocument xmlns="urn:hl7-org:v3" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <realmCode code="US"/>
  <typeId root="2.16.840.1.113883.1.3" extension="POCD_HD000040"/>
  <templateId root="2.16.840.1.113883.10.20.22.1.2" extension="2015-08-01"/>
  <id root="2.16.840.1.113883.19.5.99999.1" extension="SYN-CCD-0001"/>
  <code code="34133-9" codeSystem="2.16.840.1.113883.6.1" displayName="Summarization of Episode Note"/>
  <title>Continuity of Care Document (synthetic)</title>
  <effectiveTime value="20261110093000-0500"/>
  <recordTarget><patientRole><id extension="{MRN}" root="2.16.840.1.113883.19.5"/>
    <patient><name><given>Jordan</given><family>Sample</family></name>
    <administrativeGenderCode code="U" codeSystem="2.16.840.1.113883.5.1"/>
    <birthTime value="{DOB.replace('-', '')}"/></patient></patientRole></recordTarget>
  <component><structuredBody>{body}</structuredBody></component>
</ClinicalDocument>
''')


def fhir_json(path):
    readings = [('2026-10-01', 148, 92), ('2026-10-15', 142, 90), ('2026-11-01', 136, 86), ('2026-11-15', 131, 82)]
    entries = []
    for day, systolic, diastolic in readings:
        entries.append({'resource': {
            'resourceType': 'Observation', 'status': 'final',
            'code': {'coding': [{'system': 'http://loinc.org', 'code': '85354-9', 'display': 'Blood pressure panel'}],
                     'text': 'Blood pressure'},
            'subject': {'display': PATIENT}, 'effectiveDateTime': f'{day}T08:00:00-05:00',
            'component': [
                {'code': {'text': 'Systolic blood pressure'}, 'valueQuantity': {'value': systolic, 'unit': 'mmHg'}},
                {'code': {'text': 'Diastolic blood pressure'}, 'valueQuantity': {'value': diastolic, 'unit': 'mmHg'}},
            ]}})
    path.write_text(json.dumps({'resourceType': 'Bundle', 'type': 'collection', 'entry': entries}, indent=2))


def phone_photo(image, seed):
    """Make a clean page look like a phone photo: lined paper, tilt, uneven light, blur and noise."""
    random.seed(seed)
    width, height = image.size
    light = Image.linear_gradient('L').resize((width, height)).rotate(random.choice((30, 140)), expand=False)
    image = Image.composite(image, Image.new('L', image.size, 205), light.point(lambda value: 150 + value // 3))
    image = image.rotate(random.uniform(-3, 3), fillcolor=90, resample=Image.BICUBIC, expand=True)
    image = image.filter(ImageFilter.GaussianBlur(0.9))
    noise = Image.effect_noise(image.size, 18)
    return Image.blend(image, noise, 0.07).convert('RGB')


def handwritten(path, lines, font_path, size, seed, ruled=True):
    random.seed(seed)
    image = Image.new('L', (1500, 1900), 246)
    draw = ImageDraw.Draw(image)
    if ruled:
        for y in range(170, 1900, 78):
            draw.line([(0, y), (1500, y)], fill=200, width=2)
        draw.line([(150, 0), (150, 1900)], fill=215, width=3)
    font = ImageFont.truetype(str(font_path), size)
    y = 105
    for line in lines:
        x = 175 + random.randint(-8, 10)
        for word in line.split(' '):
            draw.text((x, y + random.randint(-4, 4)), word, fill=random.randint(20, 55), font=font)
            x += draw.textlength(word + ' ', font=font) + random.randint(-2, 6)
        y += 78
    phone_photo(image, seed).save(path, quality=84)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hand-font', type=Path, required=True)
    parser.add_argument('--script-font', type=Path, required=True)
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    lab_pdf(OUT / 'lab_results_2026-11-03.pdf')
    scanned_pdf(OUT / 'discharge_summary_scanned.pdf')
    ccd_xml(OUT / 'continuity_of_care_document.xml')
    fhir_json(OUT / 'blood_pressure_fhir.json')
    handwritten(OUT / 'handwritten_prescription.jpg', [
        'Dr. Avery Placeholder MD',
        'Riverbend Family Clinic',
        f'Pt: {PATIENT}   DOB 04/12/1968',
        'Date: 12/02/2026',
        '',
        'Rx  Amoxicillin 500 mg capsules',
        'Sig: 1 cap by mouth three times',
        'daily x 10 days',
        'Disp: #30   Refills: 0',
        '',
        'Dx: acute sinusitis',
    ], args.hand_font, 66, seed=3)
    handwritten(OUT / 'handwritten_symptom_log.jpg', [
        'Symptom log - Jordan',
        '12/05  BP 138/88  sugar 162  tired',
        '12/06  BP 134/86  sugar 151  cough',
        '12/07  BP 129/84  sugar 140  better',
        '12/08  headache after lunch',
        '12/09  BP 126/80  sugar 133',
        'Ask doctor about rash on arms',
    ], args.script_font, 44, seed=5)
    (OUT / 'glucose_log_2026-11.csv').write_text('date,time,glucose_mg_dl,context\n' + ''.join(
        f'2026-11-{day:02d},07:00,{value},fasting\n' for day, value in
        zip(range(1, 15), (162, 158, 171, 149, 155, 160, 144, 151, 139, 147, 142, 138, 145, 136))))
    (OUT / 'chest_xray_report_2026-10-28.txt').write_text(f'''RADIOLOGY REPORT (SYNTHETIC)
Patient: {PATIENT}  DOB: {DOB}  MRN: {MRN}
Exam: XR chest PA and lateral   Date: 2026-10-28
Indication: Follow-up of right lower lobe pneumonia.
Comparison: 2026-09-14.
Findings: Interval resolution of the right lower lobe consolidation. No pleural effusion.
Heart size normal. Small calcified granuloma in the left upper lobe, unchanged.
Impression: Resolved right lower lobe pneumonia. No acute cardiopulmonary process.
''')
    from pydicom.data import get_testdata_file
    shutil.copy(get_testdata_file('CT_small.dcm'), OUT / 'ct_chest_small.dcm')
    (OUT / 'README.md').write_text(
        '# Synthetic sample records\n\nEvery person, value and identifier in these files is invented for '
        'testing. Regenerate them with `harnesses/make_samples.py`. Handwriting uses the Caveat (OFL) and '
        'Homemade Apple (Apache 2.0) fonts. `ct_chest_small.dcm` is pydicom\'s public CT_small test file.\n')
    for path in sorted(OUT.iterdir()):
        print(f'{path.stat().st_size:>8}  {path.name}')


if __name__ == '__main__':
    main()
