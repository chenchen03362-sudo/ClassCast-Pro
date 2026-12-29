(() => {
  "use strict";

  const statusCard = document.getElementById("cc-status-card");
  const statusText = document.getElementById("cc-status-text");
  const btnTrigger = document.getElementById("btn-trigger");
  const inpUrl = document.getElementById("inp-url");
  const btnSave = document.getElementById("btn-save");
  const tip = document.getElementById("cc-tip");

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

  async function refreshStatus() {
    const resp = await sendMsg({ type: "CC_BRIDGE_FETCH", path: "/api/ext/checkin_bridge", method: "GET" });
    if (resp.ok && resp.data && resp.data.ok) {
      const s = resp.data.session || {};
      const ver = resp.data.teacher_version || "";
      if (s.active) {
        statusCard.dataset.state = "active";
        statusText.textContent = `ClassCast ${ver} 正在签到（剩余 ${s.remaining_sec || 0} 秒 · 已签 ${s.signed_count || 0} 人）`;
        btnTrigger.disabled = true;
      } else {
        statusCard.dataset.state = "online";
        const extra = s.zhima_connected ? ` · 已检测到智麻 ${s.roster_total || 0} 人名单` : " · 请打开智麻首页";
        statusText.textContent = `已连接 ClassCast ${ver}${extra}`;
        btnTrigger.disabled = false;
      }
    } else {
      statusCard.dataset.state = "offline";
      statusText.textContent = "未检测到本机 ClassCast Pro 教师端（请先启动教师端）";
      btnTrigger.disabled = true;
    }
  }

  btnSave.addEventListener("click", async () => {
    const r = await sendMsg({ type: "CC_SET_CONFIG", baseUrl: inpUrl.value });
    if (r.ok && r.baseUrl) {
      inpUrl.value = r.baseUrl;
      tip.textContent = `已保存教师端地址：${r.baseUrl}`;
      refreshStatus();
    }
  });

  btnTrigger.addEventListener("click", async () => {
    btnTrigger.disabled = true;
    tip.textContent = "正在向 ClassCast 发起 1 分钟课堂签到…";
    const resp = await sendMsg({
      type: "CC_BRIDGE_FETCH",
      path: "/api/ext/trigger_checkin",
      method: "POST",
      body: { duration_sec: 60, auto_sync: true, auto_submit: true },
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
    if (cfg && cfg.baseUrl) inpUrl.value = cfg.baseUrl;
    refreshStatus();
  });
})();
