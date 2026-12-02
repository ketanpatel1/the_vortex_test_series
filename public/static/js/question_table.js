(() => {
  'use strict';

  const PIPE_ROW_RE = /^\s*\|(.+)\|\s*$/;
  const SEP_CELL_RE = /^:?-{2,}:?$/;

  function parsePipeRow(line) {
    const m = PIPE_ROW_RE.exec(line || '');
    if (!m) return null;
    const cells = m[1].split('|').map((cell) => cell.trim());
    return cells.length >= 2 ? cells : null;
  }

  function isSeparatorRow(cells) {
    return Array.isArray(cells) && cells.length >= 2 && cells.every((c) => SEP_CELL_RE.test(c));
  }

  function buildTableElement(rows) {
    const hasColHeader = rows.length >= 3 && isSeparatorRow(rows[1]);
    const colCount = rows[0].length;
    const isWide = !hasColHeader || colCount >= 5;

    const wrap = document.createElement('div');
    wrap.className = isWide ? 'q-table-wrap' : 'q-table-wrap is-compact';

    const table = document.createElement('table');
    table.className = hasColHeader ? 'q-table is-col-header' : 'q-table is-row-header';

    if (hasColHeader) {
      const thead = document.createElement('thead');
      const headTr = document.createElement('tr');
      rows[0].forEach((cellText) => {
        const th = document.createElement('th');
        th.scope = 'col';
        th.textContent = cellText;
        headTr.appendChild(th);
      });
      thead.appendChild(headTr);
      table.appendChild(thead);

      const tbody = document.createElement('tbody');
      for (let r = 2; r < rows.length; r += 1) {
        const tr = document.createElement('tr');
        rows[r].forEach((cellText) => {
          const td = document.createElement('td');
          td.textContent = cellText;
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
    } else {
      const tbody = document.createElement('tbody');
      rows.forEach((row) => {
        const tr = document.createElement('tr');
        row.forEach((cellText, idx) => {
          const cell = document.createElement(idx === 0 ? 'th' : 'td');
          if (idx === 0) cell.scope = 'row';
          cell.textContent = cellText;
          tr.appendChild(cell);
        });
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
    }

    wrap.appendChild(table);
    return wrap;
  }

  function flushTextSegment(frag, lines) {
    const joined = lines.join('\n').replace(/^\n+|\n+$/g, '');
    if (!joined) return;
    const block = document.createElement('span');
    block.className = 'q-text-seg';
    block.textContent = joined;
    frag.appendChild(block);
  }

  function renderRichText(targetEl, rawText) {
    if (!targetEl) return;
    const text = String(rawText || '').replace(/\r\n?/g, '\n');
    if (!text.includes('|')) {
      targetEl.textContent = text;
      return;
    }

    const lines = text.split('\n');
    const frag = document.createDocumentFragment();
    let textBuf = [];
    let i = 0;

    while (i < lines.length) {
      const firstCells = parsePipeRow(lines[i]);
      const secondCells = i + 1 < lines.length ? parsePipeRow(lines[i + 1]) : null;

      if (firstCells && secondCells && firstCells.length === secondCells.length) {
        const tableRows = [firstCells, secondCells];
        let j = i + 2;
        while (j < lines.length) {
          const nextCells = parsePipeRow(lines[j]);
          if (!nextCells || nextCells.length !== firstCells.length) break;
          tableRows.push(nextCells);
          j += 1;
        }
        flushTextSegment(frag, textBuf);
        textBuf = [];
        frag.appendChild(buildTableElement(tableRows));
        i = j;
        continue;
      }

      textBuf.push(lines[i]);
      i += 1;
    }

    flushTextSegment(frag, textBuf);
    targetEl.replaceChildren(frag);
  }

  function plainPreview(rawText) {
    return String(rawText || '')
      .replace(/^\|\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)+\s*\|\s*$/gm, ' ')
      .replace(/\|/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  }

  window.VortexQuestionRenderer = {
    renderRichText,
    plainPreview,
  };
})();
