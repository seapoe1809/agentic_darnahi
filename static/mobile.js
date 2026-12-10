const upload = document.querySelector('[data-upload]');
if (upload && window.XMLHttpRequest) {
  const submit = upload.querySelector('[type="submit"]');
  const cancel = upload.querySelector('[data-upload-cancel]');
  const progress = upload.querySelector('progress');
  const status = upload.querySelector('[data-upload-status]');
  let active;
  const finish = message => {
    active = null;
    submit.disabled = false;
    cancel.hidden = true;
    progress.hidden = true;
    status.textContent = message;
  };
  cancel.addEventListener('click', () => active?.abort());
  upload.addEventListener('submit', event => {
    event.preventDefault();
    if (active) return;
    const request = new XMLHttpRequest();
    request.open('POST', upload.action);
    request.timeout = 120000;
    active = request;
    submit.disabled = true;
    cancel.hidden = false;
    progress.value = 0;
    progress.hidden = false;
    status.hidden = false;
    status.textContent = 'Uploading file…';
    request.upload.addEventListener('progress', event => {
      if (event.lengthComputable) progress.value = event.loaded / event.total * 100;
    });
    request.upload.addEventListener('load', () => {
      status.textContent = 'The server is checking your file…';
      cancel.hidden = true;
    });
    request.addEventListener('load', () => {
      if (request.status === 200 && request.responseURL !== upload.action) {
        window.location.assign(request.responseURL);
        return;
      }
      const response = new DOMParser().parseFromString(request.responseText, 'text/html');
      const error = response.querySelector('[role="alert"]') || response.querySelector('#main > p');
      finish(error?.textContent || 'The file could not be uploaded. Try again.');
    });
    request.addEventListener('abort', () => finish('Upload interrupted. Search Records to check whether the file was saved.'));
    request.addEventListener('error', () => finish('Connection interrupted. Search Records before retrying.'));
    request.addEventListener('timeout', () => finish('The server took too long to respond. Search Records before retrying.'));
    const data = new FormData(upload);
    const folderFiles = [...upload.elements.Directory.files];
    data.delete('Directory');
    for (const file of folderFiles) {
      data.append('Directory', file, file.webkitRelativePath || file.name);
    }
    request.send(data);
  });
}

const share = document.querySelector('[data-share]');
if (share) {
  const copy = share.querySelector('[data-copy-link]');
  const link = share.querySelector('[data-share-link]');
  const status = share.querySelector('[data-share-status]');
  copy.hidden = false;
  copy.addEventListener('click', async () => {
    link.focus();
    link.select();
    link.setSelectionRange(0, link.value.length);
    let copied = false;
    try {
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(link.value);
        copied = true;
      } else {
        copied = document.execCommand('copy');
      }
    } catch {
      // Keep the URL selected for manual copying.
    }
    status.hidden = false;
    status.textContent = copied ? 'Download link copied.' : 'Copy the selected download link.';
  });
}

const analysis = document.querySelector('[data-file-analysis]');
if (analysis) {
  const refreshAnalysis = async () => {
    try {
      const response = await fetch(window.location.pathname, {cache: 'no-store'});
      if (response.ok && !response.redirected) {
        const document = new DOMParser().parseFromString(await response.text(), 'text/html');
        const updated = document.getElementById('analysis-title')?.parentElement;
        const panel = window.document.getElementById('analysis-title')?.parentElement;
        if (updated && panel && updated.innerHTML !== panel.innerHTML) panel.replaceWith(updated);
        if (updated && !updated.hasAttribute('data-file-analysis')) return;
      }
    } catch {
      // The status link remains available after a connection interruption.
    }
    window.setTimeout(refreshAnalysis, 3500);
  };
  window.setTimeout(refreshAnalysis, 2000);
}

