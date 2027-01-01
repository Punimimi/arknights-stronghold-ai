// ── 自定义暗色下拉框（.cselect）与分页/底栏切换控制 ──

let openSelectObserver = null;

function closeAllCustomSelects(exceptWrap = null) {
  openSelectObserver?.disconnect();
  openSelectObserver = null;
  document.querySelectorAll(".cselect.open").forEach(w => {
    if (w === exceptWrap) return;
    w.classList.remove("open", "drop-up");
    const trg = w.querySelector(".cselect-trigger");
    if (trg) trg.setAttribute("aria-expanded", "false");
    const card = w.closest(".card, .wb-drawer-card");
    if (card) card.classList.remove("has-open-select");
  });
}

function syncCustomSelect(sel) {
  if (!sel || !sel._cselect) return;
  const { wrap, trigger, labelEl, menu } = sel._cselect;
  const opts = [...sel.options];
  const curOpt = opts.find(o => o.value === sel.value) || opts[0];
  labelEl.textContent = curOpt ? curOpt.textContent : "";
  trigger.title = labelEl.textContent;
  trigger.disabled = sel.disabled;
  const labelNode = sel.labels && sel.labels[0];
  const rawLabel = labelNode
    ? (labelNode.querySelector("span") ? labelNode.querySelector("span").textContent : labelNode.textContent)
    : (sel.getAttribute("aria-label") || "");
  trigger.setAttribute("aria-label", `${String(rawLabel).trim()} ${labelEl.textContent}`.trim());

  menu.innerHTML = "";
  const appendOptItem = (o) => {
    const item = document.createElement("div");
    item.className = "cselect-item" + (o.value === sel.value ? " active" : "");
    item.dataset.value = o.value;
    item.setAttribute("role", "option");
    item.tabIndex = -1;
    item.setAttribute("aria-selected", String(o.value === sel.value));
    item.textContent = o.textContent;
    item.onclick = (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (o.disabled || sel.disabled) return;
      trigger.focus({ preventScroll: true });
      const changed = sel.value !== o.value;
      sel.value = o.value;
      syncCustomSelect(sel);
      closeAllCustomSelects();
      if (changed) {
        sel.dispatchEvent(new Event("input", { bubbles: true }));
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      }
    };
    menu.appendChild(item);
  };

  [...sel.children].forEach(node => {
    if (node.tagName === "OPTGROUP") {
      const gHdr = document.createElement("div");
      gHdr.className = "cselect-group";
      gHdr.textContent = node.label || "";
      menu.appendChild(gHdr);
      [...node.children].forEach(ch => {
        if (ch.tagName === "OPTION") appendOptItem(ch);
      });
    } else if (node.tagName === "OPTION") {
      appendOptItem(node);
    }
  });
  wrap.classList.toggle("disabled", Boolean(sel.disabled));
}

