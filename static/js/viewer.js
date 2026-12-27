(function () {
  "use strict";
  const USER = window.__USER__ || {};
  const SLUG = window.__PROJECT_SLUG__;
  const viewer = new Marzipano.Viewer(document.getElementById("pano"), { controls: { mouseViewMode: "drag" } });

  let project = null;
  let currentScene = null;
  let currentMScene = null;
  let currentView = null;
  let labelsVisible = true;
  let audioPlaying = false;
  let toastTimer = null;
  let hotspotDomMap = new Map(); // hotspot.id -> dotEl
  const bgm = document.getElementById("bgmAudio");

  // Training Exam state
  let exam = null; // { scope, startSceneId, questions: [...], idx, startTs, timerHandle, locked, details: [], wrongClicks, wrongTitles }

  function toast(msg, isErr) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.className = "toast show" + (isErr ? " err" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.className = "toast"), 2400);
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function fmtTimer(sec) {
    const s = Math.max(0, Math.floor(sec));
    const m = String(Math.floor(s / 60)).padStart(2, "0");
    return `${m}:${String(s % 60).padStart(2, "0")}`;
  }
  function shuffle(arr) {
    const a = arr.slice();
    for (let i = a.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [a[i], a[j]] = [a[j], a[i]];
    }
    return a;
  }

  if (USER.role === "admin" || USER.role === "editor") {
    document.getElementById("vEditorLink").style.display = "inline-flex";
    document.getElementById("vAdminLink").style.display = "inline-flex";
  }

  function openDrawer(hs) {
    if (exam) return;
    const d = document.getElementById("infoDrawer");
    document.getElementById("drawerTitle").textContent = hs.title;
    document.getElementById("drawerAta").innerHTML = hs.ata_chapter ? `<span class="ata-badge">ATA ${esc(hs.ata_chapter)}</span>` : "";
    document.getElementById("drawerDesc").textContent = hs.description || "暂无详细文字说明";
    const img = document.getElementById("drawerImg");
    if (hs.image_path) {
      img.src = hs.image_path;
      img.style.display = "block";
    } else {
      img.style.display = "none";
    }
    d.classList.add("open");
  }
  document.getElementById("drawerClose").addEventListener("click", () => {
    document.getElementById("infoDrawer").classList.remove("open");
  });

  function clearDotFeedback() {
    hotspotDomMap.forEach((dot) => dot.classList.remove("exam-correct", "exam-wrong", "exam-answer"));
  }

  function switchScene(sceneId, focusHotspotId) {
    const sc = project.scenes.find((s) => s.id === sceneId);
    if (!sc) return;
    if (currentMScene) {
      try { viewer.destroyScene(currentMScene); } catch {}
      currentMScene = null;
    }
    hotspotDomMap.clear();
    currentScene = sc;
    document.getElementById("vSceneTitle").textContent = sc.title;
    document.getElementById("infoDrawer").classList.remove("open");
    window.location.hash = `#scene=${sc.id}`;

    document.querySelectorAll(".strip-card").forEach((c) => {
      c.classList.toggle("active", Number(c.dataset.sid) === sc.id);
    });

    const radarBtn = document.getElementById("vRadarBtn");
    const radarBox = document.getElementById("radarBox");
    if (sc.radar_image_path) {
      radarBtn.style.display = "inline-flex";
      document.getElementById("radarImg").src = sc.radar_image_path;
    } else {
      radarBtn.style.display = "none";
      radarBox.classList.remove("open");
    }

    const audioBtn = document.getElementById("vAudioBtn");
    if (sc.audio_path) {
      audioBtn.style.display = "inline-flex";
      if (bgm.getAttribute("src") !== sc.audio_path) bgm.setAttribute("src", sc.audio_path);
      if (audioPlaying) bgm.play().catch(() => {});
    } else {
      audioBtn.style.display = "none";
      bgm.pause();
    }

    const levels = (sc.levels || [512, 1024, 2048]).map((size) => ({ size, tileSize: sc.tile_size || 512 }));
    const geometry = new Marzipano.CubeGeometry(levels);
    const source = new Marzipano.ImageUrlSource((tile) => ({
      url: `/media/scenes/${sc.id}/${tile.z}/${tile.face}/${tile.y}_${tile.x}.jpg`,
    }));
    const limiter = Marzipano.RectilinearView.limit.traditional(
      sc.face_size || 2048,
      Math.max(sc.fov_max || 2.15, 1.9),
      Math.max(sc.fov_max || 2.15, 1.9)
    );
    const view = new Marzipano.RectilinearView(
      { yaw: sc.initial_yaw || 0, pitch: sc.initial_pitch || 0, fov: sc.initial_fov || 1.7 },
      limiter
    );
    const mScene = viewer.createScene({ source, geometry, view, pinFirstLevel: true });
    currentMScene = mScene;
    currentView = view;

    const container = mScene.hotspotContainer();
    (sc.hotspots || []).forEach((hs) => {
      const el = document.createElement("div");
      el.className = "vr-hs" + (hs.show_label ? "" : " hide-label");
      el.dataset.hid = String(hs.id);
      const dot = document.createElement("div");
      dot.className = "vr-hs-dot" + (hs.type === "scene" ? " scene-dot" : "");
      if (hs.style_color) dot.style.background = hs.style_color;
      const lbl = document.createElement("div");
      lbl.className = "vr-hs-label";
      lbl.textContent = hs.ata_chapter ? `[${hs.ata_chapter}] ${hs.title}` : hs.title;
      el.appendChild(dot);
      el.appendChild(lbl);
      hotspotDomMap.set(hs.id, dot);

      el.addEventListener("click", (e) => {
        e.stopPropagation();
        if (exam) {
          handleExamHotspotClick(hs, dot);
          return;
        }
        if (hs.type === "scene" && hs.target_scene_id) {
          switchScene(hs.target_scene_id);
        } else {
          openDrawer(hs);
        }
      });
      container.createHotspot(el, { yaw: hs.yaw, pitch: hs.pitch });
    });

    mScene.switchTo({ transitionDuration: 350 });
    if (exam) updateExamBar();

    if (focusHotspotId) {
      const target = (sc.hotspots || []).find((x) => x.id === focusHotspotId);
      if (target) {
        view.setYaw(target.yaw);
        view.setPitch(target.pitch);
        if (!exam && target.type === "info") openDrawer(target);
      }
    }
  }

  // ── Training Exam Mode ───────────────────────────────────────────
  function currentQuestion() {
    return exam ? exam.questions[exam.idx] : null;
  }

  function updateExamBar() {
    if (!exam) return;
    const q = currentQuestion();
    if (!q) return;
    const triesLeft = Math.max(0, 3 - exam.wrongClicks);
    document.getElementById("examProgress").textContent = `第 ${exam.idx + 1} / ${exam.questions.length} 题`;
    document.getElementById("examTries").textContent = `剩余尝试 ${triesLeft} 次`;
    const ataTxt = q.ata_chapter ? `[${q.ata_chapter}] ` : "";
    document.getElementById("examTarget").innerHTML = `请在 3D 舱内点击：<em>${esc(ataTxt + q.title)}</em>`;

    const hintEl = document.getElementById("examHint");
    const jumpBtn = document.getElementById("examJumpSceneBtn");
    if (currentScene && currentScene.id !== q.scene_id) {
      hintEl.textContent = `提示：该部件位于「${q.scene_title}」舱位`;
      hintEl.style.display = "block";
      jumpBtn.style.display = "inline-flex";
    } else {
      hintEl.style.display = "none";
      jumpBtn.style.display = "none";
    }
  }

  function revealAnswerAndPause(q, skipped) {
    exam.locked = true;
    exam.details.push({
      hotspot_id: q.id,
      scene_id: q.scene_id,
      scene_title: q.scene_title,
      title: q.title,
      ata_chapter: q.ata_chapter || "",
      correct: false,
      attempts: exam.wrongClicks + (skipped ? 0 : 0),
      wrong_clicks: exam.wrongClicks,
      wrong_titles: exam.wrongTitles.slice(),
      skipped: Boolean(skipped),
    });

    document.getElementById("examSkipBtn").style.display = "none";
    document.getElementById("examNextBtn").style.display = "inline-flex";
    const hintEl = document.getElementById("examHint");
    hintEl.textContent = `正确答案已高亮闪烁：${q.scene_title} · ${q.title}`;
    hintEl.style.display = "block";

    if (currentScene && currentScene.id !== q.scene_id) {
      switchScene(q.scene_id, q.id);
    } else if (currentView) {
      currentView.setYaw(q.yaw);
      currentView.setPitch(q.pitch);
    }
    setTimeout(() => {
      const dot = hotspotDomMap.get(q.id);
      if (dot) dot.classList.add("exam-answer");
    }, 120);
  }

  function advanceExam() {
    if (!exam) return;
    clearDotFeedback();
    exam.idx += 1;
    exam.wrongClicks = 0;
    exam.wrongTitles = [];
    exam.locked = false;
    document.getElementById("examSkipBtn").style.display = "inline-flex";
    document.getElementById("examNextBtn").style.display = "none";
    if (exam.idx >= exam.questions.length) {
      finishExam();
      return;
    }
    updateExamBar();
  }

  function handleExamHotspotClick(hs, dot) {
    if (!exam || exam.locked) return;
    if (hs.type === "scene") {
      if (hs.target_scene_id) switchScene(hs.target_scene_id);
      return;
    }
    const q = currentQuestion();
    if (!q) return;

    if (hs.id === q.id) {
      exam.locked = true;
      dot.classList.add("exam-correct");
      exam.details.push({
        hotspot_id: q.id,
        scene_id: q.scene_id,
        scene_title: q.scene_title,
        title: q.title,
        ata_chapter: q.ata_chapter || "",
        correct: true,
        attempts: exam.wrongClicks + 1,
        wrong_clicks: exam.wrongClicks,
        wrong_titles: exam.wrongTitles.slice(),
        skipped: false,
      });
      toast(`回答正确：${q.title}`);
      setTimeout(advanceExam, 950);
    } else {
      exam.wrongClicks += 1;
      exam.wrongTitles.push(hs.title);
      dot.classList.add("exam-wrong");
      setTimeout(() => dot.classList.remove("exam-wrong"), 1100);
      if (exam.wrongClicks >= 3) {
        toast(`已达 3 次上限，正确答案是「${q.title}」`, true);
        updateExamBar();
        revealAnswerAndPause(q, false);
      } else {
        toast(`点错了，这是「${hs.title}」，剩余 ${3 - exam.wrongClicks} 次机会`, true);
        updateExamBar();
      }
    }
  }

  function stopExam() {
    if (exam && exam.timerHandle) clearInterval(exam.timerHandle);
    exam = null;
    document.body.classList.remove("exam-mode");
    document.getElementById("examBar").classList.remove("open");
    document.getElementById("examSkipBtn").style.display = "inline-flex";
    document.getElementById("examNextBtn").style.display = "none";
    clearDotFeedback();
  }

  async function finishExam() {
    const durationSec = Math.round((Date.now() - exam.startTs) / 1000);
    const payload = {
      project_id: project.id,
      scene_id: exam.scope === "scene" ? exam.startSceneId : null,
      scope: exam.scope,
      duration_sec: durationSec,
      details: exam.details,
    };
    stopExam();

    let attempt = {
      score: Math.round(1000 * payload.details.filter((d) => d.correct).length / Math.max(1, payload.details.length)) / 10,
      correct_count: payload.details.filter((d) => d.correct).length,
      total_questions: payload.details.length,
      wrong_clicks: payload.details.reduce((s, d) => s + (d.wrong_clicks || 0), 0),
      duration_sec: durationSec,
      details: payload.details,
    };
    try {
      const r = await fetch("/api/exams/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (r.ok) {
        const res = await r.json();
        attempt = res.attempt;
      }
    } catch {}

    const rows = (attempt.details || []).map((d, i) => `
      <div class="exam-detail-row">
        <div class="exam-detail-meta">
          <strong>${i + 1}. ${d.ata_chapter ? `[${esc(d.ata_chapter)}] ` : ""}${esc(d.title)}</strong>
          <small>${esc(d.scene_title)} · ${d.correct ? "一次或重试答对" : (d.skipped ? "已跳过" : "超过 3 次未找到")}${d.wrong_titles && d.wrong_titles.length ? ` · 误点: ${esc(d.wrong_titles.join("、"))}` : ""}</small>
        </div>
        <div style="display:flex;align-items:center;gap:6px;">
          <span class="pill ${d.correct ? "pill-on" : "pill-off"}">${d.correct ? "正确" : "待复习"}</span>
          <button class="btn btn-xs" data-review-sid="${d.scene_id}" data-review-hid="${d.hotspot_id}">定位</button>
        </div>
      </div>
    `).join("");

    document.getElementById("examResultBody").innerHTML = `
      <div class="score-big">${attempt.score} 分</div>
      <div class="score-sub">答对 ${attempt.correct_count} / ${attempt.total_questions} 题 · 误点 ${attempt.wrong_clicks} 次 · 用时 ${fmtTimer(attempt.duration_sec)}（已存档）</div>
      <div class="exam-detail-list">${rows}</div>
    `;
    document.getElementById("examResultModal").classList.add("open");
  }

  document.getElementById("vExamBtn").addEventListener("click", () => {
    if (exam) {
      if (confirm("当前正在考核中，确认退出？")) stopExam();
      return;
    }
    document.getElementById("examSetupModal").classList.add("open");
  });
  document.getElementById("examSetupClose").addEventListener("click", () => document.getElementById("examSetupModal").classList.remove("open"));
  document.getElementById("examSetupCancel").addEventListener("click", () => document.getElementById("examSetupModal").classList.remove("open"));
  document.getElementById("examStartBtn").addEventListener("click", () => {
    if (!project || !currentScene) return;
    const scope = document.getElementById("examScope").value;
    const countRaw = document.getElementById("examCount").value;
    let pool = [];
    const targetScenes = scope === "project" ? project.scenes : [currentScene];
    for (const sc of targetScenes) {
      for (const hs of sc.hotspots || []) {
        if (hs.type === "info") {
          pool.push({ ...hs, scene_id: sc.id, scene_title: sc.title });
        }
      }
    }
    if (!pool.length) {
      toast("所选范围内没有可考核的部件标注", true);
      return;
    }
    pool = shuffle(pool);
    const limit = countRaw === "all" ? pool.length : Math.min(pool.length, Number(countRaw));
    const questions = pool.slice(0, limit);

    document.getElementById("examSetupModal").classList.remove("open");
    document.getElementById("infoDrawer").classList.remove("open");
    document.body.classList.add("exam-mode");
    document.getElementById("examBar").classList.add("open");

    exam = {
      scope,
      startSceneId: currentScene.id,
      questions,
      idx: 0,
      startTs: Date.now(),
      locked: false,
      wrongClicks: 0,
      wrongTitles: [],
      details: [],
      timerHandle: setInterval(() => {
        if (exam) document.getElementById("examTimer").textContent = "用时 " + fmtTimer((Date.now() - exam.startTs) / 1000);
      }, 500),
    };
    document.getElementById("examTimer").textContent = "用时 00:00";
    document.getElementById("examSkipBtn").style.display = "inline-flex";
    document.getElementById("examNextBtn").style.display = "none";
    updateExamBar();
  });

  document.getElementById("examJumpSceneBtn").addEventListener("click", () => {
    const q = currentQuestion();
    if (q) switchScene(q.scene_id);
  });
  document.getElementById("examSkipBtn").addEventListener("click", () => {
    const q = currentQuestion();
    if (q && !exam.locked) revealAnswerAndPause(q, true);
  });
  document.getElementById("examNextBtn").addEventListener("click", advanceExam);
  document.getElementById("examQuitBtn").addEventListener("click", () => {
    stopExam();
    toast("已退出实训考核");
  });

  document.getElementById("examResultBody").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-review-sid]");
    if (!btn) return;
    document.getElementById("examResultModal").classList.remove("open");
    const sid = Number(btn.dataset.reviewSid);
    const hid = Number(btn.dataset.reviewHid);
    if (currentScene && currentScene.id === sid) {
      const target = currentScene.hotspots.find((x) => x.id === hid);
      if (target) {
        currentView.setYaw(target.yaw);
        currentView.setPitch(target.pitch);
        openDrawer(target);
      }
    } else {
      switchScene(sid, hid);
    }
  });
  document.getElementById("examResultClose").addEventListener("click", () => document.getElementById("examResultModal").classList.remove("open"));
  document.getElementById("examResultOk").addEventListener("click", () => document.getElementById("examResultModal").classList.remove("open"));
  document.getElementById("examRetryBtn").addEventListener("click", () => {
    document.getElementById("examResultModal").classList.remove("open");
    document.getElementById("examSetupModal").classList.add("open");
  });

  // Regular Viewer Controls
  document.getElementById("vLabelsBtn").addEventListener("click", (e) => {
    labelsVisible = !labelsVisible;
    document.body.classList.toggle("labels-off", !labelsVisible);
    e.target.textContent = labelsVisible ? "隐藏标签" : "显示标签";
  });
  document.getElementById("vRadarBtn").addEventListener("click", () => {
    document.getElementById("radarBox").classList.toggle("open");
  });
  document.getElementById("radarClose").addEventListener("click", () => {
    document.getElementById("radarBox").classList.remove("open");
  });
  document.getElementById("vAudioBtn").addEventListener("click", (e) => {
    if (bgm.paused) {
      bgm.play().then(() => { audioPlaying = true; e.target.textContent = "音乐开"; }).catch(() => {});
    } else {
      bgm.pause();
      audioPlaying = false;
      e.target.textContent = "静音";
    }
  });
  document.getElementById("vFullscreenBtn").addEventListener("click", () => {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen?.();
    else document.exitFullscreen?.();
  });
  document.getElementById("vLogoutBtn").addEventListener("click", () => {
    fetch("/api/auth/logout", { method: "POST" }).finally(() => location.replace("/login"));
  });

  // Global component search
  const searchInput = document.getElementById("searchInput");
  const searchDropdown = document.getElementById("searchDropdown");
  searchInput.addEventListener("input", () => {
    if (!project || exam) return;
    const kw = searchInput.value.trim().toLowerCase();
    if (!kw) { searchDropdown.classList.remove("open"); return; }
    const matches = [];
    for (const sc of project.scenes) {
      for (const hs of sc.hotspots || []) {
        if (hs.type !== "info") continue;
        if (`${hs.title} ${hs.ata_chapter || ""} ${hs.description || ""}`.toLowerCase().includes(kw)) {
          matches.push({ sc, hs });
        }
        if (matches.length >= 25) break;
      }
    }
    searchDropdown.innerHTML = matches.length
      ? matches.map(({ sc, hs }) => `<div class="search-opt" data-sid="${sc.id}" data-hid="${hs.id}">${hs.ata_chapter ? `[${esc(hs.ata_chapter)}] ` : ""}${esc(hs.title)}<small>${esc(sc.title)}</small></div>`).join("")
      : `<div class="search-opt" style="color:var(--muted);">无匹配部件</div>`;
    searchDropdown.classList.add("open");
  });
  searchDropdown.addEventListener("click", (e) => {
    const opt = e.target.closest(".search-opt[data-sid]");
    if (!opt) return;
    searchDropdown.classList.remove("open");
    searchInput.value = "";
    const sid = Number(opt.dataset.sid);
    const hid = Number(opt.dataset.hid);
    if (currentScene && currentScene.id === sid) {
      const target = currentScene.hotspots.find((x) => x.id === hid);
      if (target) { currentView.setYaw(target.yaw); currentView.setPitch(target.pitch); openDrawer(target); }
    } else {
      switchScene(sid, hid);
    }
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".viewer-search")) searchDropdown.classList.remove("open");
  });

  // Boot
  (async function init() {
    const resp = await fetch(`/api/projects/${encodeURIComponent(SLUG)}`);
    if (!resp.ok) { document.getElementById("vProjTitle").textContent = "项目不存在"; return; }
    const data = await resp.json();
    project = data.project;
    document.title = project.title + " · 3D VR 全景";
    document.getElementById("vProjTitle").textContent = project.title;

    const strip = document.getElementById("sceneStrip");
    strip.innerHTML = project.scenes.map((sc) => `
      <div class="strip-card" data-sid="${sc.id}">
        <img src="${esc(sc.thumb_path)}" alt="${esc(sc.title)}">
        <span>${esc(sc.title)}</span>
      </div>
    `).join("");
    strip.addEventListener("click", (e) => {
      const card = e.target.closest(".strip-card");
      if (card) switchScene(Number(card.dataset.sid));
    });

    if (project.scenes.length) {
      const m = /scene=(\d+)/.exec(window.location.hash || "");
      const hashSid = m ? Number(m[1]) : null;
      const startId = project.scenes.some((s) => s.id === hashSid)
        ? hashSid
        : (project.default_scene_id || project.scenes[0].id);
      switchScene(startId);
    }
  })();
})();
