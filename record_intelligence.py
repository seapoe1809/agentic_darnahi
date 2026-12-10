"""Bounded, local document extraction and retrieval with page provenance."""
import re
import shutil
import subprocess
import tempfile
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
STOP_WORDS = frozenset('about after also and are before could does find file from have into just more '
                       'please record records search show tell that the them then these this what '
                       'when where which will with would your'.split())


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


def extract_record(path, tesseract='tesseract'):
    suffix = path.suffix.casefold()
    if suffix in TEXT_TYPES:
        with path.open('rb') as stream:
            pages = [(None, stream.read(MAX_CHARACTERS).decode('utf-8', errors='replace'))]
    elif suffix == '.pdf':
        text = _extract_command(['pdftotext', '-l', str(MAX_PDF_PAGES), str(path), '-'],
                                limit=MAX_PDF_CHARACTERS, timeout=60)
        pages = list(enumerate(text.split('\f'), start=1))
        if not text.strip() and shutil.which(tesseract):
            with tempfile.TemporaryDirectory(prefix='darnahi-ocr-') as workspace:
                prefix = Path(workspace) / 'page'
                _extract_command(['pdftoppm', '-l', str(MAX_OCR_PAGES), '-scale-to', '1800', '-png',
                                  str(path), str(prefix)], timeout=60)
                pages = [(int(image.stem.rsplit('-', 1)[1]), _extract_command([tesseract, str(image), 'stdout']))
                         for image in sorted(Path(workspace).glob('page-*.png'))]
    elif suffix in IMAGE_TYPES:
        pages = [(None, _extract_command([tesseract, str(path), 'stdout']))]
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
    keywords = Counter(word for _, text in pages for word in terms(text) if len(word) >= 4)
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
        if len(selected) == 3:
            break
    return selected
