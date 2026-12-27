(function () {
  "use strict";
  const USER = window.__USER__ || {};
  const isAdmin = USER.role === "admin";
  let toastTimer = null;
  let importPollTimer = null;
  let cachedAttempts = [];

  function toast(msg, isErr) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.className = "toast show" + (isErr ? " err" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.className = "toast"), 3000);
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function fmtBytes(n) {
    if (!n) return "0 B";
    const u = ["B", "KB", "MB", "GB"];
    const i = Math.floor(Math.log(n) / Math.log(1024));
    return (n / Math.pow(1024, i)).toFixed(i >= 2 ? 1 : 0) + " " + u[i];
  }
  function fmtTime(ts) {
    return ts ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false }) : "-";
  }
  function fmtDur(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    return m > 0 ? `${m}分${s % 60}秒` : `${s}秒`;
  }
  async function api(url, opts) {
    const r = await fetch(url, opts);
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
    return data;
  }

  document.getElementById("userLabel").textContent = `${USER.display_name || USER.username} (${USER.role})`;
  if (!isAdmin) {
    document.getElementById("usersTabBtn").style.display = "none";
    document.getElementById("logsTabBtn").style.display = "none";
  }

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
      if (btn.dataset.tab === "exams") loadExams();
    });
  });

  async function loadOverview() {
    try {
      const data = await api("/api/admin/overview");
      const s = data.stats || {};
      const st = data.storage || {};
      const es = data.exam_stats || { count: 0, avg_score: 0 };

      document.getElementById("statProjects").textContent = s.projects ?? 0;
      document.getElementById("statScenesSub").textContent = `共 ${s.scenes ?? 0} 个场景`;
      document.getElementById("statHotspots").textContent = s.hotspots ?? 0;
      document.getElementById("statExams").textContent = es.count ?? 0;
      document.getElementById("statExamAvg").textContent = es.count ? `平均分 ${es.avg_score} 分` : "暂无考核记录";
      document.getElementById("statStorage").textContent = fmtBytes(st.total_bytes || 0);
      document.getElementById("statFiles").textContent = (st.file_count || 0).toLocaleString() + " 个文件";

      const projects = data.projects || [];
      const filterSel = document.getElementById("examProjectFilter");
      const prevVal = filterSel.value;
      filterSel.innerHTML = `<option value="">全部项目</option>` + projects.map((p) => `<option value="${p.id}">${esc(p.title)}</option>`).join("");
      filterSel.value = prevVal;

      const grid = document.getElementById("projGrid");
      if (!projects.length) {
        grid.innerHTML = `<div class="panel" style="grid-column:1/-1;text-align:center;color:var(--muted);">暂无项目，点击右上角「+ 新建项目」或「导入 720云作品」开始。</div>`;
      } else {
        grid.innerHTML = projects.map((p) => `
          <div class="proj-card">
            <div class="proj-cover">
              ${p.cover_path ? `<img src="${esc(p.cover_path)}" alt="${esc(p.title)}">` : `<span>暂无封面</span>`}
              <span class="proj-tag">${esc(p.slug)}</span>
            </div>
            <div class="proj-body">
              <div class="proj-title">${esc(p.title)}</div>
              <div class="proj-desc">${esc(p.description || "暂无简介")}</div>
              <div class="proj-meta">
                <span>${p.scene_count || 0} 个场景</span>
                <span>${p.hotspot_count || 0} 个热点</span>
              </div>
              <div class="proj-actions">
                <a class="btn btn-sm btn-primary" href="/editor/${encodeURIComponent(p.slug)}">3D 编辑</a>
                <a class="btn btn-sm" href="/viewer/${encodeURIComponent(p.slug)}" target="_blank">预览</a>
                <button class="btn btn-sm" data-act="edit-proj" data-id="${p.id}" data-title="${esc(p.title)}" data-desc="${esc(p.description)}">设置</button>
                <button class="btn btn-sm btn-danger" data-act="del-proj" data-id="${p.id}" data-title="${esc(p.title)}">删除</button>
              </div>
            </div>
          </div>
        `).join("");
      }

      // Recent import jobs
      const jobs = data.import_jobs || [];
      const impPanel = document.getElementById("recentImportsPanel");
      if (jobs.length) {
        impPanel.style.display = "block";
        document.getElementById("importsBody").innerHTML = jobs.map((j) => {
          const stClass = j.status === "done" ? "pill-on" : j.status === "failed" ? "pill-off" : "pill-editor";
          const stLabel = j.status === "done" ? "完成" : j.status === "failed" ? "失败" : j.status === "running" ? "进行中" : "排队";
          return `<tr>
            <td>${esc(fmtTime(j.created_at))}</td>
            <td class="detail-col" title="${esc(j.url)}">${esc(j.url)}</td>
            <td>${j.quality === "hd" ? "超清" : "极速"}</td>
            <td><span class="pill ${stClass}">${stLabel}</span></td>
            <td>${j.progress}% (${j.done_scenes}/${j.total_scenes})</td>
            <td class="detail-col">${esc(j.error_msg || j.stage_text)}</td>
          </tr>`;
        }).join("");
      } else {
        impPanel.style.display = "none";
      }

      if (isAdmin) {
        document.getElementById("usersBody").innerHTML = (data.users || []).map((u) => {
          const self = u.id === USER.id;
          return `<tr>
            <td>${u.id}</td>
            <td>${esc(u.username)}${self ? ' <span style="color:var(--accent);font-size:11px;">(当前)</span>' : ""}</td>
            <td>${esc(u.display_name)}</td>
            <td><span class="pill pill-${esc(u.role)}">${esc(u.role)}</span></td>
            <td><span class="pill ${u.is_active ? "pill-on" : "pill-off"}">${u.is_active ? "启用" : "停用"}</span></td>
            <td>${esc(fmtTime(u.last_login_at))}</td>
            <td style="display:flex;gap:6px;">
              <button class="btn btn-xs" data-uact="pwd" data-id="${u.id}" data-name="${esc(u.username)}">改密</button>
              ${self ? "" : `<button class="btn btn-xs" data-uact="toggle" data-id="${u.id}" data-active="${u.is_active ? 0 : 1}">${u.is_active ? "停用" : "启用"}</button>`}
              ${self ? "" : `<button class="btn btn-xs btn-danger" data-uact="del" data-id="${u.id}" data-name="${esc(u.username)}">删除</button>`}
            </td>
          </tr>`;
        }).join("");

        document.getElementById("logsBody").innerHTML = (data.logs || []).map((l) => `
          <tr>
            <td>${esc(fmtTime(l.created_at))}</td>
            <td>${esc(l.username)}</td>
            <td>${esc(l.action)}</td>
            <td>${esc(l.ip)}</td>
            <td class="detail-col" title="${esc(l.detail)}">${esc(l.detail)}</td>
          </tr>
        `).join("");
      }
    } catch (e) {
      toast("加载失败: " + e.message, true);
    }
  }

  async function loadExams() {
    const pid = document.getElementById("examProjectFilter").value;
    const qs = pid ? `?project_id=${encodeURIComponent(pid)}` : "";
    document.getElementById("exportCsvBtn").href = "/api/exams/export.csv" + qs;
    try {
      const data = await api("/api/exams/attempts" + qs);
      cachedAttempts = data.attempts || [];
      const tbody = document.getElementById("examsBody");
      if (!cachedAttempts.length) {
        tbody.innerHTML = `<tr><td colspan="10" style="color:var(--muted);text-align:center;">暂无考核记录，学员可在浏览端点击「实训考核」开始测评。</td></tr>`;
        return;
      }
      tbody.innerHTML = cachedAttempts.map((a, idx) => `
        <tr>
          <td>${esc(fmtTime(a.created_at))}</td>
          <td>${esc(a.display_name)} (${esc(a.username)})</td>
          <td>${esc(a.project_title || "-")}</td>
          <td>${a.scope === "project" ? "全项目" : "单场景"}</td>
          <td>${esc(a.scene_title || "-")}</td>
          <td>${a.correct_count} / ${a.total_questions}</td>
          <td>${a.wrong_clicks}</td>
          <td><span class="pill ${a.score >= 80 ? "pill-on" : a.score >= 60 ? "pill-editor" : "pill-off"}">${a.score} 分</span></td>
          <td>${fmtDur(a.duration_sec)}</td>
          <td style="display:flex;gap:6px;">
            <button class="btn btn-xs" data-exdetail="${idx}">明细</button>
            ${isAdmin ? `<button class="btn btn-xs btn-danger" data-exdel="${a.id}">删</button>` : ""}
          </td>
        </tr>
      `).join("");
    } catch (e) {
      toast("加载成绩单失败: " + e.message, true);
    }
  }

  document.getElementById("examProjectFilter").addEventListener("change", loadExams);
  document.getElementById("examsBody").addEventListener("click", async (e) => {
    const db = e.target.closest("button[data-exdetail]");
    if (db) {
      const a = cachedAttempts[Number(db.dataset.exdetail)];
      if (!a) return;
      document.getElementById("examDetailTitle").textContent = `${a.display_name} · ${a.score} 分考核明细`;
      const rows = (a.details || []).map((d, i) => `
        <div class="exam-detail-row">
          <div class="exam-detail-meta">
            <strong>${i + 1}. ${d.ata_chapter ? `[${esc(d.ata_chapter)}] ` : ""}${esc(d.title)}</strong>
            <small>${esc(d.scene_title || "")} · 尝试 ${d.attempts} 次${d.wrong_titles && d.wrong_titles.length ? ` · 误选: ${esc(d.wrong_titles.join("、"))}` : ""}</small>
          </div>
          <span class="pill ${d.correct ? "pill-on" : "pill-off"}">${d.correct ? "正确" : (d.skipped ? "跳过" : "错误")}</span>
        </div>
      `).join("");
      document.getElementById("examDetailBody").innerHTML = `
        <div class="score-big">${a.score}</div>
        <div class="score-sub">${a.correct_count} / ${a.total_questions} 题正确 · 误点 ${a.wrong_clicks} 次 · 耗时 ${fmtDur(a.duration_sec)}</div>
        <div class="exam-detail-list">${rows}</div>
      `;
      document.getElementById("examDetailModal").classList.add("open");
      return;
    }
    const delb = e.target.closest("button[data-exdel]");
    if (delb) {
      if (!confirm("确认删除该条考核记录？")) return;
      try {
        await api(`/api/exams/attempts/${delb.dataset.exdel}`, { method: "DELETE" });
        toast("记录已删除");
        loadExams();
        loadOverview();
      } catch (err) {
        toast(err.message, true);
      }
    }
  });
  document.getElementById("examDetailClose").addEventListener("click", () => document.getElementById("examDetailModal").classList.remove("open"));
  document.getElementById("examDetailOk").addEventListener("click", () => document.getElementById("examDetailModal").classList.remove("open"));

  // Project Modal
  const modal = document.getElementById("projModal");
  function openProjModal(proj) {
    document.getElementById("projId").value = proj ? proj.id : "";
    document.getElementById("projTitle").value = proj ? proj.title : "";
    document.getElementById("projDesc").value = proj ? proj.desc : "";
    document.getElementById("projSlug").value = "";
    document.getElementById("projSlugWrap").style.display = proj ? "none" : "block";
    document.getElementById("projModalTitle").textContent = proj ? "修改项目信息" : "新建全景项目";
    modal.classList.add("open");
  }
  function closeProjModal() { modal.classList.remove("open"); }
  document.getElementById("newProjectBtn").addEventListener("click", () => openProjModal(null));
  document.getElementById("projModalClose").addEventListener("click", closeProjModal);
  document.getElementById("projCancelBtn").addEventListener("click", closeProjModal);

  document.getElementById("projForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("projId").value;
    const payload = {
      title: document.getElementById("projTitle").value.trim(),
      slug: document.getElementById("projSlug").value.trim(),
      description: document.getElementById("projDesc").value.trim(),
    };
    try {
      if (id) {
        await api("/api/projects/" + id, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
        toast("项目信息已更新");
      } else {
        const res = await api("/api/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
        toast("已创建项目: " + res.project.title);
      }
      closeProjModal();
      loadOverview();
    } catch (err) {
      toast(err.message, true);
    }
  });

  document.getElementById("projGrid").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const act = btn.dataset.act;
    const id = btn.dataset.id;
    if (act === "edit-proj") {
      openProjModal({ id, title: btn.dataset.title, desc: btn.dataset.desc });
    } else if (act === "del-proj") {
      if (!confirm(`确认删除项目 "${btn.dataset.title}" 及其全部场景与瓦片？此操作不可恢复。`)) return;
      try {
        await api("/api/projects/" + id, { method: "DELETE" });
        toast("项目已删除");
        loadOverview();
      } catch (err) {
        toast(err.message, true);
      }
    }
  });

  // 720yun Importer Modal
  const impModal = document.getElementById("importModal");
  const impSubmit = document.getElementById("importSubmit");
  const impWrap = document.getElementById("impProgressWrap");
  const impFill = document.getElementById("impProgressFill");
  const impStage = document.getElementById("impStageText");
  const impPct = document.getElementById("impPercent");
  const impActions = document.getElementById("impResultActions");

  function openImportModal() {
    impWrap.style.display = "none";
    impActions.style.display = "none";
    impActions.innerHTML = "";
    impFill.style.width = "0%";
    impSubmit.disabled = false;
    impSubmit.textContent = "开始导入并切片";
    impModal.classList.add("open");
  }
  function closeImportModal() {
    clearTimeout(importPollTimer);
    impModal.classList.remove("open");
  }
  document.getElementById("openImportBtn").addEventListener("click", openImportModal);
  document.getElementById("importClose").addEventListener("click", closeImportModal);
  document.getElementById("importCancel").addEventListener("click", closeImportModal);

  async function pollImportJob(jobId) {
    try {
      const res = await api(`/api/import/jobs/${encodeURIComponent(jobId)}`);
      const j = res.job;
      impFill.style.width = `${j.progress || 0}%`;
      impPct.textContent = `${j.progress || 0}%`;
      impStage.textContent = j.error_msg ? `失败：${j.error_msg}` : j.stage_text;

      if (j.status === "done") {
        impSubmit.disabled = false;
        impSubmit.textContent = "再次导入";
        impActions.style.display = "flex";
        impActions.innerHTML = `
          <a class="btn btn-sm btn-primary" href="/editor/${encodeURIComponent(j.project_slug)}">进入 3D 编辑器</a>
          <a class="btn btn-sm" href="/viewer/${encodeURIComponent(j.project_slug)}" target="_blank">预览浏览端</a>
        `;
        toast("720yun 作品导入完成！");
        loadOverview();
        return;
      }
      if (j.status === "failed") {
        impSubmit.disabled = false;
        impSubmit.textContent = "重试导入";
        toast("导入失败: " + (j.error_msg || "未知错误"), true);
        loadOverview();
        return;
      }
      importPollTimer = setTimeout(() => pollImportJob(jobId), 1200);
    } catch (e) {
      importPollTimer = setTimeout(() => pollImportJob(jobId), 2000);
    }
  }

  document.getElementById("importForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    clearTimeout(importPollTimer);
    impWrap.style.display = "block";
    impActions.style.display = "none";
    impFill.style.width = "3%";
    impPct.textContent = "3%";
    impStage.textContent = "正在提交任务...";
    impSubmit.disabled = true;
    impSubmit.textContent = "导入中...";
    try {
      const res = await api("/api/import/720yun", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: document.getElementById("impUrl").value.trim(),
          title: document.getElementById("impTitle").value.trim(),
          quality: document.getElementById("impQuality").value,
        }),
      });
      pollImportJob(res.job.id);
    } catch (err) {
      impSubmit.disabled = false;
      impSubmit.textContent = "开始导入并切片";
      impStage.textContent = "提交失败：" + err.message;
      toast(err.message, true);
    }
  });

  // User CRUD
  document.getElementById("createUserForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/admin/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: document.getElementById("uName").value.trim(),
          display_name: document.getElementById("uDisplay").value.trim(),
          role: document.getElementById("uRole").value,
          password: document.getElementById("uPwd").value,
        }),
      });
      e.target.reset();
      toast("账户已创建");
      loadOverview();
    } catch (err) {
      toast(err.message, true);
    }
  });

  document.getElementById("usersBody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-uact]");
    if (!btn) return;
    const act = btn.dataset.uact;
    const id = btn.dataset.id;
    try {
      if (act === "pwd") {
        const pwd = prompt(`输入 "${btn.dataset.name}" 的新密码（至少 4 位）：`);
        if (!pwd) return;
        await api(`/api/admin/users/${id}/password`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: pwd }),
        });
        toast("密码已更新");
      } else if (act === "toggle") {
        await api(`/api/admin/users/${id}/toggle`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ is_active: btn.dataset.active === "1" }),
        });
        toast("状态已更新");
        loadOverview();
      } else if (act === "del") {
        if (!confirm(`确认删除账户 "${btn.dataset.name}"？`)) return;
        await api(`/api/admin/users/${id}`, { method: "DELETE" });
        toast("账户已删除");
        loadOverview();
      }
    } catch (err) {
      toast(err.message, true);
    }
  });

  document.getElementById("refreshBtn").addEventListener("click", () => {
    loadOverview();
    if (document.getElementById("tab-exams").classList.contains("active")) loadExams();
  });
  document.getElementById("logoutBtn").addEventListener("click", () => {
    fetch("/api/auth/logout", { method: "POST" }).finally(() => location.replace("/login"));
  });

  loadOverview();
})();
