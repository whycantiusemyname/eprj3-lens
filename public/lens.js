'use strict';
const $ = (selector, root = document) => root.querySelector(selector);
const all = selector => Array.from(document.querySelectorAll(selector));
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
const frame = $('.board-frame');
const marks = all('.reticle');
const label = $('.pointer-label');
const note = $('.issue');
let activeMark = 0;
function positionLabel() {
  const rect = frame.getBoundingClientRect();
  const hit = marks[activeMark].getBoundingClientRect();
  const cx = hit.left + hit.width / 2 - rect.left;
  const cy = hit.top + hit.height / 2 - rect.top;
  label.dataset.ref = marks[activeMark].dataset.ref;
  const width = label.offsetWidth;
  const reach = Math.min(82, Math.max(26, rect.width * .106, hit.width * .55));
  const left = (label.dataset.ref === 'U1' && cx > reach + width + 6) ||
               cx + reach + width + 8 > Math.min(rect.width, innerWidth - rect.left);
  label.style.setProperty('--reach', Math.round(reach - 5) + 'px');
  label.style.left = Math.round(left ? cx - reach - width : cx + reach) + 'px';
  label.style.top = Math.round(cy) + 'px';
  label.classList.toggle('left', left);
  label.style.visibility = 'visible';
}
function changeMark(n) {
  const id = (n + marks.length) % marks.length;
  if (id === activeMark) return;
  activeMark = id;
  marks.forEach((m, i) => m.setAttribute('aria-pressed', String(i === id)));
  const data = marks[id].dataset;
  $('.count b').textContent = String(id + 1).padStart(2,'0');
  $('b', label).textContent = $('b', note).textContent = data.ref;
  $('span', label).textContent = data.label;
  $('span', note).textContent = data.note;
  positionLabel();
  if (!reduceMotion.matches) {
    note.animate([{opacity:.3,translate:'0 5px'},{opacity:1,translate:'0 0'}],{duration:320,easing:'cubic-bezier(.2,1,.36,1)'});
    label.animate([{opacity:0},{opacity:1}],{duration:240});
  }
}
marks.forEach((button, n) => {
  button.addEventListener('click', () => changeMark(n));
  button.addEventListener('focus', () => changeMark(n));
  button.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') changeMark(n); });
  button.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      changeMark(n + (e.key === 'ArrowRight' ? 1 : -1));
      marks[activeMark].focus({preventScroll:true});
    }
  });
});
$('#prev').onclick = () => changeMark(activeMark - 1);
$('#next-issue').onclick = () => changeMark(activeMark + 1);
new ResizeObserver(positionLabel).observe(frame);
frame.addEventListener('animationend', positionLabel);
document.fonts.ready.then(positionLabel);
positionLabel();

const choices = all('.example');
const scenes = all('.scene');
choices.forEach((choice, index) => {
  $('h3 button', choice).onclick = () => {
    choices.forEach((el,i) => {
      el.classList.toggle('active', i === index);
      $('h3 button', el).setAttribute('aria-expanded', String(i === index));
      $('.explain', el).hidden = scenes[i].hidden = i !== index;
    });
    if (innerWidth <= 720 && $('.show-window').getBoundingClientRect().top < 0) {
      $('.show-window').scrollIntoView({block:'start'});
    }
  };
});

let clearCopy;
const samples = all('.instructions');
const tabs = all('.tabs button');
const copy = $('#copy');
tabs.forEach((tab, n) => {
  tab.onclick = () => {
    samples.forEach((item, i) => {
      item.hidden = i !== n;
      tabs[i].setAttribute('aria-pressed', String(n === i));
    });
    $('span', copy).textContent = '复制';
  };
});
copy.onclick = async () => {
  const code = $('.instructions:not([hidden]) pre');
  try {
    await navigator.clipboard.writeText(code.textContent);
    $('span',copy).textContent = '已复制';
  } catch {
    const selection = getSelection();
    const range = document.createRange();
    range.selectNodeContents(code);
    selection.removeAllRanges();
    selection.addRange(range);
    $('span',copy).textContent = '已选中';
  }
  clearTimeout(clearCopy);
  clearCopy = setTimeout(() => $('span',copy).textContent = '复制', 2100);
};

