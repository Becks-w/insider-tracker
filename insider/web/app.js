/* 内部人买卖跟踪器 — static front-end (no dependencies). Reads ./data/*.json. */
(function () {
  "use strict";

  var PAGE = 100;
  var S = { site: null, meta: null, tx: [], olderLoaded: false, olderLoading: null, th: {}, codeDesc: {} };

  // ---------- helpers ----------
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(s) {
    if (s === null || s === undefined) return "";
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function isNum(x) { return typeof x === "number" && isFinite(x); }
  function fmtInt(n) { return isNum(n) ? Math.round(n).toLocaleString("en-US") : "—"; }
  function fmtPrice(n) { return isNum(n) ? n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 }) : "—"; }
  function fmtMoney(n) { return isNum(n) ? "$" + Math.round(n).toLocaleString("en-US") : "—"; }
  function fmtMoneyShort(n) {
    if (!isNum(n)) return "—";
    var a = Math.abs(n);
    if (a >= 1e9) return "$" + (n / 1e9).toFixed(2) + "B";
    if (a >= 1e6) return "$" + (n / 1e6).toFixed(2) + "M";
    if (a >= 1e3) return "$" + (n / 1e3).toFixed(1) + "K";
    return "$" + Math.round(n);
  }
  // UTC ISO -> "YYYY-MM-DD HH:MM" in SGT (UTC+8), independent of the viewer's time zone.
  function sgt(utc, withSec) {
    if (!utc) return "";
    var d = new Date(utc);
    if (isNaN(d.getTime())) return String(utc);
    var s = new Date(d.getTime() + 8 * 3600 * 1000).toISOString().replace("T", " ");
    return s.slice(0, withSec ? 19 : 16);
  }
  function addDays(iso, n) {
    var d = new Date(iso + "T00:00:00Z");
    d.setUTCDate(d.getUTCDate() + n);
    return d.toISOString().slice(0, 10);
  }
  function daysBetween(a, b) {
    return Math.round((new Date(b + "T00:00:00Z") - new Date(a + "T00:00:00Z")) / 86400000);
  }
  function edgarUrl(cik, acc) {
    return "https://www.sec.gov/Archives/edgar/data/" + cik + "/" + acc.replace(/-/g, "") + "/" + acc + "-index.htm";
  }
  function link(url, text) {
    return url ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(text || "EDGAR") + "</a>" : "";
  }
  function codeChip(c) {
    var d = S.codeDesc[c] || "其他代码";
    return '<span class="code ' + esc(c) + '" title="' + esc(c + "：" + d) + '">' + esc(c) + "</span>";
  }
  function yesNo(b, yes, no) {
    return b ? '<span class="chip yes">' + (yes || "是") + "</span>" : '<span class="chip no">' + (no || "否") + "</span>";
  }
  function getJSON(name) {
    var v = S.site ? encodeURIComponent(S.site.data_generated_utc || S.site.site_generated_utc || "") : String(Date.now());
    return fetch("data/" + name + "?v=" + v, { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error(name + " HTTP " + r.status);
      return r.json();
    });
  }
  function debounce(fn, ms) {
    var t;
    return function () { clearTimeout(t); t = setTimeout(fn, ms); };
  }
  function cmp(a, b) {
    var na = a === null || a === undefined || a === "", nb = b === null || b === undefined || b === "";
    if (na && nb) return 0;
    if (na) return 1;   // blanks always last
    if (nb) return -1;
    if (typeof a === "number" && typeof b === "number") return a - b;
    return String(a).localeCompare(String(b));
  }

  // ---------- generic sortable, paged table ----------
  function Table(id, cols, opts) {
    this.el = document.getElementById(id);
    this.cols = cols;
    this.opts = opts || {};
    this.rows = [];
    this.sortKey = this.opts.sortKey || null;
    this.sortDir = this.opts.sortDir || -1;
    this.limit = this.opts.paged ? PAGE : Infinity;
    var self = this;
    this.el.addEventListener("click", function (e) {
      var th = e.target.closest("th");
      if (!th || !th.dataset.k) return;
      var k = th.dataset.k;
      if (self.sortKey === k) self.sortDir = -self.sortDir;
      else { self.sortKey = k; self.sortDir = th.classList.contains("num") ? -1 : 1; }
      self.sort();
      self.render();
    });
    var more = this.opts.moreBtn && document.getElementById(this.opts.moreBtn);
    if (more) more.addEventListener("click", function () { self.limit += PAGE; self.render(); });
  }
  Table.prototype.col = function (k) {
    for (var i = 0; i < this.cols.length; i++) if (this.cols[i].k === k) return this.cols[i];
    return null;
  };
  Table.prototype.setRows = function (rows) {
    this.rows = rows;
    this.limit = this.opts.paged ? PAGE : Infinity;
    this.sort();
    this.render();
  };
  Table.prototype.sort = function () {
    var c = this.col(this.sortKey);
    if (!c) return;
    var f = c.sortv || function (r) { return r[c.k]; }, d = this.sortDir, tie = this.opts.tie;
    var keyed = this.rows.map(function (r, i) { return [f(r), i, r]; });
    keyed.sort(function (a, b) {
      var x = cmp(a[0], b[0]);
      if (x !== 0 && !(a[0] === null || a[0] === undefined || a[0] === "" || b[0] === null || b[0] === undefined || b[0] === "")) x *= d;
      return x || (tie ? tie(a[2], b[2]) : a[1] - b[1]);
    });
    this.rows = keyed.map(function (x) { return x[2]; });
  };
  Table.prototype.render = function () {
    var self = this, h = ["<thead><tr>"];
    this.cols.forEach(function (c) {
      var cls = [c.num ? "num" : "", c.hideM ? "hide-m" : "", c.nosort ? "nosort" : "", self.sortKey === c.k ? "sorted" : ""].join(" ");
      var arr = c.nosort ? "" : '<span class="arr">' + (self.sortKey === c.k ? (self.sortDir > 0 ? "▲" : "▼") : "↕") + "</span>";
      h.push('<th class="' + cls + '"' + (c.nosort ? "" : ' data-k="' + c.k + '"') + (c.title ? ' title="' + esc(c.title) + '"' : "") + ">" + c.label + arr + "</th>");
    });
    h.push("</tr></thead><tbody>");
    var n = Math.min(this.rows.length, this.limit);
    for (var i = 0; i < n; i++) {
      var r = this.rows[i], rc = this.opts.rowClass ? this.opts.rowClass(r) : "";
      h.push("<tr" + (rc ? ' class="' + rc + '"' : "") + ' data-i="' + i + '">');
      for (var j = 0; j < this.cols.length; j++) {
        var c = this.cols[j];
        var cls = [c.num ? "num" : "", c.cls || "", c.hideM ? "hide-m" : ""].join(" ").trim();
        h.push("<td" + (cls ? ' class="' + cls + '"' : "") + ">" + (c.html ? c.html(r) : esc(r[c.k])) + "</td>");
      }
      h.push("</tr>");
      if (self.opts.extraRows) h.push(self.opts.extraRows(r, i) || "");
    }
    if (!this.rows.length) h.push('<tr><td class="empty" colspan="' + this.cols.length + '">' + (this.opts.empty || "没有符合条件的记录") + "</td></tr>");
    h.push("</tbody>");
    this.el.innerHTML = h.join("");
    if (this.opts.status) {
      var st = document.getElementById(this.opts.status);
      st.textContent = this.rows.length ? "显示 " + n.toLocaleString() + " / " + this.rows.length.toLocaleString() + " 条" + (this.opts.statusExtra ? this.opts.statusExtra() : "") : "";
    }
    var more = this.opts.moreBtn && document.getElementById(this.opts.moreBtn);
    if (more) {
      more.classList.toggle("hidden", n >= this.rows.length);
      more.textContent = "加载更多（再显示 " + Math.min(PAGE, this.rows.length - n) + " 条，剩余 " + (this.rows.length - n).toLocaleString() + "）";
    }
  };

  function formVals(form) {
    var o = {};
    $all("select, input", form).forEach(function (el) { o[el.name] = el.value.trim(); });
    return o;
  }
  function fillTickers(form, tickers) {
    var sel = form.querySelector('select[name="ticker"]');
    tickers.forEach(function (t) {
      var o = document.createElement("option");
      o.value = o.textContent = t;
      sel.appendChild(o);
    });
  }
  function bindFilters(form, apply, defaults) {
    var deb = debounce(apply, 200);
    form.addEventListener("change", apply);
    form.addEventListener("input", function (e) { if (e.target.type === "search" || e.target.type === "number") deb(); });
    var rb = form.querySelector('[data-act="reset"]');
    if (rb) rb.addEventListener("click", function () {
      form.reset();
      if (defaults) defaults();
      apply();
    });
  }

  // ---------- transactions ----------
  function decodeTx(slim) {
    var F = slim.f, Sx = slim.s, out = new Array(slim.r.length);
    for (var i = 0; i < slim.r.length; i++) {
      var r = slim.r[i], f = F[r[0]];
      out[i] = {
        tk: f[0], cik: f[1], form: f[2], acc: f[3], filed: f[4], acc_utc: f[5], ins: f[6], role: f[7],
        td: r[1], code: r[2], sh: r[3], px: r[4], amt: r[5], ad: r[6], fl: r[7],
        sec: Sx[r[8]], after: r[9], own: Sx[r[10]], pa: Sx[r[11]],
        ln: (r.length > 12 && isNum(r[12])) ? r[12] : i,
        plan: !!(r[7] & 1), stc: !!(r[7] & 2), deriv: !!(r[7] & 4)
      };
      out[i].lc = (out[i].ins + " " + out[i].role).toLowerCase();
    }
    return out;
  }
  function isBigSell(t) {
    return t.code === "S" && ((isNum(t.sh) && t.sh > S.th.large_sell_shares) || (isNum(t.amt) && t.amt > S.th.large_sell_amount));
  }
  function ensureOlder() {
    if (S.olderLoaded) return Promise.resolve(false);
    if (!S.olderLoading) {
      $("#s-tx").textContent = "正在加载更早（>" + S.site.recent_days + " 天）的交易…";
      S.olderLoading = getJSON(S.site.files.tx_older).then(function (j) {
        S.tx = S.tx.concat(decodeTx(j));
        S.olderLoaded = true;
        return true;
      });
    }
    return S.olderLoading;
  }


  // ---------- merged view of split trades (同一申报内同一天同一代码的拆单合并) ----------
  // Group key: accession (fallback: EDGAR accepted time) + insider + ticker + trade date + code
  //            + security title + 10b5-1 flag + ownership form (direct/indirect account).
  var MERGE = { on: true, expanded: {}, seq: 0 };
  function mergeKey(t) {
    return [t.acc || ("T" + (t.acc_utc || t.filed)), t.ins, t.tk, t.td, t.code, t.sec, t.plan ? 1 : 0, t.own || ""].join("\u0001");
  }
  function byLine(a, b) { return (a.ln - b.ln); }
  function mergeRows(rows) {
    var map = {}, out = [];
    rows.forEach(function (t) {
      var k = mergeKey(t);
      var g = map[k];
      if (!g) {
        g = map[k] = {};
        for (var p in t) g[p] = t[p];
        g._subs = [t];
        out.push(g);
      } else g._subs.push(t);
    });
    out.forEach(function (g) {
      var subs = g._subs.sort(byLine);
      g._n = subs.length;
      g._gid = "g" + (++MERGE.seq);
      if (subs.length < 2) return;
      var sh = 0, amt = 0, shPx = 0, pmin = null, pmax = null, allAmt = true, allSh = true;
      subs.forEach(function (x) {
        if (isNum(x.sh)) sh += x.sh; else allSh = false;
        if (isNum(x.amt)) amt += x.amt; else allAmt = false;
        if (isNum(x.px)) {
          if (isNum(x.sh)) shPx += x.sh;
          if (pmin === null || x.px < pmin) pmin = x.px;
          if (pmax === null || x.px > pmax) pmax = x.px;
        }
      });
      g.sh = allSh ? sh : g.sh;
      g.amt = allAmt ? amt : null;
      g.px = (shPx > 0 && allAmt) ? amt / shPx : g.px;
      g._pmin = pmin; g._pmax = pmax;
      g.after = subs[subs.length - 1].after;   // last sub-trade in filing (document) order
      g.stc = subs.every(function (x) { return x.stc; });
      g.deriv = subs.some(function (x) { return x.deriv; });
    });
    return out;
  }
  function subTable(g) {
    var h = ['<div class="subwrap"><table class="subtbl"><thead><tr><th>#</th><th>交易日</th><th>代码</th><th class="num">股数</th><th class="num">价格</th><th class="num">金额(计算)</th><th class="num">交易后持股</th></tr></thead><tbody>'];
    g._subs.forEach(function (x, i) {
      h.push("<tr><td>" + (i + 1) + "</td><td>" + esc(x.td) + "</td><td>" + codeChip(x.code) + '</td><td class="num">' + fmtInt(x.sh) +
        '</td><td class="num">' + (isNum(x.px) ? "$" + fmtPrice(x.px) : "—") + '</td><td class="num">' + fmtMoney(x.amt) +
        '</td><td class="num">' + fmtInt(x.after) + "</td></tr>");
    });
    h.push('</tbody></table><div class="role">按申报文件中的先后顺序列出；合并行的“交易后持股”取最后一笔。</div></div>');
    return h.join("");
  }
  var txTable;
  function setupTx() {
    txTable = new Table("t-tx", [
      { k: "acc_utc", label: "受理时间 (SGT)", title: "EDGAR 受理时间，已换算为新加坡时间 UTC+8", cls: "nw",
        sortv: function (t) { return t.acc_utc || t.filed; },
        html: function (t) { return esc(sgt(t.acc_utc) || t.filed) + '<div class="role">申报 ' + esc(t.filed) + (t.form !== "4" ? " · " + esc(t.form) : "") + "</div>"; } },
      { k: "td", label: "交易日", cls: "nw" },
      { k: "tk", label: "Ticker", html: function (t) { return '<span class="tk">' + esc(t.tk) + "</span>"; } },
      { k: "ins", label: "内部人 / 职务", html: function (t) { return esc(t.ins) + '<div class="role">' + esc(t.role) + "</div>"; } },
      { k: "code", label: "代码", title: "S 公开市场卖出 · P 买入 · F 扣税 · G 赠与 · M 期权行权",
        html: function (t) {
          var s = codeChip(t.code) + (t.ad ? ' <span class="role">' + (t.ad === "A" ? "买入/取得" : "卖出/处置") + "</span>" : "");
          if (t.deriv) s += ' <span class="chip gray" title="衍生证券表">衍生</span>';
          return s;
        } },
      { k: "sh", label: "股数", num: true, html: function (t) {
          var s = fmtInt(t.sh);
          if (t._n > 1) s += '<div><button type="button" class="nbadge" data-gid="' + t._gid + '" title="点击展开/收起 ' + t._n + ' 笔明细">' +
            (MERGE.expanded[t._gid] ? "▾ " : "▸ ") + t._n + " 笔</button></div>";
          return s;
        } },
      { k: "px", label: "价格", num: true, html: function (t) {
          if (!isNum(t.px)) return "—";
          if (t._n > 1 && isNum(t._pmin) && isNum(t._pmax)) {
            var avg = t.px.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
            if (t._pmin === t._pmax) return "$" + avg + ' <span class="role nw">均价</span>';
            return "$" + avg + ' <span class="role nw">均价</span><div class="role nw">$' + fmtPrice(t._pmin) + "–$" + fmtPrice(t._pmax) + "</div>";
          }
          return "$" + fmtPrice(t.px);
        } },
      { k: "amt", label: "金额(计算)", num: true, title: "股数 × 价格",
        html: function (t) {
          var s = fmtMoney(t.amt);
          if (isBigSell(t)) s = '<span class="flag" title="大额卖出（股数>' + fmtInt(S.th.large_sell_shares) + " 或 金额>" + fmtMoneyShort(S.th.large_sell_amount) + '）">🚩 ' + s + "</span>";
          return s;
        } },
      { k: "plan", label: "10b5-1", sortv: function (t) { return t.plan ? 1 : 0; },
        html: function (t) {
          var s = t.plan ? '<span class="chip yes"' + (t.pa ? ' title="计划采纳：' + esc(t.pa) + '"' : "") + ">是</span>" : '<span class="chip no">否</span>';
          if (t.stc) s += ' <span class="chip gray" title="为支付 RSU 归属税款的卖出 (sell-to-cover)">sell-to-cover</span>';
          if (isBigSell(t) && !t.plan && !t.stc) s += ' <span class="chip red">计划外</span>';
          if (t.code === "P" && isNum(t.amt) && t.amt >= S.th.purchase_amount_high) s += ' <span class="chip green">大额买入</span>';
          return s;
        } },
      { k: "after", label: "交易后持股", num: true, hideM: true, html: function (t) { return fmtInt(t.after); } },
      { k: "sec", label: "证券 / 持有方式", hideM: true, cls: "small",
        html: function (t) { return esc(t.sec) + (t.own && t.own !== "D" ? '<div>' + esc(t.own) + "</div>" : ""); } },
      { k: "link", label: "链接", nosort: true, html: function (t) { return link(edgarUrl(t.cik, t.acc)); } }
    ], {
      paged: true, moreBtn: "m-tx", status: "s-tx", sortKey: "acc_utc", sortDir: -1,
      rowClass: function (t) { return t.code === "P" ? "buy" : isBigSell(t) ? "bigsell" : ""; },
      extraRows: function (t) {
        if (!(t._n > 1) || !MERGE.expanded[t._gid]) return "";
        return '<tr class="subrow"><td colspan="' + txTable.cols.length + '">' + subTable(t) + "</td></tr>";
      },
      statusExtra: function () {
        var m = MERGE.on ? "（合并视图，原始 " + (S.txOrigCount || 0).toLocaleString() + " 条）" : "（明细视图）";
        return m + (S.olderLoaded ? "（已加载全部 12 个月）" : "（已加载近 " + S.site.recent_days + " 天；更早数据按日期筛选自动加载）"); }

    });

    var form = $("#f-tx");
    fillTickers(form, S.meta.tickers || []);
    var codeSel = form.querySelector('select[name="code"]');
    Object.keys(S.codeDesc).forEach(function (c) {
      var o = document.createElement("option");
      o.value = c;
      o.textContent = c + " · " + S.codeDesc[c];
      codeSel.appendChild(o);
    });
    $("#code-legend").innerHTML = "代码含义：" + Object.keys(S.codeDesc).map(function (c) {
      return codeChip(c) + " " + esc(S.codeDesc[c]);
    }).join(" · ") + ' &nbsp;|&nbsp; <span class="chip green">绿</span> code P 买入 · <span class="chip red">红/🚩</span> 大额卖出';

    function defaults() { form.elements.from.value = S.site.recent_cutoff; }
    defaults();
    function apply() {
      var v = formVals(form);
      // Trade date <= filed date, so either date basis only needs older filings when from < cutoff.
      var needOlder = !v.from || v.from < S.site.recent_cutoff;
      if (needOlder && !S.olderLoaded) {
        ensureOlder().then(apply, function (e) { $("#s-tx").textContent = "加载更早数据失败：" + e.message; });
        return;
      }
      var minamt = parseFloat(v.minamt) || 0, q = v.q.toLowerCase(), df = v.datefield === "trade_date" ? "td" : "filed";
      var rows = S.tx.filter(function (t) {
        if (v.ticker && t.tk !== v.ticker) return false;
        if (v.code === "SP") { if (t.code !== "S" && t.code !== "P") return false; }
        else if (v.code && t.code !== v.code) return false;
        if (v.plan === "1" && !t.plan) return false;
        if (v.plan === "0" && t.plan) return false;
        var d = t[df] || "";
        if (v.from && d < v.from) return false;
        if (v.to && d > v.to) return false;
        if (minamt && !MERGE.on && !(isNum(t.amt) && t.amt >= minamt)) return false;   // merged view: applied to merged totals below
        if (q && t.lc.indexOf(q) < 0) return false;
        return true;
      });
      S.txOrigCount = rows.length;
      if (MERGE.on) {
        rows = mergeRows(rows);
        if (minamt) rows = rows.filter(function (g) { return isNum(g.amt) && g.amt >= minamt; });
      }
      txTable.setRows(rows);
    }
    bindFilters(form, apply, defaults);
    form.querySelector('[data-act="all12m"]').addEventListener("click", function () {
      form.elements.from.value = (S.meta.range && S.meta.range.filed_from) || "";
      form.elements.datefield.value = "filed";
      apply();
    });
    // merge toggle + click-to-expand
    var mg = document.getElementById("tx-merge");
    if (mg) mg.addEventListener("change", function () { MERGE.on = mg.checked; apply(); });
    txTable.el.addEventListener("click", function (e) {
      var b = e.target.closest(".nbadge");
      if (!b) return;
      var gid = b.dataset.gid;
      if (MERGE.expanded[gid]) delete MERGE.expanded[gid]; else MERGE.expanded[gid] = true;
      txTable.render();
    });

    S.applyTx = apply;
    apply();
  }

  // ---------- Form 144 ----------
  function setupF144(list) {
    var ref = (S.meta.generated_utc || "").slice(0, 10);
    list.forEach(function (r) {
      r.lc = ((r.insider || "") + " " + (r.relationship || "")).toLowerCase();
      r.age = ref && r.filed ? daysBetween(r.filed, ref) : null;
    });
    var tbl = new Table("t-f144", [
      { k: "accepted_utc", label: "受理时间 (SGT)", cls: "nw",
        sortv: function (r) { return r.accepted_utc || r.filed; },
        html: function (r) { return esc(sgt(r.accepted_utc) || r.filed) + '<div class="role">申报 ' + esc(r.filed) + "</div>"; } },
      { k: "ticker", label: "Ticker", html: function (r) { return '<span class="tk">' + esc(r.ticker) + "</span>"; } },
      { k: "insider", label: "申报人 / 关系", html: function (r) {
        return esc(r.insider) + '<div class="role">' + esc(r.relationship) +
          (r.sold_past_3m_n ? " · 过去 3 个月已卖 " + fmtInt(r.sold_past_3m_shares) + " 股" : "") + "</div>";
      } },
      { k: "shares", label: "拟卖股数", num: true, html: function (r) { return fmtInt(r.shares); } },
      { k: "value", label: "拟卖金额", num: true, html: function (r) { return fmtMoney(r.value); } },
      { k: "approx_sale_date", label: "预计出售日", cls: "nw" },
      { k: "is_10b5_1", label: "10b5-1", cls: "nw", sortv: function (r) { return r.is_10b5_1 ? 1 : 0; },
        html: function (r) {
          var ad = (r.plan_adoption_dates || []).join(", ");
          return r.is_10b5_1 ? '<span class="chip yes"' + (ad ? ' title="计划采纳：' + esc(ad) + '"' : "") + ">是</span>" + (ad ? '<div class="role">采纳 ' + esc(ad) + "</div>" : "") : '<span class="chip no">否</span>';
        } },
      { k: "matched", label: "Form 4 匹配", cls: "nw", sortv: function (r) { return r.matched ? 1 + (r.match_ratio || 0) : 0; },
        html: function (r) {
          if (r.matched) return '<span class="chip yes">已匹配</span><div class="role">' + fmtInt(r.matched_shares) + " 股 (" + Math.round((r.match_ratio || 0) * 100) + "%)</div>";
          var s = '<span class="chip orange">未匹配</span>';
          if (r.matched_shares) s += '<div class="role">部分 ' + fmtInt(r.matched_shares) + " 股 (" + Math.round((r.match_ratio || 0) * 100) + "%)</div>";
          if (r.age !== null) s += '<div class="role">已过 ' + r.age + " 天</div>";
          return s;
        } },
      { k: "broker", label: "券商", hideM: true, cls: "small" },
      { k: "link", label: "链接", nosort: true, cls: "nw",
        html: function (r) {
          var s = link(r.url, "Form 144");
          (r.matched_accessions || []).slice(0, 3).forEach(function (a, i) {
            s += "<div>" + link(edgarUrl(cikFromUrl(r.url), a), "Form 4" + (i ? " #" + (i + 1) : "")) + "</div>";
          });
          return s;
        } }
    ], {
      paged: true, moreBtn: "m-f144", status: "s-f144", sortKey: "accepted_utc", sortDir: -1,
      rowClass: function (r) { return r.matched ? "" : "unmatched"; }
    });
    var form = $("#f-f144");
    fillTickers(form, S.meta.tickers || []);
    function apply() {
      var v = formVals(form), minamt = parseFloat(v.minamt) || 0, q = v.q.toLowerCase();
      tbl.setRows(list.filter(function (r) {
        if (v.ticker && r.ticker !== v.ticker) return false;
        if (v.matched === "1" && !r.matched) return false;
        if (v.matched === "0" && r.matched) return false;
        if (v.plan === "1" && !r.is_10b5_1) return false;
        if (v.plan === "0" && r.is_10b5_1) return false;
        if (v.from && (r.filed || "") < v.from) return false;
        if (v.to && (r.filed || "") > v.to) return false;
        if (minamt && !(isNum(r.value) && r.value >= minamt)) return false;
        if (q && r.lc.indexOf(q) < 0) return false;
        return true;
      }));
    }
    bindFilters(form, apply);
    S.applyF144 = apply;
    apply();
  }
  function cikFromUrl(u) { var m = /edgar\/data\/(\d+)\//.exec(u || ""); return m ? m[1] : ""; }

  // ---------- 12-month summary ----------
  function setupSummary(list) {
    var tbl = new Table("t-sum", [
      { k: "ticker", label: "Ticker", html: function (r) {
        return '<a href="#tx" class="tk" data-goto="' + esc(r.ticker) + '" title="查看该 ticker 的交易">' + esc(r.ticker) + '</a><div class="role">' + esc(r.issuer) + "</div>";
      } },
      { k: "status", label: "状态", html: function (r) {
        var cls = r.status === "正常" ? "yes" : r.fpi ? "gray" : "orange";
        return '<span class="chip ' + cls + '"' + (r.status_note ? ' title="' + esc(r.status_note) + '"' : "") + ">" + esc(r.status) + "</span>";
      } },
      { k: "s_count_12m", label: "S 笔数", num: true, html: function (r) { return fmtInt(r.s_count_12m); } },
      { k: "s_shares_12m", label: "S 股数", num: true, html: function (r) { return fmtInt(r.s_shares_12m); } },
      { k: "s_amount_12m", label: "S 金额", num: true, html: function (r) { return fmtMoneyShort(r.s_amount_12m); } },
      { k: "s_10b5_1_shares_12m", label: "其中 10b5-1", num: true, html: function (r) {
        var p = r.s_shares_12m ? Math.round(100 * r.s_10b5_1_shares_12m / r.s_shares_12m) + "%" : "";
        return fmtInt(r.s_10b5_1_shares_12m) + (p ? '<div class="role">' + p + "</div>" : "");
      } },
      { k: "s_non_plan_shares_12m", label: "计划外", num: true, title: "非 10b5-1 的 S 股数（含 sell-to-cover）", html: function (r) {
        return fmtInt(r.s_non_plan_shares_12m) + (r.s_sell_to_cover_shares_12m ? '<div class="role">STC ' + fmtInt(r.s_sell_to_cover_shares_12m) + "</div>" : "");
      } },
      { k: "p_amount_12m", label: "P 买入", num: true, html: function (r) {
        return r.p_count_12m ? '<span style="color:var(--green);font-weight:600">' + fmtMoneyShort(r.p_amount_12m) + '</span><div class="role">' + r.p_count_12m + " 笔 / " + fmtInt(r.p_shares_12m) + " 股</div>" : "—";
      } },
      { k: "f_shares_12m", label: "F 扣税", num: true, hideM: true, html: function (r) { return fmtInt(r.f_shares_12m); } },
      { k: "g_shares_12m", label: "G 赠与", num: true, hideM: true, html: function (r) { return fmtInt(r.g_shares_12m); } },
      { k: "form144_shares_12m", label: "Form 144 拟卖", num: true, html: function (r) {
        return fmtInt(r.form144_shares_12m) + (r.form144_count_12m ? '<div class="role">' + r.form144_count_12m + " 份 · " + fmtMoneyShort(r.form144_value_12m) + "</div>" : "");
      } },
      { k: "form144_unmatched_12m", label: "144 未匹配", num: true, html: function (r) {
        return r.form144_unmatched_12m ? '<span class="chip orange">' + r.form144_unmatched_12m + "</span>" : "0";
      } },
      { k: "last", label: "最近申报 (SGT)", cls: "nw", sortv: function (r) { return r.last_filing ? r.last_filing.accepted_utc || r.last_filing.filed : ""; },
        html: function (r) {
          var l = r.last_filing;
          if (!l) return '<span class="role">' + esc(r.fpi ? "不适用" : "未披露") + "</span>";
          return link(l.url, sgt(l.accepted_utc) || l.filed) + '<div class="role">Form ' + esc(l.form) + "</div>";
        } }
    ], {
      status: "s-sum", sortKey: "s_amount_12m", sortDir: -1,
      rowClass: function (r) { return r.fpi || r.status !== "正常" ? "fpi" : r.p_count_12m ? "buy" : ""; }
    });
    tbl.setRows(list.slice());
    $("#t-sum").addEventListener("click", function (e) {
      var a = e.target.closest("a[data-goto]");
      if (!a) return;
      e.preventDefault();
      var form = $("#f-tx");
      form.reset();
      form.elements.ticker.value = a.dataset.goto;
      form.elements.from.value = (S.meta.range && S.meta.range.filed_from) || "";
      showTab("tx");
      S.applyTx();
    });
  }

  // ---------- 10b5-1 plans ----------
  function setupPlans(doc) {
    if (!doc) {
      $("#t-plans").innerHTML = '<tbody><tr><td class="empty">暂无 plans.json（计划抽取尚未运行）</td></tr></tbody>';
      return;
    }
    if (doc.note) $("#plans-note").textContent = "来源：10-Q / 10-K Item 408(a) 披露。" + doc.note;
    var rows = [], tks = Object.keys(doc.tickers || {}).sort();
    tks.forEach(function (tk) {
      var t = doc.tickers[tk];
      if (t.plans && t.plans.length) {
        t.plans.forEach(function (p) {
          rows.push({ tk: tk, person: p.person, role: p.role, action: p.action, date: p.date, max_shares: p.max_shares,
                      expiry: p.expiry, state: p.state, conf: p.confidence, src: p.source || {}, snippet: p.snippet,
                      lc: ((p.person || "") + " " + (p.role || "")).toLowerCase() });
        });
      } else {
        var rep = (t.reports || [])[0];
        rows.push({ tk: tk, statusOnly: true, state: t.status, note: t.note, src: rep ? { url: rep.url, form: rep.form, filed: rep.filed } : {}, lc: "" });
      }
    });
    var tbl = new Table("t-plans", [
      { k: "tk", label: "Ticker", html: function (r) { return '<span class="tk">' + esc(r.tk) + "</span>"; } },
      { k: "person", label: "姓名 / 职务", html: function (r) {
        if (r.statusOnly) return '<span class="role">' + esc(r.note || "") + "</span>";
        return esc(r.person) + '<div class="role">' + esc(r.role) + "</div>";
      } },
      { k: "action", label: "动作", html: function (r) { return esc(r.action || ""); } },
      { k: "date", label: "日期", cls: "nw" },
      { k: "max_shares", label: "最多卖出股数", num: true, title: "计划上限（非剩余股数）", html: function (r) { return r.statusOnly ? "" : fmtInt(r.max_shares); } },
      { k: "expiry", label: "到期日", cls: "nw", html: function (r) { return r.statusOnly ? "" : esc(r.expiry || "未披露"); } },
      { k: "state", label: "状态", html: function (r) {
        var s = r.state || "", cls = /^现行/.test(s) ? "yes" : /不适用/.test(s) ? "gray" : /未披露/.test(s) ? "orange" : "no";
        return '<span class="chip ' + cls + '">' + esc(s) + "</span>";
      } },
      { k: "conf", label: "置信度", hideM: true, html: function (r) {
        return r.conf ? '<span title="' + esc(r.snippet || "") + '">' + esc(r.conf) + "</span>" : "";
      } },
      { k: "src", label: "来源", nosort: true, cls: "nw", html: function (r) {
        return r.src && r.src.url ? link(r.src.url, (r.src.form || "原文") + " " + (r.src.filed || "")) : "";
      } }
    ], { status: "s-plans", sortKey: "tk", sortDir: 1,
         tie: function (a, b) { return cmp(b.date, a.date); },
         rowClass: function (r) { return r.statusOnly ? "fpi" : ""; } });
    var form = $("#f-plans");
    fillTickers(form, S.meta.tickers || []);
    function apply() {
      var v = formVals(form), q = v.q.toLowerCase();
      tbl.setRows(rows.filter(function (r) {
        if (v.ticker && r.tk !== v.ticker) return false;
        if (v.state === "active" && !r.statusOnly && !/^现行/.test(r.state || "")) return false;
        if (q && r.lc.indexOf(q) < 0) return false;
        return true;
      }));
    }
    bindFilters(form, apply);
    apply();
  }

  // ---------- alerts ----------
  function lvlOf(a) {
    var l = String(a.level || a.severity || a.grade || "").toLowerCase();
    if (/高|high/.test(l)) return "high";
    if (/中|mid|medium/.test(l)) return "mid";
    return "low";
  }
  function setupAlerts(doc) {
    var box = $("#alerts-box");
    if (!doc) {
      box.innerHTML = '<div class="notice">暂无提醒数据：<code>data/alerts_current.json</code> 尚未生成（提醒模块运行后此处会显示当前 [高]/[中] 提醒）。</div>';
      return;
    }
    var list = Array.isArray(doc) ? doc : (doc.alerts || doc.items || []);
    var LBL = { high: "高", mid: "中", low: "低" };
    var cnt = { high: 0, mid: 0, low: 0 };
    list.forEach(function (a) { a._lvl = lvlOf(a); cnt[a._lvl]++; });
    var badge = $("#alert-badge");
    if (cnt.high + cnt.mid) { badge.textContent = cnt.high + cnt.mid; badge.classList.remove("hidden"); }
    var gen = doc.generated_utc ? "生成于 " + sgt(doc.generated_utc, true) + " SGT (UTC+8)" : "";
    var head = '<div class="alert-sum"><span class="lvl high">[高] ' + cnt.high + '</span><span class="lvl mid">[中] ' + cnt.mid + "</span>" +
      (cnt.low ? '<span class="lvl low">[低] ' + cnt.low + "</span>" : "") + '<span class="role">' + esc(gen) + "</span></div>";
    box.innerHTML = head + '<div class="status" id="s-alerts"></div><div class="tablewrap"><table id="t-alerts"></table></div>';
    function g(a) { for (var i = 1; i < arguments.length; i++) { var v = a[arguments[i]]; if (v !== undefined && v !== null && v !== "") return v; } return ""; }
    var tbl = new Table("t-alerts", [
      { k: "_lvl", label: "级别", sortv: function (a) { return { high: 3, mid: 2, low: 1 }[a._lvl]; },
        html: function (a) { return '<span class="lvl ' + a._lvl + '">[' + LBL[a._lvl] + "]</span>" + (a.new ? '<div class="role">本次新增</div>' : ""); } },
      { k: "ticker", label: "Ticker", html: function (a) { return '<span class="tk">' + esc(a.ticker) + "</span>"; } },
      { k: "insider", label: "人 / 角色", cls: "wname", sortv: function (a) { return g(a, "insider", "person", "name"); },
        html: function (a) { return esc(g(a, "insider", "person", "name")) + '<div class="role">' + esc(g(a, "role", "role_label", "relationship")) + "</div>"; } },
      { k: "action", label: "动作", cls: "wact", sortv: function (a) { return g(a, "action", "code"); },
        html: function (a) {
          var c = g(a, "code"), act = g(a, "action", "code_desc");
          return (c ? codeChip(c) + " " : "") + esc(act) + (a.reason || a.rule ? '<div class="role">' + esc(g(a, "reason", "rule")) + "</div>" : "");
        } },
      { k: "shares", label: "股数", num: true, html: function (a) { return fmtInt(a.shares); } },
      { k: "amount", label: "金额", num: true, sortv: function (a) { return g(a, "amount", "value"); }, html: function (a) { return fmtMoney(g(a, "amount", "value") || null); } },
      { k: "is_10b5_1", label: "10b5-1", sortv: function (a) { return a.is_10b5_1 ? 1 : 0; }, html: function (a) { return yesNo(a.is_10b5_1); } },
      { k: "when", label: "时间 (SGT)", cls: "nw", sortv: function (a) { return g(a, "accepted_utc", "date", "filed", "trade_date"); },
        html: function (a) {
          var t = a.accepted_utc ? sgt(a.accepted_utc) : g(a, "date_sgt", "date", "filed", "trade_date");
          return esc(t) + (a.trade_date ? '<div class="role">交易日 ' + esc(a.trade_date) + "</div>" : "");
        } },
      { k: "url", label: "链接", nosort: true, html: function (a) { return link(a.url); } }
    ], { status: "s-alerts", sortKey: "_lvl", sortDir: -1,
         tie: function (a, b) { return cmp(g(b, "accepted_utc", "date", "filed"), g(a, "accepted_utc", "date", "filed")); },
         rowClass: function (a) { return a._lvl === "high" ? "bigsell" : a._lvl === "mid" ? "unmatched" : ""; },
         empty: "当前没有 [高]/[中] 提醒" });
    tbl.setRows(list.slice());
  }

  // ---------- header ----------
  function renderHeader() {
    var m = S.meta, c = m.counts || {}, r = m.range || {};
    var failed = (m.failed_tickers || []);
    var gen = sgt(m.generated_utc, true);
    $("#meta").innerHTML =
      "最后更新：<b>" + esc(gen) + " SGT (UTC+8)</b>" +
      " · 数据范围：申报日 " + esc(r.filed_from || "?") + " ~ " + esc(r.filed_to || "?") + "（" + esc(r.days || "?") + " 天）" +
      " · 关注 " + (m.tickers || []).length + " 个 ticker" +
      (m.partial_run ? ' · <span class="warn">本次为部分抓取</span>' : "") +
      (failed.length ? ' · <span class="warn">抓取失败：' + esc(failed.join(", ")) + "</span>" : "") +
      '<span class="role" style="color:#98a2b3"> · 页面生成 ' + esc(sgt(S.site.site_generated_utc)) + " SGT</span>";
    var stat = function (k, v, cls) { return '<div class="stat ' + (cls || "") + '"><div class="v">' + v + '</div><div class="k">' + k + "</div></div>"; };
    $("#stats").innerHTML =
      stat("交易记录", fmtInt(c.transactions)) +
      stat("Form 4 申报", fmtInt(c.form4_filings)) +
      stat("S 卖出笔数", fmtInt(c.code_S)) +
      stat("P 买入笔数", fmtInt(c.code_P), "gr") +
      stat("Form 144", fmtInt(c.form144)) +
      stat("144 未匹配", fmtInt(c.form144_unmatched), "hl");
  }

  // ---------- tabs ----------
  function showTab(name) {
    $all(".tabs button").forEach(function (b) { b.classList.toggle("active", b.dataset.tab === name); });
    $all(".panel").forEach(function (p) { p.classList.toggle("active", p.id === "tab-" + name); });
    if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
    var btn = $('.tabs button[data-tab="' + name + '"]');
    if (btn && btn.scrollIntoView) btn.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  function tabFromHash() {
    var h = (location.hash || "").slice(1);
    if (h && document.getElementById("tab-" + h)) showTab(h);
  }
  $all(".tabs button").forEach(function (b) { b.addEventListener("click", function () { showTab(b.dataset.tab); }); });

  // ---------- boot ----------
  function fail(e) {
    $("#meta").innerHTML = '<span class="warn">数据加载失败：' + esc(e && e.message || e) + "</span>（请通过 HTTP 访问本页，而不是 file://）";
    if (window.console) console.error(e);
  }
  function optional(name) {
    return name ? getJSON(name).catch(function (e) { if (window.console) console.warn(e); return null; }) : Promise.resolve(null);
  }
  getJSON("site.json").then(function (site) {
    S.site = site;
    S.th = site.thresholds || {};
    S.codeDesc = site.code_desc || {};
    var f = site.files || {};
    return Promise.all([getJSON(f.meta), getJSON(f.tx_recent), getJSON(f.summary), getJSON(f.form144),
                        optional(f.plans), optional(f.alerts)]);
  }).then(function (res) {
    S.meta = res[0];
    S.tx = decodeTx(res[1]);
    renderHeader();
    setupTx();
    setupF144(res[3].form144 || []);
    setupSummary(res[2].tickers || []);
    setupPlans(res[4]);
    setupAlerts(res[5]);
    tabFromHash();
    window.addEventListener("hashchange", tabFromHash);
    document.body.setAttribute("data-ready", "1");
  }).catch(fail);
})();
