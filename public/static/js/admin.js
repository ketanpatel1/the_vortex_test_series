(() => {
  'use strict';

  const el = (id) => document.getElementById(id);
  const toast = el('toast');
  let toastTimer = null;

  let papersCache = [];
  let questionsCache = [];
  let usersCache = [];
  let reportsCache = [];
  let attemptsCache = [];
  let updatesCache = [];
  let quotesCache = [];
  let boxesCache = [];
  let infoPointsCache = [];
  let infoMetaCache = {};
  let feedbacksCache = [];
  let activeFeedbackFilter = 'all';
  let editingQuoteId = null;
  let activeInfoSection = 'contact';
  let editingInfoPointId = null;
  let currentPaperId = null;
  let editingModalPaperId = null;
  let activeCategory = 'all';
  let editingUserId = null;

  const pageState = {
    questions: 1,
    users: 1,
    reports: 1,
    attempts: 1,
  };
  let activeTab = 'questionsTab';
  let allOptsExpanded = false;

  const TAB_TO_QUERY = {
    questionsTab: 'questions',
    updatesTab: 'updates',
    usersTab: 'users',
    reportsTab: 'reports',
    attemptsTab: 'attempts',
  };
  const QUERY_TO_TAB = {
    questions: 'questionsTab',
    updates: 'updatesTab',
    users: 'usersTab',
    reports: 'reportsTab',
    attempts: 'attemptsTab',
  };

  function syncAdminUrl({ push = false } = {}) {
    const params = new URLSearchParams();
    const tabName = TAB_TO_QUERY[activeTab] || 'questions';
    let basePath = '/admin';

    if (activeTab === 'questionsTab') {
      if (currentPaperId) {
        basePath = `/admin/paper/${currentPaperId}`;
        const qTerm = (el('adminQSearch')?.value || '').trim();
        if (qTerm) params.set('q', qTerm);
        const size = Number(el('adminQPageSize')?.value || 20);
        if (size !== 20) params.set('size', String(size));
        if (pageState.questions > 1) params.set('page', String(pageState.questions));
      } else {
        if (activeCategory !== 'all') params.set('series', activeCategory);
        const pTerm = (el('adminPaperSearch')?.value || '').trim();
        if (pTerm) params.set('q', pTerm);
      }
    } else {
      params.set('tab', tabName);
      if (pageState[tabName] > 1) params.set('page', String(pageState[tabName]));
    }

    const qs = params.toString();
    const nextUrl = qs ? `${basePath}?${qs}` : basePath;
    if (push) {
      window.history.pushState(null, '', nextUrl);
    } else {
      window.history.replaceState(null, '', nextUrl);
    }
  }

  function paginateSlice(items, page, pageSize) {
    const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
    const safePage = Math.min(Math.max(1, page), totalPages);
    const start = (safePage - 1) * pageSize;
    return {
      slice: items.slice(start, start + pageSize),
      page: safePage,
      totalPages,
      start,
    };
  }

  function renderPagination(containerId, totalItems, currentPage, pageSize, onPageChange) {
    const container = el(containerId);
    if (!container) return;
    container.replaceChildren();
    if (totalItems === 0) return;

    const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
    const startIdx = (currentPage - 1) * pageSize + 1;
    const endIdx = Math.min(totalItems, currentPage * pageSize);

    const info = document.createElement('span');
    info.className = 'admin-pagination-info';
    info.textContent = `Showing ${startIdx}–${endIdx} of ${totalItems}`;

    const btns = document.createElement('div');
    btns.className = 'admin-pagination-btns';

    const makeBtn = (label, targetPage, disabled = false, active = false) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `admin-page-btn${active ? ' is-active' : ''}`;
      btn.textContent = label;
      btn.disabled = disabled;
      if (!disabled && !active) {
        btn.addEventListener('click', () => onPageChange(targetPage));
      }
      return btn;
    };

    btns.appendChild(makeBtn('← Prev', currentPage - 1, currentPage <= 1));

    const pagesToShow = new Set([1, totalPages, currentPage - 1, currentPage, currentPage + 1]);
    const sortedPages = Array.from(pagesToShow)
      .filter((p) => p >= 1 && p <= totalPages)
      .sort((a, b) => a - b);

    let prev = 0;
    sortedPages.forEach((p) => {
      if (p - prev > 1) {
        const dots = document.createElement('span');
        dots.textContent = '…';
        dots.style.padding = '0 4px';
        btns.appendChild(dots);
      }
      btns.appendChild(makeBtn(String(p), p, false, p === currentPage));
      prev = p;
    });

    btns.appendChild(makeBtn('Next →', currentPage + 1, currentPage >= totalPages));
    container.append(info, btns);
  }

  function showToast(msg) {
    toast.textContent = msg;
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('show'), 2600);
  }

  async function apiJson(url, options = {}) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Request failed');
    return data;
  }

  // Tabs
  function activateTab(tabId, { skipLoad = false } = {}) {
    activeTab = tabId;
    document.querySelectorAll('.admin-header-row .admin-tab').forEach(b => {
      b.classList.toggle('is-active', b.dataset.tab === tabId);
    });
    document.querySelectorAll('.admin-panel').forEach(p => {
      p.hidden = p.id !== tabId;
    });
    syncAdminUrl();
    if (skipLoad) return;
    if (tabId === 'updatesTab') {
      loadHomepageBoxes();
      loadUpdates();
      loadQuotes();
      loadInfoPoints();
    }
    if (tabId === 'usersTab') loadUsers();
    if (tabId === 'reportsTab') {
      loadReports();
      loadFeedbacks();
    }
    if (tabId === 'attemptsTab') loadAttempts();
  }

  document.querySelectorAll('.admin-header-row .admin-tab').forEach((tabBtn) => {
    tabBtn.addEventListener('click', () => activateTab(tabBtn.dataset.tab));
  });

  // -------------------------------------------------------------------------
  // Homepage Updates
  // -------------------------------------------------------------------------

  function renderUpdates() {
    const listBox = el('adminUpdatesList');
    if (!listBox) return;
    listBox.textContent = '';

    if (!updatesCache.length) {
      const empty = document.createElement('div');
      empty.className = 'updates-empty';
      const p = document.createElement('p');
      p.textContent = 'No updates posted yet. Publish an update above whenever you add a paper.';
      empty.appendChild(p);
      listBox.appendChild(empty);
      return;
    }

    updatesCache.forEach((u) => {
      const card = document.createElement('div');
      card.className = 'admin-item-card';

      const head = document.createElement('div');
      head.className = 'admin-item-head';

      const meta = document.createElement('div');
      meta.className = 'update-meta';

      const badge = document.createElement('span');
      badge.className = u.series ? `update-badge update-badge--${u.series}` : 'update-badge';
      badge.textContent = u.series_label || 'General Update';
      meta.appendChild(badge);

      const dateSpan = document.createElement('span');
      dateSpan.className = 'update-date';
      dateSpan.textContent = u.date_display || formatDateTime(u.created_at);
      meta.appendChild(dateSpan);

      if (u.created_by) {
        const bySpan = document.createElement('span');
        bySpan.textContent = `by ${u.created_by}`;
        meta.appendChild(bySpan);
      }

      if (typeof u.expires_in_hours === 'number' && u.expires_in_hours > 0) {
        const ttlSpan = document.createElement('span');
        ttlSpan.textContent = `· Auto-removes in ${u.expires_in_hours}h`;
        meta.appendChild(ttlSpan);
      }

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      if (u.series_url) {
        const openLink = document.createElement('a');
        openLink.className = 'button ghost admin-btn-sm';
        openLink.href = u.series_url;
        openLink.target = '_blank';
        openLink.rel = 'noopener';
        openLink.textContent = 'Open Series →';
        actions.appendChild(openLink);
      }

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'admin-btn-sm admin-update-del-btn';
      delBtn.textContent = 'Delete';
      delBtn.addEventListener('click', async () => {
        if (!window.confirm(`Delete update "${u.title}"?`)) return;
        try {
          await apiJson(`/api/admin/updates/${u.id}`, { method: 'DELETE' });
          updatesCache = updatesCache.filter(item => item.id !== u.id);
          renderUpdates();
          showToast('Update deleted.');
        } catch (err) {
          showToast(err.message);
        }
      });
      actions.appendChild(delBtn);

      head.appendChild(meta);
      head.appendChild(actions);
      card.appendChild(head);

      const titleEl = document.createElement('div');
      titleEl.className = 'update-title';
      titleEl.style.marginTop = '8px';
      titleEl.textContent = u.title || '';
      card.appendChild(titleEl);

      if (u.message) {
        const msgEl = document.createElement('p');
        msgEl.className = 'update-msg';
        msgEl.textContent = u.message;
        card.appendChild(msgEl);
      }

      listBox.appendChild(card);
    });
  }

  async function loadUpdates() {
    try {
      const data = await apiJson('/api/admin/updates');
      updatesCache = data.updates || [];
      renderUpdates();
    } catch (err) {
      showToast(err.message);
    }
  }

  const adminUpdateForm = el('adminUpdateForm');
  if (adminUpdateForm) {
    adminUpdateForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const titleEl = el('updTitleInput');
      const seriesEl = el('updSeriesSelect');
      const msgEl = el('updMessageInput');
      const publishBtn = el('publishUpdateBtn');

      const title = (titleEl?.value || '').trim();
      const series = (seriesEl?.value || '').trim();
      const message = (msgEl?.value || '').trim();

      if (title.length < 2) {
        showToast('Please enter an update title (min 2 characters).');
        if (titleEl) titleEl.focus();
        return;
      }

      if (publishBtn) publishBtn.disabled = true;
      try {
        const data = await apiJson('/api/admin/updates', {
          method: 'POST',
          body: JSON.stringify({ title, series, message }),
        });
        if (titleEl) titleEl.value = '';
        if (msgEl) msgEl.value = '';
        if (data.update) {
          updatesCache = [data.update, ...updatesCache];
          renderUpdates();
        } else {
          await loadUpdates();
        }
        showToast('Update published to homepage.');
      } catch (err) {
        showToast(err.message);
      } finally {
        if (publishBtn) publishBtn.disabled = false;
      }
    });
  }

  const refreshUpdatesBtn = el('refreshUpdatesBtn');
  if (refreshUpdatesBtn) {
    refreshUpdatesBtn.addEventListener('click', () => loadUpdates());
  }

  const quickPostUpdateBtn = el('quickPostUpdateBtn');
  if (quickPostUpdateBtn) {
    quickPostUpdateBtn.addEventListener('click', () => {
      const seriesSelect = el('updSeriesSelect');
      if (seriesSelect) {
        const currentPaper = currentPaperId
          ? papersCache.find(item => item.id === Number(currentPaperId))
          : null;
        if (currentPaper && currentPaper.series) {
          seriesSelect.value = currentPaper.series;
        } else if (activeCategory && activeCategory !== 'all') {
          seriesSelect.value = activeCategory;
        }
      }
      activateTab('updatesTab');
      if (el('updTitleInput')) el('updTitleInput').focus();
    });
  }

  // -------------------------------------------------------------------------
  // Homepage Quotes
  // -------------------------------------------------------------------------

  function openQuoteModal(quote = null) {
    editingQuoteId = quote ? quote.id : null;
    if (el('quoteModalTitle')) el('quoteModalTitle').textContent = quote ? 'Edit Quote' : 'Add Quote';
    if (el('quoteSaveBtn')) el('quoteSaveBtn').textContent = quote ? 'Save Changes' : 'Add Quote';
    if (el('quoteTextInput')) el('quoteTextInput').value = quote ? (quote.text || '') : '';
    if (el('quoteModal')) el('quoteModal').hidden = false;
    if (el('quoteTextInput')) el('quoteTextInput').focus();
  }

  function closeQuoteModal() {
    if (el('quoteModal')) el('quoteModal').hidden = true;
    editingQuoteId = null;
  }

  function renderQuotes() {
    const listBox = el('adminQuotesList');
    if (!listBox) return;
    listBox.textContent = '';

    if (!quotesCache.length) {
      const empty = document.createElement('div');
      empty.className = 'updates-empty';
      const p = document.createElement('p');
      p.textContent = 'No homepage quotes saved. Click "+ Add Quote" to add one.';
      empty.appendChild(p);
      listBox.appendChild(empty);
      return;
    }

    quotesCache.forEach((q, idx) => {
      const card = document.createElement('div');
      card.className = 'admin-item-card';

      const head = document.createElement('div');
      head.className = 'admin-item-head';

      const body = document.createElement('div');
      body.style.flex = '1';
      body.style.minWidth = '220px';

      const meta = document.createElement('div');
      meta.className = 'update-meta';
      meta.style.marginBottom = '6px';

      const badge = document.createElement('span');
      badge.className = 'update-badge';
      badge.textContent = `Quote ${idx + 1}`;
      meta.appendChild(badge);
      body.appendChild(meta);

      const textEl = document.createElement('div');
      textEl.className = 'update-title';
      textEl.style.fontWeight = '600';
      textEl.textContent = `"${q.text || ''}"`;
      body.appendChild(textEl);

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'button button-outline admin-btn-sm';
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', () => openQuoteModal(q));
      actions.appendChild(editBtn);

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'admin-btn-sm admin-update-del-btn';
      removeBtn.textContent = 'Remove';
      removeBtn.addEventListener('click', async () => {
        if (!window.confirm(`Remove Quote ${idx + 1} from the homepage?`)) return;
        try {
          await apiJson(`/api/admin/quotes/${q.id}`, { method: 'DELETE' });
          quotesCache = quotesCache.filter(item => item.id !== q.id);
          renderQuotes();
          showToast('Quote removed.');
        } catch (err) {
          showToast(err.message);
        }
      });
      actions.appendChild(removeBtn);

      head.appendChild(body);
      head.appendChild(actions);
      card.appendChild(head);
      listBox.appendChild(card);
    });
  }

  async function loadQuotes() {
    try {
      const data = await apiJson('/api/admin/quotes');
      quotesCache = data.quotes || [];
      renderQuotes();
    } catch (err) {
      showToast(err.message);
    }
  }

  const addQuoteBtn = el('addQuoteBtn');
  if (addQuoteBtn) {
    addQuoteBtn.addEventListener('click', () => openQuoteModal(null));
  }

  const refreshQuotesBtn = el('refreshQuotesBtn');
  if (refreshQuotesBtn) {
    refreshQuotesBtn.addEventListener('click', () => loadQuotes());
  }

  ['quoteModalClose', 'quoteModalBackdrop', 'quoteModalCancel'].forEach((id) => {
    const node = el(id);
    if (node) node.addEventListener('click', closeQuoteModal);
  });

  const quoteForm = el('quoteForm');
  if (quoteForm) {
    quoteForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const inputEl = el('quoteTextInput');
      const saveBtn = el('quoteSaveBtn');
      const text = (inputEl?.value || '').trim();
      if (text.length < 3) {
        showToast('Quote must be at least 3 characters.');
        if (inputEl) inputEl.focus();
        return;
      }

      if (saveBtn) saveBtn.disabled = true;
      try {
        if (editingQuoteId) {
          const data = await apiJson(`/api/admin/quotes/${editingQuoteId}`, {
            method: 'PUT',
            body: JSON.stringify({ text }),
          });
          if (data.quote) {
            quotesCache = quotesCache.map(item => (item.id === editingQuoteId ? data.quote : item));
          } else {
            await loadQuotes();
          }
          showToast('Quote updated.');
        } else {
          const data = await apiJson('/api/admin/quotes', {
            method: 'POST',
            body: JSON.stringify({ text }),
          });
          if (data.quote) {
            quotesCache = [...quotesCache, data.quote];
          } else {
            await loadQuotes();
          }
          showToast('Quote added to homepage.');
        }
        renderQuotes();
        closeQuoteModal();
      } catch (err) {
        showToast(err.message);
      } finally {
        if (saveBtn) saveBtn.disabled = false;
      }
    });
  }

  // -------------------------------------------------------------------------
  // Homepage Boxes Visibility
  // -------------------------------------------------------------------------

  function renderHomepageBoxes() {
    const boxList = el('adminBoxesList');
    if (!boxList) return;
    boxList.textContent = '';

    if (!boxesCache.length) {
      const empty = document.createElement('div');
      empty.className = 'updates-empty';
      const p = document.createElement('p');
      p.textContent = 'No homepage box configuration loaded.';
      empty.appendChild(p);
      boxList.appendChild(empty);
      return;
    }

    boxesCache.forEach((box) => {
      const card = document.createElement('div');
      card.className = box.visible ? 'admin-item-card admin-box-card' : 'admin-item-card admin-box-card is-box-hidden';

      const head = document.createElement('div');
      head.className = 'admin-item-head';

      const info = document.createElement('div');
      info.style.flex = '1';
      info.style.minWidth = '180px';

      const meta = document.createElement('div');
      meta.className = 'update-meta';
      meta.style.marginBottom = '6px';

      const catBadge = document.createElement('span');
      catBadge.className = 'update-badge';
      catBadge.textContent = box.category || 'Box';
      meta.appendChild(catBadge);

      const statusBadge = document.createElement('span');
      statusBadge.className = box.visible ? 'box-status-pill box-status-pill--visible' : 'box-status-pill box-status-pill--hidden';
      statusBadge.textContent = box.visible ? 'Visible' : 'Hidden';
      meta.appendChild(statusBadge);
      info.appendChild(meta);

      const title = document.createElement('div');
      title.className = 'update-title';
      title.textContent = box.label || box.key;
      info.appendChild(title);

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      if (box.url) {
        const openLink = document.createElement('a');
        openLink.className = 'button button-soft admin-btn-sm';
        openLink.href = box.url;
        openLink.target = '_blank';
        openLink.rel = 'noopener noreferrer';
        openLink.title = `Open ${box.label || box.key}`;
        openLink.textContent = 'Open →';
        actions.appendChild(openLink);
      }

      const toggleBtn = document.createElement('button');
      toggleBtn.type = 'button';
      toggleBtn.className = box.visible ? 'button button-outline admin-btn-sm' : 'button button-primary admin-btn-sm';
      toggleBtn.textContent = box.visible ? 'Hide' : 'Unhide';
      toggleBtn.addEventListener('click', async () => {
        const nextVisible = !box.visible;
        toggleBtn.disabled = true;
        try {
          const data = await apiJson('/api/admin/homepage-boxes', {
            method: 'PUT',
            body: JSON.stringify({ key: box.key, visible: nextVisible }),
          });
          boxesCache = data.boxes || boxesCache.map(item => (item.key === box.key ? { ...item, visible: nextVisible } : item));
          renderHomepageBoxes();
          showToast(nextVisible ? `${box.label} is now visible on homepage.` : `${box.label} hidden from homepage.`);
        } catch (err) {
          toggleBtn.disabled = false;
          showToast(err.message);
        }
      });
      actions.appendChild(toggleBtn);

      head.appendChild(info);
      head.appendChild(actions);
      card.appendChild(head);
      boxList.appendChild(card);
    });
  }

  async function loadHomepageBoxes() {
    try {
      const data = await apiJson('/api/admin/homepage-boxes');
      boxesCache = data.boxes || [];
      renderHomepageBoxes();
    } catch (err) {
      showToast(err.message);
    }
  }

  const refreshBoxesBtn = el('refreshBoxesBtn');
  if (refreshBoxesBtn) {
    refreshBoxesBtn.addEventListener('click', () => loadHomepageBoxes());
  }

  const showAllBoxesBtn = el('showAllBoxesBtn');
  if (showAllBoxesBtn) {
    showAllBoxesBtn.addEventListener('click', async () => {
      const payload = {};
      boxesCache.forEach((b) => { payload[b.key] = true; });
      if (!Object.keys(payload).length) return;
      showAllBoxesBtn.disabled = true;
      try {
        const data = await apiJson('/api/admin/homepage-boxes', {
          method: 'PUT',
          body: JSON.stringify({ visibility: payload }),
        });
        boxesCache = data.boxes || boxesCache;
        renderHomepageBoxes();
        showToast('All homepage boxes are now visible.');
      } catch (err) {
        showToast(err.message);
      } finally {
        showAllBoxesBtn.disabled = false;
      }
    });
  }

  // -------------------------------------------------------------------------
  // Contact Details, Privacy Policy & Terms (Metadata + Points CRUD)
  // -------------------------------------------------------------------------
  const adminInfoPointsList = el('adminInfoPointsList');
  const adminInfoSectionTabs = el('adminInfoSectionTabs');
  const previewInfoPageLink = el('previewInfoPageLink');
  const addInfoPointBtn = el('addInfoPointBtn');
  const refreshInfoPointsBtn = el('refreshInfoPointsBtn');
  const infoMetaForm = el('infoMetaForm');
  const infoMetaHeadingTitle = el('infoMetaHeadingTitle');
  const infoMetaEyebrowInput = el('infoMetaEyebrowInput');
  const infoMetaTitleInput = el('infoMetaTitleInput');
  const infoMetaSubtitleInput = el('infoMetaSubtitleInput');
  const infoContactFieldsWrap = el('infoContactFieldsWrap');
  const infoMetaEmailInput = el('infoMetaEmailInput');
  const infoMetaPhoneInput = el('infoMetaPhoneInput');
  const infoMetaWhatsappInput = el('infoMetaWhatsappInput');
  const infoMetaHoursInput = el('infoMetaHoursInput');
  const infoMetaAddressInput = el('infoMetaAddressInput');
  const infoMetaSaveBtn = el('infoMetaSaveBtn');
  const infoPointsSubheading = el('infoPointsSubheading');
  const infoPointModal = el('infoPointModal');
  const infoPointModalBackdrop = el('infoPointModalBackdrop');
  const infoPointModalClose = el('infoPointModalClose');
  const infoPointModalCancel = el('infoPointModalCancel');
  const infoPointModalTitle = el('infoPointModalTitle');
  const infoPointForm = el('infoPointForm');
  const infoSectionSelect = el('infoSectionSelect');
  const infoLabelInput = el('infoLabelInput');
  const infoTextInput = el('infoTextInput');
  const infoPointSaveBtn = el('infoPointSaveBtn');

  const INFO_SECTION_NAMES = {
    contact: 'Contact Details',
    privacy: 'Privacy Policy',
    terms: 'Terms & Conditions',
  };
  const INFO_PAGE_URLS = {
    contact: '/contact',
    privacy: '/privacy-policy',
    terms: '/terms',
  };

  function syncInfoMetaForm() {
    const sec = INFO_SECTION_NAMES[activeInfoSection] ? activeInfoSection : 'contact';
    const meta = infoMetaCache[sec] || {};
    const isContact = sec === 'contact';
    if (infoMetaHeadingTitle) {
      infoMetaHeadingTitle.textContent = `${INFO_SECTION_NAMES[sec]} — ${isContact ? 'Page & Contact Settings' : 'Page Settings'}`;
    }
    if (infoMetaEyebrowInput) infoMetaEyebrowInput.value = meta.eyebrow || '';
    if (infoMetaTitleInput) infoMetaTitleInput.value = meta.title || INFO_SECTION_NAMES[sec];
    if (infoMetaSubtitleInput) infoMetaSubtitleInput.value = meta.subtitle || '';
    if (infoContactFieldsWrap) infoContactFieldsWrap.hidden = !isContact;
    if (isContact) {
      if (infoMetaEmailInput) infoMetaEmailInput.value = meta.email || '';
      if (infoMetaPhoneInput) infoMetaPhoneInput.value = meta.phone || '';
      if (infoMetaWhatsappInput) infoMetaWhatsappInput.value = meta.whatsapp || '';
      if (infoMetaHoursInput) infoMetaHoursInput.value = meta.hours || '';
      if (infoMetaAddressInput) infoMetaAddressInput.value = meta.address || '';
    }
    if (infoMetaSaveBtn) {
      infoMetaSaveBtn.textContent = isContact ? 'Save Page & Contact Details' : 'Save Page Details';
    }
  }

  function setActiveInfoSection(section) {
    const sec = INFO_SECTION_NAMES[section] ? section : 'contact';
    activeInfoSection = sec;
    if (adminInfoSectionTabs) {
      adminInfoSectionTabs.querySelectorAll('[data-info-section]').forEach((btn) => {
        btn.classList.toggle('is-active', btn.dataset.infoSection === sec);
      });
    }
    if (previewInfoPageLink) {
      previewInfoPageLink.href = INFO_PAGE_URLS[sec] || '/contact';
    }
    syncInfoMetaForm();
    renderInfoPoints();
  }

  function openInfoPointModal(point) {
    if (!infoPointModal) return;
    if (point) {
      editingInfoPointId = point.id;
      if (infoPointModalTitle) infoPointModalTitle.textContent = 'Edit Info Point';
      if (infoSectionSelect) infoSectionSelect.value = point.section || 'contact';
      if (infoLabelInput) infoLabelInput.value = point.label || '';
      if (infoTextInput) infoTextInput.value = point.text || '';
      if (infoPointSaveBtn) infoPointSaveBtn.textContent = 'Update Point';
    } else {
      editingInfoPointId = null;
      if (infoPointModalTitle) infoPointModalTitle.textContent = 'Add Info Point';
      if (infoSectionSelect) {
        infoSectionSelect.value = INFO_SECTION_NAMES[activeInfoSection] ? activeInfoSection : 'contact';
      }
      if (infoLabelInput) infoLabelInput.value = '';
      if (infoTextInput) infoTextInput.value = '';
      if (infoPointSaveBtn) infoPointSaveBtn.textContent = 'Save Point';
    }
    infoPointModal.hidden = false;
    if (infoLabelInput) infoLabelInput.focus();
  }

  function closeInfoPointModal() {
    if (!infoPointModal) return;
    infoPointModal.hidden = true;
    editingInfoPointId = null;
  }

  function renderInfoPoints() {
    if (!adminInfoPointsList) return;
    adminInfoPointsList.textContent = '';
    const sec = INFO_SECTION_NAMES[activeInfoSection] ? activeInfoSection : 'contact';
    const filtered = infoPointsCache.filter((p) => p.section === sec);
    if (infoPointsSubheading) {
      infoPointsSubheading.textContent = `${INFO_SECTION_NAMES[sec]} Points (${filtered.length})`;
    }
    if (!filtered.length) {
      const empty = document.createElement('div');
      empty.className = 'updates-empty';
      const strong = document.createElement('strong');
      strong.textContent = `No points in ${INFO_SECTION_NAMES[sec]} yet`;
      const msg = document.createElement('p');
      msg.textContent = 'Click "+ Add Point" to add points for this section.';
      empty.appendChild(strong);
      empty.appendChild(msg);
      adminInfoPointsList.appendChild(empty);
      return;
    }

    filtered.forEach((p, idx) => {
      const sectionKey = INFO_SECTION_NAMES[p.section] ? p.section : 'contact';
      const card = document.createElement('div');
      card.className = 'admin-item-card';

      const head = document.createElement('div');
      head.className = 'admin-item-head';

      const body = document.createElement('div');
      const meta = document.createElement('div');
      meta.className = 'admin-item-meta';

      const badge = document.createElement('span');
      badge.className = `info-point-badge info-point-badge--${sectionKey}`;
      badge.textContent = `#${idx + 1}`;
      meta.appendChild(badge);

      if (p.label) {
        const heading = document.createElement('strong');
        heading.className = 'admin-item-title';
        heading.textContent = p.label;
        meta.appendChild(heading);
      }

      const timeStamp = p.updated_at || p.created_at || '';
      if (timeStamp) {
        const ts = document.createElement('span');
        ts.className = 'admin-meta-muted';
        ts.textContent = String(timeStamp).slice(0, 16).replace('T', ' ');
        meta.appendChild(ts);
      }

      body.appendChild(meta);

      const textEl = document.createElement('p');
      textEl.className = 'admin-item-text';
      textEl.textContent = p.text || '';
      body.appendChild(textEl);

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'button button-outline admin-btn-sm';
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', () => openInfoPointModal(p));

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'admin-btn-sm admin-update-del-btn';
      delBtn.textContent = 'Remove';
      delBtn.addEventListener('click', async () => {
        const preview = p.label || (p.text || '').slice(0, 48);
        if (!window.confirm(`Remove this point?\n\n"${preview}"`)) return;
        delBtn.disabled = true;
        try {
          await apiJson(`/api/admin/footer-points/${p.id}`, { method: 'DELETE' });
          infoPointsCache = infoPointsCache.filter((row) => row.id !== p.id);
          renderInfoPoints();
          showToast('Point removed.');
        } catch (err) {
          showToast(err.message);
        } finally {
          delBtn.disabled = false;
        }
      });

      actions.appendChild(editBtn);
      actions.appendChild(delBtn);
      head.appendChild(body);
      head.appendChild(actions);
      card.appendChild(head);
      adminInfoPointsList.appendChild(card);
    });
  }

  async function loadInfoPoints() {
    if (!adminInfoPointsList) return;
    try {
      const data = await apiJson('/api/admin/info-pages');
      infoMetaCache = data.meta || {};
      infoPointsCache = data.points || [];
      syncInfoMetaForm();
      renderInfoPoints();
    } catch (err) {
      adminInfoPointsList.textContent = '';
      const empty = document.createElement('div');
      empty.className = 'updates-empty';
      const msg = document.createElement('p');
      msg.textContent = err.message;
      empty.appendChild(msg);
      adminInfoPointsList.appendChild(empty);
    }
  }

  if (adminInfoSectionTabs) {
    adminInfoSectionTabs.querySelectorAll('[data-info-section]').forEach((btn) => {
      btn.addEventListener('click', () => setActiveInfoSection(btn.dataset.infoSection || 'contact'));
    });
  }

  if (infoMetaForm) {
    infoMetaForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const sec = INFO_SECTION_NAMES[activeInfoSection] ? activeInfoSection : 'contact';
      const title = infoMetaTitleInput ? infoMetaTitleInput.value.trim() : '';
      if (title.length < 2) {
        showToast('Page title must be at least 2 characters.');
        return;
      }
      const payload = {
        eyebrow: infoMetaEyebrowInput ? infoMetaEyebrowInput.value.trim() : '',
        title,
        subtitle: infoMetaSubtitleInput ? infoMetaSubtitleInput.value.trim() : '',
      };
      if (sec === 'contact') {
        payload.email = infoMetaEmailInput ? infoMetaEmailInput.value.trim() : '';
        payload.phone = infoMetaPhoneInput ? infoMetaPhoneInput.value.trim() : '';
        payload.whatsapp = infoMetaWhatsappInput ? infoMetaWhatsappInput.value.trim() : '';
        payload.hours = infoMetaHoursInput ? infoMetaHoursInput.value.trim() : '';
        payload.address = infoMetaAddressInput ? infoMetaAddressInput.value.trim() : '';
      }
      if (infoMetaSaveBtn) infoMetaSaveBtn.disabled = true;
      try {
        const res = await apiJson(`/api/admin/info-pages/${sec}`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        if (res.meta) infoMetaCache = res.meta;
        syncInfoMetaForm();
        showToast(sec === 'contact' ? 'Contact & page details saved.' : 'Page details saved.');
      } catch (err) {
        showToast(err.message);
      } finally {
        if (infoMetaSaveBtn) infoMetaSaveBtn.disabled = false;
      }
    });
  }

  if (addInfoPointBtn) addInfoPointBtn.addEventListener('click', () => openInfoPointModal(null));
  if (refreshInfoPointsBtn) refreshInfoPointsBtn.addEventListener('click', loadInfoPoints);
  if (infoPointModalBackdrop) infoPointModalBackdrop.addEventListener('click', closeInfoPointModal);
  if (infoPointModalClose) infoPointModalClose.addEventListener('click', closeInfoPointModal);
  if (infoPointModalCancel) infoPointModalCancel.addEventListener('click', closeInfoPointModal);

  if (infoPointForm) {
    infoPointForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const section = infoSectionSelect ? infoSectionSelect.value : 'contact';
      const label = infoLabelInput ? infoLabelInput.value.trim() : '';
      const text = infoTextInput ? infoTextInput.value.trim() : '';
      if (text.length < 3) {
        showToast('Point details must be at least 3 characters.');
        return;
      }
      const isEdit = editingInfoPointId !== null;
      if (infoPointSaveBtn) infoPointSaveBtn.disabled = true;
      try {
        const res = await apiJson(
          isEdit ? `/api/admin/footer-points/${editingInfoPointId}` : '/api/admin/footer-points',
          {
            method: isEdit ? 'PUT' : 'POST',
            body: JSON.stringify({ section, label, text }),
          },
        );
        const saved = res.point;
        if (isEdit) {
          infoPointsCache = infoPointsCache.map((row) => (row.id === saved.id ? saved : row));
        } else {
          infoPointsCache.push(saved);
        }
        if (saved && saved.section && saved.section !== activeInfoSection) {
          setActiveInfoSection(saved.section);
        } else {
          renderInfoPoints();
        }
        closeInfoPointModal();
        showToast(isEdit ? 'Point updated.' : 'Point added.');
      } catch (err) {
        showToast(err.message);
      } finally {
        if (infoPointSaveBtn) infoPointSaveBtn.disabled = false;
      }
    });
  }

  // -------------------------------------------------------------------------
  // Papers & Questions
  // -------------------------------------------------------------------------

  function formatShortDur(totalSec) {
    const safe = Math.max(0, Math.round(Number(totalSec) || 0));
    const mins = Math.floor(safe / 60);
    const secs = safe % 60;
    if (secs > 0) return mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;
    return `${mins} Min`;
  }

  function formatPaperMetaLine(p) {
    if (!p) return '';
    const durText = p.duration_display || formatShortDur(p.duration_seconds || (p.duration_minutes * 60));
    return `${p.date}${p.time ? ' · ' + p.time : ''} · ${p.question_count} Questions · ⏱ ${durText}`;
  }

  function syncGridCardDurations() {
    papersCache.forEach((p) => {
      const durEl = document.querySelector(`[data-paper-dur="${p.id}"]`);
      if (durEl) {
        durEl.textContent = p.duration_display || formatShortDur(p.duration_seconds || (p.duration_minutes * 60));
      }
    });
  }

  async function refreshPapersCache() {
    const data = await apiJson('/api/admin/papers');
    papersCache = data.papers || [];
    syncGridCardDurations();
    updateBulkTimerPreview();
  }

  function filterAdminPapersGrid(sync = true) {
    const term = (el('adminPaperSearch')?.value || '').trim().toLowerCase();
    const cards = [...document.querySelectorAll('#adminPapersGrid .paper-browser-card')];
    let visible = 0;
    cards.forEach((card) => {
      const matchesSeries = activeCategory === 'all' || card.dataset.series === activeCategory;
      const matchesSearch = !term || card.dataset.search.includes(term);
      const show = matchesSeries && matchesSearch;
      card.hidden = !show;
      if (show) visible++;
    });
    const countPill = el('adminPapersCountPill');
    if (countPill) countPill.textContent = `${visible} papers`;
    const noPapers = el('adminNoPapers');
    if (noPapers) noPapers.hidden = visible !== 0;
    if (sync) syncAdminUrl();
  }

  function showAdminPapersGrid({ push = true } = {}) {
    currentPaperId = null;
    questionsCache = [];
    el('adminPaperQuestionsView').hidden = true;
    el('adminPapersGridView').hidden = false;
    filterAdminPapersGrid(false);
    syncAdminUrl({ push });
  }

  async function openAdminPaper(paperId, { preservePage = false, push = true } = {}) {
    currentPaperId = Number(paperId);
    el('adminPapersGridView').hidden = true;
    el('adminPaperQuestionsView').hidden = false;
    const p = papersCache.find(item => item.id === currentPaperId);
    el('adminSelectedPaperTitle').textContent = p ? (p.title || `Paper ${p.display_num}`) : `Paper ${currentPaperId}`;
    el('adminSelectedPaperMeta').textContent = formatPaperMetaLine(p);
    if (!preservePage) el('adminQSearch').value = '';
    syncAdminUrl({ push });
    await loadQuestions({ preservePage });
  }

  async function loadQuestions({ preservePage = false } = {}) {
    const paperId = currentPaperId;
    if (!paperId) {
      el('adminQuestionsList').replaceChildren();
      el('adminQCount').textContent = '0 questions';
      return;
    }
    try {
      const data = await apiJson(`/api/admin/papers/${paperId}/questions`);
      questionsCache = data.questions || [];
      if (!preservePage) pageState.questions = 1;
      allOptsExpanded = false;
      updateToggleAllBtn();
      renderQuestions();
    } catch (err) {
      showToast(err.message);
    }
  }

  function updateToggleAllBtn() {
    const btn = el('toggleAllOptsBtn');
    if (btn) btn.textContent = allOptsExpanded ? 'Collapse All Options' : 'Expand All Options';
  }

  function renderQuestions() {
    const term = el('adminQSearch').value.trim().toLowerCase();
    const pageSize = Number(el('adminQPageSize')?.value || 20);
    const list = el('adminQuestionsList');
    list.replaceChildren();

    const filtered = questionsCache.filter((q) => {
      if (!term) return true;
      return (
        String(q.number).includes(term) ||
        (q.section || '').toLowerCase().includes(term) ||
        (q.text || '').toLowerCase().includes(term)
      );
    });

    el('adminQCount').textContent = `${filtered.length} questions`;

    if (!filtered.length) {
      const empty = document.createElement('p');
      empty.className = 'empty-search';
      empty.textContent = 'No questions found.';
      list.appendChild(empty);
      renderPagination('questionsPagination', 0, 1, pageSize, () => { });
      return;
    }

    const { slice, page } = paginateSlice(filtered, pageState.questions, pageSize);
    pageState.questions = page;

    slice.forEach((q) => {
      const item = document.createElement('article');
      item.className = 'admin-item-card admin-q-card';

      const row = document.createElement('div');
      row.className = 'admin-q-row';

      const qStrong = document.createElement('strong');
      qStrong.className = 'admin-q-num';
      qStrong.textContent = `Q.${q.number}`;

      const secSpan = document.createElement('span');
      secSpan.className = 'question-section admin-q-sec';
      secSpan.textContent = q.section || '';

      const prompt = document.createElement('span');
      prompt.className = 'admin-q-preview';
      const previewText = window.VortexQuestionRenderer
        ? window.VortexQuestionRenderer.plainPreview(q.text)
        : (q.text || '');
      prompt.textContent = previewText || '(Image-based question)';
      prompt.title = previewText;

      const ansSpan = document.createElement('span');
      ansSpan.className = 'admin-ans-pill';
      ansSpan.textContent = `Ans: ${q.correct_option}`;

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      const drawer = document.createElement('div');
      drawer.className = 'admin-q-drawer';
      drawer.hidden = !allOptsExpanded;

      const fullPrompt = document.createElement('div');
      fullPrompt.className = 'admin-item-text';
      if (q.text && window.VortexQuestionRenderer) {
        window.VortexQuestionRenderer.renderRichText(fullPrompt, q.text);
      } else {
        fullPrompt.textContent = q.text || '(Image-based question)';
      }

      const opts = document.createElement('div');
      opts.className = 'admin-opts-preview';
      (q.options || []).forEach((o) => {
        const span = document.createElement('span');
        if (o.id === q.correct_option) span.className = 'is-correct';
        const txtDiv = document.createElement('div');
        txtDiv.textContent = `${o.id}. ${o.text || (o.images && o.images.length ? '' : '[Image]')}`;
        span.appendChild(txtDiv);
        if (o.images && o.images.length && window.VortexQuestionEditor) {
          window.VortexQuestionEditor.appendImageStrip(span, o.images, `Option ${o.id}`, 80);
        }
        opts.appendChild(span);
      });
      drawer.append(fullPrompt);
      if (q.stem_images && q.stem_images.length && window.VortexQuestionEditor) {
        window.VortexQuestionEditor.appendImageStrip(drawer, q.stem_images, `Question ${q.number}`, 220);
      }
      drawer.append(opts);
      const solPreviewText = q.solution || q.solution_en || q.solution_gu || '';
      if (solPreviewText || (q.solution_images && q.solution_images.length)) {
        const solBox = document.createElement('div');
        solBox.className = 'admin-solution-preview';
        const solHead = document.createElement('strong');
        solHead.textContent = '💡 Solution: ';
        solBox.appendChild(solHead);
        if (solPreviewText) {
          const solSpan = document.createElement('div');
          if (window.VortexQuestionRenderer) {
            window.VortexQuestionRenderer.renderRichText(solSpan, solPreviewText);
          } else {
            solSpan.textContent = solPreviewText;
          }
          solBox.appendChild(solSpan);
        }
        if (q.solution_images && q.solution_images.length && window.VortexQuestionEditor) {
          window.VortexQuestionEditor.appendImageStrip(solBox, q.solution_images, `Question ${q.number} Solution`, 180);
        }
        drawer.appendChild(solBox);
      }

      const optsBtn = document.createElement('button');
      optsBtn.type = 'button';
      optsBtn.className = 'button button-soft admin-btn-sm';
      optsBtn.textContent = allOptsExpanded ? 'Hide Options' : 'Options ▾';
      optsBtn.addEventListener('click', () => {
        drawer.hidden = !drawer.hidden;
        optsBtn.textContent = drawer.hidden ? 'Options ▾' : 'Hide Options';
      });

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'button button-outline admin-btn-sm';
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', () => openQuestionModal(q));

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'button button-danger admin-btn-sm';
      delBtn.textContent = 'Delete';
      delBtn.addEventListener('click', () => deleteQuestion(q.number));

      actions.append(ansSpan, optsBtn, editBtn, delBtn);
      row.append(qStrong, secSpan, prompt, actions);
      item.append(row, drawer);
      list.appendChild(item);
    });

    renderPagination('questionsPagination', filtered.length, page, pageSize, (nextPage) => {
      pageState.questions = nextPage;
      renderQuestions();
      list.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    syncAdminUrl();
  }

  const questionEditor = window.VortexQuestionEditor
    ? window.VortexQuestionEditor.create({
      getPaperId: () => currentPaperId,
      getDefaultSection: () => questionsCache[0]?.section || 'English',
      onSaved: async (_q, isEdit) => {
        await loadQuestions({ preservePage: isEdit });
        if (!isEdit) await refreshPapersCache();
      },
      onNotify: showToast,
    })
    : null;

  function openQuestionModal(q = null) {
    if (questionEditor) questionEditor.open(q);
  }

  async function deleteQuestion(qNum) {
    if (!window.confirm(`Delete Question ${qNum}? This updates the database immediately.`)) return;
    const paperId = currentPaperId;
    try {
      await apiJson(`/api/admin/papers/${paperId}/questions/${qNum}`, { method: 'DELETE' });
      showToast(`Question ${qNum} deleted.`);
      await loadQuestions();
    } catch (err) {
      showToast(err.message);
    }
  }

  function updatePaperModalHint() {
    const p = papersCache.find(item => item.id === Number(editingModalPaperId));
    const qCount = Number(p?.question_count || 0);
    const mins = Math.max(0, Number(el('pDurationInput')?.value || 0));
    const secs = Math.max(0, Math.min(59, Number(el('pDurationSecInput')?.value || 0)));
    const totalSec = mins * 60 + secs;
    const hint = el('pTimerCalcHint');
    if (!hint) return;
    if (totalSec <= 0) {
      hint.textContent = 'Enter at least 1 second (or enter Seconds / Question above).';
      return;
    }
    const avgPart = qCount > 0 ? ` (~${Math.round(totalSec / qCount)}s / question across ${qCount} Qs)` : '';
    hint.textContent = `Total Timer: ${formatShortDur(totalSec)} (${totalSec}s)${avgPart}`;
  }

  function openPaperModal(paperId) {
    const p = papersCache.find(item => item.id === Number(paperId));
    if (!p) return;
    editingModalPaperId = p.id;
    const totalSec = Number(p.duration_seconds) > 0
      ? Number(p.duration_seconds)
      : (Math.max(1, Number(p.duration_minutes || 120)) * 60);
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    const qCount = Number(p.question_count || 0);

    const summaryEl = el('pModalPaperSummary');
    if (summaryEl) {
      summaryEl.textContent = `${p.title || ('Paper ' + p.display_num)} · ${qCount} Questions`;
    }
    el('pDateInput').value = p.date || '';
    el('pTimeInput').value = p.time || '';
    el('pDurationInput').value = mins;
    if (el('pDurationSecInput')) el('pDurationSecInput').value = secs;
    if (el('pSecPerQInput')) {
      el('pSecPerQInput').value = qCount > 0 ? Math.max(1, Math.round(totalSec / qCount)) : '';
    }
    updatePaperModalHint();
    el('paperModal').hidden = false;
  }

  if (el('pSecPerQInput')) {
    el('pSecPerQInput').addEventListener('input', () => {
      const p = papersCache.find(item => item.id === Number(editingModalPaperId));
      const qCount = Number(p?.question_count || 0);
      const secPerQ = Number(el('pSecPerQInput').value || 0);
      if (qCount > 0 && secPerQ > 0) {
        const totalSec = Math.min(36000, Math.max(1, Math.round(qCount * secPerQ)));
        el('pDurationInput').value = Math.floor(totalSec / 60);
        if (el('pDurationSecInput')) el('pDurationSecInput').value = totalSec % 60;
      }
      updatePaperModalHint();
    });
  }

  if (el('pDurationInput')) {
    el('pDurationInput').addEventListener('input', updatePaperModalHint);
  }
  if (el('pDurationSecInput')) {
    el('pDurationSecInput').addEventListener('input', updatePaperModalHint);
  }

  el('editPaperBtn').addEventListener('click', () => {
    openPaperModal(Number(currentPaperId));
  });

  el('paperForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const paperId = Number(editingModalPaperId || currentPaperId);
    const mins = Math.max(0, Number(el('pDurationInput').value || 0));
    const secs = Math.max(0, Math.min(59, Number(el('pDurationSecInput')?.value || 0)));
    const totalSec = mins * 60 + secs;
    if (totalSec < 1 || totalSec > 36000) {
      showToast('Total duration must be between 1 second and 600 minutes.');
      return;
    }
    try {
      await apiJson(`/api/admin/papers/${paperId}`, {
        method: 'PUT',
        body: JSON.stringify({
          date: el('pDateInput').value,
          time: el('pTimeInput').value,
          duration_seconds: totalSec,
          duration_minutes: Math.max(1, Math.round(totalSec / 60)),
        }),
      });
      el('paperModal').hidden = true;
      await refreshPapersCache();
      if (Number(currentPaperId) === paperId) {
        const updated = papersCache.find(item => item.id === paperId);
        if (updated) {
          el('adminSelectedPaperMeta').textContent = formatPaperMetaLine(updated);
        }
      }
      showToast('Paper & timer updated.');
    } catch (err) {
      showToast(err.message);
    }
  });

  function parseBulkTimerTarget() {
    const raw = (el('bulkTimerTargetSelect')?.value || 'cce_chapter:all').split(':');
    return {
      series: raw[0] || 'cce_chapter',
      subjectSlug: raw[1] || 'all',
    };
  }

  function updateBulkTimerPreview() {
    const previewEl = el('bulkTimerPreview');
    if (!previewEl) return;
    const { series, subjectSlug } = parseBulkTimerTarget();
    const mode = el('bulkTimerModeSelect')?.value || 'per_question';
    const matching = papersCache.filter((p) => {
      if (p.series !== series) return false;
      if (subjectSlug !== 'all' && p.subject_slug !== subjectSlug) return false;
      return true;
    });
    if (!matching.length) {
      previewEl.textContent = 'No papers currently loaded for this selection.';
      return;
    }
    const sample = matching[0];
    const sampleQs = Number(sample.question_count || 0);
    if (mode === 'per_question') {
      const secPerQ = Math.max(1, Number(el('bulkSecPerQInput')?.value || 40));
      const exSec = sampleQs > 0 ? sampleQs * secPerQ : secPerQ;
      previewEl.textContent = `Updates ${matching.length} test(s) using ${secPerQ}s/question (e.g., "${sample.title || ('Paper ' + sample.display_num)}" · ${sampleQs} Qs → ${formatShortDur(exSec)}).`;
    } else {
      const mins = Math.max(0, Number(el('bulkFixedMinInput')?.value || 0));
      const secs = Math.max(0, Math.min(59, Number(el('bulkFixedSecInput')?.value || 0)));
      const totalSec = mins * 60 + secs;
      previewEl.textContent = totalSec > 0
        ? `Sets fixed timer of ${formatShortDur(totalSec)} across ${matching.length} test(s).`
        : 'Enter at least 1 second.';
    }
  }

  if (el('bulkTimerModeSelect')) {
    el('bulkTimerModeSelect').addEventListener('change', () => {
      const isFixed = el('bulkTimerModeSelect').value === 'fixed';
      if (el('bulkPerQGroup')) el('bulkPerQGroup').hidden = isFixed;
      if (el('bulkFixedGroup')) el('bulkFixedGroup').hidden = !isFixed;
      updateBulkTimerPreview();
    });
  }
  if (el('bulkTimerTargetSelect')) el('bulkTimerTargetSelect').addEventListener('change', updateBulkTimerPreview);
  if (el('bulkSecPerQInput')) el('bulkSecPerQInput').addEventListener('input', updateBulkTimerPreview);
  if (el('bulkFixedMinInput')) el('bulkFixedMinInput').addEventListener('input', updateBulkTimerPreview);
  if (el('bulkFixedSecInput')) el('bulkFixedSecInput').addEventListener('input', updateBulkTimerPreview);

  if (el('bulkTimerForm')) {
    el('bulkTimerForm').addEventListener('submit', async (event) => {
      event.preventDefault();
      const { series, subjectSlug } = parseBulkTimerTarget();
      const mode = el('bulkTimerModeSelect')?.value || 'per_question';
      const bodyPayload = {
        series,
        subject_slug: subjectSlug,
        mode,
      };
      if (mode === 'per_question') {
        const secPerQ = Number(el('bulkSecPerQInput')?.value || 0);
        if (secPerQ < 1 || secPerQ > 600) {
          showToast('Seconds per question must be between 1 and 600.');
          return;
        }
        bodyPayload.seconds_per_question = secPerQ;
      } else {
        const mins = Math.max(0, Number(el('bulkFixedMinInput')?.value || 0));
        const secs = Math.max(0, Math.min(59, Number(el('bulkFixedSecInput')?.value || 0)));
        const totalSec = mins * 60 + secs;
        if (totalSec < 1 || totalSec > 36000) {
          showToast('Total duration must be between 1 second and 600 minutes.');
          return;
        }
        bodyPayload.duration_seconds = totalSec;
      }

      const btn = el('applyBulkTimerBtn');
      if (btn) btn.disabled = true;
      try {
        const res = await apiJson('/api/admin/papers/bulk-timer', {
          method: 'POST',
          body: JSON.stringify(bodyPayload),
        });
        await refreshPapersCache();
        if (currentPaperId) {
          const updated = papersCache.find(item => item.id === Number(currentPaperId));
          if (updated) el('adminSelectedPaperMeta').textContent = formatPaperMetaLine(updated);
        }
        showToast(`Updated timers for ${res.updated_count || 0} test(s).`);
      } catch (err) {
        showToast(err.message);
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  el('deletePaperBtn').addEventListener('click', async () => {
    const paperId = Number(currentPaperId);
    const p = papersCache.find(item => item.id === paperId);
    if (!p) return;
    if (!window.confirm(`Delete Paper ${p.display_num} (${p.date}) permanently?`)) return;
    try {
      await apiJson(`/api/admin/papers/${paperId}`, { method: 'DELETE' });
      const card = document.querySelector(`#adminPapersGrid .paper-browser-card[data-paper-id="${paperId}"]`);
      if (card) card.remove();
      await refreshPapersCache();
      showAdminPapersGrid();
      showToast('Paper deleted.');
    } catch (err) {
      showToast(err.message);
    }
  });

  // -------------------------------------------------------------------------
  // Users & Roles
  // -------------------------------------------------------------------------

  async function loadUsers() {
    try {
      const data = await apiJson('/api/admin/users');
      usersCache = data.users || [];
      renderUsers();
    } catch (err) {
      showToast(err.message);
    }
  }

  function formatDateTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString('en-IN', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  function renderUsers() {
    const tbody = el('adminUsersBody');
    tbody.replaceChildren();
    const term = (el('adminUserSearch')?.value || '').trim().toLowerCase();
    const planFilter = el('adminUserPlanFilter')?.value || 'all';

    const filtered = usersCache.filter((u) => {
      const hasPro = Boolean(u.is_pro);
      if (planFilter === 'pro' && !hasPro) return false;
      if (planFilter === 'free' && hasPro) return false;
      if (!term) return true;
      return (
        (u.full_name || '').toLowerCase().includes(term) ||
        (u.email || '').toLowerCase().includes(term) ||
        (u.phone || '').toLowerCase().includes(term)
      );
    });

    const countPill = el('adminUsersCountPill');
    if (countPill) countPill.textContent = `${filtered.length} users`;

    if (!filtered.length) {
      const tr = document.createElement('tr');
      tr.innerHTML = '<td colspan="9" style="text-align:center;color:#64748b;padding:20px;">No users found.</td>';
      tbody.appendChild(tr);
      renderPagination('usersPagination', 0, 1, 10, () => { });
      syncAdminUrl();
      return;
    }

    const pageSize = 10;
    const { slice, page } = paginateSlice(filtered, pageState.users, pageSize);
    pageState.users = page;

    slice.forEach((u) => {
      const tr = document.createElement('tr');
      const isSelf = u.id === window.VORTEX_CURRENT_USER_ID;

      const idTd = document.createElement('td');
      idTd.textContent = String(u.id);

      const nameTd = document.createElement('td');
      nameTd.textContent = u.full_name;

      const emailTd = document.createElement('td');
      emailTd.textContent = u.email;

      const phoneTd = document.createElement('td');
      phoneTd.textContent = u.phone || '—';

      const roleTd = document.createElement('td');
      const roleTag = document.createElement('span');
      roleTag.className = `role-tag ${u.role === 'admin' ? 'role-admin' : 'role-user'}`;
      roleTag.textContent = u.role.toUpperCase();
      roleTd.appendChild(roleTag);

      const planTd = document.createElement('td');
      const planTag = document.createElement('span');
      if (u.is_pro) {
        planTag.className = 'role-tag role-admin';
        planTag.textContent = typeof u.pro_days_remaining === 'number'
          ? `PRO ₹99 (${u.pro_days_remaining}d)`
          : 'PRO ₹99';
      } else if (u.pro_expired) {
        planTag.className = 'role-tag';
        planTag.style.background = '#fef3c7';
        planTag.style.color = '#b45309';
        planTag.textContent = 'EXPIRED';
      } else if (u.role === 'admin') {
        planTag.className = 'role-tag role-user';
        planTag.textContent = 'ADMIN';
      } else {
        planTag.className = 'role-tag';
        planTag.style.background = '#f1f5f9';
        planTag.style.color = '#64748b';
        planTag.textContent = 'FREE';
      }
      planTd.appendChild(planTag);

      const createdTd = document.createElement('td');
      createdTd.textContent = formatDateTime(u.created_at);

      const proJoinedTd = document.createElement('td');
      if (u.is_pro) {
        proJoinedTd.textContent = u.pro_expires_at
          ? `${formatDateTime(u.pro_upgraded_at)} → Exp: ${formatDateTime(u.pro_expires_at)}`
          : formatDateTime(u.pro_upgraded_at);
      } else if (u.pro_expired && u.pro_expires_at) {
        proJoinedTd.textContent = `Expired: ${formatDateTime(u.pro_expires_at)}`;
      } else {
        proJoinedTd.textContent = '—';
      }

      const actionsTd = document.createElement('td');
      actionsTd.className = 'admin-table-actions';

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'button button-outline';
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', () => openUserModal(u));
      actionsTd.appendChild(editBtn);

      if (!isSelf) {
        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'button button-danger';
        delBtn.textContent = 'Delete';
        delBtn.addEventListener('click', () => deleteUser(u));
        actionsTd.appendChild(delBtn);
      }

      tr.append(idTd, nameTd, emailTd, phoneTd, roleTd, planTd, createdTd, proJoinedTd, actionsTd);
      tbody.appendChild(tr);
    });

    renderPagination('usersPagination', filtered.length, page, pageSize, (nextPage) => {
      pageState.users = nextPage;
      renderUsers();
    });
    syncAdminUrl();
  }

  function openUserModal(u = null) {
    editingUserId = u ? u.id : null;
    el('userModalTitle').textContent = u ? `Edit User: ${u.full_name}` : 'Add User / Admin';
    el('uFullName').value = u ? u.full_name : '';
    el('uEmail').value = u ? u.email : '';
    el('uPhone').value = u ? (u.phone || '') : '';
    el('uPhone').required = !u;
    el('uRole').value = u ? u.role : 'user';
    if (el('uIsPro')) el('uIsPro').checked = u ? Boolean(u.is_pro) : false;
    el('uPassword').value = '';
    el('uPassword').required = !u;
    el('uPasswordLabel').textContent = u
      ? 'New Password (leave blank to keep current)'
      : 'Password';
    el('userModal').hidden = false;
  }

  el('userForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const payload = {
      full_name: el('uFullName').value,
      email: el('uEmail').value,
      phone: el('uPhone').value,
      role: el('uRole').value,
      is_pro: Boolean(el('uIsPro')?.checked),
      password: el('uPassword').value,
    };
    try {
      if (editingUserId !== null) {
        await apiJson(`/api/admin/users/${editingUserId}`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        showToast('User updated.');
      } else {
        await apiJson('/api/admin/users', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        showToast('User created.');
      }
      el('userModal').hidden = true;
      await loadUsers();
    } catch (err) {
      showToast(err.message);
    }
  });

  async function deleteUser(u) {
    if (!window.confirm(`Delete user "${u.full_name}" (${u.email}) and all their attempts?`)) return;
    try {
      await apiJson(`/api/admin/users/${u.id}`, { method: 'DELETE' });
      showToast(`Deleted user ${u.full_name}.`);
      await loadUsers();
    } catch (err) {
      showToast(err.message);
    }
  }

  // -------------------------------------------------------------------------
  // Mistake Reports
  // -------------------------------------------------------------------------

  async function loadReports() {
    try {
      const data = await apiJson('/api/admin/reports');
      reportsCache = data.reports || [];
      renderReports();
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderReports() {
    const list = el('adminReportsList');
    list.replaceChildren();
    const pageSize = 10;

    if (!reportsCache.length) {
      const empty = document.createElement('p');
      empty.className = 'empty-search';
      empty.textContent = 'No question mistake reports submitted yet.';
      list.appendChild(empty);
      renderPagination('reportsPagination', 0, 1, pageSize, () => { });
      return;
    }

    const { slice, page } = paginateSlice(reportsCache, pageState.reports, pageSize);
    pageState.reports = page;

    slice.forEach((r) => {
      const card = document.createElement('article');
      card.className = 'admin-item-card';

      const head = document.createElement('div');
      head.className = 'admin-item-head';
      const info = document.createElement('div');

      const titleStrong = document.createElement('strong');
      titleStrong.textContent = `${r.paper_title} · Q.${r.question_number}`;
      const badgeSpan = document.createElement('span');
      badgeSpan.className = r.status === 'resolved' ? 'review-status correct' : 'review-status incorrect';
      badgeSpan.textContent = r.status.toUpperCase();
      info.append(titleStrong, ' ', badgeSpan);

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      const jumpBtn = document.createElement('button');
      jumpBtn.type = 'button';
      jumpBtn.className = 'button button-outline';
      jumpBtn.textContent = 'Edit Question';
      jumpBtn.addEventListener('click', async () => {
        activateTab('questionsTab', { skipLoad: true });
        await openAdminPaper(r.paper_id);
        const target = questionsCache.find(q => q.number === r.question_number);
        if (target) openQuestionModal(target);
      });

      const toggleBtn = document.createElement('button');
      toggleBtn.type = 'button';
      toggleBtn.className = 'button button-soft';
      toggleBtn.textContent = r.status === 'open' ? 'Mark Resolved' : 'Reopen';
      toggleBtn.addEventListener('click', async () => {
        const nextStatus = r.status === 'open' ? 'resolved' : 'open';
        await apiJson(`/api/admin/reports/${r.id}`, {
          method: 'PATCH',
          body: JSON.stringify({ status: nextStatus }),
        });
        loadReports();
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'button button-danger';
      delBtn.textContent = 'Delete';
      delBtn.addEventListener('click', async () => {
        await apiJson(`/api/admin/reports/${r.id}`, { method: 'DELETE' });
        showToast('Report deleted.');
        loadReports();
      });

      actions.append(jumpBtn, toggleBtn, delBtn);
      head.append(info, actions);

      const body = document.createElement('p');
      body.className = 'admin-item-text';
      body.textContent = `By ${r.reporter_name || 'Anonymous'} · ${r.issue_type}${r.note ? ' — ' + r.note : ''}`;

      card.append(head, body);
      list.appendChild(card);
    });

    renderPagination('reportsPagination', reportsCache.length, page, pageSize, (nextPage) => {
      pageState.reports = nextPage;
      renderReports();
    });
    syncAdminUrl();
  }

  // -------------------------------------------------------------------------
  // User Feedback
  // -------------------------------------------------------------------------

  async function loadFeedbacks() {
    const list = el('adminFeedbackList');
    if (!list) return;
    try {
      const data = await apiJson('/api/admin/feedback');
      feedbacksCache = data.feedbacks || [];
      renderFeedbacks();
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderFeedbacks() {
    const list = el('adminFeedbackList');
    if (!list) return;
    list.replaceChildren();
    const filtered = feedbacksCache.filter((fb) => (
      activeFeedbackFilter === 'all' || fb.status === activeFeedbackFilter
    ));

    if (!filtered.length) {
      const empty = document.createElement('p');
      empty.className = 'empty-search';
      empty.textContent = 'No feedback entries match this filter yet.';
      list.appendChild(empty);
      return;
    }

    filtered.forEach((fb) => {
      const card = document.createElement('article');
      card.className = 'admin-item-card';

      const head = document.createElement('div');
      head.className = 'admin-item-head';

      const info = document.createElement('div');
      const metaRow = document.createElement('div');
      metaRow.className = 'admin-item-meta';

      const statusBadge = document.createElement('span');
      statusBadge.className = fb.status === 'reviewed'
        ? 'fb-status-pill fb-status-pill--reviewed'
        : 'fb-status-pill fb-status-pill--new';
      statusBadge.textContent = (fb.status || 'new').toUpperCase();
      metaRow.appendChild(statusBadge);

      const catBadge = document.createElement('span');
      catBadge.className = 'update-badge';
      catBadge.textContent = fb.category_label || fb.category || 'General Feedback';
      metaRow.appendChild(catBadge);

      const ratingBadge = document.createElement('span');
      ratingBadge.className = 'fb-rating-pill';
      ratingBadge.textContent = `${fb.rating || 5} ★`;
      metaRow.appendChild(ratingBadge);

      const authorStrong = document.createElement('strong');
      authorStrong.className = 'admin-item-title';
      authorStrong.textContent = fb.name || 'Anonymous';
      metaRow.appendChild(authorStrong);

      if (fb.contact) {
        const contactSpan = document.createElement('span');
        contactSpan.className = 'admin-meta-muted';
        contactSpan.textContent = `(${fb.contact})`;
        metaRow.appendChild(contactSpan);
      }

      if (fb.created_at) {
        const ts = document.createElement('span');
        ts.className = 'admin-meta-muted';
        ts.textContent = String(fb.created_at).slice(0, 16).replace('T', ' ');
        metaRow.appendChild(ts);
      }

      info.appendChild(metaRow);

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      const toggleBtn = document.createElement('button');
      toggleBtn.type = 'button';
      toggleBtn.className = 'button button-soft admin-btn-sm';
      toggleBtn.textContent = fb.status === 'reviewed' ? 'Mark New' : 'Mark Reviewed';
      toggleBtn.addEventListener('click', async () => {
        const nextStatus = fb.status === 'reviewed' ? 'new' : 'reviewed';
        toggleBtn.disabled = true;
        try {
          await apiJson(`/api/admin/feedback/${fb.id}`, {
            method: 'PATCH',
            body: JSON.stringify({ status: nextStatus }),
          });
          fb.status = nextStatus;
          renderFeedbacks();
          showToast(nextStatus === 'reviewed' ? 'Feedback marked reviewed.' : 'Feedback reopened.');
        } catch (err) {
          showToast(err.message);
        } finally {
          toggleBtn.disabled = false;
        }
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'admin-btn-sm admin-update-del-btn';
      delBtn.textContent = 'Delete';
      delBtn.addEventListener('click', async () => {
        if (!window.confirm('Delete this feedback entry?')) return;
        delBtn.disabled = true;
        try {
          await apiJson(`/api/admin/feedback/${fb.id}`, { method: 'DELETE' });
          feedbacksCache = feedbacksCache.filter((item) => item.id !== fb.id);
          renderFeedbacks();
          showToast('Feedback deleted.');
        } catch (err) {
          showToast(err.message);
        } finally {
          delBtn.disabled = false;
        }
      });

      actions.append(toggleBtn, delBtn);
      head.append(info, actions);

      const body = document.createElement('p');
      body.className = 'admin-item-text';
      body.textContent = fb.message || '';

      card.append(head, body);
      list.appendChild(card);
    });
  }

  const adminFeedbackFilterTabs = el('adminFeedbackFilterTabs');
  if (adminFeedbackFilterTabs) {
    adminFeedbackFilterTabs.querySelectorAll('[data-fb-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeFeedbackFilter = btn.dataset.fbFilter || 'all';
        adminFeedbackFilterTabs.querySelectorAll('[data-fb-filter]').forEach((other) => {
          other.classList.toggle('is-active', other === btn);
        });
        renderFeedbacks();
      });
    });
  }

  // -------------------------------------------------------------------------
  // Exam Attempts
  // -------------------------------------------------------------------------

  async function loadAttempts() {
    try {
      const data = await apiJson('/api/admin/attempts');
      attemptsCache = data.attempts || [];
      renderAttempts();
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderAttempts() {
    const tbody = el('adminAttemptsBody');
    tbody.replaceChildren();
    const pageSize = 10;

    if (!attemptsCache.length) {
      const tr = document.createElement('tr');
      tr.innerHTML = '<td colspan="6" style="text-align:center;color:#64748b;padding:20px;">No exam attempts recorded yet.</td>';
      tbody.appendChild(tr);
      renderPagination('attemptsPagination', 0, 1, pageSize, () => { });
      return;
    }

    const { slice, page } = paginateSlice(attemptsCache, pageState.attempts, pageSize);
    pageState.attempts = page;

    slice.forEach((a) => {
      const tr = document.createElement('tr');
      const statusText = a.submitted ? 'Submitted' : 'In Progress';
      const scoreText = a.submitted && a.score !== null ? `${a.score} / ${a.max_score}` : '—';
      const cwText = a.submitted ? `${a.correct_count} ✓ / ${a.wrong_count} ✗` : '—';

      const userTd = document.createElement('td');
      userTd.textContent = `${a.full_name} (${a.email})`;

      const paperTd = document.createElement('td');
      paperTd.textContent = a.paper_title;

      const statusTd = document.createElement('td');
      const statusSpan = document.createElement('span');
      statusSpan.className = `review-status ${a.submitted ? 'correct' : 'unanswered'}`;
      statusSpan.textContent = statusText;
      statusTd.appendChild(statusSpan);

      const scoreTd = document.createElement('td');
      const scoreStrong = document.createElement('strong');
      scoreStrong.textContent = scoreText;
      scoreTd.appendChild(scoreStrong);

      const cwTd = document.createElement('td');
      cwTd.textContent = cwText;

      const actionsTd = document.createElement('td');
      actionsTd.className = 'admin-table-actions';

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'button button-danger';
      delBtn.textContent = 'Delete Attempt';
      delBtn.addEventListener('click', async () => {
        if (!window.confirm(`Delete this attempt for ${a.full_name}? They will be able to take it again.`)) return;
        await apiJson(`/api/admin/attempts/${a.id}`, { method: 'DELETE' });
        showToast('Attempt deleted.');
        loadAttempts();
      });
      actionsTd.appendChild(delBtn);

      tr.append(userTd, paperTd, statusTd, scoreTd, cwTd, actionsTd);
      tbody.appendChild(tr);
    });

    renderPagination('attemptsPagination', attemptsCache.length, page, pageSize, (nextPage) => {
      pageState.attempts = nextPage;
      renderAttempts();
    });
    syncAdminUrl();
  }

  // Wire JSON DB Export, Sync buttons, & Status/Log Summary Panel
  const exportDataJsonBtn = el('exportDataJsonBtn');
  const syncFromJsonBtn = el('syncFromJsonBtn');
  const jsonSyncStatusEl = el('adminJsonSyncStatus');

  function formatBytesLabel(bytes) {
    const n = Number(bytes || 0);
    if (!n) return '';
    if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
    return `${(n / 1024).toFixed(1)} KB`;
  }

  function formatSeriesSummary(bySeries) {
    const entries = Object.entries(bySeries || {}).sort((a, b) => a[0].localeCompare(b[0]));
    if (!entries.length) return 'No series records';
    return entries.map(([k, v]) => `${k.replace(/_/g, ' ').toUpperCase()}: ${v}`).join(' · ');
  }

  function makeSyncPill(text, toneClass) {
    const span = document.createElement('span');
    span.className = `admin-sync-pill${toneClass ? ' ' + toneClass : ''}`;
    span.textContent = text;
    return span;
  }

  function renderSyncPanel(st) {
    if (!st) return;
    window.VORTEX_SYNC_STATUS = st;

    // 1. Live Database box
    const dbPrimary = el('syncDbPrimary');
    const dbSub = el('syncDbSub');
    if (dbPrimary) {
      dbPrimary.textContent = `${st.db_papers || 0} Papers · ${st.db_questions || 0} Questions · ${st.db_images || 0} Images`;
    }
    if (dbSub) {
      dbSub.textContent = formatSeriesSummary(st.db_by_series);
    }

    // 2. Last JSON Export (data/) box
    const expBadge = el('syncExportBadge');
    const expPrimary = el('syncExportPrimary');
    const expSub = el('syncExportSub');
    const expMeta = el('syncExportMeta');
    const lastExp = st.last_export || null;
    if (expBadge) {
      const ready = Boolean(st.snapshot_exists);
      expBadge.textContent = ready ? 'Ready' : 'Not Exported';
      expBadge.classList.toggle('is-ready', ready);
    }
    if (st.snapshot_exists || lastExp) {
      const pCnt = lastExp && lastExp.papers_exported !== undefined ? lastExp.papers_exported : (st.snapshot_papers || 0);
      const qCnt = lastExp && lastExp.questions_exported !== undefined ? lastExp.questions_exported : (st.snapshot_questions || 0);
      const iCnt = lastExp && lastExp.images_exported !== undefined ? lastExp.images_exported : (st.snapshot_images || 0);
      const seriesMap = (lastExp && lastExp.by_series) || st.snapshot_by_series;
      const pBytes = (lastExp && lastExp.papers_file_bytes) || st.papers_file_bytes || 0;
      const iBytes = (lastExp && lastExp.images_file_bytes) || st.images_file_bytes || 0;
      const sizeParts = [
        pBytes ? `papers.json ${formatBytesLabel(pBytes)}` : '',
        iBytes ? `images.json ${formatBytesLabel(iBytes)}` : '',
      ].filter(Boolean);
      const ts = (lastExp && lastExp.timestamp) || st.exported_at || '';
      const actor = lastExp && lastExp.actor ? ` · by ${lastExp.actor}` : '';

      if (expPrimary) expPrimary.textContent = `${pCnt} Papers · ${qCnt} Questions · ${iCnt} Images`;
      if (expSub) expSub.textContent = [formatSeriesSummary(seriesMap), sizeParts.join(', ')].filter(Boolean).join(' · ');
      if (expMeta) expMeta.textContent = ts ? `Last Log: ${formatDateTime(ts)}${actor}` : 'Snapshot present in data/';
    } else {
      if (expPrimary) expPrimary.textContent = 'No snapshot yet';
      if (expSub) expSub.textContent = 'Click "Export DB to JSON" locally to save papers.json & images.json.';
      if (expMeta) expMeta.textContent = 'Last Log: —';
    }

    // 3. Last Database Sync Result box
    const syncBadge = el('syncResultBadge');
    const syncBreakdown = el('syncResultBreakdown');
    const syncMeta = el('syncResultMeta');
    const lastSync = st.last_sync || null;
    if (lastSync) {
      const totalChanges = (lastSync.papers_created || 0) + (lastSync.papers_updated || 0) + (lastSync.papers_removed || 0)
        + (lastSync.images_created || 0) + (lastSync.images_updated || 0);
      if (syncBadge) {
        syncBadge.textContent = totalChanges > 0 ? 'Synced' : 'Up to Date';
        syncBadge.classList.add('is-synced');
      }
      if (syncBreakdown) {
        syncBreakdown.replaceChildren();
        const pRow = document.createElement('div');
        pRow.className = 'admin-sync-pills';
        const pLbl = document.createElement('strong');
        pLbl.style.fontSize = '11px';
        pLbl.textContent = 'Papers:';
        pRow.append(
          pLbl,
          makeSyncPill(`${lastSync.papers_created || 0} Synced (New)`, 'is-new'),
          makeSyncPill(`${lastSync.papers_updated || 0} Updated`, 'is-upd'),
          makeSyncPill(`${lastSync.papers_unchanged || 0} Skipped`, 'is-skip')
        );
        if (lastSync.papers_removed) {
          pRow.appendChild(makeSyncPill(`${lastSync.papers_removed} Removed`, 'is-rem'));
        }

        const iRow = document.createElement('div');
        iRow.className = 'admin-sync-pills';
        iRow.style.marginTop = '5px';
        const iLbl = document.createElement('strong');
        iLbl.style.fontSize = '11px';
        iLbl.textContent = 'Images:';
        iRow.append(
          iLbl,
          makeSyncPill(`${lastSync.images_created || 0} Synced (New)`, 'is-new'),
          makeSyncPill(`${lastSync.images_updated || 0} Updated`, 'is-upd'),
          makeSyncPill(`${lastSync.images_unchanged || 0} Skipped`, 'is-skip')
        );
        syncBreakdown.append(pRow, iRow);
      }
      if (syncMeta) {
        const actor = lastSync.actor ? ` · by ${lastSync.actor}` : '';
        syncMeta.textContent = `Last Sync: ${formatDateTime(lastSync.timestamp)}${actor} · DB Total: ${lastSync.total_papers_in_db ?? st.db_papers} papers`;
      }
    } else {
      if (syncBadge) {
        syncBadge.textContent = 'Not Synced';
        syncBadge.classList.remove('is-synced');
      }
      if (syncBreakdown) {
        syncBreakdown.textContent = 'Click "Sync DB from JSON" to import new or updated papers & images.';
      }
      if (syncMeta) syncMeta.textContent = 'Last Sync: —';
    }

    // 4. Recent Activity Log rows
    const logsDetails = el('adminSyncLogsDetails');
    const logsCountEl = el('adminSyncLogsCount');
    const logsListEl = el('adminSyncLogsList');
    const logs = Array.isArray(st.recent_logs) ? st.recent_logs : [];
    if (logsDetails) logsDetails.hidden = logs.length === 0;
    if (logsCountEl) logsCountEl.textContent = String(logs.length);
    if (logsListEl) {
      logsListEl.replaceChildren();
      logs.forEach((entry) => {
        const row = document.createElement('div');
        row.className = 'admin-sync-log-row';

        const left = document.createElement('div');
        left.className = 'admin-sync-log-left';

        const tag = document.createElement('span');
        const isExport = entry.kind === 'export';
        tag.className = `admin-sync-log-tag ${isExport ? 'is-export' : 'is-sync'}`;
        tag.textContent = isExport ? 'Export' : 'Sync';

        const summarySpan = document.createElement('span');
        if (isExport) {
          summarySpan.textContent = `${entry.papers_exported || 0} papers, ${entry.questions_exported || 0} Qs, ${entry.images_exported || 0} images → data/ JSON`;
        } else {
          const rem = entry.papers_removed ? `, ${entry.papers_removed} removed` : '';
          summarySpan.textContent = `Papers: ${entry.papers_created || 0} new, ${entry.papers_updated || 0} updated, ${entry.papers_unchanged || 0} skipped${rem} · Images: ${entry.images_created || 0} new, ${entry.images_updated || 0} updated, ${entry.images_unchanged || 0} skipped`;
        }
        left.append(tag, summarySpan);

        const right = document.createElement('span');
        right.className = 'admin-sync-log-time';
        const actor = entry.actor ? `${entry.actor} · ` : '';
        right.textContent = `${actor}${formatDateTime(entry.timestamp)}`;

        row.append(left, right);
        logsListEl.appendChild(row);
      });
    }
  }

  if (window.VORTEX_SYNC_STATUS) {
    renderSyncPanel(window.VORTEX_SYNC_STATUS);
  }

  function setSyncButtonsDisabled(disabled) {
    if (exportDataJsonBtn) exportDataJsonBtn.disabled = disabled;
    if (syncFromJsonBtn) syncFromJsonBtn.disabled = disabled;
  }

  if (exportDataJsonBtn) {
    exportDataJsonBtn.addEventListener('click', async () => {
      const origLabel = exportDataJsonBtn.textContent;
      setSyncButtonsDisabled(true);
      exportDataJsonBtn.textContent = 'Exporting…';
      try {
        const data = await apiJson('/api/admin/sync/export-json', { method: 'POST' });
        if (data.sync_status) renderSyncPanel(data.sync_status);
        const msg = `Exported ${data.papers_exported} papers (${data.questions_exported || 0} Qs) & ${data.images_exported} images to data/ (${formatBytesLabel(data.papers_file_bytes)} + ${formatBytesLabel(data.images_file_bytes)}).`;
        if (jsonSyncStatusEl) jsonSyncStatusEl.textContent = msg;
        showToast(`Exported ${data.papers_exported} papers & ${data.images_exported} images to data/`);
      } catch (err) {
        showToast(err.message);
      } finally {
        exportDataJsonBtn.textContent = origLabel;
        setSyncButtonsDisabled(false);
      }
    });
  }

  if (syncFromJsonBtn) {
    syncFromJsonBtn.addEventListener('click', async () => {
      if (!window.confirm('Sync papers & images from data/ JSON into MongoDB?\n\nAlready created matching papers & images will be skipped (NOT recreated).')) {
        return;
      }
      const origLabel = syncFromJsonBtn.textContent;
      setSyncButtonsDisabled(true);
      syncFromJsonBtn.textContent = 'Syncing…';
      try {
        const data = await apiJson('/api/admin/sync/import-json', { method: 'POST' });
        if (data.sync_status) renderSyncPanel(data.sync_status);
        const removedPart = data.papers_removed ? `, ${data.papers_removed} removed` : '';
        const msg = `Synced: Papers ${data.papers_created} new, ${data.papers_updated} updated, ${data.papers_unchanged} skipped${removedPart} · Images ${data.images_created} new, ${data.images_updated} updated, ${data.images_unchanged} skipped.`;
        if (jsonSyncStatusEl) jsonSyncStatusEl.textContent = msg;
        showToast(msg);
        if ((data.papers_created + data.papers_updated + data.papers_removed) > 0) {
          setTimeout(() => window.location.reload(), 1000);
        }
      } catch (err) {
        showToast(err.message);
      } finally {
        syncFromJsonBtn.textContent = origLabel;
        setSyncButtonsDisabled(false);
      }
    });
  }

  // Wire papers grid, category tabs, Pro toggles, & controls
  document.querySelectorAll('#adminCategoryTabs .admin-tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#adminCategoryTabs .admin-tab').forEach(b => b.classList.remove('is-active'));
      btn.classList.add('is-active');
      activeCategory = btn.dataset.series;
      filterAdminPapersGrid(true);
    });
  });

  if (el('adminPaperSearch')) {
    el('adminPaperSearch').addEventListener('input', () => filterAdminPapersGrid(true));
  }

  document.querySelectorAll('#adminPapersGrid .paper-browser-card').forEach((card) => {
    card.addEventListener('click', () => openAdminPaper(Number(card.dataset.paperId)));
    card.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        openAdminPaper(Number(card.dataset.paperId));
      }
    });
  });

  document.querySelectorAll('#adminPapersGrid .admin-card-timer-btn').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      openPaperModal(Number(btn.dataset.editTimerId));
    });
  });

  document.querySelectorAll('#adminPapersGrid .pro-toggle-input').forEach((toggle) => {
    toggle.addEventListener('change', async () => {
      const paperId = Number(toggle.dataset.proPaperId);
      const nextPro = toggle.checked;
      const labelSpan = toggle.closest('.pro-toggle-wrap').querySelector('.pro-toggle-label');
      toggle.disabled = true;
      try {
        const data = await apiJson(`/api/admin/papers/${paperId}/pro`, {
          method: 'POST',
          body: JSON.stringify({ is_pro: nextPro }),
        });
        toggle.checked = Boolean(data.is_pro);
        if (labelSpan) labelSpan.textContent = data.is_pro ? 'Pro ₹99' : 'Free';
        showToast(data.is_pro ? 'Paper moved to Pro ₹99 plan.' : 'Paper set to Free plan.');
      } catch (err) {
        toggle.checked = !nextPro;
        showToast(err.message);
      } finally {
        toggle.disabled = false;
      }
    });
  });

  if (el('backToAdminPapersBtn')) {
    el('backToAdminPapersBtn').addEventListener('click', () => showAdminPapersGrid({ push: true }));
  }

  el('adminQSearch').addEventListener('input', () => {
    pageState.questions = 1;
    renderQuestions();
  });
  el('adminQPageSize').addEventListener('change', () => {
    pageState.questions = 1;
    renderQuestions();
  });
  el('toggleAllOptsBtn').addEventListener('click', () => {
    allOptsExpanded = !allOptsExpanded;
    updateToggleAllBtn();
    document.querySelectorAll('#adminQuestionsList .admin-q-card').forEach((card) => {
      const drawer = card.querySelector('.admin-q-drawer');
      const btn = card.querySelector('.admin-item-actions .button-soft');
      if (drawer) drawer.hidden = !allOptsExpanded;
      if (btn) btn.textContent = allOptsExpanded ? 'Hide Options' : 'Options ▾';
    });
  });
  el('addQuestionBtn').addEventListener('click', () => openQuestionModal(null));
  el('addUserBtn').addEventListener('click', () => openUserModal(null));
  if (el('adminUserSearch')) {
    el('adminUserSearch').addEventListener('input', () => {
      pageState.users = 1;
      renderUsers();
    });
  }
  if (el('adminUserPlanFilter')) {
    el('adminUserPlanFilter').addEventListener('change', () => {
      pageState.users = 1;
      renderUsers();
    });
  }
  el('refreshReportsBtn').addEventListener('click', loadReports);
  if (el('refreshFeedbackBtn')) el('refreshFeedbackBtn').addEventListener('click', loadFeedbacks);
  el('refreshAttemptsBtn').addEventListener('click', loadAttempts);

  el('paperModalClose').addEventListener('click', () => { el('paperModal').hidden = true; });
  el('paperModalCancel').addEventListener('click', () => { el('paperModal').hidden = true; });
  el('paperModalBackdrop').addEventListener('click', () => { el('paperModal').hidden = true; });

  el('userModalClose').addEventListener('click', () => { el('userModal').hidden = true; });
  el('userModalCancel').addEventListener('click', () => { el('userModal').hidden = true; });
  el('userModalBackdrop').addEventListener('click', () => { el('userModal').hidden = true; });

  window.addEventListener('popstate', () => {
    const match = window.location.pathname.match(/^\/admin\/paper\/(\d+)$/);
    if (match) {
      activateTab('questionsTab', { skipLoad: true });
      openAdminPaper(Number(match[1]), { preservePage: false, push: false });
    } else if (activeTab === 'questionsTab') {
      showAdminPapersGrid({ push: false });
    }
  });

  // Init from URL path & query parameters
  async function initAdminFromUrl() {
    const params = new URLSearchParams(window.location.search);
    const tabParam = (params.get('tab') || 'questions').toLowerCase();
    const targetTab = QUERY_TO_TAB[tabParam] || 'questionsTab';
    const pathMatch = window.location.pathname.match(/^\/admin\/paper\/(\d+)$/);
    const urlPaper = pathMatch
      ? Number(pathMatch[1])
      : (window.VORTEX_SELECTED_PAPER_ID || Number(params.get('paper') || 0) || null);
    const urlSearch = params.get('q') || '';
    const urlSize = params.get('size');
    const urlPage = Math.max(1, Number(params.get('page') || 1) || 1);

    const tabKey = TAB_TO_QUERY[targetTab] || 'questions';
    pageState[tabKey] = urlPage;

    await refreshPapersCache();

    if (targetTab === 'questionsTab') {
      activateTab('questionsTab', { skipLoad: true });
      if (urlPaper) {
        if (urlSearch) el('adminQSearch').value = urlSearch;
        if (urlSize && ['10', '20', '50'].includes(urlSize)) {
          el('adminQPageSize').value = urlSize;
        }
        await openAdminPaper(urlPaper, { preservePage: true, push: false });
      } else {
        const urlSeries = params.get('series');
        const validCats = ['all', ...(window.VORTEX_CATEGORIES || [])];
        if (urlSeries && validCats.includes(urlSeries)) {
          activeCategory = urlSeries;
          document.querySelectorAll('#adminCategoryTabs .admin-tab').forEach(b => {
            b.classList.toggle('is-active', b.dataset.series === urlSeries);
          });
        }
        if (urlSearch && el('adminPaperSearch')) el('adminPaperSearch').value = urlSearch;
        showAdminPapersGrid({ push: false });
      }
    } else {
      activateTab(targetTab);
      if (targetTab === 'updatesTab') {
        const reqSec = (params.get('info_section') || '').toLowerCase();
        if (INFO_SECTION_NAMES[reqSec]) {
          setActiveInfoSection(reqSec);
        }
      }
    }
  }

  initAdminFromUrl();
})();
