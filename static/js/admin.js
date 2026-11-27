(() => {
  'use strict';

  const el = (id) => document.getElementById(id);
  const toast = el('toast');
  let toastTimer = null;

  let papersCache = [];
  let questionsCache = [];
  let usersCache = [];
  let editingQuestionNumber = null;
  let editingUserId = null;

  function showToast(msg) {
    toast.textContent = msg;
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('show'), 2400);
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
  document.querySelectorAll('.admin-tab').forEach((tabBtn) => {
    tabBtn.addEventListener('click', () => {
      document.querySelectorAll('.admin-tab').forEach(b => b.classList.remove('is-active'));
      document.querySelectorAll('.admin-panel').forEach(p => { p.hidden = true; });
      tabBtn.classList.add('is-active');
      el(tabBtn.dataset.tab).hidden = false;

      if (tabBtn.dataset.tab === 'usersTab') loadUsers();
      if (tabBtn.dataset.tab === 'reportsTab') loadReports();
      if (tabBtn.dataset.tab === 'attemptsTab') loadAttempts();
    });
  });

  // -------------------------------------------------------------------------
  // Papers & Questions
  // -------------------------------------------------------------------------

  async function refreshPapersSelect(selectIdAfter = null) {
    const data = await apiJson('/api/admin/papers');
    papersCache = data.papers || [];
    const select = el('adminPaperSelect');
    const current = selectIdAfter || Number(select.value);
    select.replaceChildren();
    papersCache.forEach((p) => {
      const opt = document.createElement('option');
      opt.value = p.id;
      opt.textContent = `Paper ${p.display_num} (${p.date} · ${p.time})`;
      select.appendChild(opt);
    });
    if (papersCache.some(p => p.id === current)) {
      select.value = String(current);
    }
  }

  async function loadQuestions() {
    const paperId = el('adminPaperSelect').value;
    if (!paperId) {
      el('adminQuestionsList').replaceChildren();
      el('adminQCount').textContent = '0 questions';
      return;
    }
    try {
      const data = await apiJson(`/api/admin/papers/${paperId}/questions`);
      questionsCache = data.questions || [];
      renderQuestions();
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderQuestions() {
    const term = el('adminQSearch').value.trim().toLowerCase();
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
      return;
    }

    filtered.forEach((q) => {
      const item = document.createElement('article');
      item.className = 'admin-item-card';

      const head = document.createElement('div');
      head.className = 'admin-item-head';
      const title = document.createElement('div');
      title.innerHTML = `<strong>Q.${q.number}</strong> <span class="question-section">${q.section}</span> <span class="admin-ans-pill">Ans: Option ${q.correct_option}</span>`;

      const actions = document.createElement('div');
      actions.className = 'admin-item-actions';

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'button button-outline';
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', () => openQuestionModal(q));

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'button button-danger';
      delBtn.textContent = 'Delete';
      delBtn.addEventListener('click', () => deleteQuestion(q.number));

      actions.append(editBtn, delBtn);
      head.append(title, actions);

      const prompt = document.createElement('p');
      prompt.className = 'admin-item-text';
      prompt.textContent = q.text || '(Image-based question)';

      const opts = document.createElement('div');
      opts.className = 'admin-opts-preview';
      (q.options || []).forEach((o) => {
        const span = document.createElement('span');
        if (o.id === q.correct_option) span.className = 'is-correct';
        span.textContent = `${o.id}. ${o.text || '[Image]'}`;
        opts.appendChild(span);
      });

      item.append(head, prompt, opts);
      list.appendChild(item);
    });
  }

  function openQuestionModal(q = null) {
    editingQuestionNumber = q ? q.number : null;
    el('questionModalTitle').textContent = q ? `Edit Question ${q.number}` : 'Add New Question';
    el('qSectionInput').value = q ? q.section : (questionsCache[0]?.section || 'English');
    el('qTextInput').value = q ? q.text : '';
    const opts = q ? q.options : [{ text: '' }, { text: '' }, { text: '' }, { text: '' }];
    el('qOpt1').value = opts[0]?.text || '';
    el('qOpt2').value = opts[1]?.text || '';
    el('qOpt3').value = opts[2]?.text || '';
    el('qOpt4').value = opts[3]?.text || '';
    el('qCorrectSelect').value = String(q ? q.correct_option : 1);
    el('questionModal').hidden = false;
  }

  function closeQuestionModal() {
    el('questionModal').hidden = true;
    editingQuestionNumber = null;
  }

  el('questionForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const paperId = el('adminPaperSelect').value;
    const payload = {
      section: el('qSectionInput').value,
      text: el('qTextInput').value,
      options: [
        { text: el('qOpt1').value },
        { text: el('qOpt2').value },
        { text: el('qOpt3').value },
        { text: el('qOpt4').value },
      ],
      correct_option: Number(el('qCorrectSelect').value),
    };
    try {
      if (editingQuestionNumber !== null) {
        await apiJson(`/api/admin/papers/${paperId}/questions/${editingQuestionNumber}`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        showToast(`Question ${editingQuestionNumber} updated.`);
      } else {
        await apiJson(`/api/admin/papers/${paperId}/questions`, {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        showToast('New question added.');
      }
      closeQuestionModal();
      await loadQuestions();
    } catch (err) {
      showToast(err.message);
    }
  });

  async function deleteQuestion(qNum) {
    if (!window.confirm(`Delete Question ${qNum}? This updates papers.json immediately.`)) return;
    const paperId = el('adminPaperSelect').value;
    try {
      await apiJson(`/api/admin/papers/${paperId}/questions/${qNum}`, { method: 'DELETE' });
      showToast(`Question ${qNum} deleted.`);
      await loadQuestions();
    } catch (err) {
      showToast(err.message);
    }
  }

  el('editPaperBtn').addEventListener('click', () => {
    const paperId = Number(el('adminPaperSelect').value);
    const p = papersCache.find(item => item.id === paperId);
    if (!p) return;
    el('pDateInput').value = p.date;
    el('pTimeInput').value = p.time;
    el('pDurationInput').value = p.duration_minutes;
    el('paperModal').hidden = false;
  });

  el('paperForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const paperId = Number(el('adminPaperSelect').value);
    try {
      await apiJson(`/api/admin/papers/${paperId}`, {
        method: 'PUT',
        body: JSON.stringify({
          date: el('pDateInput').value,
          time: el('pTimeInput').value,
          duration_minutes: Number(el('pDurationInput').value),
        }),
      });
      el('paperModal').hidden = true;
      await refreshPapersSelect(paperId);
      showToast('Paper details updated.');
    } catch (err) {
      showToast(err.message);
    }
  });

  el('deletePaperBtn').addEventListener('click', async () => {
    const paperId = Number(el('adminPaperSelect').value);
    const p = papersCache.find(item => item.id === paperId);
    if (!p) return;
    if (!window.confirm(`Delete Paper ${p.display_num} (${p.date}) permanently?`)) return;
    try {
      await apiJson(`/api/admin/papers/${paperId}`, { method: 'DELETE' });
      await refreshPapersSelect();
      await loadQuestions();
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
      const tbody = el('adminUsersBody');
      tbody.replaceChildren();

      usersCache.forEach((u) => {
        const tr = document.createElement('tr');
        const isSelf = u.id === window.VORTEX_CURRENT_USER_ID;

        tr.innerHTML = `
          <td>${u.id}</td>
          <td></td>
          <td></td>
          <td></td>
          <td></td>
          <td><span class="role-tag ${u.role === 'admin' ? 'role-admin' : 'role-user'}">${u.role.toUpperCase()}</span></td>
          <td class="admin-table-actions"></td>
        `;
        tr.children[1].textContent = u.full_name;
        tr.children[2].textContent = u.username;
        tr.children[3].textContent = u.email;
        tr.children[4].textContent = u.phone || '—';

        const actionsTd = tr.children[6];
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
        tbody.appendChild(tr);
      });
    } catch (err) {
      showToast(err.message);
    }
  }

  function openUserModal(u = null) {
    editingUserId = u ? u.id : null;
    el('userModalTitle').textContent = u ? `Edit User: ${u.username}` : 'Add User / Admin';
    el('uFullName').value = u ? u.full_name : '';
    el('uUsername').value = u ? u.username : '';
    el('uEmail').value = u ? u.email : '';
    el('uPhone').value = u ? (u.phone || '') : '';
    el('uRole').value = u ? u.role : 'user';
    el('uPassword').value = '';
    el('uPassword').required = !u;
    el('uPasswordLabel').textContent = u ? 'New Password (leave blank to keep current)' : 'Password';
    el('userModal').hidden = false;
  }

  el('userForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const payload = {
      full_name: el('uFullName').value,
      username: el('uUsername').value,
      email: el('uEmail').value,
      phone: el('uPhone').value,
      role: el('uRole').value,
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
    if (!window.confirm(`Delete user "${u.username}" and all their attempts?`)) return;
    try {
      await apiJson(`/api/admin/users/${u.id}`, { method: 'DELETE' });
      showToast(`Deleted user ${u.username}.`);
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
      const reports = data.reports || [];
      const list = el('adminReportsList');
      list.replaceChildren();

      if (!reports.length) {
        const empty = document.createElement('p');
        empty.className = 'empty-search';
        empty.textContent = 'No question mistake reports submitted yet.';
        list.appendChild(empty);
        return;
      }

      reports.forEach((r) => {
        const card = document.createElement('article');
        card.className = 'admin-item-card';

        const head = document.createElement('div');
        head.className = 'admin-item-head';
        const info = document.createElement('div');
        const badgeClass = r.status === 'resolved' ? 'review-status correct' : 'review-status incorrect';
        info.innerHTML = `<strong>${r.paper_title} · Q.${r.question_number}</strong> <span class="${badgeClass}">${r.status.toUpperCase()}</span>`;

        const actions = document.createElement('div');
        actions.className = 'admin-item-actions';

        const jumpBtn = document.createElement('button');
        jumpBtn.type = 'button';
        jumpBtn.className = 'button button-outline';
        jumpBtn.textContent = 'Edit Question';
        jumpBtn.addEventListener('click', async () => {
          document.querySelector('[data-tab="questionsTab"]').click();
          el('adminPaperSelect').value = String(r.paper_id);
          await loadQuestions();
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
        body.textContent = `By @${r.username} · ${r.issue_type}${r.note ? ' — ' + r.note : ''}`;

        card.append(head, body);
        list.appendChild(card);
      });
    } catch (err) {
      showToast(err.message);
    }
  }

  // -------------------------------------------------------------------------
  // Exam Attempts
  // -------------------------------------------------------------------------

  async function loadAttempts() {
    try {
      const data = await apiJson('/api/admin/attempts');
      const attempts = data.attempts || [];
      const tbody = el('adminAttemptsBody');
      tbody.replaceChildren();

      if (!attempts.length) {
        const tr = document.createElement('tr');
        tr.innerHTML = '<td colspan="6" style="text-align:center;color:#64748b;padding:20px;">No exam attempts recorded yet.</td>';
        tbody.appendChild(tr);
        return;
      }

      attempts.forEach((a) => {
        const tr = document.createElement('tr');
        const statusText = a.submitted ? 'Submitted' : 'In Progress';
        const scoreText = a.submitted && a.score !== null ? `${a.score} / ${a.max_score}` : '—';
        const cwText = a.submitted ? `${a.correct_count} ✓ / ${a.wrong_count} ✗` : '—';

        tr.innerHTML = `
          <td></td>
          <td></td>
          <td><span class="review-status ${a.submitted ? 'correct' : 'unanswered'}">${statusText}</span></td>
          <td><strong>${scoreText}</strong></td>
          <td>${cwText}</td>
          <td class="admin-table-actions"></td>
        `;
        tr.children[0].textContent = `${a.full_name} (@${a.username})`;
        tr.children[1].textContent = a.paper_title;

        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'button button-danger';
        delBtn.textContent = 'Delete Attempt';
        delBtn.addEventListener('click', async () => {
          if (!window.confirm(`Delete this attempt for @${a.username}? They will be able to take it again.`)) return;
          await apiJson(`/api/admin/attempts/${a.id}`, { method: 'DELETE' });
          showToast('Attempt deleted.');
          loadAttempts();
        });
        tr.children[5].appendChild(delBtn);
        tbody.appendChild(tr);
      });
    } catch (err) {
      showToast(err.message);
    }
  }

  // Wire modal closes & controls
  el('adminPaperSelect').addEventListener('change', loadQuestions);
  el('adminQSearch').addEventListener('input', renderQuestions);
  el('addQuestionBtn').addEventListener('click', () => openQuestionModal(null));
  el('addUserBtn').addEventListener('click', () => openUserModal(null));
  el('refreshReportsBtn').addEventListener('click', loadReports);
  el('refreshAttemptsBtn').addEventListener('click', loadAttempts);

  el('questionModalClose').addEventListener('click', closeQuestionModal);
  el('questionModalCancel').addEventListener('click', closeQuestionModal);
  el('questionModalBackdrop').addEventListener('click', closeQuestionModal);

  el('paperModalClose').addEventListener('click', () => { el('paperModal').hidden = true; });
  el('paperModalCancel').addEventListener('click', () => { el('paperModal').hidden = true; });
  el('paperModalBackdrop').addEventListener('click', () => { el('paperModal').hidden = true; });

  el('userModalClose').addEventListener('click', () => { el('userModal').hidden = true; });
  el('userModalCancel').addEventListener('click', () => { el('userModal').hidden = true; });
  el('userModalBackdrop').addEventListener('click', () => { el('userModal').hidden = true; });

  // Init
  refreshPapersSelect().then(loadQuestions);
})();