const dicom = document.querySelector('[data-dicom]');
if (dicom) {
  const image = dicom.querySelector('img');
  const slider = dicom.querySelector('input');
  const status = dicom.querySelector('[role="status"]');
  const showError = () => { status.hidden = false; };
  image.addEventListener('error', showError);
  image.addEventListener('load', () => { status.hidden = true; });
  if (image.complete && !image.naturalWidth) showError();
  slider?.addEventListener('change', () => {
    const label = `${slider.value} of ${slider.max}`;
    slider.setAttribute('aria-valuetext', label);
    image.alt = `DICOM slice ${label}`;
    image.src = dicom.dataset.url.replace(/\/0$/, `/${Number(slider.value) - 1}`);
  });
}

const question = document.querySelector('.composer textarea');
if (question) {
  const form = question.form;
  const status = form.querySelector('[data-ask-status]');
  const buttons = form.querySelectorAll('button');
  const attachment = form.elements.attachment;
  const codex = form.querySelector('[value="codex"]');
  const updateProvider = () => { if (codex) codex.disabled = attachment.files.length > 0; };
  attachment.addEventListener('change', updateProvider);
  updateProvider();
  let pending = false;
  form.addEventListener('submit', event => {
    if (pending) {
      event.preventDefault();
      return;
    }
    pending = true;
    buttons.forEach(button => button.setAttribute('aria-disabled', 'true'));
    status.textContent = 'Working on your question…';
  });
  window.addEventListener('pageshow', () => {
    pending = false;
    buttons.forEach(button => button.removeAttribute('aria-disabled'));
    status.textContent = '';
    updateProvider();
  });
}
if (question && window.visualViewport) {
  window.visualViewport.addEventListener('resize', () => {
    if (document.activeElement !== question || window.visualViewport.scale !== 1) return;
    const bottom = window.visualViewport.offsetTop + window.visualViewport.height;
    if (question.getBoundingClientRect().bottom > bottom) question.scrollIntoView({block: 'center'});
  });
}

for (const form of document.querySelectorAll('[data-local-work]')) {
  form.addEventListener('submit', event => {
    const message = event.submitter?.dataset.localProgress;
    const status = form.querySelector('[data-local-status]');
    if (!message || !status) return;
    status.textContent = message;
    status.hidden = false;
  });
}

