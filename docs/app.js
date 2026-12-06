'use strict';
const labels = { trial: 'Пробный доступ', credits: 'Кредиты', promo: 'Промокод' };
const formatDate = new Intl.DateTimeFormat('ru-RU', {day: 'numeric', month: 'long'});
const formatTime = new Intl.DateTimeFormat('ru-RU', {day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit'});
const elem = (id) => document.getElementById(id);
let offers = [], filter = 'all', checked = 0;
function node(tag, text, className) {
  const el = document.createElement(tag);
  el.textContent = text;
  if (className) el.className = className;
  return el;
}
function safe(offer) {
  if (!offer || !Object.hasOwn(labels, offer.kind) || !offer.product || !offer.benefit || !offer.conditions) return false;
  try {
    const url = new URL(offer.url);
    return url.protocol === 'https:' && url.hostname === offer.domain && !url.username && !url.password && !url.port;
  } catch { return false; }
}
function countText(n) {
  const forms = {one: 'предложение', few: 'предложения', many: 'предложений', other: 'предложения'};
  return `${n} ${forms[new Intl.PluralRules('ru').select(n)]}`;
}
function card(offer) {
  const article = node('article', '', 'card');
  const heading = node('div', '', 'card-head');
  heading.append(node('span', offer.product, 'product'), node('span', labels[offer.kind], 'kind'));
  article.append(heading, node('h3', offer.benefit), node('strong', offer.tier || 'Для проверки'), node('p', offer.conditions, 'conditions'));
  if (offer.expires) article.append(node('p', `Действует до ${formatDate.format(offer.expires * 1000)}`, 'expiry'));
  const link = node('a', `Условия на ${offer.domain.replace(/^www\./, '')} ↗`, 'action');
  link.href = offer.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
  article.append(link);
  if (/^[0-9a-f]{64}$/.test(offer.id)) {
    const report = node('a', 'Акция не работает', 'refresh');
    report.href = 'https://t.me/ai_trial_radar_bot?start=bad_' + offer.id.slice(0, 32);
    report.target = '_blank'; report.rel = 'noopener noreferrer';
    report.title = 'Подтвердить в личном чате с ботом'; article.append(report);
  }
  return article;
}
function status(text) {
  elem('status').hidden = !text;
  elem('status').textContent = text;
}
function render() {
  const rows = offers.filter(offer => (filter === 'all' || offer.kind === filter) && (!offer.expires || offer.expires * 1000 > Date.now()));
  elem('offers').replaceChildren(...rows.map(card));
  elem('count').textContent = countText(rows.length);
  status(rows.length ? '' : filter === 'all' ? `Подтверждённых предложений пока нет. За последний проход проверено площадок: ${checked}. Когда найдётся подходящий вариант, бот пришлёт его в чат.` : 'В этой категории пока нет предложений. Посмотрите вкладку «Все».');
}
async function load() {
  const refresh = elem('refresh'); refresh.disabled = true;
  elem('offers').setAttribute('aria-busy', 'true');
  try {
    const res = await fetch('./catalog.json', {cache: 'no-store'});
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (data.version !== 1 || !Array.isArray(data.offers)) throw new Error();
    offers = data.offers.filter(safe);
    checked = Number(data.checked_sites) || 0;
    render();
    elem('updated').textContent = data.updated_at ? `Каталог обновлён ${formatTime.format(data.updated_at * 1000)}` : '';
  } catch {
    elem('count').textContent = offers.length ? countText(offers.length) : '';
    status('Не удалось обновить каталог. Нажмите «Обновить», чтобы попробовать ещё раз.');
  } finally {
    elem('offers').setAttribute('aria-busy', 'false'); refresh.disabled = false;
  }
}
for (const tab of document.querySelectorAll('[data-filter]')) {
  tab.addEventListener('click', () => {
    filter = tab.dataset.filter;
    for (const button of document.querySelectorAll('[data-filter]')) {
      button.classList.toggle('is-active', button === tab);
      button.setAttribute('aria-pressed', String(button === tab));
    }
    render();
  });
}
elem('refresh').addEventListener('click', load);
load();