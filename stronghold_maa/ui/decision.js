// Workbench layout and the independent weight selectors.
let weightIndex = {bases: {}, economy: [], placement: []};
let weightModel = "";
let restoredWeights = null;
let weightDialogModel = "";
let activePrefModel = "";

function toggleLogs(open) {
  closeAllCustomSelects();
  const strip = byId("decisionSettings");
  const wantFocus = typeof open === "boolean"
    ? open
    : !(activeDockTab === "logs" && strip?.classList.contains("is-collapsed"));
  if (wantFocus) {
    switchDockTab("logs", false);
    toggleOpeningBar(true);
  } else {
    toggleOpeningBar(false);
  }
}
document.addEventListener("keydown", event => {
  if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) return;
  if (document.querySelector("dialog[open]") || !byId("panelMain").clientHeight) return;
  if (event.target?.matches("input, textarea, select") || event.target.isContentEditable) return;
  if (activeDockTab !== "logs") switchDockTab("logs", false);
}, true);

function bindWeightIndex(data) {
  weightIndex = data.weights || {bases: {}, economy: [], placement: []};
  if (data.launch_preferences && !launchLoaded) restoredWeights = data.launch_preferences;
}
function setWeightOptions(id, entries, value, fallback) {
  const el = byId(id);
  const key = JSON.stringify(entries);
  if (el.dataset.choices !== key) {
    el.dataset.choices = key;
    const models = entries.filter(([v]) => v !== "original" && v !== "auto")
      .map(([id, name]) => ({id, name}));
    const defaults = entries.filter(([v]) => v === "original" || v === "auto");
    el.replaceChildren(...defaults.map(([v, text]) => new Option(text, v)), ...modelOptionGroups(models));
  }
  el.value = entries.some(row => row[0] === value) ? value : fallback;
  syncCustomSelect(el);
}
function placementAvailable(entry, selected) {
  if (entry.id.startsWith("local_")) return entry.base === (weightIndex.bases[selected]?.weight_base || selected);
  const info = weightIndex.bases[selected];
  return info?.compatible ? info.compatible.includes(entry.base) : info?.format === "GenRS4";
}
function autoPlacement(selected) {
  return weightIndex.placement.find(row => !row.id.startsWith("local_")
    && placementAvailable(row, selected)
    && (weightIndex.bases[selected]?.format === "GenRS4" || row.format === "GenRS5"));
}
function syncWeights() {
  const selected = byId("selBrain").value === "onnx" ? byId("selModel").value : "";
  const info = weightIndex.bases[selected];
  const model = availableModels.find(row => row.id === selected);
  byId("fieldEconomy").hidden = !info;
  byId("fieldPlacement").hidden = !info;
  byId("btnWeights").hidden = !info && !model?.files;
  byId("btnWeights").textContent = (info && !info.fixed_weights) ? "查看与导入权重 ›" : "查看权重文件 ›";
  syncBondTrigger(model);
  syncThinkingModel(model);
  if (!info) return;
  const old = restoredWeights;
  const currentEcon = old?.economyWeight || (weightModel === selected ? byId("selEconomy").value : "");
  const currentPlace = old?.placementWeight || byId("selPlacement").value;
  restoredWeights = null;
  weightModel = selected;
  const econ = [["original", info.economy_label || "模型原配"]];
  const fixedR4gain = selected === "alphaark_r4gain";
  for (const entry of weightIndex.economy) {
    if (entry.base === (info.weight_base || selected) || (entry.base === "*" && !fixedR4gain)) econ.push([entry.id, entry.name]);
  }
  const preferred = autoPlacement(selected);
  const recommended = preferred?.format === "GenRS5" ? "AlphaArk 0.4.0" :
    preferred?.name?.replace(/（.*?）/g, "").split(" · ")[0];
  const siracusa = selected === SIRACUSA_V23_ID;
  const automaticLabel = siracusa
    ? (info?.leader_pair ? "自动 · 按回合切换摆位" : "自动 · gen3（缺首领权重）")
    : recommended ? "自动 · " + recommended : "自动 · 模型原配";
  const place = [["auto", automaticLabel]];
  if (!siracusa) place.push(["original", "跟随经济模型"]);
  for (const entry of fixedR4gain ? [] : weightIndex.placement) {
    if (placementAvailable(entry, selected) && (entry.id !== selected || currentPlace === selected)) {
      place.push([entry.id, entry.name.replace(/（单人\/联机通用）/g, "")]);
    }
  }
  setWeightOptions("selEconomy", econ, currentEcon, "original");
  setWeightOptions("selPlacement", place, currentPlace, "auto");
}
function weightChoiceChanged() {
  userExplicitModelSelection = true;
  saveLaunchChoices();
}
function selectedWeights(id) {
  if (!weightIndex.bases[id]) return {};
  return {
    economy_weight: byId("selEconomy").value || "original",
    placement_weight: byId("selPlacement").value || "auto"
  };
}
function updateWeightHelp() {
  const eco = byId("weightKind").value === "economy";
  byId("weightHelp").textContent = eco
    ? "请选择与基础模型架构、词表和张量顺序一致的 float32 经济权重。沿用原配参数表，不接受训练检查点。"
    : "选择与基础模型格式、张量和词表一致的 .genrs 摆位文件。会先试跑经济决策和摆位。";
  byId("weightFile").accept = eco ? "" : ".genrs";
  byId("weightFile").value = "";
  byId("weightUploadState").textContent = "";
}
function suggestWeightName() {
  const file = byId("weightFile").files[0];
  if (file) byId("weightName").value = file.name.replace(/\.(bin|genrs)$/i, "").slice(0, 64);
}
function openWeights() {
  weightDialogModel = byId("selModel").value;
  const entry = availableModels.find(x => x.id === weightDialogModel);
  const meta = weightIndex.bases[weightDialogModel];
  if (!entry) return;
  const dl = byId("weightPaths");
  dl.replaceChildren();
  byId("weightBaseName").textContent = entry.display_name;
  function row(name, path) {
    const label = document.createElement("dt"), value = document.createElement("dd");
    label.textContent = name;
    value.textContent = path;
    dl.append(label, value);
  }
  if (meta) {
    const choices = selectedWeights(entry.id);
    const econ = choices.economy_weight, place = choices.placement_weight;
    const sel = place === "auto" ? autoPlacement(entry.id)?.id : place;
    row("经济", econ.startsWith("local_") ? "weights/economy/" + econ + "/data.bin" : meta.economy);
    const reranker = weightIndex.economy.find(item => item.id === econ && item.base === "*");
    if (reranker?.path) {
      row("经济重排", reranker.path);
      row("重排引擎", "ONNX Runtime · CPU，仅对基础模型的合法经济候选评分");
    }
    if (entry.id === SIRACUSA_V23_ID && !place.startsWith("local_")) {
      row(meta.leader_pair ? "1～13 回合" : "全局摆位", meta.placement);
      if (meta.leader_pair) {
        row("14 回合及已知核心", "models/siracusa_v23/placement/told1.genrs");
        row("15 回合核心未知", "models/siracusa_v23/placement/lead2.genrs");
      } else {
        row("首领摆位", "当前仅有 gen3，请到「模型库 → 本机 → 叙拉古 V23」点击「补齐首领摆位」。");
      }
    } else {
      row("摆位", place.startsWith("local_") ? "weights/placement/" + place + "/data.bin" :
          weightIndex.bases[sel]?.placement || meta.placement);
    }
    row("引擎", weightIndex.engine);
    if (entry.id === "siracusa_v23") row("铃兰主动技", "包含在 siracusa-v23.bin 的 suzuran 参数中");
  } else if (entry.files) {
    entry.files.forEach((file, i) => row(i ? "摆位" : "经济", "models/" + entry.id + "/" + file));
  }
  byId("weightUpload").hidden = !meta || Boolean(meta.fixed_weights);
  byId("weightName").value = "";
  updateWeightHelp();
  byId("weightsDialog").showModal();
}
async function submitWeight() {
  const file = byId("weightFile").files[0], kind = byId("weightKind").value;
  const name = byId("weightName").value.trim();
  const status = byId("weightUploadState"), btn = byId("weightConfirm");
  if (!file || !name) { status.textContent = "请选择权重文件并填写名称。"; return; }
  if (file.size > 24 * 1024 * 1024) { status.textContent = "文件超过 24 MB。请选择单独导出的权重。"; return; }
  const base = weightDialogModel;
  btn.disabled = true;
  status.textContent = "正在校验并试跑经济与摆位…";
  try {
    const r = await fetch("/api/weights/import?" + new URLSearchParams({base, kind, name}), {
      method: "POST", body: file, headers: {"Content-Type":"application/octet-stream","X-Stronghold-Weight":"1"}
    });
    const result = await r.json();
    if (!r.ok || !result.ok) throw new Error(result.error || "导入失败");
    await loadMeta();
    const preset = result.preset;
    if (byId("selModel").value === base && (!preset || base === preset)) {
      const el = byId(kind === "economy" ? "selEconomy" : "selPlacement");
      el.value = preset ? "original" : result.weight.id;
      syncCustomSelect(el);
      weightChoiceChanged();
    }
    byId("weightsDialog").close();
    showToast(preset === RAIN_ID ? "幻雨之秋 0.4.0 已就绪，可在模型列表中选择" : "已导入并通过自检，下次启动生效");
  } catch (error) {
    status.textContent = error.message;
  } finally {
    btn.disabled = false;
  }
}
const bondTrigger = byId("btnBondPrefs");
const bondPicker = byId("strategyDrawer");
const bondForm = byId("bondForm");
let bondRead = null;
let bondSaving = false;
let liveUabqBossCatalog = [];
let liveUabqPrefsCache = {};

