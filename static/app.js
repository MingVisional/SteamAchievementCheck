(function () {
  "use strict";

  const SOURCE_LABELS = {
    owned: "已拥有",
    recent: "最近游玩",
    local_installed: "本机安装",
    family_local: "家庭库",
    local_played: "本机游玩记录",
  };

  const collator = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });

  const state = {
    config: null,
    games: [],
    byId: new Map(),
    runId: 0,
    listLoading: false,
    listError: null,
    loadingDetails: false,
    sortKey: "overall_completed",
    sortDir: "desc",
    search: "",
    hideNoAch: false,
    expanded: new Set(),
    warnings: [],
    renderTimer: null,
    updatedAt: 0,
    pendingSave: false,
    fromSnapshot: false,
    saveError: "",
  };

  const els = {};

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  async function api(path, options) {
    let response;
    try {
      response = await fetch(path, options || {});
    } catch (err) {
      throw new Error("无法连接本地服务，请确认程序仍在运行");
    }
    let data = null;
    const text = await response.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (err) {
        data = null;
      }
    }
    if (!response.ok) {
      const message = data && data.error ? data.error : "请求失败（HTTP " + response.status + "）";
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    if (data === null) {
      throw new Error("服务器返回了无法解析的数据");
    }
    return data;
  }

  function formatPlaytime(minutes) {
    const value = Number(minutes) || 0;
    if (value <= 0) {
      return "";
    }
    if (value < 60) {
      return value + " 分钟";
    }
    const hours = value / 60;
    const text = hours >= 100 ? hours.toFixed(0) : String(Number(hours.toFixed(1)));
    return text + " 小时";
  }

  function formatPercent(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) {
      return "—";
    }
    const number = Number(value);
    return (Number.isInteger(number) ? number : number.toFixed(1)) + "%";
  }

  function clampPercent(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) {
      return 0;
    }
    return Math.max(0, Math.min(100, number));
  }

  function progressClass(value) {
    const number = Number(value) || 0;
    if (number >= 100) {
      return "full";
    }
    if (number >= 60) {
      return "high";
    }
    return "";
  }

  function setConfigMessage(text, kind) {
    els.configMsg.textContent = text || "";
    els.configMsg.className = "config-msg" + (kind ? " " + kind : "");
  }

  function formatTimestamp(seconds) {
    const value = Number(seconds) || 0;
    if (value <= 0) {
      return "";
    }
    const date = new Date(value * 1000);
    if (Number.isNaN(date.getTime())) {
      return "";
    }
    const pad = function (part) {
      return String(part).padStart(2, "0");
    };
    return (
      date.getFullYear() +
      "-" +
      pad(date.getMonth() + 1) +
      "-" +
      pad(date.getDate()) +
      " " +
      pad(date.getHours()) +
      ":" +
      pad(date.getMinutes()) +
      ":" +
      pad(date.getSeconds())
    );
  }

  function formatFullTime(seconds) {
    const value = Number(seconds) || 0;
    if (value <= 0) {
      return "时间未知";
    }
    const date = new Date(value * 1000);
    if (Number.isNaN(date.getTime())) {
      return "时间未知";
    }
    const pad = function (part) {
      return String(part).padStart(2, "0");
    };
    return (
      date.getFullYear() +
      "-" +
      pad(date.getMonth() + 1) +
      "-" +
      pad(date.getDate()) +
      " " +
      pad(date.getHours()) +
      ":" +
      pad(date.getMinutes())
    );
  }

  function updateLastUpdated() {
    const text = formatTimestamp(state.updatedAt);
    els.lastUpdated.textContent = "上次更新：" + (text || "暂无");
  }

  function applyConfigUI(config) {
    state.config = config;
    state.updatedAt = Number(config.updated_at) || 0;
    updateLastUpdated();
    if (config.has_api_key) {
      els.apiKeyInput.placeholder = "已保存（" + config.api_key_hint + "），留空表示不修改";
    } else {
      els.apiKeyInput.placeholder = "输入 Steam Web API Key";
    }
    if (config.steamid) {
      els.steamidInput.value = config.steamid;
    } else if (!els.steamidInput.value && config.detected_steamid) {
      els.steamidInput.value = config.detected_steamid;
    }

    if (config.detected_steamid) {
      const persona = config.detected_persona ? config.detected_persona + " · " : "";
      els.detectedHint.textContent = "本机 Steam 账号：" + persona + config.detected_steamid;
      els.fillDetectedBtn.hidden = false;
    } else {
      els.detectedHint.textContent = "未检测到本机 Steam 登录账号，可手动输入";
      els.fillDetectedBtn.hidden = true;
    }

    if (config.steam_root_found) {
      els.localSteamNote.textContent =
        "本机 Steam：已发现（已安装 " +
        config.installed_count +
        " 项，本机游玩记录 " +
        config.local_app_count +
        " 条，可用于补充家庭库游戏）";
    } else {
      els.localSteamNote.textContent = "本机 Steam：未发现（仅使用 Steam Web API 数据）";
    }

    const configured = config.has_api_key && config.steamid;
    els.configChip.textContent = configured
      ? "已配置 · " + config.steamid
      : "尚未配置";
    els.configChip.classList.toggle("ok", configured);
    els.refreshBtn.disabled = false;
  }

  function updateWarnings() {
    const warnings = state.warnings || [];
    if (!warnings.length) {
      els.warningBox.hidden = true;
      els.warningBox.innerHTML = "";
      return;
    }
    els.warningBox.hidden = false;
    els.warningBox.innerHTML = warnings
      .map(function (item) {
        return "<div>提示：" + escapeHtml(item) + "</div>";
      })
      .join("");
  }

  function metricFor(row, key) {
    if (key === "name") {
      return row.name || (row.detail && row.detail.name) || "";
    }
    if (key === "playtime") {
      return Number(row.playtime_forever) || 0;
    }
    const detail = row.detail;
    if (!detail || detail.is_game === false) {
      return null;
    }
    if (key === "overall_completed") {
      return detail.has_achievements ? detail.overall.completed : null;
    }
    if (key === "overall_percent") {
      return detail.has_achievements ? detail.overall.percent : null;
    }
    if (key === "base_progress") {
      if (!detail.has_achievements || !detail.base || !(Number(detail.base.total) > 0)) {
        return null;
      }
      return Number(detail.base.percent) || 0;
    }
    if (key === "full_time") {
      if (!detail.has_achievements) {
        return null;
      }
      const overall = detail.overall || {};
      const base = detail.base || {};
      const overallTotal = Number(overall.total) || 0;
      const overallCompleted = Number(overall.completed) || 0;
      const baseTotal = Number(base.total) || 0;
      const baseCompleted = Number(base.completed) || 0;
      const overallFull = overallTotal > 0 && overallCompleted >= overallTotal;
      const baseFull = baseTotal > 0 && baseCompleted >= baseTotal;
      let time = 0;
      if (overallFull) {
        time = Number(overall.full_time) || Number(base.full_time) || 0;
      } else if (baseFull) {
        time = Number(base.full_time) || 0;
      }
      return time > 0 ? time : null;
    }
    return null;
  }

  function displayName(row) {
    return row.name || (row.detail && row.detail.name) || "App " + row.appid;
  }

  function compareRows(a, b) {
    const key = state.sortKey;
    let aValue = metricFor(a, key);
    let bValue = metricFor(b, key);

    if (key === "name") {
      const cmp = collator.compare(aValue || "App " + a.appid, bValue || "App " + b.appid);
      if (cmp !== 0) {
        return state.sortDir === "asc" ? cmp : -cmp;
      }
      return a.appid - b.appid;
    }

    const aNull = aValue === null || aValue === undefined;
    const bNull = bValue === null || bValue === undefined;
    if (aNull && bNull) {
      return collator.compare(displayName(a), displayName(b)) || a.appid - b.appid;
    }
    if (aNull) {
      return 1;
    }
    if (bNull) {
      return -1;
    }
    if (aValue !== bValue) {
      return state.sortDir === "desc" ? bValue - aValue : aValue - bValue;
    }
    if (key === "base_progress") {
      const aCompleted = Number(a.detail.base.completed) || 0;
      const bCompleted = Number(b.detail.base.completed) || 0;
      if (aCompleted !== bCompleted) {
        return state.sortDir === "desc" ? bCompleted - aCompleted : aCompleted - bCompleted;
      }
    }
    return collator.compare(displayName(a), displayName(b)) || a.appid - b.appid;
  }

  function getVisibleGames() {
    const query = state.search.trim().toLowerCase();
    return state.games
      .filter(function (row) {
        if (row.hidden) {
          return false;
        }
        if (
          state.hideNoAch &&
          row.detail &&
          row.detail.is_game !== false &&
          row.detail.has_achievements === false
        ) {
          return false;
        }
        if (!query) {
          return true;
        }
        const name = displayName(row).toLowerCase();
        return name.indexOf(query) !== -1 || String(row.appid).indexOf(query) !== -1;
      })
      .sort(compareRows);
  }

  function getNonHiddenGames() {
    return state.games.filter(function (row) {
      return !row.hidden;
    });
  }

  function renderLoadingCell() {
    return (
      '<div class="skeleton short"></div>' +
      '<div class="skeleton"></div>' +
      '<div class="skeleton bar"></div>'
    );
  }

  function renderOverallCompletedCell(row) {
    if (!row.detail && !row.error) {
      return renderLoadingCell();
    }
    if (row.error) {
      return '<span class="muted">—</span>';
    }
    const detail = row.detail;
    if (!detail.has_achievements) {
      return '<span class="muted">—</span>';
    }
    return (
      '<div class="count-line"><span class="count-main">' +
      escapeHtml(detail.overall.completed) +
      '</span><span class="count-den">/ ' +
      escapeHtml(detail.overall.total) +
      "</span></div>"
    );
  }

  function renderOverallRateCell(row) {
    if (!row.detail && !row.error) {
      return renderLoadingCell();
    }
    if (row.error) {
      return '<span class="muted">—</span>';
    }
    const detail = row.detail;
    if (!detail.has_achievements) {
      return '<span class="muted">—</span>';
    }
    const percent = clampPercent(detail.overall.percent);
    return (
      '<div class="progress-wrap">' +
      '<div class="progress-head"><span>' +
      escapeHtml(detail.overall.completed) +
      " / " +
      escapeHtml(detail.overall.total) +
      '</span><span class="percent">' +
      escapeHtml(formatPercent(detail.overall.percent)) +
      "</span></div>" +
      '<div class="progress-track"><div class="progress-fill ' +
      progressClass(percent) +
      '" style="width:' +
      percent +
      '%"></div></div></div>'
    );
  }

  function renderBaseBlock(detail) {
    const base = detail.base || { total: 0, completed: 0, percent: 0 };
    if (!base.total) {
      return '<div class="base-line muted">本体无成就</div>';
    }
    const percent = clampPercent(base.percent);
    return (
      '<div class="base-line"><span class="base-tag">本体</span><strong>' +
      escapeHtml(base.completed) +
      " / " +
      escapeHtml(base.total) +
      '</strong><span class="percent">' +
      escapeHtml(formatPercent(base.percent)) +
      "</span></div>" +
      '<div class="progress-track mini-track"><div class="progress-fill ' +
      progressClass(percent) +
      '" style="width:' +
      percent +
      '%"></div></div>'
    );
  }

  function renderDlcPanel(dlcGroups) {
    return (
      '<div class="dlc-panel">' +
      dlcGroups
        .map(function (item) {
          const ownership = item.ownership || {
            status: "unknown",
            label: "未知",
            reason: "",
          };
          const percent = clampPercent(item.percent);
          return (
            '<div class="dlc-item">' +
            '<div class="dlc-item-head"><span class="dlc-name">' +
            escapeHtml(item.name) +
            '</span><span class="own-badge own-' +
            escapeHtml(ownership.status) +
            '" title="' +
            escapeHtml(ownership.reason || "") +
            '">' +
            escapeHtml(ownership.label || "未知") +
            "</span></div>" +
            '<div class="dlc-stats"><span>' +
            escapeHtml(item.completed) +
            " / " +
            escapeHtml(item.total) +
            "</span><span>" +
            escapeHtml(formatPercent(item.percent)) +
            "</span></div>" +
            '<div class="progress-track"><div class="progress-fill ' +
            progressClass(percent) +
            '" style="width:' +
            percent +
            '%"></div></div></div>'
          );
        })
        .join("") +
      "</div>"
    );
  }

  function renderDlcBlock(row, detail) {
    const groups = detail.dlc_groups || [];
    if (!groups.length) {
      return '<div class="dlc-empty">无 DLC 成就</div>';
    }
    const total = groups.reduce(function (sum, item) {
      return sum + (Number(item.total) || 0);
    }, 0);
    const completed = groups.reduce(function (sum, item) {
      return sum + (Number(item.completed) || 0);
    }, 0);
    const expanded = state.expanded.has(row.appid);
    return (
      '<button type="button" class="dlc-toggle" data-dlc="' +
      row.appid +
      '" aria-expanded="' +
      (expanded ? "true" : "false") +
      '"><span class="dlc-chevron">▶</span><span>' +
      groups.length +
      ' 个 DLC</span><span class="dlc-summary">已完成 ' +
      completed +
      " / " +
      total +
      "</span></button>" +
      (expanded ? renderDlcPanel(groups) : "")
    );
  }

  function renderFullTimeRows(detail) {
    const overall = detail.overall || {};
    const base = detail.base || {};
    const dlcGroups = detail.dlc_groups || [];
    const overallTotal = Number(overall.total) || 0;
    const overallCompleted = Number(overall.completed) || 0;
    const baseTotal = Number(base.total) || 0;
    const baseCompleted = Number(base.completed) || 0;
    const overallFull = overallTotal > 0 && overallCompleted >= overallTotal;
    const baseFull = baseTotal > 0 && baseCompleted >= baseTotal;
    if (!overallFull && !baseFull) {
      return "";
    }
    const rows = [];
    if (overallFull) {
      const combinedLabel = baseFull && dlcGroups.length === 0;
      rows.push(
        '<div class="full-time-row full-overall" title="以该游戏最新解锁的成就时间计算"><span class="full-tag">' +
          (combinedLabel ? "全成就 / 本体全成就" : "全成就") +
          '</span><span class="full-time-label">时间</span><span class="full-time-value">' +
          escapeHtml(formatFullTime(overall.full_time)) +
          "</span></div>"
      );
    }
    if (baseFull && (!overallFull || dlcGroups.length > 0)) {
      rows.push(
        '<div class="full-time-row full-base" title="仅按本体成就的最新解锁时间计算，不包含 DLC 成就"><span class="full-tag">本体全成就</span><span class="full-time-label">时间</span><span class="full-time-value">' +
          escapeHtml(formatFullTime(base.full_time)) +
          "</span></div>"
      );
    }
    return '<div class="full-time-list">' + rows.join("") + "</div>";
  }

  function renderAchievementsCell(row) {
    if (!row.detail && !row.error) {
      return renderLoadingCell();
    }
    if (row.error) {
      return '<span class="muted">—</span>';
    }
    const detail = row.detail;
    if (!detail.has_achievements) {
      return '<span class="muted">—</span>';
    }
    return (
      '<div class="achievement-cell">' +
      renderFullTimeRows(detail) +
      '<div class="base-block">' +
      renderBaseBlock(detail) +
      "</div>" +
      '<div class="dlc-block">' +
      renderDlcBlock(row, detail) +
      "</div></div>"
    );
  }

  function buildRowHtml(row) {
    const detail = row.detail;
    const loading = !detail && !row.error;
    const name = row.name || (detail && detail.name) || "";
    const nameText = name || "App " + row.appid;
    const nameClass = "game-name" + (!name && loading ? " placeholder" : "");
    const cover =
      (detail && detail.header_image) ||
      "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/" +
        row.appid +
        "/header.jpg";
    const sourceBadges = (row.sources || [])
      .map(function (source) {
        return (
          '<span class="badge badge-' +
          escapeHtml(source) +
          '">' +
          escapeHtml(SOURCE_LABELS[source] || source) +
          "</span>"
        );
      })
      .join("");

    let subline = "";
    if (row.error) {
      subline =
        '<div class="subline error">获取失败：' +
        escapeHtml(row.error) +
        '<button type="button" class="link-btn retry-inline" data-retry="' +
        row.appid +
        '">重试</button></div>';
    } else if (loading) {
      subline =
        '<div class="subline"><span class="loading-line"><span class="spinner"></span>加载成就中…</span></div>';
    } else if (detail && detail.warnings && detail.warnings.length) {
      const title = detail.warnings.join("；");
      subline =
        '<div class="subline warning" title="' +
        escapeHtml(title) +
        '">提示：' +
        escapeHtml(detail.warnings[0]) +
        (detail.warnings.length > 1 ? "（+" + (detail.warnings.length - 1) + "）" : "") +
        "</div>";
    }

    const playtimeText = formatPlaytime(row.playtime_forever);
    const playtimeHtml = playtimeText
      ? '<span class="playtime">' + escapeHtml(playtimeText) + "</span>"
      : '<span class="muted">—</span>';

    return (
      '<tr class="' +
      (row.error ? "row-error" : "") +
      '" data-appid="' +
      row.appid +
      '">' +
      '<td class="col-cover"><div class="cover-wrap"><span class="cover-fallback">STEAM</span>' +
      '<img src="' +
      escapeHtml(cover) +
      '" alt="" loading="lazy" decoding="async" onerror="this.style.display=\'none\'"></div></td>' +
      '<td class="col-name"><div class="' +
      nameClass +
      '">' +
      escapeHtml(nameText) +
      '</div><div class="badges">' +
      sourceBadges +
      "</div>" +
      subline +
      "</td>" +
      '<td class="col-time">' +
      playtimeHtml +
      "</td>" +
      '<td class="col-count">' +
      renderOverallCompletedCell(row) +
      "</td>" +
      '<td class="col-rate">' +
      renderOverallRateCell(row) +
      "</td>" +
      '<td class="col-achievements">' +
      renderAchievementsCell(row) +
      "</td>" +
      "</tr>"
    );
  }

  function updateSortHeaders() {
    document.querySelectorAll(".sort-btn").forEach(function (button) {
      const active = button.dataset.sort === state.sortKey;
      button.classList.toggle("active", active);
      const arrow = button.querySelector(".sort-arrow");
      if (arrow) {
        arrow.textContent = active ? (state.sortDir === "desc" ? "▼" : "▲") : "";
      }
    });
  }

  function updateToolbarStatus() {
    const nonHidden = getNonHiddenGames();
    const done = nonHidden.filter(function (row) {
      return row.detail || row.error;
    }).length;
    const failed = nonHidden.filter(function (row) {
      return row.error;
    }).length;

    let text = "";
    if (state.listLoading) {
      text = "正在获取游戏列表…";
    } else if (state.loadingDetails) {
      text = "正在加载成就 " + done + " / " + nonHidden.length;
    } else if (state.listError) {
      text = "加载失败";
    } else if (!state.config || !state.config.has_api_key || !state.config.steamid) {
      text = "等待配置…";
    } else if (!state.games.length) {
      text = "没有游戏";
    } else {
      text = "已加载 " + done + " / " + nonHidden.length;
      if (state.fromSnapshot) {
        text += "（本地存档）";
      }
      if (failed) {
        text += " · 失败 " + failed;
      }
      if (state.saveError) {
        text += " · 存档未保存";
      }
    }
    els.loadStatus.textContent = text;
    els.loadStatus.title = state.saveError || "";
    els.retryFailedBtn.hidden = !(failed > 0 && !state.loadingDetails && !state.listLoading);
    els.retryFailedBtn.disabled = state.loadingDetails || state.listLoading;
    els.refreshBtn.disabled = state.listLoading || state.loadingDetails;
  }

  function renderSummary() {
    const nonHidden = getNonHiddenGames();
    const visible = getVisibleGames();
    els.summaryGames.textContent =
      visible.length === nonHidden.length
        ? String(visible.length)
        : visible.length + " / " + nonHidden.length;

    let total = 0;
    let completed = 0;
    let fullGames = 0;
    let baseFullGames = 0;
    nonHidden.forEach(function (row) {
      const detail = row.detail;
      if (detail && detail.has_achievements) {
        if (detail.overall) {
          const gameTotal = Number(detail.overall.total) || 0;
          const gameCompleted = Number(detail.overall.completed) || 0;
          total += gameTotal;
          completed += gameCompleted;
          if (gameTotal > 0 && gameCompleted >= gameTotal) {
            fullGames += 1;
          }
        }
        if (detail.base) {
          const baseTotal = Number(detail.base.total) || 0;
          const baseCompleted = Number(detail.base.completed) || 0;
          if (baseTotal > 0 && baseCompleted >= baseTotal) {
            baseFullGames += 1;
          }
        }
      }
    });
    els.summaryFull.textContent = String(fullGames);
    els.summaryBaseFull.textContent = String(baseFullGames);
    if (total > 0) {
      const percent = (completed / total) * 100;
      els.summaryAch.textContent = completed + " / " + total;
      els.summaryPercent.textContent = formatPercent(percent);
      els.summaryProgress.style.width = clampPercent(percent) + "%";
    } else {
      els.summaryAch.textContent = "—";
      els.summaryPercent.textContent = "—";
      els.summaryProgress.style.width = "0%";
    }
  }

  function renderTable() {
    const rows = getVisibleGames();
    if (!rows.length) {
      els.gamesBody.innerHTML = "";
      els.emptyState.hidden = false;
      if (state.listLoading) {
        els.emptyState.innerHTML =
          '<div class="loading-line"><span class="spinner"></span>正在获取游戏列表…</div>';
      } else if (state.listError) {
        els.emptyState.innerHTML =
          "<strong>无法加载游戏列表</strong>" + escapeHtml(state.listError);
      } else if (!state.games.length) {
        if (state.config && state.config.has_api_key && state.config.steamid) {
          els.emptyState.innerHTML =
            "<strong>暂无可显示的游戏</strong>Steam 没有返回游戏列表，或本机未发现可补充的游戏。";
        } else {
          els.emptyState.innerHTML =
            "<strong>尚未配置</strong>请在页面顶部填写 Steam Web API Key 和 SteamID，然后点击“保存并连接”。";
        }
      } else {
        els.emptyState.innerHTML =
          "<strong>没有符合条件的游戏</strong>可以调整搜索词，或取消勾选“隐藏无成就游戏”。";
      }
    } else {
      els.emptyState.hidden = true;
      els.gamesBody.innerHTML = rows.map(buildRowHtml).join("");
    }
    updateSortHeaders();
    renderSummary();
    updateToolbarStatus();
  }

  function scheduleRender() {
    if (state.renderTimer) {
      return;
    }
    state.renderTimer = window.setTimeout(function () {
      state.renderTimer = null;
      renderTable();
    }, 120);
  }

  async function loadDetail(row, runId, force, isRetry) {
    if (!row) {
      return;
    }
    row.loading = true;
    if (isRetry) {
      row.error = null;
    }
    scheduleRender();
    try {
      const detail = await api(
        "/api/game/" + row.appid + (force ? "?refresh=1" : "")
      );
      if (runId !== state.runId) {
        return;
      }
      if (detail.status === "error") {
        row.detail = null;
        row.loading = false;
        row.error =
          (detail.errors && detail.errors.join("；")) ||
          (detail.warnings && detail.warnings.join("；")) ||
          "加载失败";
        return;
      }
      row.detail = detail;
      row.loading = false;
      row.error = null;
      if (detail.name) {
        row.name = detail.name;
      }
      if (typeof detail.playtime_forever === "number" && detail.playtime_forever > 0) {
        row.playtime_forever = Math.max(Number(row.playtime_forever) || 0, detail.playtime_forever);
      }
      if (detail.sources && detail.sources.length) {
        row.sources = detail.sources;
      }
      if (detail.is_owned !== undefined) {
        row.is_owned = !!detail.is_owned;
      }
      if (detail.is_game === false) {
        row.hidden = true;
      }
    } catch (err) {
      if (runId !== state.runId) {
        return;
      }
      row.loading = false;
      row.detail = null;
      row.error = err.message || "加载失败";
    } finally {
      if (runId === state.runId) {
        scheduleRender();
      }
    }
  }

  async function loadDetailQueue(rows, runId, force) {
    if (!rows.length) {
      return;
    }
    state.loadingDetails = true;
    updateToolbarStatus();
    let nextIndex = 0;
    const concurrency = 5;

    async function worker() {
      while (true) {
        if (runId !== state.runId) {
          return;
        }
        const current = nextIndex;
        nextIndex += 1;
        if (current >= rows.length) {
          return;
        }
        await loadDetail(rows[current], runId, force, false);
      }
    }

    const workers = [];
    const count = Math.min(concurrency, rows.length);
    for (let i = 0; i < count; i += 1) {
      workers.push(worker());
    }
    await Promise.all(workers);
    if (runId === state.runId) {
      state.loadingDetails = false;
      renderTable();
    }
  }

  async function maybeCompleteSnapshot() {
    if (!state.pendingSave || state.listLoading || state.loadingDetails) {
      return;
    }
    const unfinished = state.games.filter(function (row) {
      return !row.hidden && !row.detail && !row.error;
    });
    if (unfinished.length) {
      return;
    }
    const runId = state.runId;
    try {
      const result = await api("/api/snapshot/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (runId !== state.runId) {
        return;
      }
      if (result.saved) {
        state.pendingSave = false;
        state.fromSnapshot = true;
        state.updatedAt = Number(result.updated_at) || state.updatedAt;
        state.saveError = "";
        updateLastUpdated();
        scheduleRender();
      } else if (result.missing) {
        state.saveError = "本地存档未保存：仍有 " + result.missing + " 个游戏未读取完成";
        scheduleRender();
      } else {
        state.saveError = result.reason || "本地存档未保存";
        scheduleRender();
      }
    } catch (err) {
      if (runId !== state.runId) {
        return;
      }
      state.saveError = err.message || "保存本地存档失败";
      scheduleRender();
    }
  }

  async function loadGames(force) {
    const runId = state.runId + 1;
    state.runId = runId;
    state.listLoading = true;
    state.listError = null;
    state.loadingDetails = false;
    state.pendingSave = false;
    state.fromSnapshot = false;
    state.saveError = "";
    state.games = [];
    state.byId = new Map();
    state.expanded = new Set();
    state.warnings = [];
    updateWarnings();
    renderTable();

    try {
      const result = await api("/api/games" + (force ? "?refresh=1" : ""));
      if (runId !== state.runId) {
        return;
      }
      state.updatedAt = Number(result.updated_at) || 0;
      updateLastUpdated();
      state.warnings = result.warnings || [];
      state.pendingSave = !!result.pending;
      state.fromSnapshot = !!result.from_snapshot;
      state.games = (result.games || []).map(function (item) {
        const rawDetail = item.detail || null;
        let detail = rawDetail;
        let error = null;
        if (rawDetail && rawDetail.status === "error") {
          detail = null;
          error =
            (rawDetail.errors && rawDetail.errors.join("；")) ||
            (rawDetail.warnings && rawDetail.warnings.join("；")) ||
            "加载失败";
        }
        const hidden = !!(detail && detail.is_game === false);
        const sourceList =
          detail && detail.sources && detail.sources.length
            ? detail.sources
            : rawDetail && rawDetail.sources && rawDetail.sources.length
              ? rawDetail.sources
              : item.sources || [];
        return {
          appid: item.appid,
          name: item.name || (rawDetail && rawDetail.name) || "",
          playtime_forever: Number(item.playtime_forever) || 0,
          sources: sourceList,
          is_owned:
            item.is_owned !== undefined
              ? !!item.is_owned
              : !!(rawDetail && rawDetail.is_owned),
          has_community_visible_stats: item.has_community_visible_stats,
          detail: detail,
          loading: false,
          error: error,
          hidden: hidden,
        };
      });
      state.byId = new Map(
        state.games.map(function (row) {
          return [row.appid, row];
        })
      );
      state.listLoading = false;
      updateWarnings();
      renderTable();
      const needDetails = state.games.filter(function (row) {
        return !row.hidden && !row.detail && !row.error;
      });
      if (needDetails.length) {
        await loadDetailQueue(needDetails, runId, force);
      } else {
        state.loadingDetails = false;
        renderTable();
      }
      if (runId !== state.runId) {
        return;
      }
      await maybeCompleteSnapshot();
    } catch (err) {
      if (runId !== state.runId) {
        return;
      }
      state.listLoading = false;
      state.loadingDetails = false;
      state.pendingSave = false;
      state.listError = err.message || "获取游戏列表失败";
      renderTable();
    }
  }

  async function retrySingle(appid) {
    const row = state.byId.get(appid);
    if (!row) {
      return;
    }
    await loadDetail(row, state.runId, true, true);
    renderTable();
    await maybeCompleteSnapshot();
  }

  async function retryFailed() {
    const runId = state.runId;
    const failed = state.games.filter(function (row) {
      return !row.hidden && row.error;
    });
    if (!failed.length) {
      return;
    }
    els.retryFailedBtn.disabled = true;
    failed.forEach(function (row) {
      row.error = null;
      row.loading = true;
    });
    renderTable();
    await loadDetailQueue(failed, runId, true);
    if (runId === state.runId) {
      await maybeCompleteSnapshot();
    }
  }

  async function handleConfigSubmit(event) {
    event.preventDefault();
    const key = els.apiKeyInput.value.trim();
    const steamid = els.steamidInput.value.trim();
    const hasExistingKey = !!(state.config && state.config.has_api_key);
    if (!key && !hasExistingKey) {
      setConfigMessage("请输入 Steam Web API Key", "error");
      els.apiKeyInput.focus();
      return;
    }
    if (!steamid) {
      setConfigMessage("请输入 SteamID64 或个人资料链接", "error");
      els.steamidInput.focus();
      return;
    }
    els.saveBtn.disabled = true;
    els.saveBtn.textContent = "正在连接…";
    setConfigMessage("正在验证 API Key 并读取拥有的游戏…", "");
    try {
      const payload = { steamid: steamid };
      if (key) {
        payload.api_key = key;
      }
      const result = await api("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      els.apiKeyInput.value = "";
      applyConfigUI(result.config);
      const persona = result.persona_name ? "，" + result.persona_name : "";
      setConfigMessage(
        "连接成功" + persona + "：发现 " + result.owned_count + " 款拥有的游戏",
        "ok"
      );
      loadGames(false);
    } catch (err) {
      setConfigMessage(err.message || "配置失败", "error");
    } finally {
      els.saveBtn.disabled = false;
      els.saveBtn.textContent = "保存并连接";
    }
  }

  function bindEvents() {
    els.configForm.addEventListener("submit", handleConfigSubmit);

    els.toggleKeyBtn.addEventListener("click", function () {
      const showing = els.apiKeyInput.type === "text";
      els.apiKeyInput.type = showing ? "password" : "text";
      els.toggleKeyBtn.textContent = showing ? "显示" : "隐藏";
    });

    els.fillDetectedBtn.addEventListener("click", function () {
      if (state.config && state.config.detected_steamid) {
        els.steamidInput.value = state.config.detected_steamid;
        setConfigMessage("已填入本机 SteamID，请确认后点击“保存并连接”", "");
      }
    });

    els.refreshBtn.addEventListener("click", function () {
      if (!state.config || !state.config.has_api_key || !state.config.steamid) {
        setConfigMessage("请先保存 API Key 与 SteamID", "error");
        return;
      }
      loadGames(true);
    });

    els.searchInput.addEventListener("input", function () {
      state.search = els.searchInput.value;
      renderTable();
    });

    els.hideNoAch.addEventListener("change", function () {
      state.hideNoAch = els.hideNoAch.checked;
      renderTable();
    });

    document.querySelectorAll(".sort-btn").forEach(function (button) {
      button.addEventListener("click", function () {
        const key = button.dataset.sort;
        if (state.sortKey === key) {
          state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
        } else {
          state.sortKey = key;
          state.sortDir = key === "name" ? "asc" : "desc";
        }
        renderTable();
      });
    });

    els.gamesBody.addEventListener("click", function (event) {
      const retryButton = event.target.closest("[data-retry]");
      if (retryButton) {
        retrySingle(Number(retryButton.dataset.retry));
        return;
      }
      const dlcButton = event.target.closest("[data-dlc]");
      if (dlcButton) {
        const appid = Number(dlcButton.dataset.dlc);
        if (state.expanded.has(appid)) {
          state.expanded.delete(appid);
        } else {
          state.expanded.add(appid);
        }
        renderTable();
      }
    });

    els.retryFailedBtn.addEventListener("click", retryFailed);
  }

  async function init() {
    els.configForm = $("configForm");
    els.apiKeyInput = $("apiKeyInput");
    els.toggleKeyBtn = $("toggleKeyBtn");
    els.steamidInput = $("steamidInput");
    els.detectedHint = $("detectedHint");
    els.fillDetectedBtn = $("fillDetectedBtn");
    els.saveBtn = $("saveBtn");
    els.configMsg = $("configMsg");
    els.configChip = $("configChip");
    els.localSteamNote = $("localSteamNote");
    els.refreshBtn = $("refreshBtn");
    els.lastUpdated = $("lastUpdated");
    els.searchInput = $("searchInput");
    els.hideNoAch = $("hideNoAch");
    els.retryFailedBtn = $("retryFailedBtn");
    els.loadStatus = $("loadStatus");
    els.warningBox = $("warningBox");
    els.summaryGames = $("summaryGames");
    els.summaryFull = $("summaryFull");
    els.summaryBaseFull = $("summaryBaseFull");
    els.summaryAch = $("summaryAch");
    els.summaryPercent = $("summaryPercent");
    els.summaryProgress = $("summaryProgress");
    els.gamesBody = $("gamesBody");
    els.emptyState = $("emptyState");

    bindEvents();
    renderTable();
    try {
      const config = await api("/api/config");
      applyConfigUI(config);
      renderTable();
      if (config.has_api_key && config.steamid) {
        await loadGames(false);
      } else if (config.detected_steamid && !els.steamidInput.value) {
        els.steamidInput.value = config.detected_steamid;
      }
    } catch (err) {
      state.listError = err.message || "读取配置失败";
      renderTable();
    }
  }

  init();
})();