function enhanceSelect(sel) {
  if (!sel || sel._cselect) return;
  const wrap = document.createElement("div");
  const isInline = (sel.style && sel.style.width === "auto") || sel.classList.contains("sel-inline");
  const isCompact = isInline || Boolean(sel.closest(".ed-field, .wb-opening-grid, .wb-engine-model-row"));
  wrap.className = "cselect" + (isInline ? " cselect-inline" : "") + (isCompact ? " cselect-compact" : "");
  if (sel.id) wrap.dataset.for = sel.id;

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "cselect-trigger";
  const labelEl = document.createElement("span");
  labelEl.className = "cselect-label";
  const arrowEl = document.createElement("span");
  arrowEl.className = "cselect-arrow";
  arrowEl.setAttribute("aria-hidden", "true");
  arrowEl.textContent = "▾";
  trigger.appendChild(labelEl);
  trigger.appendChild(arrowEl);

  const menu = document.createElement("div");
  menu.className = "cselect-menu";

  sel.parentNode.insertBefore(wrap, sel);
  wrap.appendChild(sel);
  sel.classList.add("cselect-native");
  sel.tabIndex = -1;
  wrap.appendChild(trigger);
  wrap.appendChild(menu);

  sel._cselect = { wrap, trigger, labelEl, menu };
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  menu.setAttribute("role", "listbox");

  wrap.addEventListener("keydown", ev => {
    if (ev.key === "Tab") {
      closeAllCustomSelects();
      return;
    }
    if (ev.key === "Escape" && wrap.classList.contains("open")) {
      ev.preventDefault();
      ev.stopPropagation();
      closeAllCustomSelects();
      trigger.focus();
      return;
    }
    const current = ev.target.closest(".cselect-item");
    if (current && ["Enter", " "].includes(ev.key)) {
      ev.preventDefault();
      current.click();
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(ev.key)) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (!wrap.classList.contains("open")) trigger.click();
    const options = [...menu.querySelectorAll(".cselect-item")];
    if (!options.length) return;
    const i = options.indexOf(current || menu.querySelector(".active"));
    const next = ev.key === "Home"
      ? 0
      : (ev.key === "End" ? options.length - 1 : i + (ev.key === "ArrowUp" ? -1 : 1));
    options[Math.max(0, Math.min(next, options.length - 1))]?.focus();
  });

  function positionMenu(host) {
    if (!wrap.classList.contains("open")) return;
    const rect = trigger.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const bounds = host?.getBoundingClientRect();
    const spaceBelow = Math.min(window.innerHeight, bounds?.bottom ?? Infinity) - rect.bottom;
    const spaceAbove = rect.top - Math.max(0, bounds?.top || 0);
    wrap.classList.toggle("drop-up", spaceBelow < 240 && spaceAbove > spaceBelow);
    const above = wrap.classList.contains("drop-up");
    menu.style.maxHeight = Math.min(300, Math.max(64, (above ? spaceAbove : spaceBelow) - 12)) + "px";
    menu.style.left = "0px";
    const left = Math.max(8, (bounds?.left ?? 0) + 8);
    const right = Math.min(document.documentElement.clientWidth, bounds?.right ?? Infinity) - 12;
    menu.style.maxWidth = Math.min(360, Math.max(rect.width, right - left)) + "px";
    const overflow = rect.left + menu.offsetWidth - right;
    if (overflow > 0) menu.style.left = -Math.min(overflow, Math.max(0, rect.left - left)) + "px";
  }

  trigger.onclick = (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (sel.disabled) return;
    const willOpen = !wrap.classList.contains("open");
    closeAllCustomSelects(wrap);
    if (willOpen) {
      syncCustomSelect(sel);
      wrap.classList.add("open");
      trigger.setAttribute("aria-expanded", "true");
      const host = wrap.closest("#launchSettings, .wb-drawer-body, .wb-settings-content, .wb-opening-strip, dialog, .roi-dlg-body");
      const position = () => positionMenu(host);
      position();
      // 窄屏折叠、恢复桌面宽度或侧栏尺寸变化时，按可见空间重算，不保留隐藏时的零宽。
      if (typeof ResizeObserver === "function") {
        let scheduled = false;
        const observer = new ResizeObserver(() => {
          if (scheduled) return;
          scheduled = true;
          requestAnimationFrame(() => {
            scheduled = false;
            if (openSelectObserver === observer) position();
          });
        });
        openSelectObserver = observer;
        openSelectObserver.observe(trigger);
        if (host) openSelectObserver.observe(host);
      }
      const card = wrap.closest(".card, .preset-bar, .preset-board-panel");
      if (card) card.classList.add("has-open-select");
      const act = menu.querySelector(".cselect-item.active");
      if (act) menu.scrollTop = Math.max(0, act.offsetTop - menu.clientHeight / 2);
    } else {
      wrap.classList.remove("open", "drop-up");
      trigger.setAttribute("aria-expanded", "false");
      const card = wrap.closest(".card, .preset-bar, .preset-board-panel");
      if (card) card.classList.remove("has-open-select");
    }
  };

  sel.addEventListener("change", () => syncCustomSelect(sel));
  const obs = new MutationObserver(() => syncCustomSelect(sel));
  obs.observe(sel, { childList: true, subtree: true, characterData: true });
  syncCustomSelect(sel);
}

function enhanceAllSelects() {
  document.querySelectorAll("select:not([data-native-select])").forEach(enhanceSelect);
  if (!window._cselectDocBound) {
    window._cselectDocBound = true;
    document.addEventListener("click", (ev) => {
      if (!ev.target || !ev.target.closest || !ev.target.closest(".cselect")) {
        closeAllCustomSelects();
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        closeAllCustomSelects();
      }
    });
  }
}

