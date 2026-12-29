(() => {
  "use strict";

  // Guards accidental double loading in one extension world.
  if (window.__ZHIMA_ATTENDANCE_V2__) return;
  window.__ZHIMA_ATTENDANCE_V2__ = true;
  if (location.hostname !== "cg.wangshijiaoyujituan.cn") return;

  const EXT_VERSION = "2.0.0";
  const TOOL_ID = "zm-attendance-tools";
  const LABELS = ["已到", "请假", "迟到", "早退", "旷课"];
  let toolbar = null;
  let refreshTimer = null;
  let bridgeTimer = null;
  let bridgeInFlight = false;
  let lastHandledCmdId = "";
  let ccConnected = false;
  let ccSession = null;

  const text = (element) => (element?.textContent || "").replace(/\s+/g, "").trim();
  const visible = (element) => Boolean(element?.isConnected && element.getClientRects().length);
  const selected = (button) => Boolean(button?.classList?.contains("active"));
  const disabled = (button) =>
    !button ||
    Boolean(button.disabled) ||
    button.getAttribute("aria-disabled") === "true" ||
    Boolean(button.classList?.contains("is-disabled"));
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function sendBridge(path, method = "GET", body = null, timeoutMs = 2400) {
    const viaBg = await new Promise((resolve) => {
      try {
        if (!chrome?.runtime?.id) {
          resolve({ ok: false, status: 0, error: "extension_reloaded" });
          return;
        }
        chrome.runtime.sendMessage(
          { type: "CC_BRIDGE_FETCH", path, method, body, timeoutMs },
          (resp) => {
            if (chrome.runtime.lastError) {
              resolve({ ok: false, status: 0, error: chrome.runtime.lastError.message });
              return;
            }
            resolve(resp || { ok: false, status: 0, error: "no_response" });
          }
        );
      } catch (err) {
        resolve({ ok: false, status: 0, error: String(err) });
      }
    });
    if (viaBg && (viaBg.ok || (viaBg.status && viaBg.status > 0))) return viaBg;

    // Fallback: direct local CORS fetch (works on HTTP teaching page even before reloading MV3 service worker)
    const cleanPath = String(path || "").startsWith("/") ? path : `/${path}`;
    const url = `http://127.0.0.1:12345${cleanPath}`;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), Math.max(800, Number(timeoutMs) || 2400)) : null;
    try {
      const opts = { method, mode: "cors", cache: "no-store", headers: { Accept: "application/json" } };
      if (controller) opts.signal = controller.signal;
      if (body !== null && method !== "GET") {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      const resp = await fetch(url, opts);
      const rawText = await resp.text();
      let data = null;
      try {
        data = rawText ? JSON.parse(rawText) : null;
      } catch {
        data = null;
      }
      return { ok: resp.ok, status: resp.status, data };
    } catch (err) {
      return { ok: false, status: 0, error: String(err?.message || err) };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  function locate() {
    const candidates = [...document.querySelectorAll(".rightMain .firstSection")].filter((section) => {
      const heading = section.querySelector(".top h1");
      return visible(section) && text(heading) === "今日考勤";
    });
    if (candidates.length !== 1) return null;
    const section = candidates[0];
    const tables = [...section.querySelectorAll(".list table")];
    if (tables.length !== 1) return null;
    const table = tables[0];
    const headers = [...table.querySelectorAll("thead th")].map(text);
    if (headers.join("|") !== "姓名|操作") return null;
    return { section, table };
  }

  function rowsFor(table) {
    return [...table.querySelectorAll("tbody > tr")].map((row) => {
      const cells = row.querySelectorAll("td");
      const buttons = [...row.querySelectorAll(".operate > button")];
      const byLabel = new Map(buttons.map((button) => [text(button), button]));
      if (cells.length !== 2 || buttons.length !== LABELS.length || !LABELS.every((label) => byLabel.has(label))) {
        throw new Error("名单格式发生变化，请刷新网页后重试。");
      }
      if (buttons.filter(selected).length > 1) throw new Error("名单状态异常，请刷新网页后重试。");
      return {
        element: row,
        name: text(cells[0]),
        target: byLabel.get("已到"),
        leave: byLabel.get("请假"),
        byLabel,
        buttons,
      };
    });
  }

  function getClassAndPeriod(section) {
    const home = section.closest(".home") || document;
    const classPicker = home.querySelector(".leftMain .classItem");
    let className = "";
    if (classPicker) {
      const vals = [...classPicker.querySelectorAll("input")].map((input) => (input.value || "").trim()).filter(Boolean);
      className = vals.join(" / ") || text(classPicker);
    }
    const period = text(section.querySelector(".top .right .time.active"));
    return { className, period };
  }

  function context(section) {
    const { className, period } = getClassAndPeriod(section);
    return [location.href, className, period].join("\n");
  }

  function signature(section, rows) {
    return (
      context(section) +
      "\n" +
      rows
        .map((row) =>
          [
            row.name,
            row.buttons.map((button) => `${text(button)}:${selected(button) ? 1 : 0}:${disabled(button) ? 1 : 0}`).join(","),
          ].join(":")
        )
        .join("\n")
    );
  }

  function counts(rows) {
    const result = { total: rows.length, arrived: 0, leave: 0, late: 0, earlyLeave: 0, absent: 0, locked: 0, pending: 0 };
    for (const row of rows) {
      if (selected(row.target)) result.arrived++;
      else if (selected(row.leave)) result.leave++;
      else if (selected(row.byLabel.get("迟到"))) result.late++;
      else if (selected(row.byLabel.get("早退"))) result.earlyLeave++;
      else if (selected(row.byLabel.get("旷课"))) result.absent++;
      else if (disabled(row.target)) result.locked++;
      else result.pending++;
    }
    return result;
  }

  function tell(state, message, tone = "info") {
    state.message.textContent = message;
    state.host.dataset.tone = tone;
  }

  function fmtTimer(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function makeToolbar(section, table) {
    const host = document.createElement("div");
    host.id = TOOL_ID;

    const actions = document.createElement("div");
    actions.className = "zm-actions";

    const leftGroup = document.createElement("div");
    leftGroup.className = "zm-btn-group";

    const button = document.createElement("button");
    button.type = "button";
    button.className = "zm-fill";
    button.textContent = "一键已到";
    button.setAttribute("aria-describedby", "zm-attendance-message");

    const ccBtn = document.createElement("button");
    ccBtn.type = "button";
    ccBtn.className = "zm-cc-btn";
    ccBtn.textContent = "发起 1分钟课堂签到";
    ccBtn.disabled = true;
    ccBtn.title = "请先启动本机 ClassCast Pro 教师端，即可联动学生机签到并自动回填提交";

    leftGroup.append(button, ccBtn);

    const rightGroup = document.createElement("div");
    rightGroup.className = "zm-meta-group";

    const ccPill = document.createElement("span");
    ccPill.className = "zm-cc-pill";
    ccPill.dataset.state = "offline";
    ccPill.textContent = "ClassCast 未连接";

    const badge = document.createElement("span");
    badge.className = "zm-count";

    rightGroup.append(ccPill, badge);
    actions.append(leftGroup, rightGroup);

    const message = document.createElement("p");
    message.id = "zm-attendance-message";
    message.setAttribute("role", "status");
    message.setAttribute("aria-live", "polite");
    message.setAttribute("aria-atomic", "true");

    host.append(actions, message);
    const list = table.closest(".list");
    list.parentNode.insertBefore(host, list);

    const state = {
      host,
      button,
      ccBtn,
      ccPill,
      badge,
      message,
      section,
      table,
      running: false,
      stamp: "",
      stickyMessageUntil: 0,
    };
    button.addEventListener("click", () => fill(state));
    ccBtn.addEventListener("click", () => triggerClassCastCheckin(state));
    return state;
  }

  function updateClassCastUi(state) {
    if (!state || !state.host?.isConnected) return;
    if (!ccConnected) {
      state.ccPill.dataset.state = "offline";
      state.ccPill.textContent = "ClassCast 未连接";
      state.ccBtn.disabled = true;
      state.ccBtn.textContent = "发起 1分钟课堂签到";
      state.ccBtn.title = "未检测到本机 ClassCast Pro 教师端 (127.0.0.1:12345)";
      return;
    }
    if (ccSession && ccSession.active) {
      state.ccPill.dataset.state = "active";
      state.ccPill.textContent = `签到中 ${fmtTimer(ccSession.remaining_sec)} · ${ccSession.signed_count}/${ccSession.roster_total || "-"}`;
      state.ccBtn.disabled = true;
      state.ccBtn.textContent = `学生签到中 (${fmtTimer(ccSession.remaining_sec)})`;
      state.ccBtn.title = "正在接收学生电脑签到，倒计时结束后自动同步并提交";
      return;
    }
    state.ccPill.dataset.state = "online";
    state.ccPill.textContent = "已联动 ClassCast";
    let allLocked = false;
    try {
      const rows = rowsFor(state.table);
      allLocked = rows.length > 0 && rows.every((r) => disabled(r.target));
    } catch {
      allLocked = true;
    }
    state.ccBtn.disabled = state.running || allLocked;
    state.ccBtn.textContent = "发起 1分钟课堂签到";
    state.ccBtn.title = allLocked
      ? "当前时段考勤已提交或不可编辑"
      : "向全班学生电脑弹出 1 分钟限时签到，结束后自动按结果勾选并提交";
  }

  async function triggerClassCastCheckin(state) {
    if (!ccConnected || state.running) return;
    state.ccBtn.disabled = true;
    state.ccBtn.textContent = "正在发起…";
    const resp = await sendBridge("/api/ext/trigger_checkin", "POST", {
      duration_sec: 60,
      auto_sync: true,
      auto_submit: true,
    });
    if (resp.ok && resp.data && resp.data.ok) {
      ccSession = resp.data.session || ccSession;
      state.stickyMessageUntil = Date.now() + 4500;
      tell(state, "已向 ClassCast 全班发起 1 分钟课堂签到，学生点签到后将自动同步并提交。", "info");
    } else {
      state.stickyMessageUntil = Date.now() + 4000;
      tell(state, `发起 ClassCast 签到失败：${resp.data?.error || resp.error || "请检查教师端"}`, "warning");
    }
    updateClassCastUi(state);
  }

  function refreshState(state) {
    if (state.running) return;
    try {
      const rows = rowsFor(state.table);
      const count = counts(rows);
      const stamp = signature(state.section, rows);
      state.badge.textContent = `已到 ${count.arrived} / ${count.total}`;
      state.button.disabled = count.pending === 0;
      state.button.textContent = "一键已到";
      updateClassCastUi(state);
      if (Date.now() < state.stickyMessageUntil) return;
      if (stamp === state.stamp) return;
      state.stamp = stamp;
      if (!count.total) tell(state, "暂无考勤名单，请先选择班级并等待名单加载。");
      else if (rows.every((row) => disabled(row.target))) tell(state, "本时段已提交或不可编辑，请查看网页原有考勤状态。");
      else if (!count.pending && count.locked) tell(state, `已到 ${count.arrived} 人，另有 ${count.locked} 人不可编辑，请核对后提交。`, "warning");
      else if (!count.pending) tell(state, `已到 ${count.arrived} 人${count.leave ? `，请假 ${count.leave} 人已保留` : ""}。请点下方“确认提交”保存。`, "success");
      else tell(state, `仅处理当前班级、当前时段${count.leave ? `；请假 ${count.leave} 人保留原状态` : ""}。选好后请点下方“确认提交”。`);
    } catch (error) {
      state.button.disabled = true;
      state.badge.textContent = "请检查名单";
      tell(state, error.message, "warning");
    }
  }

  function assertSameRoster(state, initial) {
    const found = locate();
    if (!found || found.section !== state.section || found.table !== state.table || context(state.section) !== initial.context) {
      throw new Error("班级或时段已切换，操作已停止。请核对当前名单后重试。");
    }
    const current = rowsFor(state.table);
    if (
      current.length !== initial.rows.length ||
      current.some((row, index) => row.element !== initial.rows[index].element || row.name !== initial.rows[index].name)
    ) {
      throw new Error("考勤名单已更新，操作已停止。请核对当前名单后重试。");
    }
    return current;
  }

  async function fill(state) {
    if (state.running || state.button.disabled) return;
    state.running = true;
    state.button.disabled = true;
    state.button.textContent = "正在选择…";
    let changed = 0;
    let failed = 0;
    let interrupted = false;
    try {
      const initial = { context: context(state.section), rows: rowsFor(state.table) };
      for (let index = 0; index < initial.rows.length; index++) {
        const current = assertSameRoster(state, initial);
        const row = current[index];
        // Use the site's own buttons, including its disabled and leave rules.
        if (selected(row.target) || selected(row.leave) || disabled(row.target)) continue;
        tell(state, `正在选择 ${index + 1} / ${initial.rows.length}…`);
        row.target.click();
        let updated = false;
        for (let attempt = 0; attempt < 20; attempt++) {
          await delay(25);
          const fresh = assertSameRoster(state, initial)[index];
          if (selected(fresh.target)) {
            updated = true;
            break;
          }
          if (selected(fresh.leave) || disabled(fresh.target)) break;
        }
        if (updated) changed++;
        else failed++;
      }
      const current = assertSameRoster(state, initial);
      const count = counts(current);
      state.stamp = signature(state.section, current);
      const preserved = [count.leave ? `请假 ${count.leave} 人` : "", count.locked ? `锁定 ${count.locked} 人` : ""].filter(Boolean);
      const suffix = preserved.length ? `；${preserved.join("、")}已保留` : "";
      if (failed || count.pending) tell(state, `已选“已到” ${count.arrived} 人${suffix}。有 ${Math.max(failed, count.pending)} 人未完成，请检查名单后再提交。`, "warning");
      else tell(state, `已选“已到” ${count.arrived} 人（本次新增 ${changed} 人）${suffix}。请点下方“确认提交”保存。`, "success");
    } catch (error) {
      interrupted = true;
      tell(state, `${error.message} 已完成的选择请在网页中核对。`, "warning");
    } finally {
      state.running = false;
      if (state.host.isConnected) {
        if (interrupted) {
          try { state.stamp = signature(state.section, rowsFor(state.table)); } catch {}
        }
        refreshState(state);
      }
    }
  }

  function findSubmitButton(section) {
    const matchBtn = (root) => {
      const nodes = [...root.querySelectorAll('button, [role="button"], .el-button, a, div.btn, span.btn')];
      const filtered = nodes.filter((el) => visible(el) && !el.closest(`#${TOOL_ID}`));
      const exact = filtered.find((el) => text(el) === "确认提交");
      if (exact) return exact;
      const alt = filtered.find((el) => ["提交考勤", "确认保存", "保存提交"].includes(text(el)));
      if (alt) return alt;
      return filtered.find((el) => text(el).includes("确认提交")) || null;
    };
    return matchBtn(section) || matchBtn(section.parentElement || document) || null;
  }

  function getVisibleModals() {
    const sels = [
      ".el-message-box__wrapper",
      ".el-dialog__wrapper",
      ".ant-modal-wrap",
      ".ivu-modal-wrap",
      ".van-dialog",
      '[role="dialog"]',
      '[role="alertdialog"]',
    ].join(",");
    return new Set([...document.querySelectorAll(sels)].filter(visible));
  }

  async function clickConfirmSubmit(section) {
    const submitBtn = findSubmitButton(section);
    if (!submitBtn) {
      return { submitted: false, reason: "未找到网页原有的“确认提交”按钮" };
    }
    if (disabled(submitBtn)) {
      return { submitted: false, reason: "“确认提交”按钮当前不可点击（可能尚有未选或已提交）" };
    }
    const beforeModals = getVisibleModals();
    submitBtn.click();

    // Check up to 1.2s if the teaching system pops a secondary confirmation modal ("确定" / "确认")
    for (let i = 0; i < 12; i++) {
      await delay(100);
      const nowModals = getVisibleModals();
      for (const modal of nowModals) {
        if (beforeModals.has(modal)) continue;
        const btns = [...modal.querySelectorAll('button, [role="button"], .el-button')].filter(
          (b) => visible(b) && !disabled(b)
        );
        const confirmBtn =
          btns.find((b) => ["确定", "确认", "确认提交", "提交"].includes(text(b))) ||
          btns.find((b) => b.classList.contains("el-button--primary"));
        if (confirmBtn) {
          confirmBtn.click();
          await delay(300);
          return { submitted: true, reason: "已自动点击确认提交并通过弹窗确认" };
        }
      }
      // If rows became locked/disabled right away, direct submission succeeded!
      try {
        const rows = rowsFor(section.querySelector(".list table"));
        if (rows.length > 0 && rows.every((r) => disabled(r.target))) {
          return { submitted: true, reason: "已自动点击确认提交并保存成功" };
        }
      } catch {}
    }
    return { submitted: true, reason: "已自动点击网页“确认提交”按钮" };
  }

  async function executeClassCastCommand(state, cmd) {
    const cmdId = String(cmd?.command_id || "");
    if (!cmdId || state.running) return;
    lastHandledCmdId = cmdId;
    state.running = true;
    state.button.disabled = true;
    state.ccBtn.disabled = true;

    const statuses = cmd.statuses && typeof cmd.statuses === "object" ? cmd.statuses : {};
    const preserveLeave = cmd.preserve_leave !== false;
    const autoSubmit = Boolean(cmd.auto_submit);

    let filled = 0;
    let failed = 0;
    let leavePreserved = 0;
    let lockedSkipped = 0;
    let submitted = false;
    let message = "";
    let ok = true;

    try {
      const initial = { context: context(state.section), rows: rowsFor(state.table) };
      for (let index = 0; index < initial.rows.length; index++) {
        const current = assertSameRoster(state, initial);
        const row = current[index];
        if (preserveLeave && selected(row.leave)) {
          leavePreserved++;
          continue;
        }
        const desired = String(statuses[row.name] || "").trim();
        if (!desired || !row.byLabel.has(desired)) continue;
        const targetBtn = row.byLabel.get(desired);
        if (selected(targetBtn)) continue;
        if (disabled(targetBtn)) {
          lockedSkipped++;
          continue;
        }
        tell(state, `ClassCast 正在同步：${row.name} -> ${desired} (${index + 1}/${initial.rows.length})…`);
        targetBtn.click();
        let updated = false;
        for (let attempt = 0; attempt < 20; attempt++) {
          await delay(25);
          const fresh = assertSameRoster(state, initial)[index];
          const freshBtn = fresh.byLabel.get(desired);
          if (selected(freshBtn)) {
            updated = true;
            break;
          }
          if ((preserveLeave && selected(fresh.leave)) || disabled(freshBtn)) break;
        }
        if (updated) filled++;
        else failed++;
      }

      const finalRows = assertSameRoster(state, initial);
      const count = counts(finalRows);

      if (autoSubmit) {
        if (failed > 0) {
          ok = false;
          message = `同步完成但有 ${failed} 人勾选失败，已取消自动提交，请人工核对。`;
        } else {
          tell(state, "ClassCast 考勤已填充完毕，正在自动点击“确认提交”…");
          await delay(120);
          const subRes = await clickConfirmSubmit(state.section);
          submitted = subRes.submitted;
          ok = subRes.submitted;
          const parts = [
            `已到 ${count.arrived} 人`,
            count.late ? `迟到 ${count.late} 人` : "",
            count.absent ? `旷课 ${count.absent} 人` : "",
            count.earlyLeave ? `早退 ${count.earlyLeave} 人` : "",
            count.leave ? `请假 ${count.leave} 人已保留` : "",
          ].filter(Boolean);
          message = submitted
            ? `ClassCast 已自动完成考勤提交：${parts.join("，")}。`
            : `已回填（${parts.join("，")}），但自动提交未执行：${subRes.reason}。`;
        }
      } else {
        const parts = [
          `已到 ${count.arrived} 人`,
          count.late ? `迟到 ${count.late} 人` : "",
          count.absent ? `旷课 ${count.absent} 人` : "",
          count.earlyLeave ? `早退 ${count.earlyLeave} 人` : "",
          count.leave ? `请假 ${count.leave} 人已保留` : "",
        ].filter(Boolean);
        message = `ClassCast 已同步考勤：${parts.join("，")}${cmd.reason === "live_checkin" ? "（实时同步中）" : "，可核对后提交"}。`;
      }

      state.stickyMessageUntil = Date.now() + (autoSubmit ? 10000 : 3500);
      tell(state, message, ok ? "success" : "warning");

      await sendBridge("/api/ext/checkin_result", "POST", {
        command_id: cmdId,
        ok,
        submitted,
        filled,
        arrived: count.arrived,
        late: count.late,
        absent: count.absent,
        early_leave: count.earlyLeave,
        leave_preserved: count.leave || leavePreserved,
        locked_skipped: lockedSkipped,
        failed,
        message,
      });
    } catch (error) {
      ok = false;
      message = `ClassCast 联动同步中断：${error.message}`;
      state.stickyMessageUntil = Date.now() + 8000;
      tell(state, message, "warning");
      await sendBridge("/api/ext/checkin_result", "POST", {
        command_id: cmdId,
        ok: false,
        submitted: false,
        filled,
        failed: failed + 1,
        leave_preserved: leavePreserved,
        locked_skipped: lockedSkipped,
        message,
      });
    } finally {
      state.running = false;
      if (state.host.isConnected) {
        try { state.stamp = signature(state.section, rowsFor(state.table)); } catch {}
        refreshState(state);
      }
    }
  }

  async function pollClassCastBridge() {
    bridgeTimer = null;
    if (!toolbar || !toolbar.host?.isConnected) return;
    if (bridgeInFlight || toolbar.running) {
      scheduleBridge(900);
      return;
    }
    bridgeInFlight = true;
    try {
      let rows = [];
      let pageSubmitted = false;
      try {
        rows = rowsFor(toolbar.table);
        pageSubmitted = rows.length > 0 && rows.every((r) => disabled(r.target));
      } catch {
        rows = [];
      }
      const { className, period } = getClassAndPeriod(toolbar.section);
      const rosterPayload = rows.map((row) => {
        const activeBtn = row.buttons.find(selected);
        return {
          name: row.name,
          status: activeBtn ? text(activeBtn) : "",
          leave: selected(row.leave),
          locked: !selected(row.leave) && disabled(row.target),
        };
      });

      const resp = await sendBridge("/api/ext/checkin_bridge", "POST", {
        ext_version: EXT_VERSION,
        url: location.href,
        on_attendance_page: true,
        class_name: className,
        period,
        page_submitted: pageSubmitted,
        roster: rosterPayload,
        last_handled_command_id: lastHandledCmdId,
      });

      if (resp.ok && resp.data && resp.data.ok) {
        ccConnected = true;
        ccSession = resp.data.session || null;
        updateClassCastUi(toolbar);
        const cmd = resp.data.command;
        if (cmd && cmd.command_id && cmd.command_id !== lastHandledCmdId) {
          await executeClassCastCommand(toolbar, cmd);
        }
      } else {
        ccConnected = false;
        ccSession = null;
        updateClassCastUi(toolbar);
      }
    } finally {
      bridgeInFlight = false;
      if (toolbar && toolbar.host?.isConnected) {
        scheduleBridge(ccConnected ? (ccSession?.active ? 750 : 1200) : 2600);
      }
    }
  }

  function scheduleBridge(ms) {
    if (bridgeTimer !== null) return;
    bridgeTimer = setTimeout(pollClassCastBridge, ms);
  }

  function refresh() {
    refreshTimer = null;
    const found = locate();
    if (toolbar && (!found || found.section !== toolbar.section || found.table !== toolbar.table || !toolbar.host.isConnected)) {
      toolbar.host.remove();
      toolbar = null;
      if (bridgeTimer !== null) {
        clearTimeout(bridgeTimer);
        bridgeTimer = null;
      }
    }
    if (!found) return;
    if (!toolbar) {
      toolbar = makeToolbar(found.section, found.table);
      scheduleBridge(150);
    }
    refreshState(toolbar);
  }

  function scheduleRefresh() {
    if (refreshTimer === null) refreshTimer = setTimeout(refresh, 80);
  }

  new MutationObserver((mutations) => {
    if (
      mutations.some((mutation) => {
        const element = mutation.target.nodeType === Node.ELEMENT_NODE ? mutation.target : mutation.target.parentElement;
        return !element?.closest(`#${TOOL_ID}`);
      })
    ) {
      scheduleRefresh();
    }
  }).observe(document.documentElement, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["class", "disabled", "aria-disabled", "value", "style"],
    characterData: true,
  });
  document.addEventListener("change", scheduleRefresh, true);
  document.addEventListener("input", scheduleRefresh, true);
  window.addEventListener("popstate", scheduleRefresh);
  window.addEventListener("hashchange", scheduleRefresh);
  refresh();
})();