function formatGreedLevelLabel(raw) {
  const v = Number.isFinite(Number(raw)) ? Math.max(0, Math.min(1, Number(raw))) : 0;
  const tag = v <= 0.15 ? "竞技稳血" : (v < 0.75 ? "贪发育" : "极限叠层");
  return `${v.toFixed(2)} · ${tag}`;
}

function populateBossOverrideSelects(bosses, bossOverride, hiddenBossOverride) {
  if (Array.isArray(bosses) && bosses.length) {
    liveUabqBossCatalog = bosses;
  }
  const list = liveUabqBossCatalog;
  const normalBosses = list.filter(b => b && b.id && !b.is_hidden);
  const hiddenBosses = list.filter(b => b && b.id && b.is_hidden);
  const fillSelect = (sel, groups, desired) => {
    if (!sel) return;
    const prev = desired !== undefined ? String(desired || "").trim() : String(sel.value || "").trim();
    sel.innerHTML = '<option value="">自动识别</option>';
    groups.forEach(([label, items]) => {
      if (!items.length) return;
      const og = document.createElement("optgroup");
      og.label = label;
      items.forEach(b => {
        const opt = document.createElement("option");
        opt.value = b.id;
        opt.textContent = b.is_hidden ? `${b.name}（隐秘核心 · ${b.id}）` : `${b.name}（${b.id}）`;
        og.appendChild(opt);
      });
      sel.appendChild(og);
    });
    if (prev && ![...sel.options].some(o => o.value === prev)) {
      sel.appendChild(new Option(`手动指定 · ${prev}`, prev));
    }
    sel.value = prev;
    if (typeof syncCustomSelect === "function") syncCustomSelect(sel);
  };
  fillSelect(byId("selBossOverride"), [["常规首领", normalBosses], ["隐秘核心首领", hiddenBosses]], bossOverride);
  fillSelect(byId("selHiddenBossOverride"), [["隐秘核心首领", hiddenBosses], ["常规首领", normalBosses]], hiddenBossOverride);
}

