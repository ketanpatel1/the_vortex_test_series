(() => {
  'use strict';

  const el = (id) => document.getElementById(id);

  function appendImageStrip(container, paths, altPrefix = 'Question', maxHeight = 200) {
    if (!container || !Array.isArray(paths) || !paths.length) return;
    const wrap = document.createElement('div');
    wrap.className = 'paper-viewer-imgs';
    paths.forEach((imgPath) => {
      const img = document.createElement('img');
      img.src = `/static/${imgPath}`;
      img.alt = `${altPrefix} figure`;
      img.loading = 'lazy';
      if (maxHeight) img.style.maxHeight = `${maxHeight}px`;
      wrap.appendChild(img);
    });
    container.appendChild(wrap);
  }

  function create({ getPaperId, getDefaultSection, onSaved, onNotify } = {}) {
    const modal = el('questionModal');
    const form = el('questionForm');
    if (!modal || !form) return null;

    let editingQuestionNumber = null;
    let stemImages = [];
    let optImages = [[], [], [], []];
    let solutionImages = [];
    let uploadingCount = 0;

    const notify = (msg) => {
      if (typeof onNotify === 'function') onNotify(msg);
      else window.alert(msg);
    };

    function renderImageChips(container, list, onRemove) {
      if (!container) return;
      container.replaceChildren();
      container.hidden = !list.length;
      list.forEach((imgPath, idx) => {
        const chip = document.createElement('div');
        chip.className = 'q-editor-img-chip';

        const img = document.createElement('img');
        img.src = `/static/${imgPath}`;
        img.alt = 'Uploaded figure';

        const rmBtn = document.createElement('button');
        rmBtn.type = 'button';
        rmBtn.className = 'q-editor-img-remove';
        rmBtn.textContent = '×';
        rmBtn.title = 'Remove image';
        rmBtn.setAttribute('aria-label', 'Remove image');
        rmBtn.addEventListener('click', () => {
          onRemove(idx);
        });

        chip.append(img, rmBtn);
        container.appendChild(chip);
      });
    }

    function renderAllPreviews() {
      renderImageChips(el('qStemImgsPreview'), stemImages, (idx) => {
        stemImages.splice(idx, 1);
        renderAllPreviews();
      });
      for (let i = 0; i < 4; i += 1) {
        renderImageChips(el(`qOptImgs${i + 1}`), optImages[i], (idx) => {
          optImages[i].splice(idx, 1);
          renderAllPreviews();
        });
      }
      renderImageChips(el('qSolImgsPreview'), solutionImages, (idx) => {
        solutionImages.splice(idx, 1);
        renderAllPreviews();
      });
    }

    async function uploadFiles(files, targetList, triggerBtn, idleLabel) {
      if (!files || !files.length) return;
      const paperId = Number(typeof getPaperId === 'function' ? getPaperId() : 0) || 0;
      uploadingCount += 1;
      if (triggerBtn) {
        triggerBtn.disabled = true;
        triggerBtn.textContent = 'Uploading…';
      }
      const saveBtn = el('qQuestionSaveBtn');
      if (saveBtn) saveBtn.disabled = true;

      try {
        for (const file of Array.from(files)) {
          const fd = new FormData();
          fd.append('image', file);
          fd.append('paper_id', String(paperId));
          const res = await fetch('/api/admin/images/upload', {
            method: 'POST',
            body: fd,
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(data.error || 'Image upload failed.');
          if (data.path && !targetList.includes(data.path)) {
            targetList.push(data.path);
          }
        }
        renderAllPreviews();
      } catch (err) {
        notify(err.message || 'Image upload failed.');
      } finally {
        uploadingCount = Math.max(0, uploadingCount - 1);
        if (triggerBtn) {
          triggerBtn.disabled = false;
          triggerBtn.textContent = idleLabel;
        }
        if (saveBtn && uploadingCount === 0) saveBtn.disabled = false;
      }
    }

    function open(q = null) {
      editingQuestionNumber = q ? Number(q.number) : null;
      el('questionModalTitle').textContent = q ? `Edit Question ${q.number}` : 'Add New Question';
      const defaultSec = typeof getDefaultSection === 'function' ? getDefaultSection() : 'General';
      el('qSectionInput').value = q ? (q.section || defaultSec) : (defaultSec || 'General');
      el('qTextInput').value = q ? (q.text || '') : '';
      stemImages = q && Array.isArray(q.stem_images) ? [...q.stem_images] : [];

      const opts = q && Array.isArray(q.options) ? q.options : [{}, {}, {}, {}];
      for (let i = 0; i < 4; i += 1) {
        const opt = opts[i] || {};
        el(`qOpt${i + 1}`).value = opt.text || '';
        optImages[i] = Array.isArray(opt.images) ? [...opt.images] : [];
      }

      const fallbackCorrect = Array.isArray(q?.correct_options) && q.correct_options.length
        ? q.correct_options[0]
        : (q?.correct_option || 1);
      el('qCorrectSelect').value = String(fallbackCorrect);
      const solInput = el('qSolutionInput');
      if (solInput) solInput.value = q ? (q.solution || q.solution_en || q.solution_gu || '') : '';
      solutionImages = q && Array.isArray(q.solution_images) ? [...q.solution_images] : [];
      renderAllPreviews();
      modal.hidden = false;
    }

    function close() {
      modal.hidden = true;
      editingQuestionNumber = null;
    }

    const stemBtn = el('qStemAddImgBtn');
    const stemInput = el('qStemImgFileInput');
    if (stemBtn && stemInput) {
      stemBtn.addEventListener('click', () => {
        stemInput.value = '';
        stemInput.click();
      });
      stemInput.addEventListener('change', () => {
        uploadFiles(stemInput.files, stemImages, stemBtn, '+ Add Image');
      });
    }

    const solBtn = el('qSolAddImgBtn');
    const solImgInput = el('qSolImgFileInput');
    if (solBtn && solImgInput) {
      solBtn.addEventListener('click', () => {
        solImgInput.value = '';
        solImgInput.click();
      });
      solImgInput.addEventListener('change', () => {
        uploadFiles(solImgInput.files, solutionImages, solBtn, '+ Add Image');
      });
    }

    for (let idx = 1; idx <= 4; idx += 1) {
      const btn = modal.querySelector(`[data-opt-img-add="${idx}"]`);
      const input = modal.querySelector(`[data-opt-img-input="${idx}"]`);
      if (btn && input) {
        const listRefIndex = idx - 1;
        btn.addEventListener('click', () => {
          input.value = '';
          input.click();
        });
        input.addEventListener('change', () => {
          uploadFiles(input.files, optImages[listRefIndex], btn, '+');
        });
      }
    }

    el('questionModalClose')?.addEventListener('click', close);
    el('questionModalCancel')?.addEventListener('click', close);
    el('questionModalBackdrop')?.addEventListener('click', close);

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (uploadingCount > 0) {
        notify('Please wait for image upload to finish.');
        return;
      }
      const paperId = Number(typeof getPaperId === 'function' ? getPaperId() : 0);
      if (!paperId) return;

      const textVal = el('qTextInput').value.trim();
      if (!textVal && !stemImages.length) {
        notify('Please enter question text or add at least one question image.');
        return;
      }

      const payload = {
        section: el('qSectionInput').value,
        text: textVal,
        stem_images: [...stemImages],
        options: [0, 1, 2, 3].map((i) => ({
          text: el(`qOpt${i + 1}`).value,
          images: [...optImages[i]],
        })),
        correct_option: Number(el('qCorrectSelect').value),
        solution: (el('qSolutionInput')?.value || '').trim(),
        solution_images: [...solutionImages],
      };

      const saveBtn = el('qQuestionSaveBtn');
      if (saveBtn) saveBtn.disabled = true;
      try {
        const isEdit = editingQuestionNumber !== null;
        const url = isEdit
          ? `/api/admin/papers/${paperId}/questions/${editingQuestionNumber}`
          : `/api/admin/papers/${paperId}/questions`;
        const res = await fetch(url, {
          method: isEdit ? 'PUT' : 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || 'Failed to save question.');

        notify(isEdit ? `Question ${editingQuestionNumber} updated.` : 'New question added.');
        close();
        if (typeof onSaved === 'function') await onSaved(data.question, isEdit);
      } catch (err) {
        notify(err.message || 'Failed to save question.');
      } finally {
        if (saveBtn) saveBtn.disabled = false;
      }
    });

    return { open, close };
  }

  window.VortexQuestionEditor = {
    create,
    appendImageStrip,
  };
})();
