import '@fontsource-variable/archivo/standard.css';
import '@fontsource-variable/martian-mono';
import gsap from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { SplitText } from 'gsap/SplitText';
import { startScene, target, now, pulse, project, WORKERS } from './scene.js';
import { ingest, empty } from './incident.js';
import { mountMap } from './map.js';

gsap.registerPlugin(ScrollTrigger, SplitText);

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
const finePointer = matchMedia('(hover: hover) and (pointer: fine)').matches;
const wide = () => innerWidth > 900;

const ICONS = import.meta.glob(
  '/node_modules/@phosphor-icons/core/assets/light/{lightning,magnifying-glass,arrow-counter-clockwise,github-logo,slack-logo,terminal-window,chat-circle,copy,check}-light.svg',
  { query: '?raw', import: 'default', eager: true },
);
function icon(el, name) {
  el.innerHTML = ICONS[`/node_modules/@phosphor-icons/core/assets/light/${name}-light.svg`];
  el.firstElementChild.setAttribute('aria-hidden', 'true');
}
$$('[data-icon]').forEach((el) => icon(el, el.dataset.icon));

/* Background flight */
const tags = $$('#tags span');
let stage = -1;
function placeTags() {
  const show = stage === 1 ? /[0-3]/ : stage === 0 ? /c/ : stage > 1 ? /m/ : null;
  for (const el of tags) {
    const w = el.dataset.w, on = !!show?.test(w) && Math.abs(now.form - target.form) < 0.25;
    el.classList.toggle('on', on);
    if (!on) continue;
    const [x, y, z] = project(w === 'c' || w === 'm' ? [0, 0, 0] : WORKERS[w]);
    const lift = (w === 'm' ? 1.45 : w === 'c' ? 0.75 : 0.85) * 1.7 / (now.zoom - z) * innerHeight * 0.5;
    const below = wide() && w >= 0 && y > (0.5 - now.sy * 0.5) * innerHeight;
    el.style.transform = `translate(${x}px, ${below ? y + lift : y - lift}px) translate(-50%, ${below ? 0 : -100}%)`;
  }
}
let live = false;
try {
  live = startScene($('#space'), { reduced, onFrame: placeTags });
} catch (err) {
  console.error('Space background disabled:', err);
}
if (!live) document.documentElement.classList.add('no-gl');

const pose = (p) => Object.assign(target, p);
const side = (x, y) => (wide() ? { sx: x, sy: y } : { sx: 0, sy: 0.42 });
const POSES = {
  statement: () => ({ form: 0, sx: 0, sy: 0, tilt: 0.55, zoom: wide() ? 7.2 : 10, dust: 0.62 }),
  incidents: () => ({ form: 1, sx: 0, sy: wide() ? 0.1 : 0.45, tilt: 0.75, zoom: 8.5, dust: wide() ? 0.8 : 0.45 }),
  system: () => ({ form: 3, sx: 0, sy: 0, tilt: 1.15, zoom: 5.6, dust: 0.11 }),
  safety: () => ({ form: 4, ...side(0.42, 0.02), tilt: 0.3, zoom: wide() ? 8.4 : 12, dust: 0.9 }),
  controls: () => ({ form: 0, sx: 0, sy: -0.35, tilt: 0.2, zoom: 9, dust: 0.4 }),
  roadmap: () => ({ form: 0, sx: 0.2, sy: 0.15, tilt: 1.0, zoom: 11, dust: 0.45 }),
};
const STAGES = [
  () => ({ form: 1, tilt: 0.5, zoom: wide() ? 8.5 : 13 }),
  () => ({ form: 2, tilt: wide() ? 0.95 : 0.8, zoom: wide() ? 8.8 : 17 }),
  () => ({ form: 3, tilt: 0.35, zoom: wide() ? 7.6 : 12 }),
  () => ({ form: 3, tilt: 1.05, zoom: wide() ? 7 : 11 }),
  () => ({ form: 3, tilt: 0.12, zoom: wide() ? 6.4 : 10.5 }),
];

ScrollTrigger.create({
  trigger: '.hero', start: 'top top', end: 'bottom bottom',
  onUpdate: (s) => pose({ dive: s.progress > 0.995 ? 1 : s.progress }),
  onLeave: () => pose({ dive: 1 }),
});
for (const [name, get] of Object.entries(POSES)) {
  ScrollTrigger.create({ trigger: `.${name}`, start: 'top 60%', end: 'bottom 60%', onToggle: (s) => s.isActive && pose(get()) });
}

