/* Fit local context diagrams to their content, including narrow layouts. */
(() => {
  'use strict';
  const diagrams = [...document.querySelectorAll('iframe.dl-diagram[src*="/context-visual/"]')];
  window.addEventListener('message', event => {
    if (event.origin !== location.origin || event.data?.type !== 'dl-context-height') return;
    const frame = diagrams.find(item => item.contentWindow === event.source);
    const height = Number(event.data.height);
    if (frame && Number.isFinite(height) && height >= 200 && height <= 8000) {
      frame.style.height = `${Math.ceil(height) + 2}px`;
    }
  });
  diagrams.forEach(frame => {
    const measure = () => frame.contentWindow.postMessage({type:'dl-context-measure'}, location.origin);
    frame.addEventListener('load', measure);
    measure();
  });
})();
