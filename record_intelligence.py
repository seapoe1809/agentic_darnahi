"""Bounded, local document extraction and retrieval with page provenance."""
import json
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
from collections import Counter
from pathlib import Path


TEXT_TYPES = {'.txt', '.csv', '.xml', '.json'}
IMAGE_TYPES = {'.png', '.jpg', '.jpeg', '.tif', '.tiff', '.webp'}
DICOM_TYPES = {'.dcm', '.dicom'}
SUPPORTED_TYPES = TEXT_TYPES | IMAGE_TYPES | DICOM_TYPES | {'.pdf'}
MAX_CHARACTERS = 48_000
MAX_PDF_CHARACTERS = 1_200_000
MAX_PDF_PAGES = 400
MAX_OCR_PAGES = 20
# Below this mean Tesseract word confidence, a page is usually handwriting or a poor photo.
OCR_CONFIDENCE = 88
STOP_WORDS = frozenset('about after also and are before could does find file from have into just more '
                       'please record records search show tell that the them then these this what '
                       'when where which will with would your'.split())
# Column headings and form labels that appear in most reports and say nothing about the document.
KEYWORD_NOISE = frozenset('date flag name page patient reference report result results test time units '
                          'unit value'.split())
# Structural JSON keys whose values are identifiers or URLs, not readable content.
JSON_SKIP_KEYS = frozenset('fullurl id meta reference resourcetype system url'.split())
JSON_PLAIN_KEYS = frozenset('display div name text unit value valuestring'.split())
# Bare codes and workflow states; their display text is kept.
JSON_SKIP_VALUES = frozenset('code status'.split())


class AnalysisUnavailable(Exception):
    pass