function populateBondSubmodelSelect(sel, items, selectedVal) {
  if (!sel) return;
  const list = Array.isArray(items) && items.length ? items : [{ id: "", label: "默认出厂权重" }];
  const desired = String(selectedVal || "").trim();
  sel.innerHTML = "";
  const seen = new Set();
  list.forEach(item => {
    if (!item || typeof item !== "object") return;
    const id = String(item.id || "");
    if (seen.has(id)) return;
    seen.add(id);
    sel.appendChild(new Option(String(item.label || id || "默认出厂权重"), id));
  });
  if (!seen.has("")) sel.prepend(new Option("默认出厂权重", ""));
  if (desired && !seen.has(desired)) sel.appendChild(new Option(`当前配置 · ${desired}`, desired));
  sel.value = desired;
}

function syncExternalUabqControls(prefs, bosses) {
  if (prefs && typeof prefs === "object") {
    liveUabqPrefsCache = { ...liveUabqPrefsCache, ...prefs };
  }
  const p = liveUabqPrefsCache;
  const simSel = byId("selSimRerankBackend");
  if (simSel && p.sim_rerank_backend) {
    simSel.value = p.sim_rerank_backend;
    if (typeof syncCustomSelect === "function") syncCustomSelect(simSel);
  }
  const bossDeepChk = byId("chkBossDeepSearch");
  if (bossDeepChk && typeof p.boss_deep_search === "boolean") {
    bossDeepChk.checked = p.boss_deep_search;
  }
  populateBossOverrideSelects(bosses || liveUabqBossCatalog, p.boss_override, p.hidden_boss_override);
}

function updateBondSliderReadouts() {
  const greedEl = byId("prefGreedLevel");
  const greedVal = byId("prefGreedVal");
  if (greedEl && greedVal) greedVal.textContent = formatGreedLevelLabel(greedEl.value);
  const tempEl = byId("prefPlaceTemp");
  const tempVal = byId("prefPlaceTempVal");
  if (tempEl && tempVal) {
    const tv = Number.isFinite(Number(tempEl.value)) ? Number(tempEl.value) : 1.0;
    tempVal.textContent = tv.toFixed(2);
  }
}

async function bondPreferences(model, patch) {
  const res = await fetch("/api/weights/preferences", {
    method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify({model, patch})
  });
  const data = await res.json();
  if (!res.ok || !data.ok) throw new Error(data.error || "偏好读取失败");
  return data;
}

async function loadLiveUabqGlobalPrefs(bossesFromMeta) {
  if (Array.isArray(bossesFromMeta) && bossesFromMeta.length) {
    populateBossOverrideSelects(bossesFromMeta);
  }
  try {
    const targetModel = activePrefModel || "uabq_gf_split";
    const res = await fetch(`/api/uabq_gf/prefs?model=${encodeURIComponent(targetModel)}`);
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.ok) {
      syncExternalUabqControls(data.prefs, data.bosses);
    }
  } catch (_) {}
}