const items = $$('#stages li');
function setStage(i) {
  if (i === stage) return;
  stage = i;
  items.forEach((li, n) => {
    li.classList.toggle('on', n === i);
    li.classList.toggle('done', n < i);
    $('button', li).setAttribute('aria-expanded', n === i);
  });
  if (i >= 0) pose({ ...STAGES[i](), ...side(0.4, 0.02), dust: 1 });
}
setStage(0);
stage = -1;
const swarm = ScrollTrigger.create({
  trigger: '.swarm', start: 'top 60%', end: 'bottom 60%',
  onUpdate: (s) => {
    if (!s.isActive) return;
    const inner = (s.scroll() - s.start - innerHeight * 0.6) / (s.end - s.start - innerHeight);
    setStage(gsap.utils.clamp(0, 4, Math.floor(inner * 5)));
  },
  onToggle: (s) => { if (!s.isActive) stage = -1; },
});
items.forEach((li, i) => $('button', li).addEventListener('click', () => {
  const span = swarm.end - swarm.start - innerHeight;
  scrollTo({ top: swarm.start + innerHeight * 0.6 + span * ((i + 0.5) / 5), behavior: reduced ? 'auto' : 'smooth' });
}));

ScrollTrigger.create({
  trigger: '.finale', start: 'top bottom', end: 'bottom bottom',
  onUpdate: (s) => pose({ planet: gsap.utils.clamp(0, 1, s.progress * 1.8), rise: gsap.utils.clamp(0, 1, (s.progress - 0.35) / 0.6) }),
  onLeaveBack: () => pose({ planet: 0, rise: 0 }),
});

if (finePointer && !reduced) {
  addEventListener('pointermove', (e) => pose({ mx: (e.clientX / innerWidth) * 2 - 1, my: (e.clientY / innerHeight) * 2 - 1 }), { passive: true });
}

/* Type and entrances */
document.fonts.ready.then(() => {
  ScrollTrigger.refresh();
  if (reduced) return;
  gsap.fromTo('h1 .line', { fontStretch: '62%', opacity: 0, filter: 'blur(14px)' },
    { fontStretch: '118%', opacity: 1, filter: 'blur(0px)', duration: 1.9, stagger: 0.16, ease: 'expo.out', delay: 0.35, clearProps: 'filter' });
  gsap.from('.hero-copy > p, .hero-copy .cta', { opacity: 0, y: 24, duration: 1.1, stagger: 0.12, ease: 'expo.out', delay: 1.1 });
  gsap.from('.nav', { opacity: 0, y: -20, duration: 1, ease: 'expo.out', delay: 1.3, clearProps: 'all' });
  gsap.fromTo('.hero-copy', { yPercent: 0, opacity: 1 }, {
    yPercent: -30, opacity: 0, ease: 'none', immediateRender: false,
    scrollTrigger: { trigger: '.hero', start: 'top top', end: '26% top', scrub: 0.5 },
  });

  const words = SplitText.create('.statement p', { type: 'words' }).words;
  gsap.fromTo(words, { opacity: 0.13 }, {
    opacity: 1, stagger: 0.1, ease: 'none',
    scrollTrigger: { trigger: '.statement p', start: 'top 82%', end: 'bottom 45%', scrub: 0.6 },
  });
  $$('h2').forEach((h) => SplitText.create(h, {
    type: 'lines', mask: 'lines', autoSplit: true,
    onSplit: (s) => gsap.from(s.lines, {
      yPercent: 105, duration: 1.2, stagger: 0.09, ease: 'expo.out',
      scrollTrigger: { trigger: h, start: 'top 88%', once: true },
    }),
  }));
  gsap.from('.instrument', { rotateX: 24, y: 90, opacity: 0, transformPerspective: 1100, transformOrigin: '50% 100%', duration: 1.3, ease: 'expo.out', scrollTrigger: { trigger: '.instrument', start: 'top 88%', once: true } });
  gsap.from('#map .node', { opacity: 0, y: 14, duration: 0.7, stagger: 0.05, ease: 'expo.out', clearProps: 'all', scrollTrigger: { trigger: '#map', start: 'top 78%', once: true } });
  ScrollTrigger.batch('.bento > article', {
    start: 'top 90%', once: true,
    onEnter: (els) => gsap.fromTo(els, { clipPath: 'inset(18% 6% 0% 6% round 14px)', opacity: 0, y: 50 }, { clipPath: 'inset(0% 0% 0% 0% round 14px)', opacity: 1, y: 0, duration: 1.1, stagger: 0.08, ease: 'expo.out', clearProps: 'all' }),
  });
  gsap.from('.panels', { clipPath: 'inset(0% 50% 0% 50%)', duration: 1.3, ease: 'expo.inOut', clearProps: 'clipPath', scrollTrigger: { trigger: '.panels', start: 'top 82%', once: true } });
  gsap.fromTo('.trail', { strokeDashoffset: 1 }, { strokeDashoffset: 0, ease: 'none', scrollTrigger: { trigger: '.flight', start: 'top 75%', end: 'bottom 70%', scrub: 0.6 } });
  $$('.flight li').forEach((li, i) => ScrollTrigger.create({
    trigger: '.flight', start: () => (wide() ? `${8 + i * 11}% 72%` : `${i * 12}% 75%`),
    onToggle: (s) => li.classList.toggle('lit', s.isActive || s.progress === 1), end: 'max',
  }));
});
if (reduced) $$('.flight li').forEach((li) => li.classList.add('lit'));

