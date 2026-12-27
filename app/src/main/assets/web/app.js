'use strict';
/* 涨停复盘 · 面板前端（原生 JS，无构建、无外部依赖） */
(function () {
  var WINDOWS = ['cal', 'news', 'review', 'markets', 'funds', 'todo'];
  var WIN_KEY = 'zt.window.v1';
  var DATE_KEY = 'zt.date.v1';
  var MK_AUTO_KEY = 'zt.mkauto.v1';
  var NEWS_PAGE = 150;   // 每次追加渲染条数
  var NEWS_CAP = 5000;   // 最多渲染条数：当天资讯只增不减，别把早上的挤掉

  var state = {
    win: 'news',
    cal: { phase: 'idle', data: null, error: null, reqId: 0, month: '', day: '', ev: null },
    date: '',
    dates: [],
    status: null, connMode: 'pending',
    review: { phase: 'idle', data: null, error: null, reqId: 0, timer: null, at: 0 },
    news: { phase: 'idle', data: null, error: null, reqId: 0, shown: NEWS_PAGE,
            date: '', dateDirty: false, related: false, allstock: false, q: '', at: 0 },
    sort: { key: 'stars', dir: 'desc' },
    filter: 'all',
    boardFilter: 'all',
    global: { phase: 'idle', data: null, error: null, reqId: 0, at: '', timer: null },
    markets: { phase: 'idle', data: null, error: null, reqId: 0, at: 0,
               timer: null, auto: true, open: {}, q: '',
               gd: null, gdAt: 0, sug: [], hit: null, hist: {},
               mk: 'auction', moves: {}, mkPhase: {},
               scr: { rule: 'strong', data: null, at: 0, phase: 'idle', reqId: 0, rules: [], err: '',
                      byRule: {}, pending: false, timer: null, inflight: '' } },
    funds: { phase: 'idle', data: null, error: null, reqId: 0, at: 0, timer: null, auto: true,
             q: '', sug: [], hit: null, detail: {},
             watch: [], watchErr: '', watchOpen: false, wQ: '', wSug: [], wPick: null, delAsk: null },
    stock: { phase: 'idle', data: null, error: null, span: 'm6' },
    board: { phase: 'idle', data: null, error: null, code: '', name: '' },
    spans: {}, spanPhase: {},
    kdata: {}, span: {}, bkOpen: {}, fdOpen: {},
    expanded: {},
    gs: { mode: readStore('zt.gs.mode') || 'a', auto: false, timer: null },
    tabsTouched: false,
    lvOpen: '',
    scrOpen: '',
    running: false
  };

  /* ── 小工具 ─────────────────────────── */
  function $(id) { return document.getElementById(id); }

  function esc(v) {
    return String(v === null || v === undefined ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function isNum(v) {
    return v !== null && v !== undefined && v !== '' && !isNaN(Number(v));
  }
  function fmtInt(v) { return isNum(v) ? String(Math.round(Number(v))) : '—'; }
  function fmtNum(v, d) { return isNum(v) ? Number(v).toFixed(d == null ? 2 : d) : '—'; }
  function fmtPct(v, d) {
    if (!isNum(v)) return '—';
    return Number(v).toFixed(d === undefined ? 1 : d) + '%';
  }
  function fmtYi(v) { return isNum(v) ? Number(v).toFixed(2) + '亿' : '—'; }

  function hhmm(v) {
    if (v === null || v === undefined || v === '') return '—';
    var s = String(v);
    return /^\d{1,2}:\d{2}/.test(s) ? s.slice(0, 5) : s;
  }

  function shortTime(v) {
    if (!v) return '—';
    var s = String(v).replace('T', ' ');
    var m = /^\d{4}-(\d{2}-\d{2})[ ](\d{2}:\d{2})/.exec(s);
    return m ? m[1] + ' ' + m[2] : s;
  }

  function clampStars(v) {
    var n = Number(v);
    if (!isNum(v)) return 0;
    n = Math.round(n);
    return n < 0 ? 0 : (n > 5 ? 5 : n);
  }

  function starsHTML(v) {
    var n = clampStars(v);
    if (!n) return '<span class="empty">—</span>';
    var s = '';
    for (var i = 0; i < n; i++) s += '⭐';
    return '<span aria-label="' + n + '星">' + s + '</span>';
  }

  function safeUrl(u) {
    if (!u) return '';
    var s = String(u).trim();
    return /^https?:\/\//i.test(s) ? esc(s) : '';
  }

  function readStore(k) {
    try { return window.localStorage.getItem(k) || ''; } catch (e) { return ''; }
  }
  function writeStore(k, v) {
    try { window.localStorage.setItem(k, v); } catch (e) { /* 隐私模式忽略 */ }
  }

  function localToday() {
    var d = new Date();
    var m = String(d.getMonth() + 1).padStart(2, '0');
    var day = String(d.getDate()).padStart(2, '0');
    return d.getFullYear() + '-' + m + '-' + day;
  }

  /* ── 请求（超时 + 统一错误） ─────────── */
  function apiRaw(path, opt) {
    opt = opt || {};
    var timeout = opt.timeout || 12000;
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, timeout);
    var init = { method: opt.method || 'GET', cache: 'no-store' };
    if (ctrl) init.signal = ctrl.signal;
    if (opt.body !== undefined && opt.body !== null) {
      init.headers = { 'Content-Type': 'application/json' };
      init.body = JSON.stringify(opt.body);
    }
    return fetch(path, init).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        if (text) { try { data = JSON.parse(text); } catch (e) { data = null; } }
        if (!res.ok) {
          var err = new Error((data && (data.error || data.message)) || ('HTTP ' + res.status));
          err.status = res.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    }).catch(function (err) {
      if (err && err.status) throw err;
      if (err && err.name === 'AbortError') {
        var e1 = new Error('请求超时');
        e1.kind = 'timeout';
        throw e1;
      }
      var e2 = new Error('无法连接本地服务');
      e2.kind = 'network';
      throw e2;
    }).then(function (v) {
      clearTimeout(timer);
      return v;
    }, function (e) {
      clearTimeout(timer);
      throw e;
    });
  }

  /* ── 断网兜底：成功响应写 localStorage，断网读回来 ── */
  var CACHE_PREFIX = 'zt:cache:';

  function cacheKey(path) {
    return CACHE_PREFIX + String(path).split('?')[0];
  }

  function cacheWrite(path, data) {
    try {
      localStorage.setItem(cacheKey(path), JSON.stringify({ at: Date.now(), data: data }));
    } catch (e) { /* 存不下就算了，别影响页面 */ }
  }

  function cacheRead(path) {
    try {
      var raw = localStorage.getItem(cacheKey(path));
      if (!raw) return null;
      var box = JSON.parse(raw);
      if (!box || !box.data) return null;
      return box;
    } catch (e) {
      return null;
    }
  }

  function clockOf(ts) {
    var d = new Date(ts);
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function markOffline(at) {
    var el = document.getElementById('offline-badge');
    if (!el) {
      el = document.createElement('div');
      el.id = 'offline-badge';
      el.className = 'offline-badge';
      document.body.appendChild(el);
    }
    el.textContent = '离线 · 数据停在 ' + clockOf(at);
    el.hidden = false;
  }

  function clearOffline() {
    var el = document.getElementById('offline-badge');
    if (el) el.hidden = true;
  }

  function api(path, opt) {
    opt = opt || {};
    return apiRaw(path, opt).then(function (data) {
      if ((opt.method || 'GET') === 'GET' && data && data.ok !== false) cacheWrite(path, data);
      latestOnline = Date.now();
      clearOffline();
      return data;
    }, function (err) {
      if (err && (err.kind === 'network' || err.kind === 'timeout')) {
        var box = cacheRead(path);
        if (box) {
          markOffline(box.at);
          var data = box.data;
          try {
            data = JSON.parse(JSON.stringify(data));
          } catch (e) { /* 保持原样 */ }
          data._offline = true;
          data._cachedAt = box.at;
          return data;
        }
      }
      throw err;
    });
  }

  var latestOnline = 0;

  /* ── 提示条 ─────────────────────────── */
  var toastTimer = null;
  function toast(msg, kind) {
    var t = $('toast');
    if (!t) return;
    t.textContent = msg;
    t.className = 'toast is-show' + (kind === 'err' ? ' is-err' : (kind === 'ok' ? ' is-ok' : ''));
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.className = 'toast'; }, 3800);
  }

  /* ── 连接状态点 ─────────────────────── */
  function setConn(mode, st) {
    state.connMode = mode;
    var box = $('conn'), label = $('conn-label');
    if (!box || !label) return;
    box.classList.remove('is-ok', 'is-off', 'is-pending');
    box.classList.add('is-' + mode);
    label.textContent = mode === 'ok' ? '已连接' : (mode === 'off' ? '未连接' : '连接中');
    var parts = [];
    if (st) {
      if (st.scheduler) parts.push('定时 ' + st.scheduler);
      parts.push(st.token_configured ? ('LLM ' + (st.llm_model || '已配置')) : '规则模式');
      if (st.last_sync) parts.push('资讯同步 ' + shortTime(st.last_sync));
      if (st.last_review) parts.push('上次复盘 ' + st.last_review);
      if (st.stats && isNum(st.stats.news)) parts.push('资讯库 ' + st.stats.news + ' 条');
      if (st.stats && isNum(st.stats.reviews)) parts.push('复盘快照 ' + st.stats.reviews + ' 份');
      if (st.last_error) parts.push('最近错误：' + st.last_error);
      parts.push('点击重新检测');
    }
    box.title = parts.length ? parts.join(' · ') : '点击重新检测连接';
  }

  function refreshStatus() {
    if (!state.status) setConn('pending');
    return api('/api/status', { timeout: 6000 }).then(function (st) {
      if (!st || st.ok === false) throw new Error((st && st.error) || '状态接口异常');
      state.status = st;
      setConn('ok', st);
      return st;
    }).catch(function () {
      state.status = null;
      setConn('off');
      return null;
    });
  }

  function loadDates() {
    return api('/api/dates', { timeout: 8000 }).then(function (d) {
      if (!d || !Array.isArray(d.dates)) return;
      state.dates = d.dates;
      if ($('date-list')) {
        $('date-list').innerHTML = d.dates.map(function (v) {
          return '<option value="' + esc(v) + '"></option>';
        }).join('');
      }
    }).catch(function () { /* 日期列表不是关键路径，静默 */ });
  }

  /* ── 启动自动联网抓取 ───────────────── */
  var AUTO_KEY = 'zt.autosync.v1';
  var AUTO_GAP = 5 * 60 * 1000;   // 同一台设备 5 分钟内不重复自动抓

  function needRebuildReview(st) {
    if (!st || !st.last_review_date || st.last_review_date !== st.today) return true;
    var last = new Date(String(st.last_review || '').replace(' ', 'T'));
    if (!last || isNaN(last.getTime())) return true;
    var now = new Date();
    var nowMin = now.getHours() * 60 + now.getMinutes();
    var lastMin = last.getHours() * 60 + last.getMinutes();
    // 收盘 15:05 的定稿还没出 → 补一次
    if (nowMin >= 15 * 60 + 5 && lastMin < 15 * 60 + 5) return true;
    // 半小时内的快照算新鲜
    if ((now - last) / 60000 <= 30) return false;
    // 只有开盘前后到收盘这段时间才值得重抓
    return nowMin >= 9 * 60 + 15;
  }

  function autoSync(st) {
    if (!st || !st.today) return;
    var wd = new Date().getDay();
    var weekend = wd === 0 || wd === 6;
    var now = Date.now();
    var last = Number(readStore(AUTO_KEY) || 0);
    if (last && now - last < AUTO_GAP) return; // 刚抓过就不重复
    writeStore(AUTO_KEY, String(now));
    if (!weekend && st.today !== state.date) applyDate(st.today, { reload: false });
    // 资讯是 7x24 的，周末照抓；复盘没开市，不自动重算。
    var rebuild = !weekend && needRebuildReview(st);
    toast(rebuild ? '打开即抓：涨停池 + 炸板池 + 快讯，稍等…' : '打开即抓：刷新快讯…');
    api('/api/news/sync', { method: 'POST', body: { date: st.today }, timeout: 20000 })
      .catch(function () { return null; });
    // 复盘不再等资讯同步跑完（那可能要几十秒）：生成时直接从库里取资讯，立刻开始
    if (rebuild) { runReview(); return; }
    if (state.win === 'news') loadNews();
    refreshStatus();
  }

  /* ── 窗口切换 / hash / 记忆 ──────────── */
  function winFromHash() {
    var h = String(window.location.hash || '').replace(/^#\/?/, '').toLowerCase();
    return WINDOWS.indexOf(h) >= 0 ? h : '';
  }

  /* 底部胶囊：把某个标签滚到可见区（只动轨道，不动整页） */
  function scrollTabIntoView(tab, smooth) {
    var track = $('tabs-track');
    if (!track || !tab) return;
    var tr = track.getBoundingClientRect();
    var br = tab.getBoundingClientRect();
    var left = track.scrollLeft + (br.left - tr.left) - (track.clientWidth - br.width) / 2;
    var max = Math.max(0, track.scrollWidth - track.clientWidth);
    left = Math.max(0, Math.min(left, max));
    try { track.scrollTo({ left: left, behavior: smooth ? 'smooth' : 'auto' }); }
    catch (e) { track.scrollLeft = left; }
  }

  /* 液态玻璃丸：把选中态的玻璃底片移到当前 tab（宽度跟随按钮） */
  function syncTabPill() {
    var track = document.querySelector('.tabs-track');
    if (!track) return;
    var pill = track.querySelector('.tab-glow');
    if (!pill) {
      pill = document.createElement('span');
      pill.className = 'tab-glow';
      pill.setAttribute('aria-hidden', 'true');
      track.insertBefore(pill, track.firstChild);
    }
    var tab = track.querySelector('.tab.is-active');
    if (!tab || !tab.offsetWidth) { pill.style.opacity = '0'; return; }
    pill.style.opacity = '1';
    pill.style.width = tab.offsetWidth + 'px';
    pill.style.transform = 'translate3d(' + tab.offsetLeft + 'px,0,0)';
  }

  /* 每个窗口只在自己被切到时才加载自己的数据，后台不再替别的窗口预请求 */
  function ensureWindow(win) {
    if (win === 'cal') { ensureCal(); syncCalTimer(); }
    else if (win === 'news') ensureNews();
    else if (win === 'review') ensureReview();
    else if (win === 'markets') ensureMarkets();
    else if (win === 'funds') ensureFunds();
    else if (win === 'todo') {
      renderTodo();
      if (!state.review.data && state.review.phase !== 'loading') loadReview();
    }
  }

  function ensureNews() {
    // 每次切到资讯都刷新一次（有旧数据先显示旧的，取回再画）
    if (state.news.phase !== 'loading') loadNews();
    syncNewsTimer();
  }

  function ensureReview() {
    // 每次切到复盘都刷新一次；有旧数据时不先重画，取回再画
    if (state.review.phase !== 'loading') {
      if (state.review.data) loadReview(true); else loadReview();
    }
    syncReviewTimer();
  }

  function maybeAutoSync() {
    if (state.win !== 'news' && state.win !== 'review') return;
    if (!state.status) return;
    autoSync(state.status);
  }

  function setWin(win, opt) {
    opt = opt || {};
    if (WINDOWS.indexOf(win) < 0) win = WINDOWS[0];
    var prev = state.win;
    state.win = win;
    writeStore(WIN_KEY, win);

    var tabs = document.querySelectorAll('.tab');
    for (var i = 0; i < tabs.length; i++) {
      var on = tabs[i].getAttribute('data-win') === win;
      tabs[i].classList.toggle('is-active', on);
      tabs[i].setAttribute('aria-selected', on ? 'true' : 'false');
      tabs[i].tabIndex = on ? 0 : -1;
    }
    syncTabPill();
    var wins = document.querySelectorAll('.window');
    for (var j = 0; j < wins.length; j++) {
      var active = wins[j].getAttribute('data-win') === win;
      wins[j].classList.toggle('is-active', active);
      wins[j].setAttribute('aria-hidden', active ? 'false' : 'true');
    }
    if (opt.push) scrollTabIntoView(document.getElementById('tab-' + win), true);
    var box = $('windows');
    if (box) {
      box.setAttribute('data-dir', WINDOWS.indexOf(win) >= WINDOWS.indexOf(prev) ? 'right' : 'left');
    }
    // 只加载当前窗口：切到哪个窗口才拉哪个窗口的数据，其他窗口默认什么都不做
    if (win !== 'markets') stopMarketTimer();
    if (win !== 'funds' && state.funds.watchOpen) {
      state.funds.watchOpen = false; state.funds.delAsk = null;
      renderWatchScreen();
    }
    if (win !== 'funds') stopFundsTimer();
    if (win !== 'cal') stopCalTimer();
    syncCalTimer();
    syncNewsTimer();
    syncReviewTimer();
    // 先让底栏玻璃丸滑动、窗口淡入画出来，再去做这个窗口的取数与重画；
    // 避免一次点击里同步干太多活，把切换动画卡住。
    var _winNow = win;
    requestAnimationFrame(function () {
      setTimeout(function () {
        if (state.win !== _winNow) return;     // 又快切走了：不做了
        ensureWindow(_winNow);
        if (_winNow === 'news' || _winNow === 'review') maybeAutoSync();
      }, 0);
    });
    if (prev !== win) {
      // 切换后把焦点留在 tab 上，方便键盘继续操作
      var tab = document.getElementById('tab-' + win);
      if (tab && opt.focus) tab.focus();
    }
    if (opt.push !== false) {
      try {
        window.history.replaceState(null, '', '#' + win);
      } catch (e) { /* file:// 等场景忽略 */ }
    }
    // 窗口可见后再测表格宽度（隐藏时 clientWidth 算出来是 0）
    if (win === 'review') setTimeout(function () { try { probeTableScroll(); } catch (e) {} }, 60);
  }

  /* ── 全球市场窗口 ───────────────────── */
  function toneOf(v) {
    var n = Number(v);
    if (!isFinite(n) || n === 0) return 'flat';
    return n > 0 ? 'up' : 'down';
  }
  function pctOf(v) {
    var n = Number(v);
    if (!isFinite(n)) return '—';
    return (n > 0 ? '+' : '') + n.toFixed(2) + '%';
  }
  function pxOf(v) {
    var n = Number(v);
    return isFinite(n) ? n.toFixed(2) : '—';
  }

  function renumberTabs() {
    var tabs = document.querySelectorAll('nav.tabs .tab');
    for (var i = 0; i < tabs.length; i++) {
      var idx = tabs[i].querySelector('.tab-idx');
      if (idx) idx.textContent = ('0' + (i + 1)).slice(-2);
    }
  }

  /* 01 全球市场已下线：保留函数名做占位，不再重建 DOM */
  function ensureGlobalShell() {
    return;
  }


  function ensureGlobal() {
    ensureGlobalShell();
    syncGlobalTimer();
    if (state.global.data || state.global.phase === 'loading') return;
    loadGlobal();
  }

  function stopGlobalTimer() {
    if (state.global.timer) {
      clearInterval(state.global.timer);
      state.global.timer = null;
    }
  }

  function syncGlobalTimer() {
    stopGlobalTimer();
    if (state.win !== 'global' || document.hidden) return;
    // A股 9:15 竞价起、美股盘前盘中盘后，都靠这个 20 秒轮询保持动态
    state.global.timer = setInterval(function () {
      if (state.win !== 'global' || document.hidden) return;
      loadGlobal();
    }, 20000);
  }

  function loadGlobal(fresh) {
    ensureGlobalShell();
    var reqId = ++state.global.reqId;
    var had = !!state.global.data;
    if (!had) {
      state.global.phase = 'loading';
      renderGlobal();
    }
    var qs = '?date=' + encodeURIComponent(state.date || '') + (fresh ? '&fresh=1' : '');
    return api('/api/global' + qs, { timeout: 20000 })
      .then(function (d) {
        if (reqId !== state.global.reqId) return;
        if (!d || d.ok === false) throw new Error((d && (d.error || d.message)) || '取不到全球行情');
        state.global.data = d;
        state.global.error = null;
        state.global.phase = 'ok';
        state.global.at = d.at || '';
        renderGlobal();
      })
      .catch(function (err) {
        if (reqId !== state.global.reqId) return;
        state.global.error = err;
        state.global.phase = 'error';
        if (had) updateGlobalValues(state.global.data);   // 有旧数据就只标个失败，不清屏
        else renderGlobal();
      });
  }

  function gIndexGrid(list) {
    var html = '<div class="g-grid">';
    (list || []).forEach(function (x) {
      // 本次新增的亚太指数（fresh）走亚克力液态玻璃
      html += '<div class="g-cell' + (x.fresh ? ' g-glass' : '') + '" data-k="' + esc(x.name) + '">' +
        '<span class="g-name">' + esc(x.name) + '</span>' +
        '<span class="g-px">' + pxOf(x.price) + '</span>' +
        '<span class="g-pct ' + toneOf(x.pct) + '">' + pctOf(x.pct) + '</span></div>';
    });
    return html + '</div>';
  }

  /* 指数格：只改价格/涨跌两处文本，不重建 DOM */
  function updateIndexGrid(root, list) {
    if (!root || !list) return;
    var cells = root.querySelectorAll('.g-cell');
    var map = {};
    for (var i = 0; i < cells.length; i++) map[cells[i].getAttribute('data-k')] = cells[i];
    for (var j = 0; j < list.length; j++) {
      var x = list[j], c = map[x.name];
      if (!c) continue;
      var px = c.querySelector('.g-px'), pc = c.querySelector('.g-pct');
      var t1 = pxOf(x.price), t2 = pctOf(x.pct);
      if (px && px.textContent !== t1) px.textContent = t1;
      if (pc) {
        if (pc.textContent !== t2) pc.textContent = t2;
        var cls = 'g-pct ' + toneOf(x.pct);
        if (pc.className !== cls) pc.className = cls;
      }
    }
  }

  function asiaNote(asia) {
    var out = [];
    (asia || []).forEach(function (x) {
      if (x.pct <= -3) out.push(x.name + '重挫' + pctOf(x.pct));
      else if (x.pct <= -1) out.push(x.name + '走弱' + pctOf(x.pct));
      else if (x.pct >= 1) out.push(x.name + '走强' + pctOf(x.pct));
    });
    if (!out.length) return '日韩港基本平开，A 股按自己的消息面走。';
    var up = asia.filter(function (x) { return x.pct > 0; }).length;
    var down = asia.filter(function (x) { return x.pct < 0; }).length;
    var tail = up > down ? '，外盘偏暖，A 股高开概率大，注意高开兑现。'
      : (down > up ? '，外盘偏冷，开盘情绪容易被压一档，首板要等竞价验证。'
      : '，外盘分化，A 股按自己的主线走。');
    return out.join('；') + tail;
  }

  /* 全球页：外壳只建一次，之后按 data-k 局部改文本（每 20 秒不再整块重建，滚动不抖） */
  var GLOBAL_VER = 'v3';

  function gSig(d) {
    var a = d.a || {}, us = d.us || {};
    var pan = Array.isArray(a.panorama) ? a.panorama : [];
    return [pan.length, (a.index || []).length, (d.asia || []).length,
      (us.sectors || []).length, (us.index || []).length].join('|');
  }

  function bwTileHTML(k, icon, name, text, cls, extra) {
    return '<div class="bw-tile" data-k="' + esc(k) + '">' +
      '<span class="bw-ico">' + esc(icon || '▦') + '</span>' +
      '<span class="bw-name">' + esc(name) + (extra || '') + '</span>' +
      '<span class="bw-pct ' + (cls || 'flat') + '">' + esc(text) + '</span></div>';
  }

  function aBoardText(pct) {
    if (!isNum(pct)) return '—';
    var n = Number(pct);
    return (n > 0 ? '▲ +' : (n < 0 ? '▼ ' : '')) + n.toFixed(2) + '%';
  }

  function updateBwGrid(root, entries) {
    if (!root || !entries) return;
    var tiles = root.querySelectorAll('.bw-tile[data-k]');
    var map = {};
    for (var i = 0; i < tiles.length; i++) map[tiles[i].getAttribute('data-k')] = tiles[i];
    for (var j = 0; j < entries.length; j++) {
      var e = entries[j], t = map[e.k];
      if (!t) continue;
      var el = t.querySelector('.bw-pct');
      if (!el) continue;
      if (el.textContent !== e.text) el.textContent = e.text;
      var cls = 'bw-pct ' + e.cls;
      if (el.className !== cls) el.className = cls;
    }
  }

  function pnGridHTML(list, gridId) {
    return '<div class="pn-grid"' + (gridId ? ' id="' + gridId + '"' : '') + '>' + (list || []).map(function (b) {
      return '<div class="pn-cell" data-k="' + esc(b.name) + '">' +
        '<span class="pn-name">' + esc(b.name) + '</span>' +
        '<span class="pn-pct ' + (isNum(b.pct) ? toneOf(b.pct) : 'flat') + '">' +
        pctOf(b.pct) + '</span></div>';
    }).join('') + '</div>';
  }

  function updatePnGrid(root, list) {
    if (!root || !list) return;
    var cells = root.querySelectorAll('.pn-cell');
    var map = {};
    for (var i = 0; i < cells.length; i++) map[cells[i].getAttribute('data-k')] = cells[i];
    for (var j = 0; j < list.length; j++) {
      var b = list[j], c = map[b.name];
      if (!c) continue;
      var el = c.querySelector('.pn-pct');
      if (!el) continue;
      var txt = pctOf(b.pct);
      if (el.textContent !== txt) el.textContent = txt;
      var cls = 'pn-pct ' + (isNum(b.pct) ? toneOf(b.pct) : 'flat');
      if (el.className !== cls) el.className = cls;
    }
  }

  function globalShellHTML(d) {
    var a = d.a || {}, us = d.us || {};
    var html = '';
    html += '<div class="g-bar"><span class="g-at"></span><span class="g-sub2"></span>' +
      '<button class="g-refresh" type="button" id="g-refresh">刷新</button></div>';
    html += '<div class="g-card"><div class="g-head">A股指数</div><div id="g-aidx">' +
      gIndexGrid(a.index) + '</div></div>';
    var asia = d.asia || [];
    if (asia.length) {
      html += '<div class="g-card"><div class="g-head">亚太联动<span class="g-sub">日韩港 → A股开盘情绪</span></div>' +
        '<div id="g-asia">' + gIndexGrid(asia) + '</div><div class="g-note"></div></div>';
    }
    var pan = Array.isArray(a.panorama) ? a.panorama : [];
    if (pan.length) {
      html += '<div class="g-card"><div class="g-head">产业板块<span class="g-sub">同花顺 · 开盘动态刷新</span></div>' +
        pnGridHTML(pan, 'g-pan') + '</div>';
    } else {
      var boards = Array.isArray(a.boards) ? a.boards : [];
      if (boards.length) {
        html += '<div class="g-card"><div class="g-head">A股板块<span class="g-sub">同花顺行业 · 9:15 竞价起刷新</span></div>' +
          '<div class="bw-grid" id="g-abw">' + boards.map(function (b) {
            return bwTileHTML(b.name, b.icon, b.name, aBoardText(b.pct),
              isNum(b.pct) ? toneOf(b.pct) : 'flat');
          }).join('') + '</div></div>';
      }
    }
    if ((us.index && us.index.length) || (us.sectors && us.sectors.length)) {
      html += '<div class="g-card"><div class="g-head">美股板块<span class="g-sub">盘前 / 盘中 / 盘后 24 小时实时估值</span></div>' +
        '<div class="bw-grid" id="g-usbw">' +
        (us.sectors || []).map(function (x) {
          var tag = isNum(x.ext_pct)
            ? '<em class="bw-tag">' + esc(x.ext_label || '盘后') + ' ' + pctOf(x.ext_pct) + '</em>'
            : '';
          return bwTileHTML('us:' + x.name, x.icon, x.name, pctOf(x.pct), toneOf(x.pct), tag);
        }).join('') +
        (us.index || []).map(function (x) {
          return bwTileHTML('usi:' + x.name, '🇺🇸', x.name, pctOf(x.pct), toneOf(x.pct),
            x.tag ? '<em class="bw-tag">' + esc(x.tag) + '</em>' : '');
        }).join('') + '</div></div>';
    }
    return html;
  }

  function updateGlobalValues(d) {
    var body = $('global-body');
    if (!body) return;
    var a = d.a || {}, us = d.us || {};
    var at = body.querySelector('.g-at');
    if (at) {
      var src = (d.sources && (d.sources.concept || d.sources.a_boards)) ? ' · ' + (d.sources.concept || d.sources.a_boards) : '';
      var t1 = '数据 ' + (d.at || '') + src + (state.global.error ? ' · 刷新失败' : '');
      if (at.textContent !== t1) at.textContent = t1;
    }
    var ses = body.querySelector('.g-sub2');
    if (ses) {
      var s1 = (us.session && us.session.label) || '';
      var s2 = (us.session && us.session.et) || '';
      var t2 = (s1 + ' ' + s2).trim();
      if (ses.textContent !== t2) ses.textContent = t2;
    }
    updateIndexGrid($('g-aidx'), a.index);
    var pan = Array.isArray(a.panorama) ? a.panorama : [];
    if (pan.length) updatePnGrid($('g-pan'), pan);
    var asia = d.asia || [];
    if (asia.length) {
      updateIndexGrid($('g-asia'), asia);
      var note = body.querySelector('.g-note');
      if (note) {
        var t3 = asiaNote(asia);
        if (note.textContent !== t3) note.textContent = t3;
      }
    }
    var abw = $('g-abw');
    if (abw) {
      updateBwGrid(abw, (a.boards || []).map(function (b) {
        return { k: b.name, text: aBoardText(b.pct), cls: isNum(b.pct) ? toneOf(b.pct) : 'flat' };
      }));
    }
    var ubw = $('g-usbw');
    if (ubw) {
      var ents = (us.sectors || []).map(function (x) {
        return { k: 'us:' + x.name, text: pctOf(x.pct), cls: toneOf(x.pct) };
      });
      (us.index || []).forEach(function (x) {
        ents.push({ k: 'usi:' + x.name, text: pctOf(x.pct), cls: toneOf(x.pct) });
      });
      updateBwGrid(ubw, ents);
    }
  }

  function renderGlobal() {
    var body = $('global-body');
    if (!body) return;
    var g = state.global;
    if (!g.data) {
      if (g.phase === 'error') {
        body.innerHTML = '<div class="g-card"><div class="g-head">取不到全球行情</div>' +
          '<p class="empty">' + esc((g.error && g.error.message) || '网络不通') + '</p>' +
          '<button class="g-refresh" type="button" id="g-refresh">重试</button></div>';
        var b0 = $('g-refresh');
        if (b0) b0.onclick = function () { state.global.phase = 'idle'; g.data = null; loadGlobal(true); };
        return;
      }
      body.innerHTML = skeletonHTML('正在读取全球行情…');
      return;
    }
    var d = g.data;
    var sig = gSig(d);
    if (body.getAttribute('data-ver') !== GLOBAL_VER || body.getAttribute('data-sig') !== sig ||
      !body.querySelector('.g-bar')) {
      body.innerHTML = globalShellHTML(d);
      body.setAttribute('data-ver', GLOBAL_VER);
      body.setAttribute('data-sig', sig);
      var btn = $('g-refresh');
      if (btn) btn.onclick = function () { loadGlobal(true); };
    }
    updateGlobalValues(d);
  }

  function normalizeReview(raw) {
    if (!raw || typeof raw !== 'object') return null;
    if (raw.review && typeof raw.review === 'object') raw = raw.review;
    if (!raw.date && !raw.sentiment && !raw.stocks) return null;
    return {
      date: raw.date || '',
      generated_at: raw.generated_at || '',
      mode: raw.mode === 'llm' ? 'llm' : 'rule',
      sentiment: raw.sentiment || {},
      news: raw.news || {},
      stocks: Array.isArray(raw.stocks) ? raw.stocks : [],
      report: raw.report && typeof raw.report === 'object' ? raw.report : null,
      risk_rules: Array.isArray(raw.risk_rules) ? raw.risk_rules : [],
      disclaimer: raw.disclaimer || '所有分析仅复盘参考，不构成投资建议，短线风险极高'
    };
  }

  function moodClass(mood) {
    if (mood === '强') return 'is-strong';
    if (mood === '退潮') return 'is-ebb';
    if (mood === '中性') return 'is-neutral';
    return '';
  }

  function pillHTML(conclusion) {
    var c = conclusion === null || conclusion === undefined ? '' : String(conclusion);
    var cls = 'pill-gray';
    if (c === '可观察博弈') cls = 'pill-green';
    else if (c === '谨慎') cls = 'pill-amber';
    else if (c === '直接放弃') cls = 'pill-red';
    return '<span class="pill ' + cls + '">' + esc(c || '—') + '</span>';
  }

  function sectionBlock(title, note, body) {
    return '<section class="section"><div class="section-head">' +
      '<h3 class="section-title">' + esc(title) + '</h3>' +
      (note ? '<span class="section-note">' + esc(note) + '</span>' : '') +
      '</div>' + body + '</section>';
  }

  function cardHTML(label, value, unit, sub, cls) {
    return '<div class="card ' + (cls || '') + '">' +
      '<div class="card-label">' + esc(label) + '</div>' +
      '<div class="card-value">' + esc(value) + (unit ? '<span class="unit">' + esc(unit) + '</span>' : '') + '</div>' +
      '<div class="card-sub">' + esc(sub || '') + '</div></div>';
  }

  /* ── 六段固定复盘：①情绪与量能 ②主线与梯队 ③星级排序 ④首板分析 ⑤四象限 ⑥风控 ── */
  function segListHTML(items, render) {
    return '<div class="seg-list">' + (items || []).map(render).join('') + '</div>';
  }

  function segRow(name, meta, note, stars) {
    return '<div class="seg-row">' +
      '<div class="seg-main"><span class="seg-name">' + esc(name) + '</span>' +
      (stars ? '<span class="mini-stars">' + starsHTML(stars) + '</span>' : '') + '</div>' +
      (meta ? '<div class="seg-meta">' + meta + '</div>' : '') +
      (note ? '<div class="seg-note">' + esc(note) + '</div>' : '') + '</div>';
  }

  function reportSentimentHTML(seg) {
    if (!seg) return '';
    var cards = (seg.metrics || []).map(function (m) {
      return cardHTML(m.k, m.v, '', m.s || '');
    }).join('');
    var lines = (seg.lines || []).map(function (t) {
      return '<li>' + esc(t) + '</li>';
    }).join('');
    var body = '<div class="cards">' + cards + '</div>' +
      (lines ? '<ul class="seg-lines">' + lines + '</ul>' : '');
    return sectionBlock('① 情绪与量能', '先定性，再谈票', body);
  }

  function reportLadderHTML(l) {
    if (!l) return '';
    var part = function (cap, items, empty, render) {
      var rows = (items || []).length ? items.map(render).join('') : '<p class="line-empty">' + empty + '</p>';
      return '<div class="line-box"><div class="line-cap">' + cap + ' <span class="cap-num">' +
        ((items || []).length) + '</span></div>' + rows + '</div>';
    };
    var body = '<div class="lines">' +
      part('总龙', l.total_dragon, '今天没有连板高度', function (x) {
        return segRow(x.name, esc(x.sector || '') + ' · ' + fmtInt(x.streak) + ' 板', x.note);
      }) +
      part('板块龙头', l.leaders, '无明显主线', function (x) {
        return segRow(x.name, esc(x.sector || ''), x.note, x.stars);
      }) +
      part('中军', l.mids, '无中军', function (x) {
        return segRow(x.name, esc(x.sector || ''), x.note, x.stars);
      }) +
      part('补涨', l.catch_up, '无补涨位', function (x) {
        return segRow(x.name, esc(x.sector || ''), x.note, x.stars);
      }) +
      part('跟风杂毛（不推荐）', l.noise, '今日无杂毛', function (x) {
        return segRow(x.name, esc(x.sector || ''), x.note);
      }) +
      '</div>';
    return sectionBlock('② 主线与梯队', '总龙 / 龙头 / 中军 / 补涨 / 杂毛', body);
  }

  function reportRankHTML(r) {
    if (!r) return '';
    var group = function (title, items, cls, empty) {
      var rows = (items || []).length ? items.map(function (x) {
        return '<div class="seg-row"><div class="seg-main"><span class="seg-name">' + esc(x.name) +
          '</span><span class="seg-code">' + esc(x.code || '') + '</span>' +
          '<span class="mini-stars">' + starsHTML(x.stars) + '</span></div>' +
          '<div class="seg-meta">' + esc(x.sector || '') + (x.seal ? ' · 首封 ' + esc(x.seal) : '') + '</div>' +
          '<div class="seg-note">' + esc(x.why || '') + '</div></div>';
      }).join('') : '<p class="line-empty">' + empty + '</p>';
      return '<div class="line-box ' + cls + '"><div class="line-cap">' + title + ' <span class="cap-num">' +
        (items || []).length + '</span></div>' + rows + '</div>';
    };
    var body = '<div class="lines">' +
      group('短期可买', r.buy, 'is-buy', '今天没有够格的首板') +
      group('只做竞价验证', r.watch, 'is-watch', '没有 3 星观察项') +
      group('该放弃', r.drop, 'is-drop', '没有需要放弃的标的') +
      '</div>';
    return sectionBlock('③ 星级排序', '先看可买，再看放弃', body);
  }

  function reportFirstBoardHTML(list) {
    if (!list || !list.length) {
      return sectionBlock('④ 首板分析', '涨停原因挂到消息上',
        '<p class="line-empty">今天没有可分析的首板</p>');
    }
    var rows = list.map(function (x) {
      var tone = x.stage === '还在发酵' ? 'pill-green'
        : (x.stage === '利好已兑现' ? 'pill-amber' : (x.stage === '利空未消化' ? 'pill-red' : 'pill-gray'));
      return '<div class="seg-row">' +
        '<div class="seg-main"><span class="seg-name">' + esc(x.name) + '</span>' +
        '<span class="seg-code">' + esc(x.code || '') + '</span>' +
        '<span class="mini-stars">' + starsHTML(x.stars) + '</span>' +
        '<span class="pill ' + tone + '">' + esc(x.stage) + '</span></div>' +
        '<div class="seg-meta">' + esc(x.sector || '') + ' · ' + esc(x.source) +
        ' · ' + esc(x.verdict) + '</div>' +
        '<div class="seg-note">' + esc(x.driver || '') + '｜' + esc(x.note || '') + '</div></div>';
    }).join('');
    return sectionBlock('④ 首板分析', '被哪条消息推起来 / 兑现还是发酵', '<div class="seg-list">' + rows + '</div>');
  }

  function reportRiskHTML(risk) {
    if (!risk) return '';
    var body = '<ul class="seg-lines">' +
      '<li><b>数据来源</b>：' + esc(risk.source || '') + '</li>' +
      '<li><b>星级口径</b>：' + esc(risk.stars || '') + '</li>' +
      '<li><b>免责</b>：' + esc(risk.disclaimer || '仅供参考，不构成投资建议') + '</li>' +
      '</ul>';
    return sectionBlock('⑥ 公告与风控', '退潮期五星也要降仓', body);
  }

  function summaryHTML(d) {
    var s = d.sentiment || {};
    var names = Array.isArray(s.max_streak_names) ? s.max_streak_names.join('、') : '';
    var cls = moodClass(s.mood);
    var cards =
      cardHTML('涨停家数', fmtInt(s.limit_up), '家', s.limit_up ? '收盘封板' : '无数据') +
      cardHTML('炸板家数', fmtInt(s.broken), '家', isNum(s.broken) && s.broken > 0 ? '封板后打开' : '无炸板') +
      cardHTML('封板率', isNum(s.seal_rate) ? Number(s.seal_rate).toFixed(1) : '—', '%', '封住 / 涨停池') +
      cardHTML('最高连板', fmtInt(s.max_streak), '板', names || (isNum(s.max_streak) ? '—' : '无数据')) +
      cardHTML('情绪', s.mood || '—', '', s.mood_note || '', 'mood ' + cls);
    return sectionBlock('市场情绪', s.mood_note ? '' : '涨停 / 炸板 / 封板率 / 连板高度', '<div class="cards">' + cards + '</div>');
  }

  function linesHTML(s) {
    var main = Array.isArray(s.main_lines) ? s.main_lines : [];
    var sub = Array.isArray(s.sub_lines) ? s.sub_lines : [];
    var sca = Array.isArray(s.scattered) ? s.scattered : [];

    var mainHTML = main.length ? main.map(function (m) {
      return '<div class="line-row"><div class="line-name">' + esc(m.name || '—') +
        (m.stars ? ' <span class="mini-stars">' + starsHTML(m.stars) + '</span>' : '') + '</div>' +
        '<div class="line-meta"><span class="line-count">' + fmtInt(m.count) + '家</span>' +
        (m.leader ? '<span class="line-leader">龙头 ' + esc(m.leader) + '</span>' : '') +
        '</div></div>';
    }).join('') : '<p class="line-empty">今日无明显主线</p>';

    var subHTML = sub.length ? sub.map(function (m) {
      return '<div class="line-row"><div class="line-name">' + esc(m.name || '—') + '</div>' +
        '<div class="line-meta"><span class="line-count">' + fmtInt(m.count) + '家</span>' +
        (m.leader ? '<span class="line-leader">' + esc(m.leader) + '</span>' : '') +
        '</div></div>';
    }).join('') : '<p class="line-empty">暂无支线</p>';

    var scaHTML = sca.length ? '<div class="chips">' + sca.map(function (n) {
      return '<span class="chip">' + esc(typeof n === 'string' ? n : (n && n.name) || '—') + '</span>';
    }).join('') + '</div>' : '<p class="line-empty">今日无散板</p>';

    var body =
      '<div class="lines">' +
        '<div class="line-box"><div class="line-cap">主线 <span class="cap-num">' + main.length + '</span></div>' + mainHTML + '</div>' +
        '<div class="line-box"><div class="line-cap">支线 <span class="cap-num">' + sub.length + '</span></div>' + subHTML + '</div>' +
        '<div class="line-box"><div class="line-cap">冷门散板 <span class="cap-num">' + sca.length + '</span></div>' + scaHTML + '</div>' +
      '</div>';
    return sectionBlock('主线 / 支线 / 散板', '聚焦度决定接力难度', body);
  }

  var QUADS = [
    { key: 'domestic_good', label: '国内利好', tone: 'good', overseas: false },
    { key: 'domestic_bad', label: '国内利空', tone: 'bad', overseas: false },
    { key: 'overseas_good', label: '国外利好', tone: 'good', overseas: true },
    { key: 'overseas_bad', label: '国外利空', tone: 'bad', overseas: true }
  ];

  function quadItemHTML(it) {
    if (!it || typeof it !== 'object') return '';
    var url = safeUrl(it.url);
    var title = esc(it.title || '（无标题）');
    var meta = '<div class="quad-item-meta"><span class="src">' + esc(it.source || '—') + '</span>' +
      '<span class="dotsep">·</span><span class="time">' + esc(it.time || '—') + '</span>' +
      (it.sector ? '<span class="tag sector-tag">' + esc(it.sector) + '</span>' : '') +
      '</div>';
    return '<li class="quad-item">' +
      '<div class="quad-item-title">' + (url
        ? '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + title + '</a>'
        : title) + '</div>' + meta +
      (it.why ? '<p class="quad-why">' + esc(it.why) + '</p>' : '') +
      '</li>';
  }

  function quadsHTML(news) {
    var n = news || {};
    var body = '<div class="quads">' + QUADS.map(function (q) {
      var arr = Array.isArray(n[q.key]) ? n[q.key] : [];
      return '<div class="quad ' + q.tone + (q.overseas ? ' is-overseas' : '') + '">' +
        '<div class="quad-head"><span class="quad-title">' + q.label + '</span>' +
        '<span class="quad-count">' + arr.length + '</span></div>' +
        (arr.length
          ? '<ul class="quad-list">' + arr.map(quadItemHTML).join('') + '</ul>'
          : '<p class="quad-empty">暂无</p>') +
        '</div>';
    }).join('') + '</div>';
    var total = QUADS.reduce(function (a, q) {
      return a + (Array.isArray(n[q.key]) ? n[q.key].length : 0);
    }, 0);
    var note = (typeof n.window_note === 'string' && n.window_note)
      ? n.window_note
      : (total ? '标题 · 来源 · 时间 · 板块 · why' : '今日四象限均为空');
    return sectionBlock('消息四象限', note, body);
  }

  /* ── 个股表格 ───────────────────────── */
  function timeValue(st) {
    var s = String(st && st.first_seal || '').replace(/:/g, '');
    var n = parseInt(s, 10);
    return isNaN(n) ? 999999 : n;
  }

  function allStocks() {
    return (state.review.data && state.review.data.stocks) || [];
  }

  function visibleStocks() {
    var all = allStocks().slice();
    if (state.filter !== 'all') {
      all = all.filter(function (s) { return String(s.conclusion || '') === state.filter; });
    }
    if (state.boardFilter !== 'all') {
      all = all.filter(function (s) { return String(s.board || '') === state.boardFilter; });
    }
    var key = state.sort.key;
    var dir = state.sort.dir === 'asc' ? 1 : -1;
    all.sort(function (a, b) {
      if (key === 'stars') {
        var d = clampStars(a.stars) - clampStars(b.stars);
        if (d) return d * dir;
        return timeValue(a) - timeValue(b);
      }
      if (key === 'streak') {
        var ds = (Number(a.streak) || 0) - (Number(b.streak) || 0);
        if (ds) return ds * dir;
        return clampStars(b.stars) - clampStars(a.stars);
      }
      var ta = timeValue(a), tb = timeValue(b);
      if (ta === 999999 || tb === 999999) {
        if (ta === tb) return clampStars(b.stars) - clampStars(a.stars);
        return ta === 999999 ? 1 : -1;
      }
      var t = ta - tb;
      if (t) return t * dir;
      return clampStars(b.stars) - clampStars(a.stars);
    });
    return all;
  }

  function sortHead(key, label) {
    var active = state.sort.key === key;
    var aria = active ? (state.sort.dir === 'asc' ? 'ascending' : 'descending') : '';
    return '<th scope="col" class="sortable" data-sort="' + key + '"' +
      (aria ? ' aria-sort="' + aria + '"' : '') + '>' + label +
      '<span class="arrow">' + (active ? (state.sort.dir === 'asc' ? '▲' : '▼') : '⇅') + '</span></th>';
  }

  function filterSelectHTML(all) {
    var counts = {}, order = [];
    all.forEach(function (s) {
      var c = String(s.conclusion || '未知');
      if (!counts[c]) { counts[c] = 0; order.push(c); }
      counts[c]++;
    });
    var primary = ['可观察博弈', '谨慎', '直接放弃'];
    var keys = primary.filter(function (k) { return counts[k]; })
      .concat(order.filter(function (k) { return primary.indexOf(k) < 0; }));
    var opts = '<option value="all"' + (state.filter === 'all' ? ' selected' : '') +
      '>全部（' + all.length + '）</option>' + keys.map(function (k) {
        return '<option value="' + esc(k) + '"' + (state.filter === k ? ' selected' : '') + '>' +
          esc(k) + '（' + counts[k] + '）</option>';
      }).join('');
    return '<label class="mini-select"><span>结论</span>' +
      '<select data-act="filter" aria-label="按结论筛选">' + opts + '</select></label>';
  }

  function dimBar(label, val) {
    var v = isNum(val) ? Math.max(0, Math.min(5, Number(val))) : 0;
    return '<div class="dim"><div class="dim-top"><span>' + esc(label) + '</span><em>' +
      (isNum(val) ? fmtInt(val) : '—') + '</em></div>' +
      '<span class="bar"><b style="width:' + (v * 20) + '%"></b></span></div>';
  }

  function kv(label, valueHTML) {
    return '<div class="sd-kv"><span>' + esc(label) + '</span><b>' + valueHTML + '</b></div>';
  }

  function detailRowHTML(st) {
    var dims = st.dims || {};
    return '<tr class="detail-row"><td colspan="9"><div class="sd">' +
      '<div class="sd-grid">' +
        kv('结论', pillHTML(st.conclusion)) +
        kv('分层', esc(st.tier || '—')) +
        kv('连板', (st.streak ? fmtInt(st.streak) + ' 板' : '—') +
          (st.is_first_board === true ? ' · 首板' : (st.is_first_board === false ? ' · 连板' : ''))) +
        kv('首封', hhmm(st.first_seal)) +
        kv('换手', fmtPct(st.turnover)) +
        kv('封单额', fmtYi(st.seal_amount)) +
        kv('流通市值', fmtYi(st.float_mv)) +
        kv('炸板次数', fmtInt(st.broken_times)) +
      '</div>' +
      '<div class="sd-dims">' +
        dimBar('时间', dims.time) + dimBar('地位', dims.position) + dimBar('消息', dims.news) +
        dimBar('资金', dims.money) + dimBar('基本面', dims.fundamental) +
      '</div>' +
      klineBoxHTML(String(st.code === null || st.code === undefined ? '' : st.code)) +
      (st.driver ? '<p class="sd-driver"><b>驱动</b>' + esc(st.driver) + '</p>' : '') +
      (st.reason ? '<p class="sd-reason"><b>理由</b>' + esc(st.reason) + '</p>' : '') +
      '</div></td></tr>';
  }

  function stockRowHTML(st) {
    var code = String(st.code === null || st.code === undefined ? '' : st.code);
    var open = !!state.expanded[code];
    var n = Number(st.streak) || 0;
    var streak = n > 1
      ? '<span class="lb lb-hot">' + fmtInt(n) + '板</span>'
      : (n === 1 ? '<span class="lb lb-first">首板</span>' : '<span class="lb">—</span>');
    var bnameTag = st.board ? '<span class="tag-bname">' + esc(st.board) + '</span>' : '';
    return '<tr class="stock-row' + (open ? ' is-open' : '') + '" data-act="toggle" data-code="' + esc(code) +
      '" tabindex="0" aria-expanded="' + (open ? 'true' : 'false') + '">' +
      '<td class="c-code">' + esc(code || '—') + '</td>' +
      '<td class="c-name">' + esc(st.name || '—') + bnameTag + '</td>' +
      '<td class="c-lb">' + streak + '</td>' +
      '<td class="c-sector" title="' + esc(st.sector || '') + '">' + esc(st.sector || '—') + '</td>' +
      '<td class="c-stars">' + starsHTML(st.stars) + '</td>' +
      '<td class="c-type"><span class="type-tag">' + esc(st.type || '—') + '</span></td>' +
      '<td class="c-time">' + hhmm(st.first_seal) + '</td>' +
      '<td class="c-driver" title="' + esc(st.driver || '') + '"><div class="driver-clamp">' +
        esc(st.driver || '—') + '</div></td>' +
      '<td class="c-concl">' + pillHTML(st.conclusion) + '</td>' +
      '</tr>' + (open ? detailRowHTML(st) : '');
  }

  function stocksSectionHTML(d, all) {
    if (!all.length) {
      return sectionBlock('个股打分', '', stateBlock({
        small: true, icon: '▤', title: '复盘里没有个股记录',
        desc: '可能是休市、当日无涨停，或采集未覆盖到股票池。'
      }));
    }
    var rows = visibleStocks();
    var body = '<div class="tbl-tools">' +
      '<span class="tbl-count">显示 ' + rows.length + ' / ' + all.length + ' 只 · 点行看打分维度</span>' +
      filterSelectHTML(all) + '</div>';

    if (!rows.length) {
      body += stateBlock({
        small: true, icon: '⌕', title: '没有符合筛选的个股',
        desc: '换一个板块 / 结论筛选，或点「全部」恢复。'
      });
    } else {
      body += '<div class="tbl-wrap"><table class="stocks"><thead><tr>' +
        '<th scope="col">代码</th><th scope="col">名称</th>' +
        sortHead('streak', '连板') +
        '<th scope="col">板块</th>' +
        sortHead('stars', '星级') +
        '<th scope="col">涨停类型</th>' +
        sortHead('first_seal', '首封') +
        '<th scope="col">驱动消息</th><th scope="col" class="num">结论</th>' +
        '</tr></thead><tbody>' + rows.map(stockRowHTML).join('') + '</tbody></table></div>';
    }
    var note = state.sort.key === 'stars'
      ? (state.sort.dir === 'desc' ? '星级 ↓ · 同星按首封 ↑' : '星级 ↑ · 同星按首封 ↑')
      : (state.sort.dir === 'asc' ? '首封 ↑ · 同星按星级 ↓' : '首封 ↓ · 同星按星级 ↓');
    return sectionBlock('个股打分', note, body);
  }

  function renderRisk(d) {
    var rules = (d && d.risk_rules) || [];
    var list = $('risk-list'), dis = $('disclaimer');
    if (list) {
      if (!d) list.innerHTML = '<li>生成复盘后显示随快照下发的固定风控条目</li>';
      else list.innerHTML = rules.length
        ? rules.map(function (r) { return '<li>' + esc(r) + '</li>'; }).join('')
        : '<li>该快照未包含风控条目</li>';
    }
    if (dis) dis.textContent = (d && d.disclaimer) || '所有分析仅复盘参考，不构成投资建议，短线风险极高';
  }

  function updateReviewMeta() {
    var el = $('review-meta');
    if (!el) return;
    var d = state.review.data;
    if (!d) {
      el.textContent = state.review.phase === 'loading'
        ? '读取中…'
        : (state.date ? state.date + ' · 未生成' : '未选择日期');
      return;
    }
    var s = d.sentiment || {};
    el.textContent = (d.date || state.date) +
      ' · 涨停 ' + fmtInt(s.limit_up) + ' / 炸板 ' + fmtInt(s.broken) +
      ' · ' + (d.mode === 'llm' ? 'LLM 增强' : '规则引擎') +
      (d.generated_at ? ' · ' + shortTime(d.generated_at) : '');
  }

  function skeletonHTML(note) {
    return '<div class="state" style="padding:40px 16px">' +
      '<div class="skeleton" style="width:min(560px,100%)">' +
      '<div class="sk-row h"></div><div class="sk-row w2"></div>' +
      '<div class="sk-row w3"></div><div class="sk-row w1"></div></div>' +
      '<p class="sk-note">' + esc(note || '加载中…') + '</p></div>';
  }

  function stateBlock(o) {
    o = o || {};
    var acts = (o.actions || []).map(function (a) {
      return '<button class="btn ' + (a.primary ? 'btn-primary' : 'btn-ghost') + ' btn-sm" type="button" data-act="' +
        esc(a.act) + '">' + esc(a.label) + '</button>';
    }).join('');
    return '<div class="state' + (o.small ? ' small' : '') + '">' +
      (o.icon ? '<div class="state-ico" aria-hidden="true">' + o.icon + '</div>' : '') +
      '<p class="state-title">' + esc(o.title || '') + '</p>' +
      (o.desc ? '<p class="state-desc">' + esc(o.desc) + '</p>' : '') +
      (acts ? '<div class="state-actions">' + acts + '</div>' : '') +
      (o.code ? '<p class="state-code">' + esc(o.code) + '</p>' : '') +
      '</div>';
  }

  function reviewErrorHTML(err) {
    if (err && err.empty) {
      var today = (state.status && state.status.today) || localToday();
      return stateBlock({
        icon: '◎',
        title: state.date === today ? '今日还没生成复盘' : '这一天还没生成复盘',
        desc: err.message || '该交易日还没有复盘快照，点「拉取 / 生成复盘」生成。',
        actions: [{ label: '拉取 / 生成复盘', act: 'run', primary: true }, { label: '刷新分析', act: 'reload-review' }]
      });
    }
    if (err && err.status === 404) {
      return stateBlock({
        icon: '◎', title: '这个日期没有复盘快照',
        desc: '换个已生成的日期，或直接拉取生成这一天的复盘。',
        actions: [{ label: '拉取 / 生成复盘', act: 'run', primary: true }]
      });
    }
    if (err && err.status === 503) {
      return stateBlock({
        icon: '!', title: '复盘生成失败（服务暂不可用）',
        desc: (err.message || '采集或分析失败') + '，稍后再试一次。',
        actions: [{ label: '重试拉取', act: 'run', primary: true }, { label: '刷新分析', act: 'reload-review' }]
      });
    }
    if (err && err.status >= 500) {
      return stateBlock({
        icon: '!', title: '服务端出错了（HTTP ' + err.status + '）',
        desc: err.message || '稍等一会儿再点刷新。',
        actions: [{ label: '刷新分析', act: 'reload-review' }]
      });
    }
    if (err && err.kind === 'timeout') {
      return stateBlock({
        icon: '◷', title: '请求超时',
        desc: '复盘读取超过 15 秒没有返回，服务可能正在生成。',
        actions: [{ label: '刷新分析', act: 'reload-review' }]
      });
    }
    if (err && err.kind === 'network') {
      return stateBlock({
        icon: '⚡', title: '连不上本地服务',
        desc: '确认插件服务已启动（127.0.0.1:8770），再点刷新。',
        actions: [{ label: '重试刷新', act: 'reload-review' }]
      });
    }
    return stateBlock({
      icon: '!', title: '复盘加载失败',
      desc: (err && err.message) || '未知错误',
      actions: [{ label: '重试', act: 'reload-review' }]
    });
  }

  function renderReview() {
    var body = $('review-body');
    if (!body) return;
    var rv = state.review;
    if (!rv.data) {
      if (rv.phase === 'loading') body.innerHTML = skeletonHTML('正在读取复盘…');
      else if (rv.phase === 'error') body.innerHTML = reviewErrorHTML(rv.error);
      else body.innerHTML = stateBlock({
        icon: '◎', title: '还没有加载复盘',
        desc: '选好交易日后会自动读取最近一次复盘快照，没有就点右上角生成。'
      });
      renderRisk(null);
      updateReviewMeta();
      return;
    }
    var d = rv.data;
    // 原版布局：情绪卡片 → 板块筛选 → 主线/支线/散板 → 个股打分表 → 消息四象限
    body.innerHTML = summaryHTML(d) + boardFilterHTML(d.sentiment || {}) +
      linesHTML(d.sentiment || {}) + catalystHTML(d) + ztHTML(d) + stocksSectionHTML(d, allStocks()) + quadsHTML(d.news);
    renderRisk(d);
    updateReviewMeta();
    // 表格横滑自检（?dbg=1 时在左下角显示容器宽度/内容宽度/最大横向滚动距离/当前偏移）
    try { probeTableScroll(); } catch (e) {}
  }

  /* ── 个股表横滑自检（临时调试，URL 带 ?dbg=1 才显示） ── */
  function probeTableScroll() {
    var on = /[?&]dbg=1(&|$)/.test(location.search) ||
             (function(){ try { return localStorage.getItem('zt.dbg') === '1'; } catch (e) { return false; } })();
    var old = document.getElementById('tbl-dbg');
    if (!on) { if (old && old.parentNode) old.parentNode.removeChild(old); return; }
    var wraps = document.querySelectorAll('#review-body .tbl-wrap');
    if (!wraps.length) { if (old) old.textContent = '未找到 .tbl-wrap'; return; }
    var w = wraps[0];
    var tbl = w.querySelector('table.stocks');
    var node = old || document.createElement('div');
    node.id = 'tbl-dbg'; node.className = 'tbl-dbg';
    var lines = [];
    lines.push('容器宽 ' + Math.round(w.clientWidth) + 'px');
    lines.push('内容宽 ' + (tbl ? Math.round(tbl.scrollWidth) : '?') + 'px');
    lines.push('最大横滑 ' + Math.round(w.scrollWidth - w.clientWidth) + 'px');
    lines.push('当前偏移 ' + Math.round(w.scrollLeft) + 'px');
    if (w.scrollWidth - w.clientWidth <= 0) {
      lines.push('⚠ 最大横滑=0：检查右侧字段是否渲染、是否被限宽');
    }
    // 父级是否还有 overflow-x:hidden 把滚动吃掉
    var p = w.parentNode, blocked = [];
    while (p && p !== document.body) {
      var cs = getComputedStyle(p);
      if (cs.overflowX === 'hidden' && p.clientWidth < p.scrollWidth) blocked.push(p.className || p.tagName);
      p = p.parentNode;
    }
    if (blocked.length) lines.push('⚠ 父级裁切: ' + blocked.join(','));
    node.textContent = lines.join('\n');
    if (!old) document.body.appendChild(node);
    // 监听滚动，实时刷新偏移
    if (!w.__dbgBound) {
      w.__dbgBound = true;
      w.addEventListener('scroll', function () {
        var n = document.getElementById('tbl-dbg');
        if (!n) return;
        var rows = n.textContent.split('\n');
        rows[rows.length - 1] = '当前偏移 ' + Math.round(w.scrollLeft) + 'px';
        // 保留「最大横滑」等行，只改偏移那一行
        n.textContent = rows.map(function (t) {
          return t.indexOf('当前偏移 ') === 0 ? '当前偏移 ' + Math.round(w.scrollLeft) + 'px' : t;
        }).join('\n');
      }, { passive: true });
    }
  }

  function ztStockChip(r) {
    if (!r) return '';
    return '<span class="zt-chip" data-act="toggle" data-code="' + esc(r.code || '') + '">' +
      esc(r.name || '') + '<i>' + esc(String(r.code || '').slice(-3)) + '</i></span>';
  }

  function ztHTML(d) {
    var z = (d && d.zt) || {};
    if (!z.summary) return '';
    var sm = z.summary || {};
    var pm = z.promotion || {};
    var q = z.quality || {};
    var ld = z.ladder || {};
    var fb = z.firstboard || {};
    var secs = Array.isArray(z.sectors) ? z.sectors : [];
    var env = z.env || {};
    var br = z.broken_read || {};

    var head = '<div class="zt-sum">' +
      '<span class="zt-kv"><i>涨停</i><b>' + (sm.limit_up || 0) + '</b></span>' +
      '<span class="zt-kv"><i>连板</i><b>' + (sm.lianban || 0) + '</b></span>' +
      '<span class="zt-kv"><i>首板</i><b>' + (sm.shouban || 0) + '</b></span>' +
      '<span class="zt-kv"><i>最高高度</i><b>' + (sm.max_streak || 0) + ' 板</b></span>' +
      '<span class="zt-kv"><i>炸板</i><b>' + (sm.broken || 0) + '</b></span>' +
      '<span class="zt-kv"><i>封板率</i><b>' + (isNum(sm.seal_rate) ? sm.seal_rate.toFixed(1) + '%' : '--') + '</b></span>' +
      '</div>' + ((sm.max_names || []).length ? '<div class="zt-note">最高标：' + sm.max_names.map(esc).join('、') + '</div>' : '');

    var rows = (pm.rows || []).map(function (r) {
      return '<span class="zt-kv"><i>' + esc(r.label) + '</i><b>' + (r.ok || 0) + ' 只</b>' +
        (isNum(r.rate) ? '<em>' + r.rate.toFixed(0) + '%</em>' : '<em class="dim">基数缺</em>') + '</span>';
    }).join('');
    var pro = '<div class="zt-block"><div class="zt-h">晋级概览</div><div class="zt-sum">' + rows + '</div>' +
      (pm.note ? '<div class="zt-note">' + esc(pm.note) + '</div>' : '') + '</div>';

    var types = (q.types || []).map(function (t) {
      return '<span class="zt-kv"><i>' + esc(t.name) + '</i><b>' + (t.count || 0) + '</b></span>';
    }).join('');
    function markList(title, arr) {
      var list = Array.isArray(arr) ? arr : [];
      if (!list.length) return '';
      return '<div class="zt-marks"><span class="zt-mk">' + esc(title) + '</span>' +
        list.map(ztStockChip).join('') + '</div>';
    }
    var quality = '<div class="zt-block"><div class="zt-h">封板质量</div>' +
      '<div class="zt-sum">' + types + '</div>' +
      markList('封板偏弱，兑现压力高', q.weak) +
      markList('脉冲容易造假，权重压低', q.fake) +
      markList('虚脉冲', q.hollow) + '</div>';

    var tierHtml = (ld.tiers || []).map(function (t) {
      return '<div class="zt-tier"><span class="zt-tier-name">' + esc(t.name) + ' ' + (t.count || 0) +
        '</span><div class="zt-tier-stocks">' +
        (t.stocks || []).map(function (x) { return ztStockChip(x); }).join('') + '</div></div>';
    }).join('');
    var ladder = '<div class="zt-block"><div class="zt-h">连板天梯 · 梯队诊断</div>' +
      '<div class="zt-verdict">' + esc(ld.verdict || '—') +
      (ld.alert ? ' <em class="zt-alert">' + esc(ld.alert) + '</em>' : '') + '</div>' +
      tierHtml + '</div>';

    var fbKinds = (fb.kinds || []).map(function (k) {
      return '<div class="zt-tier"><span class="zt-tier-name">' + esc(k.name) + ' ' + (k.count || 0) +
        '</span><div class="zt-tier-stocks">' +
        (k.stocks || []).map(function (x) { return ztStockChip(x); }).join('') + '</div></div>';
    }).join('');
    var first = '<div class="zt-block"><div class="zt-h">首板四类</div>' + fbKinds +
      (fb.note ? '<div class="zt-note">' + esc(fb.note) + '</div>' : '') + '</div>';

    var secHtml = secs.map(function (s) {
      var ch = s.chain || {};
      function row(label, arr, cls) {
        var list = Array.isArray(arr) ? arr : [];
        if (!list.length) return '';
        return '<div class="zt-chain-row ' + (cls || '') + '"><i>' + esc(label) + '</i>' +
          list.map(ztStockChip).join('') + '</div>';
      }
      return '<div class="zt-sec' + (s.split ? ' split' : '') + '">' +
        '<div class="zt-sec-top"><span class="zt-sec-name">' + esc(s.name) + '</span>' +
        '<span class="zt-sec-num">涨停 ' + (s.zt || 0) + ' · 炸板 ' + (s.zb || 0) + ' · 高标 ' + (s.max || 0) + '</span>' +
        (s.split ? '<em class="zt-split">板块分化</em>' : '') + '</div>' +
        row('龙头', ch.leader) + row('直接受益', ch.direct) + row('间接受益', ch.indirect) +
        row('跟风杂毛', ch.noise, 'noise') + '</div>';
    }).join('');
    var sectors = '<div class="zt-block"><div class="zt-h">板块热度 · 传导链</div>' + secHtml + '</div>';

    var envHtml = (env.notes || []).map(function (n) {
      return '<div class="zt-note">· ' + esc(n) + '</div>';
    }).join('');
    var wash = (br.wash || []), dump = (br.dump || []);
    var brokenRead = '<div class="zt-block"><div class="zt-h">炸板解读</div>' +
      '<div class="zt-note">洗盘嫌疑 ' + wash.length + ' 只：' + wash.slice(0, 4).map(function (x) {
        return esc(x.name || '') + ' ' + (isNum(x.pct) ? x.pct.toFixed(1) + '%' : '');
      }).join('、') + '</div>' +
      '<div class="zt-note">抛压出逃 ' + dump.length + ' 只：' + dump.slice(0, 4).map(function (x) {
        return esc(x.name || '') + ' ' + (isNum(x.pct) ? x.pct.toFixed(1) + '%' : '');
      }).join('、') + '</div></div>';

    // 动态观测池：跨轮记忆 首板→连板→断板→兑现
    var wp = (d && d.sentiment && d.sentiment.watch_pool) || {};
    var wpItems = Array.isArray(wp.items) ? wp.items : [];
    var stageTone = { '首板': 'new', '连板': 'warm', '连板(晋级)': 'warm',
                      '断板后回封': 'warm', '断板': 'dead', '兑现': 'dead', '掉队': 'dead' };
    var wpHtml = wpItems.length
      ? '<div class="zt-block"><div class="zt-h">动态观测池 · 跨轮跟踪</div>' +
        '<div class="zt-note">' + esc(wp.summary || ('池内 ' + wpItems.length + ' 只')) +
        (wp.prev_day ? ' · 基准日 ' + esc(wp.prev_day) : '') + '</div>' +
        '<div class="wp-grid">' + wpItems.map(function (x) {
          var tone = stageTone[x.stage] || 'new';
          var seen = String(x.first_seen || '');
          return '<div class="wp-cell ' + tone + '">' +
            '<span class="wp-name">' + esc(x.name || x.code || '') + '</span>' +
            '<span class="wp-stage">' + esc(x.stage || '') + '</span>' +
            '<span class="wp-meta">' + esc(x.sector || '') +
            (x.streak ? ' · ' + x.streak + ' 板' : '') +
            (x.stars ? ' · ' + x.stars + '★' : '') + '</span>' +
            (seen ? '<span class="wp-seen">自 ' + esc(seen.slice(5)) + '</span>' : '') +
            '</div>';
        }).join('') + '</div></div>'
      : '';

    return sectionBlock('涨停分析 · 盘口推演',
      '汇总 / 晋级 / 封板质量 / 天梯 / 四类首板 / 传导链 / 观测池 / 环境校准',
      '<div class="zt-wrap">' + head + pro + quality + ladder + first + sectors + brokenRead + wpHtml +
      '<div class="zt-block"><div class="zt-h">量价 · 大盘环境</div>' + envHtml + '</div>' +
      '<div class="zt-note dim">备注：本分析仅为盘口特征推演，不构成任何投资建议。</div></div>');
  }

  function catalystHTML(d) {
    var s = (d && d.sentiment) || {};
    var alerts = s.alerts || {};
    var cal = s.catalysis || {};
    var life = Array.isArray(s.lifecycle) ? s.lifecycle : [];
    var dial = Array.isArray(s.dialectic) ? s.dialectic : [];
    if (!life.length && !(alerts.red || []).length && !(alerts.orange || []).length) return '';
    function lvlRow(icon, name, arr) {
      var list = Array.isArray(arr) ? arr : [];
      if (!list.length) return '';
      return '<div class="cat-row"><span class="cat-lvl">' + icon + ' ' + name + ' ' + list.length + '</span>' +
        list.slice(0, 3).map(function (x) {
          return '<span class="cat-item" title="' + esc((x.flags || []).join(' / ')) + '">' +
            esc(x.title || '') + (x.grade ? '<i>' + esc(x.grade) + '</i>' : '') + '</span>';
        }).join('') + '</div>';
    }
    var alertHtml = lvlRow('🔴', 'RED ALERT', alerts.red) + lvlRow('🟠', 'ORANGE', alerts.orange) +
      lvlRow('🟡', 'YELLOW', (alerts.yellow || []).slice(0, 3)) +
      (alerts.green || []).length && !(alerts.red || []).length && !(alerts.orange || []).length
        ? '<div class="cat-row"><span class="cat-lvl">🟢 GREEN</span><span class="cat-item">无重大异动，精简报文</span></div>' : '';
    var calHtml = '<div class="cat-note">隔夜 ' + (cal.overnight || 0) + ' 条 · 盘中 ' +
      (cal.intraday || 0) + ' 条 · 隔夜利好 ' + (cal.expected_hit || 0) + ' 条（按预期兑现压动量）' +
      (cal.grades ? ' · 分级 ' + Object.keys(cal.grades).map(function (k) { return k + cal.grades[k]; }).join('/') : '') +
      '</div>' + (cal.notes || []).map(function (n) {
        return '<div class="cat-note dim">· ' + esc(n) + '</div>';
      }).join('');
    var lifeHtml = life.length
      ? '<div class="life-grid">' + life.map(function (x) {
          var cls = x.stage === '高潮期' ? 'hot' : (x.stage === '衰退兑现期' ? 'dead'
            : (x.stage === '发酵期' ? 'warm' : 'new'));
          return '<div class="life-cell ' + cls + '"><span class="life-name">' + esc(x.sector) +
            '</span><span class="life-stage">' + esc(x.stage) + '</span>' +
            '<span class="life-num">' + (x.n || 0) + ' 封 / ' + (x.broken || 0) + ' 炸</span>' +
            '<span class="life-note">' + esc(x.note || '') + '</span></div>';
        }).join('') + '</div>'
      : '';
    var dialHtml = dial.length
      ? '<div class="cat-dial">' + dial.map(function (t) { return '<div class="cat-note dim">· ' + esc(t) + '</div>'; }).join('') + '</div>'
      : '';
    return sectionBlock('催化校准 · 生命周期 · 警报分级',
      'S/A/B/C 分级 · 预期兑现 · 五阶段 · 🔴/🟠/🟡/🟢',
      '<div class="cat-wrap">' + alertHtml + calHtml + lifeHtml + dialHtml + '</div>');
  }

  function setRefreshBusy(which, busy) {
    var id = which === 'review' ? 'btn-refresh-review'
      : (which === 'news' ? 'btn-refresh-news' : 'btn-refresh-markets');
    var btn = $(id);
    if (!btn) return;
    btn.disabled = !!busy;
    var label = which === 'review' ? '↻ 刷新分析' : (which === 'news' ? '↻ 刷新资讯' : '↻ 刷新行情');
    btn.textContent = busy ? '↻ 刷新中…' : label;
  }

  function waitReviewReady(n) {
    if (n > 80) return Promise.reject(new Error('复盘生成超时'));
    return api('/api/review?date=' + encodeURIComponent(state.date || ''), { timeout: 15000 })
      .then(function (d) {
        if (d && d.building) return new Promise(function (r) { setTimeout(r, 1500); }).then(function () { return waitReviewReady(n + 1); });
        if (d && d.ok === false && d.empty) return new Promise(function (r) { setTimeout(r, 1500); }).then(function () { return waitReviewReady(n + 1); });
        if (d && d.ok === false) return d;
        return d;
      }, function () {
        return new Promise(function (r) { setTimeout(r, 1500); }).then(function () { return waitReviewReady(n + 1); });
      });
  }

  function loadReview(quiet, force) {
    if (!state.date) {
      state.review.phase = 'idle';
      state.review.data = null;
      renderReview();
      return Promise.resolve();
    }
    var reqId = ++state.review.reqId;
    if (!quiet || !state.review.data) state.review.phase = 'loading';
    if (state.review.data && state.review.data.date !== state.date) {
      state.review.data = null;
      state.expanded = {};
    }
    setRefreshBusy('review', true);
    // 有数据又只是静默刷新：不先整页重画，等新数据回来再画一次就够
    if (!quiet || !state.review.data) renderReview();
    // 手动「刷新分析」带 build=1：没快照时让后端真去生成，而不是又回到「未生成」
    var qs = '?date=' + encodeURIComponent(state.date) + (force ? '&build=1' : '');
    return api('/api/review' + qs, { timeout: force ? 120000 : 15000 })
      .then(function (data) {
        if (reqId !== state.review.reqId) return;
        if (data && data.ok === false) {
          var err = new Error(data.error || data.message || '没有可用的复盘数据');
          err.status = 404;
          err.empty = true;
          throw err;
        }
        if (data && (data.building || (data.review_build && data.review_build.running))) {
          state.review.phase = 'loading';
          renderReview();
          clearTimeout(state.review.buildTimer);
          state.review.buildTimer = setTimeout(function () { loadReview(true); }, 1500);
          return;
        }
        var rev = normalizeReview(data);
        if (!rev) {
          var e2 = new Error('接口返回了空内容');
          e2.empty = true;
          e2.status = 404;
          throw e2;
        }
        state.review.data = rev;
        state.review.error = null;
        state.review.phase = 'ok';
        state.review.at = Date.now();
        renderRisk(rev);
        if (force) {
          var _n = (rev.stocks || []).length;
          var _t = (rev.generated_at || '').slice(11, 19);
          toast('分析已刷新：' + _n + ' 只涨停' + (_t ? ' · ' + _t : ''), 'ok');
        }
      })
      .catch(function (err) {
        if (reqId !== state.review.reqId) return;
        state.review.error = err;
        state.review.phase = 'error';
        if (!(err && err.empty)) setRefreshBusy('review', false);
      })
      .then(function () {
        if (reqId !== state.review.reqId) return;
        setRefreshBusy('review', false);
        renderReview();
      });
  }

  /* ── 资讯窗口 ───────────────────────── */
  var _newsFilterCache = { items: null, key: '', list: null };
  function filteredNews() {
    var d = state.news.data;
    if (!d || !Array.isArray(d.items)) return [];
    // 滚动事件里每帧都会调它：输入没变就复用上次的筛选+排序结果，别每次重排几千条
    var fkey = (state.news.related ? 'd' : '') + (state.news.allstock ? 'o' : '') + '|' +
      String(state.news.q || '').trim().toLowerCase();
    if (_newsFilterCache.items === d.items && _newsFilterCache.key === fkey && _newsFilterCache.list) {
      return _newsFilterCache.list;
    }
    var arr = d.items.slice();
    // 开关文案是「国内 / 国外」，按后端 market（dom / ovs）筛选
    if (state.news.related) {
      arr = arr.filter(function (it) { return it && it.market === 'dom'; });
    }
    if (state.news.allstock) {
      arr = arr.filter(function (it) { return it && it.market === 'ovs'; });
    }
    var q = String(state.news.q || '').trim().toLowerCase();
    if (q) {
      arr = arr.filter(function (it) {
        if (!it) return false;
        var tags = Array.isArray(it.tags) ? it.tags.join(' ') : '';
        var blob = [it.title, it.summary, it.source, tags].join(' ').toLowerCase();
        return blob.indexOf(q) >= 0;
      });
    }
    // 展示顺序：按时间从新到旧（最新资讯在最上面）
    arr.sort(function (a, b) {
      return String((b && b.ts) || '').localeCompare(String((a && a.ts) || ''));
    });
    _newsFilterCache.items = d.items;
    _newsFilterCache.key = fkey;
    _newsFilterCache.list = arr;
    return arr;
  }

  var EN_SRC = ['华尔街日报', 'MarketWatch', 'CNBC', 'Yahoo财经', 'Investing', 'GoogleNews',
    '金融时报', '路透', '彭博', '美联社', 'Benzinga', 'FinancialJuice', 'Seeking Alpha'];

  function isEnSource(src) {
    var v = String(src || '').trim();
    for (var i = 0; i < EN_SRC.length; i++) if (v.indexOf(EN_SRC[i]) >= 0) return true;
    return false;
  }

  // 外语判定：英/法/德/西/日/韩/俄/阿/泰… 都算，不只英文
  function looksEnglish(text) {
    var v = String(text || '');
    if (!v) return false;
    var cjk = (v.match(/[\u4e00-\u9fa5]/g) || []).length;
    var kana = (v.match(/[\u3040-\u30ff]/g) || []).length;
    if (kana >= 2) return true;                                  // 日文假名
    if ((v.match(/[\u1100-\u11ff\uac00-\ud7af]/g) || []).length >= 3) return true;  // 韩文
    if ((v.match(/[\u0400-\u04ff]/g) || []).length >= 3) return true;                 // 西里尔
    if ((v.match(/[\u0600-\u06ff]/g) || []).length >= 3) return true;                 // 阿拉伯
    if ((v.match(/[\u0e00-\u0e7f]/g) || []).length >= 3) return true;                 // 泰文
    var latin = (v.match(/[A-Za-z\u00c0-\u024f\u1e00-\u1eff]/g) || []).length;
    if (latin < 6) return false;
    var total = cjk + latin;
    return cjk === 0 || (latin >= cjk * 0.8 && latin / total >= 0.45);
  }

  function newsItemHTML(it) {
    if (!it || typeof it !== 'object') return '';
    var url = safeUrl(it.url);
    var rawTitle = String(it.title || '（无标题）');
    var zhText = it.zh ? String(it.zh) : '';
    var useZh = !!(zhText && looksEnglish(rawTitle));
    var title = esc(useZh ? zhText : rawTitle);
    // 外语资讯一律自动翻译；万一还没翻出来（或翻译服务临时挂了），
    // 标题后面挂一个「译」按钮，点一下当场翻（结果落库，下次直接是中文）
    var trBtn = '';
    if (!useZh && looksEnglish(rawTitle)) {
      trBtn = '<button class="tr-btn" data-tr="' + esc(it.id || '') +
              '" title="点一下翻成中文（译文会保存）">译</button>';
    }
    var tags = (Array.isArray(it.tags) ? it.tags : []).filter(Boolean).map(function (t) {
      return '<span class="tag">' + esc(t) + '</span>';
    }).join('');
    var CHAN = { cls: '财联社', sina_flash: '新浪快讯', sina_full: '新浪全文', research: '研报',
                 ths: '同花顺', wallstreet: '外盘', caixin: '财新', yicai: '第一财经',
                 csrc: '证监会', sse: '上交所', szse: '深交所', bse: '北交所' };
    // 传闻/辟谣/重复推送 三条附加规则已删除，历史数据里的这些标记也不再显示
    var FLAGTXT = { key: '重点事件·快速推送' };
    var LVLICON = { red: '🔴', orange: '🟠', yellow: '🟡', green: '🟢' };
    var g = String(it.grade || '');
    var gBadge = g ? '<span class="g-badge g-' + esc(g.toLowerCase()) + '" title="消息权重 ' + esc(g) + ' 级">' + esc(g) + '</span>' : '';
    var poolLabel = it.pool_label
      ? '<span class="pool-badge p-' + esc(String(it.grade || '').toLowerCase()) +
        '" title="来源池判定：' + esc(it.pool_label) + '">' + esc(it.pool_label) + '</span>' : '';
    var alertDot = it.alert ? '<span class="lvl lvl-' + esc(it.alert) + '" title="警报等级">' + (LVLICON[it.alert] || '') + '</span>' : '';
    var flagChips = (Array.isArray(it.flags) ? it.flags : []).map(function (f) {
      return '<span class="flag-chip">' + esc(FLAGTXT[f] || f) + '</span>';
    }).join('');
    var tier = String(it.tier || '');
    var tierBadge = tier
      ? '<span class="tier-badge t-' + esc(tier.toLowerCase()) + '" title="数据源分级 ' + esc(tier) + '">' + esc(tier) + '</span>'
      : '';
    var chanName = CHAN[it.channel] || '';
    var chanBadge = chanName ? '<span class="chan-badge">' + esc(chanName) + '</span>' : '';
    var mktBadge = it.market === 'ovs' ? '<span class="mkt-badge ovs">国外</span>'
      : (it.market === 'dom' ? '<span class="mkt-badge dom">国内</span>' : '');
    // 英文外盘源：一律挂「译」小标签（自动译成中文时也能一眼看出是译文）
    var trBadge = '';   // 不再显示翻译标签，外语自动翻译即可
    var lagBadge = it.lag_risk ? '<span class="lag-badge">信号滞后风险</span>' : '';
    var pol = it.polarity === 'bull' ? 'bull' : (it.polarity === 'bear' ? 'bear' : '');
    var polBadge = pol
      ? '<span class="pol-badge ' + pol + '" title="' +
          esc((Array.isArray(it.hits) ? it.hits.join(' / ') : '') || '关键词归类') + '">' +
          (pol === 'bull' ? '利好' : '利空') +
          (it.score ? ' ' + esc(String(Math.min(95, 50 + Number(it.score) * 4))) + '%' : '') + '</span>'
      : '';
    if (!pol) {
      polBadge = '<span class="pol-badge neutral" title="无明确方向：按中性处理">中性</span>';
    }
    // 来源提示：去重时把被合并掉的同源站点也列出来（金十 / 东财 / 富途 报了同一件事）
    var srcTitle = String(it.source || '');
    if (it.also && it.also.length) {
      var _al = it.also.filter(function (v, i, a) { return v && v !== it.source && a.indexOf(v) === i; });
      if (_al.length) { srcTitle += '｜同业同源：' + _al.join('、'); }
    }
    return '<article class="news-item' + (it.related === true ? ' related' : '') +
        (pol ? ' pol-' + pol : '') + '" data-nid="' + esc(it.id || '') + '">' +
      '<div class="news-side"><span class="news-time" title="' + esc(it.ts || '') + '">' +
        esc(shortTime(it.ts)) + '</span>' +
        '<span class="news-src" title="' + esc(srcTitle) + '">' + esc(it.source || '—') + '</span></div>' +
      '<div class="news-main">' +
        '<h3 class="news-title">' + (url
          ? '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + title + '</a>'
          : title) + trBtn + '</h3>' +
        (useZh ? '<p class="news-orig">原文：' + esc(rawTitle) + '</p>' : '') +
        (function () {
          var rawSum = String(it.summary || '');
          if (!rawSum) return '';
          var useZhS = !!(it.zh_summary && looksEnglish(rawSum));
          return '<p class="news-summary">' + esc(useZhS ? String(it.zh_summary) : rawSum) + '</p>';
        })() +
        '<div class="news-meta">' +
          alertDot + gBadge + poolLabel + tierBadge + chanBadge + mktBadge + trBadge + lagBadge + polBadge + flagChips +
          (it.region === 'foreign' || (Array.isArray(it.tags) && it.tags.indexOf('外盘') >= 0)
            ? '<span class="ws-badge">外盘</span>' : '') +
          (it.wallstreet ? '<span class="ws-badge">华尔街</span>' : '') +
          (it.related === true ? '<span class="rel-badge">涨停相关</span>' : '') + tags +
        '</div>' +
        (Array.isArray(it.boards) && it.boards.length
          ? '<div class="news-boards">板块 / 概念：' + it.boards.map(function (b) {
              return '<span class="bd">' + esc(b) + '</span>';
            }).join('') + '</div>'
          : '') +
      '</div></article>';
  }

  function renderFallback() {
    var el = $('news-fallback');
    if (!el) return;
    var d = state.news.data;
    if (!d || !d.fallback) {
      el.classList.remove('is-show');
      el.textContent = '';
      return;
    }
    var note = (typeof d.fallback_note === 'string' && d.fallback_note)
      ? d.fallback_note
      : '快讯源只保留最近 1-2 天，该交易日的盘中快讯取不到，下面显示的是最近快讯，不等于当日盘中消息。';
    el.innerHTML = '<span class="banner-ico" aria-hidden="true">!</span><span>' + esc(note) + '</span>';
    el.classList.add('is-show');
  }

  function updateNewsMeta() {
    var el = $('news-meta');
    if (!el) return;
    var d = state.news.data;
    if (!d) {
      el.textContent = state.news.phase === 'loading' ? '读取中…' : '未加载';
      return;
    }
    var all = Array.isArray(d.items) ? d.items : [];
    var rel = all.filter(function (x) { return x && x.related === true; }).length;
    var bull = all.filter(function (x) { return x && x.polarity === 'bull'; }).length;
    var bear = all.filter(function (x) { return x && x.polarity === 'bear'; }).length;
    var dateLabel = state.news.date ? (d.date || state.news.date) : '最近3天';
    el.textContent = dateLabel + ' · ' + all.length + ' 条 · 利好 ' + bull + ' / 利空 ' + bear +
      ' · 相关 ' + rel + (d.updated_at ? ' · 同步 ' + shortTime(d.updated_at) : '');
  }

  function newsErrorHTML(err) {
    if (err && err.status === 404) {
      return stateBlock({
        icon: '☰', title: '这个日期还没有资讯',
        desc: '服务端还没同步该交易日的快讯。',
        actions: [{ label: '刷新资讯', act: 'reload-news', primary: true }, { label: '看全部日期', act: 'news-all' }]
      });
    }
    if (err && err.status === 503) {
      return stateBlock({
        icon: '!', title: '资讯采集失败（服务暂不可用）',
        desc: (err.message || '上游快讯源暂时不可用') + '，稍后点刷新再试。',
        actions: [{ label: '刷新资讯', act: 'reload-news' }]
      });
    }
    if (err && err.status >= 500) {
      return stateBlock({
        icon: '!', title: '资讯加载失败（HTTP ' + err.status + '）',
        desc: err.message || '稍后再试。',
        actions: [{ label: '刷新资讯', act: 'reload-news' }]
      });
    }
    if (err && err.kind === 'timeout') {
      return stateBlock({
        icon: '◷', title: '资讯请求超时',
        desc: '服务响应太慢，稍后再点刷新。',
        actions: [{ label: '刷新资讯', act: 'reload-news' }]
      });
    }
    if (err && err.kind === 'network') {
      return stateBlock({
        icon: '⚡', title: '连不上本地服务',
        desc: '确认插件服务已启动（127.0.0.1:8770），再点刷新。',
        actions: [{ label: '重试', act: 'reload-news' }]
      });
    }
    return stateBlock({
      icon: '!', title: '资讯加载失败',
      desc: (err && err.message) || '未知错误',
      actions: [{ label: '刷新资讯', act: 'reload-news' }]
    });
  }

  function renderNews() {
    var body = $('news-body');
    if (!body) return;
    var nw = state.news;
    renderFallback();
    if (!nw.data) {
      if (nw.phase === 'loading') body.innerHTML = skeletonHTML('正在读取资讯…');
      else if (nw.phase === 'error') body.innerHTML = newsErrorHTML(nw.error);
      else body.innerHTML = stateBlock({
        icon: '☰', title: '还没有加载资讯',
        desc: '点「刷新资讯」拉取当日 7x24 快讯。'
      });
      updateNewsMeta();
      return;
    }
    var all = Array.isArray(nw.data.items) ? nw.data.items : [];
    if (!all.length) {
      body.innerHTML = stateBlock({
        icon: '☰', title: '这个日期还没有资讯',
        desc: '服务端还没同步该交易日的快讯，可以看全部日期或点刷新。',
        actions: [{ label: '看全部日期', act: 'news-all', primary: true }, { label: '刷新资讯', act: 'reload-news' }]
      });
      updateNewsMeta();
      return;
    }
    var items = filteredNews();
    if (!items.length) {
      body.innerHTML = stateBlock({
        icon: '⌕', title: '没有匹配的资讯',
        desc: '试试关掉「国内」/「国外」，或清空关键词、换个日期。',
        actions: [{ label: '清空筛选', act: 'news-reset', primary: true }]
      });
      updateNewsMeta();
      return;
    }
    var cap = Math.min(items.length, NEWS_CAP);
    var shown = Math.min(nw.shown, cap);
    var html = '<div class="news-list">' + items.slice(0, shown).map(newsItemHTML).join('') + '</div>';
    if (shown < cap) {
      html += '<div class="news-more"><span>已显示 ' + shown + ' / ' + cap + ' 条</span>' +
        '<button class="btn btn-ghost btn-sm" type="button" data-act="news-more">再加载 ' +
        Math.min(NEWS_PAGE, cap - shown) + ' 条</button>' +
        '<button class="btn btn-ghost btn-sm" type="button" data-act="news-more-all">加载全部</button></div>';
    } else if (items.length > NEWS_CAP) {
      html += '<div class="news-cap">已渲染最早 ' + NEWS_CAP + ' 条中的前 ' + cap + ' 条，共 ' + items.length +
        ' 条 · 用搜索或筛选缩小范围</div>';
    }
    body.innerHTML = html;
    updateNewsMeta();
  
    if (typeof renderNewsAlerts === 'function') renderNewsAlerts();
}

  function todayIso() {
    var d = new Date();
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }

  function loadNews(opt) {
    opt = opt || {};
    var reqId = ++state.news.reqId;
    state.news.phase = 'loading';
    // 没选日期 = 看今天；和后端「今天」对齐，避免每次刷新都误判成换日期而清空
    var wantDate = state.news.date || todayIso();
    if (state.news.data && String(state.news.data.date || '') !== wantDate) {
      state.news.data = null;
    }
    // 同一天自动刷新时保留已滚出来的条数，60 秒一刷不能把列表缩回第一页
    if (!state.news.data) state.news.shown = NEWS_PAGE;
    setRefreshBusy('news', true);
    // 有数据时不整页重画，只更新「刷新中」状态；没有数据才显示骨架屏
    if (!state.news.data) renderNews(); else updateNewsMeta();
    // 一次取全最近几天所有资讯（后端按 S→A→B→C 排序）
    // 默认（没选日期 / 选的是今天）不传 date → 走滚动窗口（今天+昨天+前天），
    // 只传今天的话 24 小时窗口（含昨夜）会被砍掉
    var qs = '?limit=5000' + (opt.fresh ? '&fresh=1' : '');
    if (state.news.date && state.news.date !== todayIso()) {
      qs += '&date=' + encodeURIComponent(state.news.date);
    }
    return api('/api/news' + qs, { timeout: 30000 })
      .then(function (data) {
        if (reqId !== state.news.reqId) return;
        if (!data || data.ok === false) {
          var err = new Error((data && (data.error || data.message)) || '资讯接口异常');
          err.status = (data && data.status) || 503;
          throw err;
        }
        // 去重由后端 /api/news 返回前统一做（0.70 相似度）：前端不再重复算一遍，
        // 否则 5000 条每次刷新要多卡 1~2 秒。
        state.news.data = data;
        state.news.error = null;
        state.news.phase = 'ok';
        state.news.at = Date.now();
        // 华尔街资讯并行拉一次（失败不影响主列表）
        api('/api/wallstreet?limit=60', { timeout: 20000 }).then(function (ws) {
          if (reqId !== state.news.reqId) return;
          if (!ws || ws.ok === false || !Array.isArray(ws.items) || !ws.items.length) return;
          var cur = state.news.data;
          if (!cur || !Array.isArray(cur.items)) return;
          var seen = {};
          cur.items.forEach(function (it) { seen[String(it.title || '').slice(0, 40)] = 1; });
          var extra = ws.items.filter(function (it) {
            return it && it.title && !seen[String(it.title).slice(0, 40)];
          }).map(function (it) {
            var o = {};
            for (var k in it) if (Object.prototype.hasOwnProperty.call(it, k)) o[k] = it[k];
            o.wallstreet = true;
            return o;
          });
          if (!extra.length) return;
          cur.items = cur.items.concat(extra);
          cur.total = cur.items.length;
          cur.ws_stats = ws.stats || null;
          renderNews();
        }).catch(function () {});
      })
      .catch(function (err) {
        if (reqId !== state.news.reqId) return;
        state.news.error = err;
        state.news.phase = 'error';
      })
      .then(function () {
        if (reqId !== state.news.reqId) return;
        setRefreshBusy('news', false);
        renderNews();
      });
  }

  /* ── 交易日切换 / 拉取生成 ──────────── */
  function applyDate(value, opt) {
    opt = opt || {};
    var next = value || '';
    var prev = state.date;
    state.date = next;
    if (next) writeStore(DATE_KEY, next);
    if ($('date-input')) $('date-input').value = next;
    // 资讯日期不再跟着复盘/共享交易日走：默认留空 = 最近 3 天滚动窗口，
    // 否则打开软件会被上次的交易日锁死，今天和昨天的资讯都看不到。
    if (prev !== next) {
      state.review.data = null;
      state.review.error = null;
      state.review.phase = 'idle';
      state.expanded = {};
      state.filter = 'all';
      state.boardFilter = 'all';
      renderReview();
      updateReviewMeta();
    }
    if (opt.reload) {
      if (state.win === 'review' || state.win === 'todo') loadReview();
      else if (state.win === 'news') loadNews();
    }
  }

  function runReview() {
    if (state.running) return null;
    if (!state.date) { toast('先选一个交易日，再拉取复盘', 'err'); return null; }
    state.running = true;
    var btn = $('btn-run');
    if (btn) {
      btn.disabled = true;
      btn.classList.add('is-busy');
      btn.textContent = '采集中…';
    }
    toast('开始采集 ' + state.date + '：涨停池 + 炸板池 + 快讯，完成后自动渲染');
    return api('/api/review/run', { method: 'POST', body: { date: state.date }, timeout: 60000 })
      .then(function (res) {
        if (res && res.ok === false) {
          var e = new Error(res.error || res.message || '生成失败');
          e.status = res.status || 503;
          throw e;
        }
        if (res && (res.started || res.building)) {
          return waitReviewReady(0).then(function (d) {
            if (d && d.ok === false) {
              var e1 = new Error(d.error || '生成失败');
              e1.status = 503;
              throw e1;
            }
            return d;
          });
        }
        return res;   // 老式同步响应（可能没有 review 字段）
      })
      .then(function (res) {
        var rev = normalizeReview(res);
        if (!rev) {
          var e2 = new Error('生成结果为空');
          e2.status = 503;
          throw e2;
        }
        state.review.data = rev;
        state.review.error = null;
        state.review.phase = 'ok';
        state.review.at = Date.now();
        state.expanded = {};
        state.filter = 'all';
        if (rev.used_date && rev.asked_date && rev.used_date !== rev.asked_date) {
          state.date = rev.used_date;
          if ($('date-input')) $('date-input').value = rev.used_date;
          toast('今天还没开盘/没数据，已用 ' + rev.used_date + ' 的复盘', 'warn');
        } else {
          toast('复盘已生成：' + (rev.date || state.date), 'ok');
        }
        renderReview();
        if (state.win === 'news') loadNews();
        refreshStatus();
        loadDates();
      })
      .catch(function (err) {
        toast('拉取失败：' + ((err && err.message) || '未知错误'), 'err');
        state.review.error = err;
        state.review.phase = 'error';
        if (!state.review.data) renderReview();
      })
      .then(function () {
        state.running = false;
        if (btn) {
          btn.disabled = false;
          btn.classList.remove('is-busy');
          btn.textContent = '拉取复盘';
        }
      });
  }


  /* ── 板块筛选 chip / 北交所行 ────────── */
  function boardChipHTML(value, label, count) {
    var on = state.boardFilter === value;
    return '<button class="chip-btn' + (on ? ' is-active' : '') + '" type="button" data-act="board" ' +
      'data-board="' + esc(value) + '" aria-pressed="' + (on ? 'true' : 'false') + '">' +
      esc(label) + (isNum(count) ? '<span class="cnt">' + fmtInt(count) + '</span>' : '') + '</button>';
  }

  function boardFilterHTML(s) {
    var stats = s && s.board_stats && typeof s.board_stats === 'object' ? s.board_stats : null;
    var html = '';
    if (stats) {
      var order = ['沪主板', '科创板', '深主板', '创业板', '北交所'];
      var keys = order.filter(function (k) { return stats[k]; });
      Object.keys(stats).forEach(function (k) { if (keys.indexOf(k) < 0) keys.push(k); });
      if (keys.length) {
        var total = 0;
        keys.forEach(function (k) {
          var v = stats[k] || {};
          total += isNum(v.count) ? Number(v.count) : (isNum(v.limit_up) ? Number(v.limit_up) : 0);
        });
        var allCount = allStocks().length || total;
        html += '<div class="board-chips">' + boardChipHTML('all', '全部', allCount) +
          keys.map(function (k) {
            var v = stats[k] || {};
            return boardChipHTML(k, k, v.count !== undefined ? v.count : v.limit_up);
          }).join('') + '</div>';
      }
    }
    var bse = Array.isArray(s.bse_stocks) ? s.bse_stocks : [];
    if (bse.length) {
      var names = bse.map(function (x) {
        return typeof x === 'string' ? x : ((x && (x.name || x.code)) || '');
      }).filter(Boolean);
      if (names.length) {
        html += '<p class="bse-line"><b>北交所涨停</b>' + esc(names.join('、')) + '</p>';
      }
    }
    return html;
  }

  /* ── 板块行情窗口 ───────────────────── */
  function pctClass(v) {
    if (!isNum(v)) return 'flat';
    var n = Number(v);
    return n > 0 ? 'up' : (n < 0 ? 'down' : 'flat');
  }

  function signedPct(v) {
    if (!isNum(v)) return '—';
    var n = Number(v);
    return (n > 0 ? '+' : '') + n.toFixed(2) + '%';
  }

  function clock(ts) {
    var m = /(\d{2}:\d{2})/.exec(String(ts || ''));
    return m ? m[1] : '';
  }

  function quoteHTML(q) {
    if (!q || !isNum(q.price)) return '<span class="miss">—</span>';
    return '<b>' + Number(q.price).toFixed(2) + '</b>' +
      '<em class="' + pctClass(q.pct) + '">' + signedPct(q.pct) + '</em>' +
      (q.ts ? '<span class="ts">' + esc(clock(q.ts)) + '</span>' : '');
  }

  function indicesHTML(a) {
    var arr = a && Array.isArray(a.indices) ? a.indices : [];
    if (!arr.length) return '';
    return '<div class="idx-bar">' + arr.map(function (it) {
      var cls = pctClass(it.pct);
      return '<div class="idx"><div class="idx-top">' +
          '<span class="idx-name">' + esc(it.name || '—') + '</span>' +
          '<span class="idx-code">' + esc(it.code || '') + '</span></div>' +
        '<div class="idx-val ' + cls + '">' + (isNum(it.price) ? Number(it.price).toFixed(2) : '—') + '</div>' +
        '<div class="idx-pct ' + cls + '">' + signedPct(it.pct) + '</div></div>';
    }).join('') + '</div>';
  }

  function offHoursHTML(st) {
    var bits = [];
    ['pre', 'post'].forEach(function (k) {
      var q = st && st[k];
      if (!q || (!isNum(q.price) && !isNum(q.pct))) return;
      bits.push('<span class="off-tag">' + (k === 'pre' ? '盘前' : '盘后') + '</span>' +
        '<span class="' + pctClass(q.pct) + '">' + signedPct(q.pct) + '</span>' +
        (q.ts ? '<span class="off-ts">' + esc(clock(q.ts)) + '</span>' : ''));
    });
    return bits.length ? bits.join('<br>') : '<span class="miss">—</span>';
  }

  function usStocksHTML(stocks) {
    if (!stocks.length) return '<div class="us-stocks"><span class="line-empty">暂无成分股数据</span></div>';
    return '<div class="us-stocks"><table><thead><tr>' +
      '<th scope="col">代码</th><th scope="col">名称</th>' +
      '<th scope="col" class="num">现价</th><th scope="col" class="num">涨跌%</th>' +
      '<th scope="col">盘外</th></tr></thead><tbody>' +
      stocks.map(function (st) {
        return '<tr><td class="sym">' + esc(st.symbol || '—') + '</td>' +
          '<td class="nm" title="' + esc(st.name || '') + '">' + esc(st.name || '—') + '</td>' +
          '<td class="num">' + (isNum(st.price) ? Number(st.price).toFixed(2) : '—') + '</td>' +
          '<td class="num ' + pctClass(st.pct) + '">' + signedPct(st.pct) + '</td>' +
          '<td>' + offHoursHTML(st) + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  function usSectorHTML(sec) {
    var key = String(sec.key || sec.etf || sec.name || '');
    var open = !!state.markets.open[key];
    var stocks = Array.isArray(sec.stocks) ? sec.stocks : [];
    return '<article class="us-card' + (open ? ' is-open' : '') + '">' +
      '<button class="us-head" type="button" data-act="us-toggle" data-key="' + esc(key) + '" ' +
        'aria-expanded="' + (open ? 'true' : 'false') + '">' +
        '<span class="us-name">' + esc(sec.name || '—') +
          (sec.etf ? '<span class="etf">' + esc(sec.etf) + '</span>' : '') + '</span>' +
        '<span class="us-chev" aria-hidden="true">▾</span></button>' +
      '<div class="us-cols">' +
        '<div class="us-col"><span class="us-lbl">盘前</span>' + quoteHTML(sec.pre) + '</div>' +
        '<div class="us-col"><span class="us-lbl">盘中</span>' +
          quoteHTML({ price: sec.price, pct: sec.pct }) + '</div>' +
        '<div class="us-col"><span class="us-lbl">盘后</span>' + quoteHTML(sec.post) + '</div>' +
      '</div>' + (open ? usStocksHTML(stocks) : '') + '</article>';
  }

  function usHTML(us) {
    us = us || {};
    var sectors = Array.isArray(us.sectors) ? us.sectors : [];
    var sess = ['pre', 'regular', 'post', 'closed'].indexOf(String(us.session || '')) >= 0 ? us.session : 'closed';
    var badge = '<span class="badge-session s-' + esc(sess) + '">' +
      esc(us.session_label || '美股') + '</span>';
    if (!sectors.length) {
      return '<section class="section"><div class="section-head">' +
        '<h3 class="section-title">美股板块</h3>' + badge + '</div>' +
        stateBlock({ small: true, icon: '◫', title: '暂无美股板块数据',
          desc: '接口这次没有返回美股快照，稍后点刷新。' }) + '</section>';
    }
    return '<section class="section"><div class="section-head">' +
      '<h3 class="section-title">美股板块</h3>' + badge +
      (us.note ? '<span class="section-note">' + esc(us.note) + '</span>' : '') +
      '</div><div class="us-grid">' + sectors.map(usSectorHTML).join('') + '</div></section>';
  }

  function updateMkHint(shown, total) {
    var el = $('mk-hint');
    if (!el) return;
    var bits = [];
    if (isNum(total)) bits.push('匹配 ' + shown + ' / ' + total + ' 个板块');
    bits.push(state.markets.auto ? '自动刷新 20s' : '自动刷新已关');
    el.textContent = bits.join(' · ');
  }

  function aSectorsHTML(a) {
    var arr = a && Array.isArray(a.sectors) ? a.sectors.slice() : [];
    var q = String(state.markets.q || '').trim().toLowerCase();
    var total = arr.length;
    if (q) {
      arr = arr.filter(function (s) {
        return String((s && s.name) || '').toLowerCase().indexOf(q) >= 0;
      });
    }
    arr.sort(function (x, y) {
      var px = isNum(x.pct) ? Number(x.pct) : -Infinity;
      var py = isNum(y.pct) ? Number(y.pct) : -Infinity;
      return py - px;
    });
    var rows = arr.slice(0, 60);
    updateMkHint(rows.length, total);
    if (!total) {
      return sectionBlock('A股行业板块', '', stateBlock({
        small: true, icon: '◫', title: '暂无 A 股板块数据',
        desc: '接口这次没有返回行业板块，稍后点刷新。'
      }));
    }
    if (!rows.length) {
      return sectionBlock('A股行业板块', '按涨跌幅降序 · 最多 60 行', stateBlock({
        small: true, icon: '⌕', title: '没有匹配的板块',
        desc: '换个关键词，或清空搜索框。'
      }));
    }
    var table = '<div class="sector-table">' +
      '<div class="sector-row hd"><span>板块</span><span class="hd-r">涨跌幅</span>' +
      '<span class="hd-r">成分</span><span>领涨股</span></div>' +
      rows.map(function (s) {
        var lead = s.leader;
        var leadName = lead && typeof lead === 'object' ? (lead.name || lead.code || '') : (lead || '');
        var leadPct = isNum(s.leader_pct) ? s.leader_pct : (lead && typeof lead === 'object' ? lead.pct : null);
        return '<div class="sector-row">' +
          '<span class="sector-name" title="' + esc(s.name || '') + '">' + esc(s.name || '—') + '</span>' +
          '<span class="pct ' + pctClass(s.pct) + '">' + signedPct(s.pct) + '</span>' +
          '<span class="cnt">' + (isNum(s.count) ? fmtInt(s.count) + ' 家' : '—') + '</span>' +
          '<span class="sector-leader"><span class="nm">' + esc(leadName || '—') + '</span>' +
            '<span class="pct ' + pctClass(leadPct) + '">' + signedPct(leadPct) + '</span></span>' +
        '</div>';
      }).join('') + '</div>';
    var note = '按涨跌幅降序 · ' + rows.length + (total > rows.length ? ' / ' + total : '') + ' 行';
    return sectionBlock('A股行业板块', note, table);
  }

  function indexSectionHTML(a) {
    var arr = a && Array.isArray(a.indices) ? a.indices : [];
    if (!arr.length) return '';
    return sectionBlock('A股指数', '红涨绿跌', indicesHTML(a));
  }

  function updateMarketsMeta() {
    var el = $('markets-meta');
    if (!el) return;
    var mk = state.markets;
    var d = mk.data;
    if (!d) {
      el.textContent = mk.phase === 'loading' ? '读取中…' : (mk.phase === 'error' ? '加载失败' : '未加载');
      return;
    }
    var us = d.us || {};
    var src = (d.sources && d.sources.a_boards) ? ' · ' + d.sources.a_boards : '';
    el.textContent = (d.updated_at ? shortTime(d.updated_at) + ' 更新' : '—') + src +
      ' · ' + (us.session_label || '美股 —');
  }

  function marketsErrorHTML(err) {
    if (err && err.status === 404) {
      return stateBlock({ icon: '◫', title: '行情接口还没就绪（404）',
        desc: '后端 /api/markets 尚未上线，等接口来了点重试。',
        actions: [{ label: '重试', act: 'reload-markets', primary: true }] });
    }
    if (err && err.status === 503) {
      return stateBlock({ icon: '!', title: '行情采集失败（服务暂不可用）',
        desc: (err.message || '上游行情源暂时不可用') + '，稍后点重试。',
        actions: [{ label: '重试', act: 'reload-markets', primary: true }] });
    }
    if (err && err.status >= 500) {
      return stateBlock({ icon: '!', title: '行情加载失败（HTTP ' + err.status + '）',
        desc: err.message || '稍后再试。',
        actions: [{ label: '重试', act: 'reload-markets' }] });
    }
    if (err && err.kind === 'timeout') {
      return stateBlock({ icon: '◷', title: '行情请求超时',
        desc: '行情接口 15 秒没有返回，稍后点重试。',
        actions: [{ label: '重试', act: 'reload-markets', primary: true }] });
    }
    if (err && err.kind === 'network') {
      return stateBlock({ icon: '⚡', title: '连不上本地服务',
        desc: '确认插件服务已启动（127.0.0.1:8770），再点重试。',
        actions: [{ label: '重试', act: 'reload-markets' }] });
    }
    return stateBlock({ icon: '!', title: '行情加载失败',
      desc: (err && err.message) || '未知错误',
      actions: [{ label: '重试', act: 'reload-markets' }] });
  }

  var MK_TABS = [['auction', '竞价异动'], ['intraday', '盘中异动'], ['deviation', '偏移异动']];

  function econHTML(list) {
    var arr = Array.isArray(list) ? list : [];
    if (!arr.length) return '';
    var cards = arr.map(function (x) {
      var pct = isNum(x.pct) ? x.pct : null;
      return '<div class="ms-card"><span class="ms-name">' + esc(x.name) + '</span>' +
        '<span class="ms-price">' + fmtNum(x.price) + '</span>' +
        '<span class="ms-pct ' + toneOf(pct) + '">' +
          (pct === null ? '—' : (pct > 0 ? '▲ +' : (pct < 0 ? '▼ ' : '')) + pct.toFixed(2) + '%') +
        '</span></div>';
    }).join('');
    return '<section class="section"><div class="section-head"><h3 class="section-title">全球经济数据</h3>' +
      '<span class="section-note">24 小时滚动 · 20s 刷新</span></div>' +
      '<div class="ms-grid">' + cards + '</div></section>';
  }

  function conceptsHTML(list) {
    var arr = Array.isArray(list) ? list : [];
    if (!arr.length) {
      return sectionBlock('概念板块', '', stateBlock({ small: true, icon: '◫',
        title: '暂无概念板块数据', desc: '接口这次没返回，稍后点刷新。' }));
    }
    var rows = arr.map(function (c, i) {
      var lead = (c.leader && c.leader.name)
        ? '<em class="cb-lead">' + esc(c.leader.name) +
          (c.leader.code ? '<b>' + esc(c.leader.code) + '</b>' : '') + '</em>'
        : '<em class="cb-lead">领涨 —</em>';
      return '<div class="cb-row">' +
        '<span class="cb-idx">' + (c.rank || i + 1) + '</span>' +
        '<span class="cb-main"><b class="cb-name">' + esc(c.name) + '</b>' +
          (c.limit_up ? '<i class="cb-badge">涨停' + c.limit_up + '</i>' : '') + lead + '</span>' +
        '<span class="cb-price">' + (c.price ? fmtNum(c.price) : '—') + '</span>' +
        '<span class="cb-pct ' + toneOf(c.pct) + '">' + pctOf(c.pct) + '</span>' +
        '</div>';
    }).join('');
    return sectionBlock('概念板块',
      '涨幅由高到低 · 前 ' + arr.length + ' 个 · 每 20 秒自动重排',
      '<div class="cb-list">' + rows + '</div>');
  }

  function moveRowHTML(kind, r, i) {
    if (kind === 'deviation') {
      var devs = (r.devs || []).map(function (d) {
        return '<span class="dv"><i>' + esc(d.label) + '</i>' +
          '<b class="' + toneOf(d.pct) + '">' + signedPct(d.pct) + '</b>' +
          '<em>/' + esc(String(d.limit)) + '%</em></span>';
      }).join('');
      return '<div class="mv-row"><span class="mv-idx">' + (i + 1) + '</span>' +
        '<span class="mv-stock"><b>' + esc(r.name) + '</b><em>' + esc(r.code) + '</em></span>' +
        '<span class="mv-price">' + fmtNum(r.price) + '</span>' +
        '<span class="pct ' + toneOf(r.pct) + '">' + signedPct(r.pct) + '</span>' +
        '<span class="mv-devs">' + devs + '</span>' +
        '<span class="mv-bar"><i style="width:' + Math.min(100, r.closeness) + '%"></i>' +
          '<b>' + r.closeness + '%</b></span>' +
        '<span class="mv-status ' + (r.status === '已触发' ? 'hot' : (r.status === '异动边缘' ? 'warm' : '')) + '">' +
          esc(r.status) + '</span></div>';
    }
    var extra = kind === 'auction'
      ? '<span class="pct ' + toneOf(r.auction) + '">' + signedPct(r.auction) + '</span>'
      : '<span class="mv-turn">' + (isNum(r.turnover) ? r.turnover.toFixed(1) + '%' : '—') + '</span>';
    return '<div class="mv-row"><span class="mv-idx">' + (i + 1) + '</span>' +
      '<span class="mv-stock"><b>' + esc(r.name) + '</b><em>' + esc(r.code) + '</em></span>' +
      '<span class="mv-price">' + fmtNum(r.price) + '</span>' +
      '<span class="pct ' + toneOf(r.pct) + '">' + signedPct(r.pct) + '</span>' + extra + '</div>';
  }

  function movesHTML() {
    var mk = state.markets;
    var kind = mk.mk || 'auction';
    var tabs = MK_TABS.map(function (t) {
      return '<button class="chip' + (t[0] === kind ? ' is-on' : '') + '" type="button" ' +
        'data-act="mk-tab" data-kind="' + t[0] + '">' + t[1] + '</button>';
    }).join('');
    var cur = mk.moves[kind] || {};
    var rows = Array.isArray(cur.rows) ? cur.rows : [];
    var head = kind === 'deviation'
      ? '<div class="mv-row hd"><span>#</span><span>代码 / 名称</span><span>现价</span><span>今日</span>' +
        '<span>3/10/30日偏离（阈值）</span><span>接近度</span><span>状态</span></div>'
      : '<div class="mv-row hd"><span>#</span><span>代码 / 名称</span><span>现价</span><span>今日</span>' +
        '<span>' + (kind === 'auction' ? '竞价' : '换手') + '</span></div>';
    var body = mk.mkPhase[kind] === 'loading' && !rows.length
      ? skeletonHTML('正在读取' + (kind === 'deviation' ? '偏移' : kind === 'auction' ? '竞价' : '盘中') + '异动…')
      : (rows.length ? rows.map(function (r, i) { return moveRowHTML(kind, r, i); }).join('')
        : stateBlock({ small: true, icon: '◫', title: '暂无异动数据',
            desc: '盘后或接口限制时可能为空，稍后点刷新。' }));
    return '<section class="section"><div class="section-head"><h3 class="section-title">异动中心</h3>' +
      '<span class="section-note">' + esc(cur.note || '竞价 / 盘中 / 偏移') +
      (cur.updated ? ' · ' + esc(cur.updated) : '') + '</span></div>' +
      '<div class="chip-row">' + tabs + '</div>' +
      '<div class="mv-table">' + head + body + '</div></section>';
  }

  var KSPANS = [
    ['w1', '近一周', 5], ['m1', '近一月', 21], ['m3', '近三月', 63],
    ['m6', '近半年', 125], ['y1', '近一年', 250]
  ];

  function spanSlice(rows, key) {
    var arr = Array.isArray(rows) ? rows : [];
    var n = 125;
    for (var i = 0; i < KSPANS.length; i++) { if (KSPANS[i][0] === key) n = KSPANS[i][2]; }
    return arr.length > n ? arr.slice(arr.length - n) : arr;
  }

  function dateLabel(v) {
    var t = String(v || '');
    if (t.length === 8) return t.slice(4, 6) + '-' + t.slice(6, 8);
    if (t.length === 10) return t.slice(5);
    return t;
  }

  function axisDates(rows) {
    var n = rows.length;
    if (!n) return '';
    var picks = [0, Math.round((n - 1) / 4), Math.round((n - 1) / 2),
                 Math.round((n - 1) * 3 / 4), n - 1];
    var seen = {}, html = [];
    for (var i = 0; i < picks.length; i++) {
      var k = picks[i];
      if (seen[k]) continue;
      seen[k] = 1;
      var row = rows[k] || {};
      html.push('<span>' + esc(dateLabel(row.d || row.date || '')) + '</span>');
    }
    return '<div class="kl-dates">' + html.join('') + '</div>';
  }

  /* ── K 线技术指标：MA / MACD / RSI / KDJ / CCI / DMI / OBV / MFI ── */
  function calcIndicators(bars) {
    var n = bars.length, i, j;
    var c = [], h = [], l = [], vol = [];
    for (i = 0; i < n; i++) {
      c.push(Number(bars[i].c) || 0); h.push(Number(bars[i].h) || 0);
      l.push(Number(bars[i].l) || 0); vol.push(Number(bars[i].v) || 0);
    }
    function ema(a, p) {
      var o = [], kk = 2 / (p + 1), e = null;
      for (var q = 0; q < a.length; q++) { e = (e === null) ? a[q] : (a[q] * kk + e * (1 - kk)); o.push(e); }
      return o;
    }
    function sma(a, p) {
      var o = [];
      for (var q = 0; q < a.length; q++) {
        if (q < p - 1) { o.push(null); continue; }
        var sum = 0; for (var w = q - p + 1; w <= q; w++) sum += a[w];
        o.push(sum / p);
      }
      return o;
    }
    var ma5 = sma(c, 5), ma10 = sma(c, 10), ma20 = sma(c, 20);
    // MACD(12,26,9)
    var e12 = ema(c, 12), e26 = ema(c, 26), dif = [], dea = [], hist = [];
    for (i = 0; i < n; i++) dif.push(e12[i] - e26[i]);
    dea = ema(dif, 9);
    for (i = 0; i < n; i++) hist.push((dif[i] - dea[i]) * 2);
    // RSI(6/12/24)（SMA 平滑）
    function rsi(p) {
      var o = [], g = 0, ls = 0;
      for (var q = 0; q < n; q++) {
        if (q === 0) { o.push(null); continue; }
        var d = c[q] - c[q - 1];
        var up = d > 0 ? d : 0, dn = d < 0 ? -d : 0;
        if (q <= p) { g += up; ls += dn; if (q < p) { o.push(null); continue; } }
        else { g = (g * (p - 1) + up) / p; ls = (ls * (p - 1) + dn) / p; }
        o.push(ls === 0 ? 100 : 100 - 100 / (1 + g / ls));
      }
      return o;
    }
    var rsi6 = rsi(6), rsi12 = rsi(12), rsi24 = rsi(24);
    // KDJ(9,3,3)
    var kk = [], dd = [], jj = [], kp = 50, dp = 50;
    for (i = 0; i < n; i++) {
      var lo = Infinity, hi = -Infinity;
      for (j = Math.max(0, i - 8); j <= i; j++) { if (l[j] < lo) lo = l[j]; if (h[j] > hi) hi = h[j]; }
      var rsv = hi === lo ? 50 : (c[i] - lo) / (hi - lo) * 100;
      kp = kp * 2 / 3 + rsv / 3; dp = dp * 2 / 3 + kp / 3;
      kk.push(kp); dd.push(dp); jj.push(3 * kp - 2 * dp);
    }
    // CCI(14)
    var tp = [];
    for (i = 0; i < n; i++) tp.push((h[i] + l[i] + c[i]) / 3);
    var cci = [];
    for (i = 0; i < n; i++) {
      if (i < 13) { cci.push(null); continue; }
      var sm = 0, md = 0;
      for (j = i - 13; j <= i; j++) sm += tp[j];
      var mm = sm / 14;
      for (j = i - 13; j <= i; j++) md += Math.abs(tp[j] - mm);
      md /= 14;
      cci.push(md === 0 ? 0 : (tp[i] - mm) / (0.015 * md));
    }
    // DMI(14) → +DI / -DI / ADX
    var tr = [], pdm = [], mdm = [];
    for (i = 0; i < n; i++) {
      if (i === 0) { tr.push(h[i] - l[i]); pdm.push(0); mdm.push(0); continue; }
      tr.push(Math.max(h[i] - l[i], Math.abs(h[i] - c[i - 1]), Math.abs(l[i] - c[i - 1])));
      var upm = h[i] - h[i - 1], dnm = l[i - 1] - l[i];
      pdm.push((upm > dnm && upm > 0) ? upm : 0);
      mdm.push((dnm > upm && dnm > 0) ? dnm : 0);
    }
    var pdi = [], mdi = [], adx = [], atr = 0, sp = 0, sm2 = 0, adxP = null, dxs = [];
    for (i = 0; i < n; i++) {
      if (i === 13) { for (j = 0; j <= 13; j++) { atr += tr[j]; sp += pdm[j]; sm2 += mdm[j]; } }
      else if (i > 13) { atr = atr * 13 / 14 + tr[i]; sp = sp * 13 / 14 + pdm[i]; sm2 = sm2 * 13 / 14 + mdm[i]; }
      if (i < 13) { pdi.push(null); mdi.push(null); adx.push(null); continue; }
      var pv = atr ? 100 * sp / atr : 0, mv = atr ? 100 * sm2 / atr : 0;
      pdi.push(pv); mdi.push(mv);
      var dx = (pv + mv) ? 100 * Math.abs(pv - mv) / (pv + mv) : 0;
      dxs.push(dx);
      if (dxs.length < 14) adx.push(null);
      else if (dxs.length === 14) { var a0 = 0; for (j = 0; j < 14; j++) a0 += dxs[j]; adxP = a0 / 14; adx.push(adxP); }
      else { adxP = (adxP * 13 + dx) / 14; adx.push(adxP); }
    }
    // OBV
    var obv = [0];
    for (i = 1; i < n; i++) {
      var sgn = c[i] > c[i - 1] ? 1 : (c[i] < c[i - 1] ? -1 : 0);
      obv.push(obv[i - 1] + sgn * vol[i]);
    }
    // MFI(14)
    var mfi = [];
    for (i = 0; i < n; i++) {
      if (i < 14) { mfi.push(null); continue; }
      var pos = 0, neg = 0;
      for (j = i - 13; j <= i; j++) {
        var tpv = tp[j] * vol[j];
        if (tp[j] > tp[j - 1]) pos += tpv; else if (tp[j] < tp[j - 1]) neg += tpv;
      }
      mfi.push(neg === 0 ? 100 : 100 - 100 / (1 + pos / neg));
    }
    return { ma5: ma5, ma10: ma10, ma20: ma20, dif: dif, dea: dea, hist: hist,
             rsi6: rsi6, rsi12: rsi12, rsi24: rsi24, k: kk, d: dd, j: jj,
             cci: cci, pdi: pdi, mdi: mdi, adx: adx, obv: obv, mfi: mfi };
  }

  function indSlice(ind, off, n) {
    var out = {};
    for (var k in ind) {
      if (!Object.prototype.hasOwnProperty.call(ind, k)) continue;
      out[k] = (ind[k] || []).slice(Math.max(0, off), Math.max(0, off) + n);
    }
    return out;
  }

  function _fmtInd(v) {
    if (v === null || v === undefined || !isFinite(v)) return '--';
    return Math.abs(v) >= 1000 ? Number(v).toFixed(0) : Number(v).toFixed(2);
  }

  /* 下方副图：MACD（DIF/DEA + 柱）、RSI×3、KDJ×3、CCI、DMI（+DI/-DI/ADX）、OBV、MFI */
  function indPanels(slice, S, W) {
    if (!S || !slice || !slice.length) return '';
    var n = slice.length, H = 62, out = '';
    function last(a) { for (var i = a.length - 1; i >= 0; i--) if (a[i] !== null && a[i] !== undefined && isFinite(a[i])) return a[i]; return null; }
    function panel(title, lines, extra) {
      var mn = Infinity, mx = -Infinity, li, i, v;
      for (li = 0; li < lines.length; li++) {
        for (i = 0; i < n; i++) { v = (lines[li].vals || [])[i]; if (v === null || v === undefined || !isFinite(v)) continue; if (v < mn) mn = v; if (v > mx) mx = v; }
      }
      if (extra && extra.bars) {
        for (i = 0; i < n; i++) { v = extra.bars[i]; if (v === null || v === undefined || !isFinite(v)) continue; if (v < mn) mn = v; if (v > mx) mx = v; }
      }
      if (!isFinite(mn) || !isFinite(mx)) return;
      if (mx === mn) { mx += 1; mn -= 1; }
      var pad = (mx - mn) * 0.08; mn -= pad; mx += pad;
      function yy(x) { return (H - ((x - mn) / (mx - mn)) * H).toFixed(1); }
      function xx(i2) { return (1 + (W - 2) * (n <= 1 ? 0.5 : i2 / (n - 1))).toFixed(1); }
      var svg = '';
      if (mn < 0 && mx > 0) svg += '<line x1="0" y1="' + yy(0) + '" x2="' + W + '" y2="' + yy(0) + '" stroke="#2a3442" stroke-width="1"/>';
      if (extra && extra.bars) {
        var bw = Math.max(1, (W - 2) / n * 0.5);
        for (i = 0; i < n; i++) {
          var hv = extra.bars[i];
          if (hv === null || hv === undefined || !isFinite(hv)) continue;
          var y0 = Number(yy(0)), y1 = Number(yy(hv));
          var top = Math.min(y0, y1), hgt = Math.max(1, Math.abs(y1 - y0));
          svg += '<rect x="' + (1 + (W - 2) * i / n).toFixed(1) + '" y="' + top.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + hgt.toFixed(1) + '" fill="' + (hv >= 0 ? 'rgba(255,90,77,.55)' : 'rgba(34,197,94,.55)') + '"/>';
        }
      }
      for (li = 0; li < lines.length; li++) {
        var pts = [], arr = lines[li].vals || [];
        for (i = 0; i < n; i++) { v = arr[i]; if (v === null || v === undefined || !isFinite(v)) continue; pts.push(xx(i) + ',' + yy(v)); }
        if (pts.length) svg += '<polyline fill="none" stroke="' + (lines[li].color || '#6fb4ff') + '" stroke-width="1.3" points="' + pts.join(' ') + '"/>';
      }
      var vals = lines.map(function (l2) { return l2.name + ' ' + _fmtInd(last(l2.vals || [])); }).join('  ');
      if (extra && extra.bars) vals += '  柱 ' + _fmtInd(last(extra.bars));
      out += '<div class="ind-box"><div class="ind-title"><b>' + esc(title) + '</b><i>' + esc(vals) + '</i></div>' +
        '<svg class="ind-svg" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">' + svg + '</svg></div>';
    }
    panel('MACD (12,26,9)', [
      { name: 'DIF', vals: S.dif, color: '#6fb4ff' },
      { name: 'DEA', vals: S.dea, color: '#f0a73a' }
    ], { bars: S.hist });
    panel('RSI (6,12,24)', [
      { name: '6', vals: S.rsi6, color: '#6fb4ff' }, { name: '12', vals: S.rsi12, color: '#f0a73a' },
      { name: '24', vals: S.rsi24, color: '#b57bff' }
    ]);
    panel('KDJ (9,3,3)', [
      { name: 'K', vals: S.k, color: '#6fb4ff' }, { name: 'D', vals: S.d, color: '#f0a73a' },
      { name: 'J', vals: S.j, color: '#b57bff' }
    ]);
    panel('CCI (14)', [{ name: 'CCI', vals: S.cci, color: '#6fb4ff' }]);
    panel('DMI (14)', [
      { name: '+DI', vals: S.pdi, color: '#ff5a4d' }, { name: '-DI', vals: S.mdi, color: '#22c55e' },
      { name: 'ADX', vals: S.adx, color: '#f0a73a' }
    ]);
    panel('OBV', [{ name: 'OBV', vals: S.obv, color: '#6fb4ff' }]);
    panel('MFI (14)', [{ name: 'MFI', vals: S.mfi, color: '#6fb4ff' }]);
    return '<div class="ind-strip">' + out + '</div>';
  }

  function klineSVG(bars, ind) {
    var arr = Array.isArray(bars) ? bars : [];
    if (arr.length < 2) return '<div class="kl-empty">这段时间没有 K 线数据</div>';
    var W = Math.max(260, arr.length * 9), H = 200, padT = 8, padB = 8;
    var lo = Infinity, hi = -Infinity;
    for (var i = 0; i < arr.length; i++) {
      if (isNum(arr[i].l) && arr[i].l < lo) lo = arr[i].l;
      if (isNum(arr[i].h) && arr[i].h > hi) hi = arr[i].h;
    }
    if (!isFinite(lo) || !isFinite(hi)) return '<div class="kl-empty">没有可用的开高低收</div>';
    if (hi <= lo) hi = lo + Math.max(0.01, lo * 0.01);
    if (ind) {
      ['ma5', 'ma10', 'ma20'].forEach(function (mk) {
        var mv = ind[mk] || [];
        for (var mi = 0; mi < mv.length; mi++) {
          var vv = mv[mi];
          if (vv === null || vv === undefined || !isFinite(vv)) continue;
          if (vv < lo) lo = vv; if (vv > hi) hi = vv;
        }
      });
    }
    var innerH = H - padT - padB;
    function yy(v) { return padT + (hi - v) / (hi - lo) * innerH; }
    var step = (W - 2) / arr.length;
    var body = Math.max(1.4, step * 0.62);
    var out = [];
    for (var k = 0; k < arr.length; k++) {
      var b = arr[k];
      var o = Number(b.o), c = Number(b.c), hh = Number(b.h), ll = Number(b.l);
      if (!isFinite(o) || !isFinite(c)) continue;
      var col = (c >= o) ? '#ff5a4d' : '#22c55e';
      var cx = 1 + step * k + step / 2;
      var yH = isFinite(hh) ? yy(hh) : Math.min(yy(o), yy(c));
      var yL = isFinite(ll) ? yy(ll) : Math.max(yy(o), yy(c));
      out.push('<line x1="' + cx.toFixed(1) + '" y1="' + yH.toFixed(1) + '" x2="' + cx.toFixed(1) +
        '" y2="' + yL.toFixed(1) + '" stroke="' + col + '" stroke-width="' +
        Math.max(1, step * 0.12).toFixed(2) + '"/>');
      var yA = yy(Math.max(o, c)), yB = yy(Math.min(o, c));
      out.push('<rect x="' + (cx - body / 2).toFixed(1) + '" y="' + yA.toFixed(1) +
        '" width="' + body.toFixed(1) + '" height="' + Math.max(1, yB - yA).toFixed(1) +
        '" fill="' + col + '"/>');
    }
    if (ind) {
      [['ma5', '#f0a73a'], ['ma10', '#6fb4ff'], ['ma20', '#b57bff']].forEach(function (mp) {
        var mv = ind[mp[0]] || [], pts = [];
        for (var mi = 0; mi < mv.length; mi++) {
          var vv = mv[mi];
          if (vv === null || vv === undefined || !isFinite(vv)) continue;
          var mx = 1 + step * mi + step / 2;
          pts.push(mx.toFixed(1) + ',' + yy(vv).toFixed(1));
        }
        if (pts.length > 1) out.push('<polyline fill="none" stroke="' + mp[1] + '" stroke-width="1.2" points="' + pts.join(' ') + '"/>');
      });
    }
    var base = Number(arr[0].c);
    if (isFinite(base)) {
      out.push('<line x1="0" y1="' + yy(base).toFixed(1) + '" x2="' + W + '" y2="' +
        yy(base).toFixed(1) + '" stroke="#4b5563" stroke-width="1" stroke-dasharray="4 4"/>');
    }
    return '<div class="kl-wrap"><svg class="kl-svg" viewBox="0 0 ' + W + ' ' + H +
      '" preserveAspectRatio="none" role="img" aria-label="日K线">' + out.join('') + '</svg>' +
      '<div class="kl-axis"><span>高 ' + fmtNum(hi) + '</span><span>低 ' + fmtNum(lo) + '</span></div>' +
      axisDates(arr) + '</div>';
  }

  function lineSVG(rows) {
    var arr = Array.isArray(rows) ? rows : [];
    if (arr.length < 2) return '<div class="kl-empty">这段时间没有净值数据</div>';
    var W = Math.max(260, arr.length * 7), H = 200, padT = 10, padB = 10;
    var lo = Infinity, hi = -Infinity;
    for (var i = 0; i < arr.length; i++) {
      var v = Number(arr[i].c);
      if (!isFinite(v)) continue;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
    if (!isFinite(lo) || !isFinite(hi)) return '<div class="kl-empty">没有可用的净值</div>';
    if (hi <= lo) hi = lo + Math.max(0.0001, Math.abs(lo) * 0.01);
    function yy(v) { return padT + (hi - v) / (hi - lo) * (H - padT - padB); }
    var step = (W - 2) / (arr.length - 1);
    var pts = [];
    for (var k = 0; k < arr.length; k++) {
      var val = Number(arr[k].c);
      if (!isFinite(val)) continue;
      pts.push((1 + step * k).toFixed(1) + ',' + yy(val).toFixed(1));
    }
    var col = Number(arr[arr.length - 1].c) >= Number(arr[0].c) ? '#ff5a4d' : '#22c55e';
    var base = Number(arr[0].c);
    return '<div class="kl-wrap"><svg class="kl-svg" viewBox="0 0 ' + W + ' ' + H +
      '" preserveAspectRatio="none" role="img" aria-label="净值走势">' +
      (isFinite(base) ? '<line x1="0" y1="' + yy(base).toFixed(1) + '" x2="' + W + '" y2="' +
        yy(base).toFixed(1) + '" stroke="#4b5563" stroke-width="1" stroke-dasharray="4 4"/>' : '') +
      '<polyline fill="none" stroke="' + col + '" stroke-width="2" points="' + pts.join(' ') +
      '"/></svg>' +
      '<div class="kl-axis"><span>高 ' + Number(hi).toFixed(3) + '</span><span>低 ' +
      Number(lo).toFixed(3) + '</span></div>' + axisDates(arr) + '</div>';
  }

  function klineBody(d, span, code) {
    var periods = d.periods || {};
    var bars = Array.isArray(d.bars) ? d.bars : [];
    var nav = Array.isArray(d.nav) ? d.nav : [];
    var rows = bars.length ? bars : nav;
    var slice = spanSlice(rows, span);
    var chips = KSPANS.map(function (x) {
      return '<button class="chip' + (x[0] === span ? ' is-on' : '') + '" type="button" ' +
        'data-act="kspan" data-code="' + esc(code) + '" data-span="' + x[0] + '">' + x[1] + '</button>';
    }).join('');
    var cells = KSPANS.map(function (x) {
      return '<div class="sp-cell"><span class="sp-label">' + x[1] + '</span><span class="sp-pct ' +
        toneOf(periods[x[0]]) + '">' + signedPct(periods[x[0]]) + '</span></div>';
    }).join('');
    // 「近一年」右侧：量比 / 换手 / MA20（来自 /api/stock 的 stock_stats，文字简化防溢出）
    if (isNum(d.liangbi) || isNum(d.turnover) || isNum(d.ma20)) {
      cells += '<div class="sp-cell sp-stat"><span class="sp-label">量' + fmtNum(d.liangbi) +
        ' 换' + fmtNum(d.turnover) + '%</span><span class="sp-pct">MA20 ' + fmtNum(d.ma20) + '</span></div>';
    }
    var sel = periods[span];
    var shown = d.code ? String(d.code) : String(code || '').replace(/^fd:/, '');
    var head = '<div class="kbox-head">' +
      (d.name ? '<b>' + esc(d.name) + '</b>' : '') + (shown ? '<i>' + esc(shown) + '</i>' : '') +
      (isNum(d.price) ? '<em>价 ' + fmtNum(d.price) + '</em>' : '') +
      (isNum(d.pct) ? '<em class="' + toneOf(d.pct) + '">今 ' + signedPct(d.pct) + '</em>' : '') +
      (isNum(sel) ? '<em class="' + toneOf(sel) + '">区间 ' + signedPct(sel) + '</em>' : '') +
      (d.kind ? '<em>' + esc(d.kind) + '</em>' : '') + '</div>';
    var indSvg = '', sInd = null;
    if (bars.length) {
      try {
        var indFull = calcIndicators(bars);
        sInd = indSlice(indFull, bars.length - slice.length, slice.length);
        var klW = Math.max(260, slice.length * 9);
        indSvg = indPanels(slice, sInd, klW);
      } catch (e) { indSvg = ''; sInd = null; }
    }
    return head + '<div class="chip-row">' + chips + '</div>' +
      (bars.length ? klineSVG(slice, sInd) : lineSVG(slice)) +
      '<div class="sp-grid">' + cells + '</div>' + indSvg + mgrRadarHTML(d.manager);
  }

  function kboxInner(code) {
    var d = state.kdata[code];
    if (!d || d.loading) return '<div class="kl-empty">取同花顺日线…</div>';
    if (d.ok === false) return '<div class="kl-empty">' + esc(d.error || '没取到') + '</div>';
    return klineBody(d, state.span[code] || 'm6', code);
  }

  function klineBoxHTML(code) {
    return '<div class="kbox" data-kbox="' + esc(code) + '">' + kboxInner(code) + '</div>';
  }

  function paintKline(code) {
    var nodes = document.querySelectorAll('[data-kbox="' + code + '"]');
    for (var i = 0; i < nodes.length; i++) nodes[i].innerHTML = kboxInner(code);
  }

  function loadKline(code, name) {
    var key = String(code || '');
    if (!key) return;
    var hit0 = state.kdata[key];
    if (hit0 && !hit0.loading && Date.now() - (hit0._at || 0) < 120000) return;
    state.kdata[key] = { loading: true };
    paintKline(key);
    api('/api/stock?code=' + encodeURIComponent(key) + '&name=' + encodeURIComponent(name || ''),
        { timeout: 30000 })
      .then(function (d) {
        d = d || {};
        d._at = Date.now();
        if (d.code && String(d.code) !== key) { state.kdata[String(d.code)] = d; paintKline(String(d.code)); }
        state.kdata[key] = d;
        paintKline(key);
      })
      .catch(function (err) {
        state.kdata[key] = { ok: false, error: (err && err.message) || '取数失败', _at: Date.now() };
        paintKline(key);
      });
  }

  function stockPanelHTML() {
    var st = state.stock;
    if (!st.data && st.phase !== 'loading' && st.phase !== 'error') return '';
    if (st.phase === 'loading') {
      return sectionBlock('个股K线', '同花顺 · 取数中…', skeletonHTML('正在取同花顺日线…'));
    }
    if (st.phase === 'error' || (st.data && st.data.ok === false)) {
      return sectionBlock('个股K线', '', stateBlock({ small: true, icon: '!',
        title: '查不到这只股票',
        desc: (st.error && st.error.message) || (st.data && st.data.error) || '换个代码或名字再试' }));
    }
    var d = st.data;
    return sectionBlock('个股K线', '同花顺日线 · 一周/一月/三月/半年/一年 · 点区间切换',
      klineBoxHTML(String(d.code || '')));
  }

  /* 板块 / 概念 K 线：和个股同一个面板，只是数据来自 /api/board */
  function boardPanelHTML() {
    var b = state.board;
    if (!b || (!b.data && b.phase !== 'loading' && b.phase !== 'error')) return '';
    var title = b.data && b.data.kind ? ('板块K线 · ' + b.data.kind) : '板块K线';
    if (b.phase === 'loading') {
      return sectionBlock(title, '同花顺 · 取数中…', skeletonHTML('正在取板块日线…'));
    }
    if (b.phase === 'error' || (b.data && b.data.ok === false)) {
      return sectionBlock(title, '', stateBlock({ small: true, icon: '!',
        title: '这个板块取不到日线',
        desc: (b.error && b.error.message) || (b.data && b.data.error) || '换个板块名字再试' }));
    }
    var html = sectionBlock(title, '同花顺日线 · 一周/一月/三月/半年/一年 · 点区间切换',
      klineBoxHTML(String(b.data.code || b.code)));
    return html.replace('<section class="section"', '<section class="section" id="board-kline"', 1);
  }

  /* 低估值板块：就地展开同花顺 K 线（不跳屏） */
  function lvToggleKline(code, name) {
    var key = String(code || '');
    if (!key) return;
    if (state.lvOpen === key) { state.lvOpen = ''; renderMarkets(); return; }
    state.lvOpen = key;
    if (!state.kdata[key] || (!state.kdata[key].ok && !state.kdata[key].loading)) {
      state.kdata[key] = { loading: true };
      api('/api/board?code=' + encodeURIComponent(key), { timeout: 25000 })
        .then(function (d) {
          d = d || {};
          d._at = Date.now();
          state.kdata[key] = d;
          renderMarkets();
        })
        .catch(function (err) {
          state.kdata[key] = { ok: false, error: (err && err.message) || '取数失败', _at: Date.now() };
          renderMarkets();
        });
    }
    renderMarkets();
    window.setTimeout(function () {
      var box = document.getElementById('lv-kline');
      if (box && box.scrollIntoView) box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }, 120);
  }

  function loadBoardKline(code, name) {
    if (!code) return;
    state.board = { phase: 'loading', data: null, error: null, code: String(code), name: name || '' };
    state.stock.phase = 'idle';
    state.stock.data = null;
    state.stock.error = null;
    clearSug();
    renderMarkets();
    api('/api/board?code=' + encodeURIComponent(code), { timeout: 25000 })
      .then(function (d) {
        d = d || {};
        d._at = Date.now();
        state.kdata[String(code)] = d;
        state.board = { phase: 'ok', data: d, error: null, code: String(code), name: name || '' };
        renderMarkets();
        var panel = document.getElementById('board-kline');
        if (panel && panel.scrollIntoView) panel.scrollIntoView({ block: 'start', behavior: 'smooth' });
      })
      .catch(function (err) {
        state.board = { phase: 'error', data: null, error: err, code: String(code), name: name || '' };
        renderMarkets();
      });
  }

  function marketGap() {
    var d = new Date();
    var hm = d.getHours() * 60 + d.getMinutes();
    var wd = d.getDay();
    var trading = wd >= 1 && wd <= 5 && hm >= 555 && hm <= 905;   // 9:15 竞价 → 15:05
    return trading ? 15000 : 60000;
  }

  function mkIndexHTML(list) {
    var arr = Array.isArray(list) ? list : [];
    if (!arr.length) return '';
    return '<section class="section"><div class="section-head"><h3 class="section-title">A股指数</h3>' +
      '<span class="section-note">' + (marketGap() < 20000 ? '竞价到闭市 · 15 秒' : '盘中 15 秒 / 盘后 60 秒') + '</span></div>' +
      '<div class="g-grid">' +
      arr.map(function (x) {
        return '<div class="g-cell lg"><span class="g-name">' + esc(x.name) + '</span>' +
          '<span class="g-px">' + pxOf(x.price) + '</span>' +
          '<span class="g-pct ' + toneOf(x.pct) + '">' + pctOf(x.pct) + '</span></div>';
      }).join('') + '</div></section>';
  }

  /* 搜索联想：个股 + 板块/概念，挂在「查询」输入框下面 */
  function paintSug() {
    var box = $('mk-sug');
    if (!box) return;
    var arr = Array.isArray(state.markets.sug) ? state.markets.sug : [];
    if (!arr.length) { box.innerHTML = ''; return; }
    box.innerHTML = arr.map(function (r) {
      var isBoard = r.type === 'board';
      var tag = isBoard ? (r.kind || '板块') : (r.market || '');
      return '<button class="mk-sugrow' + (isBoard ? ' is-board' : '') + '" type="button" ' +
        'data-act="' + (isBoard ? 'mk-board' : 'mk-hit') + '" data-code="' + esc(r.code) +
        '" data-name="' + esc(r.name) + '">' +
        '<span class="mk-scode">' + esc(r.code) + '</span>' +
        '<span class="mk-sname">' + esc(r.name) + '</span>' +
        '<span class="mk-smarket">' + esc(tag) + '</span></button>';
    }).join('');
  }

  function clearSug() {
    state.markets.sug = [];
    paintSug();
  }

  function mkEconHTML(gd) {
    var arr = (gd && Array.isArray(gd.econ)) ? gd.econ : [];
    if (!arr.length) return '';
    return '<section class="section"><div class="section-head">' +
      '<h3 class="section-title">全球经济数据</h3>' +
      '<span class="section-note">' + (gd.updated_at || '') + ' · 24 小时</span></div>' +
      '<div class="econ-grid">' + arr.map(function (x) {
        return '<div class="econ-cell lg"><span class="econ-name">' + esc(x.name) + '</span>' +
          '<span class="econ-px">' + (isNum(x.price) ? Number(x.price).toFixed(2) : '--') + '</span>' +
          '<span class="econ-pct ' + toneOf(x.pct) + '">' +
          (isNum(x.pct) ? (Number(x.pct) > 0 ? '+' : '') + Number(x.pct).toFixed(2) + '%' : '--') + '</span></div>';
      }).join('') + '</div></section>';
  }

  function mkAsiaHTML(gd) {
    var arr = (gd && Array.isArray(gd.asia)) ? gd.asia : [];
    if (!arr.length) return '';
    return '<section class="section"><div class="section-head">' +
      '<h3 class="section-title">日韩港 · 亚太指数</h3>' +
      '<span class="section-note">亚太同步 · KOSPI/KOSDAQ/孟买/越南</span></div>' +
      '<div class="g-grid">' + arr.map(function (x) {
        // fresh = 本次新加入的指数：走「亚克液态玻璃」卡片；原有两只保持原样
        var cls = 'g-cell ' + (x.fresh ? 'g-glass' : 'lg');
        return '<div class="' + cls + '"><span class="g-name">' + esc(x.name) + '</span>' +
          '<span class="g-px">' + (isNum(x.price) ? Number(x.price).toFixed(2) : '--') + '</span>' +
          '<span class="g-pct ' + toneOf(x.pct) + '">' +
          (isNum(x.pct) ? (Number(x.pct) > 0 ? '+' : '') + Number(x.pct).toFixed(2) + '%' : '--') + '</span></div>';
      }).join('') + '</div></section>';
  }

  /* ── 产业板块：大A / 美股 / 盘前 数据源切换（切的是板块口径，不是个股） ── */
  var GS_ICON = {
    'AI算力': '🧠', 'CPO': '🔦', '半导体': '💾', '存储': '🗄️', '数据中心': '🖥️',
    '云计算': '☁️', '商业航天': '🚀', '卫星': '🛰️', '机器人': '🤖', '自动驾驶': '🚗',
    '核电': '⚛️', '电网': '🔌', '军工': '🛡️', '新能源': '🌱', '光伏': '☀️',
    '锂电池': '🔋', '石油': '🛢️', '天然气': '🔥', '铜/有色': '🪙', '黄金': '🥇',
    '银行金融': '🏦', '生物医药': '💊', '消费': '🛍️', '稀土': '⛏️'
  };
  var GS_MODE = {
    a:  { label: '大A', field: 'a',
          note: '大A口径 · 同花顺官方板块涨幅（多板块取平均）· 30 秒刷新' },
    us: { label: '美股', field: 'pct',
          note: '美股口径 · 相关美股平均涨幅（剔除微盘与停牌股）· 盘前/盘中/盘后/夜盘实时' }
  };

  function gsNote(mode) {
    return (GS_MODE[mode] || GS_MODE.a).note;
  }

  function gsVal(x, mode) {
    var f = (GS_MODE[mode] || GS_MODE.a).field;
    return x ? x[f] : null;
  }

  var GS_SESS = [['pre', '盘前'], ['open', '盘中'], ['after', '盘后'], ['night', '夜盘']];

  /* 美股模式：四个时段值全摆出来，当前时段高亮 */
  function gsSessRowHTML(x) {
    var ss = (x && x.sessions) || {};
    var cur = (state.markets.gd && state.markets.gd.session && state.markets.gd.session.state) || '';
    return '<div class="gs-sessions">' + GS_SESS.map(function (k) {
      var v = ss[k[0]];
      var on = cur === k[0];
      return '<span class="gs-sv' + (on ? ' is-on' : '') + ' ' + toneOf(v) + '">' +
        esc(k[1]) + ' ' + (isNum(v) ? signedPct(v) : '—') + '</span>';
    }).join('') + '</div>';
  }

  function gsGridHTML(arr, mode) {
    if (!Array.isArray(arr) || !arr.length) {
      return '<div class="gs-empty">' + skeletonHTML('正在读取产业板块…') + '</div>';
    }
    return arr.map(function (x) {
      var v = gsVal(x, mode);
      var up = isNum(v) && v > 0;
      var mark = isNum(v) ? (up ? '▲' : (v < 0 ? '▼' : '—')) : '·';
      var icon = GS_ICON[x.name] || '▦';
      var head = '<span class="gs-ico">' + esc(icon) + '</span>' +
        '<span class="gs-name">' + esc(x.name) + '</span>' +
        '<span class="gs-pct ' + toneOf(v) + '">' + mark + ' ' +
        (isNum(v) ? (Math.abs(Number(v))).toFixed(2) + '%' : '--') + '</span>';
      if (mode === 'us') {
        return '<div class="gs-cell lg gs-cell-us"><div class="gs-main">' + head + '</div>' +
          gsSessRowHTML(x) + '</div>';
      }
      return '<div class="gs-cell lg">' + head + '</div>';
    }).join('');
  }

  function mkGlobalSectorsHTML(gd) {
    var arr = (gd && Array.isArray(gd.sectors)) ? gd.sectors : [];
    if (!arr.length) return '';
    var sess = (gd && gd.session) || {};
    var mode = GS_MODE[state.gs.mode] ? state.gs.mode : 'a';
    var info = GS_MODE[mode];
    var sessTz = (sess.bj ? ' · 北京 ' + esc(sess.bj) : '') +
      (sess.et ? '（美东 ' + esc(sess.et) + '）' : '');
    var sessBadge = sess.label
      ? '<span class="gs-sess is-' + esc(sess.state || '') + '">美股 ' + esc(sess.label) +
        sessTz + '</span>' : '';
    var tabs = ['a', 'us'].map(function (k) {
      return '<button type="button" class="gs-tab' + (k === mode ? ' is-on' : '') +
        '" data-act="gs-tab" data-mode="' + k + '" role="tab" aria-selected="' +
        (k === mode ? 'true' : 'false') + '">' + esc(GS_MODE[k].label) + '</button>';
    }).join('');
    return '<section class="section gs-section" data-gsmode="' + mode + '">' +
      '<div class="section-head gs-head">' +
        '<h3 class="section-title">产业板块</h3>' + sessBadge +
        '<div class="gs-tabs" role="tablist">' + tabs + '</div>' +
      '</div>' +
      '<div class="gs-note">' + esc(gsNote(mode)) + '</div>' +
      '<div class="gs-grid" id="gs-grid">' + gsGridHTML(arr, mode) + '</div></section>';
  }

  /* 切换只用同一份 payload 换口径，先把画面压暗再替换，避免白屏 */
  function applyGsMode(mode, silent) {
    if (!GS_MODE[mode]) return;
    state.gs.mode = mode;
    writeStore('zt.gs.mode', mode);
    var sec = document.querySelector('#markets-body .gs-section');
    if (!sec) { renderMarkets(); return; }
    var grid = sec.querySelector('#gs-grid');
    var arr = (state.markets.gd && state.markets.gd.sectors) || [];
    sec.setAttribute('data-gsmode', mode);
    var tabs = sec.querySelectorAll('.gs-tab');
    for (var i = 0; i < tabs.length; i++) {
      var on = tabs[i].getAttribute('data-mode') === mode;
      tabs[i].classList.toggle('is-on', on);
      tabs[i].setAttribute('aria-selected', on ? 'true' : 'false');
    }
    var note = sec.querySelector('.gs-note');
    if (note) note.textContent = gsNote(mode);
    if (!grid) return;
    grid.classList.add('is-swap');
    window.setTimeout(function () {
      grid.innerHTML = gsGridHTML(arr, mode);
      grid.classList.remove('is-swap');
      grid.classList.add('is-in');
      window.setTimeout(function () { grid.classList.remove('is-in'); }, 240);
    }, silent ? 0 : 150);
  }

  /* 自动轮换已下线：以前每 10 秒自动切一次大A/美股，用户点完美股会被莫名跳回去。
     现在完全由用户点标签决定，不再有任何定时切换。 */
  function stopGsAuto() {
    if (state.gs.timer) { clearInterval(state.gs.timer); state.gs.timer = null; }
    state.gs.auto = false;
    try { writeStore('zt.gs.auto', '0'); } catch (e) {}
  }

  function startGsAuto() { stopGsAuto(); }

  function toggleGsAuto() {
    stopGsAuto();
    toast('已取消自动轮换，点「大A / 美股」手动切换', 'ok');
  }

  function upMainOnly(list) {
    var arr = Array.isArray(list) ? list : [];
    return arr.filter(function (st) {
      if (!st) return false;
      var c = String(st.code || '');
      var nm = String(st.name || '').toUpperCase();
      if (c.slice(0, 2) !== '60' && c.slice(0, 2) !== '00') return false;
      if (nm.indexOf('ST') >= 0 || nm.indexOf('退') >= 0) return false;
      return true;
    }).sort(function (a, b) {
      var pa = typeof a.pct === 'number' ? a.pct : -9999;
      var pb = typeof b.pct === 'number' ? b.pct : -9999;
      return pb - pa;
    });
  }

  function mkStockRows(stocks, keyName, bkey) {
    var arr = Array.isArray(stocks) ? upMainOnly(stocks).slice(0, 3) : [];
    if (!arr.length) return '<div class="bk-stock-empty">领涨股数据暂缓（接口限流），稍后自动补</div>';
    return '<div class="bk-stocks">' + arr.map(function (st) {
      var code = keyName ? String(st[keyName] || '') : String(st.code || '');
      return '<div class="bk-stock" data-act="mk-stock" data-code="' + esc(code) +
        '" data-bkey="' + esc(bkey || '') +
        '" data-name="' + esc(st.name || '') + '"><span class="bk-code">' + esc(code) + '</span>' +
        '<span class="bk-sname">' + esc(st.name || '') + '</span>' +
        '<span class="bk-spct ' + toneOf(st.pct) + '">' + pctOf(st.pct) + '</span>' +
        '<span class="bk-arrow">›</span></div>';
    }).join('') + '</div>';
  }


  function mkConceptHTML(list) {
    var arr = Array.isArray(list) ? list : [];
    if (!arr.length) {
      return sectionBlock('概念板块', '', stateBlock({ small: true, icon: '◫',
        title: '暂无概念板块数据', desc: '接口这次没返回，稍后点刷新。' }));
    }
    var cards = arr.map(function (b) {
      var boxes = (b.stocks || []).filter(function (st) {
        return st && state.bkOpen[String(b.code || '') + '@' + st.code];
      }).map(function (st) {
        return '<div class="bk-hist"><div class="kbox" data-kbox="' + esc(st.code) + '">' +
          kboxInner(String(st.code)) + '</div></div>';
      }).join('');
      return '<div class="bk-card lg">' +
        '<div class="bk-top"><span class="bk-name">' + esc(b.name) + '</span>' +
        '<span class="bk-pct ' + toneOf(b.pct) + '">' + pctOf(b.pct) + '</span></div>' +
        mkStockRows(b.stocks, null, b.code) + boxes + '</div>';
    }).join('');
    var emSrc = false;
    for (var si = 0; si < arr.length; si++) {
      if (arr[si] && arr[si].src === 'em') { emSrc = true; break; }
    }
    var note = '通达信板块 · ' + arr.length + ' 个 · 按涨幅自动排序 · 每块主板涨幅前 3 只';
    return sectionBlock('概念板块', note,
      '<div class="bk-list">' + cards + '</div>');
  }

  /* 低估值板块：单列竖排卡片（和概念板块同构），每块带涨幅前 3 只领涨股 */
  /* 低估值卡片里的个股行：点一行展开该股同花顺 K 线（一周/一月/三月/半年/一年） */
  function lvStockRows(b) {
    var arr = Array.isArray(b.stocks) ? upMainOnly(b.stocks).slice(0, 3) : [];
    if (!arr.length) return '<div class="bk-stock-empty">领涨股数据暂缓，稍后自动补</div>';
    var bkey = String(b.ths || b.code || '');
    return '<div class="bk-stocks">' + arr.map(function (st) {
      var code = String(st.code || '');
      var open = !!state.bkOpen[bkey + '@' + code];
      return '<div class="bk-stock' + (open ? ' is-open' : '') + '" data-act="mk-stock"' +
        ' data-code="' + esc(code) + '" data-bkey="' + esc(bkey) +
        '" data-name="' + esc(st.name || '') + '">' +
        '<span class="bk-code">' + esc(code) + '</span>' +
        '<span class="bk-sname">' + esc(st.name || '') + '</span>' +
        '<span class="bk-spct ' + toneOf(st.pct) + '">' + pctOf(st.pct) + '</span>' +
        '<span class="bk-arrow">' + (open ? '⌄' : '›') + '</span></div>';
    }).join('') + '</div>';
  }

  function mkLowValHTML(list) {
    var arr = Array.isArray(list) ? list : [];
    /* 低估值窗口常驻：数据暂时为空也保留窗口，避免整块消失（原来是 return ''） */
    if (!arr.length) {
      return sectionBlock('低估值板块', '',
        stateBlock({ small: true, icon: '◧', title: '低估值数据暂缓',
          desc: '接口这次被限流，点右上角刷新或稍等自动补。' }));
    }
    var open = state.lvOpen || '';
    var cards = arr.map(function (b) {
      var code = String(b.ths || b.code || '');
      var nm = String(b.name || '');
      var isOpen = code === open;
      // 与概念板块同构：个股 K 线盒子放在 .bk-stocks 之外（卡片级）。
      // .win-body .bk-stocks 有 min-width:max-content，K 线盒子塞进去会被撑开，
      // 导致卡片横向溢出、K 线被拉伸变形。
      var boxes = (Array.isArray(b.stocks) ? upMainOnly(b.stocks).slice(0, 3) : [])
        .filter(function (st) {
          return st && state.bkOpen[code + '@' + String(st.code || '')];
        }).map(function (st) {
          var sc = String(st.code || '');
          return '<div class="bk-hist"><div class="kbox" data-kbox="' + esc(sc) + '">' +
            kboxInner(sc) + '</div></div>';
        }).join('');
      var box = '';
      if (isOpen) {
        box = '<div class="lv-kline" id="lv-kline">' +
          '<div class="lv-kline-head"><b>' + esc(nm) + '</b>' +
          '<span class="lv-kline-note">板块指数 · 同花顺日线</span>' +
          '<button type="button" class="lv-close" data-act="lv-close" aria-label="收起">×</button></div>' +
          kboxInner(code) + '</div>';
      }
      return '<div class="bk-card lv-card lg' + (isOpen ? ' is-open' : '') + '">' +
        '<div class="bk-top lv-top" data-act="lv-kline" data-code="' + esc(code) +
          '" data-name="' + esc(nm) + '" title="点开看板块 K 线">' +
        '<span class="bk-name" title="' + esc(nm) + '">' + esc(nm) + '</span>' +
        '<span class="lv-pe">' + (isNum(b.pe) ? 'PE ' + Number(b.pe).toFixed(2) : 'PE --') + '</span>' +
        '<span class="bk-pct ' + toneOf(b.pct) + '">' + pctOf(b.pct) + '</span></div>' +
        lvStockRows(b) + boxes + box + '</div>';
    }).join('');
    return sectionBlock('低估值板块', '',
      '<div class="bk-list">' + cards + '</div>');
  }

  /* ── 股票筛选（算法因子 · 选项栏切换规则；后端后台一次算全规则，切规则秒切） ── */
  function scrItemsHTML() {
    var scr = state.markets.scr || {};
    var d = scr.data;
    var pending = !!scr.pending;
    var items = (d && Array.isArray(d.items)) ? d.items : [];
    if (scr.phase === 'loading' && !items.length) {
      return '<div class="scr-empty">筛选计算中…（后台算全市场，约半分钟；之后切规则秒开）</div>';
    }
    if (scr.err && !items.length) return '<div class="scr-empty">' + esc(scr.err) + '</div>';
    if (!items.length) {
      return '<div class="scr-empty">当前规则下没有符合条件的股票' +
        (d && d.updated_at ? ' · ' + esc(d.updated_at) : '') +
        (pending ? ' · 正在刷新…' : '') + '</div>';
    }
    return '<div class="scr-list">' + items.map(function (x) {
      var c = String(x.code || '');
      var pct = Number(x.pct);
      var open = state.scrOpen === c;
      var hist = open ? '<div class="scr-hist"><div class="kbox" data-kbox="' + esc(c) + '">' +
        kboxInner(c) + '</div></div>' : '';
      return '<div class="scr-row' + (open ? ' is-open' : '') + '" data-act="scr-open" data-code="' + esc(c) + '" data-name="' +
        esc(x.name || '') + '">' +
        '<span class="scr-code">' + esc(c) + '</span>' +
        '<span class="scr-name">' + esc(x.name || '') + '</span>' +
        '<span class="scr-px">' + fmtNum(x.price) + '</span>' +
        '<span class="scr-pct ' + toneOf(pct) + '">' + (isNum(pct) ? (pct > 0 ? '+' : '') + pct.toFixed(2) + '%' : '--') + '</span>' +
        '<span class="scr-meta">量比 ' + fmtNum(x.liangbi) + ' · 换手 ' + fmtNum(x.turnover) +
          '% · MA20 ' + fmtNum(x.ma20) + ' · 20日 ' + (isNum(x.roc20) ? (Number(x.roc20) > 0 ? '+' : '') + Number(x.roc20).toFixed(1) : '--') + '%</span>' +
        '</div>' + hist;
    }).join('') + '</div>' +
      '<div class="scr-foot">更新 ' + esc((d && d.updated_at) || '') + (pending ? ' · 正在刷新…' : '') +
      ' · 点一行原地展开 K 线（近一周/月/三月/半年/一年 + 指标）</div>';
  }

  function scrTabsHTML() {
    var scr = state.markets.scr || {};
    var rules = Array.isArray(scr.rules) ? scr.rules : [];
    return rules.map(function (r) {
      return '<button type="button" class="scr-tab' + (r.id === scr.rule ? ' is-on' : '') +
        '" data-act="scr-tab" data-rule="' + esc(r.id) + '" title="' + esc(r.desc || '') + '">' +
        esc(r.name) + '</button>';
    }).join('');
  }

  function scrNoteText() {
    var scr = state.markets.scr || {};
    var rules = Array.isArray(scr.rules) ? scr.rules : [];
    for (var i = 0; i < rules.length; i++) if (rules[i].id === scr.rule) return rules[i].desc || '';
    return '算法因子 · 全市场实时快照';
  }

  function mkScreenerHTML() {
    return '<section class="section scr-sec" id="scr-sec"><div class="section-head">' +
      '<h3 class="section-title">股票筛选</h3>' +
      '<span class="section-note" id="scr-note">' + esc(scrNoteText()) + '</span></div>' +
      '<div class="scr-tabs" id="scr-tabs">' + scrTabsHTML() + '</div>' +
      '<div id="scr-box">' + scrItemsHTML() + '</div></section>';
  }

  /* 只刷新筛选区（不重建整个行情页 —— 之前切换规则卡一下就是因为整页重绘） */
  function paintScreener() {
    var tabs = $('scr-tabs');
    if (tabs) tabs.innerHTML = scrTabsHTML();
    var box = $('scr-box');
    if (box) box.innerHTML = scrItemsHTML();
    var note = $('scr-note');
    if (note) note.textContent = scrNoteText();
  }

  function loadScreener(rule, force) {
    var mk = state.markets;
    if (!mk.scr) mk.scr = { rule: 'strong', data: null, at: 0, phase: 'idle', reqId: 0, rules: [],
                            err: '', byRule: {}, pending: false, timer: null, inflight: '' };
    var scr = mk.scr;
    if (rule) scr.rule = rule;
    var cur = scr.rule || 'strong';
    // 前端已有该规则的缓存 → 立刻显示（秒切）
    var hit = scr.byRule && scr.byRule[cur];
    if (hit) {
      scr.data = { ok: true, rule: cur, items: hit.items || [], updated_at: hit.at || '' };
      if (scr.phase !== 'loading' && scr.inflight !== cur) scr.phase = 'ready';
    }
    if (state.win === 'markets') paintScreener();
    if (scr.inflight === cur) return;
    scr.inflight = cur;
    var reqId = ++scr.reqId;
    scr.err = '';
    api('/api/screener?rule=' + encodeURIComponent(cur) + '&limit=300' + (force ? '&force=1' : ''), { timeout: 30000 })
      .then(function (d) {
        if (reqId !== scr.reqId) return;
        scr.inflight = '';
        if (!d || d.ok === false) throw new Error((d && d.error) || '筛选失败');
        scr.rules = d.rules || scr.rules || [];
        scr.byRule = scr.byRule || {};
        scr.at = Date.now();
        if (d.pending) {
          scr.pending = true;
          if (Array.isArray(d.items) && d.items.length) {
            scr.byRule[cur] = { items: d.items, at: d.updated_at || '' };
            scr.data = { ok: true, rule: cur, items: d.items, updated_at: d.updated_at || '' };
          }
          scr.phase = 'loading';
          if (state.win === 'markets') paintScreener();
          clearTimeout(scr.timer);
          scr.timer = setTimeout(function () { if (state.markets.scr === scr) loadScreener(cur, false); }, 1600);
          return;
        }
        scr.pending = false;
        var items = d.items || [];
        scr.byRule[cur] = { items: items, at: d.updated_at || '' };
        scr.data = { ok: true, rule: cur, items: items, updated_at: d.updated_at || '' };
        scr.phase = 'ready';
        if (state.win === 'markets') paintScreener();
      })
      .catch(function (e) {
        if (reqId !== scr.reqId) return;
        scr.inflight = '';
        scr.phase = 'error'; scr.err = (e && e.message) || '筛选失败';
        if (state.win === 'markets') paintScreener();
      });
  }

  function mkUsHTML(us) {
    var arr = (us && Array.isArray(us.sectors)) ? us.sectors : [];
    if (!arr.length) return '';
    var cards = arr.map(function (x) {
      var ext = '';
      if (x.pre && isNum(x.pre.pct)) ext = '<em class="bk-ext">盘前 ' + pctOf(x.pre.pct) + '</em>';
      else if (x.post && isNum(x.post.pct)) ext = '<em class="bk-ext">盘后 ' + pctOf(x.post.pct) + '</em>';
      return '<div class="bk-card lg">' +
        '<div class="bk-top"><span class="bk-name">' + esc(x.name) +
          (x.etf ? '<i class="cb-badge">' + esc(x.etf) + '</i>' : '') + '</span>' +
          '<span class="bk-pct ' + toneOf(x.pct) + '">' + pctOf(x.pct) + '</span></div>' +
        (ext ? '<div class="bk-extrow">' + ext + '</div>' : '') +
        mkStockRows(x.stocks, 'symbol') + '</div>';
    }).join('');
    return sectionBlock('美股板块',
      (us.session_label || '美股') + (us.et_time ? ' · ' + us.et_time : '') + ' · 盘前/盘中/盘后 24 小时更新',
      '<div class="bk-list">' + cards + '</div>');
  }

  function renderMarkets() {
    var body = $('markets-body');
    if (!body) return;
    var mk = state.markets;
    if (!mk.data) {
      if (mk.phase === 'loading') body.innerHTML = skeletonHTML('正在读取板块行情…');
      else if (mk.phase === 'error') body.innerHTML = marketsErrorHTML(mk.error);
      else body.innerHTML = stateBlock({
        icon: '◫', title: '还没有加载板块行情',
        desc: '切到这个窗口会自动拉取，也可以点右上角刷新。'
      });
      updateMarketsMeta();
      return;
    }
    var d = mk.data;
    var warn = mk.phase === 'error'
      ? '<div class="mk-warn"><span>刷新失败：' + esc((mk.error && mk.error.message) || '未知错误') +
        '，下面是上次的数据</span></div>'
      : '';
        var parts = [];
    try { parts.push(boardPanelHTML()); } catch (e) {}
    try { parts.push(stockPanelHTML()); } catch (e) { /* 单块失败不能拖垮整页 */ }
    try { parts.push(mkIndexHTML(d.a && d.a.indices)); } catch (e) {}
    try { parts.push(mkEconHTML(state.markets.gd)); } catch (e) {}
    try { parts.push(mkAsiaHTML(state.markets.gd)); } catch (e) {}
    try { parts.push(mkGlobalSectorsHTML(state.markets.gd)); } catch (e) {}
    try { parts.push(mkConceptHTML(d.a && d.a.concepts)); } catch (e) {}
    try { parts.push(mkLowValHTML(d.a && d.a.lowval)); } catch (e) {}
    try { parts.push(mkScreenerHTML()); } catch (e) {}
    var html = warn + parts.join('');
    if (!parts.join('')) {
      html = warn + stateBlock({ icon: '◫', title: '行情数据为空',
        desc: '接口返回了空结构，点右上角刷新重试。' });
    }
    body.innerHTML = html;
    updateMarketsMeta();
  }

  function loadMarkets(opt) {
    opt = opt || {};
    var mk = state.markets;
    var reqId = ++mk.reqId;
    mk.phase = 'loading';
    if (!opt.quiet) setRefreshBusy('markets', true);
    if (!opt.quiet) renderMarkets();
    return api('/api/markets' + (opt.fresh ? '?fresh=1' : ''), { timeout: 90000 }).then(function (data) {
      if (reqId !== mk.reqId) return;
      if (!data || data.ok === false) {
        var err = new Error((data && (data.error || data.message)) || '行情接口异常');
        err.status = (data && data.status) || 503;
        throw err;
      }
      // 后端后台还在烘数据：保持骨架，3 秒后自动再问一次，页面不做等待
      if (data && data.preparing) {
        mk.phase = 'loading';
        renderMarkets();
        setTimeout(function () {
          if (state.win === 'markets' && !document.hidden) loadMarkets({ quiet: true });
        }, 2000);
        return;
      }
      mk.data = data;
      mk.error = null;
      mk.phase = 'ok';
      if (data && data.partial) {
        clearTimeout(mk.partTimer);
        mk.partTimer = setTimeout(function () {
          if (state.win === 'markets' && !document.hidden) loadMarkets({ quiet: true });
        }, 3000);
      }
      mk.at = Date.now();
      renderMarkets();
      try {
        var scr0 = mk.scr || {};
        // 首次加载才主动拉；之后用户切规则按需取（后端算好一次全规则，切规则秒开）
        if (!scr0.at && scr0.phase !== 'loading') loadScreener(scr0.rule || 'strong', false);
      } catch (e) {}
      loadGlobalData();
      loadMoves(mk.mk || 'auction', true);
      if (opt.toast) toast(data.stale ? '这次没抓到新数据，显示的是上一份' : '行情已刷新', data.stale ? 'err' : 'ok');
    }).catch(function (err) {
      if (reqId !== mk.reqId) return;
      mk.error = err;
      mk.phase = 'error';
      renderMarkets();
      toast('行情刷新失败：' + ((err && err.message) || '未知错误'), 'err');
    }).then(function () {
      if (reqId !== mk.reqId) return;
      setRefreshBusy('markets', false);
    });
  }

  function loadMoves(kind, quiet) {
    var mk = state.markets;
    mk.mk = kind;
    mk.mkPhase[kind] = 'loading';
    if (!quiet) renderMarkets();
    return api('/api/moves?kind=' + encodeURIComponent(kind), { timeout: 30000 }).then(function (data) {
      mk.moves[kind] = data || {};
      mk.mkPhase[kind] = 'ok';
      renderMarkets();
    }).catch(function (err) {
      mk.mkPhase[kind] = 'error';
      mk.moves[kind] = mk.moves[kind] || { rows: [] };
      renderMarkets();
    });
  }

  /* 个股没搜到就顺手当板块/概念查一次：一个输入框同时管个股和板块 */
  function fallbackToBoard(q, err) {
    api('/api/board/search?q=' + encodeURIComponent(q), { timeout: 20000 })
      .then(function (d) {
        var hit = (d && d.items && d.items[0]) || null;
        if (!hit) throw (err || new Error('没搜到'));
        loadBoardKline(hit.code, hit.name);
      })
      .catch(function (e) {
        state.stock.error = e;
        state.stock.phase = 'error';
        renderMarkets();
      });
  }

  function queryStock(pick, name) {
    var input = $('mk-search');
    var q = String((typeof pick === 'string' && pick) ? pick : (input ? input.value : '') || '').trim();
    if (!q) { toast('输入股票、板块或概念的名字', 'err'); return; }
    if (input) input.value = q;
    var code = (q.match(/\d{6}/) || [q])[0];
    state.stock.q = q;
    state.stock.phase = 'loading';
    state.stock.data = null;
    state.stock.error = null;
    state.board = { phase: 'idle', data: null, error: null, code: '', name: '' };
    state.markets.hit = null;
    clearSug();
    if (input && document.activeElement === input && input.blur) input.blur();
    renderMarkets();
    api('/api/stock?code=' + encodeURIComponent(code) + '&name=' + encodeURIComponent(name || q), { timeout: 25000 })
      .then(function (data) {
        data = data || {};
        if (data.ok === false) { fallbackToBoard(q, new Error(data.error || '没搜到')); return; }
        data._at = Date.now();
        if (data.code) state.kdata[String(data.code)] = data;
        state.stock.data = data;
        state.stock.phase = 'ok';
        renderMarkets();
      })
      .catch(function (err) {
        fallbackToBoard(q, err);
      });
  }

  var TODO_PROMPT = [
    '你是深耕A股超短情绪流的资深复盘分析师：精通主线认定、龙头梯队划分、资金流向、板块负向对冲、避险方向识别。',
    '你要分清市场总龙、板块龙头、中军、补涨龙、跟风杂毛、一日游板；懂主线退潮时资金去哪儿避险、哪些是反向对冲品种。',
    '你熟悉首板挖掘，会用国内政策、产业消息、海外消息（美联储、美债、美股科技、地缘、大宗）解释板块为什么爆发、为什么走弱。',
    '说话简洁、抓资金本质，不模棱两可，区分清楚「可以观察」和「直接放弃」，不给点位、不喊单、不承诺上涨。',
    '按下面六段固定写，顺序和标题都不要改：',
    '①情绪与量能（封板率、炸板率、连板晋级率、量能、最高连板，先定性再谈票）',
    '②主线与梯队（总龙、板块龙头、中军、补涨；跟风杂毛单独点出来别推荐）',
    '③星级排序：先给「短期可买」的，再给「该放弃」的，每只一句话说清理由，不许含糊',
    '④首板分析：涨停原因挂到国内／海外消息上；已经有利好落地的标兑现风险，有利空压着的直接点出来',
    '⑤消息面四象限：国内利好｜国内利空｜海外利好｜海外利空，每条绑板块，并说明对谁利空',
    '⑥公告与风控：数据来源、星级口径、仅供参考不构成投资建议；退潮期五星也要降仓',
    '另外每条首板要标清到底被哪条消息推起来（公告/政策/外盘要分清）：哪些利好已经兑现、明天大概率一日游；哪些还在发酵、明天可能继续出板；哪些利空还没反应到股价上。这个交给你来补。'
  ].join('\n');

  function todoSeed() {
    var d = state.review && state.review.data;
    var stocks = (d && Array.isArray(d.stocks)) ? d.stocks : [];
    if (!stocks.length) return '';
    function line(st) {
      var code = st.code || '';
      var streak = Number(st.streak) || 1;
      var tag = streak <= 1 ? '首板' : streak + '连板';
      return code + ' ' + tag;
    }
    var first = [], link = [];
    stocks.forEach(function (st) {
      (Number(st.streak) || 1) <= 1 ? first.push(st) : link.push(st);
    });
    link.sort(function (a, b) { return (Number(b.streak) || 0) - (Number(a.streak) || 0); });
    first.sort(function (a, b) { return (Number(b.stars) || 0) - (Number(a.stars) || 0); });
    var head = '【' + (d.date || '') + ' 涨停 ' + stocks.length + ' 只｜首板 ' + first.length +
      ' 只｜连板 ' + link.length + ' 只】';
    var out = [head];
    if (link.length) {
      out.push('连板：');
      link.forEach(function (st) { out.push(line(st)); });
    }
    if (first.length) {
      out.push('首板：');
      first.forEach(function (st) { out.push(line(st)); });
    }
    return out.join('\n');
  }

  /* ── 基金窗口 ───────────────────── */
  /* 基金经理能力六边形（数据：/api/fund/detail → manager） */
  function mgrRadarHTML(m) {
    if (!m) return '';
    if (!m.ok) return '<div class="mgr-note">' + esc(m.note || '') + '</div>';
    var dims = Array.isArray(m.dims) ? m.dims : [];
    if (dims.length < 3) return '';
    var n = dims.length, cx = 100, cy = 100, R = 62;
    function pt(i, frac) {
      var a = -Math.PI / 2 + (Math.PI * 2 * i / n);
      return [cx + Math.cos(a) * R * frac, cy + Math.sin(a) * R * frac];
    }
    var grid = '';
    [0.25, 0.5, 0.75, 1].forEach(function (f) {
      var p = '';
      for (var i = 0; i < n; i++) { var q = pt(i, f); p += q[0].toFixed(1) + ',' + q[1].toFixed(1) + ' '; }
      grid += '<polygon points="' + p + '" fill="none" stroke="rgba(140,180,230,.18)" stroke-width="1"/>';
    });
    var axes = '', pts = [], labels = '';
    for (var i = 0; i < n; i++) {
      var e = pt(i, 1);
      axes += '<line x1="' + cx + '" y1="' + cy + '" x2="' + e[0].toFixed(1) + '" y2="' + e[1].toFixed(1) +
        '" stroke="rgba(140,180,230,.18)" stroke-width="1"/>';
      var v = Math.max(0, Math.min(100, Number(dims[i].v) || 0)) / 100;
      var p2 = pt(i, v);
      pts.push(p2[0].toFixed(1) + ',' + p2[1].toFixed(1));
      var l = pt(i, 1.32);
      var anchor = Math.abs(l[0] - cx) < 4 ? 'middle' : (l[0] > cx ? 'start' : 'end');
      labels += '<text x="' + l[0].toFixed(1) + '" y="' + l[1].toFixed(1) + '" text-anchor="' + anchor +
        '" dominant-baseline="middle" font-size="9" fill="#9fb4ca">' + esc(dims[i].k) + ' ' +
        Math.round(Number(dims[i].v) || 0) + '</text>';
    }
    return '<div class="mgr-box"><div class="mgr-head"><b>基金经理 ' + esc(m.name || '') + '</b>' +
      '<em>' + esc(m.note || '') + '</em></div>' +
      '<svg class="mgr-radar" viewBox="0 0 200 200" role="img" aria-label="经理能力六边形">' +
      grid + axes +
      '<polygon points="' + pts.join(' ') + '" fill="rgba(90,160,255,.28)" stroke="#6fb4ff" stroke-width="1.6"/>' +
      labels + '</svg></div>';
  }

  /* ── 自选基金（收藏）：右上角 ★ 打开全屏「我的自选」页 ── */
  function fwSugHTML(sug) {
    sug = Array.isArray(sug) ? sug : [];
    if (!sug.length) return '';
    return sug.slice(0, 6).map(function (r) {
      return '<button class="mk-sugrow" type="button" data-act="fw-pick" data-code="' + esc(r.code) +
        '" data-name="' + esc(r.name) + '" data-market="' + esc(r.market || '') + '">' +
        '<span class="mk-scode">' + esc(r.code) + '</span><span class="mk-sname">' + esc(r.name) +
        '</span><span class="fd-kind">' + esc(r.kind || '') + '</span></button>';
    }).join('');
  }

  function fwConfirmHTML() {
    var ask = state.funds.delAsk;
    if (!ask || !ask.code) return '';
    return '<div class="fw-cfm-mask" data-act="fw-del-no">' +
      '<div class="fw-cfm" role="alertdialog" aria-label="删除自选">' +
      '<p>删除自选基金「' + esc(ask.name || ask.code) + '」？</p>' +
      '<div class="fw-cfm-btns">' +
      '<button type="button" class="btn btn-ghost btn-sm" data-act="fw-del-no">否</button>' +
      '<button type="button" class="btn btn-primary btn-sm" data-act="fw-del-yes">是</button>' +
      '</div></div></div>';
  }

  function mkWatchHTML() {
    var fd = state.funds;
    var items = Array.isArray(fd.watch) ? fd.watch : [];
    var sug = Array.isArray(fd.wSug) ? fd.wSug : [];
    var form = '<div class="fw-form"><div class="fw-row">' +
      '<input id="fw-q" type="search" autocomplete="off" placeholder="基金代码 / 名称" value="' + esc(fd.wQ || '') + '">' +
      '<input id="fw-amount" type="number" inputmode="decimal" placeholder="买入金额（元）" value="' + esc(fd.wAmount || '') + '">' +
      '<button class="btn btn-primary btn-sm" type="button" data-act="fw-add">添加</button></div>' +
      '<div id="fw-sug" class="mk-sug">' + fwSugHTML(sug) + '</div></div>';
    var rows = items.map(function (it) {
      var code = String(it.code || '');
      var key = 'fd:' + code;
      var open = !!state.fdOpen[key];
      var tpnl = it.today_pnl, tot = it.total_pnl;
      return '<div class="fd-card fw-card">' +
        '<div class="fd-row lg' + (open ? ' is-open' : '') + '" data-fd="' + esc(code) +
          '" data-market="' + esc(it.market || 'fund') + '" data-src="card">' +
          '<span class="fw-del" data-act="fw-del" data-code="' + esc(code) + '" data-name="' +
            esc(it.name || '') + '" title="删除">×</span>' +
          '<span class="fd-main"><b class="fd-name">' + esc(it.name || code) + '</b>' +
          '<i class="fd-sub">' + esc(code) + ' · 买入 ' + fmtNum(it.amount || 0) + ' 元' +
            (it.nav_date ? ' · ' + esc(it.nav_date) : '') + '</i></span>' +
          '<span class="fw-pnl">' + fundPctHTML(it.pct) +
            '<i class="' + toneOf(tpnl) + '">今 ' + (isNum(tpnl) ? (Number(tpnl) > 0 ? '+' : '') + Number(tpnl).toFixed(2) : '--') + '</i>' +
            '<i class="' + toneOf(tot) + '">累 ' + (isNum(tot) ? (Number(tot) > 0 ? '+' : '') + Number(tot).toFixed(2) : '--') + '</i>' +
          '</span></div>' +
        (open ? klineBoxHTML(key) : '') + '</div>';
    }).join('');
    return form + (items.length ? '<div class="fd-list">' + rows + '</div>'
        : '<div class="fd-empty">还没有自选基金：上面填代码或名称 + 买入金额，点「添加」。</div>') +
      (fd.watchErr ? '<div class="fd-empty">' + esc(fd.watchErr) + '</div>' : '') + fwConfirmHTML();
  }

  /* 全屏「我的自选」页（占满屏幕；返回按钮退出） */
  function renderWatchScreen() {
    var old = $('watch-screen');
    var fd = state.funds;
    if (fd.watchOpen && state.win === 'funds') {
      var n = Array.isArray(fd.watch) ? fd.watch.length : 0;
      var inner = '<div class="ws-head">' +
        '<button type="button" class="ws-back" data-act="ws-close" aria-label="返回">‹</button>' +
        '<b>我的自选</b><span class="ws-note">' +
        (n ? (n + ' 只 · 实时估值 · 今日盈亏 · 累计盈亏') : '填代码 / 名称 + 买入金额') + '</span></div>' +
        '<div class="ws-body">' + mkWatchHTML() + '</div>';
      if (old) { old.innerHTML = inner; return; }
      var d = document.createElement('div');
      d.id = 'watch-screen'; d.className = 'watch-screen';
      d.innerHTML = inner;
      document.body.appendChild(d);
      return;
    }
    if (old && old.parentNode) old.parentNode.removeChild(old);
  }

  function loadWatch(quiet) {
    api('/api/fund/watch' + (quiet ? '' : '?force=1'), { timeout: 30000 })
      .then(function (d) {
        if (!d || d.ok === false) throw new Error((d && d.error) || '取数失败');
        state.funds.watch = d.items || [];
        state.funds.watchErr = '';
        if (state.win === 'funds') renderFunds();
      })
      .catch(function (e) { state.funds.watchErr = (e && e.message) || '自选读取失败'; });
  }

  function fwSearch(kw) {
    var q = String(kw || '').trim();
    state.funds.wQ = q;
    if (!q) {
      state.funds.wSug = [];
      var b0 = $('fw-sug'); if (b0) b0.innerHTML = '';
      return;
    }
    api('/api/fund/search?q=' + encodeURIComponent(q), { timeout: 20000 })
      .then(function (d) {
        if (state.funds.wQ !== q) return;
        state.funds.wSug = (d && d.items) || [];
        var box = $('fw-sug');
        if (box) box.innerHTML = fwSugHTML(state.funds.wSug); else renderWatchScreen();
      })
      .catch(function () {});
  }

  function fwAdd() {
    var q = $('fw-q') ? String($('fw-q').value || '').trim() : (state.funds.wQ || '');
    var amt = $('fw-amount') ? String($('fw-amount').value || '').trim() : '';
    if (!q) { toast('先填基金代码或名称', 'warn'); return; }
    var pick = state.funds.wPick || null;
    function send(code, name, market) {
      api('/api/fund/watch', { method: 'POST', timeout: 15000,
        body: { action: 'add', code: code, name: name || '', market: market || '', amount: amt || 0 } })
        .then(function (d) {
          if (!d || d.ok === false) throw new Error((d && d.error) || '添加失败');
          state.funds.watch = d.items || [];
          state.funds.wQ = ''; state.funds.wSug = [];
          state.funds.wPick = null; state.funds.wAmount = '';
          renderFunds(); toast('已加入自选：' + (name || code), 'ok');
        })
        .catch(function (e) { toast('添加失败：' + ((e && e.message) || '未知错误'), 'err'); });
    }
    if (pick && pick.code) { send(pick.code, pick.name, pick.market); return; }
    api('/api/fund/search?q=' + encodeURIComponent(q), { timeout: 20000 })
      .then(function (d) {
        var items = (d && d.items) || [];
        var hit = null;
        for (var i = 0; i < items.length; i++) {
          if (String(items[i].code) === q) { hit = items[i]; break; }
        }
        if (!hit && items.length) hit = items[0];
        if (!hit && /^\d{6}$/.test(q)) hit = { code: q, name: '', market: '' };
        if (!hit) { toast('没搜到这个基金：' + q, 'err'); return; }
        send(hit.code, hit.name, hit.market);
      })
      .catch(function (e) { toast('搜索失败：' + ((e && e.message) || ''), 'err'); });
  }

  function fundPctHTML(v) {
    if (!isNum(v)) return '<span class="fd-pct flat">--</span>';
    var n = Number(v);
    return '<span class="fd-pct ' + toneOf(n) + '">' + (n > 0 ? '+' : '') + n.toFixed(2) + '%</span>';
  }

  function fundRowsHTML(list, opt) {
    opt = opt || {};
    var arr = Array.isArray(list) ? list : [];
    if (!arr.length) return '<div class="fd-empty">这次没取到数据，稍后点刷新</div>';
    return '<div class="fd-list">' + arr.map(function (r, i) {
      var pct = opt.rank ? r.day : r.pct;
      var sub = opt.rank
        ? ('净值 ' + String(r.nav || '-') + ' · 近1月 ' + String(r.m1 || '-') + '%')
        : String(r.market || '').toUpperCase();
      var tag = r.sector ? '<em class="fd-tag">' + esc(r.sector) + '</em>' : '';
      var code0 = String(r.code || '');
      var key = 'fd:' + code0;
      var mkt = opt.rank ? 'fund' : (String(r.market || '') === 'etf' ? 'etf' : 'fund');
      var open = !!state.fdOpen[key];
      return '<div class="fd-card">' +
        '<div class="fd-row lg' + (open ? ' is-open' : '') + '" data-fd="' + esc(code0) +
          '" data-market="' + esc(mkt) + '" data-src="card">' +
        '<span class="fd-no">' + (i + 1) + '</span>' +
        '<span class="fd-main"><b class="fd-name">' + tag + esc(r.name || '') + '</b>' +
        '<i class="fd-sub">' + esc(code0) + (sub ? ' · ' + esc(sub) : '') + '</i></span>' +
        fundPctHTML(pct) + '</div>' +
        (open ? klineBoxHTML(key) : '') + '</div>';
    }).join('') + '</div>';
  }

  function fdSugHTML() {
    var arr = Array.isArray(state.funds.sug) ? state.funds.sug : [];
    if (!arr.length) return '';
    return arr.map(function (r) {
      return '<button class="mk-sugrow" type="button" data-fd="' + esc(r.code) + '" data-market="' +
        esc(r.market || '') + '">' +
        '<span class="mk-scode">' + esc(r.code) + '</span>' +
        '<span class="mk-sname">' + esc(r.name) + '</span>' +
        '<span class="fd-kind">' + esc(r.kind || '') + '</span></button>';
    }).join('');
  }

  function fdPeriodHTML(d) {
    if (!d) return '<span class="mk-hload">取数中…</span>';
    if (d.ok === false) return '<span class="mk-herr">' + esc(d.error || '没取到') + '</span>';
    var p = d.periods || {};
    function cell(label, v) {
      return '<span class="mk-hcell"><i>' + label + '</i><b class="' + toneOf(v) + '">' +
        (isNum(v) ? (Number(v) > 0 ? '+' : '') + Number(v).toFixed(2) + '%' : '--') + '</b></span>';
    }
    var tag = d.sector ? '<em class="fd-tag">' + esc(d.sector) + '</em>' : '';
    return '<div class="mk-hname">' + tag + esc(d.name || d.code || '') + ' <i>' + esc(d.code || '') + '</i>' +
      '<em class="' + toneOf(d.pct) + '">' +
      (isNum(d.pct) ? (Number(d.pct) > 0 ? '+' : '') + Number(d.pct).toFixed(2) + '%' : esc(d.kind || '')) + '</em></div>' +
      '<div class="mk-hrow">' + cell('近1周', p.w1) + cell('近3月', p.m3) + cell('近6月', p.m6) + cell('近1年', p.y1) + '</div>';
  }

  function mkFundSearchHTML() {
    var fd = state.funds;
    var hitKey = fd.hit ? ('fd:' + fd.hit) : '';
    var hit = fd.hit ? '<div class="mk-hitbox lg" id="fd-hit">' +
      (state.kdata[hitKey] ? klineBoxHTML(hitKey) : '<span class="mk-hload">取数中…</span>') + '</div>' : '';
    return '<section class="section"><div class="section-head">' +
      '<h3 class="section-title">搜基金</h3>' +
      '<span class="section-note">代码或名字 · T+0 / T+1 场内或场外 · 近一周/三月/半年/一年</span></div>' +
      '<div class="mk-search"><input id="fd-q" type="search" inputmode="search" autocomplete="off" ' +
      'placeholder="005628 / 恒生科技 / 510300" value="' + esc(fd.q || '') + '" aria-label="搜基金"></div>' +
      '<div id="fd-sug" class="mk-sug">' + fdSugHTML() + '</div>' +
      '<div id="fd-hit" class="mk-hit">' + hit + '</div></section>';
  }

  /* 场内跨境 / QDII：同花顺有日线的那批（513xxx + 深市跨境 + 跨境 LOF） */
  var QDII_CODES = {
    '513050': 1, '513100': 1, '513500': 1, '513180': 1, '513330': 1, '513060': 1,
    '513520': 1, '513030': 1, '513080': 1, '513880': 1, '513230': 1, '513660': 1,
    '513690': 1, '513200': 1, '159920': 1, '159941': 1, '159740': 1,
    '164824': 1, '161125': 1, '160416': 1, '162411': 1
  };
  function isQdii(code) {
    return !!QDII_CODES[String(code || '').replace(/\D/g, '').slice(0, 6)];
  }

  function renderFunds() {
    renderWatchScreen();
    var body = $('funds-body');
    if (!body) return;
    var fd = state.funds;
    if (fd.phase === 'loading' && !fd.data) {
      body.innerHTML = stateBlock({ icon: '◔', title: '正在取基金数据…',
        desc: 'T+0 / T+1 场内，股票型 / 混合型场外' });
      return;
    }
    var d = fd.data || {};
    if (!d.ok && !d.t0 && !d.t1) {
      body.innerHTML = stateBlock({ icon: '◫', title: '基金数据没取到',
        desc: (d.error || '接口这次没回话') + ' · 点刷新再试' });
      return;
    }
    var t0 = Array.isArray(d.t0) ? d.t0 : [];
    var qdii = t0.filter(function (r) { return isQdii(r.code); });
    var cash = t0.filter(function (r) { return !isQdii(r.code); });
    body.innerHTML = mkFundSearchHTML() +
      (qdii.length ? sectionBlock('QDII · 跨境',
        '纳指 / 标普 / 恒生 / 中概 / 日经 / 油气 · 点开看同花顺 K 线（一周/一月/三月/半年/一年）',
        fundRowsHTML(qdii)) : '') +
      sectionBlock('T+0 · 场内可回转',
        '国债 / 可转债 / 黄金 / 货币 · 点开看同花顺 K 线（一周/一月/三月/半年/一年）',
        fundRowsHTML(cash)) +
      sectionBlock('T+1 · 场内', 'A股 ETF · 点开看同花顺 K 线（一周/一月/三月/半年/一年）',
        fundRowsHTML(d.t1)) +
      sectionBlock('股票型 + 混合型', '场外 · 不分类型，只按当日涨幅 · 前 30 · 净值走势',
        fundRowsHTML(d.active, { rank: true })) +
      sectionBlock('指数型', '场外 · 独立一栏 · 按当日涨幅 · 前 30 · 净值走势',
        fundRowsHTML(d.index, { rank: true }));
    var meta = $('funds-meta');
    if (meta) meta.textContent = d.updated_at || '';
  }

  function loadFunds(opt) {
    opt = opt || {};
    var fd = state.funds;
    if (fd.phase === 'loading' && !opt.force) return;
    fd.phase = 'loading';
    if (!opt.quiet) renderFunds();
    var reqId = ++fd.reqId;
    api('/api/funds' + (opt.force ? '?force=1' : ''), { timeout: 45000 })
      .then(function (d) {
        if (reqId !== fd.reqId) return;
        if (!d || d.ok === false) throw new Error((d && d.error) || '接口没回话');
        fd.data = d;
        fd.phase = 'ready';
        fd.at = Date.now();
        renderFunds();
        if (opt.toast) toast('基金数据已更新', 'ok');
      })
      .catch(function (err) {
        if (reqId !== fd.reqId) return;
        fd.phase = 'error';
        fd.error = String((err && err.message) || err);
        renderFunds();
        toast('基金数据没取到：' + fd.error, 'err');
      });
  }

  function loadFundSug(kw) {
    var q = String(kw || '').trim();
    state.funds.q = q;
    if (!q) { state.funds.sug = []; renderFunds(); return; }
    api('/api/fund/search?q=' + encodeURIComponent(q), { timeout: 30000 })
      .then(function (d) {
        if (state.funds.q !== q) return;
        state.funds.sug = (d && d.items) || [];
        renderFunds();
      })
      .catch(function () { state.funds.sug = []; renderFunds(); });
  }

  function toggleFundChart(code, market) {
    var key = 'fd:' + String(code || '');
    if (!code) return;
    if (state.fdOpen[key]) { delete state.fdOpen[key]; renderFunds(); return; }
    state.fdOpen[key] = true;
    renderFunds();
    var hit0 = state.kdata[key];
    if (hit0 && !hit0.loading && Date.now() - (hit0._at || 0) < 120000) return;
    state.kdata[key] = { loading: true };
    paintKline(key);
    api('/api/fund/detail?code=' + encodeURIComponent(code) + '&market=' + encodeURIComponent(market || ''),
        { timeout: 45000 })
      .then(function (d) {
        d = d || {};
        d._at = Date.now();
        state.kdata[key] = d;
        paintKline(key);
      })
      .catch(function (err) {
        state.kdata[key] = { ok: false, error: (err && err.message) || '取数失败', _at: Date.now() };
        paintKline(key);
      });
  }

  function loadFundDetail(code, market) {
    if (!code) return;
    state.funds.hit = String(code);
    renderFunds();
    var key = String(code);
    api('/api/fund/detail?code=' + encodeURIComponent(key) + '&market=' + encodeURIComponent(market || ''),
        { timeout: 45000 })
      .then(function (d) {
        state.funds.detail[key] = d;
        d._at = Date.now();
        state.kdata['fd:' + key] = d;
        var box = $('fd-hit');
        if (box && state.funds.hit === key) {
          box.innerHTML = klineBoxHTML('fd:' + key);
        } else {
          paintKline('fd:' + key);
        }
      })
      .catch(function (e) {
        var bad = { ok: false, code: key, error: (e && e.message) || '没取到' };
        state.funds.detail[key] = bad;
        state.kdata['fd:' + key] = { ok: false, error: bad.error, _at: Date.now() };
        var box2 = $('fd-hit');
        if (box2 && state.funds.hit === key) box2.innerHTML = klineBoxHTML('fd:' + key);
      });
  }

  function stopFundsTimer() {
    if (state.funds.timer) {
      clearTimeout(state.funds.timer);
      clearInterval(state.funds.timer);
      state.funds.timer = null;
    }
  }

  function syncFundsTimer() {
    stopFundsTimer();
    if (state.win !== 'funds' || !state.funds.auto || document.hidden) return;
    state.funds.timer = setInterval(function () {
      if (state.win !== 'funds' || document.hidden) return;
      loadFunds({ quiet: true });
      loadWatch(true);
    }, 30000);
  }

  function ensureFunds() {
    if (!state.funds.data) renderFunds();
    loadFunds({ quiet: true });       // 每次切到基金都刷新一次（有旧数据先显示旧的，取回再画）
    loadWatch(true);
    syncFundsTimer();
  }

  function renderTodo() {
    var body = $('todo-body');
    if (!body) return;
    var seed = todoSeed();
    var withSeed = seed ? seed + '\n\n' + TODO_PROMPT : TODO_PROMPT;
    body.innerHTML =
      '<section class="section"><div class="section-head"><h3 class="section-title">今日涨停 + 复盘提示词</h3>' +
      '<span class="section-note">点复制，粘到剪板站</span></div>' +
      '<div class="td-actions">' +
        '<button class="btn btn-primary btn-sm" type="button" data-act="run">复盘</button>' +
        '<button class="btn btn-ghost btn-sm" type="button" data-act="todo-copy" data-mode="all">复制（涨停+提示词）</button>' +
        '<button class="btn btn-ghost btn-sm" type="button" data-act="todo-copy" data-mode="seed">只复制涨停</button>' +
        '<button class="btn btn-ghost btn-sm" type="button" data-act="todo-copy" data-mode="prompt">只复制提示词</button>' +
      '</div>' +
      (seed ? '<pre class="td-pre">' + esc(seed) + '</pre>'
            : stateBlock({ small: true, icon: '◫', title: '还没取到今日涨停',
                desc: '先去「涨停分析」拉一次复盘，这里就会带上今天的票。' })) +
      '<pre class="td-pre td-pre-prompt">' + esc(TODO_PROMPT) + '</pre>' +
      '</section>';
    body.dataset.seed = seed || '';
    body.dataset.all = withSeed;
    body.dataset.prompt = TODO_PROMPT;
  }

  function copyTodo(mode, opt) {
    opt = opt || {};
    var body = $('todo-body');
    if (!body || !body.dataset.all) renderTodo();
    body = $('todo-body');
    // 复盘还在路上时先等一下，别只复制到提示词
    if (mode === 'all' && body && !body.dataset.seed && state.review.phase === 'loading'
        && (opt.tries || 0) < 20) {
      opt.tries = (opt.tries || 0) + 1;
      setTimeout(function () { copyTodo(mode, opt); }, 250);
      return;
    }
    var text = '';
    if (mode === 'seed') text = body ? (body.dataset.seed || '') : '';
    else if (mode === 'prompt') text = body ? (body.dataset.prompt || '') : '';
    else text = body ? (body.dataset.all || '') : '';
    if (!text) {
      if (!opt.silentMissing) toast('没有可复制的内容', 'err');
      return;
    }
    copyText(text);
  }

  function copyText(text) {
    var done = function () { toast('已复制到剪贴板', 'ok'); };
    var legacy = function () {
      var ta = null;
      try {
        ta = document.createElement('textarea');
        ta.value = text;
        ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;' +
          'padding:0;border:0;opacity:0.02;z-index:99999;';
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        ta.setSelectionRange(0, text.length);
        var ok = document.execCommand('copy');
        if (ta.parentNode) ta.parentNode.removeChild(ta);
        ta = null;
        if (ok) { done(); return true; }
      } catch (e) {
        if (ta && ta.parentNode) ta.parentNode.removeChild(ta);
      }
      return false;
    };
    var sheet = function () {
      var old = document.getElementById('copy-sheet');
      if (old) old.parentNode.removeChild(old);
      var wrap = document.createElement('div');
      wrap.id = 'copy-sheet';
      wrap.className = 'cs-wrap';
      wrap.innerHTML = '<div class="cs-card"><div class="cs-head">长按下面文字 → 全选 → 复制</div>' +
        '<textarea class="cs-box" readonly>' + esc(text) + '</textarea>' +
        '<button class="btn btn-primary btn-sm" type="button" data-cs="close">知道了</button></div>';
      document.body.appendChild(wrap);
      var ta = wrap.querySelector('.cs-box');
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      wrap.addEventListener('click', function (e) {
        if (e.target === wrap || (e.target.getAttribute && e.target.getAttribute('data-cs'))) {
          wrap.parentNode.removeChild(wrap);
        }
      });
    };
    var viaClipboard = function (then) {
      if (!navigator.clipboard || !navigator.clipboard.writeText) { then(); return; }
      try {
        navigator.clipboard.writeText(text).then(function () { done(); }, then);
      } catch (e) { then(); }
    };
    if (window.AndroidClip && window.AndroidClip.copy) {
      try { window.AndroidClip.copy(text); done(); return; } catch (e) { /* 走网页方案 */ }
    }
    viaClipboard(function () { if (!legacy()) sheet(); });
  }

  function loadGlobalData() {
    var mk = state.markets;
    if (mk.gdAt && Date.now() - mk.gdAt < 20000 && mk.gd) return;
    api('/api/globaldata', { timeout: 20000 })
      .then(function (d) {
        if (!d || d.ok === false) return;
        state.markets.gd = d;
        state.markets.gdAt = Date.now();
        if (state.win === 'markets') renderMarkets();
      })
      .catch(function () { /* 全球数据失败不影响主表 */ });
  }

  function loadSug(kw) {
    var q = String(kw || '').trim();
    state.markets.sugQ = q;
    if (!q) { clearSug(); return; }
    var seq = q;
    var stocks = api('/api/search?q=' + encodeURIComponent(q), { timeout: 20000 })
      .then(function (d) { return ((d && d.items) || []).slice(0, 8); })
      .catch(function () { return []; });
    var boards = api('/api/board/search?q=' + encodeURIComponent(q), { timeout: 20000 })
      .then(function (d) { return ((d && d.items) || []).slice(0, 6); })
      .catch(function () { return []; });
    Promise.all([stocks, boards]).then(function (res) {
      if (state.markets.sugQ !== seq) return;
      state.markets.sug = res[0].concat(res[1]);
      paintSug();
    });
  }

  function toggleStockHist(el) {
    var code = el.getAttribute('data-code');
    var name = el.getAttribute('data-name') || '';
    var bkey = el.getAttribute('data-bkey') || '';
    if (!code) return;
    // 记在状态里：板块行情 20 秒一刷、DOM 会重建，展开的 K 线要跟着重建
    var key = bkey ? (bkey + '@' + code) : code;
    if (state.bkOpen[key]) { delete state.bkOpen[key]; renderMarkets(); return; }
    state.bkOpen[key] = true;
    renderMarkets();
    loadKline(code, name);
  }

  function stopMarketTimer() {
    if (state.markets.timer) {
      clearTimeout(state.markets.timer);
      clearInterval(state.markets.timer);
      state.markets.timer = null;
    }
  }

  function syncMarketTimer() {
    stopMarketTimer();
    // 自动轮换已下线，只清残留定时器
    stopGsAuto();
    // 产业板块数据（含美股盘前）固定 30 秒刷一次，不受 A 股闭市降频影响
    if (state.markets.gdTimer) { clearInterval(state.markets.gdTimer); state.markets.gdTimer = null; }
    if (state.win === 'markets' && !document.hidden) {
      state.markets.gdTimer = setInterval(function () {
        if (state.win !== 'markets' || document.hidden) return;
        loadGlobalData();
      }, 30000);
    }
    if (state.win !== 'markets' || !state.markets.auto || document.hidden) return;
    var tick = function () {
      if (state.win !== 'markets' || !state.markets.auto || document.hidden) return;
      loadMarkets({ quiet: true });
      state.markets.timer = setTimeout(tick, marketGap());
    };
    state.markets.timer = setTimeout(tick, marketGap());
  }

  function ensureMarkets() {
    var mk = state.markets;
    if (mk.phase === 'loading') { syncMarketTimer(); return; }
    var stale = !mk.at || (Date.now() - mk.at > marketGap());
    if (!mk.data || stale) loadMarkets({ quiet: !!mk.data });
    loadGlobalData();   // 产业板块与板块行情并行取，不再等主表回来才发
    syncMarketTimer();
  }

  /* ── 设置对话框（token 只用于个股 LLM 点评） ── */
  var _cfgModels = [];
  var _modelPreview = [];
  var _cfgSourcesDirty = false;
  function setCfgStatus(text, kind) {
    ['cfg-status', 'model-dlg-status'].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.textContent = text || '';
      el.classList.remove('is-err');
      if (kind === 'err') el.classList.add('is-err');
    });
  }

  function fillConfig(cfg) {
    cfg = cfg || {};
    var masked = cfg.token || '';
    if ($('cfg-token')) {
      $('cfg-token').value = '';
      $('cfg-token').placeholder = masked || '未配置（纯规则模式）';
    }
    if ($('cfg-base')) {
      $('cfg-base').value = cfg.base_url || '';
      $('cfg-base').placeholder = 'https://api.deepseek.com/v1';
    }
    if ($('cfg-model')) {
      $('cfg-model').value = cfg.model || '';
      $('cfg-model').placeholder = 'deepseek-chat';
    }
    var curModel = $('cfg-model') ? String($('cfg-model').value || '').trim() : '';
    _cfgModels = Array.isArray(cfg.models) ? cfg.models.slice(0, 1) : [];
    _modelPreview = Array.isArray(cfg.model_options) ? cfg.model_options.slice() : [];
    renderModelChips();
    if ($('cfg-model-summary')) {
      $('cfg-model-summary').textContent = (curModel || '未选模型') + (cfg.base_url ? ' · ' + cfg.base_url : '');
    }
    if ($('cfg-schedule')) {
      $('cfg-schedule').value = cfg.schedule || '';
      $('cfg-schedule').placeholder = '15:05';
    }
    if ($('cfg-ths-key')) {
      $('cfg-ths-key').value = cfg.ths_key || '';
      $('cfg-ths-key').dataset.orig = cfg.ths_key || '';
    }
    if ($('cfg-ths-summary')) {
      $('cfg-ths-summary').textContent = cfg.ths_key ? '已配置 · fuyao.aicubes.cn' : '未配置 · 点开填写同花顺密钥';
    }
    var auto = cfg.auto_llm === true;
    if ($('cfg-auto')) $('cfg-auto').checked = auto;
    if ($('cfg-auto-label')) $('cfg-auto-label').textContent = auto ? '开启' : '关闭';
    if ($('cfg-token-hint')) {
      $('cfg-token-hint').textContent = masked
        ? '已配置 token（打码显示）；留空提交 = 不改动现有 token。'
        : '不填 token 也能用，只是个股点评退化为纯规则模式。';
    }
  }

  function loadConfig() {
    return api('/api/config', { timeout: 10000 }).then(function (cfg) {
      if (!cfg || cfg.ok === false) throw new Error((cfg && cfg.error) || '配置读取失败');
      fillConfig(cfg);
      setCfgStatus('');
    }).catch(function (err) {
      setCfgStatus('读取失败：' + ((err && err.message) || '未知错误') + '，仍可直接填写保存', 'err');
      fillConfig({ base_url: '', model: '', schedule: '' });
      if ($('cfg-token')) $('cfg-token').placeholder = '未读取到现有 token';
    });
  }

  function loadSourceList() {
    var box = $('cfg-sources');
    if (!box) return;
    _cfgSourcesDirty = false;
    box.innerHTML = '读取中…';
    api('/api/sources', { timeout: 10000 }).then(function (d) {
      if (!d || d.ok === false || !Array.isArray(d.sources)) throw new Error('接口异常');
      box.innerHTML = d.sources.map(function (s) {
        return '<label class="src-item">' +
          '<input type="checkbox" data-src="' + esc(s.name) + '"' + (s.enabled === false ? '' : ' checked') + '>' +
          '<span>' + esc(s.label) + '</span>' +
          '<small>' + esc(s.name) + '</small>' +
          '</label>';
      }).join('');
      updateSourcesSummary();
    }).catch(function (err) {
      box.innerHTML = '<span class="src-err">读取失败：' + esc((err && err.message) || '未知错误') + '</span>';
    });
  }

  function updateSourcesSummary() {
    var box = $('cfg-sources');
    var boxes = box ? box.querySelectorAll('input[data-src]') : [];
    var total = boxes.length, on = 0;
    for (var i = 0; i < total; i++) if (boxes[i].checked) on++;
    var sm = $('cfg-sources-summary');
    if (sm) sm.textContent = on + ' / ' + total + ' 个已启用';
    var hint = $('cfg-weight-hint');
    if (hint) {
      hint.textContent = '已勾选 ' + on + ' / ' + total + ' 个源（勾选=抓取，取消=不抓；S 到 C 级资讯源都在列表里）。' +
        (on >= 20 ? ' 已启用权重规则：等级整体上调一档（A→S、B→A、C→B），不删资讯。'
                  : ' 权重规则未启用（需 ≥20 个源，当前 ' + on + ' 个）。');
    }
  }

  function renderModelChips() {
    var box = $('cfg-models');
    var cur = $('cfg-model') ? String($('cfg-model').value || '').trim() : '';
    if (box) {
      if (!_cfgModels.length) {
        box.innerHTML = '<span class="model-empty">还没有选中的模型：点「获取模型」预览全部模型，再点其中一个选中。</span>';
      } else {
        box.innerHTML = _cfgModels.slice(0, 1).map(function (m) {
          return '<button class="model-chip' + (m === cur ? ' is-on' : '') +
            '" type="button" data-model="' + esc(m) + '" title="长按删除">' + esc(m) + '</button>';
        }).join('');
      }
    }
    var pv = $('cfg-models-preview');
    if (pv) {
      if (!_modelPreview.length) { pv.innerHTML = ''; return; }
      pv.innerHTML = '<div class="model-preview-head">接口里的全部模型（共 ' + _modelPreview.length +
        ' 个）：点一个设为当前</div><div class="model-preview-list">' +
        _modelPreview.map(function (m) {
          return '<button class="model-chip model-chip-pv' + (m === cur ? ' is-on' : '') +
            '" type="button" data-model="' + esc(m) + '">' + esc(m) + '</button>';
        }).join('') + '</div>';
    }
  }

  function fetchModels() {
    var btn = $('btn-fetch-models');
    var hint = $('cfg-models-hint');
    if (_cfgModels.length) {
      if (hint) hint.textContent = '已有一个选中的模型：先长按删除它，再获取新模型';
      toast('先长按删除已选模型，再获取新模型', 'warn');
      return;
    }
    var base = $('cfg-base') ? String($('cfg-base').value || '').trim() : '';
    var token = $('cfg-token') ? String($('cfg-token').value || '').trim() : '';
    if (btn) btn.disabled = true;
    if (hint) hint.textContent = '获取中…';
    api('/api/llm/models', { method: 'POST', timeout: 25000, body: { base_url: base, token: token } })
      .then(function (r) {
        if (!r || r.ok === false) throw new Error((r && r.error) || '获取模型失败');
        var list = (Array.isArray(r.models) ? r.models : []).filter(Boolean);
        if (!list.length) throw new Error('接口没有返回模型');
        _modelPreview = list;
        renderModelChips();
        // 全部模型清单也持久保存：下次打开设置/重启后列表还在
        api('/api/config', { method: 'POST', timeout: 10000, body: { model_options: list } }).catch(function () {});
        var hasCur = _cfgModels.length || ($('cfg-model') && String($('cfg-model').value || '').trim());
        if (hint) hint.textContent = hasCur
          ? '已获取 ' + list.length + ' 个模型：先长按删除已选模型，再点一个设为新的'
          : '已获取 ' + list.length + ' 个模型，点一个设为当前';
      })
      .catch(function (err) {
        if (hint) hint.textContent = '获取失败：' + ((err && err.message) || '未知错误');
      })
      .then(function () { if (btn) btn.disabled = false; });
  }

  function removeCfgModel(name) {
    if (!name) return;
    _cfgModels = _cfgModels.filter(function (m) { return m !== name; });
    var curEl = $('cfg-model');
    if (curEl && String(curEl.value || '').trim() === name) curEl.value = '';
    renderModelChips();
    api('/api/config', { method: 'POST', timeout: 10000,
      body: { models: _cfgModels, model: curEl ? String(curEl.value || '').trim() : '' }
    }).catch(function () {});
    toast('已删除模型 ' + name, 'ok');
  }

  function pickPreviewModel(name) {
    if (!name) return;
    if (_cfgModels.length) {
      if (_cfgModels[0] === name) { toast('已选中模型 ' + name, 'ok'); return; }
      toast('只能选一个模型：先长按删除已选模型', 'warn');
      return;
    }
    _cfgModels = [name];
    if ($('cfg-model')) $('cfg-model').value = name;
    renderModelChips();
    api('/api/config', { method: 'POST', timeout: 10000,
      body: { model: name, models: [name], model_options: _modelPreview } })
      .then(function () { toast('已选中模型 ' + name, 'ok'); })
      .catch(function () {});
  }

  function openSettings() {
    var dlg = $('settings-dialog');
    if (!dlg) return;
    fillConfig(null);
    setCfgStatus('读取配置中…');
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal();
    } else {
      dlg.setAttribute('open', 'open');
    }
    // 资讯源卡打开时收起；模型在独立窗口里打开
    ['card-sources-body', 'card-ths-body'].forEach(function (id) {
      var b = $(id); if (b) b.setAttribute('hidden', '');
    });
    ['btn-card-sources', 'btn-card-ths'].forEach(function (id) {
      var h = $(id); if (h) h.setAttribute('aria-expanded', 'false');
    });
    var cards = document.querySelectorAll('#settings-dialog .set-card.is-open');
    for (var ci = 0; ci < cards.length; ci++) cards[ci].classList.remove('is-open');
    loadConfig();
    loadSourceList();
  }

  function openModelSettings() {
    var dlg = $('model-dialog');
    if (!dlg) return;
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal();
    } else {
      dlg.setAttribute('open', 'open');
    }
  }

  function closeModelSettings() {
    var dlg = $('model-dialog');
    if (!dlg) return;
    if (typeof dlg.close === 'function') {
      if (dlg.open) dlg.close();
    } else {
      dlg.removeAttribute('open');
    }
  }

  function closeSettings() {
    closeModelSettings();
    var dlg = $('settings-dialog');
    if (!dlg) return;
    if (typeof dlg.close === 'function') {
      if (dlg.open) dlg.close();
    } else {
      dlg.removeAttribute('open');
    }
  }

  function saveSettings() {
    var tokenEl = $('cfg-token');
    var token = tokenEl ? String(tokenEl.value || '').trim() : '';
    var base = $('cfg-base') ? String($('cfg-base').value || '').trim() : '';
    var model = $('cfg-model') ? String($('cfg-model').value || '').trim() : '';
    var schedule = $('cfg-schedule') ? String($('cfg-schedule').value || '').trim() : '';
    if (base && !/^https?:\/\//i.test(base)) {
      setCfgStatus('Base URL 需要以 http:// 或 https:// 开头', 'err');
      return;
    }
    if (schedule && !/^([01]\d|2[0-3]):[0-5]\d$/.test(schedule)) {
      setCfgStatus('定时时间格式应为 HH:MM，例如 15:05', 'err');
      return;
    }
    var btn = $('btn-settings-save');
    if (btn) btn.disabled = true;
    setCfgStatus('保存中…');
    var body = {
      token: token,
      base_url: base,
      model: model,
      auto_llm: !!($('cfg-auto') && $('cfg-auto').checked),
      schedule: schedule,
      models: _cfgModels.slice(0, 1)
    };
    var thsEl = $('cfg-ths-key');
    if (thsEl && String(thsEl.value || '') !== String(thsEl.dataset.orig || '')) {
      body.ths_key = String(thsEl.value || '').trim();
    }
    var srcBox = $('cfg-sources');
    var srcBoxes = srcBox ? srcBox.querySelectorAll('input[data-src]') : null;
    if (srcBoxes && srcBoxes.length) {
      var disabled = [];
      for (var i = 0; i < srcBoxes.length; i++) {
        if (!srcBoxes[i].checked) disabled.push(srcBoxes[i].getAttribute('data-src'));
      }
      body.disabled_sources = disabled.join(',');
    }
    var sourcesChanged = _cfgSourcesDirty;
    api('/api/config', {
      method: 'POST', timeout: 15000,
      body: body
    }).then(function (res) {
      if (res && res.ok === false) throw new Error(res.error || res.message || '保存失败');
      if (res && res.token !== undefined) fillConfig(res);
      _cfgSourcesDirty = false;
      closeModelSettings();
      closeSettings();
      toast(sourcesChanged ? '已保存，正在按新勾选的资讯源刷新…' : '已保存，下次拉取复盘生效', 'ok');
      refreshStatus();
      if (sourcesChanged) {
        // 勾选立即生效：先按新源重画当前列表，再真正抓一轮选中的源。
        state.news.data = null;
        state.news.phase = 'idle';
        state.news.shown = NEWS_PAGE;
        loadNews();
        refreshNews();
      }
    }).catch(function (err) {
      setCfgStatus('保存失败：' + ((err && err.message) || '未知错误'), 'err');
    }).then(function () {
      if (btn) btn.disabled = false;
    });
  }

  function toggleRow(code) {
    if (!code) return;
    if (state.expanded[code]) { delete state.expanded[code]; renderReview(); return; }
    state.expanded[code] = true;
    renderReview();
    loadKline(code);
  }

  function loadSpan(code) {
    state.spanPhase[code] = 'loading';
    api('/api/stock?code=' + encodeURIComponent(code), { timeout: 20000 })
      .then(function (data) {
        state.spans[code] = data;
        state.spanPhase[code] = 'ok';
        renderReview();
      })
      .catch(function (err) {
        state.spanPhase[code] = 'error';
        state.spans[code] = { ok: false, error: (err && err.message) || '区间涨幅取数失败' };
        renderReview();
      });
  }

  function spanStripHTML(code) {
    var d = state.spans[code];
    if (state.spanPhase[code] === 'loading') return '<div class="span-strip">区间涨幅读取中…</div>';
    if (!d) return '';
    if (d.ok === false) return '<div class="span-strip">' + esc(d.error || '区间涨幅取不到') + '</div>';
    var cells = (d.spans || []).map(function (x) {
      return '<span class="sp"><i>' + esc(x.label) + '</i><b class="' + toneOf(x.pct) + '">' +
        signedPct(x.pct) + '</b></span>';
    }).join('');
    return '<div class="span-strip">' + cells + '</div>';
  }


  function refreshNews() {
    var btn = $('btn-refresh-news');
    var label = '↻ 刷新资讯';
    if (btn) { btn.disabled = true; btn.textContent = '↻ 抓取中…'; }
    function restore() {
      if (btn) { btn.disabled = false; btn.textContent = label; }
    }
    toast('正在拉最新快讯…');
    var beforeSync = (state.status && state.status.last_sync) || '';
    // 先拿准当前 last_sync，免得状态为空时把「未变化」当成已刷新
    var ready = beforeSync ? Promise.resolve(beforeSync)
      : api('/api/status', { timeout: 8000 }).then(function (st) {
          return (st && st.last_sync) || '';
        }).catch(function () { return ''; });
    return ready.then(function (before) {
      return api('/api/news/sync', {
        method: 'POST', body: { date: state.news.date || todayIso(), hours: 24 }, timeout: 30000
      }).then(function (res) {
        if (res && res.queued) return 'queued';
        return waitNewsFresh(before).then(function (ok) { return ok ? 'done' : 'running'; });
      });
    }).then(function (how) {
      restore();
      loadNews({ fresh: true });
      refreshStatus();
      if (how === 'queued') toast('当前抓取还没结束，已排队；本轮按选中的源抓完会自动刷新', 'warn');
      else if (how === 'running') toast('抓取还在后台跑，稍后自动刷新列表', 'warn');
      else toast('资讯已刷新', 'ok');
      // 24 小时回补还在后台继续，过一会再补刷一次列表
      [5000, 15000, 60000].forEach(function (ms) {
        setTimeout(function () { if (state.win === 'news') loadNews({ fresh: true }); }, ms);
      });
    }).catch(function (err) {
      restore();
      loadNews({ fresh: true });
      toast('抓取失败：' + ((err && err.message) || '网络问题'), 'err');
    });
  }

  /* 轻量档一落库（last_sync 变化）就算刷新完成；不等后台几分钟的 24 小时回补 */
  function waitNewsFresh(before, n) {
    n = n || 0;
    if (n > 20) return Promise.resolve(false);
    return api('/api/status', { timeout: 8000 }).then(function (st) {
      var ls = (st && st.last_sync) || '';
      if (ls && ls !== before) return true;
      return new Promise(function (r) { setTimeout(r, 1200); }).then(function () {
        return waitNewsFresh(before, n + 1);
      });
    }).catch(function () {
      return new Promise(function (r) { setTimeout(r, 1500); }).then(function () {
        return waitNewsFresh(before, n + 1);
      });
    });
  }


  /* ── 02/03 的自动刷新：和 01/04 一样，开着窗口就一直更新 ── */
  function stopNewsTimer() {
    if (state.news.timer) { clearInterval(state.news.timer); state.news.timer = null; }
  }
  function syncNewsTimer() {
    stopNewsTimer();
    if (state.win !== 'news' || document.hidden) return;
    state.news.timer = setInterval(function () {
      if (state.win !== 'news' || document.hidden) return;
      loadNews();      // 服务端每 45 秒抓一次，页面 60 秒读一次缓存
    }, 60000);
  }
  function stopReviewTimer() {
    if (state.review.timer) { clearInterval(state.review.timer); state.review.timer = null; }
  }
  function syncReviewTimer() {
    // 复盘不自动轮询：点开「涨停分析」/点「复盘」/点刷新才取，不点不刷新
    stopReviewTimer();
  }

  /* ── 事件绑定 ───────────────────────── */
  function bindEvents() {
    var tabs = document.querySelector('.tabs');
    if (tabs) {
      // 按下：比 tab 略大一圈再回弹（像水滴落到水面），不再画水波圆圈
      tabs.addEventListener('pointerdown', function (e) {
        var t = e.target && e.target.closest ? e.target.closest('.tab') : null;
        if (!t) return;
        t.classList.remove('is-drop');
        void t.offsetWidth;
        t.classList.add('is-drop');
        setTimeout(function () { t.classList.remove('is-drop'); }, 560);
      });
      tabs.addEventListener('click', function (e) {
        var t = e.target && e.target.closest ? e.target.closest('.tab') : null;
        if (!t) return;
        var win = t.getAttribute('data-win');
        state.tabsTouched = true;
        setWin(win, { push: true });
        // 玻璃丸也跟着弹一下：比 tab 略大再回缩，配合水波
        var glow = tabs.querySelector('.tab-glow');
        if (glow) {
          glow.classList.remove('is-drop');
          void glow.offsetWidth;
          glow.classList.add('is-drop');
          setTimeout(function () { glow.classList.remove('is-drop'); }, 560);
        }
        // 05 待开发：点一下就直接把「涨停代码+板数 + 提示词」放进剪贴板
        if (win === 'todo') {
          setTimeout(function () { copyTodo('all', { silentMissing: true }); }, 60);
        }
      });
      // 胶囊手势：横向位移更大交给标签栏（原生横滑），纵向更大交给当前列表
      var trackEl = $('tabs-track');
      if (trackEl) {
        ['touchstart', 'mousedown', 'wheel'].forEach(function (ev) {
          trackEl.addEventListener(ev, function () { state.tabsTouched = true; }, { passive: true });
        });
        var gsy = 0, gsx = 0, gsLock = '';
        trackEl.addEventListener('touchstart', function (e) {
          var p = e.touches && e.touches[0];
          if (!p) return;
          gsy = p.clientY; gsx = p.clientX; gsLock = '';
        }, { passive: true });
        trackEl.addEventListener('touchmove', function (e) {
          var p = e.touches && e.touches[0];
          if (!p) return;
          var dy = p.clientY - gsy, dx = p.clientX - gsx;
          if (!gsLock) {
            if (Math.abs(dy) < 7 && Math.abs(dx) < 7) return;
            gsLock = Math.abs(dy) > Math.abs(dx) ? 'v' : 'h';
          }
          if (gsLock !== 'v') return;
          var body = document.querySelector('.window.is-active .win-body');
          if (body) body.scrollTop -= dy;
          gsy = p.clientY;
          if (e.cancelable) e.preventDefault();
        }, { passive: false });
      }
      document.addEventListener('keydown', function (e) {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        var t0 = e.target;
        var cell = t0 && t0.closest ? t0.closest('.lv-cell') : null;
        if (!cell) return;
        e.preventDefault();
        lvToggleKline(cell.getAttribute('data-code') || '', cell.getAttribute('data-name') || '');
      });

      tabs.addEventListener('keydown', function (e) {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' && e.key !== 'Home' && e.key !== 'End') return;
        var cur = WINDOWS.indexOf(state.win);
        var next = cur;
        if (e.key === 'ArrowLeft') next = (cur + WINDOWS.length - 1) % WINDOWS.length;
        else if (e.key === 'ArrowRight') next = (cur + 1) % WINDOWS.length;
        else if (e.key === 'Home') next = 0;
        else next = WINDOWS.length - 1;
        e.preventDefault();
        setWin(WINDOWS[next], { push: true, focus: true });
      });
    }

    if ($('date-input')) {
      $('date-input').addEventListener('focus', function () {
        if (!state.dates.length) loadDates();
      });
      $('date-input').addEventListener('change', function (e) {
        applyDate(e.target.value, { reload: true });
      });
    }
    document.addEventListener('click', function (e) {
      var el = e.target;
      while (el && el !== document.body && !(el.getAttribute && el.getAttribute('data-tr'))) {
        el = el.parentNode;
      }
      if (!el || !el.getAttribute || !el.getAttribute('data-tr')) return;
      e.preventDefault();
      var id = el.getAttribute('data-tr');
      var items = (state.news.data && state.news.data.items) || [];
      var hit = null;
      for (var i = 0; i < items.length; i++) { if (String(items[i].id) === String(id)) { hit = items[i]; break; } }
      if (!hit) return;
      var btn = el;
      btn.disabled = true;
      btn.textContent = '译…';
      api('/api/translate', { method: 'POST', body: { text: hit.title, id: id }, timeout: 25000 })
        .then(function (d) {
          if (!d || !d.ok || !d.zh) throw new Error((d && d.error) || '翻译失败');
          hit.zh = d.zh;
          var art = btn.closest ? btn.closest('.news-item') : null;
          if (art) {
            var h3 = art.querySelector('.news-title');
            var a = h3 && h3.querySelector('a');
            if (a) a.textContent = d.zh;
            else if (h3) h3.textContent = d.zh;
            if (h3 && !art.querySelector('.news-orig')) {
              var p = document.createElement('p');
              p.className = 'news-orig';
              p.textContent = '原文：' + (hit.title || '');
              h3.parentNode.insertBefore(p, h3.nextSibling);
            }
          }
          btn.remove();
          toast('已译成中文', 'ok');
        })
        .catch(function (err) {
          btn.disabled = false;
          btn.textContent = '译';
          toast('翻译没成功：' + ((err && err.message) || '稍后再试'), 'err');
        });
    });

    if ($('funds-refresh')) $('funds-refresh').addEventListener('click', function () {
      loadFunds({ force: true, toast: true });
      loadWatch(false);
    });
    if ($('funds-watch-btn')) $('funds-watch-btn').addEventListener('click', function () {
      state.funds.watchOpen = true;
      state.funds.delAsk = null;
      loadWatch(true);
      renderFunds();
    });
    if ($('funds-auto')) $('funds-auto').addEventListener('change', function () {
      state.funds.auto = this.checked;
      if (this.checked) syncFundsTimer(); else stopFundsTimer();
    });
    document.addEventListener('input', function (e) {
      if (e.target && e.target.id === 'fw-q') {
        state.funds.wQ = String(e.target.value || '');
        state.funds.wPick = null;
        clearTimeout(state.funds.wTimer);
        state.funds.wTimer = setTimeout(function () { fwSearch(state.funds.wQ); }, 320);
        return;
      }
      if (!e.target || e.target.id !== 'fd-q') return;
      var v = e.target.value;
      clearTimeout(state.funds.sugTimer);
      state.funds.sugTimer = setTimeout(function () { loadFundSug(v); }, 320);
    });

    /* 基金行 / T+0 / QDII：点整行（含行内文字）都能展开同花顺 K 线 */
    document.addEventListener('click', function (e) {
      var t = e.target;
      var el = t && t.closest ? t.closest('[data-fd]') : null;
      if (!el) return;
      if (t.closest && t.closest('[data-act="fw-del"]')) return;
      var fd = el.getAttribute('data-fd');
      if (!fd) return;
      if (el.getAttribute('data-src') === 'card') {
        toggleFundChart(fd, el.getAttribute('data-market'));
      } else {
        loadFundDetail(fd, el.getAttribute('data-market'));
      }
    });

    /* 概念板块个股 / 搜索联想 / K 线区间 chip：同样允许点行内文字 */
    document.addEventListener('click', function (e) {
      var t = e.target;
      var el = t && t.closest ? t.closest('[data-act]') : null;
      if (!el) return;
      var act = el.getAttribute('data-act');
      if (act === 'scr-tab') { loadScreener(el.getAttribute('data-rule') || 'strong', false); return; }
      if (act === 'scr-open') {
        var scc = el.getAttribute('data-code') || '';
        if (!scc) return;
        state.scrOpen = (state.scrOpen === scc) ? '' : scc;
        paintScreener();
        if (state.scrOpen) loadKline(scc, el.getAttribute('data-name') || '');
        return;
      }
      if (act === 'fw-add') { fwAdd(); return; }
      if (act === 'fw-pick') {
        var c0 = el.getAttribute('data-code') || '';
        state.funds.wPick = { code: c0, name: el.getAttribute('data-name') || '',
                              market: el.getAttribute('data-market') || '' };
        state.funds.wQ = c0; state.funds.wSug = [];
        renderFunds();
        return;
      }
      if (act === 'fw-del') {
        var dc = el.getAttribute('data-code') || '';
        if (dc) { state.funds.delAsk = { code: dc, name: el.getAttribute('data-name') || dc }; renderWatchScreen(); }
        return;
      }
      if (act === 'fw-del-no') { state.funds.delAsk = null; renderWatchScreen(); return; }
      if (act === 'fw-del-yes') {
        var ask = state.funds.delAsk || {};
        if (!ask.code) return;
        api('/api/fund/watch', { method: 'POST', timeout: 15000, body: { action: 'remove', code: ask.code } })
          .then(function (d) {
            state.funds.watch = (d && d.items) || [];
            state.funds.delAsk = null;
            renderWatchScreen();
            toast('已删除 ' + (ask.name || ask.code), 'ok');
          })
          .catch(function (er) { toast('删除失败：' + ((er && er.message) || ''), 'err'); });
        return;
      }
      if (act === 'ws-close') { state.funds.watchOpen = false; state.funds.delAsk = null; renderFunds(); return; }
      if (act === 'kspan') {
        var kcode = el.getAttribute('data-code') || '';
        var kspan = el.getAttribute('data-span') || 'm6';
        if (kcode) { state.span[kcode] = kspan; paintKline(kcode); }
        return;
      }
      if (act === 'gs-tab') { applyGsMode(el.getAttribute('data-mode') || 'a'); return; }
      if (act === 'gs-auto') { toggleGsAuto(); return; }
      if (act === 'mk-stock') { toggleStockHist(el); return; }
      if (act === 'mk-board') { loadBoardKline(el.getAttribute('data-code') || '', el.getAttribute('data-name') || ''); return; }
      if (act === 'lv-kline') { lvToggleKline(el.getAttribute('data-code') || '', el.getAttribute('data-name') || ''); return; }
      if (act === 'lv-close') { state.lvOpen = ''; renderMarkets(); return; }
      if (act === 'mk-hit') { queryStock(el.getAttribute('data-code') || '', el.getAttribute('data-name') || ''); return; }
    });

    document.addEventListener('click', function (e) {
      var z = e.target && e.target.getAttribute ? e.target.getAttribute('data-zoom') : null;
      if (z === null) return;
      var win = e.target.closest ? e.target.closest('.window') : null;
      if (!win) return;
      var cur = Number(win.getAttribute('data-zoomval') || 1);
      var next = z === 'reset' ? 1 : Math.min(1.6, Math.max(0.75, cur + (z === '1' ? 0.1 : -0.1)));
      win.setAttribute('data-zoomval', String(next.toFixed(2)));
      win.style.setProperty('--zoom', next.toFixed(2));
      win.style.setProperty('--zoomw', (100 / next).toFixed(2) + '%');
    });

    if ($('btn-run')) $('btn-run').addEventListener('click', runReview);
    if ($('btn-settings')) $('btn-settings').addEventListener('click', openSettings);
    // 设置入口：已连接右边的齿轮（点击打开）；原来的长按「采集引擎 · 运行中」已去掉
    document.addEventListener('click', function (e) {
      if (e.target && e.target.closest && e.target.closest('#btn-open-settings')) openSettings();
    });
    if ($('btn-settings-close')) $('btn-settings-close').addEventListener('click', closeSettings);
    if ($('btn-settings-cancel')) $('btn-settings-cancel').addEventListener('click', closeSettings);
    if ($('settings-form')) {
      $('settings-form').addEventListener('submit', function (e) {
        e.preventDefault();
        saveSettings();
      });
    }
    if ($('settings-dialog')) {
      $('settings-dialog').addEventListener('click', function (e) {
        if (e.target === $('settings-dialog')) closeSettings();
      });
    }
    if ($('btn-card-model')) $('btn-card-model').addEventListener('click', openModelSettings);
    if ($('btn-model-close')) $('btn-model-close').addEventListener('click', closeModelSettings);
    if ($('btn-model-back')) $('btn-model-back').addEventListener('click', closeModelSettings);
    if ($('model-form')) {
      $('model-form').addEventListener('submit', function (e) {
        e.preventDefault();
        saveSettings();
      });
    }
    if ($('model-dialog')) {
      $('model-dialog').addEventListener('click', function (e) {
        if (e.target === $('model-dialog')) closeModelSettings();
      });
    }
    if ($('cfg-auto')) {
      $('cfg-auto').addEventListener('change', function (e) {
        if ($('cfg-auto-label')) $('cfg-auto-label').textContent = e.target.checked ? '开启' : '关闭';
      });
    }
    if ($('btn-fetch-models')) $('btn-fetch-models').addEventListener('click', fetchModels);
    if ($('cfg-model')) $('cfg-model').addEventListener('input', renderModelChips);
    (function () {
      var box = $('cfg-models');
      if (box) {
        var pressTimer = null, longPressed = false;
        box.addEventListener('pointerdown', function (e) {
          var b = e.target && e.target.closest ? e.target.closest('.model-chip') : null;
          if (!b) return;
          longPressed = false;
          clearTimeout(pressTimer);
          pressTimer = setTimeout(function () {
            longPressed = true;
            removeCfgModel(b.getAttribute('data-model') || '');
          }, 600);
        });
        ['pointerup', 'pointercancel', 'pointerleave'].forEach(function (ev) {
          box.addEventListener(ev, function () { clearTimeout(pressTimer); });
        });
        box.addEventListener('click', function (e) {
          var b = e.target && e.target.closest ? e.target.closest('.model-chip') : null;
          if (!b) return;
          if (longPressed) { longPressed = false; return; }
          var name = b.getAttribute('data-model') || '';
          if ($('cfg-model')) $('cfg-model').value = name;
          renderModelChips();
        });
      }
      var pv = $('cfg-models-preview');
      if (pv) {
        pv.addEventListener('click', function (e) {
          var b = e.target && e.target.closest ? e.target.closest('.model-chip') : null;
          if (!b) return;
          pickPreviewModel(b.getAttribute('data-model') || '');
        });
      }
    })();
    // 设置：资讯源是一张抽屉卡；模型单独打开一个窗口
    [['btn-card-sources', 'card-sources-body'], ['btn-card-ths', 'card-ths-body']].forEach(function (pair) {
      var head = $(pair[0]), body = $(pair[1]);
      if (!head || !body) return;
      head.addEventListener('click', function () {
        var open = body.hasAttribute('hidden');
        if (open) body.removeAttribute('hidden'); else body.setAttribute('hidden', '');
        head.setAttribute('aria-expanded', open ? 'true' : 'false');
        var card = head.closest ? head.closest('.set-card') : null;
        if (card) card.classList.toggle('is-open', open);
      });
    });
    document.addEventListener('change', function (e) {
      if (e.target && e.target.matches && e.target.matches('#cfg-sources input[data-src]')) {
        _cfgSourcesDirty = true;
        updateSourcesSummary();
      }
    });
    // 已连接徽章现在在投资日历 HUD 里（每次渲染重建），点击用事件委托
    document.addEventListener('click', function (e) {
      if (!e.target || !e.target.closest || !e.target.closest('#conn')) return;
      setConn('pending');
      refreshStatus().then(function (st) {
        toast(st ? '服务正常，已连接' : '还是连不上本地服务', st ? 'ok' : 'err');
      });
    });
    if ($('btn-refresh-review')) $('btn-refresh-review').addEventListener('click', function () {
      toast('正在刷新分析…没有快照会现场生成，稍等');
      loadReview(false, true);
    });
    if ($('btn-cal-refresh')) $('btn-cal-refresh').addEventListener('click', function () { loadCal(true); });
    if ($('btn-cal-prev')) $('btn-cal-prev').addEventListener('click', function () { calShift(-1); });
    if ($('btn-cal-next')) $('btn-cal-next').addEventListener('click', function () { calShift(1); });
    if ($('btn-refresh-news')) $('btn-refresh-news').addEventListener('click', refreshNews);
    if ($('btn-refresh-markets')) $('btn-refresh-markets').addEventListener('click', function () {
      // 刷新行情 = 真去重抓一遍（带 fresh=1 绕过服务端缓存），不再只是重画缓存
      loadMarkets({ fresh: true, toast: true });
    });
    if ($('btn-stock-search')) $('btn-stock-search').addEventListener('click', queryStock);
    if ($('mk-search')) {
      $('mk-search').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); queryStock(); }
      });
      $('mk-search').addEventListener('search', function () { if (this.value) queryStock(); });
    }
    if ($('mk-auto')) {
      $('mk-auto').addEventListener('change', function (e) {
        state.markets.auto = !!e.target.checked;
        writeStore(MK_AUTO_KEY, state.markets.auto ? '1' : '0');
        syncMarketTimer();
        if (state.markets.auto && state.win === 'markets' &&
            (!state.markets.at || Date.now() - state.markets.at > 60000)) {
          loadMarkets({ quiet: !!state.markets.data });
        } else if (state.markets.data) {
          renderMarkets();
        } else {
          updateMkHint(0, 0);
        }
      });
    }
    var mkSearch = $('mk-search');
    if (mkSearch) {
      var mkTimer = null;
      mkSearch.addEventListener('input', function (e) {
        var v = e.target.value || '';
        state.stock.q = v;
        clearTimeout(mkTimer);
        mkTimer = setTimeout(function () { loadSug(v); }, 260);
      });
      mkSearch.addEventListener('blur', function () {
        setTimeout(function () { if (document.activeElement !== $('mk-sug')) clearSug(); }, 180);
      });
    }
    /* 点到别处就收起联想 */
    document.addEventListener('click', function (e) {
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#mk-sug') || t.closest('#mk-search') || t.closest('#btn-stock-search')) return;
      if (state.markets.sug && state.markets.sug.length) clearSug();
    });
    if ($('btn-risk-toggle')) {
      $('btn-risk-toggle').addEventListener('click', function () {
        var foot = $('review-foot');
        if (!foot) return;
        var collapsed = foot.classList.toggle('is-collapsed');
        this.textContent = collapsed ? '展开' : '收起';
        this.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      });
    }

    var newsRelated = $('news-related');
    if (newsRelated) {
      newsRelated.addEventListener('change', function (e) {
        state.news.related = !!e.target.checked;
        state.news.shown = NEWS_PAGE;
        renderNews();
      });
    }
    var newsAll = $('news-allstock');
    if (newsAll) {
      newsAll.addEventListener('change', function (e) {
        state.news.allstock = !!e.target.checked;
        state.news.shown = NEWS_PAGE;
        renderNews();
      });
    }
    var newsQ = $('news-q');
    if (newsQ) {
      var qTimer = null;
      newsQ.addEventListener('input', function (e) {
        state.news.q = e.target.value || '';
        state.news.shown = NEWS_PAGE;
        clearTimeout(qTimer);
        qTimer = setTimeout(renderNews, 180);
      });
    }
    if ($('news-date')) {
      $('news-date').addEventListener('change', function (e) {
        var v = e.target.value || '';
        state.news.dateDirty = true;
        state.news.date = v;
        // 顶栏的交易日选择器已删除：资讯日期同时作为复盘日期（选空=全部日期时不动复盘日期）
        if (v) applyDate(v, { reload: false });
        loadNews();
      });
    }
    if ($('btn-news-all')) {
      $('btn-news-all').addEventListener('click', function () {
        state.news.dateDirty = true;
        state.news.date = '';
        $('news-date').value = '';
        loadNews();
      });
    }

    var newsBody = $('news-body');
    if (newsBody) {
      var newsScrollRaf = 0, newsScrollAt = 0;
      newsBody.addEventListener('scroll', function () {
        if (newsScrollRaf) return;
        newsScrollRaf = requestAnimationFrame(function () {
          newsScrollRaf = 0;
          var now = Date.now();
          if (now - newsScrollAt < 120) return;      // 一秒最多查 8 次，不再每帧重排
          newsScrollAt = now;
          // 即使这轮自动刷新遇到网络错误，已经拿到的列表也要能继续下滑加载。
          if (!state.news.data) return;
          var nb = $('news-body');
          if (!nb) return;
          var gap = nb.scrollHeight - nb.scrollTop - nb.clientHeight;
          if (gap >= 260) return;                     // 离底部还远：先不算全部条目
          var cap = Math.min(filteredNews().length, NEWS_CAP);
          if (state.news.shown >= cap) return;
          var keepTop = nb.scrollTop;
          state.news.shown = Math.min(cap, state.news.shown + NEWS_PAGE);
          renderNews();
          var nb2 = $('news-body');
          if (nb2) nb2.scrollTop = keepTop;   // 追加后别跳回顶部
        });
      }, { passive: true });
    }

    var box = $('windows');
    if (box) {
      box.addEventListener('click', function (e) {
        var t = e.target;
        var th = t && t.closest ? t.closest('th[data-sort]') : null;
        if (th) {
          var key = th.getAttribute('data-sort');
          if (state.sort.key === key) {
            state.sort.dir = state.sort.dir === 'asc' ? 'desc' : 'asc';
          } else {
            state.sort.key = key;
            state.sort.dir = key === 'stars' ? 'desc' : 'asc';
          }
          renderReview();
          return;
        }
        var actEl = t && t.closest ? t.closest('[data-act]') : null;
        if (!actEl) return;
        var act = actEl.getAttribute('data-act');
        if (act === 'mk-tab') {
          loadMoves(actEl.getAttribute('data-kind') || 'auction', false);
        } else if (act === 'todo-copy') {
          copyTodo(actEl.getAttribute('data-mode') || 'all');
        } else if (act === 'toggle') {
          toggleRow(actEl.getAttribute('data-code'));
        } else if (act === 'run') {
          runReview();
        } else if (act === 'reload-review') {
          loadReview(false, true);
        } else if (act === 'reload-news') {
          loadNews();
        } else if (act === 'news-more') {
          var nbMore = $('news-body');
          var keepMore = nbMore ? nbMore.scrollTop : 0;
          var capMore = Math.min(filteredNews().length, NEWS_CAP);
          state.news.shown = Math.min(capMore, state.news.shown + NEWS_PAGE);
          renderNews();
          if (nbMore) nbMore.scrollTop = keepMore;
        } else if (act === 'news-more-all') {
          var nbAll = $('news-body');
          var keepAll = nbAll ? nbAll.scrollTop : 0;
          state.news.shown = Math.min(filteredNews().length, NEWS_CAP);
          renderNews();
          if (nbAll) nbAll.scrollTop = keepAll;
        } else if (act === 'news-all') {
          state.news.dateDirty = true;
          state.news.date = '';
          if ($('news-date')) $('news-date').value = '';
          loadNews();
        } else if (act === 'board') {
          state.boardFilter = actEl.getAttribute('data-board') || 'all';
          state.expanded = {};
          renderReview();
        } else if (act === 'us-toggle') {
          var mkKey = actEl.getAttribute('data-key') || '';
          state.markets.open[mkKey] = !state.markets.open[mkKey];
          renderMarkets();
        } else if (act === 'reload-markets') {
          loadMarkets();
        } else if (act === 'news-reset') {
          state.news.related = false;
          state.news.allstock = false;
          state.news.q = '';
          state.news.shown = NEWS_PAGE;
          if ($('news-related')) $('news-related').checked = false;
          if ($('news-allstock')) $('news-allstock').checked = false;
          if ($('news-q')) $('news-q').value = '';
          renderNews();
        }
      });

      box.addEventListener('change', function (e) {
        var sel = e.target && e.target.closest ? e.target.closest('select[data-act="filter"]') : null;
        if (!sel) return;
        state.filter = sel.value || 'all';
        state.expanded = {};
        renderReview();
      });

      box.addEventListener('keydown', function (e) {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        var t = e.target;
        var row = t && t.closest ? t.closest('tr[data-code]') : null;
        if (!row) return;
        e.preventDefault();
        toggleRow(row.getAttribute('data-code'));
      });
    }

    window.addEventListener('hashchange', function () {
      var w = winFromHash();
      if (w && w !== state.win) setWin(w, { push: false });
    });
  }

  /* ── 启动 ───────────────────────────── */

  /* ── 01 投资日历 · 雷达面板 ───────────────────────── */
  /* ══ 01 投资日历 · 全息雷达 HUD ═══════════════════════ */
  var CAL_MON = ['一月', '二月', '三月', '四月', '五月', '六月', '七月', '八月', '九月', '十月', '十一月', '十二月'];
  var CAL_CAT_TONE = {
    '宏观金融': 'c-macro', '航天太空': 'c-space', '通信算力': 'c-comm', 'AI半导体': 'c-ai',
    '能源': 'c-energy', '军工低空': 'c-mil', '医药': 'c-med', '大宗商品': 'c-cmd',
    '高端制造汽车': 'c-mfg', '消费文娱': 'c-cons', '地缘贸易': 'c-geo', '流动性': 'c-liq',
    '产业纪念日': 'c-mem'
  };
  var CAL_FILTERS = ['全部', '宏观金融', '航天太空', '通信算力', 'AI半导体', '能源', '军工低空',
    '医药', '大宗商品', '高端制造汽车', '消费文娱', '地缘贸易', '流动性', '产业纪念日'];

  function calMonthLabel(mon) {
    var y = String(mon).slice(0, 4), m = parseInt(String(mon).slice(5, 7), 10) - 1;
    return y + ' / ' + (CAL_MON[m] || mon);
  }
  function calPad(n) { return (n < 10 ? '0' : '') + n; }
  function calMonthList() {
    var d = state.cal.data || {}, set = {};
    (d.months || []).forEach(function (m) { set[m] = 1; });
    (d.events || []).forEach(function (e) { if (e.month) set[e.month] = 1; });
    return Object.keys(set).sort();
  }
  function calMatch(e) {
    var q = String(state.cal.q || '').trim().toLowerCase();
    var cat = state.cal.cat || '全部';
    if (cat !== '全部' && e.category !== cat) return false;
    if (!q) return true;
    var blob = (e.event_name + ' ' + e.category + ' ' + e.event_type + ' ' +
      (e.related_sector || []).join(' ') + ' ' + e.interpret).toLowerCase();
    return blob.indexOf(q) >= 0;
  }
  function calDayEvents(day) {
    var evs = (state.cal.data && state.cal.data.events) || [];
    return evs.filter(function (e) { return e.date === day && calMatch(e); });
  }
  function calMonthEvents(mon) {
    var evs = (state.cal.data && state.cal.data.events) || [];
    return evs.filter(function (e) { return e.month === mon && calMatch(e); });
  }

  /* ① 顶部控制面板 */
  function hudCtrlHTML() {
    var d = state.cal.data || {};
    var mons = calMonthList();
    var i = mons.indexOf(state.cal.month);
    return '<section class="hud-card hud-ctrl hud-frame">' +
      '<div class="hud-live-row">' +
        '<span class="hud-live" id="hud-engine"><i></i>采集引擎 · 运行中</span>' +
        '<span class="conn-wrap" id="conn" title="连接状态">' +
          '<span id="conn-dot" class="dot" aria-hidden="true"></span>' +
          '<span id="conn-label">连接中</span>' +
        '</span>' +
        '<button class="hud-gear" id="btn-open-settings" type="button" title="设置" aria-label="设置">⚙</button>' +
        '<span class="hud-stamp">' + esc(String(d.generated_at || '').slice(11, 16)) + ' 刷新</span>' +
      '</div>' +
      '<div class="hud-monrow">' +
        '<button class="hud-arrow" type="button" data-cal-nav="-1"' + (i > 0 ? '' : ' disabled') + '>‹</button>' +
        '<div class="hud-month"><b>' + esc(calMonthLabel(state.cal.month)) + '</b>' +
          '<em>本月 ' + calMonthEvents(state.cal.month).length + ' 条催化</em></div>' +
        '<button class="hud-arrow" type="button" data-cal-nav="1"' +
          (i >= 0 && i < mons.length - 1 ? '' : ' disabled') + '>›</button>' +
      '</div>' +
      '<div class="hud-search-wrap">' +
        '<span class="hud-search-ico">⌕</span>' +
        '<input id="cal-q" class="hud-search" type="search" autocomplete="off" ' +
          'placeholder="搜索事件 / 板块 / 关键词" value="' + esc(state.cal.q || '') + '">' +
      '</div>' +
      '<div class="hud-chips">' + CAL_FILTERS.map(function (c) {
        return '<button class="hud-chip' + (c === (state.cal.cat || '全部') ? ' is-on' : '') +
          '" type="button" data-cal-cat="' + esc(c) + '">' + esc(c) + '</button>';
      }).join('') + '</div>' +
    '</section>';
  }

  /* ② 雷达日历网格 */
  function hudRadarHTML(mon) {
    if (!mon) return '';
    var y = parseInt(mon.slice(0, 4), 10), m = parseInt(mon.slice(5, 7), 10);
    var lead = (new Date(y, m - 1, 1).getDay() + 6) % 7;
    var days = new Date(y, m, 0).getDate();
    var today = (state.cal.data && state.cal.data.today) || '';
    var cells = [];
    var i;
    for (i = 0; i < lead; i++) cells.push('<div class="rd-cell is-void"></div>');
    for (i = 1; i <= days; i++) {
      var ds = mon + '-' + calPad(i);
      var evs = calDayEvents(ds);
      var imp = evs.some(function (e) { return e.is_important; });
      var mem = evs.some(function (e) { return e.category === '产业纪念日'; });
      var near = evs.length ? Math.min.apply(null, evs.map(function (e) { return e.remain_day; })) : null;
      var cls = 'rd-cell' + (evs.length ? ' has-ev' : '') + (imp ? ' is-imp' : '') +
        (mem ? ' is-mem' : '') + (ds === today ? ' is-today' : '') +
        (ds === state.cal.day ? ' is-sel' : '');
      cells.push('<button class="' + cls + '" type="button" data-cal-day="' + ds + '">' +
        '<span class="rd-n">' + i + '</span>' +
        (evs.length ? '<span class="rd-pts">' + evs.slice(0, 3).map(function (e) {
          return '<i class="' + (CAL_CAT_TONE[e.category] || 'c-macro') + (e.is_important ? ' imp' : '') + '"></i>';
        }).join('') + '</span>' : '') +
        (mem ? '<span class="rd-pin">◆</span>' : '') +
        (near !== null ? '<span class="rd-t">' + (near === 0 ? 'NOW' : 'T-' + near) + '</span>' : '') +
        '</button>');
    }
    return '<section class="hud-card hud-radar hud-frame">' +
      '<div class="hud-card-head"><b>雷达日历</b><em>' + esc(mon) + '</em></div>' +
      '<div class="rd-wrap"><div class="rd-sweep"></div>' +
        '<div class="rd-grid">' +
          ['一', '二', '三', '四', '五', '六', '日'].map(function (w) {
            return '<div class="rd-wd">' + w + '</div>';
          }).join('') + cells.join('') +
        '</div>' +
      '</div>' +
      '<div class="hud-legend"><span><i class="c-macro"></i>宏观</span><span><i class="c-space"></i>航天</span>' +
        '<span><i class="c-ai"></i>AI</span><span><i class="c-energy"></i>能源</span>' +
        '<span><i class="c-med"></i>医药</span><span><i class="c-liq"></i>流动性</span>' +
        '<span><i class="c-mem"></i>纪念日</span><span class="gold"><i></i>重磅</span></div>' +
    '</section>';
  }

  /* ③ 预警跑马灯 */
  function hudTickerHTML() {
    var list = (state.cal.data && state.cal.data.alerts) || [];
    if (!list.length) return '<section class="hud-card hud-ticker hud-frame"><div class="hud-card-head"><b>预警</b></div>' +
      '<p class="hud-empty">暂无重磅预警</p></section>';
    var rows = list.map(function (t) {
      return '<li><i></i><span>' + esc(t) + '</span></li>';
    }).join('');
    return '<section class="hud-card hud-ticker hud-frame">' +
      '<div class="hud-card-head"><b>预警跑马灯</b><em>' + list.length + ' 条</em></div>' +
      '<div class="tk-view"><ul class="tk-track">' + rows + rows + '</ul></div>' +
    '</section>';
  }

  /* ④ 催化事件卡片组 */
  function hudEventsHTML() {
    var mon = state.cal.month;
    var day = state.cal.day;
    var evs = day ? calDayEvents(day) : calMonthEvents(mon);
    var title = day ? (day + ' 催化') : '本月全部催化';
    var ev = (state.cal.ev !== null && day) ? evs[state.cal.ev] : null;
    var body = evs.length ? evs.map(function (e, idx) {
      var tone = CAL_CAT_TONE[e.category] || 'c-macro';
      return '<article class="ev-card ' + tone + (e.is_important ? ' is-imp' : '') +
          (state.cal.ev === idx && day ? ' is-sel' : '') + '" data-cal-ev="' + idx + '" role="button" tabindex="0">' +
        '<div class="ev-top"><b>' + esc(e.event_name) + '</b>' +
          (e.is_important ? '<span class="ev-flag">重磅</span>' : '') + '</div>' +
        '<div class="ev-meta"><span class="ev-date">' + esc(e.date) + '</span>' +
          '<span class="ev-t">T-' + esc(String(e.remain_day)) + '</span>' +
          '<span class="ev-cat">' + esc(e.category) + '</span></div>' +
        '<div class="ev-sec">' + esc((e.related_sector || []).join(' · ') || '—') + '</div>' +
        (e.est ? '<div class="ev-est">预估窗口 · 可能改期</div>' : '') +
      '</article>';
    }).join('') : '<p class="hud-empty">这个日期没有收录催化剂事件</p>';
    var detail = ev ? '<div class="ev-detail">' +
      '<div class="ev-detail-head"><b>' + esc(ev.event_name) + '</b><em>' + esc(ev.date) + '</em></div>' +
      '<p><span>解读</span>' + esc(ev.interpret) + '</p>' +
      '<p><span>板块</span>' + esc((ev.related_sector || []).join(' / ') || '—') + '</p>' +
      '<p><span>备注</span>' + esc(ev.remark) + '</p>' +
      '</div>' : '';
    return '<section class="hud-card hud-events hud-frame">' +
      '<div class="hud-card-head"><b>' + esc(title) + '</b><em>' + evs.length + ' 条</em></div>' +
      '<div class="ev-list">' + body + '</div>' + detail +
    '</section>';
  }

  /* ⑤ 纪念日标签云 */
  function hudMemHTML() {
    var evs = ((state.cal.data && state.cal.data.events) || []).filter(function (e) {
      return e.category === '产业纪念日';
    });
    if (!evs.length) return '';
    return '<section class="hud-card hud-mem hud-frame">' +
      '<div class="hud-card-head"><b>产业纪念日</b><em>' + evs.length + ' 个</em></div>' +
      '<div class="mem-cloud">' + evs.map(function (e) {
        var big = e.remain_day <= 30 ? ' is-near' : (e.remain_day <= 90 ? ' is-mid' : '');
        return '<span class="mem-chip' + big + '" data-cal-day="' + esc(e.date) + '">' +
          '◆ ' + esc(e.event_name) + '<i>' + esc(e.date.slice(5)) + '</i></span>';
      }).join('') + '</div>' +
    '</section>';
  }

  function hudFooterHTML() {
    var d = state.cal.data || {};
    return '<p class="hud-foot">' + esc(d.note || '') +
      '｜不含法定节假日，只留有产业 / 科技 / 财经催化的主题日</p>';
  }


  function renderCal() {
    var box = $('cal-body');
    if (!box) return;
    var st = state.cal;
    if (st.phase === 'loading' && !st.data) {
      box.innerHTML = '<section class="hud-card hud-frame"><p class="hud-empty">雷达扫描中…</p></section>';
      return;
    }
    if (st.error && !st.data) {
      box.innerHTML = '<section class="hud-card hud-frame"><p class="hud-empty">取数失败：' +
        esc(st.error) + '</p></section>';
      return;
    }
    var d = st.data || {};
    var mons = calMonthList();
    if (!st.month || mons.indexOf(st.month) < 0) st.month = (d.months && d.months[0]) || mons[0] || '';
    box.innerHTML = '<div class="hud">' +
      hudCtrlHTML() + hudRadarHTML(st.month) +
      '<div class="hud-split">' + hudTickerHTML() + hudEventsHTML() + '</div>' +
      hudMemHTML() + hudFooterHTML() +
    '</div>';
    var lbl = $('cal-month');
    if (lbl) lbl.textContent = calMonthLabel(st.month);
    var meta = $('cal-meta');
    if (meta) {
      meta.textContent = (d.today || '') + ' · ' + (d.count || 0) + ' 条 · ' +
        (d.months || []).join(' / ') + ' + 远期';
    }
    setConn(state.connMode || 'pending', state.status);
  }

  /* 只刷新动态区，输入框不重建（保住焦点） */
  function refreshCalParts() {
    var host = document.querySelector('.hud');
    if (!host) { renderCal(); return; }
    var radar = host.querySelector('.hud-radar');
    if (radar) radar.outerHTML = hudRadarHTML(state.cal.month);
    var ev = host.querySelector('.hud-events');
    if (ev) ev.outerHTML = hudEventsHTML();
    var mon = host.querySelector('.hud-month');
    if (mon) {
      mon.innerHTML = '<b>' + esc(calMonthLabel(state.cal.month)) + '</b>' +
        '<em>本月 ' + calMonthEvents(state.cal.month).length + ' 条催化</em>';
    }
  }

  function loadCal(force) {
    if (state.cal.phase === 'loading' && !force) return;
    state.cal.phase = 'loading';
    var reqId = ++state.cal.reqId;
    if (!state.cal.data) renderCal();
    api('/api/calendar', { timeout: 30000 })
      .then(function (d) {
        if (reqId !== state.cal.reqId) return;
        state.cal.data = d || null;
        state.cal.phase = 'ready';
        state.cal.error = null;
        renderCal();
        renderNewsAlerts();
      })
      .catch(function (err) {
        if (reqId !== state.cal.reqId) return;
        state.cal.phase = 'error';
        state.cal.error = (err && err.message) || '取数失败';
        renderCal();
      });
  }

  function stopCalTimer() {
    if (state.cal.timer) { clearInterval(state.cal.timer); state.cal.timer = null; }
  }
  function syncCalTimer() {
    stopCalTimer();
    if (state.win !== 'cal' || document.hidden) return;
    // 投资日历实时更新：每 3 分钟重取一次（服务端缓存也只有 3 分钟）
    state.cal.timer = setInterval(function () {
      if (state.win !== 'cal' || document.hidden) return;
      loadCal(true);
    }, 180000);
  }

  function ensureCal() {
    // 每次切到投资日历都刷新一次（有旧数据先显示旧的，取回再画）
    if (state.cal.phase !== 'loading') loadCal();
  }

  function calShift(delta) {
    var mons = calMonthList();
    var i = mons.indexOf(state.cal.month);
    var n = i + delta;
    if (n < 0 || n >= mons.length) return;
    state.cal.month = mons[n];
    state.cal.day = '';
    state.cal.ev = null;
    renderCal();
  }

  /* 资讯动态置顶：日历预警条 */
  function renderNewsAlerts() {
    var host = $('news-body');
    if (!host) return;
    var old = $('cal-alert');
    if (old && old.parentNode) old.parentNode.removeChild(old);
    var d = state.cal.data;
    if (!d || !Array.isArray(d.alerts) || !d.alerts.length) return;
    var box = document.createElement('div');
    box.className = 'cal-alert lg';
    box.id = 'cal-alert';
    box.innerHTML = '<div class="cal-alert-head"><b>📅 投资日历预警</b>' +
      '<button class="link-btn" type="button" data-cal-open="1">看日历 ›</button></div><ul>' +
      d.alerts.slice(0, 4).map(function (t) { return '<li>' + esc(t) + '</li>'; }).join('') +
      '</ul>';
    host.insertBefore(box, host.firstChild);
  }


  /* 01 投资日历 · 交互（事件委托，HUD 重绘后依然有效） */
  document.addEventListener('click', function (e) {
    var el = e.target;
    if (!el || !el.getAttribute) return;
    if (el.getAttribute('data-cal-open')) { setWin('cal'); return; }
    var cat = el.getAttribute('data-cal-cat');
    if (cat) { state.cal.cat = cat; state.cal.ev = null; renderCal(); return; }
    var nav = el.getAttribute('data-cal-nav');
    if (nav) { calShift(parseInt(nav, 10)); return; }
    var day = el.getAttribute('data-cal-day');
    if (day) {
      state.cal.day = (state.cal.day === day ? '' : day);
      state.cal.ev = null;
      refreshCalParts();
      return;
    }
    var ev = el.getAttribute('data-cal-ev');
    if (ev !== null && ev !== undefined && ev !== '') {
      var idx = parseInt(ev, 10);
      if (state.cal.day) {
        state.cal.ev = (state.cal.ev === idx ? null : idx);
        refreshCalParts();
      }
      return;
    }
  });

  document.addEventListener('input', function (e) {
    var t = e.target;
    if (!t || t.id !== 'cal-q') return;
    state.cal.q = t.value;
    state.cal.ev = null;
    refreshCalParts();
  });

  function kickRefresh() {
    // 打开软件 / 回到前台：让后台把资讯、板块、行情、代理池、翻译全部重刷一遍
    return api('/api/refresh/all', { method: 'POST', body: {}, timeout: 12000 })
      .catch(function () { return null; });
  }

  function boot() {
    bindEvents();
    ensureGlobalShell();
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(function () { /* 不支持就算了 */ });
    }
    state.markets.auto = readStore(MK_AUTO_KEY) !== '0';
    if ($('mk-auto')) $('mk-auto').checked = state.markets.auto;
    var stored = readStore(DATE_KEY);
    applyDate(stored || localToday(), { reload: false });
    if ($('news-date')) $('news-date').value = state.news.date || '';
    renderReview();
    renderNews();
    // 只加载当前这个窗口：不再一开机把 5 个窗口的数据全拉一遍
    var fromHash = winFromHash();
    setWin(fromHash || readStore(WIN_KEY) || 'news', { push: false });
    // 初始可见区必须停在 01~03：多次兜底归零（浏览器会记住滚动位置），
    // 用户一旦碰过标签栏就不再干预
    [0, 60, 240, 600, 1200, 2000].forEach(function (ms) {
      setTimeout(function () {
        if (state.tabsTouched) return;
        var tk = $('tabs-track');
        if (tk && tk.scrollLeft) tk.scrollLeft = 0;
        if (document.documentElement.scrollLeft) document.documentElement.scrollLeft = 0;
        if (document.body && document.body.scrollLeft) document.body.scrollLeft = 0;
      }, ms);
    });
    refreshStatus().then(function (st) {
      if (!st || !st.today) return;
      if (!stored && st.today !== state.date) applyDate(st.today, { reload: false });
      maybeAutoSync();
    });
    setInterval(function () {
      if (!document.hidden) refreshStatus();
    }, 30000);
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        stopMarketTimer();
        stopGlobalTimer();
        stopNewsTimer();
        stopReviewTimer();
        stopCalTimer();
        stopFundsTimer();
        return;
      }
      refreshStatus();
      ensureWindow(state.win);   // 回到前台只刷当前窗口
      maybeAutoSync();
    });
    window.addEventListener('resize', syncTabPill);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