async function saveGlobalUabqPrefsPatch(patch) {
  const targets = [];
  if (activePrefModel && activePrefModel !== "uabq_gf_split") targets.push(activePrefModel);
  targets.push("uabq_gf_split");
  let lastData = null;
  for (const modelKey of targets) {
    try {
      const res = await fetch("/api/uabq_gf/prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: modelKey, patch }),
      });
      if (!res.ok) continue;
      const data = await res.json();
      if (data && data.ok) {
        if (!lastData || modelKey === activePrefModel) lastData = data;
      }
    } catch (_) {}
  }
  if (lastData && lastData.prefs) {
    syncExternalUabqControls(lastData.prefs, lastData.bosses);
  }
  return lastData;
}

async function onBossOverrideChange() {
  const bossId = String(byId("selBossOverride")?.value || "").trim();
  const hiddenId = String(byId("selHiddenBossOverride")?.value || "").trim();
  const data = await saveGlobalUabqPrefsPatch({ boss_override: bossId, hidden_boss_override: hiddenId });
  if (typeof showToast === "function") {
    if (!data) {
      showToast("保存首领覆盖失败，请稍后重试");
      return;
    }
    const bName = liveUabqBossCatalog.find(b => b.id === bossId)?.name || bossId;
    const hName = liveUabqBossCatalog.find(b => b.id === hiddenId)?.name || hiddenId;
    if (bossId || hiddenId) {
      const parts = [bossId ? `R14: ${bName}` : "", hiddenId ? `R15: ${hName}` : ""].filter(Boolean);
      showToast(`已指定首领覆盖（${parts.join(" / ")}）`);
    } else {
      showToast("已恢复首领自动识别");
    }
  }
}

async function onSimRerankPrefChange() {
  const backend = String(byId("selSimRerankBackend")?.value || "rust").trim();
  const bossDeep = Boolean(byId("chkBossDeepSearch")?.checked);
  const data = await saveGlobalUabqPrefsPatch({ sim_rerank_backend: backend, boss_deep_search: bossDeep });
  if (typeof showToast === "function") {
    if (!data) {
      showToast("保存推演配置失败，请稍后重试");
      return;
    }
    showToast(`推演配置已热生效（${backend === "python" ? "Python 快速推演" : "Rust 满校准真战"}${bossDeep ? " · Boss 深入" : ""}）`);
  }
}

function bondSummary(data) {
  const prefs = data?.prefs || {};
  const bonds = Array.isArray(data?.bonds) ? data.bonds : [];
  const chosen = bonds.filter(b => (prefs.pref_bonds || []).includes(b.id)).map(b => b.name);
  const greed = Number(prefs.greed_stack_level ?? 0);
  const baseTxt = chosen.length > 1 ? "已选 " + chosen.length + " 个" : chosen[0] || "模型决定";
  byId("bondSummary").textContent = greed > 0 ? `${baseTxt} · 贪${greed.toFixed(1)}` : baseTxt;
  bondTrigger.title = chosen.join("、") || "未指定盟约，由模型决定";
  syncExternalUabqControls(prefs, data?.bosses);
  if (data?.model_meta && activePrefModel) {
    const entry = availableModels.find(m => m.id === activePrefModel);
    if (entry && entry.alphaark) {
      entry.alphaark.model_meta = data.model_meta;
      if (data.model_meta.econ?.label) entry.alphaark.economy_version = data.model_meta.econ.label;
      if (data.model_meta.place?.label) entry.alphaark.placement_version = data.model_meta.place.label;
      if (typeof renderAlphaArkInlineCard === "function") renderAlphaArkInlineCard();
    }
  }
}

function syncBondTrigger(model) {
  const next = model?.preference_kind === "bonds" ? model.id : "";
  if (bondTrigger) bondTrigger.hidden = false;
  const unavail = byId("bondModelUnavailableNote");
  if (unavail) unavail.hidden = Boolean(next);
  if (bondForm) bondForm.hidden = !next;
  if (activePrefModel === next) return;
  activePrefModel = next;
  bondRead = null;
  if (!next) {
    if (byId("bondSummary")) byId("bondSummary").textContent = "全局调参";
    if (bondTrigger) bondTrigger.title = "打开「策略与偏好」抽屉（推演引擎、规则与 12 项托管开关）";
    if (byId("bondSelectionCount")) byId("bondSelectionCount").textContent = "全局偏好";
    return;
  }
  byId("bondSummary").textContent = "读取中";
  if (bondTrigger) bondTrigger.title = "";
  const request = bondPreferences(next);
  bondRead = request;
  request.then(data => {
    if (request === bondRead) bondSummary(data);
  }).catch(() => {
    if (request === bondRead) byId("bondSummary").textContent = "点击重试";
  }).finally(() => {
    if (request === bondRead) bondRead = null;
  });
}

