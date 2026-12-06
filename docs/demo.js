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
    box.innerHTML = samples.map((s, i) =>
      '<div class="recent-item" data-demo-index="' + i + '">' +
        '<div class="recent-preview"><img class="nsfw-media" loading="lazy" src="' + s.file + '" alt="' + s.title + '"></div>' +
      '</div>').join('');
    const more = document.querySelector('#recent-images-more');
    if (more) more.hidden = true;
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
      box.innerHTML = '<b>' + label + '数据来源（仅链接，本仓库不复制图片）：</b>' + links;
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
        openSample(Number(item.dataset.demoIndex) || 0);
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