/* Incident demo */
let state = empty(), timer;
const slots = $$('.slots i'), facts = $('#facts'), status = $('#status'), follow = $('#follow'), followText = $('#follow-text');
const fact = (k, v) => { $(`[data-f="${k}"]`, facts).textContent = v; };
function renderIncident() {
  const { incident, recent } = state, count = incident?.count ?? recent.length;
  slots.forEach((s, i) => s.classList.toggle('hit', i < count || !!incident));
  $('#instrument').classList.toggle('open', !!incident);
  status.textContent = incident
    ? `Incident open. ${incident.count === 1 ? 'One event' : `${incident.count} events`}, one alert.`
    : count ? `${count} of 5 errors with the same fingerprint.` : 'No open incident. Waiting for the first error.';
  fact('status', incident ? 'open' : 'quiet');
  fact('severity', incident?.severity ?? (count ? 'error' : 'none'));
  fact('count', count);
  fact('last', count ? new Date((incident ?? recent.at(-1)).lastSeen ?? recent.at(-1).ts).toLocaleTimeString() : 'not yet');
  follow.classList.toggle('show', !!incident);
  follow.inert = !incident;
}
function comet(to) {
  if (reduced) return Promise.resolve();
  const r = to.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const a = -Math.PI * (0.15 + Math.random() * 0.7), d = 700;
  const el = Object.assign(document.createElement('i'), { className: 'comet' });
  document.body.append(el);
  const at = (k, s) => `translate(${x + Math.cos(a) * d * k}px, ${y + Math.sin(a) * d * k}px) rotate(${a}rad) scaleX(${s})`;
  const run = el.animate([{ transform: at(1, 0.3), opacity: 0 }, { opacity: 1, offset: 0.25 }, { transform: at(0, 1), opacity: 1 }], { duration: 420, easing: 'cubic-bezier(.5,0,.9,.6)' });
  return run.finished.finally(() => el.remove());
}
async function throwError(severity) {
  const landed = state.incident ? 4 : Math.min(state.recent.length, 4);
  const wasOpen = !!state.incident;
  state = ingest(state, { ts: Date.now(), severity, fingerprint: 'checkout' });
  await comet(slots[landed]);
  pulse();
  renderIncident();
  if (!wasOpen && state.incident && !reduced) {
    gsap.fromTo('#instrument', { scale: 1.025 }, { scale: 1, duration: 0.9, ease: 'elastic.out(1,.45)', clearProps: 'scale' });
  }
}
$('#throw').addEventListener('click', () => throwError('error'));
$('#fatal').addEventListener('click', () => throwError('fatal'));
$('#investigate').addEventListener('click', (e) => {
  e.currentTarget.disabled = true;
  followText.textContent = 'A read-only task returns the cause, the evidence and a proposed fix. The fix becomes a pull request after you approve it.';
});
$('#reset').addEventListener('click', () => {
  state = empty();
  $('#investigate').disabled = false;
  followText.textContent = 'Slack gets one alert with an Investigate button.';
  renderIncident();
  $('#throw').focus({ preventScroll: true });
});

/* System map, panels, small interactions */
mountMap($('#map'), $('#map-text'));