const CORE_BOND_ID_SET = new Set([
  "yanShip", "sargonShip", "victoriaShip", "kjeragShip", "egirShip",
  "siracusaShip", "kazimierzShip", "ursusShip", "iberiaShip", "lethaniaShip",
]);
const CORE_BOND_NAME_SET = new Set([
  "炎", "萨尔贡", "维多利亚", "谢拉格", "阿戈尔",
  "叙拉古", "卡西米尔", "乌萨斯", "伊比利亚", "莱塔尼亚",
]);
let activeBondCategoryFilter = "all";

function isCoreBondItem(bond) {
  if (!bond) return false;
  if (CORE_BOND_ID_SET.has(bond.id) || CORE_BOND_NAME_SET.has(bond.name)) return true;
  if (Array.isArray(coreBondCatalog) && coreBondCatalog.some(c => c.id === bond.id || c.name === bond.name)) return true;
  if (Array.isArray(coreCovenants) && coreCovenants.includes(bond.name)) return true;
  return false;
}

function renderGroupedBondChoices(bonds, selectedIds) {
  const container = byId("prefBonds");
  if (!container) return;
  const chosen = new Set(Array.isArray(selectedIds) ? selectedIds : []);
  const coreList = [];
  const subList = [];
  for (const bond of bonds || []) {
    if (isCoreBondItem(bond)) coreList.push(bond);
    else subList.push(bond);
  }
  const buildGroup = (kind, title, badgeClass, items) => {
    const sec = document.createElement("div");
    sec.className = "wb-bond-group is-" + kind;
    sec.dataset.bondGroup = kind;
    const head = document.createElement("div");
    head.className = "wb-bond-group-head";
    head.innerHTML = `<span class="wb-bond-group-label"><i class="wb-bond-dot ${badgeClass}"></i>${title}</span><span class="wb-bond-group-count tnum" data-group-count="${kind}"></span>`;
    const grid = document.createElement("div");
    grid.className = "wb-bond-chip-grid";
    for (const bond of items) {
      const label = document.createElement("label");
      const isChecked = chosen.has(bond.id);
      label.className = "wb-bond-chip is-" + kind + (isChecked ? " is-checked" : "");
      label.dataset.bondCat = kind;
      const item = document.createElement("input");
      item.type = "checkbox";
      item.value = bond.id;
      item.checked = isChecked;
      const nameSpan = document.createElement("span");
      nameSpan.textContent = bond.name;
      label.append(item, nameSpan);
      grid.appendChild(label);
    }
    sec.append(head, grid);
    return sec;
  };
  const nodes = [];
  if (coreList.length) nodes.push(buildGroup("core", "主盟约 · 阵营", "is-core", coreList));
  if (subList.length) nodes.push(buildGroup("sub", "副盟约 · 特质", "is-sub", subList));
  container.replaceChildren(...nodes);
}

function refreshBondChoices() {
  const query = (byId("bondQuery")?.value || "").trim().toLowerCase();
  const cat = activeBondCategoryFilter || "all";
  const container = byId("prefBonds");
  if (!container) return;
  let totalChecked = 0;
  let coreChecked = 0;
  let subChecked = 0;
  let totalVisible = 0;
  let coreTotal = 0;
  let subTotal = 0;

  for (const groupEl of container.querySelectorAll(".wb-bond-group")) {
    const gKind = groupEl.dataset.bondGroup;
    let gVisible = 0;
    let gChecked = 0;
    let gTotal = 0;
    for (const row of groupEl.querySelectorAll(".wb-bond-chip")) {
      gTotal++;
      const checked = Boolean(row.querySelector("input")?.checked);
      row.classList.toggle("is-checked", checked);
      if (checked) {
        gChecked++;
        totalChecked++;
        if (gKind === "core") coreChecked++;
        else subChecked++;
      }
      const matchQuery = !query || row.textContent.toLowerCase().includes(query);
      const matchCat = cat === "all"
        || (cat === "core" && gKind === "core")
        || (cat === "sub" && gKind === "sub")
        || (cat === "selected" && checked);
      row.hidden = !(matchQuery && matchCat);
      if (!row.hidden) {
        gVisible++;
        totalVisible++;
      }
    }
    if (gKind === "core") coreTotal = gTotal;
    else subTotal = gTotal;
    groupEl.hidden = gVisible === 0;
    const cnt = groupEl.querySelector(`[data-group-count="${gKind}"]`);
    if (cnt) cnt.textContent = gChecked ? `已选 ${gChecked} / ${gTotal}` : `${gTotal} 项`;
  }

  for (const btn of document.querySelectorAll("#bondFilterTabs [data-bond-cat]")) {
    const k = btn.dataset.bondCat;
    const active = k === cat;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
    if (k === "all") btn.textContent = `全部 ${coreTotal + subTotal}`;
    else if (k === "core") btn.textContent = `主盟约 ${coreTotal}`;
    else if (k === "sub") btn.textContent = `副盟约 ${subTotal}`;
    else if (k === "selected") btn.textContent = `已选 ${totalChecked}`;
  }

  if (byId("noMatchingBonds")) byId("noMatchingBonds").hidden = totalVisible !== 0;
  if (byId("bondSelectionCount")) {
    byId("bondSelectionCount").textContent = totalChecked
      ? `主 ${coreChecked} · 副 ${subChecked}`
      : "由模型决定";
  }
  if (byId("clearBondPrefs")) byId("clearBondPrefs").disabled = !totalChecked;
}

