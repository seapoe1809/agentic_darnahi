"""Find a documented drug allergy alongside a medicine from the same family.

This runs as a fixed rule over every analyzed record, so a safety question never depends on which passages
the local model happened to see. It covers common drug families only and always defers to a clinician.
"""
import re

# Family: (label, words that name the family in an allergy list, medicines in the family).
FAMILIES = {
    'penicillin': ('a penicillin-type medicine', 'penicillin penicillins',
                   'amoxicillin amoxil augmentin co-amoxiclav ampicillin piperacillin cloxacillin dicloxacillin '
                   'flucloxacillin nafcillin oxacillin penicillin'),
    'cephalosporin': ('a cephalosporin', 'cephalosporin cephalosporins',
                      'cephalexin keflex cefazolin cefadroxil cefuroxime cefprozil ceftriaxone cefdinir cefixime '
                      'cefpodoxime cefepime'),
    'sulfa': ('a sulfa medicine', 'sulfa sulfonamide sulfonamides sulpha',
              'sulfamethoxazole bactrim septra co-trimoxazole sulfadiazine sulfasalazine'),
    'NSAID': ('an NSAID', 'nsaid nsaids',
              'aspirin ibuprofen advil motrin naproxen aleve diclofenac ketorolac indomethacin meloxicam'),
    'macrolide': ('a macrolide antibiotic', 'macrolide macrolides', 'erythromycin azithromycin zithromax clarithromycin biaxin'),
    'quinolone': ('a quinolone antibiotic', 'quinolone quinolones fluoroquinolone fluoroquinolones',
                  'ciprofloxacin levofloxacin moxifloxacin ofloxacin'),
    'tetracycline': ('a tetracycline', 'tetracyclines', 'tetracycline doxycycline minocycline'),
    'ACE inhibitor': ('an ACE inhibitor', 'ace inhibitor', 'lisinopril ramipril enalapril perindopril captopril benazepril quinapril'),
    'statin': ('a statin', 'statin statins', 'atorvastatin rosuvastatin simvastatin pravastatin lovastatin fluvastatin'),
    'opioid': ('an opioid', 'opioid opioids opiate opiates', 'codeine morphine hydromorphone oxycodone hydrocodone'),
}
ALLERGY = re.compile(r'\ballerg(?:y|ies|ic)\b', re.I)
NONE_KNOWN = re.compile(r'\b(?:no (?:known |drug |known drug |medication )?allerg|nkda|nka|none|not allergic|denies)\b|'
                        r'\bno (?:known|drug)\b', re.I)
# An allergy list ends where the next section of a record begins.
NEXT_SECTION = re.compile(r'\b(?:medications?|medicines|prescriptions?|results|problems|plan|diagnos[ei]s|history|'
                          r'discharge|instructions|rx|vitals|assessment|hospital|prescribed|takes|taking|started|current(?:ly)?)\b', re.I)
CONFLICT_QUESTION = re.compile(r'\b(?:conflicts?|clash\w*|interact\w*|safe(?:ly|ty)?|contraindicat\w*|against|problems?|risks?|'
                               r'match\w*|can i take|okay to take|ok to take)\b', re.I)


def allergy_conflict_question(question):
    return bool(re.search(r'\ballerg', question, re.I) and CONFLICT_QUESTION.search(question))


def _allergy_spans(text):
    spans = []
    for match in ALLERGY.finditer(text):
        before = text[max(0, match.start() - 40):match.start()]
        after = text[match.end():match.end() + 140]
        if section := NEXT_SECTION.search(after):
            after = after[:section.start()]
        if NONE_KNOWN.search(before[-20:] + match.group() + after[:30]):
            continue
        # "Penicillin allergy" names the drug just before; "Allergies: penicillin" just after.
        lead = re.search(r'[\w-]+\s*$', before)
        spans.append((match.start() - (len(lead.group()) if lead else 0), match.end() + len(after)))
    return spans


def _named(words, text):
    return [match for match in re.finditer(r'\b(?:' + '|'.join(map(re.escape, words)) + r')\b', text, re.I)]


def find_conflicts(passages):
    """Passages are (source, text). Returns [(family, label, allergy sources, {medicine: sources})]."""
    passages = [(source, text, _allergy_spans(text)) for source, text in passages]
    conflicts = []
    for family, (label, names, medicines) in FAMILIES.items():
        medicines = medicines.split()
        # "ACE inhibitor" is one name; the other lists are single words.
        allergens = ([names] if family == 'ACE inhibitor' else names.split()) + medicines
        allergic, taken = [], {}
        for source, text, spans in passages:
            def listed(match):
                return any(start <= match.start() < end for start, end in spans)
            if any(listed(match) for match in _named(allergens, text)) and source not in allergic:
                allergic.append(source)
            for match in _named(medicines, text):
                if listed(match) or re.search(r'\b(?:avoid|no|not|stop(?:ped)?|never)\s+(?:\w+\s+)?$', text[:match.start()][-30:], re.I):
                    continue
                sources = taken.setdefault(match.group().casefold(), [])
                if source not in sources:
                    sources.append(source)
        if allergic and taken:
            conflicts.append((family, label, allergic, taken))
    return conflicts
