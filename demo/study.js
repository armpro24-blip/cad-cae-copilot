const get = id => document.getElementById(id);
const slider = document.querySelector('[type=range]');
const views = document.querySelector('.views');

function showView() {
  const view = views.querySelector(':checked').value;
  get('blank').hidden = !['before', 'compare'].includes(view);
  get('arms').hidden = !['after', 'compare', 'loads'].includes(view);
  get('map').hidden = get('scale').hidden = view !== 'field';
  get('forces').hidden = view !== 'loads';
  get('wipe').hidden = view !== 'compare';
  document.querySelector('.stage').classList.toggle('compare', view === 'compare');
  for (const caption of document.querySelectorAll('[data-view]')) {
    caption.hidden = view !== caption.dataset.view;
  }
}

function compare() {
  slider.setAttribute('aria-valuetext', slider.value + '% before, ' + (100 - slider.value) + '% after');
  document.querySelector('.stage').style.setProperty('--split', slider.value + '%');
}

slider.addEventListener('input', compare);
views.addEventListener('change', showView);
compare();
showView();
