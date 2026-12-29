(() => {
  "use strict";

  const DEFAULT_BASE_URL = "http://127.0.0.1:12345";
  const LOCAL_KEY = "cc_teacher_base_url";
  const statusCard = document.getElementById("cc-status-card");
  const statusText = document.getElementById("cc-status-text");
  const btnTrigger = document.getElementById("btn-trigger");
  const inpUrl = document.getElementById("inp-url");
  const btnSave = document.getElementById("btn-save");
  const tip = document.getElementById("cc-tip");

  function sanitizeBaseUrl(raw) {
    const s = String(raw || "").trim().replace(/\/+$/, "");
    if (!s) return DEFAULT_BASE_URL;
    try {
      const u = new URL(s);
      if (u.protocol !== "http:" && u.protocol !== "https:") return DEFAULT_BASE_URL;
      return `${u.protocol}//${u.host}`;
    } catch {
      return DEFAULT_BASE_URL;
    }
  }

  function sendMsg(msg) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(msg, (resp) => {
          if (chrome.runtime.lastError) resolve({ ok: false, error: chrome.runtime.lastError.message });
          else resolve(resp || { ok: false });
        });
      } catch (e) {
        resolve({ ok: false, error: String(e) });
      }
    });
  }

  async function bridgeFetch(path, method = "GET", body = null) {
    const resp = await sendMsg({ type: "CC_BRIDGE_FETCH", path, method, body });
    if (resp && (resp.ok || (resp.status && resp.status > 0))) return resp;
    const needReload = Boolean(resp && resp.error && /Receiving end|port closed/i.test(resp.error));
    const baseUrl = sanitizeBaseUrl(inpUrl.value || localStorage.getItem(LOCAL_KEY) || DEFAULT_BASE_URL);
    const cleanPath = String(path || "").startsWith("/") ? path : `/${path}`;
    try {
      const opts = { method, mode: "cors", cache: "no-store", headers: { Accept: "application/json" } };
      if (body !== null && method !== "GET") {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      const r = await fetch(`${baseUrl}${cleanPath}`, opts);
      const rawText = await r.text();
      let data = null;
      try {
        data = rawText ? JSON.parse(rawText) : null;
      } catch {
        data = null;
      }
      return { ok: r.ok, status: r.status, data, needReload };
    } catch (err) {
      return { ok: false, status: 0, error: String(err?.message || err), needReload };
    }
  }

  async function refreshStatus() {
    const resp = await bridgeFetch("/api/ext/checkin_bridge", "GET");
    if (resp.ok && resp.data && resp.data.ok) {
      const s = resp.data.session || {};
      const ver = resp.data.teacher_version || "";
      if (s.active) {
        statusCard.dataset.state = "active";
        statusText.textContent = `ClassCast ${ver} 正在签到（剩余 ${s.remaining_sec || 0} 秒 · 已签 ${s.signed_count || 0} 人）`;
        btnTrigger.disabled = true;
      } else {
        statusCard.dataset.state = "online";
        const extra = s.zhima_connected ? ` · 已检测到智麻 ${s.roster_total || 0} 人名单` : " · 请刷新智麻考勤页";
        statusText.textContent = `已连接 ClassCast ${ver}${extra}`;
        btnTrigger.disabled = false;
      }
      if (resp.needReload) {
        tip.textContent = "提示：请到 chrome://extensions 点击本插件“刷新”图标以激活完整后台联动，再刷新智麻页面。";
      }
    } else {
      statusCard.dataset.state = "offline";
      if (resp.needReload) {
        statusText.textContent = "插件已更新，请先在 chrome://extensions 点刷新图标";
      } else {
        statusText.textContent = "未检测到本机 ClassCast Pro 教师端（请确认已升级至 v7.44 并启动）";
      }
      btnTrigger.disabled = true;
    }
  }

  btnSave.addEventListener("click", async () => {
    const clean = sanitizeBaseUrl(inpUrl.value);
    try { localStorage.setItem(LOCAL_KEY, clean); } catch {}
    const r = await sendMsg({ type: "CC_SET_CONFIG", baseUrl: clean });
    inpUrl.value = (r && r.baseUrl) ? r.baseUrl : clean;
    tip.textContent = `已保存教师端地址：${inpUrl.value}`;
    refreshStatus();
  });

  btnTrigger.addEventListener("click", async () => {
    btnTrigger.disabled = true;
    tip.textContent = "正在向 ClassCast 发起 1 分钟课堂签到…";
    const resp = await bridgeFetch("/api/ext/trigger_checkin", "POST", {
      duration_sec: 60,
      auto_sync: true,
      auto_submit: true,
    });
    if (resp.ok && resp.data && resp.data.ok) {
      tip.textContent = "已发起 1 分钟课堂签到！学生电脑已弹出签到窗口。";
      refreshStatus();
    } else {
      tip.textContent = `发起失败：${resp.data?.error || resp.error || "连接失败"}`;
      btnTrigger.disabled = false;
    }
  });

  sendMsg({ type: "CC_GET_CONFIG" }).then((cfg) => {
    const saved = (cfg && cfg.baseUrl) || localStorage.getItem(LOCAL_KEY) || DEFAULT_BASE_URL;
    inpUrl.value = sanitizeBaseUrl(saved);
    refreshStatus();
  });
})();