def _extract_command(args, limit=MAX_CHARACTERS, timeout=25):
    # Limit the indexed output and keep paths and parser errors out of responses.
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(args, stdout=output, stderr=subprocess.DEVNULL, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise AnalysisUnavailable('The local text extractor could not run.') from error
        if result.returncode:
            raise AnalysisUnavailable('Text could not be extracted from this file.')
        output.seek(0)
        return output.read(limit * 4).decode('utf-8', errors='replace')[:limit]


def _ocr(image, tesseract):
    """Return the page text and Tesseract's mean word confidence (0-100)."""
    table = _extract_command([tesseract, str(image), 'stdout', 'tsv'], limit=MAX_CHARACTERS * 4)
    lines = {}
    confidences = []
    for row in table.splitlines()[1:]:
        cells = row.split('\t')
        if len(cells) < 12 or not cells[11].strip():
            continue
        try:
            confidence = float(cells[10])
        except ValueError:
            continue
        if confidence >= 0:
            confidences.append(confidence)
        lines.setdefault(tuple(cells[1:5]), []).append(cells[11].strip())
    text = '\n'.join(' '.join(words) for words in lines.values())[:MAX_CHARACTERS]
    return text, (sum(confidences) / len(confidences) if confidences else 0)


def _read_image(image, tesseract, transcribe):
    """OCR an image; ask the local vision model when the text looks unreliable (handwriting, photos)."""
    try:
        text, confidence = _ocr(image, tesseract) if shutil.which(tesseract) or Path(tesseract).is_file() else ('', 0)
    except AnalysisUnavailable:
        if transcribe is None:
            raise
        text, confidence = '', 0
    if transcribe is not None and confidence < OCR_CONFIDENCE:
        transcript = transcribe(image)
        if transcript and transcript.strip():
            return transcript.strip()[:MAX_CHARACTERS]
    return text


def xml_text(data):
    """Readable text from XML such as a C-CDA export: element text plus coded display names."""
    if re.search(rb'<!(?:DOCTYPE|ENTITY)', data, re.IGNORECASE):
        # Never expand entities. Fall back to removing the markup.
        raw = data.decode('utf-8', errors='replace')
        return ' '.join(re.sub(r'<[^>]*>', ' ', raw).split())
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        raw = data.decode('utf-8', errors='replace')
        return ' '.join(re.sub(r'<[^>]*>', ' ', raw).split())
    lines = []
    in_rows = set()
    for element in root.iter():
        if id(element) in in_rows:
            continue
        if element.tag.rsplit('}', 1)[-1] == 'tr':
            # Keep a table row on one line so a result stays next to its own date.
            in_rows.update(id(child) for child in element.iter())
            cells = (' '.join(''.join(cell.itertext()).split()) for cell in element)
            row = ' | '.join(cell for cell in cells if cell)
            if row:
                lines.append(row)
            continue
        attributes = element.attrib
        parts = [attributes[key] for key in ('displayName', 'originalText') if attributes.get(key)]
        if 'value' in attributes and 'unit' in attributes:
            parts.append(f"{attributes['value']} {attributes['unit']}")
        if element.text and element.text.strip():
            parts.append(element.text.strip())
        if element.tail and element.tail.strip():
            parts.append(element.tail.strip())
        if parts:
            lines.append(' '.join(parts))
    return '\n'.join(lines)


def json_text(data):
    """Readable text from JSON such as a FHIR bundle: labelled values without identifiers or URLs."""
    try:
        document = json.loads(data)
    except ValueError:
        return data.decode('utf-8', errors='replace')
    lines = []

    def walk(node, key=''):
        if isinstance(node, dict):
            for child_key, value in node.items():
                if child_key.casefold() not in JSON_SKIP_KEYS:
                    walk(value, child_key)
        elif isinstance(node, list):
            for item in node:
                walk(item, key)
        elif node is not None and node != '' and key.casefold() not in JSON_SKIP_VALUES:
            value = re.sub(r'<[^>]*>', ' ', str(node)) if key == 'div' else str(node)
            lines.append(value if key.casefold() in JSON_PLAIN_KEYS or not key else f'{key}: {value}')
    walk(document)
    return '\n'.join(lines)


def extract_record(path, tesseract='tesseract', transcribe=None):
    """Extract page text. transcribe(image_path) may return text for pages OCR reads poorly."""
    suffix = path.suffix.casefold()
    if suffix in TEXT_TYPES:
        with path.open('rb') as stream:
            data = stream.read(MAX_CHARACTERS * 4)
        if suffix == '.xml':
            text = xml_text(data)
        elif suffix == '.json':
            text = json_text(data)
        else:
            text = data.decode('utf-8', errors='replace')
        pages = [(None, text[:MAX_CHARACTERS])]
    elif suffix == '.pdf':
        # -layout keeps table rows together, so a lab name stays next to its value, flag and range.
        text = _extract_command(['pdftotext', '-layout', '-l', str(MAX_PDF_PAGES), str(path), '-'],
                                limit=MAX_PDF_CHARACTERS, timeout=60)
        pages = list(enumerate(text.split('\f'), start=1))
        if not text.strip() and (shutil.which(tesseract) or transcribe is not None):
            with tempfile.TemporaryDirectory(prefix='darnahi-ocr-') as workspace:
                prefix = Path(workspace) / 'page'
                _extract_command(['pdftoppm', '-l', str(MAX_OCR_PAGES), '-scale-to', '1800', '-png',
                                  str(path), str(prefix)], timeout=60)
                pages = [(int(image.stem.rsplit('-', 1)[1]), _read_image(image, tesseract, transcribe))
                         for image in sorted(Path(workspace).glob('page-*.png'))]
    elif suffix in IMAGE_TYPES:
        pages = [(None, _read_image(path, tesseract, transcribe))]
    elif suffix in DICOM_TYPES:
        import pydicom

        fields = ['Modality', 'StudyDescription', 'SeriesDescription', 'BodyPartExamined']
        try:
            dataset = pydicom.dcmread(path, stop_before_pixels=True, specific_tags=fields)
        except (pydicom.errors.InvalidDicomError, OSError) as error:
            raise AnalysisUnavailable('The DICOM header could not be read.') from error
        descriptions = [str(dataset.get(field, '')).strip()[:300] for field in fields]
        pages = [(None, ' · '.join(['DICOM medical imaging record', *filter(None, descriptions)]))]
    else:
        raise AnalysisUnavailable('This file type has no local text extractor.')

    chunks = []
    for page, text in pages:
        words = text.split()
        for offset in range(0, len(words), 140):
            excerpt = ' '.join(words[max(0, offset - 25):offset + 140])
            if excerpt:
                chunks.append({'page': page, 'text': excerpt})
    if not chunks:
        raise AnalysisUnavailable('No readable text was found. A scanned PDF may need OCR before indexing.')
    # Keep the original record intact. These are extracted keywords, not added metadata in the file.
    keywords = Counter(word for _, text in pages for word in terms(text)
                       if len(word) >= 4 and not word.isdecimal() and word not in KEYWORD_NOISE)
    return chunks, [word for word, _count in keywords.most_common(8)]


def terms(text):
    return [word for word in re.findall(r'[^\W_]{3,}', text.casefold())
            if word not in STOP_WORDS]


def record_question(question):
    return bool(re.search(r'\b(?:my (?:(?:uploaded|lab|visit|test|medical) )?(?:records?|files?|reports?|documents?)|'
                          r'(?:uploaded|attached) (?:records?|files?|reports?|documents?)|'
                          r'(?:search|summari[sz]e|explain) (?:the )?(?:records|files|reports|documents))\b',
                          question, re.IGNORECASE))


def recorded_fact_question(question):
    """Recognize factual questions that refer to a personal or recorded observation."""
    return bool(re.match(r'^\s*(?:what|when|where|which|who|how|was|were|did|is|are)\b', question, re.IGNORECASE)
                and re.search(r'\b(?:my|recorded|measured|reported|documented|(?:lab|test) results?)\b',
                              question, re.IGNORECASE)
                and not re.search(r'\b(?:should|ought|can i|could i)\b', question, re.IGNORECASE))


def focused_excerpt(text, question, size):
    """The part of a passage around the first words that match the question, at most size characters."""
    if len(text) <= size:
        return text
    words = search_terms(question)
    found = [match.span() for match in re.finditer(r'[^\W_]{3,}', text) if match.group().casefold() in words]
    start = 0
    if found:
        # Centre on the densest cluster of matching words (the 'Hemoglobin A1c' row, not an earlier 'Hemoglobin'),
        # so the last match in it keeps its value and date.
        counts = [sum(begin <= other < begin + size // 2 for other, _ in found) for begin, _ in found]
        anchor = found[counts.index(max(counts))][0]
        cluster = [span for span in found if anchor <= span[0] < anchor + size // 2]
        lead = max(size // 4, (size - (cluster[-1][1] - anchor)) // 2)
        start = max(0, min(anchor - lead, len(text) - size))
    if start and text[start - 1] != ' ':
        # Skip forward to a word start; moving back would push the window off the end of the text.
        start = text.find(' ', start) + 1
    excerpt = text[start:start + size].rsplit(' ', 1)[0] if start + size < len(text) else text[start:]
    return ('… ' if start else '') + excerpt + (' …' if start + size < len(text) else '')


def readable_dates(text):
    """Shorten exported timestamps, such as effectiveDateTime: 2026-10-01T08:00:00-05:00, to 2026-10-01 08:00."""
    text = re.sub(r'\b(\d{4}-\d\d-\d\d)T(\d\d:\d\d)(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?(?![\d:])', r'\1 \2', text)
    return re.sub(r'\b(?:effective|issued|recorded|authored|onset|performed|occurrence)(?:DateTime|Date|On)?: (?=\d{4}-)',
                  'date: ', text)


def share_space(lengths, total):
    """Split total characters between passages, giving what short ones leave over to the longer ones."""
    sizes = [0] * len(lengths)
    for left, index in zip(range(len(lengths), 0, -1), sorted(range(len(lengths)), key=lengths.__getitem__)):
        sizes[index] = min(lengths[index], total // left)
        total -= sizes[index]
    return sizes


def search_terms(question):
    return set(terms(question)) - {
        'uploaded', 'files', 'reports', 'documents', 'say', 'says', 'shows', 'summarize', 'explain',
        'for', 'summarise', 'was', 'were', 'did', 'how', 'who', 'recorded', 'measured', 'reported',
        'documented', 'result', 'results', 'any', 'there',
    }


def relevant_excerpts(question, documents):
    words = search_terms(question)
    matches = []
    for record, chunks in documents:
        metadata_score = len(words.intersection(terms(f'{record.path.stem} {" ".join(record.tags)}')))
        for chunk in chunks:
            score = len(words.intersection(terms(chunk['text']))) + metadata_score
            if score:
                matches.append((score, record, chunk))
    matches.sort(key=lambda item: -item[0])
    selected = []
    seen = set()
    for _, record, chunk in matches:
        key = (record.name, chunk['page'])
        if key in seen:
            continue
        seen.add(key)
        selected.append((record, chunk))
        if len(selected) == 5:
            break
    return selected
