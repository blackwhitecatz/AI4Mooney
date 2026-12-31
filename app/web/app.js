'use strict';

/* ======================================================================
 * AI4Mooney frontend — vanilla JS, no build step.
 * ====================================================================== */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const ACTION_LABEL = { buy: '买入', sell: '卖出', hold: '持有' };
const SIDE_LABEL = { buy: '买入', sell: '卖出' };
const DECISION_STATUS = { recorded: '已记录', order_created: '已生成订单', rejected_by_risk: '风控拦截' };
const ORDER_STATUS = { pending: '待执行', filled: '已成交', rejected: '已拒绝', canceled: '已取消' };
const RISK_FIELDS = [
  'max_position_pct', 'max_trade_pct', 'min_cash_pct',
  'max_drawdown_pct', 'stop_loss_pct', 'take_profit_pct',
];

const state = {
  dashboard: null,
  settings: null,
  onboarding: null,
  candidates: [],
  searchResults: [],
  selectedStock: null,
  chartDays: 180,
  showTradeMarkers: true,
  klineBars: [],
  klineTrades: [],
  onboardMode: 'guide',
  onboardTab: 'idea',
  selectedSectors: new Set(),
  sectorScored: false,
  sectorCandidates: [],
  scoreStatus: '',
  historyToken: 0,
  running: false,
  busy: false,
  klineChart: null,
  equityChart: null,
  toastTimer: null,
};

/* ---------------------------------------------------------------------- */
/* helpers                                                                 */
/* ---------------------------------------------------------------------- */
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

function fmtMoney(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return (n < 0 ? '-¥' : '¥') + Math.abs(n).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtNum(value, digits = 2) {
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(digits) : '—';
}

function fmtPrice(value) {
  if (value === null || value === undefined) return '—';
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(2) : '—';
}

function fmtPct(value, digits = 1, sign = true) {
  if (value === null || value === undefined) return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  const p = n * 100;
  return (sign && p > 0 ? '+' : '') + p.toFixed(digits) + '%';
}

function fmtScore(score) {
  if (!score || score.total === null || score.total === undefined) return '—';
  return (Number(score.total) * 100).toFixed(1);
}

function scoreClass(grade) {
  return { '高': 'high', '较高': 'good', '中等': 'mid', '偏低': 'low' }[grade] || 'low';
}

async function api(path, options = {}) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (options.body !== undefined) opts.headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error('无法连接本地服务，请确认服务仍在运行');
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (!res.ok) {
    let msg = '请求失败（' + res.status + '）';
    if (data && data.detail) {
      if (typeof data.detail === 'string') msg = data.detail;
      else if (Array.isArray(data.detail)) msg = data.detail.map((x) => (x && x.msg) || JSON.stringify(x)).join('；');
      else msg = JSON.stringify(data.detail);
    } else if (data && data.message) {
      msg = data.message;
    }
    throw new Error(msg);
  }
  return data;
}

function toast(message, type = 'info', duration = 3200) {
  const el = $('#toast');
  if (!el) return;
  el.textContent = message;
  el.className = 'toast ' + type;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => el.classList.add('hidden'), duration);
}

/* ---------------------------------------------------------------------- */
/* settings & banners                                                      */
/* ---------------------------------------------------------------------- */
async function loadSettings() {
  state.settings = await api('/api/settings');
  const s = state.settings;
  const rt = $('#run-time-input');
  if (rt && document.activeElement !== rt) rt.value = s.run_time || '15:10';
  const runTime = $('#run-time');
  if (runTime) runTime.textContent = '计划 ' + (s.run_time || '15:10') + ' · ' + (s.model || 'AI');
  renderSchedulerNote();
  renderBanners();
}

function renderSchedulerNote() {
  const note = $('#scheduler-note');
  const s = state.settings;
  if (!note || !s) return;
  const sch = s.scheduler || {};
  if (sch.installed) {
    note.innerHTML = '<span class="dot ok"></span>Windows 计划任务 <code>' + esc(sch.task_name) + '</code> 已安装：工作日 ' +
      esc(s.run_time) + ' 自动运行每日任务。修改时间后请重新运行 <code>scripts\\install_task.ps1</code> 让计划任务采用新时间。';
  } else {
    note.innerHTML = '<span class="dot warn"></span>尚未安装 Windows 计划任务。配置好密钥后，在项目根目录运行 <code>scripts\\install_task.ps1</code>（任务名 <code>' +
      esc(sch.task_name || 'AI4Mooney_Daily') + '</code>，默认工作日 ' + esc(s.run_time) + ' 自动运行）。';
  }
}

function renderBanners() {
  const banner = $('#banner');
  if (!banner) return;
  const notes = [];
  if (state.dashboard && state.dashboard.risk_off) {
    notes.push({ danger: true, html: '组合回撤已达到风控线，<strong>已暂停新买入</strong>（只允许卖出与持有），请留意风险设置与持仓。' });
  }
  if (state.settings && state.settings.keys) {
    const missing = [];
    if (!state.settings.keys.deepseek) missing.push('DeepSeek（DEEPSEEK_API_KEY）');
    if (!state.settings.keys.hithink) missing.push('Hithink（HITHINK_FINANCE_API_KEY）');
    if (missing.length) {
      notes.push({
        danger: false,
        html: '尚未配置 API Key：' + esc(missing.join('、')) + '。请在项目根目录将 <code>.env.example</code> 复制为 <code>.env</code> 并填入密钥，然后重启服务；未配置时无法运行每日任务、评分与搜索。',
      });
    }
  }
  if (!notes.length) {
    banner.className = 'banner hidden';
    banner.innerHTML = '';
    return;
  }
  banner.className = 'banner' + (notes.some((n) => n.danger) ? ' danger' : '');
  banner.innerHTML = notes.map((n) => '<div>' + n.html + '</div>').join('');
}

/* ---------------------------------------------------------------------- */
/* dashboard                                                               */
/* ---------------------------------------------------------------------- */
function updateRunButton() {
  const btn = $('#btn-run');
  if (!btn) return;
  btn.disabled = state.running;
  btn.textContent = state.running ? 'AI 决策运行中…' : '运行今日 AI 决策';
}