const modal = $('#screening');
const video = $('video');
const quality = $('#quality');
const play = $('.start-video');
const error = $('.play-error');
const chapters = all('.chapters button');
const compact = matchMedia('(max-width: 720px)').matches || navigator.connection?.saveData;
quality.value = compact ? 'small' : 'hd';
let currentSource, pendingSeek, openingHash, previousLocation;
const hashTime = () => {
  const m = location.hash.match(/^#video(?:=(\d{1,3}))?$/);
  return m ? Math.min(Number(m[1] || 0), 149) : null;
};
function highlightChapter(t) {
  let current = chapters[0];
  for (const el of chapters) {
    el.removeAttribute('aria-current');
    if (+el.dataset.at <= t) current = el;
  }
  current.setAttribute('aria-current','true');
}
function jump(time) {
  if (video.readyState >= 1) {
    video.currentTime = time;
    pendingSeek = undefined;
  } else {
    pendingSeek = time;
  }
  setTime(time);
}
video.addEventListener('loadedmetadata', () => {
  if (pendingSeek !== undefined) {
    if (pendingSeek > 0) jump(pendingSeek);
    else pendingSeek = undefined;
  }
});
video.addEventListener('timeupdate', () => setTime(pendingSeek ?? video.currentTime));
video.addEventListener('play', () => play.hidden = true);
video.addEventListener('ended', () => play.hidden = false);
video.addEventListener('error', () => {
  if (!currentSource || !modal.open) return;
  if (currentSource === 'hd') {
    quality.value = 'small';
    loadVideo(pendingSeek ?? video.currentTime, true);
    return;
  }
  play.hidden = true;
  error.hidden = false;
});
function playVideo() {
  play.hidden = true;
  video.play().catch(err => {
    if (!video.error && err.name !== 'AbortError' && modal.open) play.hidden = false;
  });
}
function loadVideo(time, shouldPlay) {
  error.hidden = true;
  play.hidden = true;
  if (currentSource !== quality.value || video.error) {
    currentSource = quality.value;
    video.preload = !shouldPlay && time === 0 ? 'none' : 'metadata';
    video.src = 'media/iris-' + currentSource + '.mp4';
    if (shouldPlay || time > 0) video.load();
  }
  jump(time);
  if (shouldPlay) playVideo();
  else play.hidden = time > 0;
}
const area = $('.play-area');
const toggle = $('#toggle');
const seek = $('#seek');
const sound = $('#sound');
const expand = $('#expand');
const elapsed = $('#elapsed');

function setControl(button, labelText, glyph) {
  button.setAttribute('aria-label', labelText);
  $('use', button).setAttribute('href','#' + glyph);
}
function clock(t) {
  const seconds = Math.min(150, Math.max(0, Math.floor(t)));
  return [Math.floor(seconds / 60), seconds % 60].map(x => String(x).padStart(2, '0')).join(':');
}
function setTime(t) {
  seek.value = t;
  elapsed.textContent = clock(t);
  seek.setAttribute('aria-valuetext', clock(t) + ' / 02:30');
  seek.style.setProperty('--progress', (Math.min(t, 150) / 1.5) + '%');
  highlightChapter(t);
}
function togglePlayback() {
  if (!video.paused) video.pause();
  else if (video.ended) loadVideo(0, true);
  else playVideo();
}
toggle.onclick = video.onclick = togglePlayback;
video.addEventListener('playing', () => setControl(toggle, '暂停', 'pause'));
video.addEventListener('pause', () => setControl(toggle, '播放', 'play'));
video.addEventListener('volumechange', () => {
  if (video.muted) setControl(sound, '取消静音', 'muted');
  else setControl(sound, '静音', 'speaker');
});
sound.onclick = () => { video.muted = !video.muted; };
seek.oninput = () => {
  if (!video.readyState) {
    video.preload = 'auto';
    video.load();
  }
  jump(Number(seek.value));
};
function stepTime(amount) {
  seek.value = Math.max(0, Math.min(150, Number(seek.value) + amount));
  seek.oninput();
}
seek.onkeydown = e => {
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault();
    stepTime(e.key === 'ArrowRight' ? 5 : -5);
  }
};
expand.hidden = !document.fullscreenEnabled && !video.webkitEnterFullscreen;
expand.onclick = async () => {
  if (document.fullscreenElement) return document.exitFullscreen();
  try {
    if (document.fullscreenEnabled) await area.requestFullscreen();
    else video.webkitEnterFullscreen();
  } catch {
    if (video.webkitEnterFullscreen && video.readyState) video.webkitEnterFullscreen();
  }
};
document.addEventListener('fullscreenchange', () => {
  if (document.fullscreenElement) setControl(expand, '退出全屏', 'shrink');
  else setControl(expand, '全屏', 'fullscreen');
});
area.addEventListener('dblclick', e => { if (e.target === video && !expand.hidden) expand.click(); });
modal.addEventListener('keydown', e => {
  if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.target.closest('select')) return;
  if (e.key === ' ' && !e.target.closest('button,a')) {
    e.preventDefault();
    togglePlayback();
  } else if (e.key === 'm') sound.click();
  else if (e.key === 'f' && !expand.hidden) expand.click();
  else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault();
    stepTime(e.key === 'ArrowRight' ? 5 : -5);
  }
});

function showVideo(time, userAction) {
  if (!modal.open) modal.showModal();
  loadVideo(time, userAction);
}
function openFromPage(time) {
  previousLocation = location.href;
  openingHash = time ? '#video=' + time : '#video';
  history.pushState({player:true}, '', openingHash);
  showVideo(time, true);
}
function dismiss() {
  video.pause();
  if (modal.open) modal.close();
  currentSource = pendingSeek = undefined;
  video.removeAttribute('src');
  video.load();
  setControl(toggle, '播放', 'play');
  if (hashTime() !== null) {
    if (openingHash && history.state?.player) history.back();
    else history.replaceState(null,'',previousLocation || location.pathname + location.search);
  }
  openingHash = undefined;
}
all('[data-watch]').forEach(link => {
  link.onclick = e => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    openFromPage(+link.dataset.watch);
  };
});
chapters.forEach(b => b.onclick = () => {
  const t = +b.dataset.at;
  history.replaceState(history.state,'', t ? '#video=' + t : '#video');
  loadVideo(t, true);
});
quality.onchange = () => loadVideo(pendingSeek ?? video.currentTime, !video.paused && !video.ended);
play.onclick = playVideo;
$('#retry').onclick = () => loadVideo(pendingSeek ?? video.currentTime, true);
$('#dismiss').onclick = dismiss;
modal.addEventListener('cancel', e => { e.preventDefault(); dismiss(); });
modal.addEventListener('click', e => { if (e.target === modal) dismiss(); });
window.addEventListener('hashchange', () => {
  const t = hashTime();
  if (t !== null) showVideo(t, false);
  else if (modal.open) dismiss();
});
if (hashTime() !== null) showVideo(hashTime(), false);
