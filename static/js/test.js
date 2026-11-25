(() => {
  'use strict';

  const paperId = Number(window.CCE_PAPER_ID);
  const storageKey = `cce2-paper-${paperId}`;
  const durationFallback = 120;

  const el = (id) => document.getElementById(id);
  const testLayout = el('testLayout');
  const resultLayout = el('resultLayout');
  const timerEl = el('timer');
  const timerBox = el('timerBox');
  const questionText = el('questionText');
  const questionMedia = el('questionMedia');
  const optionsList = el('optionsList');
  const palette = el('questionPalette');
  const toast = el('toast');

  let paper = null;
  let questions = [];
  let answers = {};
  let marked = [];
  let currentIndex = 0;
  let deadline = 0;
  let resultData = null;
  let timerInterval = null;
  let submitting = false;
  let toastTimeout = null;

  const freshStart = new URLSearchParams(window.location.search).has('fresh');
  if (freshStart) {
    try { localStorage.removeItem(storageKey); } catch (_) {}
    window.history.replaceState({}, '', window.location.pathname);
  }

  function showToast(message) {
    toast.textContent = message;
    toast.classList.add('show');
    clearTimeout(toastTimeout);
    toastTimeout = setTimeout(() => toast.classList.remove('show'), 2000);
  }

  function readSavedState() {
    try {
      const raw = localStorage.getItem(storageKey);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  }

  function saveState() {
    try {
      localStorage.setItem(storageKey, JSON.stringify({
        answers,
        marked,
        currentIndex,
        deadline,
        result: resultData,
      }));
    } catch (_) {
      // The attempt remains usable even when browser storage is unavailable.
    }
  }

  function appendImages(container, paths) {
    if (!Array.isArray(paths)) return;
    paths.forEach((path) => {
      const image = document.createElement('img');
      image.src = `/static/${path}`;
      image.alt = 'Formula or figure from the source question paper';
      image.loading = 'lazy';
      container.appendChild(image);
    });
  }

  function currentQuestion() {
    return questions[currentIndex];
  }

  function isMarked(number) {
    return marked.includes(number);
  }

  function renderPalette() {
    palette.replaceChildren();
    const filter = el('sectionFilter').value;
    const list = questions.filter(q => filter === 'all' || q.section === filter);

    list.forEach((q) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'palette-button';
      button.textContent = q.number;
      if (answers[q.number]) button.classList.add('answered');
      if (isMarked(q.number)) button.classList.add('marked');
      if (questions[currentIndex].number === q.number) button.classList.add('current');
      button.setAttribute('aria-label', `Go to question ${q.number}`);
      button.addEventListener('click', () => goToQuestion(q.number));
      palette.appendChild(button);
    });

    const count = Object.keys(answers).filter(key => answers[key]).length;
    const total = questions.length;
    el('answeredCount').textContent = `${count} / ${total}`;
    const percent = total ? (count / total) * 100 : 0;
    el('progressFill').style.width = `${percent}%`;
    el('progressText').textContent = `${Math.round(percent)}% answered`;
  }

  function renderQuestion() {
    const q = currentQuestion();
    if (!q) return;

    el('questionCounter').textContent = `${currentIndex + 1} / ${questions.length}`;
    el('questionNumber').textContent = `Question ${q.number}`;
    el('questionSection').textContent = q.section || 'General';
    el('sectionName').textContent = q.section || 'General';
    el('sourcePage').textContent = q.source_pages?.length
      ? `PDF page${q.source_pages.length > 1 ? 's' : ''} ${q.source_pages.join(', ')}`
      : '';
    questionText.textContent = q.text || '';
    questionMedia.replaceChildren();
    appendImages(questionMedia, q.stem_images);

    optionsList.replaceChildren();
    q.options.forEach((option) => {
      const label = document.createElement('label');
      label.className = 'option-item';
      if (answers[q.number] === option.id) label.classList.add('selected');

      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = `question-${q.number}`;
      radio.value = option.id;
      radio.className = 'option-radio';
      radio.checked = answers[q.number] === option.id;
      radio.addEventListener('change', () => {
        answers[q.number] = option.id;
        saveState();
        renderQuestion();
        renderPalette();
      });

      const letter = document.createElement('span');
      letter.className = 'option-letter';
      letter.textContent = String(option.id);
      const content = document.createElement('span');
      content.className = 'option-content';
      if (option.text) content.appendChild(document.createTextNode(option.text));
      appendImages(content, option.images);

      label.append(radio, letter, content);
      optionsList.appendChild(label);
    });

    el('previousBtn').disabled = currentIndex === 0;
    el('nextBtn').disabled = currentIndex === questions.length - 1;
    el('markBtn').classList.toggle('active', isMarked(q.number));
    el('markBtn').textContent = isMarked(q.number) ? '★ Marked for review' : '☆ Mark for review';
    renderPalette();
    saveState();
  }

  function goToQuestion(number) {
    const index = questions.findIndex(q => q.number === number);
    if (index < 0) return;
    currentIndex = index;
    renderQuestion();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function formatTime(seconds) {
    const safe = Math.max(0, seconds);
    const h = Math.floor(safe / 3600);
    const m = Math.floor((safe % 3600) / 60);
    const s = safe % 60;
    return [h, m, s].map(v => String(v).padStart(2, '0')).join(':');
  }

  function updateTimer() {
    const remaining = Math.ceil((deadline - Date.now()) / 1000);
    timerEl.textContent = formatTime(remaining);
    timerBox.classList.toggle('warning', remaining <= 300);
    if (remaining <= 0) {
      clearInterval(timerInterval);
      submitTest(true);
    }
  }

  function setUpSectionFilter() {
    const select = el('sectionFilter');
    paper.sections.forEach(section => {
      const option = document.createElement('option');
      option.value = section;
      option.textContent = section;
      select.appendChild(option);
    });
    select.addEventListener('change', () => {
      const filter = select.value;
      const current = currentQuestion();
      if (filter !== 'all' && current.section !== filter) {
        const first = questions.find(q => q.section === filter);
        if (first) currentIndex = questions.findIndex(q => q.number === first.number);
        renderQuestion();
      } else {
        renderPalette();
      }
    });
  }

  function buildStat(label, value) {
    const card = document.createElement('div');
    card.className = 'result-stat';
    const strong = document.createElement('strong');
    strong.textContent = value;
    const caption = document.createElement('span');
    caption.textContent = label;
    card.append(strong, caption);
    return card;
  }

  function renderResults(data) {
    resultData = data;
    saveState();
    testLayout.hidden = true;
    resultLayout.hidden = false;
    el('resultSubtitle').textContent = `${window.CCE_PAPER_TITLE} · ${data.attempted} attempted out of ${data.total}.`;

    const stats = el('resultStats');
    stats.replaceChildren(
      buildStat('Score', `${data.score} / ${data.max_score}`),
      buildStat('Correct', data.correct),
      buildStat('Incorrect', data.wrong),
      buildStat('Unanswered', data.unanswered),
      buildStat('Accuracy', `${data.percentage}%`),
    );
    el('reviewFilter').value = 'all';
    renderReview();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function renderReview() {
    if (!resultData || !questions.length) return;
    const filter = el('reviewFilter').value;
    const resultByNumber = new Map(resultData.review.map(item => [item.number, item]));
    const list = el('reviewList');
    list.replaceChildren();

    questions.forEach((q) => {
      const answer = resultByNumber.get(q.number);
      if (!answer) return;
      const status = answer.selected === null ? 'unanswered' : (answer.is_correct ? 'correct' : 'incorrect');
      if (filter !== 'all' && filter !== status && !(filter === 'wrong' && status === 'incorrect')) return;

      const card = document.createElement('article');
      card.className = `review-card ${status}`;
      const head = document.createElement('div');
      head.className = 'review-card-head';
      const label = document.createElement('span');
      label.className = 'review-q-label';
      label.textContent = `Q.${q.number} · ${q.section}`;
      const badge = document.createElement('span');
      badge.className = `review-status ${status}`;
      badge.textContent = status === 'correct' ? 'Correct' : status === 'incorrect' ? 'Incorrect' : 'Not answered';
      head.append(label, badge);
      card.appendChild(head);

      if (q.text) {
        const prompt = document.createElement('div');
        prompt.className = 'review-q-text';
        prompt.textContent = q.text;
        card.appendChild(prompt);
      }
      if (q.stem_images?.length) {
        const media = document.createElement('div');
        media.className = 'question-media';
        appendImages(media, q.stem_images);
        card.appendChild(media);
      }

      const optionBox = document.createElement('div');
      optionBox.className = 'review-options';
      q.options.forEach((option) => {
        const row = document.createElement('div');
        row.className = 'review-option';
        if (option.id === answer.correct_option) row.classList.add('is-correct');
        if (option.id === answer.selected && answer.selected !== answer.correct_option) row.classList.add('is-selected-wrong');
        const text = document.createElement('div');
        text.textContent = `${option.id}. ${option.text || ''}`;
        row.appendChild(text);
        if (option.images?.length) appendImages(row, option.images);
        optionBox.appendChild(row);
      });
      card.appendChild(optionBox);

      const answerLine = document.createElement('p');
      answerLine.className = 'review-result-answer';
      answerLine.textContent = `Your answer: ${answer.selected === null ? 'Not answered' : answer.selected} · Correct answer: ${answer.correct_option}`;
      card.appendChild(answerLine);
      list.appendChild(card);
    });

    if (!list.children.length) {
      const empty = document.createElement('p');
      empty.className = 'empty-search';
      empty.textContent = 'No questions match this filter.';
      list.appendChild(empty);
    }
  }

  async function submitTest(auto = false) {
    if (submitting || resultData) return;
    if (!auto && !window.confirm('Submit this paper now? You will see your score and answer review.')) return;
    submitting = true;
    clearInterval(timerInterval);
    el('submitBtn').disabled = true;
    el('mobileSubmitBtn').disabled = true;
    showToast(auto ? 'Time is over. Submitting your paper…' : 'Submitting your paper…');

    try {
      const response = await fetch(`/api/submit/${paperId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ answers }),
      });
      if (!response.ok) throw new Error('Unable to submit the paper.');
      const data = await response.json();
      renderResults(data);
    } catch (error) {
      submitting = false;
      el('submitBtn').disabled = false;
      el('mobileSubmitBtn').disabled = false;
      showToast(error.message || 'Submission failed. Please try again.');
      updateTimer();
      timerInterval = setInterval(updateTimer, 1000);
    }
  }

  function wireActions() {
    el('previousBtn').addEventListener('click', () => {
      if (currentIndex > 0) { currentIndex--; renderQuestion(); }
    });
    el('nextBtn').addEventListener('click', () => {
      if (currentIndex < questions.length - 1) { currentIndex++; renderQuestion(); }
    });
    el('clearBtn').addEventListener('click', () => {
      const number = currentQuestion().number;
      delete answers[number];
      saveState();
      renderQuestion();
      showToast('Response cleared.');
    });
    el('markBtn').addEventListener('click', () => {
      const number = currentQuestion().number;
      marked = isMarked(number) ? marked.filter(n => n !== number) : [...marked, number];
      saveState();
      renderQuestion();
    });
    el('submitBtn').addEventListener('click', () => submitTest(false));
    el('mobileSubmitBtn').addEventListener('click', () => submitTest(false));
    el('restartBtn').addEventListener('click', () => {
      if (window.confirm('Clear this attempt and restart the paper from Question 1?')) {
        try { localStorage.removeItem(storageKey); } catch (_) {}
        window.location.href = `${window.location.pathname}?fresh=1`;
      }
    });
    el('reviewFilter').addEventListener('change', renderReview);
    el('retakeBtn').addEventListener('click', () => {
      try { localStorage.removeItem(storageKey); } catch (_) {}
      window.location.href = `${window.location.pathname}?fresh=1`;
    });
    window.addEventListener('beforeunload', saveState);
  }

  async function init() {
    try {
      const response = await fetch(`/api/paper/${paperId}`);
      if (!response.ok) throw new Error('Could not load this paper.');
      paper = await response.json();
      questions = paper.questions;
      if (!questions.length) throw new Error('This paper has no questions.');

      const saved = readSavedState();
      if (saved) {
        answers = saved.answers || {};
        marked = saved.marked || [];
        currentIndex = Math.max(0, Math.min(questions.length - 1, Number(saved.currentIndex || 0)));
        deadline = Number(saved.deadline || 0);
        resultData = saved.result || null;
      }
      if (!deadline && !resultData) deadline = Date.now() + (paper.duration_minutes || durationFallback) * 60 * 1000;

      setUpSectionFilter();
      wireActions();
      if (resultData) {
        renderResults(resultData);
        return;
      }
      renderQuestion();
      if (deadline <= Date.now()) {
        submitTest(true);
      } else {
        updateTimer();
        timerInterval = setInterval(updateTimer, 1000);
      }
    } catch (error) {
      questionText.textContent = error.message || 'Something went wrong while loading the test.';
    }
  }

  init();
})();