function updateRunBadge() {
  const badge = $('#run-badge');
  if (!badge) return;
  const d = state.dashboard;
  const run = d ? d.latest_run : null;
  badge.title = (run && run.message) ? run.message : '每日任务最近一次运行状态';
  if (state.running || (d && d.job_running)) {
    badge.textContent = 'AI 决策运行中…';
    badge.className = 'run-badge running';
    return;
  }
  if (!run) {
    badge.textContent = '尚未运行';
    badge.className = 'run-badge idle';
    return;
  }
  if (run.status === 'success') {
    const t = run.finished_at ? ' ' + String(run.finished_at).slice(11, 16) : '';
    badge.textContent = '上次成功 ' + (run.run_date || '') + t;
    badge.className = 'run-badge ok';
  } else if (run.status === 'failed') {
    badge.textContent = '上次运行失败 ' + (run.run_date || '');
    badge.className = 'run-badge fail';
  } else if (run.status === 'skipped') {
    badge.textContent = '上次跳过 ' + (run.run_date || '');
    badge.className = 'run-badge idle';
  } else {
    badge.textContent = '任务 ' + (run.status || '') + ' ' + (run.run_date || '');
    badge.className = 'run-badge running';
  }
}

async function loadDashboard() {
  const d = await api('/api/dashboard');
  state.dashboard = d;
  renderDashboard();
  ensureSelectedStock();
  renderEquity();
  await loadHistory();
}

function ensureSelectedStock() {
  const wl = (state.dashboard && state.dashboard.watchlist) || [];
  if (!state.selectedStock || !wl.some((x) => x.thscode === state.selectedStock)) {
    state.selectedStock = wl.length ? wl[0].thscode : null;
  }
  const item = wl.find((x) => x.thscode === state.selectedStock);
  const title = $('#kline-title');
  if (title) title.textContent = item ? item.name + '（' + item.thscode + '）日K线 · 前复权' : '行情';
  $$('#watchlist .watch-row').forEach((el) => {
    el.classList.toggle('active', el.dataset.code === state.selectedStock);
  });
  $$('#chart-days button').forEach((b) => {
    b.classList.toggle('active', Number(b.dataset.days) === state.chartDays);
  });
}