const screens = [...document.querySelectorAll('.dock a')];
const screenIndex = screens.findIndex(link => link.getAttribute('aria-current') === 'page');
if (screenIndex !== -1) {
  const main = document.getElementById('main');
  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const storageKey = 'darnahi-screen-roll';
  const editable = 'input, textarea, select, [contenteditable]';
  const protectedTarget = `${editable}, button, label, summary, [role="slider"], iframe, video, audio`;
  let animation;
  let navigating = false;
  let edited = false;
  let start;

  function roll(direction, entering) {
    const offset = direction * (entering ? 1 : -1);
    const rest = {transform: 'perspective(900px) translateX(0) rotateY(0deg)', opacity: 1};
    const edge = {
      transform: `perspective(900px) translateX(${offset * 12}%) rotateY(${offset * 22}deg) scale(.96)`,
      opacity: .25,
    };
    animation?.cancel();
    document.body.classList.add('rolling-screen');
    animation = main.animate(entering ? [edge, rest] : [rest, edge], {
      duration: entering ? 280 : 180,
      easing: entering ? 'cubic-bezier(.2,.7,.25,1)' : 'ease-in',
      fill: entering ? 'none' : 'forwards',
    });
    if (entering) animation.onfinish = () => document.body.classList.remove('rolling-screen');
    return animation;
  }

  try {
    const [direction, path] = (sessionStorage.getItem(storageKey) || '').split(' ');
    sessionStorage.removeItem(storageKey);
    if (path === location.pathname && !motion.matches && main.animate) roll(Number(direction), true);
  } catch {
    // Navigation still works if storage is unavailable.
  }

  function moveTo(index) {
    const link = screens[index];
    if (!link || index === screenIndex || navigating) return;
    navigating = true;
    const navigate = () => window.location.assign(link.href);
    if (motion.matches || !main.animate) {
      navigate();
      return;
    }
    const direction = Math.sign(index - screenIndex);
    try {
      sessionStorage.setItem(storageKey, `${direction} ${link.pathname}`);
    } catch {
      // The outgoing transition does not depend on storage.
    }
    roll(direction, false).onfinish = navigate;
  }

  window.addEventListener('pageshow', event => {
    if (!event.persisted) return;
    animation?.cancel();
    document.body.classList.remove('rolling-screen');
    navigating = false;
  });

  screens.forEach((link, index) => link.addEventListener('click', event => {
    if (index === screenIndex || event.defaultPrevented || event.button !== 0 || event.metaKey ||
        event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    moveTo(index);
  }));

  main.addEventListener('input', () => { edited = true; });
  main.addEventListener('touchstart', event => {
    start = null;
    if (event.touches.length !== 1 || edited || question?.value ||
        event.target.closest(protectedTarget) || document.activeElement?.matches(editable) ||
        window.getSelection()?.toString() || (window.visualViewport && window.visualViewport.scale !== 1)) return;
    const {clientX, clientY} = event.touches[0];
    if (clientX < 24 || clientX > document.documentElement.clientWidth - 24) return;
    start = {x: clientX, y: clientY};
  }, {passive: true});

  main.addEventListener('touchmove', event => {
    if (!start) return;
    const {clientX, clientY} = event.touches[0];
    const dx = Math.abs(clientX - start.x);
    const dy = Math.abs(clientY - start.y);
    if (event.touches.length !== 1 || (dy > 12 && dy > dx)) start = null;
  }, {passive: true});

  main.addEventListener('touchcancel', () => { start = null; }, {passive: true});
  main.addEventListener('touchend', event => {
    if (!start) return;
    const {clientX, clientY} = event.changedTouches[0];
    const dx = clientX - start.x;
    const dy = clientY - start.y;
    start = null;
    if (Math.abs(dx) < 52 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    const index = screenIndex - Math.sign(dx);
    if (!screens[index]) return;
    if (event.cancelable) event.preventDefault();
    moveTo(index);
  }, {passive: false});
}

const trackerKind = document.querySelector('[data-tracker-kind]');
trackerKind?.addEventListener('change', () => {
  const wellness = trackerKind.value === 'wellness';
  const form = trackerKind.form;
  const save = form.querySelector('[data-tracker-save]');
  form.querySelector('[data-tracker-name]').textContent = wellness ? 'Report or screening name' : 'Vaccine';
  save.textContent = wellness ? 'Save wellness report' : 'Save immunization';
  save.value = 'save';
  form.elements.recommendation.value = '';
  form.elements.person.readOnly = false;
});

const noteSort = document.querySelector('[data-sort-notes]');
noteSort?.addEventListener('click', () => {
  const heading = noteSort.closest('th');
  const oldestFirst = heading.getAttribute('aria-sort') === 'descending';
  const body = noteSort.closest('table').tBodies[0];
  const rows = [...body.rows];
  rows.sort((left, right) => {
    const date = left.dataset.noteDate.localeCompare(right.dataset.noteDate);
    const order = date || Number(left.dataset.noteId) - Number(right.dataset.noteId);
    return oldestFirst ? order : -order;
  });
  body.append(...rows);
  heading.setAttribute('aria-sort', oldestFirst ? 'ascending' : 'descending');
  noteSort.setAttribute('aria-label', oldestFirst ? 'Sort by date, newest first' : 'Sort by date, oldest first');
});

const assistantAvatar = document.querySelector('[data-assistant-avatar]');
if (assistantAvatar) {
  const source = assistantAvatar.querySelector('[data-assistant-motion]');
  const toggle = assistantAvatar.querySelector('button');
  const media = window.matchMedia(source.media);
  let playing = true;
  const update = () => {
    source.media = playing ? media.media : 'not all';
    toggle.hidden = !media.matches;
    toggle.setAttribute('aria-label', playing ? 'Pause Darnabot animation' : 'Play Darnabot animation');
    toggle.firstElementChild.textContent = playing ? 'Ⅱ' : '▶';
  };
  toggle.addEventListener('click', () => {
    playing = !playing;
    update();
  });
  media.addEventListener('change', update);
  update();
}
