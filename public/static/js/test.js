(() => {
  'use strict';

  const paperId = Number(window.VORTEX_PAPER_ID);
  const userId = Number(window.VORTEX_USER_ID || 0);
  const isLoggedIn = Boolean(window.VORTEX_IS_LOGGED_IN);
  const storageKey = `the-vortex-u${userId}-paper-${paperId}`;
  const guestStorageKey = `the-vortex-u0-paper-${paperId}`;
  const durationFallback = 120;

  const el = (id) => document.getElementById(id);
  const bootCard = el('testBootCard');
  const bootMsg = el('testBootMessage');
  const bootActions = el('testBootActions');
  const instructionsLayout = el('instructionsLayout');
  const testLayout = el('testLayout');
  const resultLayout = el('resultLayout');
  const agreeCheckbox = el('agreeCheckbox');
  const startExamBtn = el('startExamBtn');
  const headerBackLink = el('headerBackLink');
  const timerEl = el('timer');
  const timerBox = el('timerBox');
  const questionTimeSpentEl = el('questionTimeSpent');
  const questionCard = el('questionCard');
  const questionActionsDock = el('questionActionsDock');
  const pauseOverlayCard = el('pauseOverlayCard');
  const pauseTestBtn = el('pauseTestBtn');
  const resumeTestBtn = el('resumeTestBtn');
  const pauseExitBtn = el('pauseExitBtn');
  const questionText = el('questionText');
  const questionMedia = el('questionMedia');
  const optionsList = el('optionsList');
  const palette = el('questionPalette');
  const toast = el('toast');
  const reportModal = el('reportModal');

  let paper = null;
  let questions = [];
  let answers = {};
  let marked = [];
  let questionTimes = {};
  let questionTimeMs = {};
  let activeQNum = null;
  let activeQStartedAt = 0;
  let currentIndex = 0;
  let deadline = 0;
  let started = false;
  let paused = false;
  let remainingSecondsPaused = 0;
  let resultData = null;
  let timerInterval = null;
  let submitting = false;
  let pendingSubmit = false;
  let toastTimeout = null;
  let reportingQuestionNumber = null;
  let isBilingual = false;
  let currentLang = 'en';
  const langStorageKey = `the-vortex-lang-${paperId}`;
  let expandedSolutions = new Set();
  let showAllSolutions = false;

  function getQuestionText(q) {
    if (!isBilingual) return q.text || '';
    return currentLang === 'gu' ? (q.text_gu || q.text || '') : (q.text_en || q.text || '');
  }

  function getSolutionText(answer) {
    if (!answer) return '';
    if (!isBilingual) return answer.solution || '';
    return currentLang === 'gu'
      ? (answer.solution_gu || answer.solution || '')
      : (answer.solution_en || answer.solution || '');
  }

  function renderRichQuestion(targetEl, rawText) {
    if (window.VortexQuestionRenderer && typeof window.VortexQuestionRenderer.renderRichText === 'function') {
      window.VortexQuestionRenderer.renderRichText(targetEl, rawText);
    } else if (targetEl) {
      targetEl.textContent = rawText;
    }
  }

  function getOptionText(option) {
    if (!isBilingual) return option.text || '';
    return currentLang === 'gu'
      ? (option.text_gu || option.text || '')
      : (option.text_en || option.text || '');
  }

  function syncLanguageUI() {
    const iWrap = el('instructionsLangWrap');
    const qWrap = el('questionLangWrap');
    const rWrap = el('reviewLangWrap');
    if (iWrap) iWrap.hidden = !isBilingual;
    if (qWrap) qWrap.hidden = !isBilingual;
    if (rWrap) rWrap.hidden = !isBilingual;
    document.querySelectorAll('.lang-btn[data-lang]').forEach((btn) => {
      btn.classList.toggle('is-active', btn.dataset.lang === currentLang);
    });
  }

  function setLanguage(lang) {
    if (lang !== 'en' && lang !== 'gu') return;
    currentLang = lang;
    try { localStorage.setItem(langStorageKey, lang); } catch (_) {}
    syncLanguageUI();
    if (resultData) {
      renderReview();
    } else if (questions.length) {
      renderQuestion();
    }
  }

  function showToast(message) {
    toast.textContent = message;
    toast.classList.add('show');
    clearTimeout(toastTimeout);
    toastTimeout = setTimeout(() => toast.classList.remove('show'), 2200);
  }

  function hydrateQuestionTimes(rawTimes) {
    questionTimes = {};
    questionTimeMs = {};
    if (!rawTimes || typeof rawTimes !== 'object') return;
    Object.entries(rawTimes).forEach(([k, v]) => {
      const sec = Math.max(0, Math.round(Number(v) || 0));
      questionTimes[String(k)] = sec;
      questionTimeMs[String(k)] = sec * 1000;
    });
  }

  function formatQuestionClock(seconds) {
    const safe = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(safe / 3600);
    const m = Math.floor((safe % 3600) / 60);
    const s = safe % 60;
    if (h > 0) {
      return [h, m, s].map(v => String(v).padStart(2, '0')).join(':');
    }
    return [m, s].map(v => String(v).padStart(2, '0')).join(':');
  }

  function formatSpentLabel(seconds) {
    const safe = Math.max(0, Math.round(Number(seconds) || 0));
    const h = Math.floor(safe / 3600);
    const m = Math.floor((safe % 3600) / 60);
    const s = safe % 60;
    if (h > 0) return `${h}h ${m}m ${s}s`;
    if (m > 0) return `${m}m ${s}s`;
    return `${s}s`;
  }

  function flushActiveQuestionTime(roundOnSubmit = false) {
    if (!started || paused || resultData || activeQNum === null || activeQStartedAt <= 0) {
      return;
    }
    const now = Date.now();
    const delta = Math.max(0, now - activeQStartedAt);
    const key = String(activeQNum);
    questionTimeMs[key] = (questionTimeMs[key] || 0) + delta;
    const msVal = questionTimeMs[key];
    questionTimes[key] = Math.max(
      0,
      roundOnSubmit ? Math.round(msVal / 1000) : Math.floor(msVal / 1000)
    );
    activeQStartedAt = now;
  }

  function startQuestionClockFor(q) {
    flushActiveQuestionTime(false);
    if (started && !paused && !resultData && q) {
      activeQNum = q.number;
      const key = String(q.number);
      if (questionTimes[key] === undefined) questionTimes[key] = 0;
      if (questionTimeMs[key] === undefined) questionTimeMs[key] = 0;
      activeQStartedAt = Date.now();
    } else {
      activeQStartedAt = 0;
    }
  }

  function updateQuestionTimeUI() {
    if (!questionTimeSpentEl) return;
    const q = currentQuestion();
    if (!q) {
      questionTimeSpentEl.textContent = '00:00';
      return;
    }
    const key = String(q.number);
    let totalMs = questionTimeMs[key] ?? ((questionTimes[key] || 0) * 1000);
    if (started && !paused && !resultData && activeQNum === q.number && activeQStartedAt > 0) {
      totalMs += Math.max(0, Date.now() - activeQStartedAt);
    }
    questionTimeSpentEl.textContent = formatQuestionClock(Math.floor(totalMs / 1000));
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
    flushActiveQuestionTime();
    const remSec = paused
      ? Math.max(1, Number(remainingSecondsPaused || getPaperDurationSeconds()))
      : (deadline > 0
        ? Math.max(1, Math.ceil((deadline - Date.now()) / 1000))
        : getPaperDurationSeconds());
    try {
      localStorage.setItem(storageKey, JSON.stringify({
        started,
        paused,
        pendingSubmit,
        remainingSeconds: remSec,
        answers,
        marked,
        questionTimes,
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
    const filter = el('sectionFilter').value;
    const list = questions.filter(q => filter === 'all' || q.section === filter);
    const frag = document.createDocumentFragment();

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
      frag.appendChild(button);
    });
    palette.replaceChildren(frag);

    const listAnswered = list.filter(q => Boolean(answers[q.number])).length;
    const listReview = list.filter(q => isMarked(q.number)).length;
    const listUnanswered = list.length - listAnswered;
    if (el('legendAnsweredCount')) el('legendAnsweredCount').textContent = String(listAnswered);
    if (el('legendReviewCount')) el('legendReviewCount').textContent = String(listReview);
    if (el('legendUnansweredCount')) el('legendUnansweredCount').textContent = String(listUnanswered);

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

    startQuestionClockFor(q);
    updateQuestionTimeUI();
    el('questionCounter').textContent = `${currentIndex + 1} / ${questions.length}`;
    el('questionNumber').textContent = `Question ${q.number}`;
    el('questionSection').textContent = q.section || 'General';
    el('sectionName').textContent = q.section || 'General';
    renderRichQuestion(questionText, getQuestionText(q));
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
      const optText = getOptionText(option);
      if (optText) content.appendChild(document.createTextNode(optText));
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

  function isMobileViewport() {
    return window.matchMedia('(max-width: 760px)').matches;
  }

  function openPalette(container, backdropId) {
    if (isMobileViewport()) {
      container.classList.add('palette-open');
      el(backdropId).hidden = false;
    } else {
      container.classList.remove('palette-collapsed');
    }
  }

  function closePalette(container, backdropId) {
    if (isMobileViewport()) {
      container.classList.remove('palette-open');
      el(backdropId).hidden = true;
    } else {
      container.classList.add('palette-collapsed');
    }
  }

  function syncTestUrl() {
    const params = new URLSearchParams(window.location.search);
    const q = currentQuestion();
    if (q) params.set('q', String(q.number));
    const sec = el('sectionFilter')?.value || 'all';
    if (sec && sec !== 'all') params.set('section', sec);
    else params.delete('section');
    const qs = params.toString();
    window.history.replaceState(null, '', qs ? `${window.location.pathname}?${qs}` : window.location.pathname);
  }

  function goToQuestion(number) {
    if (paused) {
      showToast('Test is paused. Click Play (▶) or Resume Test to continue.');
      return;
    }
    const index = questions.findIndex(q => q.number === number);
    if (index < 0) return;
    currentIndex = index;
    renderQuestion();
    syncTestUrl();
    if (isMobileViewport()) closePalette(testLayout, 'paletteBackdrop');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function formatTime(seconds) {
    const safe = Math.max(0, seconds);
    const h = Math.floor(safe / 3600);
    const m = Math.floor((safe % 3600) / 60);
    const s = safe % 60;
    return [h, m, s].map(v => String(v).padStart(2, '0')).join(':');
  }

  function getPaperDurationSeconds() {
    if (paper && Number(paper.duration_seconds) > 0) {
      return Number(paper.duration_seconds);
    }
    return ((paper && Number(paper.duration_minutes)) || durationFallback) * 60;
  }

  function updateTimer() {
    if (paused) return;
    const remaining = Math.ceil((deadline - Date.now()) / 1000);
    const totalSec = getPaperDurationSeconds();
    const warnThreshold = Math.min(300, Math.max(30, Math.floor(totalSec * 0.25)));
    timerEl.textContent = formatTime(remaining);
    timerBox.classList.toggle('warning', remaining <= warnThreshold);
    updateQuestionTimeUI();
    if (remaining <= 0) {
      clearInterval(timerInterval);
      submitTest(true);
    }
  }

  function syncPauseUI() {
    if (pauseTestBtn) {
      pauseTestBtn.classList.toggle('is-paused', paused);
      pauseTestBtn.setAttribute('aria-pressed', paused ? 'true' : 'false');
      const label = paused ? 'Resume test' : 'Pause test';
      pauseTestBtn.title = label;
      pauseTestBtn.setAttribute('aria-label', label);
      const pauseIcon = pauseTestBtn.querySelector('.pause-icon');
      const playIcon = pauseTestBtn.querySelector('.play-icon');
      if (pauseIcon) pauseIcon.hidden = paused;
      if (playIcon) playIcon.hidden = !paused;
    }
    if (timerBox) {
      timerBox.classList.toggle('paused', paused);
      if (paused) timerBox.classList.remove('warning');
      const timerLabel = timerBox.querySelector('.timer-label');
      if (timerLabel) timerLabel.textContent = paused ? 'PAUSED' : 'TIME LEFT';
    }
    if (questionCard) questionCard.hidden = paused;
    if (questionActionsDock) questionActionsDock.hidden = paused;
    if (pauseOverlayCard) pauseOverlayCard.hidden = !paused;
    if (palette) palette.classList.toggle('is-paused', paused);
    if (paused) {
      const remSec = Math.max(1, Number(remainingSecondsPaused || getPaperDurationSeconds()));
      if (timerEl) timerEl.textContent = formatTime(remSec);
      const pausedTimeEl = el('pausedTimeValue');
      if (pausedTimeEl) pausedTimeEl.textContent = formatTime(remSec);
      const count = Object.keys(answers).filter(key => answers[key]).length;
      const pausedAnsEl = el('pausedAnsweredValue');
      if (pausedAnsEl) pausedAnsEl.textContent = `${count} / ${questions.length}`;
    }
  }

  function persistPauseToServer() {
    if (!isLoggedIn) return Promise.resolve();
    const remSec = Math.max(1, Number(remainingSecondsPaused || getPaperDurationSeconds()));
    return fetch(`/api/attempt/pause/${paperId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        answers,
        marked,
        question_times: questionTimes,
        remaining_seconds: remSec,
        current_index: currentIndex,
      }),
    }).catch(() => {});
  }

  function pauseTest() {
    if (!started || resultData || submitting || paused) return;
    flushActiveQuestionTime();
    activeQStartedAt = 0;
    const rem = deadline > 0
      ? Math.max(1, Math.ceil((deadline - Date.now()) / 1000))
      : Math.max(1, Number(remainingSecondsPaused || getPaperDurationSeconds()));
    remainingSecondsPaused = rem;
    paused = true;
    deadline = 0;
    clearInterval(timerInterval);
    timerInterval = null;
    saveState();
    persistPauseToServer();
    if (isMobileViewport()) closePalette(testLayout, 'paletteBackdrop');
    syncPauseUI();
    showToast('Test paused. Click Play (▶) anytime to resume.');
  }

  function resumeTest() {
    if (!started || resultData || submitting || !paused) return;
    const sec = Math.max(1, Number(remainingSecondsPaused || getPaperDurationSeconds()));
    paused = false;
    remainingSecondsPaused = 0;
    activeQNum = null;
    activeQStartedAt = 0;
    deadline = Date.now() + sec * 1000;
    saveState();
    if (isLoggedIn) {
      fetch(`/api/attempt/resume/${paperId}`, { method: 'POST' }).catch(() => {});
    }
    syncPauseUI();
    renderQuestion();
    updateTimer();
    timerInterval = setInterval(updateTimer, 1000);
    showToast('Test resumed.');
  }

  function setUpSectionFilter() {
    const select = el('sectionFilter');
    const reviewSelect = el('reviewSectionFilter');
    (paper.sections || []).forEach(section => {
      const option = document.createElement('option');
      option.value = section;
      option.textContent = section;
      select.appendChild(option);

      const rOption = document.createElement('option');
      rOption.value = section;
      rOption.textContent = section;
      reviewSelect.appendChild(rOption);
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
      syncTestUrl();
    });
    reviewSelect.addEventListener('change', renderReviewPalette);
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

  function openReportModal(questionNumber) {
    reportingQuestionNumber = questionNumber;
    el('reportTargetLabel').textContent = `${window.VORTEX_PAPER_TITLE} · Question ${questionNumber}`;
    el('reportNote').value = '';
    el('reportSubmitBtn').disabled = false;
    reportModal.hidden = false;
  }

  function closeReportModal() {
    reportModal.hidden = true;
    reportingQuestionNumber = null;
  }

  function renderResults(data) {
    flushActiveQuestionTime();
    activeQStartedAt = 0;
    resultData = data;
    started = true;
    paused = false;
    remainingSecondsPaused = 0;
    clearInterval(timerInterval);
    timerInterval = null;
    syncPauseUI();
    saveState();

    testLayout.classList.remove('palette-open');
    el('paletteBackdrop').hidden = true;
    resultLayout.classList.remove('palette-open');
    el('reviewPaletteBackdrop').hidden = true;
    document.body.classList.remove('instructions-mode');
    document.body.classList.add('result-mode');
    if (bootCard) bootCard.hidden = true;
    instructionsLayout.hidden = true;
    testLayout.hidden = true;
    resultLayout.hidden = false;
    timerBox.hidden = true;

    const deducted = Number((data.wrong * 0.25).toFixed(2));
    el('resultSubtitle').textContent = `${window.VORTEX_PAPER_TITLE} · ${data.attempted} attempted out of ${data.total} · Wrong answer deduction: -${deducted} marks (-0.25 each).`;

    const totalQ = Number(data.total || 0);
    const attemptedQ = Number(
      data.attempted ?? (Number(data.correct || 0) + Number(data.wrong || 0))
    );
    const scoreNum = Number(data.score ?? 0);
    const correctNum = Number(data.correct ?? 0);
    const percentageVal = totalQ > 0 ? Number(((scoreNum * 100) / totalQ).toFixed(2)) : 0;
    const accuracyVal = attemptedQ > 0 ? Number(((correctNum * 100) / attemptedQ).toFixed(2)) : 0;

    const stats = el('resultStats');
    const statCards = [
      buildStat('Score', `${data.score} / ${data.max_score}`),
      buildStat('Correct', data.correct),
      buildStat('Incorrect', data.wrong),
      buildStat('Unanswered', data.unanswered),
      buildStat('Percentage', `${percentageVal}%`),
      buildStat('Accuracy', `${accuracyVal}%`),
    ];
    if (typeof data.total_time_seconds === 'number' && data.total_time_seconds >= 0) {
      statCards.push(buildStat('Time Taken', formatSpentLabel(data.total_time_seconds)));
    }
    stats.replaceChildren(...statCards);
    el('reviewFilter').value = 'all';
    expandedSolutions.clear();
    showAllSolutions = false;
    syncAllSolutionsToggleUI();
    renderReviewPalette();
    renderReview();
    clearPaperOfflineCache();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function scrollToReviewQuestion(number) {
    let targetCard = document.getElementById(`review-q-${number}`);
    if (!targetCard) {
      el('reviewFilter').value = 'all';
      renderReview();
      targetCard = document.getElementById(`review-q-${number}`);
    }
    if (isMobileViewport()) closePalette(resultLayout, 'reviewPaletteBackdrop');
    if (!targetCard) return;
    targetCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
    targetCard.classList.remove('is-highlighted');
    void targetCard.offsetWidth;
    targetCard.classList.add('is-highlighted');
  }

  function renderReviewPalette() {
    const reviewPalette = el('reviewPalette');
    if (!reviewPalette || !resultData || !questions.length) return;
    const sectionFilter = el('reviewSectionFilter').value;
    const reviewItems = Array.isArray(resultData.review) ? resultData.review : [];
    const resultByNumber = new Map(reviewItems.map(item => [Number(item.number), item]));
    const list = questions.filter(q => sectionFilter === 'all' || q.section === sectionFilter);
    const frag = document.createDocumentFragment();

    let corrCnt = 0;
    let incorrCnt = 0;
    let markedCnt = 0;
    let unansCnt = 0;

    list.forEach((q) => {
      const answer = resultByNumber.get(Number(q.number));
      const status = !answer || answer.selected === null ? 'unanswered' : (answer.is_correct ? 'correct' : 'incorrect');
      if (status === 'correct') corrCnt++;
      else if (status === 'incorrect') incorrCnt++;
      else unansCnt++;
      if (isMarked(q.number)) markedCnt++;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'palette-button';
      button.textContent = q.number;
      if (status === 'correct') button.classList.add('answered');
      else if (status === 'incorrect') button.classList.add('incorrect');
      if (isMarked(q.number)) button.classList.add('review-marked');
      button.setAttribute('aria-label', `Jump to review question ${q.number}`);
      button.addEventListener('click', () => scrollToReviewQuestion(q.number));
      frag.appendChild(button);
    });
    reviewPalette.replaceChildren(frag);

    if (el('reviewLegendCorrect')) el('reviewLegendCorrect').textContent = String(corrCnt);
    if (el('reviewLegendIncorrect')) el('reviewLegendIncorrect').textContent = String(incorrCnt);
    if (el('reviewLegendMarked')) el('reviewLegendMarked').textContent = String(markedCnt);
    if (el('reviewLegendUnanswered')) el('reviewLegendUnanswered').textContent = String(unansCnt);

    const summaryEl = el('reviewSectionSummary');
    if (summaryEl) {
      const bySection = new Map();
      questions.forEach((q) => {
        const sec = q.section || 'General';
        if (!bySection.has(sec)) {
          bySection.set(sec, { correct: 0, incorrect: 0, unanswered: 0, total: 0 });
        }
        const entry = bySection.get(sec);
        entry.total++;
        const ans = resultByNumber.get(Number(q.number));
        if (!ans || ans.selected === null) entry.unanswered++;
        else if (ans.is_correct) entry.correct++;
        else entry.incorrect++;
      });

      const sFrag = document.createDocumentFragment();
      const head = document.createElement('div');
      head.className = 'review-section-summary-head';
      head.textContent = 'Section-wise Score';
      sFrag.appendChild(head);

      bySection.forEach((counts, secName) => {
        const row = document.createElement('div');
        row.className = 'review-section-summary-row';
        const nameEl = document.createElement('span');
        nameEl.className = 'review-section-summary-name';
        nameEl.textContent = secName;

        const numsEl = document.createElement('span');
        numsEl.className = 'review-section-summary-nums';

        const cBadge = document.createElement('span');
        cBadge.className = 'sec-stat-pill is-correct';
        cBadge.title = 'Correct';
        cBadge.textContent = `✓ ${counts.correct}`;

        const wBadge = document.createElement('span');
        wBadge.className = 'sec-stat-pill is-incorrect';
        wBadge.title = 'Incorrect';
        wBadge.textContent = `✕ ${counts.incorrect}`;

        const uBadge = document.createElement('span');
        uBadge.className = 'sec-stat-pill is-unanswered';
        uBadge.title = 'Not answered';
        uBadge.textContent = `– ${counts.unanswered}`;

        numsEl.append(cBadge, wBadge, uBadge);
        row.append(nameEl, numsEl);
        sFrag.appendChild(row);
      });

      summaryEl.replaceChildren(sFrag);
      summaryEl.hidden = bySection.size === 0;
    }
  }

  function isSolutionExpanded(qNum) {
    return showAllSolutions || expandedSolutions.has(Number(qNum));
  }

  function syncAllSolutionsToggleUI() {
    const toggleAllBtn = el('toggleAllSolutionsBtn');
    if (!toggleAllBtn) return;
    const panels = Array.from(document.querySelectorAll('#reviewList .review-solution-panel'));
    const allOpen = showAllSolutions || (panels.length > 0 && panels.every(p => !p.hidden));
    toggleAllBtn.textContent = allOpen ? 'Hide All Solutions ▴' : '💡 Show All Solutions';
    toggleAllBtn.setAttribute('aria-pressed', allOpen ? 'true' : 'false');
    toggleAllBtn.classList.toggle('is-active', allOpen);
  }

  function buildSolutionPanel(q, answer, validCorrectSet, status, spentLabel) {
    const qNum = Number(q.number);
    const isOpen = isSolutionExpanded(qNum);
    const panel = document.createElement('div');
    panel.className = 'review-solution-panel';
    panel.dataset.solutionPanel = String(qNum);
    panel.hidden = !isOpen;

    const head = document.createElement('div');
    head.className = 'review-solution-head';
    const title = document.createElement('strong');
    title.className = 'review-solution-title';
    title.textContent = `💡 Solution · Q.${qNum}`;
    const marksBadge = document.createElement('span');
    marksBadge.className = `review-solution-marks ${status}`;
    marksBadge.textContent = status === 'correct'
      ? '+1 mark · Correct'
      : status === 'incorrect'
        ? '-0.25 mark · Incorrect'
        : '0 marks · Not answered';
    head.append(title, marksBadge);
    panel.appendChild(head);

    const answerBox = document.createElement('div');
    answerBox.className = 'review-solution-answer-box';
    const answerHeading = document.createElement('div');
    answerHeading.className = 'review-solution-sublabel';
    answerHeading.textContent = 'Correct Answer';
    answerBox.appendChild(answerHeading);

    const correctOptions = (q.options || []).filter(opt => validCorrectSet.has(Number(opt.id)));
    if (correctOptions.length) {
      correctOptions.forEach((opt) => {
        const optRow = document.createElement('div');
        optRow.className = 'review-solution-correct-item';
        const optLabel = getOptionText(opt);
        const optTxt = document.createElement('div');
        optTxt.textContent = optLabel ? `Option ${opt.id}: ${optLabel}` : `Option ${opt.id}`;
        optRow.appendChild(optTxt);
        if (opt.images?.length) appendImages(optRow, opt.images);
        answerBox.appendChild(optRow);
      });
    } else {
      const noKey = document.createElement('div');
      noKey.className = 'review-solution-muted';
      noKey.textContent = 'Answer key is not available for this question.';
      answerBox.appendChild(noKey);
    }
    panel.appendChild(answerBox);
    return panel;
  }

  function renderReview() {
    if (!resultData || !questions.length) return;
    const filter = el('reviewFilter').value;
    const reviewItems = Array.isArray(resultData.review) ? resultData.review : [];
    const resultByNumber = new Map(reviewItems.map(item => [Number(item.number), item]));
    const list = el('reviewList');
    const frag = document.createDocumentFragment();

    questions.forEach((q) => {
      const answer = resultByNumber.get(Number(q.number));
      if (!answer) return;
      const status = answer.selected === null ? 'unanswered' : (answer.is_correct ? 'correct' : 'incorrect');
      const questionMarked = isMarked(q.number);
      if (filter === 'marked') {
        if (!questionMarked) return;
      } else if (filter !== 'all' && filter !== status && !(filter === 'wrong' && status === 'incorrect')) {
        return;
      }

      const card = document.createElement('article');
      card.className = `review-card ${status}`;
      card.id = `review-q-${q.number}`;
      const head = document.createElement('div');
      head.className = 'review-card-head';
      const label = document.createElement('span');
      label.className = 'review-q-label';
      label.textContent = `Q.${q.number} · ${q.section}`;

      const headRight = document.createElement('div');
      headRight.className = 'review-head-actions';
      const rawSpent = answer.time_spent_seconds !== undefined && answer.time_spent_seconds !== null
        ? answer.time_spent_seconds
        : (resultData.question_times ? resultData.question_times[String(q.number)] : null);
      const hasSpentTime = rawSpent !== null && rawSpent !== undefined;
      const spentLabel = hasSpentTime ? formatSpentLabel(rawSpent) : 'Not recorded';

      const timeBadge = document.createElement('span');
      timeBadge.className = `review-time-badge${hasSpentTime ? '' : ' is-unrecorded'}`;
      timeBadge.title = 'Time spent on this question during the test';
      timeBadge.textContent = `⏱ Time spent: ${spentLabel}`;
      headRight.appendChild(timeBadge);

      if (questionMarked) {
        const markBadge = document.createElement('span');
        markBadge.className = 'review-marked-badge';
        markBadge.textContent = '★ Marked';
        headRight.appendChild(markBadge);
      }
      const badge = document.createElement('span');
      badge.className = `review-status ${status}`;
      badge.textContent = status === 'correct' ? 'Correct' : status === 'incorrect' ? 'Incorrect' : 'Not answered';

      const rptBtn = document.createElement('button');
      rptBtn.type = 'button';
      rptBtn.className = 'report-btn report-btn-sm';
      rptBtn.textContent = '⚑ Report';
      rptBtn.addEventListener('click', () => openReportModal(q.number));

      headRight.append(badge, rptBtn);
      head.append(label, headRight);
      card.appendChild(head);

      const qDisplayText = getQuestionText(q);
      if (qDisplayText) {
        const prompt = document.createElement('div');
        prompt.className = 'review-q-text';
        renderRichQuestion(prompt, qDisplayText);
        card.appendChild(prompt);
      }
      if (q.stem_images?.length) {
        const media = document.createElement('div');
        media.className = 'question-media';
        appendImages(media, q.stem_images);
        card.appendChild(media);
      }

      const validCorrectSet = new Set(
        Array.isArray(answer.correct_options) && answer.correct_options.length
          ? answer.correct_options.map(Number)
          : (answer.correct_option !== null && answer.correct_option !== undefined ? [Number(answer.correct_option)] : [])
      );
      const optionBox = document.createElement('div');
      optionBox.className = 'review-options';
      (q.options || []).forEach((option) => {
        const row = document.createElement('div');
        row.className = 'review-option';
        if (validCorrectSet.has(Number(option.id))) row.classList.add('is-correct');
        if (option.id === answer.selected && !validCorrectSet.has(Number(answer.selected))) row.classList.add('is-selected-wrong');
        const text = document.createElement('div');
        text.textContent = `${option.id}. ${getOptionText(option)}`;
        row.appendChild(text);
        if (option.images?.length) appendImages(row, option.images);
        optionBox.appendChild(row);
      });
      card.appendChild(optionBox);

      const correctDisplay = validCorrectSet.size
        ? Array.from(validCorrectSet).join(' or ')
        : 'Not available';
      const footerRow = document.createElement('div');
      footerRow.className = 'review-card-footer';

      const answerLine = document.createElement('p');
      answerLine.className = 'review-result-answer';
      answerLine.textContent = `Your answer: ${answer.selected === null ? 'Not answered' : answer.selected} · Correct answer: ${correctDisplay} · Time spent: ${spentLabel}`;

      footerRow.append(answerLine);
      card.append(footerRow);
      frag.appendChild(card);
    });

    if (!frag.children.length) {
      const empty = document.createElement('p');
      empty.className = 'empty-search';
      empty.textContent = 'No questions match this filter.';
      frag.appendChild(empty);
    }
    list.replaceChildren(frag);
    syncAllSolutionsToggleUI();
  }

  async function redirectToLoginForResult() {
    flushActiveQuestionTime(true);
    activeQStartedAt = 0;
    saveState();
    try {
      const res = await fetch(`/api/pending-submit/${paperId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ answers, marked, question_times: questionTimes }),
      });
      const data = await res.json().catch(() => ({}));
      window.location.href = data.redirect || `/login?next=${encodeURIComponent('/test/' + paperId)}&from_submit=1`;
    } catch (_) {
      window.location.href = `/login?next=${encodeURIComponent('/test/' + paperId)}&from_submit=1`;
    }
  }

  async function submitTest(auto = false, silent = false) {
    if (submitting || resultData) return;
    if (!auto && !window.confirm('Submit this paper now? You will need to login/verify to view your score and response sheet.')) return;
    flushActiveQuestionTime(true);
    activeQStartedAt = 0;
    submitting = true;
    clearInterval(timerInterval);
    el('submitBtn').disabled = true;
    if (!silent) {
      showToast('Submitting your paper…');
    }

    if (!isLoggedIn) {
      await redirectToLoginForResult();
      return;
    }

    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      submitting = false;
      pendingSubmit = true;
      saveState();
      el('submitBtn').disabled = false;
      if (!silent) {
        showToast('No internet connection. Your answers are saved locally — will auto-submit when back online, or click Submit again.');
        if (!testLayout.hidden && !paused && deadline > 0) {
          updateTimer();
          timerInterval = setInterval(updateTimer, 1000);
        }
      }
      return;
    }

    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timeoutId = controller ? setTimeout(() => controller.abort(), 15000) : null;
    try {
      const response = await fetch(`/api/submit/${paperId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ answers, marked, question_times: questionTimes }),
        signal: controller ? controller.signal : undefined,
      });
      if (timeoutId) clearTimeout(timeoutId);
      if (response.status === 401) {
        await redirectToLoginForResult();
        return;
      }
      if (!response.ok) throw new Error('Unable to submit the paper.');
      const data = await response.json();
      pendingSubmit = false;
      if (silent) {
        resultData = data;
        saveState();
      } else {
        renderResults(data);
      }
    } catch (error) {
      if (timeoutId) clearTimeout(timeoutId);
      submitting = false;
      pendingSubmit = true;
      saveState();
      el('submitBtn').disabled = false;
      if (!silent) {
        const msg = (error && error.name === 'AbortError')
          ? 'Network is too slow. Your answers are saved locally — will auto-submit when stable, or click Submit again.'
          : (error.message || 'Submission failed. Your answers are saved locally — please try again.');
        showToast(msg);
        if (bootCard && !bootCard.hidden) {
          if (bootMsg) bootMsg.textContent = msg;
          if (bootActions) bootActions.hidden = false;
          return;
        }
        if (!testLayout.hidden && deadline > 0) {
          updateTimer();
          timerInterval = setInterval(updateTimer, 1000);
        }
      }
    }
  }

  function startExam() {
    if (started || resultData) return;
    started = true;
    paused = false;
    remainingSecondsPaused = 0;
    deadline = Date.now() + getPaperDurationSeconds() * 1000;
    saveState();
    fetch(`/api/attempt/start/${paperId}`, { method: 'POST' }).catch(() => {});

    testLayout.classList.remove('palette-open');
    el('paletteBackdrop').hidden = true;
    resultLayout.classList.remove('palette-open');
    el('reviewPaletteBackdrop').hidden = true;
    document.body.classList.remove('instructions-mode');
    if (bootCard) bootCard.hidden = true;
    instructionsLayout.hidden = true;
    resultLayout.hidden = true;
    testLayout.hidden = false;
    timerBox.hidden = false;

    syncPauseUI();
    renderQuestion();
    updateTimer();
    timerInterval = setInterval(updateTimer, 1000);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function wireActions() {
    agreeCheckbox.addEventListener('change', () => {
      startExamBtn.disabled = !agreeCheckbox.checked;
      startExamBtn.classList.toggle('is-ready', agreeCheckbox.checked);
    });

    startExamBtn.addEventListener('click', () => {
      if (!agreeCheckbox.checked) return;
      startExam();
    });

    if (pauseTestBtn) {
      pauseTestBtn.addEventListener('click', () => {
        if (paused) resumeTest();
        else pauseTest();
      });
    }
    if (resumeTestBtn) {
      resumeTestBtn.addEventListener('click', () => resumeTest());
    }
    if (pauseExitBtn) {
      pauseExitBtn.addEventListener('click', async (event) => {
        if (started && !resultData && paused) {
          event.preventDefault();
          saveState();
          await persistPauseToServer();
          window.location.href = pauseExitBtn.href;
        }
      });
    }

    headerBackLink.addEventListener('click', async (event) => {
      if (started && !resultData) {
        event.preventDefault();
        if (!paused) {
          pauseTest();
        } else {
          saveState();
        }
        await persistPauseToServer();
        window.location.href = headerBackLink.href;
      }
    });

    el('previousBtn').addEventListener('click', () => {
      if (currentIndex > 0) {
        currentIndex--;
        renderQuestion();
        if (window.scrollY > 20) window.scrollTo({ top: 0, behavior: 'smooth' });
      }
    });
    el('nextBtn').addEventListener('click', () => {
      if (currentIndex < questions.length - 1) {
        currentIndex++;
        renderQuestion();
        if (window.scrollY > 20) window.scrollTo({ top: 0, behavior: 'smooth' });
      }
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
    el('paletteOpenBtn').addEventListener('click', () => openPalette(testLayout, 'paletteBackdrop'));
    el('paletteHideBtn').addEventListener('click', () => closePalette(testLayout, 'paletteBackdrop'));
    el('paletteBackdrop').addEventListener('click', () => closePalette(testLayout, 'paletteBackdrop'));
    el('reviewPaletteOpenBtn').addEventListener('click', () => openPalette(resultLayout, 'reviewPaletteBackdrop'));
    el('reviewPaletteHideBtn').addEventListener('click', () => closePalette(resultLayout, 'reviewPaletteBackdrop'));
    el('reviewPaletteBackdrop').addEventListener('click', () => closePalette(resultLayout, 'reviewPaletteBackdrop'));
    el('reviewFilter').addEventListener('change', renderReview);
    const toggleAllSolBtn = el('toggleAllSolutionsBtn');
    if (toggleAllSolBtn) {
      toggleAllSolBtn.addEventListener('click', () => {
        const panels = Array.from(document.querySelectorAll('#reviewList .review-solution-panel'));
        const currentlyAllOpen = showAllSolutions || (panels.length > 0 && panels.every(p => !p.hidden));
        showAllSolutions = !currentlyAllOpen;
        expandedSolutions.clear();
        panels.forEach((panel) => {
          const qNum = Number(panel.dataset.solutionPanel);
          if (showAllSolutions) expandedSolutions.add(qNum);
          panel.hidden = !showAllSolutions;
          const btn = panel.parentElement?.querySelector(`.review-solution-btn[data-solution-btn="${qNum}"]`);
          if (btn) {
            btn.classList.toggle('is-open', showAllSolutions);
            btn.setAttribute('aria-expanded', showAllSolutions ? 'true' : 'false');
            btn.textContent = showAllSolutions ? 'Hide Solution ▴' : '💡 Solution ▾';
          }
        });
        syncAllSolutionsToggleUI();
      });
    }
    document.querySelectorAll('.lang-btn[data-lang]').forEach((btn) => {
      btn.addEventListener('click', () => setLanguage(btn.dataset.lang));
    });

    el('reportCloseBtn').addEventListener('click', closeReportModal);
    el('reportCancelBtn').addEventListener('click', closeReportModal);
    el('reportModalBackdrop').addEventListener('click', closeReportModal);

    el('reportForm').addEventListener('submit', async (event) => {
      event.preventDefault();
      if (!reportingQuestionNumber) return;
      const submitBtn = el('reportSubmitBtn');
      submitBtn.disabled = true;
      try {
        const res = await fetch('/api/report', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            paper_id: paperId,
            question_number: reportingQuestionNumber,
            issue_type: el('reportIssueType').value,
            note: el('reportNote').value,
          }),
        });
        if (!res.ok) throw new Error('Could not submit report.');
        const reportedQ = reportingQuestionNumber;
        closeReportModal();
        showToast(`Report submitted for Question ${reportedQ}. Thank you!`);
      } catch (err) {
        submitBtn.disabled = false;
        showToast(err.message || 'Failed to submit report.');
      }
    });

    function syncOnlineStatus(fromEvent = false) {
      const offlineBanner = el('offlineNoticeBanner');
      const isOffline = typeof navigator !== 'undefined' && navigator.onLine === false;
      if (offlineBanner) {
        offlineBanner.hidden = !isOffline;
      }
      if (fromEvent && started && !resultData) {
        if (isOffline) {
          saveState();
          showToast('Internet disconnected. Your answers & timer are saved locally.');
        } else {
          if (pendingSubmit && !submitting) {
            showToast('Back online — submitting your saved answers…');
            submitTest(true, false);
            return;
          }
          if (paused) persistPauseToServer();
          showToast('Back online — your test progress is synced.');
        }
      }
    }

    window.addEventListener('offline', () => syncOnlineStatus(true));
    window.addEventListener('online', () => syncOnlineStatus(true));
    syncOnlineStatus(false);

    // If the user leaves, closes, refreshes, or loses connection after starting:
    // never auto-submit; save progress as paused so they can continue where they stopped.
    window.addEventListener('pagehide', () => {
      if (started && !resultData && !submitting) {
        flushActiveQuestionTime(true);
        const rem = paused
          ? Math.max(1, Number(remainingSecondsPaused || getPaperDurationSeconds()))
          : (deadline > 0
            ? Math.max(1, Math.ceil((deadline - Date.now()) / 1000))
            : Math.max(1, Number(getPaperDurationSeconds())));
        paused = true;
        remainingSecondsPaused = rem;
        deadline = 0;
        saveState();
        if (isLoggedIn && navigator.sendBeacon) {
          navigator.sendBeacon(
            `/api/attempt/pause/${paperId}`,
            new Blob(
              [
                JSON.stringify({
                  answers,
                  marked,
                  question_times: questionTimes,
                  remaining_seconds: rem,
                  current_index: currentIndex,
                }),
              ],
              { type: 'application/json' },
            ),
          );
        }
      }
    });
  }

  function collectPaperImageUrls() {
    const urls = new Set();
    questions.forEach((q) => {
      (q.stem_images || []).forEach((p) => { if (p) urls.add(`/static/${p}`); });
      (q.options || []).forEach((opt) => {
        (opt.images || []).forEach((p) => { if (p) urls.add(`/static/${p}`); });
      });
    });
    return Array.from(urls);
  }

  function precachePaperForOffline() {
    const imgUrls = collectPaperImageUrls();
    const allUrls = [window.location.pathname, ...imgUrls];
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).then((reg) => {
        const sw = reg.active || reg.waiting || reg.installing;
        if (sw) {
          sw.postMessage({ type: 'PRECACHE_PAPER', urls: allUrls });
        }
        navigator.serviceWorker.ready.then((readyReg) => {
          if (readyReg.active) {
            readyReg.active.postMessage({ type: 'PRECACHE_PAPER', urls: allUrls });
          }
        }).catch(() => {});
      }).catch(() => {});
    }
    // Also warm browser image cache immediately in background
    imgUrls.forEach((src) => {
      const img = new Image();
      img.src = src;
    });
  }

  function clearPaperOfflineCache() {
    const imgUrls = collectPaperImageUrls();
    if (!imgUrls.length || !('serviceWorker' in navigator)) return;
    navigator.serviceWorker.ready.then((reg) => {
      if (reg.active) {
        reg.active.postMessage({ type: 'CLEAR_PAPER_CACHE', urls: imgUrls });
      }
    }).catch(() => {});
  }

  async function init() {
    try {
      if (window.VORTEX_INITIAL_PAPER && Number(window.VORTEX_INITIAL_PAPER.id) === paperId) {
        paper = window.VORTEX_INITIAL_PAPER;
      } else {
        const response = await fetch(`/api/paper/${paperId}`);
        if (!response.ok) throw new Error('Could not load this paper.');
        paper = await response.json();
      }
      questions = paper.questions || [];
      if (!questions.length) throw new Error('This paper has no questions.');
      precachePaperForOffline();
      isBilingual = Boolean(paper.bilingual || questions.some(q => q.text_en && q.text_gu));
      try {
        const savedLang = localStorage.getItem(langStorageKey);
        if (savedLang === 'en' || savedLang === 'gu') currentLang = savedLang;
      } catch (_) {}
      syncLanguageUI();

      const saved = readSavedState();
      const serverAttempt = paper.attempt || null;
      const serverResetForReattempt = Boolean(
        isLoggedIn && serverAttempt && !serverAttempt.submitted && !serverAttempt.started
      );
      if (serverResetForReattempt) {
        try { localStorage.removeItem(storageKey); } catch (_) {}
      }

      if (isLoggedIn && serverAttempt && serverAttempt.submitted && serverAttempt.result) {
        answers = serverAttempt.answers || {};
        marked = serverAttempt.marked || [];
        hydrateQuestionTimes(serverAttempt.result.question_times || serverAttempt.question_times || {});
        started = true;
        paused = false;
        resultData = serverAttempt.result;
        try { localStorage.removeItem(guestStorageKey); } catch (_) {}
      } else if (isLoggedIn && serverAttempt && serverAttempt.started && serverAttempt.paused) {
        answers = serverAttempt.answers || (saved && saved.answers) || {};
        marked = serverAttempt.marked || (saved && saved.marked) || [];
        const pausedTimes = (serverAttempt.question_times && Object.keys(serverAttempt.question_times).length)
          ? serverAttempt.question_times
          : ((saved && saved.questionTimes) || {});
        hydrateQuestionTimes(pausedTimes);
        currentIndex = Math.max(
          0,
          Math.min(questions.length - 1, Number(serverAttempt.current_index ?? (saved && saved.currentIndex) ?? 0))
        );
        remainingSecondsPaused = Math.max(
          1,
          Number(serverAttempt.remaining_seconds || (saved && saved.remainingSeconds) || getPaperDurationSeconds())
        );
        started = true;
        paused = true;
        deadline = 0;
        resultData = null;
      } else if (saved && !serverResetForReattempt) {
        answers = saved.answers || {};
        marked = saved.marked || [];
        hydrateQuestionTimes(saved.questionTimes || {});
        currentIndex = Math.max(0, Math.min(questions.length - 1, Number(saved.currentIndex || 0)));
        deadline = Number(saved.deadline || 0);
        started = Boolean(saved.started || (serverAttempt && serverAttempt.started));
        paused = Boolean(saved.paused && (!serverAttempt || !serverAttempt.started || serverAttempt.paused));
        pendingSubmit = Boolean(saved.pendingSubmit);
        remainingSecondsPaused = paused
          ? Math.max(1, Number(saved.remainingSeconds || getPaperDurationSeconds()))
          : 0;
        const validSavedResult = saved.result && Array.isArray(saved.result.review) ? saved.result : null;
        resultData = isLoggedIn ? validSavedResult : null;
      } else if (serverAttempt && serverAttempt.started) {
        hydrateQuestionTimes(serverAttempt.question_times || {});
        started = true;
      } else if (isLoggedIn && userId > 0) {
        try {
          const guestRaw = localStorage.getItem(guestStorageKey);
          if (guestRaw) {
            const guestSaved = JSON.parse(guestRaw);
            if (guestSaved && guestSaved.started) {
              answers = guestSaved.answers || {};
              marked = guestSaved.marked || [];
              hydrateQuestionTimes(guestSaved.questionTimes || {});
              started = true;
              localStorage.removeItem(guestStorageKey);
            }
          }
        } catch (_) {}
      }

      setUpSectionFilter();
      wireActions();

      const urlParams = new URLSearchParams(window.location.search);
      const urlSection = urlParams.get('section');
      if (urlSection && Array.isArray(paper.sections) && paper.sections.includes(urlSection)) {
        el('sectionFilter').value = urlSection;
        el('reviewSectionFilter').value = urlSection;
      }
      const urlQ = Number(urlParams.get('q') || 0);
      if (urlQ > 0) {
        const idx = questions.findIndex(q => q.number === urlQ);
        if (idx >= 0) currentIndex = idx;
      }

      if (isLoggedIn && resultData) {
        renderResults(resultData);
        return;
      }

      // If started previously (e.g., refreshed, disconnected, or paused),
      // never auto-submit; restore into Resume screen so user can continue where they stopped.
      if (started) {
        if (!paused) {
          const rem = deadline > 0
            ? Math.max(1, Math.ceil((deadline - Date.now()) / 1000))
            : Math.max(1, Number((saved && saved.remainingSeconds) || getPaperDurationSeconds()));
          paused = true;
          remainingSecondsPaused = rem;
          deadline = 0;
          saveState();
        }
        document.body.classList.remove('result-mode', 'instructions-mode');
        if (bootCard) bootCard.hidden = true;
        instructionsLayout.hidden = true;
        resultLayout.hidden = true;
        testLayout.hidden = false;
        timerBox.hidden = false;
        renderQuestion();
        syncPauseUI();
        return;
      }

      // Fresh visit: show Instructions screen first; timer stays paused until Continue is clicked.
      document.body.classList.remove('result-mode');
      document.body.classList.add('instructions-mode');
      if (bootCard) bootCard.hidden = true;
      timerBox.hidden = true;
      instructionsLayout.hidden = false;
      testLayout.hidden = true;
      resultLayout.hidden = true;
    } catch (error) {
      document.body.classList.remove('result-mode', 'instructions-mode');
      instructionsLayout.hidden = true;
      testLayout.hidden = true;
      resultLayout.hidden = true;
      if (timerBox) timerBox.hidden = true;
      if (bootCard) bootCard.hidden = false;
      if (bootMsg) bootMsg.textContent = error.message || 'Something went wrong while loading this paper.';
      if (bootActions) bootActions.hidden = false;
      questionText.textContent = error.message || 'Something went wrong while loading the test.';
    }
  }

  init();
})();