function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;
  const acc = d.account;
  const risk = d.risk;

  // stat cards
  $('#s-equity').textContent = fmtMoney(acc.total_equity);
  $('#s-nav').textContent = '净值 ' + Number(acc.nav).toFixed(4) + ' · 初始 ' + fmtMoney(acc.initial_capital);
  $('#s-cash').textContent = fmtMoney(acc.cash);
  const weight = acc.total_equity > 0 ? acc.market_value / acc.total_equity : 0;
  $('#s-cash-sub').textContent = '持仓市值 ' + fmtMoney(acc.market_value) + ' · 仓位 ' + (weight * 100).toFixed(1) + '%';
  const pnl = acc.total_equity - acc.initial_capital;
  const pnlPct = acc.initial_capital ? pnl / acc.initial_capital : 0;
  const pnlEl = $('#s-pnl');
  pnlEl.textContent = (pnl > 0 ? '+' : '') + fmtMoney(pnl);
  pnlEl.classList.remove('pos', 'neg');
  if (pnl > 0) pnlEl.classList.add('pos');
  if (pnl < 0) pnlEl.classList.add('neg');
  $('#s-pnl-sub').textContent = '收益率 ' + fmtPct(pnlPct, 2);
  const ddEl = $('#s-dd');
  ddEl.textContent = fmtPct(acc.drawdown, 2, false);
  ddEl.classList.remove('pos', 'neg');
  if (d.risk_off) ddEl.classList.add('neg');
  $('#s-dd-sub').textContent = '回撤上限 ' + fmtPct(risk.max_drawdown_pct, 0, false) + (d.risk_off ? ' · 已触发，禁止买入' : '');

  renderBanners();
  updateRunBadge();

  // watchlist
  const wl = d.watchlist || [];
  $('#watch-count').textContent = wl.length + ' / 5';
  const wlEl = $('#watchlist');
  if (!wl.length) {
    wlEl.innerHTML = '<div class="empty">观察池为空，点击右上角“观察池管理”添加 1–5 只股票。</div>';
  } else {
    wlEl.innerHTML = wl.map((item) => {
      const score = item.score;
      const chg = item.change_pct;
      const chgCls = chg === null || chg === undefined ? 'muted' : (chg >= 0 ? 'pos' : 'neg');
      const dec = item.latest_decision;
      const pos = item.position;
      const statusTag = pos ? '' : '<span class="tag muted-tag">空仓</span>';
      let holdingHtml = '';
      if (pos) {
        const pnl = Number(pos.pnl || 0);
        const pnlCls = pnl > 0 ? 'pos' : (pnl < 0 ? 'neg' : '');
        const pnlTxt = (pnl > 0 ? '+' : '') + fmtMoney(pnl) + ' (' + fmtPct(pos.pnl_pct, 2) + ')';
        holdingHtml = '<div class="wl-holding">' +
          '<span>持仓 <strong>' + Number(pos.shares) + ' 股</strong></span>' +
          '<span>市值 <strong>' + fmtMoney(pos.market_value) + '</strong></span>' +
          '<span>仓位 <strong>' + fmtPct(pos.weight, 1, false) + '</strong></span>' +
          '<span>成本 <strong>' + fmtPrice(pos.avg_cost) + '</strong></span>' +
          '<span class="' + pnlCls + '">浮动盈亏 <strong>' + pnlTxt + '</strong></span>' +
        '</div>';
      }
      const decTag = dec
        ? '<span class="tag act-' + esc(dec.action) + '">' + esc(ACTION_LABEL[dec.action] || dec.action) +
          (dec.quantity ? ' ' + Number(dec.quantity) + '股' : '') + '</span>'
        : '';
      const scoreChip = score
        ? '<span class="score-chip ' + scoreClass(score.grade) + '" title="做T适配度（0–100）">' + fmtScore(score) + ' <small>做T分 · ' + esc(score.grade || '') + '</small></span>'
        : '<span class="score-chip low">— <small>未评估</small></span>';
      return '<div class="watch-row' + (item.thscode === state.selectedStock ? ' active' : '') + '" data-code="' + esc(item.thscode) + '" role="button" tabindex="0">' +
        '<div class="wl-main">' +
          '<div class="wl-name"><strong>' + esc(item.name) + '</strong><span class="wl-code">' + esc(item.thscode) + ' · ' + esc(item.sector || '') + '</span></div>' +
          '<div class="wl-price"><strong>' + (item.price === null || item.price === undefined ? '—' : fmtPrice(item.price)) + '</strong>' +
            '<span class="' + chgCls + '">' + (chg === null || chg === undefined ? '—' : fmtPct(chg, 2)) + '</span></div>' +
        '</div>' +
        '<div class="wl-tags">' + scoreChip + statusTag + decTag + '</div>' +
        holdingHtml +
      '</div>';
    }).join('');
  }

  // recent decisions
  const decs = d.recent_decisions || [];
  const decEl = $('#decisions');
  if (!decs.length) {
    decEl.innerHTML = '<div class="empty">还没有决策记录。点击右上角“运行今日 AI 决策”生成第一条。</div>';
  } else {
    decEl.innerHTML = decs.slice(0, 15).map((dec) => {
      const act = ACTION_LABEL[dec.action] || dec.action;
      const date = dec.signal_date || String(dec.created_at || '').slice(0, 10);
      const status = DECISION_STATUS[dec.status] || dec.status || '';
      const src = dec.source === 'risk' ? '风控规则' : (dec.model || 'AI');
      const conf = dec.confidence !== null && dec.confidence !== undefined
        ? ' · 置信度 ' + Math.round(Number(dec.confidence) * 100) + '%' : '';
      return '<div class="dec-row">' +
        '<div class="dec-top">' +
          '<span class="tag act-' + esc(dec.action) + '">' + esc(act) + '</span>' +
          '<strong>' + esc(dec.name || dec.stock_name || dec.thscode) + '</strong>' +
          '<span class="dec-date">' + esc(date || '') + '</span>' +
          (dec.quantity ? '<span class="dec-qty">' + Number(dec.quantity) + ' 股</span>' : '') +
          '<span class="status-pill st-' + esc(dec.status || '') + '">' + esc(status) + '</span>' +
        '</div>' +
        '<p class="dec-reason">' + esc(dec.reason || '—') + '</p>' +
        (dec.invalidation ? '<p class="dec-invalid">失效条件：' + esc(dec.invalidation) + '</p>' : '') +
        (dec.risk_note ? '<p class="dec-risk">风控：' + esc(dec.risk_note) + '</p>' : '') +
        '<div class="dec-foot"><span class="muted">' + esc(src) + conf + '</span>' +
          '<button type="button" class="link-btn" data-detail="' + Number(dec.id) + '">详情</button></div>' +
      '</div>';
    }).join('');
  }

  // pending orders
  const orders = d.pending_orders || [];
  $('#orders').innerHTML = orders.length
    ? orders.map((o) => '<div class="order-row">' +
        '<span class="tag side-' + esc(o.side) + '">' + esc(SIDE_LABEL[o.side] || o.side) + '</span>' +
        '<strong>' + esc(o.name || o.thscode) + '</strong>' +
        '<span>' + Number(o.quantity) + ' 股</span>' +
        '<span class="muted">信号日 ' + esc(o.signal_date || '—') + ' · 等待下一交易日开盘</span>' +
        '<span class="status-pill st-' + esc(o.status) + '">' + esc(ORDER_STATUS[o.status] || o.status) + '</span>' +
      '</div>').join('')
    : '<div class="empty small">没有待执行订单。AI 决策在下一个交易日开盘按虚拟成交规则执行。</div>';

  // recent trades
  const trades = (d.recent_trades || []).slice(0, 10);
  if (!trades.length) {
    $('#trades').innerHTML = '<div class="empty small">还没有成交记录。</div>';
  } else {
    const rows = trades.map((t) => {
      const pnlNum = t.realized_pnl === null || t.realized_pnl === undefined ? null : Number(t.realized_pnl);
      const pnlCls = pnlNum === null ? '' : (pnlNum > 0 ? 'pos' : (pnlNum < 0 ? 'neg' : ''));
      const pnlTxt = pnlNum === null ? '—' : ((pnlNum > 0 ? '+' : '') + fmtPrice(pnlNum));
      return '<tr>' +
        '<td>' + esc(t.trade_date || '') + '</td>' +
        '<td><strong>' + esc(t.name || t.thscode) + '</strong></td>' +
        '<td><span class="tag side-' + esc(t.side) + '">' + esc(SIDE_LABEL[t.side] || t.side) + '</span></td>' +
        '<td>' + Number(t.quantity) + '</td>' +
        '<td>' + fmtPrice(t.price) + '</td>' +
        '<td>' + fmtPrice(t.fee) + '</td>' +
        '<td class="' + pnlCls + '">' + pnlTxt + '</td>' +
      '</tr>';
    }).join('');
    $('#trades').innerHTML = '<div class="table-wrap"><table class="table"><thead><tr>' +
      '<th>日期</th><th>股票</th><th>方向</th><th>数量</th><th>成交价</th><th>费用</th><th>已实现盈亏</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div>';
  }

  // risk form
  if (risk) {
    for (const f of RISK_FIELDS) {
      const el = document.getElementById('risk-' + f);
      if (el) el.value = Math.round(Number(risk[f]) * 1000) / 10;
    }
  }
}

/* ---------------------------------------------------------------------- */
/* charts                                                                  */
/* ---------------------------------------------------------------------- */
function showKlineEmpty(message) {
  const empty = $('#kline-empty');
  empty.textContent = message;
  empty.classList.remove('hidden');
  $('#kline').classList.add('hidden');
}

function showEquityEmpty(message) {
  const empty = $('#equity-empty');
  empty.textContent = message;
  empty.classList.remove('hidden');
  $('#equity-chart').classList.add('hidden');
}

async function loadHistory() {
  const code = state.selectedStock;
  if (!code) {
    showKlineEmpty('请在观察池中选择一只股票查看日K线');
    return;
  }
  const token = ++state.historyToken;
  try {
    const data = await api('/api/stocks/' + encodeURIComponent(code) + '/history?limit=' + state.chartDays);
    if (token !== state.historyToken) return;
    if (!data.bars || !data.bars.length) {
      state.klineBars = [];
      state.klineTrades = [];
      showKlineEmpty('暂无行情数据：运行一次评分或每日任务后生成');
      return;
    }
    state.klineBars = data.bars;
    state.klineTrades = Array.isArray(data.trades) ? data.trades : [];
    renderKline(data.bars);
  } catch (e) {
    if (token === state.historyToken) {
      state.klineBars = [];
      state.klineTrades = [];
      showKlineEmpty('行情加载失败：' + e.message);
    }
  }
}