// 主页保留日志和开局状态。切到工具页时不销毁未保存的草稿。
const workspacePages = [
  ["main", "tabMain", "panelMain"],
  ["review", "tabLayoutReview", "panelLayoutReview"],
  ["leaderboard", "tabLeaderboard", "panelLeaderboard"],
  ["calibration", "btnRoiEditor", "panelCalibration"],
  ["editor", "dtabEditor", "panelEditor"],
].filter(([, tab, panel]) => byId(tab) && byId(panel));

const detailPages = [
  ["logs", "dtabLogs", "dpaneLogs"],
  ["shadow", "dtabShadow", "dpaneShadow"],
  ["shot", "dtabShot", "dpaneShot"],
  ["advisor", "dtabAdvisor", "dpaneAdvisor"],
  ["manual", "dtabManual", "dpaneManual"],
].filter(([, tab, panel]) => byId(tab) && byId(panel));

const strategyPages = [
  ["bond", "stabBond", "spaneBond"],
  ["engine", "stabEngine", "spaneEngine"],
  ["auto", "stabAuto", "spaneAuto"],
].filter(([, tab, panel]) => byId(tab) && byId(panel));

const settingsCategories = [
  ["secDevice", "cfgTabDevice", "secDevice"],
  ["secPercept", "cfgTabPercept", "secPercept"],
  ["secGpu", "cfgTabGpu", "secGpu"],
  ["secModelLibrary", "dtabModel", "secModelLibrary"],
  ["secMaintenance", "cfgTabMaint", "secMaintenance"],
].filter(([, tab, panel]) => byId(tab) && byId(panel));

let activeStrategyTab = "bond";
let activeSettingsCat = "secDevice";

function selectPage(pages, key, focusTab) {
  for (const [name, tid, pid] of pages) {
    const tab = byId(tid);
    const panel = byId(pid);
    if (!tab || !panel) continue;
    const active = key === name;
    tab.setAttribute("aria-selected", String(active));
    tab.setAttribute("aria-controls", pid);
    tab.toggleAttribute("focusgroupstart", active);
    tab.tabIndex = active ? 0 : -1;
    if (active) panel.removeAttribute("hidden");
    else panel.setAttribute("hidden", "until-found");
    if (active && focusTab) tab.focus({ preventScroll: true });
  }
}

function ensureLeaderboardLoaded() {
  const frame = byId("leaderboardFrame");
  if (!frame) return;
  const target = frame.dataset.src || "/leaderboard?theme=dark";
  if (!frame.getAttribute("src")) {
    frame.src = target;
  }
}

function reloadLeaderboardFrame() {
  const frame = byId("leaderboardFrame");
  if (!frame) return;
  const base = frame.dataset.src || "/leaderboard?theme=dark";
  const sep = base.includes("?") ? "&" : "?";
  frame.src = `${base}${sep}ts=${Date.now()}`;
}

function switchMainTab(tabKey, focusTab = false, push = true) {
  const prev = activeMainTab;
  const next = workspacePages.some(([key]) => key === tabKey) ? tabKey : "main";
  if (push && activeMainTab !== next) {
    history.pushState(null, "", "#" + next);
  }
  activeMainTab = next;
  selectPage(workspacePages, next, focusTab);
  const skip = document.querySelector(".skip-link");
  if (skip) skip.href = "#" + (next === "main" ? "mainContent" : workspacePages.find(([k]) => k === next)[2]);
  window.scrollTo(0, 0);
  if (prev === "review" && next !== "review") window.LayoutReviewUI?.onTabDeactivated?.();
  if (next === "calibration") openRoiEditor();
  if (next === "editor" && typeof renderEdAllVisual === "function") renderEdAllVisual();
  if (next === "leaderboard") ensureLeaderboardLoaded();
  if (next === "review") window.LayoutReviewUI?.onTabActivated?.();
  if (next === "main" && activeDockTab === "shot" && typeof openScreenshot === "function") openScreenshot();
  syncControls();
}

function switchDockTab(tabKey, focusTab = false) {
  if (tabKey === "model") {
    openSettingsPanel("secModelLibrary");
    return;
  }
  if (activeMainTab !== "main") switchMainTab("main", false, false);
  const next = detailPages.some(([key]) => key === tabKey) ? tabKey : "logs";
  if (next !== "shot" && typeof setAimEquip === "function") setAimEquip(false);
  activeDockTab = next;
  selectPage(detailPages, next, focusTab);
  if (next === "shadow" && latestAiMemory && typeof renderMatchDetails === "function") renderMatchDetails(latestAiMemory);
  if (next === "shot" && typeof openScreenshot === "function") openScreenshot();
  requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
}

