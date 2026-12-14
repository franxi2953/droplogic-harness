/* Render LaTeX throughout the docs with locally bundled KaTeX. */
(() => {
  'use strict';
  function renderMath() {
    document.querySelectorAll('.arithmatex:not([data-math-rendered])').forEach(element => {
      const display = element.tagName === 'DIV';
      const expression = element.textContent.trim();
      const delimiters = display ? ['\\[', '\\]'] : ['\\(', '\\)'];
      const source = expression.startsWith(delimiters[0]) && expression.endsWith(delimiters[1])
        ? expression.slice(2, -2) : expression;
      katex.render(source, element, {displayMode: display, throwOnError: false, trust: false});
      element.dataset.mathRendered = 'true';
    });
  }
  if (typeof document$ !== 'undefined') document$.subscribe(renderMath);
  else renderMath();
})();