function selectStock(code) {
  if (!code) return;
  state.selectedStock = code;
  ensureSelectedStock();
  loadHistory();
}

function renderKline(bars) {
  const chartEl = $('#kline');
  const emptyEl = $('#kline-empty');
  if (typeof echarts === 'undefined') {
    emptyEl.textContent = '图表库加载失败（vendor/echarts.min.js 未加载）';
    emptyEl.classList.remove('hidden');
    chartEl.classList.add('hidden');
    return;
  }
  emptyEl.classList.add('hidden');
  chartEl.classList.remove('hidden');
  if (!state.klineChart) state.klineChart = echarts.init(chartEl);
  state.klineChart.resize();

  const dates = bars.map((b) => b.trade_date);
  const kdata = bars.map((b) => [Number(b.open), Number(b.close), Number(b.low), Number(b.high)]);
  const closes = bars.map((b) => Number(b.close));
  const ma = (n) => closes.map((_, i) => {
    if (i < n - 1) return null;
    let sum = 0;
    for (let j = i - n + 1; j <= i; j++) sum += closes[j];
    return Number((sum / n).toFixed(2));
  });
  const volumes = bars.map((b) => ({
    value: Number(b.volume),
    itemStyle: { color: Number(b.close) >= Number(b.open) ? 'rgba(217,65,65,.55)' : 'rgba(15,153,110,.55)' },
  }));
  const startPct = bars.length > 120 ? 100 - (120 / bars.length) * 100 : 0;
  const trades = Array.isArray(state.klineTrades) ? state.klineTrades : [];
  const dateIndex = new Map(dates.map((d, i) => [d, i]));
  const tradesByDate = new Map();
  trades.forEach((t) => {
    if (!t || !dateIndex.has(t.trade_date)) return;
    const list = tradesByDate.get(t.trade_date) || [];
    list.push(t);
    tradesByDate.set(t.trade_date, list);
  });
  const markerData = [];
  if (state.showTradeMarkers) {
    const seen = new Set();
    trades.forEach((t) => {
      if (!t || !dateIndex.has(t.trade_date)) return;
      const side = String(t.side || '').toLowerCase();
      const idx = dateIndex.get(t.trade_date);
      const bar = bars[idx];
      if ((side !== 'buy' && side !== 'sell') || !bar || !(Number(t.quantity) > 0)) return;
      const key = t.trade_date + '|' + side;
      if (seen.has(key)) return;
      seen.add(key);
      const isBuy = side === 'buy';
      const price = Number(isBuy ? bar.low : bar.high);
      if (!Number.isFinite(price)) return;
      markerData.push({
        value: [idx, price],
        symbolOffset: [0, isBuy ? 16 : -16],
        itemStyle: { color: isBuy ? '#d94141' : '#109868', borderColor: '#ffffff', borderWidth: 2 },
        label: { show: true, position: 'inside', formatter: isBuy ? 'B' : 'S', color: '#ffffff', fontWeight: 700, fontSize: 11 },
      });
    });
  }

  const option = {
    animation: false,
    backgroundColor: 'transparent',
    legend: {
      data: ['日K', 'MA5', 'MA20', 'MA60'],
      top: 0,
      left: 4,
      icon: 'roundRect',
      itemWidth: 12,
      itemHeight: 5,
      itemGap: 14,
      textStyle: { color: '#64748b', fontSize: 11 },
    },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'cross' },
      confine: true,
      backgroundColor: 'rgba(15,23,42,0.92)',
      borderWidth: 0,
      padding: [8, 12],
      textStyle: { color: '#e2e8f0', fontSize: 12 },
      formatter: (params) => {
        if (!params || !params.length) return '';
        const priceParam = params.find((p) => p.seriesName === '日K') || params[0];
        const idx = priceParam.dataIndex;
        const b = bars[idx];
        if (!b) return '';
        const prev = idx > 0 ? Number(bars[idx - 1].close) : Number(b.open);
        const chg = prev ? (Number(b.close) / prev - 1) * 100 : 0;
        let html = '<div style="font-weight:600;margin-bottom:4px">' + esc(b.trade_date) + '</div>' +
          '<div>开盘 ' + Number(b.open).toFixed(2) + '　收盘 ' + Number(b.close).toFixed(2) + '</div>' +
          '<div>最高 ' + Number(b.high).toFixed(2) + '　最低 ' + Number(b.low).toFixed(2) + '</div>' +
          '<div>涨跌 ' + (chg >= 0 ? '+' : '') + chg.toFixed(2) + '%　成交量 ' + Number(b.volume).toLocaleString('zh-CN') + '</div>';
        if (state.showTradeMarkers) {
          const dayTrades = tradesByDate.get(b.trade_date) || [];
          html += dayTrades.map((t) => {
            const isBuy = String(t.side || '').toLowerCase() === 'buy';
            return '<div style="margin-top:2px;color:' + (isBuy ? '#fca5a5' : '#6ee7b7') + '">' +
              (isBuy ? 'B 买入' : 'S 卖出') + ' ' + Number(t.quantity || 0).toLocaleString('zh-CN') + '股 @ ' +
              Number(t.price || 0).toFixed(2) + '</div>';
          }).join('');
        }
        return html;
      },
    },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: 56, right: 16, top: 36, height: '54%' },
      { left: 56, right: 16, top: '76%', height: '15%' },
    ],
    xAxis: [
      {
        type: 'category',
        data: dates,
        boundaryGap: true,
        axisLine: { lineStyle: { color: '#cbd5e1' } },
        axisTick: { show: false },
        axisLabel: { show: false },
        splitLine: { show: false },
      },
      {
        type: 'category',
        gridIndex: 1,
        data: dates,
        boundaryGap: true,
        axisLine: { lineStyle: { color: '#cbd5e1' } },
        axisTick: { show: false },
        axisLabel: { color: '#94a3b8', fontSize: 10 },
        splitLine: { show: false },
      },
    ],
    yAxis: [
      {
        scale: true,
        splitLine: { lineStyle: { color: '#eef2f7' } },
        axisLabel: { color: '#64748b', fontSize: 10, formatter: (v) => Number(v).toFixed(2) },
        axisLine: { show: false },
      },
      {
        gridIndex: 1,
        scale: true,
        splitNumber: 2,
        axisLabel: { show: false },
        axisLine: { show: false },
        splitLine: { show: false },
      },
    ],
    dataZoom: [{ type: 'inside', xAxisIndex: [0, 1], start: startPct, end: 100 }],
    series: [
      {
        name: '日K',
        type: 'candlestick',
        data: kdata,
        itemStyle: { color: '#d94141', color0: '#109868', borderColor: '#d94141', borderColor0: '#109868' },
      },
      { name: 'MA5', type: 'line', data: ma(5), smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#f59e0b' }, itemStyle: { color: '#f59e0b' } },
      { name: 'MA20', type: 'line', data: ma(20), smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#2457f5' }, itemStyle: { color: '#2457f5' } },
      { name: 'MA60', type: 'line', data: ma(60), smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#8b5cf6' }, itemStyle: { color: '#8b5cf6' } },
      { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: volumes, barWidth: '55%' },
    ].concat(markerData.length ? [{
      name: '买卖点',
      type: 'scatter',
      xAxisIndex: 0,
      yAxisIndex: 0,
      clip: false,
      z: 10,
      symbol: 'circle',
      symbolSize: 22,
      data: markerData,
    }] : []),
  };
  state.klineChart.setOption(option, true);
}

function renderEquity() {
  const eq = (state.dashboard && state.dashboard.equity) || [];
  const chartEl = $('#equity-chart');
  const emptyEl = $('#equity-empty');
  if (!eq.length) {
    showEquityEmpty('尚无净值快照，首次运行每日任务后生成');
    return;
  }
  if (typeof echarts === 'undefined') {
    emptyEl.textContent = '图表库加载失败（vendor/echarts.min.js 未加载）';
    emptyEl.classList.remove('hidden');
    chartEl.classList.add('hidden');
    return;
  }
  emptyEl.classList.add('hidden');
  chartEl.classList.remove('hidden');
  if (!state.equityChart) state.equityChart = echarts.init(chartEl);
  state.equityChart.resize();

  const dates = eq.map((r) => r.trade_date);
  const navs = eq.map((r) => Number(r.nav));
  const option = {
    animation: false,
    backgroundColor: 'transparent',
    grid: { left: 54, right: 18, top: 26, bottom: 30 },
    tooltip: {
      trigger: 'axis',
      confine: true,
      backgroundColor: 'rgba(15,23,42,0.92)',
      borderWidth: 0,
      padding: [8, 12],
      textStyle: { color: '#e2e8f0', fontSize: 12 },
      formatter: (params) => {
        if (!params || !params.length) return '';
        const row = eq[params[0].dataIndex];
        if (!row) return '';
        return '<div style="font-weight:600;margin-bottom:4px">' + esc(row.trade_date) + '</div>' +
          '<div>净值 ' + Number(row.nav).toFixed(4) + '</div>' +
          '<div>总资产 ' + esc(fmtMoney(row.total_equity)) + '</div>' +
          '<div>回撤 ' + fmtPct(row.drawdown, 2, false) + '</div>';
      },
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: dates,
      axisLine: { lineStyle: { color: '#cbd5e1' } },
      axisTick: { show: false },
      axisLabel: { color: '#94a3b8', fontSize: 10 },
    },
    yAxis: {
      type: 'value',
      scale: true,
      splitLine: { lineStyle: { color: '#eef2f7' } },
      axisLabel: { color: '#64748b', fontSize: 10, formatter: (v) => Number(v).toFixed(3) },
      axisLine: { show: false },
    },
    series: [{
      name: '净值',
      type: 'line',
      smooth: true,
      showSymbol: eq.length < 15,
      symbol: 'circle',
      symbolSize: 5,
      data: navs,
      lineStyle: { width: 2.5, color: '#2457f5' },
      itemStyle: { color: '#2457f5' },
      areaStyle: {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: 'rgba(36,87,245,0.24)' },
          { offset: 1, color: 'rgba(36,87,245,0.01)' },
        ]),
      },
    }],
  };
  state.equityChart.setOption(option, true);
}