async function hydrateBondDrawer() {
  const model = activePrefModel;
  const unavail = byId("bondModelUnavailableNote");
  if (unavail) unavail.hidden = Boolean(model);
  if (bondForm) bondForm.hidden = !model;
  if (!model || bondSaving) return;
  try {
    const data = await (bondRead || bondPreferences(model));
    if (model !== activePrefModel || model !== byId("selModel")?.value) return;
    const {prefs, bonds, submodels, model_meta} = data;
    bondSummary(data);
    const metaBar = byId("bondModelMetaSummary");
    if (metaBar) {
      if (model_meta?.summary) {
        metaBar.textContent = "当前权重：" + model_meta.summary;
        metaBar.hidden = false;
      } else {
        metaBar.hidden = true;
      }
    }
    renderGroupedBondChoices(bonds, prefs.pref_bonds || []);
    byId("prefSafety").value = prefs.safety_profile || "balanced";
    byId("prefFloor").value = prefs.emergency_lp_floor ?? 8;
    byId("prefCandidates").value = prefs.place_candidates ?? 8;
    const greedEl = byId("prefGreedLevel");
    if (greedEl) greedEl.value = String(prefs.greed_stack_level ?? 0.0);
    const econOptEl = byId("prefEconOptWeight");
    if (econOptEl) econOptEl.value = String(prefs.econ_option_weight ?? 1.0);
    const steerEl = byId("prefSteeringMode");
    if (steerEl) steerEl.value = prefs.pref_steering_mode || "auto";
    const m3El = byId("prefM3Align");
    if (m3El) m3El.value = String(prefs.m3_align_tot_p ?? 3.8);
    const tempEl = byId("prefPlaceTemp");
    if (tempEl) tempEl.value = String(prefs.place_temperature ?? 1.0);
    const repoEl = byId("prefRepositionMode");
    if (repoEl) repoEl.value = prefs.layout_reposition_mode || "stable";
    const diyEl = byId("prefStrongDiyBias");
    if (diyEl) diyEl.checked = prefs.enable_strong_diy_bias !== false;
    populateBondSubmodelSelect(byId("prefEconSubmodel"), submodels?.econ, prefs.econ_submodel || "");
    populateBondSubmodelSelect(byId("prefPlaceSubmodel"), submodels?.place, prefs.place_submodel || "");
    updateBondSliderReadouts();
    if (byId("bondQuery")) byId("bondQuery").value = "";
    if (byId("bondError")) byId("bondError").hidden = true;
    refreshBondChoices();
  } catch (error) { showToast(error.message); }
}

async function openBondPreferences() {
  openStrategyDrawer(activePrefModel ? "bond" : "engine");
}

bondTrigger?.addEventListener("click", openBondPreferences);
byId("bondQuery")?.addEventListener("input", refreshBondChoices);
byId("bondQuery")?.addEventListener("keydown", event => {
  if (event.key === "Enter") event.preventDefault();
});
byId("prefBonds")?.addEventListener("change", refreshBondChoices);
byId("prefGreedLevel")?.addEventListener("input", updateBondSliderReadouts);
byId("prefPlaceTemp")?.addEventListener("input", updateBondSliderReadouts);
document.querySelectorAll("#strategyDrawer [data-greed-preset]").forEach(btn => {
  btn.addEventListener("click", () => {
    const el = byId("prefGreedLevel");
    if (el) el.value = btn.dataset.greedPreset || "0";
    updateBondSliderReadouts();
  });
});
byId("clearBondPrefs")?.addEventListener("click", () => {
  for (const input of byId("prefBonds").querySelectorAll("input")) input.checked = false;
  if (byId("bondQuery")) byId("bondQuery").value = "";
  activeBondCategoryFilter = "all";
  refreshBondChoices();
});
document.querySelectorAll("#bondFilterTabs [data-bond-cat]").forEach(btn => {
  btn.addEventListener("click", () => {
    activeBondCategoryFilter = btn.dataset.bondCat || "all";
    refreshBondChoices();
  });
});
bondPicker?.addEventListener("cancel", event => { if (bondSaving) event.preventDefault(); });
bondPicker?.addEventListener("close", () => {
  bondTrigger?.setAttribute("aria-expanded", "false");
});

