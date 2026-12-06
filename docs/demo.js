/* 仅用于 GitHub Pages 静态预览：注入公开授权的示例图片。 */
(function () {
  const samples = [
    { file: 'samples/sample-1.webp', title: '示例 01 · 车窗晨光' },
    { file: 'samples/sample-2.webp', title: '示例 02 · 街角大衣' },
    { file: 'samples/sample-3.webp', title: '示例 03 · 秋日卷发' },
    { file: 'samples/sample-4.webp', title: '示例 04 · 花园侧影' },
    { file: 'samples/sample-5.webp', title: '示例 05 · 暖光人像' },
    { file: 'samples/sample-6.webp', title: '示例 06 · 林间漫步' },
    { file: 'samples/sample-7.webp', title: '示例 07 · 墨镜反光' },
    { file: 'samples/sample-8.webp', title: '示例 08 · 冬日街拍' },
  ];
  function injectRecent() {
    const box = document.querySelector('#recent-images');
    if (!box) return;
    const i2v = !document.querySelector('#i2v-options')?.hidden;
    box.innerHTML = samples.map((s, i) =>
      '<div class="recent-item" data-demo-index="' + i + '">' +
        '<div class="recent-preview"><img class="nsfw-media" loading="lazy" src="' + s.file + '" alt="' + s.title + '"></div>' +
        (i2v ? '<button type="button" class="mini recent-action demo-first-frame">用作首帧</button>' : '') +
      '</div>').join('');
    const more = document.querySelector('#recent-images-more');
    if (more) more.hidden = true;
  }

  async function useDemoFirstFrame(index) {
    try {
      const sample = samples[index] || samples[0];
      const response = await fetch(sample.file);
      const blob = await response.blob();
      const file = new File([blob], sample.file.split('/').pop(), { type: blob.type || 'image/webp' });
      setUpload('i2vImage', file);
      renderPreviews();
      updateHint();
      toast('已用作首帧（示例）');
    } catch (error) {
      toast('示例首帧加载失败：' + error.message, 'warn');
    }
  }

  function injectStage() {
    const stage = document.querySelector('#stage');
    if (!stage || stage.dataset.demo) return;
    stage.dataset.demo = '1';
    stage.innerHTML =
      '<figure class="demo-stage">' +
        '<img class="nsfw-media" src="samples/sample-2.webp" alt="示例作品">' +
        '<figcaption>示例作品 · 静态预览</figcaption>' +
      '</figure>';
  }


  function historyRows() { return window.demoHistory || []; }
  function openHistory(index) {
    const rows = historyRows();
    const row = rows[index];
    if (!row) return;
    openLightbox(row.sample, row.title, null, false, {
      list: rows.map(item => ({ url: item.sample, cap: item.title })),
      index,
    });
  }
  function fixHistory() {
    const grid = document.querySelector('#history-images');
    if (!grid) return;
    grid.querySelectorAll('.tile').forEach(tile => {
      const img = tile.querySelector('img');
      if (!img) return;
      const source = img.getAttribute('src') || '';
      const match = source.match(/[?&]file=([^&]+)/);
      if (!match) return;
      const file = decodeURIComponent(match[1]);
      tile.dataset.demoFile = file;
      const row = historyRows().find(item => item.file === file);
      if (row && img.getAttribute('src') !== row.sample) img.src = row.sample;
    });
    grid.querySelectorAll('.libdel').forEach(button => { button.hidden = true; });
    if (!grid.dataset.demoBound) {
      grid.dataset.demoBound = '1';
      grid.addEventListener('click', event => {
        const tile = event.target.closest('.tile');
        if (!tile) return;
        const file = tile.dataset.demoFile;
        const index = file ? historyRows().findIndex(item => item.file === file) : -1;
        event.stopImmediatePropagation();
        event.preventDefault();
        if (index >= 0) openHistory(index);
      }, true);
    }
  }

  function injectSources() {
    const links =
      '<a href="https://github.com/Arekejoker/qwen21-nsfw-pose-skill" target="_blank" rel="noopener">qwen21-nsfw-pose-skill</a>' +
      '<a href="https://github.com/anhao/ai-pose-gallery-zh" target="_blank" rel="noopener">ai-pose-gallery-zh</a>' +
      '<a href="https://ai-pose-gallery.anhao.app/" target="_blank" rel="noopener">在线姿势图库</a>';
    for (const [id, label] of [['view-avatars', '头像'], ['view-poses', '姿势']]) {
      const view = document.getElementById(id);
      if (!view || view.querySelector('.demo-source')) continue;
      const head = view.querySelector('.library-catalog-head');
      if (!head) continue;
      const box = document.createElement('div');
      box.className = 'demo-source';
      box.innerHTML = '<b>' + label + '数据来源参考（仅链接，本页使用 CC0 占位图）：</b>' + links;
      head.insertAdjacentElement('afterend', box);
    }
  }

  function inject() {
    injectRecent();
    injectStage();
    injectSources();
  }

  function openSample(index) {
    const sample = samples[index] || samples[0];
    const rest = samples.map(s => ({ url: s.file, cap: s.title, ctx: null }));
    openLightbox(sample.file, sample.title, null, false, { list: rest, index: index || 0 });
  }

  function bind() {
    const recent = document.querySelector('#recent-images');
    if (recent && !recent.dataset.demoBound) {
      recent.dataset.demoBound = '1';
      recent.addEventListener('click', event => {
        const item = event.target.closest('.recent-item');
        if (!item) return;
        event.stopImmediatePropagation();
        event.preventDefault();
        const index = Number(item.dataset.demoIndex) || 0;
        if (event.target.closest('.demo-first-frame')) useDemoFirstFrame(index);
        else openSample(index);
      }, true);
    }
    const stage = document.querySelector('#stage');
    if (stage && !stage.dataset.demoBound) {
      stage.dataset.demoBound = '1';
      stage.addEventListener('click', event => {
        if (!event.target.closest('.demo-stage')) return;
        event.stopImmediatePropagation();
        event.preventDefault();
        openSample(1);
      }, true);
    }
  }

  function start() {
    inject();
    bind();
    fixHistory();
    const renderHistory = window.renderHistory;
    if (typeof renderHistory === 'function' && !renderHistory.demoWrapped) {
      window.renderHistory = function () {
        const result = renderHistory.apply(this, arguments);
        setTimeout(fixHistory, 0);
        return result;
      };
      window.renderHistory.demoWrapped = true;
    }
    const render = window.renderRecentGrids;
    if (typeof render === 'function' && !render.demoWrapped) {
      window.renderRecentGrids = function () {
        const result = render.apply(this, arguments);
        injectRecent();
        bind();
        return result;
      };
      window.renderRecentGrids.demoWrapped = true;
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => setTimeout(start, 300));
  } else {
    setTimeout(start, 300);
  }
})();