/* ---------------------------------------------------------------------- */
/* actions: run daily job, save risk, save run time                        */
/* ---------------------------------------------------------------------- */
async function runDaily() {
  if (state.running) return;
  state.running = true;
  updateRunButton();
  const badge = $('#run-badge');
  if (badge) { badge.textContent = 'AI 决策运行中…'; badge.className = 'run-badge running'; }
  toast('每日任务开始：拉取行情 → 执行待处理订单 → DeepSeek 决策 → 生成新订单，约需 30–90 秒', 'info', 5000);
  try {
    const res = await api('/api/run/daily', { method: 'POST', body: JSON.stringify({ force: false }) });
    if (res.status === 'skipped') {
      toast(res.message || '今日任务已跳过', 'info', 8000);
    } else if (res.status === 'success') {
      toast('完成：' + (res.message || '每日任务已结束'), 'success', 9000);
    } else {
      toast(res.message || '任务已结束', 'info', 6000);
    }
  } catch (e) {
    toast(e.message || '任务运行失败', 'error', 9000);
  } finally {
    state.running = false;
    updateRunButton();
    try { await loadSettings(); } catch (e) { /* ignore */ }
    try { await loadDashboard(); } catch (e) { toast(e.message, 'error', 6000); }
  }
}

async function saveRisk(ev) {
  ev.preventDefault();
  const form = $('#risk-form');
  const body = {};
  for (const el of form.querySelectorAll('input[name]')) {
    const v = Number(el.value);
    if (el.value === '' || !Number.isFinite(v)) {
      const label = el.closest('.field').querySelector('label');
      toast('请输入有效的“' + (label ? label.textContent.trim() : el.name) + '”', 'error');
      el.focus();
      return;
    }
    body[el.name] = Math.round(v * 100) / 10000;
  }
  try {
    await api('/api/risk', { method: 'PUT', body: JSON.stringify(body) });
    toast('风控参数已保存', 'success');
    await loadDashboard();
  } catch (e) {
    toast(e.message, 'error', 6000);
  }
}

async function saveRunTime() {
  const inp = $('#run-time-input');
  const val = inp.value;
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(val)) {
    toast('请选择有效的时间（HH:MM）', 'error');
    return;
  }
  if (val < '15:10') {
    toast('每日运行时间不得早于 15:10（北京时间收盘后）', 'error');
    return;
  }
  try {
    const res = await api('/api/settings', { method: 'PUT', body: JSON.stringify({ run_time: val }) });
    toast('运行时间已保存为 ' + res.run_time + '（' + (res.note || '') + '）', 'success', 6000);
    await loadSettings();
  } catch (e) {
    toast(e.message, 'error', 6000);
  }
}

