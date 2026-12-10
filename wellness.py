"""Ontario preventive-care reference items for the account's tracker."""
from datetime import date


VACCINES = 'https://www.ontario.ca/page/ontarios-routine-immunization-schedule'
RECOMMENDATIONS = {
    'flu': ('Influenza vaccine', 'immunization', 6, None, None, 'Every fall from 6 months of age.', VACCINES),
    'covid': ('COVID-19 vaccination', 'immunization', 6, None, None, 'Check current seasonal guidance.', VACCINES),
    'tdap': ('Tdap vaccine', 'immunization', 18 * 12, None, None, 'Review the adult dose and booster schedule.', VACCINES),
    'shingles': ('Shingles vaccine', 'immunization', 65 * 12, 70 * 12, None, 'Ontario publicly funds a two-dose series from ages 65 to 70.', VACCINES),
    'pneumococcal': ('Pneumococcal vaccine', 'immunization', 65 * 12, None, None, 'Review eligibility from age 65.', VACCINES),
    'rsv': ('RSV vaccine', 'immunization', 75 * 12, None, None, 'Review Ontario eligibility from age 75.', VACCINES),
    'mammogram': ('Breast screening', 'wellness', 40 * 12, 74 * 12, 'female',
                  'Ontario offers mammography from age 40. Discuss benefits, risks, and timing with a clinician.',
                  'https://www.ontario.ca/page/breast-cancer-testing-and-prevention'),
    'cervical': ('Cervical screening', 'wellness', 25 * 12, 69 * 12, 'female',
                 'For eligible people with a cervix. Check Ontario guidance for when to start and stop.',
                 'https://www.ontario.ca/page/cervical-cancer-screening-and-prevention'),
    'fit': ('Colorectal screening (FIT)', 'wellness', 45 * 12, 74 * 12, None,
            'Ontario offers FIT every two years for eligible people at average risk.',
            'https://www.ontario.ca/page/colon-cancer-testing-and-prevention'),
    'colonoscopy': ('Colonoscopy', 'wellness', 40 * 12, None, None,
                    'Ask about eligibility if you have a family history or another risk factor.',
                    'https://www.ontario.ca/page/colon-cancer-testing-and-prevention'),
    'lung': ('Lung screening eligibility', 'wellness', 55 * 12, 80 * 12, None,
             'Ontario assesses eligibility using smoking history and other risk factors.',
             'https://www.cancercareontario.ca/en/types-of-cancer/lung/screening'),
}


def recommended_items(birth, sex, today=None):
    if birth is None:
        return []
    today = today or date.today()
    months = (today.year - birth.year) * 12 + today.month - birth.month - (today.day < birth.day)
    return [
        (key, label, note, source)
        for key, (label, _, minimum, last_year, relevant_sex, note, source) in RECOMMENDATIONS.items()
        if months >= minimum and (last_year is None or months < last_year + 12)
        and (relevant_sex is None or sex not in {'male', 'female'} or relevant_sex == sex)
    ]


def completion_score(done, total):
    if not total:
        return None
    percentage = round(100 * done / total)
    if done * 100 > total * 60:
        return percentage, 'good', 'Good', '>90% rating'
    if done * 100 < total * 30:
        return percentage, 'low', 'Low', None
    return percentage, 'moderate', 'Moderate', None