function toggleOpeningBar(forceCollapse) {
  const strip = byId("decisionSettings");
  const btn = byId("btnToggleOpeningBar");
  const lbl = byId("openingBarToggleLabel");
  const focusBtn = byId("btnLogs");
  const focusLbl = byId("logToggleLabel");
  if (!strip) return;
  const collapsed = typeof forceCollapse === "boolean"
    ? forceCollapse
    : !strip.classList.contains("is-collapsed");
  strip.classList.toggle("is-collapsed", collapsed);
  if (btn) btn.setAttribute("aria-expanded", String(!collapsed));
  if (lbl) lbl.textContent = collapsed ? "展开" : "收起";
  if (focusBtn) focusBtn.setAttribute("aria-expanded", String(collapsed));
  if (focusLbl) focusLbl.textContent = collapsed ? "恢复开局栏" : "专注日志";
  requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
}

function switchStrategyTab(tabKey, focusTab = false) {
  const next = strategyPages.some(([key]) => key === tabKey) ? tabKey : "bond";
  activeStrategyTab = next;
  selectPage(strategyPages, next, focusTab);
}

function openStrategyDrawer(tabKey, focusId) {
  const drawer = byId("strategyDrawer");
  if (!drawer) return;
  const desiredTab = tabKey || (typeof activePrefModel === "string" && activePrefModel ? "bond" : "engine");
  switchStrategyTab(desiredTab, false);
  if (!drawer.open) drawer.showModal();
  if (typeof hydrateBondDrawer === "function") hydrateBondDrawer();
  if (focusId) {
    const target = byId(focusId);
    if (target) {
      if (target.tagName === "DETAILS") target.open = true;
      target.scrollIntoView({ block: "nearest" });
    }
  }
}

function switchSettingsCategory(catId, focusTab = false) {
  const next = settingsCategories.some(([key]) => key === catId) ? catId : "secDevice";
  activeSettingsCat = next;
  selectPage(settingsCategories, next, focusTab);
  if (next === "secPercept") {
    if (typeof refreshVisionAiStatus === "function") refreshVisionAiStatus();
    if (typeof probePacketEnvironment === "function") probePacketEnvironment(false);
  }
  if (next === "secModelLibrary" && typeof refreshModelLibrary === "function") {
    refreshModelLibrary();
  }
  document.dispatchEvent(new CustomEvent("settings-category-change", { detail: { category: next } }));
}

function initTabKeys(pages, change) {
  for (const [index, [key, tid, pid]] of pages.entries()) {
    const panel = byId(pid);
    const tab = byId(tid);
    if (!panel || !tab) continue;
    panel.addEventListener("beforematch", () => change(key));
    tab.addEventListener("keydown", ev => {
      const n = pages.length;
      const target = new Map([
        ["ArrowRight", (index + 1) % n], ["ArrowLeft", (index + n - 1) % n],
        ["Home", 0], ["End", n - 1],
      ]).get(ev.key);
      if (target == null) return;
      ev.preventDefault();
      change(pages[target][0], true);
    });
  }
}

function bindBackdropDismiss(dialog) {
  if (!dialog || dialog._backdropBound) return;
  dialog._backdropBound = true;
  dialog.addEventListener("click", ev => {
    if (ev.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) {
      dialog.close();
    }
  });
}

function toggleLaunchSettings() {
  const btn = byId("toggleSetup");
  btn.setAttribute("aria-expanded", String(btn.getAttribute("aria-expanded") !== "true"));
  syncControls();
}

function initMainTabs() {
  initTabKeys(workspacePages, switchMainTab);
  initTabKeys(detailPages, switchDockTab);
  initTabKeys(strategyPages, switchStrategyTab);
  initTabKeys(settingsCategories, switchSettingsCategory);
  bindBackdropDismiss(byId("strategyDrawer"));
  bindBackdropDismiss(byId("settingsDialog"));
  selectPage(detailPages, activeDockTab || "logs", false);
  selectPage(strategyPages, activeStrategyTab || "bond", false);
  selectPage(settingsCategories, activeSettingsCat || "secDevice", false);
  const fromUrl = () => {
    const name = location.hash.slice(1);
    if (!name || workspacePages.some(([key]) => key === name)) switchMainTab(name, false, false);
  };
  window.addEventListener("hashchange", fromUrl);
  fromUrl();
}