/* ---------------------------------------------------------------------- */
/* onboarding / watchlist management                                       */
/* ---------------------------------------------------------------------- */
function readSelectedCodes() {
  return new Set(((state.onboarding && state.onboarding.watchlist) || []).map((w) => w.thscode));
}

async function openOnboarding(mode) {
  state.onboardMode = mode;
  state.onboardTab = 'idea';
  state.searchResults = [];
  state.selectedSectors = new Set();
  state.sectorScored = false;
  state.sectorCandidates = [];
  state.scoreStatus = '';
  const input = $('#search-input');
  if (input) input.value = '';
  try {
    const [onb, cand] = await Promise.all([api('/api/onboarding'), api('/api/candidates')]);
    state.onboarding = onb;
    state.candidates = cand.candidates || [];
  } catch (e) {
    toast(e.message, 'error', 5500);
    return;
  }
  $('#onboard-title').textContent = mode === 'guide' ? '建立你的观察池' : '管理观察池';
  $('#onboard-close').classList.toggle('hidden', mode !== 'manage');
  $('#onboard-done').textContent = mode === 'guide' ? '完成，进入仪表盘' : '完成';
  $('#onboarding').classList.remove('hidden');
  document.body.classList.add('no-scroll');
  switchOnboardTab('idea');
  renderOnboarding();
}

function closeOnboarding() {
  if (state.onboardMode !== 'manage') return;
  $('#onboarding').classList.add('hidden');
  document.body.classList.remove('no-scroll');
  loadDashboard().catch((e) => toast(e.message, 'error', 5000));
}

async function finishOnboarding() {
  const wl = (state.onboarding && state.onboarding.watchlist) || [];
  if (!wl.length) {
    toast('请至少选择 1 只股票再加入观察池', 'info');
    return;
  }
  $('#onboarding').classList.add('hidden');
  document.body.classList.remove('no-scroll');
  state.searchResults = [];
  try {
    await loadDashboard();
  } catch (e) {
    toast(e.message, 'error', 6000);
  }
}

function switchOnboardTab(tab) {
  state.onboardTab = tab;
  $$('#onboard-tabs .tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  ['idea', 'sector', 'default'].forEach((t) => {
    const panel = document.getElementById('tab-' + t);
    if (panel) panel.classList.toggle('hidden', t !== tab);
  });
}

function resultCard(item) {
  const code = item.thscode;
  const added = readSelectedCodes().has(code);
  const full = ((state.onboarding && state.onboarding.watchlist) || []).length >= 5;
  const score = item.score || null;
  const comps = score && score.components && score.components.length
    ? score.components.map((c) => {
        const pct = Math.max(4, Math.round(Number(c.score || 0) * 100));
        return '<div class="comp" title="' + esc(c.detail || '') + '">' +
          '<span class="comp-label">' + esc(c.label || c.key || '') + '</span>' +
          '<div class="bar"><i style="width:' + pct + '%"></i></div>' +
          '<span class="comp-val">' + Math.round(Number(c.score || 0) * 100) + '</span>' +
        '</div>';
      }).join('')
    : '<p class="muted small">暂无评分：点击“评估”后用近 3 年日线计算做T适配度。</p>';
  const m = (score && score.metrics) || {};
  const metrics = score
    ? '<span>均振幅 ' + fmtNum(m.avg_amp_pct) + '%</span>' +
      '<span>年化波动 ' + fmtNum(m.ann_vol_pct) + '%</span>' +
      '<span>20日均成交额 ' + fmtNum((Number(m.avg_turnover_20d) || 0) / 1e8) + ' 亿</span>'
    : '';
  const btn = added
    ? '<button type="button" class="btn small soft" disabled>已加入</button>'
    : '<button type="button" class="btn small primary" data-add="' + esc(code) + '"' + (full ? ' disabled title="观察池最多 5 只"' : '') + '>加入观察池</button>';
  const head = item.is_default ? '<span class="tag muted-tag">默认组合</span>' : '';
  return '<div class="res-card' + (added ? ' added' : '') + '">' +
    '<div class="res-head">' +
      '<div><strong>' + esc(item.name) + '</strong><span class="res-code">' + esc(code) + ' · ' + esc(item.sector || '其他') + '</span></div>' +
      (score ? '<span class="score-pill ' + scoreClass(score.grade) + '">' + fmtScore(score) + '<small>' + esc(score.grade || '') + '</small></span>' : '') +
    '</div>' +
    comps +
    '<div class="res-metrics">' + metrics + '</div>' +
    '<div class="res-foot">' + head + btn + '</div>' +
  '</div>';
}

function renderOnboarding() {
  const onb = state.onboarding;
  if (!onb) return;
  const wl = onb.watchlist || [];
  $('#selected-count').textContent = wl.length;
  $('#selected-chips').innerHTML = wl.length
    ? wl.map((w) => '<span class="chip">' + esc(w.name) + ' <small>' + esc(w.thscode) + '</small>' +
        '<button type="button" data-remove="' + esc(w.thscode) + '" title="移出观察池" aria-label="移出 ' + esc(w.name) + '">×</button></span>').join('')
    : '<span class="muted small">还没有选择股票</span>';

  const candMap = new Map((state.candidates || []).map((c) => [c.thscode, c]));

  // idea tab
  const ideaSource = state.searchResults.length ? state.searchResults : (state.candidates || []);
  const ideaList = ideaSource.map((it) => ({ ...it, score: (candMap.get(it.thscode) || it).score || null }));
  $('#idea-hint').textContent = state.searchResults.length ? '搜索结果：' : '常用候选（6 位代码或名称可搜索全市场）';
  $('#search-results').innerHTML = ideaList.length
    ? ideaList.map((it) => resultCard(it)).join('')
    : '<div class="empty small">没有找到匹配的股票，试试输入 6 位代码，例如 600036。</div>';

  // sector tab
  $('#sector-chips').innerHTML = (onb.sectors || []).map((s) =>
    '<button type="button" class="chip sector-chip' + (state.selectedSectors.has(s.name) ? ' active' : '') +
      '" data-sector="' + esc(s.name) + '">' + esc(s.name) + ' <small>' + Number(s.count) + '只</small></button>'
  ).join('');
  $('#score-status').textContent = state.scoreStatus || '';
  let sectorHtml;
  if (!state.sectorScored) {
    sectorHtml = '<div class="empty small">先选择板块并点击“评估所选板块”，系统会用近 3 年日线计算做T适配度。</div>';
  } else if (!state.sectorCandidates.length) {
    sectorHtml = '<div class="empty small">所选板块暂无候选，或评估未成功。</div>';
  } else {
    sectorHtml = state.sectorCandidates.map((c) => resultCard(c)).join('');
  }
  $('#sector-results').innerHTML = sectorHtml;

  // default tab
  const defList = (onb.default_watchlist || []).map((d) => ({
    ...d,
    is_default: true,
    score: (candMap.get(d.thscode) || {}).score || null,
  }));
  $('#default-results').innerHTML = defList.map((it) => resultCard(it)).join('');

  // footer
  const hint = $('#onboard-hint');
  if (!wl.length) hint.textContent = '至少选择 1 只股票（最多 5 只）。';
  else if (wl.length < 5) hint.textContent = '已选 ' + wl.length + ' 只，可继续添加，最多 5 只。';
  else hint.textContent = '已选满 5 只，可移除后替换。';
  $('#onboard-done').disabled = !wl.length;
}

