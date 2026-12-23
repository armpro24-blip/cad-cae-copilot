const get = id => document.getElementById(id);
const slider = document.querySelector('[type=range]');

/* A group of radios shows the [data-view] with the same value inside its scope. */
function link(scope, name, after = () => {}) {
  const show = () => {
    const view = scope.querySelector(`[name=${name}]:checked`).value;
    for (const part of scope.querySelectorAll('[data-view]')) part.hidden = part.dataset.view !== view;
    after(view);
  };
  scope.addEventListener('change', event => { if (event.target.name === name) show(); });
  show();
  return show;
}

link(document.querySelector('.study'), 'view', view => {
  get('blank').hidden = !['before', 'compare'].includes(view);
  get('arms').hidden = !['after', 'compare', 'loads'].includes(view);
  get('map').hidden = get('scale').hidden = view !== 'field';
  get('forces').hidden = view !== 'loads';
  get('wipe').hidden = view !== 'compare';
  document.querySelector('.stage').classList.toggle('compare', view === 'compare');
});
link(document.querySelector('.withdrawn'), 'load', view => {
  document.querySelector('.withdrawn').classList.toggle('varied', view === 'varied');
});

function compare() {
  slider.setAttribute('aria-valuetext', slider.value + '% before, ' + (100 - slider.value) + '% after');
  document.querySelector('.stage').style.setProperty('--split', slider.value + '%');
}
slider.addEventListener('input', compare);
compare();

/* The first two stories play once when they come into view, until the visitor takes over. */
for (const [id, name] of [['operations', 'operation'], ['workflow', 'step']]) {
  const scope = get(id);
  const show = link(scope, name);
  const figure = scope.querySelector('figure');
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) continue;
  const radios = [...scope.querySelectorAll(`[name=${name}]`)];
  let timer;
  const stop = () => {
    clearInterval(timer);
    watcher.disconnect();
    figure.setAttribute('aria-live', 'polite');
  };
  const watcher = new IntersectionObserver(([entry]) => {
    clearInterval(timer);
    if (!entry.isIntersecting) return;
    timer = setInterval(() => {
      const next = radios[radios.findIndex(radio => radio.checked) + 1];
      if (!next) return stop();
      next.checked = true;
      show();
    }, 2600);
  }, { threshold: .6 });
  watcher.observe(figure);
  for (const event of ['pointerdown', 'keydown']) scope.addEventListener(event, stop);
}
