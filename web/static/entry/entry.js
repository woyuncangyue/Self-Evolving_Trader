(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const api = '/api/entry-learning';
  const limit = 30;
  const names = {original: '原始挂单', closer02: '靠近 0.2 ATR', closer04: '靠近 0.4 ATR',
    dynamic: '动态调整', extend: '延长等待', skip: '放弃交易'};
  const labels = ['错过盈利', '避开亏损', '撤单过早', '正确撤单', '入场价格优秀', '不应参与', '观察', '数据不足'];
  const empty = {cards: '暂无入场经验卡。完成复盘后，符合条件的案例会显示在这里。',
    reviews: '尚无完整复盘。影子方案全部结束后可在这里比较结果。', pending: '当前没有正在跟踪的影子订单。'};
  const counts = {cards: '入场经验卡', reviews: '已复盘挂单', pending: '正在跟踪', high: '高可信卡', paused: '已暂停卡'};
  let view = 'cards', offset = 0, request = 0, detailRequest = 0, resize;
  let filters = {symbol: '', label: ''};
  const valid = n => typeof n === 'number' && Number.isFinite(n);
  const price = n => valid(n) ? String(Number(n.toPrecision(10))) : '—';
  const time = t => valid(t) && t > 0 ? new Date(t * 1000).toLocaleString('sv-SE', {hour12: false}).slice(0,16) : '—';
  const risk = n => valid(n) ? `${n > 0 ? '+' : ''}${n.toFixed(2)}R` : '—';
  const tone = n => n > 0 ? 'positive' : n < 0 ? 'negative' : '';
  const description = r => [r.side === 'buy' ? '看涨' : r.side === 'sell' ? '看跌' : '',
    r.kind === 'stop' ? '突破单' : r.kind === 'limit' ? '限价单' : '挂单'].join('');
  const fields = (...args) => args.filter(Boolean).join(' · ');
  function node(tag, text = '', cls = '') {
    const el = document.createElement(tag);
    el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  async function get(url) {
    const response = await fetch(url, {cache: 'no-store'});
    if (!response.ok) throw new Error('请求失败');
    return response.json();
  }
  function renderStats(stats = {}) {
    $('stats').replaceChildren(...Object.entries(counts).map(([key, title]) => {
      const block = node('div', title);
      block.append(node('strong', stats[key]?.toLocaleString() ?? '—'));
      return block;
    }));
  }
  function row(r) {
    const button = node('button', '', 'row');
    const market = node('span', fields(r.symbol, r.interval), 'market');
    market.append(node('small', r.source || '—'));
    const signal = node('span', description(r), 'signal');
    signal.append(node('small', r.cycle || '—'));
    const outcome = node('span', '', 'outcome');
    const badge = node('span', r.label || '跟踪中', 'badge');
    if (['active', 'patient'].includes(r.stance)) badge.classList.add(r.stance);
    outcome.append(badge, node('small', fields(r.seed ? '内置' : '', r.status || names[r.strategy] || '等待后续行情')));
    const evidence = node('span', '', 'evidence');
    if (view === 'cards') {
      evidence.append(`支持 ${r.supports ?? 0} / 反驳 ${r.opposes ?? 0}`, node('small', `AI 参考 ${r.uses ?? 0} 次`));
    } else if (view === 'reviews') {
      evidence.append(node('span', `净差 ${risk(r.delta_R)}`, tone(r.delta_R)), node('small', `基准 ${risk(r.results?.original?.net_R)}`));
    } else {
      evidence.append(`原挂价 ${price(r.order?.entry)}`, node('small', `生效 ${time(r.active_at)}`));
    }
    button.append(market, signal, outcome, evidence, node('span', time(r.t), 'timestamp'), node('span', '›', 'arrow'));
    button.onclick = () => openDetail(r);
    return button;
  }
  async function load() {
    const token = ++request;
    $('prev').disabled = $('next').disabled = true;
    $('message').textContent = '正在读取…';
    $('list').replaceChildren();
    $('range').textContent = '';
    const query = new URLSearchParams({view, offset, limit, symbol: filters.symbol, label: view === 'pending' ? '' : filters.label});
    try {
      const data = await get(`${api}?${query}`);
      if (token !== request) return;
      const {items, total, stats} = data;
      if (!Array.isArray(items) || !valid(total)) throw new Error('格式错误');
      if (offset && offset >= total) {
        offset = Math.max(0, Math.ceil(total / limit) - 1) * limit;
        return load();
      }
      renderStats(stats);
      $('list').replaceChildren(...items.map(row));
      $('message').textContent = items.length ? '' : (query.get('symbol') || query.get('label')) ? '未找到匹配结果，请更改筛选条件。' : empty[view];
      $('range').textContent = total ? `${offset + 1}–${offset + items.length} / ${total} 条` : '0 条';
      $('prev').disabled = offset === 0;
      $('next').disabled = offset + items.length >= total;
    } catch {
      if (token === request) $('message').textContent = '读取失败，请确认工作台服务正在运行后刷新。';
    }
  }

  // Show only observed OHLC bars. Entry and exit levels are overlays, never fabricated candles.
  function draw(svg, bars, start, order, branch) {
    const alternative = branch?.entry;
    const width = Math.max(260, Math.floor(svg.clientWidth)), height = 252;
    const levels = [['原挂', order.entry, '#38bdf8'], ['止损', order.sl, '#ff8198'],
      ['TP1', order.tp1, '#4ade80'], ['TP2', order.tp2, '#4ade80']];
    if (alternative > 0 && alternative !== order.entry) levels.push(['影子', alternative, '#c4adff']);
    const lines = levels.filter(([,n]) => valid(n) && n > 0);
    const prices = lines.map(([,n]) => n);
    const hi = Math.max(...bars.map(b => b.high), ...prices), lo = Math.min(...bars.map(b => b.low), ...prices);
    const y = n => hi > lo ? 18 + (hi - n) * (height - 58) / (hi - lo) : height / 2;
    const labelWidth = Math.max(82, ...prices.map(p => 36 + price(p).length * 6.8));
    const right = width - labelWidth, step = (right - 6) / bars.length;
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.replaceChildren();
    function shape(tag, attributes, txt = '') {
      const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
      if (txt) el.textContent = txt;
      svg.append(el);
    }
    const from = 6 + start * step;
    if (start) {
      shape('rect', {x: 0, y: 0, width: from, height: height - 22, fill: '#142033'});
      shape('line', {x1: from, x2: from, y1: 2, y2: height-23, stroke: '#8198b3', 'stroke-dasharray': '2 4'});
    }
    for (let i = 0; i <= 4; i++) {
      const yy = 18 + i * (height - 58) / 4;
      shape('line', {x1: 0, x2: right, y1: yy, y2: yy, stroke: '#18283c'});
    }
    bars.forEach((b,i) => {
      const x = 6 + (i + .5) * step, w = Math.max(1, Math.min(12, step * .74));
      const color = b.close >= b.open ? '#2ee6b6' : '#ff5c7a';
      shape('line', {x1: x, x2: x, y1: y(b.high), y2: y(b.low), stroke: color});
      shape('rect', {x: x - w / 2, width: w, y: y(Math.max(b.open, b.close)), height: Math.max(1, Math.abs(y(b.open)-y(b.close))), fill: color});
      if (branch?.fill_time === b.time && valid(branch.entry)) {
        shape('circle', {cx: x, cy: y(branch.entry), r: 4, fill: '#fff', stroke: '#05070d'});
      }
    });
    const style = {'font-size': 11, 'font-family': 'Consolas, monospace'};
    let previous = -10;
    lines.sort((a,b) => b[1] - a[1]).forEach(([label, value, color], i) => {
      const yy = y(value);
      const textY = Math.min(height - 29 - (lines.length - 1 - i) * 15, Math.max(previous + 15, yy));
      shape('path', {d: `M${from} ${yy}H${right-6}L${right} ${textY}`, fill: 'none', stroke: color, 'stroke-dasharray': '4 3'});
      shape('text', {...style, x: right+3, y: textY+4, fill: color}, `${label} ${price(value)}`);
      previous = textY;
    });
    shape('text', {...style,x: 8,y: height-8,fill: '#9aafc7'}, time(bars[0].time).slice(5));
    if (bars.length > 1) shape('text', {...style,x: width-8,y: height-8,fill: '#9aafc7','text-anchor': 'end'}, time(bars.at(-1).time).slice(5));
  }
  function addChart(box, r, results) {
    const validBars = data => Array.isArray(data) ? data.filter(b => b && [b.time,b.open,b.close,b.low,b.high].every(valid)) : [];
    const post = validBars(r.bars);
    const context = validBars(r.context_bars).filter(b => !post.length || b.time < post[0].time);
    const bars = context.concat(post);
    if (!bars.length) {
      box.append(node('p', r.seed ? '种子案例不包含原始 K 线。' : '暂无可展示的收盘 K 线。', 'note'));
      return;
    }
    const controls = node('div', fields(context.length ? `生效前 ${context.length} 根` : '', `生效后 ${post.length} 根 K 线`), 'chart-controls');
    const choices = node('select');
    choices.setAttribute('aria-label', '叠加影子入场价');
    choices.add(new Option('仅看原始挂单', 'original'));
    for (const [key, name] of Object.entries(names)) {
      if (!['original','skip'].includes(key) && results[key]?.entry > 0) choices.add(new Option(name, key));
    }
    if ([...choices.options].some(o => o.value === r.strategy)) choices.value = r.strategy;
    if (choices.length > 1) controls.append(choices);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.id = 'plot';
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', '生效后的 K 线和原挂单、止损及止盈价格');
    box.append(controls, svg);
    box.append(node('p', '虚线为挂单及止盈止损参考价，白点标记所选方案的模拟成交。动态方案显示最终挂价。', 'note'));
    choices.onchange = () => draw(svg, bars, context.length, r.order || {}, results[choices.value]);
    choices.onchange();
    resize = new ResizeObserver(choices.onchange);
    resize.observe(svg);
  }
  function renderDetail(r) {
    const box = $('content'), results = r.results || {}, order = r.order || {};
    box.replaceChildren(node('p', fields(r.source, r.cycle, description(r), r.label, r.status), 'accent'));
    if (r.summary) box.append(node('p', r.summary, 'explain'));
    const grid = node('dl');
    function pair(title, value) {
      const cell = node('div');
      cell.append(node('dt', title), node('dd', value));
      grid.append(cell);
    }
    pair('决策 K 线', time(r.t));
    if (r.active_at) pair('挂单生效', time(r.active_at));
    if (r.end) pair('复盘完成', time(r.end));
    if (valid(r.features?.distance_atr)) pair('挂单距离', `${r.features.distance_atr.toFixed(2)} ATR`);
    if (valid(order.entry)) {
      pair('原挂价', price(order.entry)); pair('止损', price(order.sl));
      pair('止盈 1', price(order.tp1)); pair('止盈 2', price(order.tp2));
    }
    if (r.status) {
      pair('支持 / 反驳', `${r.supports ?? 0} / ${r.opposes ?? 0}`);
      pair('AI 参考次数', r.uses ?? 0);
      pair('最近验证', time(r.last_verified));
      pair('案例来源', r.seed ? '内置种子' : '本地复盘');
    }
    box.append(grid);
    addChart(box, r, results);
    if (Object.keys(results).length) {
      box.append(node('h3', '影子方案对照 · 模拟结果'));
      const wrap = node('div', '', 'scroll'), table = node('table');
      const head = table.createTHead().insertRow();
      for (const title of ['方案','入场价','等待 / 根','结果','毛收益','净收益']) head.append(node('th', title));
      const rows = table.createTBody();
      for (const [key, title] of Object.entries(names)) {
        const v = results[key];
        if (!v) continue;
        const tr = rows.insertRow();
        if (r.strategy === key) tr.className = 'selected';
        tr.append(node('td', title), node('td',key === 'skip' ? '—' : price(v.entry)), node('td', v.waited ?? '—'),
          node('td', fields(v.rejected ? '改价未通过' : '', v.outcome || (v.filled ? '已成交' : '未成交'), v.ambiguous ? '顺序不明' : '')),
          node('td', risk(v.gross_R)), node('td', risk(v.net_R), tone(v.net_R)));
      }
      wrap.append(table);
      box.append(wrap);
      if (r.strategy !== 'original' && names[r.strategy] && valid(r.delta_R)) box.append(node('p', `${names[r.strategy]} 相对原始挂单的模拟净差：${risk(r.delta_R)}`, 'note'));
    }
    box.append(node('p', '影子推演不计入账户盈亏。单次案例不是普遍规律。', 'note'));
  }
  async function openDetail(row) {
    const token = ++detailRequest;
    $('title').textContent = fields(row.symbol, row.interval, '案例详情');
    $('content').textContent = '正在读取…';
    $('detail').showModal();
    $('detail').scrollTop = 0;
    try {
      const data = await get(`${api}/${encodeURIComponent(row.id)}`);
      if (token === detailRequest && $('detail').open) renderDetail({...row, ...data});
    } catch {
      if (token === detailRequest) $('content').textContent = '详情不可用，记录可能已更新，请刷新后重试。';
    }
  }
  $('close').onclick = () => $('detail').close();
  $('detail').onclose = () => {detailRequest++; resize?.disconnect();};
  function filter() {
    filters = {symbol: $('symbol').value.trim(), label: $('label').value};
    offset = 0;
    load();
  }
  labels.forEach(text => $('label').add(new Option(text, text)));
  $('tabs').onclick = event => {
    const tab = event.target.closest('[data-view]');
    if (!tab || tab.dataset.view === view) return;
    view = tab.dataset.view;
    for (const item of $('tabs').children) item.setAttribute('aria-pressed', item === tab ? 'true' : 'false');
    $('label').disabled = view === 'pending';
    filter();
  };
  $('filters').onsubmit = event => {event.preventDefault(); filter();};
  $('label').onchange = filter;
  $('reset').onclick = () => {$('filters').reset(); filter();};
  $('prev').onclick = () => {offset = Math.max(0, offset - limit); load();};
  $('next').onclick = () => {offset += limit; load();};
  $('refresh').onclick = load;
  renderStats();
  load();
})();