async function refreshCandidateCache() {
  const data = await api('/api/candidates');
  state.candidates = data.candidates || [];
}

async function addWatch(code) {
  if (!code || state.busy) return;
  if (readSelectedCodes().has(code)) return;
  state.busy = true;
  try {
    const res = await api('/api/watchlist', { method: 'POST', body: JSON.stringify({ thscode: code }) });
    state.onboarding.watchlist = res.watchlist || [];
    state.onboarding.has_watchlist = state.onboarding.watchlist.length > 0;
    toast('已加入观察池：' + ((res.item && res.item.name) || code), 'success');
    renderOnboarding();
  } catch (e) {
    toast(e.message, 'error', 5500);
  } finally {
    state.busy = false;
  }
}

async function removeWatch(code) {
  if (!code || state.busy) return;
  state.busy = true;
  try {
    const res = await api('/api/watchlist/' + encodeURIComponent(code), { method: 'DELETE' });
    state.onboarding.watchlist = res.watchlist || [];
    state.onboarding.has_watchlist = state.onboarding.watchlist.length > 0;
    toast('已移出观察池', 'success');
    renderOnboarding();
  } catch (e) {
    toast(e.message, 'error', 5500);
  } finally {
    state.busy = false;
  }
}

function onResultClick(ev) {
  const btn = ev.target.closest('[data-add]');
  if (btn && !btn.disabled) addWatch(btn.dataset.add);
}

async function doSearch() {
  const input = $('#search-input');
  const q = input.value.trim();
  if (!q) {
    state.searchResults = [];
    renderOnboarding();
    return;
  }
  const btn = $('#search-btn');
  btn.disabled = true;
  btn.textContent = '搜索中…';
  try {
    const data = await api('/api/stocks/search?q=' + encodeURIComponent(q));
    state.searchResults = data.results || [];
    if (!state.searchResults.length) toast('没有找到匹配的股票，试试 6 位代码', 'info');
    renderOnboarding();
  } catch (e) {
    toast(e.message, 'error', 5500);
  } finally {
    btn.disabled = false;
    btn.textContent = '搜索';
  }
}

function scoreValue(c) {
  return (c && c.score && Number.isFinite(Number(c.score.total))) ? Number(c.score.total) : -1;
}

async function scoreSelectedSectors() {
  const sectors = Array.from(state.selectedSectors);
  if (!sectors.length) {
    toast('请先选择至少一个板块', 'info');
    return;
  }
  const btn = $('#btn-score');
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = '评估中…';
  state.scoreStatus = '正在拉取近 3 年日线并计算评分（首次约 10–30 秒）…';
  renderOnboarding();
  try {
    const res = await api('/api/scores/refresh', { method: 'POST', body: JSON.stringify({ sectors }) });
    await refreshCandidateCache();
    state.sectorCandidates = state.candidates
      .filter((c) => sectors.includes(c.sector))
      .sort((a, b) => scoreValue(b) - scoreValue(a));
    state.sectorScored = true;
    const failed = (res.failed || []).length;
    state.scoreStatus = '已评估 ' + state.sectorCandidates.length + ' 只（本次请求 ' + (res.fetched ?? 0) + ' 只，失败 ' + failed + ' 只）';
    toast('板块评分完成', 'success');
  } catch (e) {
    state.scoreStatus = '';
    toast(e.message, 'error', 6500);
  } finally {
    btn.disabled = false;
    btn.textContent = '评估所选板块';
    renderOnboarding();
  }
}

async function adoptDefault() {
  const btn = $('#btn-adopt-default');
  if (btn.disabled) return;
  const defaults = (state.onboarding && state.onboarding.default_watchlist) || [];
  const existing = readSelectedCodes();
  const toAdd = defaults.filter((d) => !existing.has(d.thscode));
  if (existing.size + toAdd.length > 5) {
    toast('当前已选股票加上默认组合会超过 5 只，请先移除部分股票', 'info', 5000);
    return;
  }
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = '正在采用…';
  try {
    for (const d of toAdd) {
      const res = await api('/api/watchlist', { method: 'POST', body: JSON.stringify({ thscode: d.thscode }) });
      state.onboarding.watchlist = res.watchlist || state.onboarding.watchlist;
    }
    state.onboarding.has_watchlist = state.onboarding.watchlist.length > 0;
    renderOnboarding();
    const sectors = Array.from(new Set((state.onboarding.watchlist || []).map((w) => w.sector).filter(Boolean)));
    if (sectors.length) {
      toast('默认组合已加入，正在评估做T适配度…', 'info', 3500);
      try {
        await api('/api/scores/refresh', { method: 'POST', body: JSON.stringify({ sectors }) });
        await refreshCandidateCache();
        toast('做T适配度评估完成', 'success');
      } catch (e) {
        toast('已加入默认组合，但评分失败：' + e.message, 'info', 6500);
      }
    }
  } catch (e) {
    toast(e.message, 'error', 6000);
  } finally {
    btn.disabled = false;
    btn.textContent = old;
    renderOnboarding();
  }
}