bondForm?.addEventListener("submit", async event => {
  event.preventDefault();
  const model = activePrefModel;
  if (!model || bondSaving || model !== byId("selModel").value || !bondForm.reportValidity()) return;
  const patch = {
    pref_bonds: [...byId("prefBonds").querySelectorAll(":checked")].map(x => x.value),
    safety_profile: byId("prefSafety").value,
    emergency_lp_floor: Number(byId("prefFloor").value),
    place_candidates: Number(byId("prefCandidates").value),
    greed_stack_level: Number(byId("prefGreedLevel")?.value ?? 0.0),
    econ_option_weight: Number(byId("prefEconOptWeight")?.value ?? 1.0),
    pref_steering_mode: byId("prefSteeringMode")?.value || "auto",
    m3_align_tot_p: Number(byId("prefM3Align")?.value ?? 3.8),
    sim_rerank_backend: byId("selSimRerankBackend")?.value || "rust",
    boss_deep_search: byId("chkBossDeepSearch") ? Boolean(byId("chkBossDeepSearch").checked) : true,
    boss_override: String(byId("selBossOverride")?.value || "").trim(),
    hidden_boss_override: String(byId("selHiddenBossOverride")?.value || "").trim(),
    place_temperature: Number(byId("prefPlaceTemp")?.value ?? 1.0),
    layout_reposition_mode: byId("prefRepositionMode")?.value || "stable",
    enable_strong_diy_bias: byId("prefStrongDiyBias") ? Boolean(byId("prefStrongDiyBias").checked) : true,
    econ_submodel: String(byId("prefEconSubmodel")?.value || "").trim(),
    place_submodel: String(byId("prefPlaceSubmodel")?.value || "").trim(),
  };
  bondSaving = true;
  byId("bondError").hidden = true;
  byId("cancelBondPrefs").disabled = true;
  bondForm.inert = true;
  try {
    const data = await bondPreferences(model, patch);
    if (model !== activePrefModel) return;
    bondSummary(data);
    bondPicker.close();
    showToast("盟约、贪欲、推演与权重偏好已热生效");
  } catch (error) {
    byId("bondError").textContent = error.message || "保存失败，请重试";
    byId("bondError").hidden = false;
  } finally {
    bondForm.inert = false;
    byId("cancelBondPrefs").disabled = false;
    bondSaving = false;
  }
});

// Save once on release. Status polling must not move the thumb during a drag.
const thinkingSlider = byId("battleSimLevel");
const thinkingMarks = [...document.querySelectorAll(".thinking-level [data-level]")];
const thinkingToggle = byId("chkBattleSimRerank");
let nativeThinking = false;
let editingThinking = false;
const nativeHints = [
  "0.4.0 · 仅试打，日常推荐",
  "0.4.0 · 仅试打，约 0.03 到 0.5 秒",
  "0.4.0 · 试打后搜索，最多 4 秒",
  "0.4.0 · 试打后搜索，普通 10 秒，联防 15 秒，联机首领 30 秒"
];
const simulationHints = [
  "战斗推演 · 单人深入，联机快速",
  "战斗推演 · 最多 40 次或 1 秒",
  "战斗推演 · 最多 160 次或 4 秒",
  "战斗推演 · 最多 400 次或 10 秒"
];

function paintThinking() {
  const index = Number(thinkingSlider.value);
  thinkingSlider.disabled = !thinkingToggle.checked;
  thinkingSlider.setAttribute("aria-valuetext", thinkingMarks[index].textContent);
  thinkingMarks.forEach((button, i) => {
    button.disabled = thinkingSlider.disabled;
    button.classList.toggle("chosen", i === index);
    button.setAttribute("aria-pressed", String(i === index));
  });
  let hint = nativeThinking ? nativeHints[index] : simulationHints[index];
  if (nativeThinking && index >= 2) hint += "。联机至少预留 12 秒，余时不足跳过搜索";
  byId("thinkingNote").textContent = thinkingSlider.disabled ? "深度思考已关闭，保留所选档位" : hint;
}

function syncThinkingModel(model) {
  nativeThinking = model?.native_prepfin === true || model?.id === "alphaark_v040" || model?.id === "rain040" || model?.id === "alphaark_r4gain";
  // The native engine has no combat versus stacking preference.
  byId("placementPreference").hidden = nativeThinking;
  paintThinking();
}

function syncThinkingLevel(level, enabled) {
  if (!editingThinking || !enabled) {
    const index = thinkingMarks.findIndex(b => b.dataset.level === level);
    thinkingSlider.value = String(Math.max(0, index));
  }
  paintThinking();
}

function commitThinking() {
  editingThinking = false;
  paintThinking();
  if (!thinkingSlider.disabled) {
    updateManualSetting({battle_sim_level: thinkingMarks[Number(thinkingSlider.value)].dataset.level});
  }
}
thinkingToggle.addEventListener("change", paintThinking);
thinkingSlider.addEventListener("input", () => { editingThinking = true; paintThinking(); });
thinkingSlider.addEventListener("change", commitThinking);
for (const event of ["blur", "pointercancel", "pointerup"]) {
  thinkingSlider.addEventListener(event, () => { editingThinking = false; });
}
thinkingMarks.forEach((button, i) => button.addEventListener("click", () => {
  thinkingSlider.value = String(i);
  commitThinking();
}));