const panels = $$('#panels article');
function openPanel(p) {
  panels.forEach((q) => { q.classList.toggle('open', q === p); $('button', q).setAttribute('aria-expanded', q === p); });
}
openPanel(panels[0]);
panels.forEach((p) => {
  $('button', p).addEventListener('click', () => openPanel(p));
  if (finePointer) p.addEventListener('pointerenter', () => wide() && openPanel(p));
});

const hold = $('#hold');
function holdStart(e) {
  if (hold.classList.contains('ok') || (e.type === 'keydown' && (e.repeat || !/^( |Enter)$/.test(e.key)))) return;
  hold.classList.add('press');
  timer = setTimeout(() => {
    hold.classList.add('ok');
    $$('span', hold).forEach((s) => { s.textContent = 'Approved by you'; });
    setTimeout(() => { hold.classList.remove('ok', 'press'); $$('span', hold).forEach((s) => { s.textContent = 'Hold to approve'; }); }, 2600);
  }, 1100);
}
const holdEnd = () => { if (!hold.classList.contains('ok')) { clearTimeout(timer); hold.classList.remove('press'); } };
hold.addEventListener('pointerdown', holdStart);
hold.addEventListener('keydown', holdStart);
['pointerup', 'pointerleave', 'pointercancel', 'keyup', 'blur'].forEach((t) => hold.addEventListener(t, holdEnd));
hold.addEventListener('contextmenu', (e) => e.preventDefault());

$('#copy').addEventListener('click', async (e) => {
  const btn = e.currentTarget, say = $('.sr', btn);
  try {
    await navigator.clipboard.writeText($('code', btn).textContent);
    icon($('b', btn), 'check');
    say.textContent = 'Copied';
  } catch {
    getSelection().selectAllChildren($('code', btn));
    say.textContent = 'Copy failed. The command is selected.';
  }
  setTimeout(() => { icon($('b', btn), 'copy'); say.textContent = ''; }, 2200);
});

const burger = $('.burger'), nav = $('.nav');
const menu = (open) => { nav.classList.toggle('open', open); burger.setAttribute('aria-expanded', open); document.body.classList.toggle('locked', open); };
burger.addEventListener('click', () => menu(!nav.classList.contains('open')));
$$('#menu a').forEach((a) => a.addEventListener('click', () => menu(false)));
addEventListener('keydown', (e) => { if (e.key === 'Escape' && nav.classList.contains('open')) { menu(false); burger.focus(); } });
$$('#menu a').forEach((a) => ScrollTrigger.create({
  trigger: a.hash, start: 'top 50%', end: 'bottom 50%',
  onToggle: (s) => (s.isActive ? a.setAttribute('aria-current', 'true') : a.removeAttribute('aria-current')),
}));

if (finePointer && !reduced) {
  $$('[data-magnet]').forEach((el) => {
    const x = gsap.quickTo(el, 'x', { duration: 0.5, ease: 'power3' }), y = gsap.quickTo(el, 'y', { duration: 0.5, ease: 'power3' });
    el.addEventListener('pointermove', (e) => { const r = el.getBoundingClientRect(); x((e.clientX - r.left - r.width / 2) * 0.22); y((e.clientY - r.top - r.height / 2) * 0.3); });
    el.addEventListener('pointerleave', () => { x(0); y(0); });
  });
  $$('.shell').forEach((el) => {
    const rx = gsap.quickTo(el, 'rotationX', { duration: 0.7, ease: 'power3' }), ry = gsap.quickTo(el, 'rotationY', { duration: 0.7, ease: 'power3' });
    el.addEventListener('pointerenter', () => gsap.set(el, { transformPerspective: 1000 }));
    el.addEventListener('pointermove', (e) => {
      const r = el.getBoundingClientRect(), px = (e.clientX - r.left) / r.width, py = (e.clientY - r.top) / r.height;
      el.style.setProperty('--x', `${px * 100}%`);
      el.style.setProperty('--y', `${py * 100}%`);
      const k = Math.min(1, 380 / r.width);
      rx((0.5 - py) * 6 * k); ry((px - 0.5) * 6 * k);
    });
    el.addEventListener('pointerleave', () => { rx(0); ry(0); });
  });
}

const secret = $('#secret'), plain = secret.textContent;
if (finePointer) {
  const card = secret.closest('.shell');
  card.addEventListener('pointerenter', () => { secret.textContent = '█'.repeat(plain.length); });
  card.addEventListener('pointerleave', () => { secret.textContent = plain; });
}