/* ---------------------------------------------------------------------- */
/* decision detail                                                         */
/* ---------------------------------------------------------------------- */
async function openDetail(id) {
  try {
    const res = await api('/api/decisions/' + id);
    const dec = res.decision;
    $('#detail-title').textContent = (dec.stock_name || dec.thscode) + ' · ' + (ACTION_LABEL[dec.action] || dec.action);
    const conf = dec.confidence !== null && dec.confidence !== undefined ? Math.round(Number(dec.confidence) * 100) + '%' : '—';
    $('#detail-subtitle').textContent = '决策日期 ' + (dec.signal_date || '—') + ' · ' + (dec.source === 'risk' ? '风控规则' : (dec.model || 'AI')) + ' · 置信度 ' + conf;
    let inputHtml = dec.input_json || '（无）';
    try { inputHtml = JSON.stringify(JSON.parse(dec.input_json), null, 2); } catch (e) { /* keep raw */ }
    let raw = dec.raw_response || '（无）';
    try { raw = JSON.stringify(JSON.parse(dec.raw_response), null, 2); } catch (e) { /* keep raw */ }
    $('#detail-body').innerHTML =
      '<div class="detail-grid">' +
        '<div class="detail-item"><span>动作</span><strong>' + esc(ACTION_LABEL[dec.action] || dec.action) + '</strong></div>' +
        '<div class="detail-item"><span>数量</span><strong>' + (dec.quantity !== null && dec.quantity !== undefined ? Number(dec.quantity) + ' 股' : '—') + '</strong></div>' +
        '<div class="detail-item"><span>状态</span><strong>' + esc(DECISION_STATUS[dec.status] || dec.status || '—') + '</strong></div>' +
        '<div class="detail-item"><span>提示词版本</span><strong>' + esc(dec.prompt_version || '—') + '</strong></div>' +
      '</div>' +
      '<div class="detail-section"><h3>决策理由</h3><p>' + esc(dec.reason || '—') + '</p></div>' +
      '<div class="detail-section"><h3>失效条件</h3><p>' + esc(dec.invalidation || '—') + '</p></div>' +
      (dec.risk_note ? '<div class="detail-section"><h3>风控备注</h3><p>' + esc(dec.risk_note) + '</p></div>' : '') +
      '<div class="detail-section"><h3>提供给模型的数据摘要</h3><pre>' + esc(inputHtml) + '</pre></div>' +
      '<div class="detail-section"><h3>模型原始回复</h3><pre>' + esc(raw) + '</pre></div>';
    $('#detail-modal').classList.remove('hidden');
    document.body.classList.add('no-scroll');
  } catch (e) {
    toast(e.message, 'error', 5000);
  }
}

function closeDetail() {
  $('#detail-modal').classList.add('hidden');
  if ($('#onboarding').classList.contains('hidden')) document.body.classList.remove('no-scroll');
}

/* ---------------------------------------------------------------------- */
/* events & init                                                           */
/* ---------------------------------------------------------------------- */
function bindEvents() {
  $('#btn-run').addEventListener('click', runDaily);
  $('#btn-manage').addEventListener('click', () => { openOnboarding('manage'); });

  $('#watchlist').addEventListener('click', (ev) => {
    const row = ev.target.closest('.watch-row');
    if (row) selectStock(row.dataset.code);
  });
  $('#watchlist').addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' && ev.key !== ' ') return;
    const row = ev.target.closest('.watch-row');
    if (row) { ev.preventDefault(); selectStock(row.dataset.code); }
  });

  $('#decisions').addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-detail]');
    if (btn) openDetail(btn.dataset.detail);
  });

  $('#chart-days').addEventListener('click', (ev) => {
    const b = ev.target.closest('button[data-days]');
    if (!b) return;
    state.chartDays = Number(b.dataset.days);
    $$('#chart-days button').forEach((x) => x.classList.toggle('active', x === b));
    loadHistory();
  });

  const tradeToggle = $('#toggle-trades');
  if (tradeToggle) {
    tradeToggle.checked = state.showTradeMarkers;
    tradeToggle.addEventListener('change', () => {
      state.showTradeMarkers = tradeToggle.checked;
      if (state.klineBars && state.klineBars.length) renderKline(state.klineBars);
    });
  }

  $('#risk-form').addEventListener('submit', saveRisk);
  $('#btn-save-time').addEventListener('click', saveRunTime);

  window.addEventListener('resize', () => {
    if (state.klineChart) state.klineChart.resize();
    if (state.equityChart) state.equityChart.resize();
  });

  // onboarding
  $('#onboard-close').addEventListener('click', closeOnboarding);
  $('#onboard-tabs').addEventListener('click', (ev) => {
    const b = ev.target.closest('.tab');
    if (b) switchOnboardTab(b.dataset.tab);
  });
  $('#search-btn').addEventListener('click', doSearch);
  $('#search-input').addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); doSearch(); }
  });
  $('#search-results').addEventListener('click', onResultClick);
  $('#sector-results').addEventListener('click', onResultClick);
  $('#default-results').addEventListener('click', onResultClick);
  $('#selected-chips').addEventListener('click', (ev) => {
    const b = ev.target.closest('[data-remove]');
    if (b) removeWatch(b.dataset.remove);
  });
  $('#sector-chips').addEventListener('click', (ev) => {
    const b = ev.target.closest('[data-sector]');
    if (!b) return;
    const s = b.dataset.sector;
    if (state.selectedSectors.has(s)) state.selectedSectors.delete(s);
    else state.selectedSectors.add(s);
    b.classList.toggle('active');
  });
  $('#btn-score').addEventListener('click', scoreSelectedSectors);
  $('#btn-adopt-default').addEventListener('click', adoptDefault);
  $('#onboard-done').addEventListener('click', finishOnboarding);

  $('#detail-close').addEventListener('click', closeDetail);
  $('#detail-modal').addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeDetail();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape') return;
    if (!$('#detail-modal').classList.contains('hidden')) { closeDetail(); return; }
    if (state.onboardMode === 'manage' && !$('#onboarding').classList.contains('hidden')) closeOnboarding();
  });
}

async function init() {
  bindEvents();
  try {
    await loadSettings();
    const onb = await api('/api/onboarding');
    state.onboarding = onb;
    await loadDashboard();
    if (!onb.has_watchlist) {
      await openOnboarding('guide');
    }
  } catch (e) {
    toast('初始化失败：' + e.message, 'error', 8000);
    renderBanners();
  }
}

document.addEventListener('DOMContentLoaded', init);