// One saved value, shared by the OCR and packet control paths.
const placementSlider = byId("selBattleSimPreference");
const placementMarks = [...document.querySelectorAll("#placementPreference [data-pref]")];
const placementHints = ["优先减少漏怪和掉血", "先保战果，再争取更多叠层", "优先叠层，可能损失生命"];
let editingPlacement = false;
let pendingPlacement = null;
let writingPlacement = false;

function paintPlacement() {
  const index = Number(placementSlider.value);
  placementSlider.setAttribute("aria-valuetext", placementMarks[index].textContent);
  placementMarks.forEach((button, i) => {
    button.disabled = placementSlider.disabled;
    button.classList.toggle("chosen", i === index);
    button.setAttribute("aria-pressed", String(i === index));
  });
  byId("simPreferenceNote").textContent = placementSlider.disabled
    ? "开启深度思考后生效" : placementHints[index];
}

function syncPlacementPreference(pref, enabled) {
  if (editingPlacement || writingPlacement) return;
  const index = placementMarks.findIndex(b => b.dataset.pref === pref);
  placementSlider.value = String(index < 0 ? 1 : index);
  placementSlider.disabled = !enabled;
  paintPlacement();
}

async function commitPlacement() {
  editingPlacement = false;
  paintPlacement();
  pendingPlacement = placementMarks[Number(placementSlider.value)].dataset.pref;
  if (writingPlacement) return;
  writingPlacement = true;
  try {
    while (pendingPlacement) {
      const pref = pendingPlacement;
      pendingPlacement = null;
      await updateManualSetting({battle_sim_preference: pref});
    }
  } finally {
    writingPlacement = false;
    pollStatus();
  }
}
placementSlider.addEventListener("input", () => { editingPlacement = true; paintPlacement(); });
placementSlider.addEventListener("change", commitPlacement);
for (const event of ["blur", "pointercancel", "pointerup"]) {
  placementSlider.addEventListener(event, () => { editingPlacement = false; });
}
placementMarks.forEach((button, i) => button.addEventListener("click", () => {
  placementSlider.value = String(i);
  commitPlacement();
}));

let modelPriority = [];
function fillPriority(list) {
  const native = availableModels.filter(m => weightIndex.bases[m.id]);
  const own = byId("selModel").value;
  document.querySelectorAll("#priorityRows select").forEach((sel, i) => {
    const choices = modelOptionGroups(native, m => m.display_name + (m.id === own ? "（当前主选，跳过）" : ""));
    sel.replaceChildren(new Option("不指定", ""), ...choices);
    if (list[i] && !native.some(m => m.id === list[i])) sel.add(new Option("未安装 · " + list[i], list[i]));
    sel.value = list[i] || "";
  });
  byId("priorityHint").textContent = "全部留空时自动匹配。锁定策略或刷角标时不自动换模型。";
}
function openPriority() {
  fillPriority(modelPriority);
  byId("priorityDialog").showModal();
}
function savePriority() {
  const list = Array.from(document.querySelectorAll("#priorityRows select"), s => s.value);
  const selected = list.filter(Boolean);
  if (new Set(selected).size !== selected.length) {
    byId("priorityHint").textContent = "备选中有相同模型，请去掉重复项。";
    return;
  }
  modelPriority = list;
  byId("priorityDialog").close();
  saveCoopUiPrefs();
  saveLaunchChoices();
  showToast(selected.length ? "已应用备选模型顺位" : "已恢复自动匹配");
}

function updateBuildInfo(data) {
  const build = data.build || {};
  const version = build.version ? "V" + build.version : "本地版";
  const changed = build.state === "changed";
  for (const tag of document.querySelectorAll("#btnBuildInfo, #settingsBuildInfo")) {
    tag.textContent = version + (changed ? " · 文件已变动 ›" : " · 本版改动 ›");
    tag.classList.toggle("build-warning", changed);
  }
  byId("buildInfoTitle").textContent = version + " · 本版改动";
  byId("buildDetails").textContent = [
    build.folder && "目录 " + build.folder,
    build.revision && "源码 " + build.revision,
    build.code_id && "构建 " + build.code_id,
  ].filter(Boolean).join("  /  ") || "本地开发工作区";
  const models = Array.isArray(data.models) ? data.models : [];
  const summary = byId("buildHealth");
  summary.classList.toggle("build-warning", changed);
  summary.textContent = changed
    ? "启动时检测到程序文件与打包清单不符，部分功能可能来自其他版本。"
    : [build.state === "matched" ? "程序文件与构建清单一致" : "开发目录",
       "可选 " + models.length + " 项", ...models.filter(item => item.bundled).map(item => item.display_name || item.name),
       ...(data.weights?.economy || []).filter(w => w.base === "*").map(w => w.name.split(" · ")[0])
      ].join(" · ");
}

function openBuildInfo() {
  byId("buildInfoDialog").showModal();
}
