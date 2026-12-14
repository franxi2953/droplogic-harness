/* Progressively enhance grouped explanations; headings remain linkable. */
(() => {
  'use strict';
  document.querySelectorAll('.dl-context-tabs').forEach(container => {
    const list = container.querySelector('.dl-context-tab-list');
    const buttons = [...list.querySelectorAll('[data-context-tab]')];
    const panels = buttons.map(button => document.getElementById(button.getAttribute('aria-controls')));
    function select(index) {
      buttons.forEach((button, position) => {
        const selected = position === index;
        button.setAttribute('aria-selected', String(selected));
        button.tabIndex = selected ? 0 : -1;
        panels[position].hidden = !selected;
      });
    }
    function selectHash() {
      let anchor;
      try { anchor = document.getElementById(decodeURIComponent(location.hash.slice(1))); }
      catch { return; }
      const index = panels.findIndex(panel => panel === anchor || panel.contains(anchor));
      if (index >= 0) select(index);
    }
    list.setAttribute('role', 'tablist');
    buttons.forEach((button, index) => {
      button.setAttribute('role', 'tab');
      panels[index].setAttribute('role', 'tabpanel');
      panels[index].setAttribute('aria-labelledby', button.id);
      panels[index].tabIndex = 0;
      button.addEventListener('click', () => {
        select(index);
        history.replaceState(null, '', `#${button.dataset.contextTab}`);
      });
      button.addEventListener('keydown', event => {
        let next;
        if (event.key === 'ArrowRight') next = (index + 1) % buttons.length;
        if (event.key === 'ArrowLeft') next = (index - 1 + buttons.length) % buttons.length;
        if (event.key === 'Home') next = 0;
        if (event.key === 'End') next = buttons.length - 1;
        if (next === undefined) return;
        event.preventDefault();
        buttons[next].focus();
        buttons[next].click();
      });
    });
    select(0);
    selectHash();
    list.hidden = false;
    window.addEventListener('hashchange', selectHash);
    window.addEventListener('popstate', selectHash);
  });
})();
