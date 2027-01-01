// ── 顶栏独立「摆位复盘」前端视图（双 7x4 棋盘对比 / 逐干员纯事实翻译 / 按需单干员反事实对照） ──
(function (global) {
  "use strict";

  const POLL_INTERVAL_MS = 4000;
  const BOARD_COLS = 7;
  const BOARD_ROWS = 4;

  const SPECIAL_TERRAIN_LABELS = {
    infection: "源石",
    speedup: "加速",
    mire: "沼泽",
    hide: "隐匿",
  };

  const BACKEND_META = {
    rust: { label: "Rust 4线程真战", cls: "is-rust" },
    python: { label: "Python 推演", cls: "is-python" },
    python_fallback: { label: "Python 推演（兜底）", cls: "is-python" },
    v040_native: { label: "0.4.0 原生试打搜索", cls: "is-v040" },
    nn_only: { label: "纯神经网络直出", cls: "is-nn" },
  };

  const DELTA_PRIORITY = {
    moved_and_turned: 0,
    moved: 1,
    turned: 2,
    deployed: 3,
    unchanged: 4,
  };

  const RUN_MODE_LABELS = {
    auto: "自动托管",
    single: "单回合辅助",
    dry: "演练预览",
  };

  const REASON_TAG_LABELS = {
    deploy: "上场",
    move: "移位",
    turn: "转向",
    hold: "稳守",
    stack: "叠层",
    coverage: "覆路",
    terrain: "地形",
    sim: "推演",
  };

  const PROFESSION_LABELS = {
    PIONEER: "先锋",
    VANGUARD: "先锋",
    WARRIOR: "近卫",
    GUARD: "近卫",
    TANK: "重装",
    DEFENDER: "重装",
    SNIPER: "狙击",
    CASTER: "术师",
    MEDIC: "医疗",
    SUPPORT: "辅助",
    SUPPORTER: "辅助",
    SPECIAL: "特种",
    SPECIALIST: "特种",
  };

  function formatReasonTag(tag) {
    const raw = String(tag || "").trim();
    if (!raw) return "证据";
    const key = raw.toLowerCase();
    return REASON_TAG_LABELS[key] || raw;
  }

  function formatProfessionLabel(prof) {
    const raw = String(prof || "").trim();
    if (!raw) return "";
    return PROFESSION_LABELS[raw.toUpperCase()] || raw;
  }

  const state = {
    tabActive: false,
    followLatest: true,
    pollTimer: null,
    refreshInFlight: false,
    matches: [],
    records: [],
    selectedMatchId: "",
    selectedRecordId: "",
    currentRecord: null,
    compareMode: "before",
    selectedUid: null,
    cfCache: new Map(),      // key: `${recordId}:${uid}` -> counterfactual data
    cfLoading: new Set(),    // key: `${recordId}:${uid}`
    cfErrors: new Map(),     // key: `${recordId}:${uid}` -> string
    cfCollapsed: new Set(),  // key: `${recordId}:${uid}` -> hidden when toggled
    boundEvents: false,
  };

  function getEl(id) {
    return typeof document !== "undefined" && document && typeof document.getElementById === "function"
      ? document.getElementById(id)
      : null;
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function normalizeDir(dir) {
    const raw = String(dir == null ? "" : dir).trim().toLowerCase();
    if (raw === "right" || raw === "r" || raw === "右") return "right";
    if (raw === "left" || raw === "l" || raw === "左") return "left";
    if (raw === "up" || raw === "u" || raw === "上") return "up";
    if (raw === "down" || raw === "d" || raw === "下") return "down";
    return "";
  }

  function dirArrow(dir) {
    const d = normalizeDir(dir);
    return ({ right: "→", left: "←", up: "↑", down: "↓" })[d] || "";
  }

  function dirLabelCn(dir) {
    const d = normalizeDir(dir);
    return ({ right: "右", left: "左", up: "上", down: "下" })[d] || "未知";
  }

  function finiteNum(v) {
    if (v === null || v === undefined || v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function formatPct(v, assumeRatio = true) {
    const n = finiteNum(v);
    if (n === null) return "-";
    const pct = (assumeRatio && Math.abs(n) <= 1.0001) ? n * 100 : n;
    return pct.toFixed(1) + "%";
  }

  function formatBossPct(v) {
    const n = finiteNum(v);
    if (n === null) return "-";
    // Accept both 0..1 fraction (1 - damage) and 0..100 percentage cleanly.
    const pct = (n >= 0 && n <= 1.0001) ? n * 100 : n;
    return pct.toFixed(1) + "%";
  }

  function formatSignedDelta(delta, unit, higherIsBetter, scale100 = false) {
    const n = finiteNum(delta);
    if (n === null) return { text: "-", cls: "is-flat" };
    const val = scale100 ? n * 100 : n;
    if (Math.abs(val) < 0.005) {
      return { text: unit === "%" ? "0.0%" : "0", cls: "is-flat" };
    }
    const sign = val > 0 ? "+" : "";
    let body;
    if (unit === "%") body = sign + val.toFixed(1) + "%";
    else if (unit === "hp") body = sign + Math.round(val).toLocaleString("zh-CN");
    else if (unit === "layer") body = sign + val.toFixed(1) + " 层";
    else if (unit === "score") body = sign + val.toFixed(1);
    else body = sign + val.toFixed(2);
    const better = higherIsBetter ? (val > 0) : (val < 0);
    return { text: body, cls: better ? "is-better" : "is-worse" };
  }

  function formatDeltaBadge(deltaKind) {
    const kind = String(deltaKind || "unchanged");
    if (kind === "deployed") {
      return { kind, shortLabel: "新", fullLabel: "新上场", cls: "is-deployed" };
    }
    if (kind === "moved_and_turned") {
      return { kind, shortLabel: "挪+转", fullLabel: "挪格+转向", cls: "is-moved-turned" };
    }
    if (kind === "moved") {
      return { kind, shortLabel: "挪", fullLabel: "仅挪格", cls: "is-moved" };
    }
    if (kind === "turned") {
      return { kind, shortLabel: "转", fullLabel: "仅转向", cls: "is-turned" };
    }
    return { kind: "unchanged", shortLabel: "", fullLabel: "维持原位", cls: "is-unchanged" };
  }

  function getBackendInfo(backend) {
    const key = String(backend || "").trim();
    if (BACKEND_META[key]) return BACKEND_META[key];
    return { label: key || "未知引擎", cls: "is-nn" };
  }

  function sortOperatorsForCards(afterPlan) {
    const list = Array.isArray(afterPlan) ? afterPlan.slice() : [];
    return list
      .map((unit, idx) => ({ unit, idx }))
      .sort((a, b) => {
        const pa = DELTA_PRIORITY[a.unit && a.unit.delta_kind] ?? 4;
        const pb = DELTA_PRIORITY[b.unit && b.unit.delta_kind] ?? 4;
        if (pa !== pb) return pa - pb;
        return a.idx - b.idx;
      })
      .map(x => x.unit);
  }

  function buildTileMap(tiles, plans) {
    const map = new Map();
    const list = Array.isArray(tiles) ? tiles : [];
    for (const t of list) {
      if (!t || typeof t !== "object") continue;
      const c = Number(t.col);
      const r = Number(t.row);
      if (Number.isFinite(c) && Number.isFinite(r)) {
        map.set(`${c},${r}`, t);
      }
    }
    const unitCellHints = new Map();
    for (const plan of plans) {
      if (!Array.isArray(plan)) continue;
      for (const u of plan) {
        if (!u) continue;
        const c = Number(u.col);
        const r = Number(u.row);
        if (Number.isFinite(c) && Number.isFinite(r)) {
          unitCellHints.set(`${c},${r}`, Boolean(u.is_high));
        }
      }
    }
    const hasPartialTileList = list.length > 0 && list.length < BOARD_COLS * BOARD_ROWS;
    const out = new Map();
    for (let r = 0; r < BOARD_ROWS; r++) {
      for (let c = 0; c < BOARD_COLS; c++) {
        const key = `${c},${r}`;
        const raw = map.get(key);
        if (raw) {
          out.set(key, {
            col: c,
            row: r,
            is_high: Boolean(raw.is_high),
            is_sealed_ground: Boolean(raw.is_sealed_ground),
            special_terrain: String(raw.special_terrain || ""),
            on_route: Boolean(raw.on_route),
            is_obstacle: Boolean(
              raw.is_obstacle ||
              raw.obstacle ||
              raw.terrain_kind === "obstacle" ||
              raw.ch === "X" ||
              (raw.allowed === false && !unitCellHints.has(key))
            ),
          });
        } else if (hasPartialTileList && !unitCellHints.has(key)) {
          out.set(key, {
            col: c,
            row: r,
            is_high: false,
            is_sealed_ground: false,
            special_terrain: "",
            on_route: false,
            is_obstacle: true,
          });
        } else {
          out.set(key, {
            col: c,
            row: r,
            is_high: Boolean(unitCellHints.get(key)),
            is_sealed_ground: false,
            special_terrain: "",
            on_route: false,
            is_obstacle: false,
          });
        }
      }
    }
    return out;
  }

  function renderMoveArrowsSvg(afterPlan, selectedUid) {
    const units = Array.isArray(afterPlan) ? afterPlan : [];
    const paths = [];
    const hasSel = selectedUid !== null && selectedUid !== undefined && selectedUid !== "";
    for (const u of units) {
      if (!u || u.newly_fielded || !Array.isArray(u.prev_cell) || u.prev_cell.length < 2) continue;
      const c0 = Number(u.prev_cell[0]);
      const r0 = Number(u.prev_cell[1]);
      const c1 = Number(u.col);
      const r1 = Number(u.row);
      if (!Number.isFinite(c0) || !Number.isFinite(r0) || !Number.isFinite(c1) || !Number.isFinite(r1)) continue;
      if (c0 === c1 && r0 === r1) continue;

      const x1 = (c0 + 0.5) * 100;
      const y1 = (r0 + 0.5) * 100;
      const x2 = (c1 + 0.5) * 100;
      const y2 = (r1 + 0.5) * 100;
      const dx = x2 - x1;
      const dy = y2 - y1;
      const dist = Math.hypot(dx, dy) || 1;
      const trimStart = Math.min(20, dist * 0.2);
      const trimEnd = Math.min(24, dist * 0.25);
      const sx = x1 + (dx / dist) * trimStart;
      const sy = y1 + (dy / dist) * trimStart;
      const ex = x2 - (dx / dist) * trimEnd;
      const ey = y2 - (dy / dist) * trimEnd;
      // Offset curve gently along right normal so A<->B swaps stay separated and legible.
      const curve = Math.min(26, dist * 0.16);
      const nx = -dy / dist;
      const ny = dx / dist;
      const cx = (sx + ex) * 0.5 + nx * curve;
      const cy = (sy + ey) * 0.5 + ny * curve;

      const isActive = hasSel && String(u.uid) === String(selectedUid);
      const cls = isActive ? "lr-move-path is-active" : (hasSel ? "lr-move-path is-dim" : "lr-move-path");
      const marker = isActive ? "url(#lrArrowActive)" : "url(#lrArrowDefault)";
      paths.push(
        `<path class="${cls}" d="M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}" marker-end="${marker}" />`
      );
    }
    if (!paths.length) return "";
    return (
      '<svg class="lr-move-svg" viewBox="0 0 700 400" preserveAspectRatio="none" aria-hidden="true">' +
      "<defs>" +
      '<marker id="lrArrowDefault" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">' +
      '<path d="M 0 1 L 9 5 L 0 9 z" fill="rgba(255, 184, 77, 0.85)" />' +
      "</marker>" +
      '<marker id="lrArrowActive" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">' +
      '<path d="M 0 1 L 9 5 L 0 9 z" fill="#ff7875" />' +
      "</marker>" +
      "</defs>" +
      paths.join("") +
      "</svg>"
    );
  }

  function renderBoardHtml(plan, tiles, options) {
    const opts = options && typeof options === "object" ? options : {};
    const side = opts.side === "before" ? "before" : "after";
    const units = Array.isArray(plan) ? plan : [];
    const afterPlan = Array.isArray(opts.afterPlan) ? opts.afterPlan : (side === "after" ? units : []);
    const beforePlan = Array.isArray(opts.beforePlan) ? opts.beforePlan : (side === "before" ? units : []);
    const selectedUid = opts.selectedUid !== undefined ? opts.selectedUid : null;
    const hasSel = selectedUid !== null && selectedUid !== undefined && selectedUid !== "";

    const tileMap = buildTileMap(tiles, [units, afterPlan, beforePlan]);
    const unitByCell = new Map();
    for (const u of units) {
      if (!u) continue;
      const c = Number(u.col);
      const r = Number(u.row);
      if (Number.isFinite(c) && Number.isFinite(r)) {
        unitByCell.set(`${c},${r}`, u);
      }
    }

    const selectedAfter = hasSel
      ? afterPlan.find(u => u && String(u.uid) === String(selectedUid)) || null
      : null;
    const selectedBefore = hasSel
      ? beforePlan.find(u => u && String(u.uid) === String(selectedUid)) || null
      : null;

    let prevGhostKey = "";
    if (side === "before" && hasSel) {
      if (opts.compareMode && opts.compareMode !== "before" && selectedBefore) {
        prevGhostKey = `${Number(selectedBefore.col)},${Number(selectedBefore.row)}`;
      } else if (selectedAfter && Array.isArray(selectedAfter.prev_cell) && selectedAfter.prev_cell.length >= 2) {
        prevGhostKey = `${Number(selectedAfter.prev_cell[0])},${Number(selectedAfter.prev_cell[1])}`;
      } else if (selectedBefore) {
        prevGhostKey = `${Number(selectedBefore.col)},${Number(selectedBefore.row)}`;
      }
    }

    const attackSet = new Set();
    const skillSet = new Set();
    if (side === "after" && selectedAfter) {
      for (const pt of (Array.isArray(selectedAfter.attack_cells) ? selectedAfter.attack_cells : [])) {
        if (Array.isArray(pt) && pt.length >= 2) {
          attackSet.add(`${Number(pt[0])},${Number(pt[1])}`);
        }
      }
      for (const pt of (Array.isArray(selectedAfter.skill_attack_cells) ? selectedAfter.skill_attack_cells : [])) {
        if (Array.isArray(pt) && pt.length >= 2) {
          const k = `${Number(pt[0])},${Number(pt[1])}`;
          if (!attackSet.has(k)) skillSet.add(k);
        }
      }
    }

    const cellsHtml = [];
    for (let r = 0; r < BOARD_ROWS; r++) {
      for (let c = 0; c < BOARD_COLS; c++) {
        const key = `${c},${r}`;
        const t = tileMap.get(key);
        const u = unitByCell.get(key) || null;
        const classes = ["lr-tile"];
        if (t.is_obstacle) classes.push("is-obstacle");
        else if (t.is_high) classes.push("is-high");
        else if (t.is_sealed_ground) classes.push("is-sealed");
        else if (t.on_route) classes.push("is-route");
        else classes.push("is-ground");
        if (t.special_terrain) classes.push("has-special");
        if (u) classes.push("has-unit");

        const isAttack = side === "after" && attackSet.has(key);
        const isSkill = side === "after" && skillSet.has(key);
        const isAttackRoute = isAttack && t.on_route;
        if (isAttack) classes.push("is-attack-cell");
        if (isSkill) classes.push("is-skill-cell");
        if (isAttackRoute) classes.push("is-attack-route");

        const isGhost = side === "before" && prevGhostKey === key;
        if (isGhost) classes.push("is-prev-ghost");

        const isSelectedHere = Boolean(u && hasSel && String(u.uid) === String(selectedUid));
        if (isSelectedHere) classes.push("is-selected-unit");

        let terrainTag = "";
        if (isAttackRoute) {
          terrainTag = '<span class="lr-terrain-tag is-route-hit" title="攻击范围覆盖怪路">压路</span>';
        } else if (t.special_terrain) {
          const spLabel = SPECIAL_TERRAIN_LABELS[t.special_terrain] || t.special_terrain;
          terrainTag = `<span class="lr-terrain-tag">${escapeHtml(spLabel)}</span>`;
        } else if (t.is_high) {
          terrainTag = '<span class="lr-terrain-tag">高</span>';
        } else if (t.is_sealed_ground) {
          terrainTag = '<span class="lr-terrain-tag">封</span>';
        } else if (t.on_route) {
          terrainTag = '<span class="lr-terrain-tag">路</span>';
        }

        let unitHtml = "";
        let attrs = `data-col="${c}" data-row="${r}"`;
        if (u) {
          const badge = side === "after" ? formatDeltaBadge(u.delta_kind) : { shortLabel: "", cls: "" };
          const star = u.elite ? '<span class="lr-unit-star" title="精锐">★</span>' : "";
          const arrow = dirArrow(u.dir);
          const dirCn = dirLabelCn(u.dir);
          const deltaHtml = badge.shortLabel
            ? `<span class="lr-delta-badge ${badge.cls}">${escapeHtml(badge.shortLabel)}</span>`
            : "";
          const titleTip = `${u.name || "干员"}${u.elite ? "★" : ""} (${c},${r}) 朝${dirCn}`;
          attrs += ` data-action="select-op" data-uid="${escapeHtml(u.uid)}" role="button" tabindex="0" title="${escapeHtml(titleTip)}"`;
          unitHtml =
            `<div class="lr-tile-unit">` +
            `<div class="lr-unit-name">${escapeHtml(u.name || "干员")}${star}</div>` +
            `<div class="lr-tile-foot">` +
            `<span class="lr-dir-badge" title="朝${escapeHtml(dirCn)}">${escapeHtml(arrow || "·")}</span>` +
            `${deltaHtml}` +
            `</div></div>`;
        } else if (isGhost) {
          unitHtml = '<span class="lr-ghost-tag">原位</span>';
        }

        cellsHtml.push(
          `<div class="${classes.join(" ")}" ${attrs}>` +
          `<div class="lr-tile-top"><span>${c},${r}</span>${terrainTag}</div>` +
          `${unitHtml}` +
          `</div>`
        );
      }
    }

    const svgOverlay = (side === "after" && opts.showMoveArrows !== false)
      ? renderMoveArrowsSvg(afterPlan, selectedUid)
      : "";

    return (
      '<div class="lr-board-wrap">' +
      `<div class="lr-board-grid">${cellsHtml.join("")}</div>` +
      svgOverlay +
      "</div>"
    );
  }

  function renderHeadlineHtml(record) {
    const summary = (record && record.summary) || {};
    const backendInfo = getBackendInfo(summary.backend);
    const headline = summary.headline || (summary.changed ? "本回合已调整摆位方案" : "本回合维持当前摆位");
    const runModeLabel = RUN_MODE_LABELS[record.run_mode] || record.run_mode || "";

    const metaParts = [];
    if (record.round != null) metaParts.push(`第 ${escapeHtml(record.round)} 回合`);
    if (record.map_name || record.map_id) metaParts.push(escapeHtml(record.map_name || record.map_id));
    if (record.is_boss_wave) metaParts.push(`首领波：${escapeHtml(record.boss_name || record.boss_id || "Boss")}`);
    if (record.model_name || record.model_id) metaParts.push(escapeHtml(record.model_name || record.model_id));
    if (runModeLabel) metaParts.push(escapeHtml(runModeLabel));
    if (record.is_coop) metaParts.push("联机");
    if (record.updated_at) metaParts.push(escapeHtml(record.updated_at));

    const factors = Array.isArray(summary.decision_factors) ? summary.decision_factors : [];
    const pills = factors.map(f => `<span class="lr-factor-pill">${escapeHtml(f)}</span>`);

    const diag = summary.uabq_diag;
    if (diag && typeof diag === "object") {
      if (diag.econ_arch) pills.push(`<span class="lr-factor-pill is-diag">经济：${escapeHtml(diag.econ_arch)}</span>`);
      if (diag.steering_mode) pills.push(`<span class="lr-factor-pill is-diag">引导：${escapeHtml(diag.steering_mode)}</span>`);
      if (finiteNum(diag.greed_stack_level) !== null) {
        pills.push(`<span class="lr-factor-pill is-diag">贪欲 ${Number(diag.greed_stack_level).toFixed(2)}</span>`);
      }
      if (finiteNum(diag.dead_prob) !== null) {
        pills.push(`<span class="lr-factor-pill is-diag">暴毙风险 ${formatPct(diag.dead_prob, true)}</span>`);
      }
    }

    return (
      '<div class="lr-headline-top">' +
      '<div class="lr-headline-main">' +
      `<h2 class="lr-headline-text">${escapeHtml(headline)}</h2>` +
      `<div class="lr-meta-line tnum">${metaParts.join('<span class="lr-meta-sep">·</span>')}</div>` +
      "</div>" +
      `<span class="lr-backend-badge ${backendInfo.cls}">${escapeHtml(backendInfo.label)}</span>` +
      "</div>" +
      (pills.length ? `<div class="lr-factors-row">${pills.join("")}</div>` : "")
    );
  }

  function renderMetricCard(label, prevStr, afterStr, deltaObj) {
    const deltaHtml = deltaObj && deltaObj.text !== "-"
      ? `<span class="lr-delta ${deltaObj.cls}">${escapeHtml(deltaObj.text)}</span>`
      : "";
    return (
      '<div class="lr-metric-card">' +
      `<span class="lr-metric-label">${escapeHtml(label)}</span>` +
      '<div class="lr-metric-vals">' +
      `<span class="lr-metric-flow"><span class="lr-metric-prev">${escapeHtml(prevStr)}</span><span class="lr-metric-arrow">→</span><span>${escapeHtml(afterStr)}</span></span>` +
      deltaHtml +
      "</div>" +
      "</div>"
    );
  }

  function getSelectedCandidate(record, compareMode) {
    if (!record || typeof compareMode !== "string" || !compareMode.startsWith("cand_")) return null;
    const idx = Number(compareMode.slice(5));
    const cands = Array.isArray(record.candidates) ? record.candidates : [];
    if (!Number.isInteger(idx) || idx < 0 || idx >= cands.length) return null;
    return cands[idx] || null;
  }

  function renderMetricsBarHtml(record, compareMode) {
    const summary = (record && record.summary) || {};
    const backend = String(summary.backend || "");
    const afterM = summary.after_metrics && typeof summary.after_metrics === "object" ? summary.after_metrics : null;
    const cand = getSelectedCandidate(record, compareMode);

    if (backend === "nn_only" || (!afterM && (!summary.before_metrics || compareMode === "before") && !cand)) {
      return (
        '<div class="lr-metrics-notice">' +
        "<strong>未运行战斗推演</strong>" +
        "<span>本回合为纯神经网络直出，仅展示双棋盘差异与地形、攻距、叠层规则证据。</span>" +
        "</div>"
      );
    }

    let noticeHtml = "";
    let leftM = summary.before_metrics && typeof summary.before_metrics === "object" ? summary.before_metrics : null;
    let leftUnmeasured = false;

    if (cand) {
      if (cand.metrics_available === false || !cand.metrics) {
        leftM = null;
        leftUnmeasured = true;
        noticeHtml =
          '<div class="lr-metrics-notice is-warn">' +
          `<strong>${escapeHtml(cand.label || "神经网络候选")} · NN 原始候选 · 未单跑指标</strong>` +
          "<span>左侧棋盘展示该神经网络原始候选，未单独运行战斗推演；右侧保留 AI 最终阵的真实推演指标。</span>" +
          "</div>";
      } else {
        leftM = cand.metrics;
      }
    }

    if (!leftM && !afterM) {
      return (
        noticeHtml +
        '<div class="lr-metrics-notice">' +
        "<strong>未运行战斗推演</strong>" +
        "<span>本回合无可用战斗模拟指标。</span>" +
        "</div>"
      );
    }

    const cards = [];
    const lv = (k) => (leftM ? finiteNum(leftM[k]) : null);
    const rv = (k) => (afterM ? finiteNum(afterM[k]) : null);

    // 1) Win probability
    if (lv("win_prob") !== null || rv("win_prob") !== null) {
      const l = lv("win_prob");
      const r = rv("win_prob");
      const prevStr = leftUnmeasured ? "未单跑" : formatPct(l, true);
      const afterStr = formatPct(r, true);
      const d = (l !== null && r !== null) ? formatSignedDelta(r - l, "%", true, true) : null;
      cards.push(renderMetricCard("预估胜率", prevStr, afterStr, d));
    }

    // 2) Expected leaks
    if (lv("expected_leaks") !== null || rv("expected_leaks") !== null) {
      const l = lv("expected_leaks");
      const r = rv("expected_leaks");
      const prevStr = leftUnmeasured ? "未单跑" : (l !== null ? l.toFixed(2) + " 怪" : "-");
      const afterStr = r !== null ? r.toFixed(2) + " 怪" : "-";
      const d = (l !== null && r !== null) ? formatSignedDelta(r - l, "num", false) : null;
      cards.push(renderMetricCard("预计漏怪", prevStr, afterStr, d));
    }

    // 3) Expected HP loss
    if (lv("expected_hp_loss") !== null || rv("expected_hp_loss") !== null) {
      const l = lv("expected_hp_loss");
      const r = rv("expected_hp_loss");
      const prevStr = leftUnmeasured ? "未单跑" : (l !== null ? l.toFixed(2) + " 血" : "-");
      const afterStr = r !== null ? r.toFixed(2) + " 血" : "-";
      const d = (l !== null && r !== null) ? formatSignedDelta(r - l, "num", false) : null;
      cards.push(renderMetricCard("预计掉血", prevStr, afterStr, d));
    }

    // 4) Boss metrics: STRICT separation between Rust team damage share, Rust boss_hp_pct (%), and Python raw HP
    if (lv("boss_damage_share") !== null || rv("boss_damage_share") !== null) {
      const l = lv("boss_damage_share");
      const r = rv("boss_damage_share");
      const prevStr = leftUnmeasured ? "未单跑" : formatBossPct(l);
      const afterStr = formatBossPct(r);
      const lNorm = l !== null ? ((l >= 0 && l <= 1.0001) ? l * 100 : l) : null;
      const rNorm = r !== null ? ((r >= 0 && r <= 1.0001) ? r * 100 : r) : null;
      const d = (lNorm !== null && rNorm !== null) ? formatSignedDelta(rNorm - lNorm, "%", true, false) : null;
      cards.push(renderMetricCard("本席首领伤害占比", prevStr, afterStr, d));
    } else if (lv("boss_hp_pct") !== null || rv("boss_hp_pct") !== null) {
      const l = lv("boss_hp_pct");
      const r = rv("boss_hp_pct");
      const prevStr = leftUnmeasured ? "未单跑" : formatBossPct(l);
      const afterStr = formatBossPct(r);
      const lNorm = l !== null ? ((l >= 0 && l <= 1.0001) ? l * 100 : l) : null;
      const rNorm = r !== null ? ((r >= 0 && r <= 1.0001) ? r * 100 : r) : null;
      const d = (lNorm !== null && rNorm !== null) ? formatSignedDelta(rNorm - lNorm, "%", false, false) : null;
      cards.push(renderMetricCard("Boss 剩血占比", prevStr, afterStr, d));
    } else if (lv("boss_hp_remaining") !== null || rv("boss_hp_remaining") !== null) {
      const l = lv("boss_hp_remaining");
      const r = rv("boss_hp_remaining");
      const prevStr = leftUnmeasured ? "未单跑" : (l !== null ? Math.round(l).toLocaleString("zh-CN") : "-");
      const afterStr = r !== null ? Math.round(r).toLocaleString("zh-CN") : "-";
      const d = (l !== null && r !== null) ? formatSignedDelta(r - l, "hp", false) : null;
      cards.push(renderMetricCard("Boss 剩余血量", prevStr, afterStr, d));
    }

    // 5) Stacking: STRICT unit separation between Rust `rust_layers` and Python `stack_score`
    if (lv("rust_layers") !== null || rv("rust_layers") !== null) {
      const l = lv("rust_layers");
      const r = rv("rust_layers");
      const prevStr = leftUnmeasured ? "未单跑" : (l !== null ? l.toFixed(1) + " 层" : "-");
      const afterStr = r !== null ? r.toFixed(1) + " 层" : "-";
      const d = (l !== null && r !== null) ? formatSignedDelta(r - l, "layer", true) : null;
      cards.push(renderMetricCard("Rust 叠层估值", prevStr, afterStr, d));
    } else if (lv("stack_score") !== null || rv("stack_score") !== null) {
      const l = lv("stack_score");
      const r = rv("stack_score");
      const prevStr = leftUnmeasured ? "未单跑" : (l !== null ? l.toFixed(1) : "-");
      const afterStr = r !== null ? r.toFixed(1) : "-";
      const d = (l !== null && r !== null) ? formatSignedDelta(r - l, "score", true) : null;
      cards.push(renderMetricCard("站位叠层分", prevStr, afterStr, d));
    }

    return noticeHtml + (cards.length ? `<div class="lr-metrics-grid">${cards.join("")}</div>` : "");
  }

  function renderCounterfactualHtml(cf) {
    if (!cf || typeof cf !== "object") return "";
    const engineNote = cf.engine_note || "单席反事实对照（Python combat_sim · 5 固定种子，基准与变体同口径）";
    const waveNote = typeof cf.wave_note === "string" ? cf.wave_note.trim() : "";
    const summary = cf.summary || "";
    const base = cf.baseline && typeof cf.baseline === "object" ? cf.baseline : null;
    const variants = Array.isArray(cf.variants) ? cf.variants : [];

    let baselineHtml = "";
    if (base) {
      const parts = [];
      if (finiteNum(base.win_prob) !== null) parts.push(`胜率 ${formatPct(base.win_prob, true)}`);
      if (finiteNum(base.expected_leaks) !== null) parts.push(`漏怪 ${Number(base.expected_leaks).toFixed(2)}`);
      if (finiteNum(base.expected_hp_loss) !== null) parts.push(`掉血 ${Number(base.expected_hp_loss).toFixed(2)}`);
      if (finiteNum(base.boss_hp_remaining) !== null) parts.push(`Boss 剩血 ${Math.round(Number(base.boss_hp_remaining)).toLocaleString("zh-CN")}`);
      if (finiteNum(base.stack_score) !== null) parts.push(`叠层 ${Number(base.stack_score).toFixed(1)}`);
      if (parts.length) {
        baselineHtml = `<div class="lr-cf-baseline">当前最终阵基准：${escapeHtml(parts.join(" · "))}</div>`;
      }
    }

    const kindBadge = (v) => {
      const k = String(v.kind || "");
      if (k === "swap_prev") return '<span class="lr-cf-kind is-swap">互换</span>';
      if (k === "revert_all") return '<span class="lr-cf-kind is-revert">整盘回退</span>';
      if (k === "prev_pos") return '<span class="lr-cf-kind">回原位</span>';
      if (k === "turn") return '<span class="lr-cf-kind">转向</span>';
      return "";
    };

    const rowsHtml = variants.map(v => {
      const label = escapeHtml(v.label || "对照变体");
      const swapTag = (v.kind === "swap_prev" && v.swapped_with)
        ? `<span class="lr-cf-swap-tag">互换：${escapeHtml(v.swapped_with)}</span>`
        : "";
      if (v.legal === false) {
        return (
          '<tr class="is-skipped">' +
          `<td>${kindBadge(v)}${label}${swapTag}</td>` +
          `<td colspan="5">已跳过：${escapeHtml(v.skip_reason || "不满足地形/部署规则")}</td>` +
          `<td><span class="lr-delta is-flat">${escapeHtml(v.verdict || "跳过")}</span></td>` +
          "</tr>"
        );
      }
      const dWin = formatSignedDelta(v.delta_win_prob, "%", true, true);
      const dLeak = formatSignedDelta(v.delta_leaks, "num", false);
      const dHp = formatSignedDelta(v.delta_hp_loss, "num", false);
      const dBoss = formatSignedDelta(v.delta_boss_hp, "hp", false);
      const dStack = formatSignedDelta(v.delta_stack, "score", true);
      const verdictText = v.verdict || "接近";
      const verdictCls = (verdictText.includes("更差") || verdictText.includes("劣") || verdictText.includes("降") || verdictText.includes("多漏"))
        ? "is-worse"
        : ((verdictText.includes("更优") || verdictText.includes("更好") || verdictText.includes("优于") || verdictText.includes("升")) ? "is-better" : "is-flat");

      return (
        "<tr>" +
        `<td>${kindBadge(v)}${label}${swapTag}</td>` +
        `<td><span class="lr-delta ${dWin.cls}">${escapeHtml(dWin.text)}</span></td>` +
        `<td><span class="lr-delta ${dLeak.cls}">${escapeHtml(dLeak.text)}</span></td>` +
        `<td><span class="lr-delta ${dHp.cls}">${escapeHtml(dHp.text)}</span></td>` +
        `<td><span class="lr-delta ${dBoss.cls}">${escapeHtml(dBoss.text)}</span></td>` +
        `<td><span class="lr-delta ${dStack.cls}">${escapeHtml(dStack.text)}</span></td>` +
        `<td><span class="lr-delta ${verdictCls}">${escapeHtml(verdictText)}</span></td>` +
        "</tr>"
      );
    }).join("");

    return (
      '<div class="lr-cf-panel" data-stop-select="1">' +
      `<div class="lr-cf-engine-note">${escapeHtml(engineNote)}</div>` +
      (waveNote ? `<div class="lr-cf-wave-note">${escapeHtml(waveNote)}</div>` : "") +
      (summary ? `<div class="lr-cf-summary">${escapeHtml(summary)}</div>` : "") +
      baselineHtml +
      '<div class="lr-cf-table-wrap">' +
      '<table class="lr-cf-table">' +
      "<thead><tr><th>对照变体</th><th>胜率差</th><th>漏怪差</th><th>掉血差</th><th>Boss 血差</th><th>叠层差</th><th>结论</th></tr></thead>" +
      `<tbody>${rowsHtml || '<tr><td colspan="7">暂无可用对照变体</td></tr>'}</tbody>` +
      "</table>" +
      "</div>" +
      "</div>"
    );
  }

  function formatTransitionText(u) {
    const col = Number(u.col);
    const row = Number(u.row);
    const curDirCn = dirLabelCn(u.dir);
    const kind = String(u.delta_kind || "unchanged");
    if (kind === "deployed" || u.newly_fielded) {
      return `新上场 → (${col},${row}) 朝${curDirCn}`;
    }
    if (Array.isArray(u.prev_cell) && u.prev_cell.length >= 2) {
      const c0 = Number(u.prev_cell[0]);
      const r0 = Number(u.prev_cell[1]);
      const prevDirCn = dirLabelCn(u.prev_dir || u.dir);
      if (c0 !== col || r0 !== row || prevDirCn !== curDirCn) {
        return `(${c0},${r0}) 朝${prevDirCn} → (${col},${row}) 朝${curDirCn}`;
      }
    }
    return `(${col},${row}) 朝${curDirCn}（维持原位）`;
  }

  function renderOpCardsHtml(record) {
    const recordId = String((record && record.record_id) || "");
    const sorted = sortOperatorsForCards(record && record.after_plan);
    if (!sorted.length) {
      return '<div class="muted-note">本回合未记录已部署干员。</div>';
    }

    return sorted.map(u => {
      const uid = u.uid;
      const cacheKey = `${recordId}:${uid}`;
      const badge = formatDeltaBadge(u.delta_kind);
      const isSelected = state.selectedUid !== null && String(state.selectedUid) === String(uid);
      const star = u.elite ? '<span class="lr-unit-star" title="精锐">★</span>' : "";
      const profBits = [];
      const profLabel = formatProfessionLabel(u.profession);
      if (profLabel) profBits.push(profLabel);
      if (finiteNum(u.block) !== null) profBits.push(`阻挡 ${u.block}`);
      const profHtml = profBits.length
        ? `<span class="lr-card-prof">${escapeHtml(profBits.join(" · "))}</span>`
        : "";

      const equips = Array.isArray(u.equips) ? u.equips : [];
      const equipsHtml = equips.length
        ? '<div class="lr-card-equips"><span>装备：</span>' + equips.map(eq => {
            const eqName = typeof eq === "string" ? eq : (eq && eq.name ? eq.name : "");
            const eqElite = typeof eq === "object" && eq && eq.elite ? "★" : "";
            return eqName ? `<span class="lr-equip-pill">${escapeHtml(eqName)}${eqElite}</span>` : "";
          }).join("") + "</div>"
        : "";

      const reasons = Array.isArray(u.reasons) ? u.reasons : [];
      const reasonsHtml = reasons.length
        ? '<ul class="lr-reasons-list">' + reasons.map(r => {
            const rawTag = typeof r === "object" && r && r.tag ? r.tag : "";
            const tag = formatReasonTag(rawTag);
            const text = typeof r === "string" ? r : (r && r.text ? r.text : "");
            return `<li class="lr-reason-item"><span class="lr-reason-tag">${escapeHtml(tag)}</span><span>${escapeHtml(text)}</span></li>`;
          }).join("") + "</ul>"
        : '<div class="muted-note">暂无额外规则证据。</div>';

      const isLoading = state.cfLoading.has(cacheKey);
      const cachedCf = state.cfCache.get(cacheKey) || null;
      const errMsg = state.cfErrors.get(cacheKey) || "";
      const isCollapsed = state.cfCollapsed.has(cacheKey);

      let btnContent = "检查其余选项";
      if (isLoading) btnContent = '<span class="lr-spinner" aria-hidden="true"></span>正在检查其余选项…';
      else if (cachedCf && !isCollapsed) btnContent = "已检查 · 收起对照表";
      else if (cachedCf && isCollapsed) btnContent = "已检查 · 展开对照表";

      let cfBoxHtml = "";
      if (errMsg) {
        cfBoxHtml = `<div class="lr-cf-error" data-stop-select="1">${escapeHtml(errMsg)}</div>`;
      } else if (cachedCf && !isCollapsed) {
        cfBoxHtml = renderCounterfactualHtml(cachedCf);
      }

      return (
        `<article class="lr-op-card ${badge.cls}${isSelected ? " is-selected" : ""}" data-action="select-op" data-uid="${escapeHtml(uid)}">` +
        '<div class="lr-card-head">' +
        `<div class="lr-card-ident"><span class="lr-card-name">${escapeHtml(u.name || "干员")}${star}</span>${profHtml}</div>` +
        `<span class="lr-delta-badge ${badge.cls}">${escapeHtml(badge.fullLabel)}</span>` +
        "</div>" +
        `<div class="lr-card-pos">${escapeHtml(formatTransitionText(u))}</div>` +
        equipsHtml +
        reasonsHtml +
        '<div class="lr-card-actions">' +
        `<button type="button" class="btn btn-xs lr-cf-btn" data-action="run-cf" data-record-id="${escapeHtml(recordId)}" data-uid="${escapeHtml(uid)}"${isLoading ? " disabled" : ""}>${btnContent}</button>` +
        "</div>" +
        cfBoxHtml +
        "</article>"
      );
    }).join("");
  }

  function renderEmptyStateHtml() {
    const eyeSvg = (typeof global.icon === "function")
      ? global.icon("eye")
      : '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12Q12-3 22 12 12 27 2 12M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0"/></svg>';
    return (
      `<div class="lr-empty-icon" aria-hidden="true">${eyeSvg}</div>` +
      "<h2>暂无摆位复盘记录</h2>" +
      "<p>启动任意一局 <strong>自动托管（auto）</strong>、<strong>单回合辅助（single）</strong> 或 <strong>演练预览（dry）</strong> 后，AI 每次完成摆位都会自动在此记录双 7×4 棋盘对比与逐干员事实翻译理由。</p>" +
      '<p class="lr-empty-note">说明：第一版仅采集走主摆位规划管线的托管/单回合/演练模式，暂不含「手操监听（advisor）」高频旁路轮询记录。</p>'
    );
  }

  function syncCompareSelect(record) {
    const sel = getEl("lrCompareSelect");
    if (!sel) return;
    const summary = (record && record.summary) || {};
    const isV040 = summary.backend === "v040_native";
    const cands = (!isV040 && record && Array.isArray(record.candidates)) ? record.candidates.slice(0, 3) : [];

    const opts = ['<option value="before">原阵 vs AI 最终阵</option>'];
    cands.forEach((cand, idx) => {
      const baseLabel = (cand && cand.label) ? String(cand.label) : `候选 #${(cand && cand.rank) || (idx + 1)}`;
      let suffix = "";
      if (cand && cand.metrics_available === false) {
        suffix = "（NN 原始候选 · 未单跑指标）";
      } else if (cand && cand.metrics && finiteNum(cand.metrics.win_prob) !== null) {
        suffix = `（胜率 ${formatPct(cand.metrics.win_prob, true)}）`;
      }
      opts.push(`<option value="cand_${idx}">${escapeHtml(baseLabel + suffix)} vs AI 最终阵</option>`);
    });

    sel.innerHTML = opts.join("");
    if (cands.length === 0) {
      state.compareMode = "before";
      sel.value = "before";
      sel.disabled = true;
      sel.title = "当前引擎仅提供原阵对比";
    } else {
      sel.disabled = false;
      sel.title = "切换左侧对比棋盘";
      const validVal = state.compareMode === "before" || (state.compareMode.startsWith("cand_") && Number(state.compareMode.slice(5)) < cands.length);
      if (!validVal) state.compareMode = "before";
      sel.value = state.compareMode;
    }
    if (typeof global.syncCustomSelect === "function") global.syncCustomSelect(sel);
  }

  function renderMatchSelect() {
    const sel = getEl("lrMatchSelect");
    if (!sel) return;
    if (!state.matches.length) {
      sel.innerHTML = '<option value="">暂无对局记录</option>';
      sel.value = "";
      sel.disabled = true;
      if (typeof global.syncCustomSelect === "function") global.syncCustomSelect(sel);
      return;
    }
    sel.disabled = false;
    sel.innerHTML = state.matches.map(m => {
      const mid = typeof m === "string" ? m : String(m.match_id || "");
      let label = typeof m === "string" ? m : String(m.label || "");
      if (!label) {
        const bits = [`对局 ${mid}`];
        if (m.latest_round != null) bits.push(`至 R${m.latest_round}`);
        if (m.count != null) bits.push(`${m.count} 回合`);
        if (m.model_name) bits.push(m.model_name);
        label = bits.join(" · ");
      }
      return `<option value="${escapeHtml(mid)}">${escapeHtml(label)}</option>`;
    }).join("");
    if (state.selectedMatchId && state.matches.some(m => (typeof m === "string" ? m : m.match_id) === state.selectedMatchId)) {
      sel.value = state.selectedMatchId;
    } else {
      const firstId = typeof state.matches[0] === "string" ? state.matches[0] : String(state.matches[0].match_id || "");
      state.selectedMatchId = firstId;
      sel.value = firstId;
    }
    if (typeof global.syncCustomSelect === "function") global.syncCustomSelect(sel);
  }

  function renderRoundPills() {
    const host = getEl("lrRoundPills");
    const metaEl = getEl("lrRoundMeta");
    if (!host) return;
    const filtered = state.records
      .filter(r => !state.selectedMatchId || String(r.match_id || "") === String(state.selectedMatchId))
      .slice()
      .sort((a, b) => (Number(a.round) || 0) - (Number(b.round) || 0));

    if (!filtered.length) {
      host.innerHTML = '<span class="muted-note">暂无回合</span>';
      if (metaEl) metaEl.textContent = "";
      return;
    }

    if (metaEl) {
      const changedCnt = filtered.filter(r => Boolean(r.changed !== undefined ? r.changed : r.summary && r.summary.changed)).length;
      metaEl.textContent = `共 ${filtered.length} 回合 · ${changedCnt} 回合有换阵`;
    }

    host.innerHTML = filtered.map(r => {
      const rid = String(r.record_id || "");
      const active = rid === state.selectedRecordId;
      const changed = Boolean(r.changed !== undefined ? r.changed : r.summary && r.summary.changed);
      const isBoss = Boolean(r.is_boss_wave);
      const cls = ["lr-round-pill"];
      if (active) cls.push("is-active");
      if (isBoss) cls.push("is-boss");
      const dot = changed ? '<span class="lr-pill-dot" title="本回合调整了摆位"></span>' : "";
      const boss = isBoss ? '<span class="lr-pill-boss">BOSS</span>' : "";
      return `<button type="button" class="${cls.join(" ")}" data-action="select-record" data-record-id="${escapeHtml(rid)}" aria-pressed="${active ? "true" : "false"}"><span>R${escapeHtml(r.round)}</span>${dot}${boss}</button>`;
    }).join("");
  }

  function hydrateCachedCounterfactuals(record) {
    if (!record || !record.record_id || !record.counterfactuals || typeof record.counterfactuals !== "object") return;
    const rid = String(record.record_id);
    for (const [uidKey, cf] of Object.entries(record.counterfactuals)) {
      if (cf && typeof cf === "object") {
        state.cfCache.set(`${rid}:${uidKey}`, cf);
      }
    }
  }

  function renderReviewDetail(record) {
    const emptyEl = getEl("lrEmptyState");
    const contentEl = getEl("lrContent");

    if (!record || typeof record !== "object") {
      state.currentRecord = null;
      if (emptyEl) {
        emptyEl.innerHTML = renderEmptyStateHtml();
        emptyEl.hidden = false;
      }
      if (contentEl) contentEl.hidden = true;
      syncCompareSelect(null);
      return;
    }

    const isNewRecord = !state.currentRecord || state.currentRecord.record_id !== record.record_id;
    state.currentRecord = record;
    state.selectedRecordId = String(record.record_id || "");
    if (record.match_id) state.selectedMatchId = String(record.match_id);
    if (isNewRecord) {
      state.selectedUid = null;
    }
    hydrateCachedCounterfactuals(record);

    if (emptyEl) emptyEl.hidden = true;
    if (contentEl) contentEl.hidden = false;

    syncCompareSelect(record);

    const headlineEl = getEl("lrHeadline");
    if (headlineEl) headlineEl.innerHTML = renderHeadlineHtml(record);

    const metricsEl = getEl("lrMetricsBar");
    if (metricsEl) metricsEl.innerHTML = renderMetricsBarHtml(record, state.compareMode);

    const cand = getSelectedCandidate(record, state.compareMode);
    const leftPlan = cand ? (Array.isArray(cand.plan) ? cand.plan : []) : (Array.isArray(record.before_plan) ? record.before_plan : []);
    const afterPlan = Array.isArray(record.after_plan) ? record.after_plan : [];

    const beforeTitleEl = getEl("lrBeforeTitle");
    if (beforeTitleEl) {
      if (cand) {
        const sub = cand.metrics_available === false ? "NN 原始候选 · 未单跑指标" : "推演候选对比";
        beforeTitleEl.innerHTML = `<span>${escapeHtml(cand.label || "候选阵")}</span><span class="lr-board-sub">${escapeHtml(sub)}</span>`;
      } else {
        beforeTitleEl.innerHTML = '<span>原阵（摆位前）</span><span class="lr-board-sub">回合输入阵型</span>';
      }
    }

    const afterTitleEl = getEl("lrAfterTitle");
    if (afterTitleEl) {
      const selOp = state.selectedUid !== null
        ? afterPlan.find(u => u && String(u.uid) === String(state.selectedUid))
        : null;
      const selTag = selOp
        ? `<button type="button" class="lr-clear-sel-btn" data-action="clear-select">已聚焦：${escapeHtml(selOp.name || "干员")} ✕</button>`
        : '<span class="lr-board-sub">点击干员查看攻距与原位</span>';
      afterTitleEl.innerHTML = `<span>AI 最终阵</span>${selTag}`;
    }

    const boardBeforeEl = getEl("lrBoardBefore");
    if (boardBeforeEl) {
      boardBeforeEl.innerHTML = renderBoardHtml(leftPlan, record.tiles, {
        side: "before",
        selectedUid: state.selectedUid,
        beforePlan: leftPlan,
        afterPlan,
        compareMode: state.compareMode,
      });
    }

    const boardAfterEl = getEl("lrBoardAfter");
    if (boardAfterEl) {
      boardAfterEl.innerHTML = renderBoardHtml(afterPlan, record.tiles, {
        side: "after",
        selectedUid: state.selectedUid,
        beforePlan: leftPlan,
        afterPlan,
        compareMode: state.compareMode,
        showMoveArrows: !cand,
      });
    }

    const cardsMetaEl = getEl("lrOpCardsMeta");
    if (cardsMetaEl) {
      const changedUnits = afterPlan.filter(u => u && u.delta_kind && u.delta_kind !== "unchanged").length;
      cardsMetaEl.textContent = `共 ${afterPlan.length} 名干员 · ${changedUnits} 名有变动`;
    }

    const cardsEl = getEl("lrOpCards");
    if (cardsEl) {
      cardsEl.innerHTML = renderOpCardsHtml(record);
    }

    renderRoundPills();
  }

  function setCompareMode(mode) {
    state.compareMode = String(mode || "before");
    if (state.currentRecord) {
      renderReviewDetail(state.currentRecord);
    }
  }

  function selectOperator(uid, options) {
    const toggle = Boolean(options && options.toggle);
    if (uid === null || uid === undefined || uid === "") {
      state.selectedUid = null;
    } else if (toggle && state.selectedUid !== null && String(state.selectedUid) === String(uid)) {
      state.selectedUid = null;
    } else {
      state.selectedUid = uid;
    }
    if (state.currentRecord) {
      renderReviewDetail(state.currentRecord);
    }
  }

  async function selectRecord(recordId) {
    const rid = String(recordId || "");
    if (!rid) return null;
    state.selectedRecordId = rid;
    renderRoundPills();
    try {
      const res = await fetch(`/api/layout-review/detail?record_id=${encodeURIComponent(rid)}`);
      const data = await res.json();
      if (!res.ok || !data || data.ok === false || !data.record) {
        return null;
      }
      renderReviewDetail(data.record);
      return data.record;
    } catch (err) {
      console.warn("读取摆位复盘详情失败", err);
      return null;
    }
  }

  async function refreshHistory(opts) {
    const options = opts && typeof opts === "object" ? opts : {};
    if (state.refreshInFlight) return null;
    state.refreshInFlight = true;
    try {
      const matchParam = options.matchId !== undefined ? String(options.matchId || "") : "";
      const query = matchParam
        ? `?limit=60&match_id=${encodeURIComponent(matchParam)}`
        : "?limit=60";
      const res = await fetch(`/api/layout-review/history${query}`);
      const data = await res.json();
      if (!res.ok || !data || data.ok === false) {
        return null;
      }

      state.matches = Array.isArray(data.matches) ? data.matches : [];
      state.records = Array.isArray(data.records) ? data.records : [];
      const latest = data.latest && typeof data.latest === "object" ? data.latest : null;

      if (!state.records.length && !latest) {
        state.selectedMatchId = "";
        state.selectedRecordId = "";
        renderMatchSelect();
        renderRoundPills();
        renderReviewDetail(null);
        return data;
      }

      if (matchParam) {
        state.selectedMatchId = matchParam;
      } else if (!state.selectedMatchId || state.followLatest) {
        if (latest && latest.match_id) {
          state.selectedMatchId = String(latest.match_id);
        } else if (state.matches.length) {
          const m0 = state.matches[0];
          state.selectedMatchId = typeof m0 === "string" ? m0 : String(m0.match_id || "");
        }
      }

      renderMatchSelect();

      const matchRecords = state.records.filter(r => !state.selectedMatchId || String(r.match_id || "") === String(state.selectedMatchId));
      const latestInMatch = matchRecords.length
        ? matchRecords.slice().sort((a, b) => (Number(a.round) || 0) - (Number(b.round) || 0))[matchRecords.length - 1]
        : null;

      let targetId = state.selectedRecordId;
      const existsInList = targetId && matchRecords.some(r => String(r.record_id) === String(targetId));
      if (options.selectLatest || (state.followLatest && !options.keepSelection) || !existsInList) {
        if (latest && (!state.selectedMatchId || String(latest.match_id || "") === String(state.selectedMatchId))) {
          targetId = String(latest.record_id || "");
        } else if (latestInMatch) {
          targetId = String(latestInMatch.record_id || "");
        }
      }

      renderRoundPills();

      if (latest && String(latest.record_id || "") === String(targetId)) {
        renderReviewDetail(latest);
      } else if (targetId && (!state.currentRecord || String(state.currentRecord.record_id) !== String(targetId))) {
        await selectRecord(targetId);
      } else if (state.currentRecord) {
        renderReviewDetail(state.currentRecord);
      }
      return data;
    } catch (err) {
      console.warn("刷新摆位复盘列表失败", err);
      return null;
    } finally {
      state.refreshInFlight = false;
    }
  }

  async function runCounterfactual(recordId, uid, options) {
    const rid = String(recordId || (state.currentRecord && state.currentRecord.record_id) || "");
    if (!rid || uid === null || uid === undefined || uid === "") return null;
    const key = `${rid}:${uid}`;
    const toggleCollapse = Boolean(options && options.toggleIfCached);

    if (state.cfCache.has(key)) {
      if (toggleCollapse) {
        if (state.cfCollapsed.has(key)) state.cfCollapsed.delete(key);
        else state.cfCollapsed.add(key);
      } else {
        state.cfCollapsed.delete(key);
      }
      state.cfErrors.delete(key);
      if (state.currentRecord) renderReviewDetail(state.currentRecord);
      return state.cfCache.get(key);
    }

    if (state.cfLoading.has(key)) return null;
    state.cfLoading.add(key);
    state.cfErrors.delete(key);
    state.cfCollapsed.delete(key);
    if (state.currentRecord) renderReviewDetail(state.currentRecord);

    try {
      const numericUid = Number(uid);
      const res = await fetch("/api/layout-review/counterfactual", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          record_id: rid,
          uid: Number.isFinite(numericUid) ? numericUid : uid,
        }),
      });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = null;
      }

      if (res.status === 429) {
        const msg = (data && (data.message || data.error))
          ? `反事实真战验证忙碌（${data.message || data.error}），请稍后再试。`
          : "当前正在计算另一名干员的反事实对照，请稍后再试。";
        state.cfErrors.set(key, msg);
        return null;
      }
      if (!res.ok || !data || data.ok === false) {
        const errTxt = (data && (data.message || data.error)) || `请求失败（HTTP ${res.status}）`;
        state.cfErrors.set(key, `反事实对照验证失败：${errTxt}`);
        return null;
      }

      const cf = data.counterfactual || data.result || null;
      if (cf && typeof cf === "object") {
        state.cfCache.set(key, cf);
        state.cfErrors.delete(key);
        return cf;
      }
      state.cfErrors.set(key, "反事实对照返回为空，请稍后重试。");
      return null;
    } catch (err) {
      state.cfErrors.set(key, `反事实对照请求异常：${err && err.message ? err.message : "网络错误"}`);
      return null;
    } finally {
      state.cfLoading.delete(key);
      if (state.currentRecord) renderReviewDetail(state.currentRecord);
    }
  }

  async function clearHistory() {
    try {
      const res = await fetch("/api/layout-review/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json();
      if (!res.ok || !data || data.ok === false) return null;
      state.matches = [];
      state.records = [];
      state.selectedMatchId = "";
      state.selectedRecordId = "";
      state.currentRecord = null;
      state.selectedUid = null;
      state.compareMode = "before";
      state.cfCache.clear();
      state.cfErrors.clear();
      state.cfCollapsed.clear();
      renderMatchSelect();
      renderRoundPills();
      renderReviewDetail(null);
      if (typeof global.showToast === "function") {
        global.showToast(`已清空摆位复盘记录（共 ${data.cleared ?? 0} 条）`);
      }
      return data;
    } catch (err) {
      console.warn("清空摆位复盘记录失败", err);
      return null;
    }
  }

  function stopPolling() {
    if (state.pollTimer !== null) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function syncPolling() {
    stopPolling();
    const chk = getEl("lrFollowLatest");
    if (chk) state.followLatest = Boolean(chk.checked);
    if (!state.tabActive || !state.followLatest) return;
    state.pollTimer = setInterval(() => {
      if (!state.tabActive || !state.followLatest) {
        stopPolling();
        return;
      }
      if (typeof document !== "undefined" && document && document.hidden) return;
      refreshHistory();
    }, POLL_INTERVAL_MS);
  }

  function bindUiEventsOnce() {
    if (state.boundEvents) return;
    state.boundEvents = true;

    const matchSel = getEl("lrMatchSelect");
    if (matchSel) {
      matchSel.addEventListener("change", () => {
        state.selectedMatchId = String(matchSel.value || "");
        state.selectedRecordId = "";
        const firstMatch = state.matches[0];
        const latestMatchId = firstMatch ? (typeof firstMatch === "string" ? firstMatch : String(firstMatch.match_id || "")) : "";
        if (latestMatchId && state.selectedMatchId && state.selectedMatchId !== latestMatchId) {
          const follow = getEl("lrFollowLatest");
          if (follow && follow.checked) {
            follow.checked = false;
            state.followLatest = false;
            syncPolling();
          }
        }
        refreshHistory({ matchId: state.selectedMatchId, selectLatest: true });
      });
    }

    const cmpSel = getEl("lrCompareSelect");
    if (cmpSel) {
      cmpSel.addEventListener("change", () => {
        setCompareMode(cmpSel.value);
      });
    }

    const followChk = getEl("lrFollowLatest");
    if (followChk) {
      state.followLatest = Boolean(followChk.checked);
      followChk.addEventListener("change", () => {
        state.followLatest = Boolean(followChk.checked);
        syncPolling();
        if (state.followLatest && state.tabActive) {
          refreshHistory({ selectLatest: true });
        }
      });
    }

    const refreshBtn = getEl("lrBtnRefresh");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        refreshHistory({ keepSelection: !state.followLatest });
      });
    }

    const clearBtn = getEl("lrBtnClear");
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        clearHistory();
      });
    }

    const panel = getEl("panelLayoutReview");
    if (panel) {
      panel.addEventListener("click", (ev) => {
        const target = ev && ev.target;
        if (!target || typeof target.closest !== "function") return;

        const cfBtn = target.closest('[data-action="run-cf"]');
        if (cfBtn) {
          ev.stopPropagation();
          runCounterfactual(cfBtn.getAttribute("data-record-id"), cfBtn.getAttribute("data-uid"), { toggleIfCached: true });
          return;
        }

        if (target.closest('[data-stop-select="1"]')) {
          return;
        }

        const clearSelBtn = target.closest('[data-action="clear-select"]');
        if (clearSelBtn) {
          selectOperator(null);
          return;
        }

        const pillBtn = target.closest('[data-action="select-record"]');
        if (pillBtn) {
          const rid = pillBtn.getAttribute("data-record-id");
          const follow = getEl("lrFollowLatest");
          if (follow && follow.checked) {
            follow.checked = false;
            state.followLatest = false;
            syncPolling();
          }
          selectRecord(rid);
          return;
        }

        const opEl = target.closest('[data-action="select-op"]');
        if (opEl) {
          selectOperator(opEl.getAttribute("data-uid"), { toggle: true });
        }
      });

      panel.addEventListener("keydown", (ev) => {
        if (!ev || (ev.key !== "Enter" && ev.key !== " ")) return;
        const target = ev.target;
        if (!target || typeof target.closest !== "function") return;
        const opTile = target.closest('.lr-tile[data-action="select-op"]');
        if (opTile) {
          ev.preventDefault();
          selectOperator(opTile.getAttribute("data-uid"), { toggle: true });
        }
      });
    }
  }

  async function onTabActivated() {
    bindUiEventsOnce();
    state.tabActive = true;
    const chk = getEl("lrFollowLatest");
    if (chk) state.followLatest = Boolean(chk.checked);
    syncPolling();
    return refreshHistory();
  }

  function onTabDeactivated() {
    state.tabActive = false;
    stopPolling();
  }

  function getState() {
    return {
      tabActive: state.tabActive,
      followLatest: state.followLatest,
      selectedMatchId: state.selectedMatchId,
      selectedRecordId: state.selectedRecordId,
      compareMode: state.compareMode,
      selectedUid: state.selectedUid,
      cacheSize: state.cfCache.size,
    };
  }

  bindUiEventsOnce();

  const LayoutReviewUI = {
    onTabActivated,
    onTabDeactivated,
    refreshHistory,
    selectRecord,
    setCompareMode,
    selectOperator,
    runCounterfactual,
    clearHistory,
    renderBoardHtml,
    formatDeltaBadge,
    renderReviewDetail,
    escapeHtml,
    formatReasonTag,
    sortOperatorsForCards,
    renderCounterfactualHtml,
    renderMetricsBarHtml,
    renderHeadlineHtml,
    renderOpCardsHtml,
    renderEmptyStateHtml,
    getState,
  };

  if (typeof global !== "undefined") {
    global.LayoutReviewUI = LayoutReviewUI;
  }
})(typeof window !== "undefined" ? window : globalThis);
