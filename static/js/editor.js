(function () {
  "use strict";
  const SLUG = window.__PROJECT_SLUG__;
  const stageWrap = document.getElementById("stageWrap");
  const panoEl = document.getElementById("pano");
  const modeBanner = document.getElementById("modeBanner");
  const stageHud = document.getElementById("stageHud");
  const rightTitle = document.getElementById("rightTitle");
  const rightBody = document.getElementById("rightBody");
  const deselectBtn = document.getElementById("deselectBtn");

  const viewer = new Marzipano.Viewer(panoEl, { controls: { mouseViewMode: "drag" } });

  let project = null;
  let currentSceneData = null;
  let currentMScene = null;
  let currentView = null;
  let mode = "browse"; // browse | add-info | add-scene
  let selectedHotspotId = null;
  let labelsVisible = true;
  let hotspotElements = new Map(); // id -> { hotspot, el }
  let dragging = null;
  let toastTimer = null;
  let pointerDownAt = null;

  function toast(msg, isErr) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.className = "toast show" + (isErr ? " err" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.className = "toast"), 2600);
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function rad2deg(r) { return (r * 180 / Math.PI).toFixed(1); }
  async function api(url, opts) {
    const r = await fetch(url, opts);
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
    return d;
  }

  function setMode(nextMode) {
    mode = nextMode;
    stageWrap.classList.remove("mode-add-info", "mode-add-scene");
    document.querySelectorAll("[data-mode]").forEach((b) => b.classList.toggle("btn-active", b.dataset.mode === mode));
    if (mode === "add-info") {
      stageWrap.classList.add("mode-add-info");
      modeBanner.textContent = "在 3D 画面任意部件上点击一下，即刻添加部件标注";
      modeBanner.classList.add("show");
    } else if (mode === "add-scene") {
      stageWrap.classList.add("mode-add-scene");
      modeBanner.textContent = "在 3D 画面点击目标位置，即刻添加场景跳转箭头";
      modeBanner.classList.add("show");
    } else {
      modeBanner.classList.remove("show");
    }
  }
  document.querySelectorAll("[data-mode]").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));

  document.getElementById("toggleLabelsBtn").addEventListener("click", (e) => {
    labelsVisible = !labelsVisible;
    document.body.classList.toggle("labels-off", !labelsVisible);
    e.target.textContent = labelsVisible ? "隐藏标签" : "显示标签";
  });

  function updateHud() {
    if (!currentView || !currentSceneData) return;
    const cnt = (currentSceneData.hotspots || []).length;
    stageHud.textContent =
      `Yaw: ${rad2deg(currentView.yaw())}° | Pitch: ${rad2deg(currentView.pitch())}° | FOV: ${rad2deg(currentView.fov())}° | 热点数: ${cnt}`;
  }

  function buildMarzipanoScene(sc) {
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
    return { mScene, view };
  }

  function createHotspotDom(hs) {
    const el = document.createElement("div");
    el.className = "vr-hs" + (hs.show_label ? "" : " hide-label") + (hs.id === selectedHotspotId ? " selected" : "");
    el.dataset.hid = String(hs.id);

    const dot = document.createElement("div");
    dot.className = "vr-hs-dot" + (hs.type === "scene" ? " scene-dot" : "");
    if (hs.style_color) dot.style.background = hs.style_color;

    const label = document.createElement("div");
    label.className = "vr-hs-label";
    label.textContent = hs.ata_chapter ? `[${hs.ata_chapter}] ${hs.title}` : hs.title;

    el.appendChild(dot);
    el.appendChild(label);

    // Drag to reposition OR click to select
    el.addEventListener("pointerdown", (e) => {
      if (mode !== "browse") return;
      e.stopPropagation();
      e.preventDefault();
      dragging = {
        hs,
        el,
        pointerId: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        moved: false,
      };
      try { el.setPointerCapture(e.pointerId); } catch {}
      viewer.controls().disable();
    });

    el.addEventListener("pointermove", (e) => {
      if (!dragging || dragging.hs.id !== hs.id) return;
      e.stopPropagation();
      const dx = e.clientX - dragging.startX;
      const dy = e.clientY - dragging.startY;
      if (Math.hypot(dx, dy) > 4) dragging.moved = true;
      if (!dragging.moved) return;
      const rect = panoEl.getBoundingClientRect();
      const coords = currentView.screenToCoordinates({ x: e.clientX - rect.left, y: e.clientY - rect.top });
      if (coords) {
        dragging.lastCoords = coords;
        const entry = hotspotElements.get(hs.id);
        if (entry) entry.hotspot.setPosition(coords);
      }
    });

    el.addEventListener("pointerup", async (e) => {
      if (!dragging || dragging.hs.id !== hs.id) return;
      e.stopPropagation();
      const d = dragging;
      dragging = null;
      viewer.controls().enable();
      try { el.releasePointerCapture(e.pointerId); } catch {}

      if (d.moved && d.lastCoords) {
        try {
          const res = await api(`/api/hotspots/${hs.id}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ yaw: d.lastCoords.yaw, pitch: d.lastCoords.pitch }),
          });
          Object.assign(hs, res.hotspot);
          if (selectedHotspotId === hs.id) {
            const yi = document.getElementById("hsYaw");
            const pi = document.getElementById("hsPitch");
            if (yi) yi.textContent = rad2deg(hs.yaw) + "°";
            if (pi) pi.textContent = rad2deg(hs.pitch) + "°";
          }
          toast(`已保存位置: ${hs.title}`);
        } catch (err) {
          toast("保存坐标失败: " + err.message, true);
        }
      } else {
        selectHotspot(hs.id);
      }
    });

    return el;
  }

  function renderHotspotsForScene(sc) {
    hotspotElements.clear();
    const container = currentMScene.hotspotContainer();
    (sc.hotspots || []).forEach((hs) => {
      const el = createHotspotDom(hs);
      const mh = container.createHotspot(el, { yaw: hs.yaw, pitch: hs.pitch });
      hotspotElements.set(hs.id, { hotspot: mh, el, data: hs });
    });
  }

  function renderSceneList() {
    const box = document.getElementById("sceneList");
    box.innerHTML = project.scenes.map((sc) => {
      const isActive = currentSceneData && sc.id === currentSceneData.id;
      const isDef = project.default_scene_id === sc.id;
      return `
        <div class="scene-item ${isActive ? "active" : ""}" data-sid="${sc.id}">
          <div class="scene-thumb">${sc.thumb_path ? `<img src="${esc(sc.thumb_path)}?v=${Date.now()%10000}" alt="">` : ""}</div>
          <div class="scene-info">
            <div class="scene-name">${esc(sc.title)}</div>
            <div class="scene-sub"><span>${(sc.hotspots || []).length} 热点</span>${isDef ? '<span class="pill pill-on" style="padding:0 5px;font-size:10px;">默认</span>' : ""}</div>
            <div class="scene-ops">
              <button class="btn btn-xs" data-sact="rename" data-sid="${sc.id}">改名</button>
              ${isDef ? "" : `<button class="btn btn-xs" data-sact="default" data-sid="${sc.id}">设为默认</button>`}
              <button class="btn btn-xs btn-danger" data-sact="del" data-sid="${sc.id}">删</button>
            </div>
          </div>
        </div>
      `;
    }).join("");
  }

  function renderRightPanel() {
    if (!currentSceneData) {
      rightBody.innerHTML = `<p style="color:var(--muted);font-size:13px;">请先上传一个全景场景。</p>`;
      return;
    }
    const hs = (currentSceneData.hotspots || []).find((x) => x.id === selectedHotspotId);
    if (!hs) {
      rightTitle.textContent = `热点列表 (${(currentSceneData.hotspots || []).length})`;
      deselectBtn.style.display = "none";
      const listHtml = (currentSceneData.hotspots || []).map((x) => `
        <div class="hs-list-item" data-jump="${x.id}">
          <span class="hs-color-dot" style="background:${esc(x.style_color || (x.type === "scene" ? "#fbbf24" : "#38bdf8"))}"></span>
          <span class="hs-list-title">${x.ata_chapter ? `[${esc(x.ata_chapter)}] ` : ""}${esc(x.title)}</span>
          <span style="font-size:10px;color:var(--dim);">${x.type === "scene" ? "跳转" : "标注"}</span>
        </div>
      `).join("");
      rightBody.innerHTML = `
        <div class="field"><input type="text" id="hsFilter" placeholder="搜索当前场景部件..."></div>
        <div id="hsListWrap">${listHtml || '<p style="color:var(--muted);font-size:12px;">暂无热点，点击上方「+ 部件标注」然后在画面中点选位置。</p>'}</div>
      `;
      const filterInput = document.getElementById("hsFilter");
      filterInput.addEventListener("input", () => {
        const kw = filterInput.value.trim().toLowerCase();
        rightBody.querySelectorAll(".hs-list-item").forEach((el) => {
          el.style.display = el.textContent.toLowerCase().includes(kw) ? "flex" : "none";
        });
      });
      rightBody.querySelectorAll("[data-jump]").forEach((el) => {
        el.addEventListener("click", () => {
          const hid = Number(el.dataset.jump);
          const target = currentSceneData.hotspots.find((x) => x.id === hid);
          if (target) {
            currentView.setYaw(target.yaw);
            currentView.setPitch(target.pitch);
            selectHotspot(hid);
          }
        });
      });
      return;
    }

    rightTitle.textContent = `编辑热点 #${hs.id}`;
    deselectBtn.style.display = "inline-flex";
    const sceneOpts = project.scenes
      .filter((s) => s.id !== currentSceneData.id)
      .map((s) => `<option value="${s.id}" ${hs.target_scene_id === s.id ? "selected" : ""}>${esc(s.title)}</option>`)
      .join("");

    rightBody.innerHTML = `
      <form id="hsForm">
        <div class="field">
          <label class="fl">热点类型</label>
          <select id="hsType">
            <option value="info" ${hs.type === "info" ? "selected" : ""}>部件说明标注</option>
            <option value="scene" ${hs.type === "scene" ? "selected" : ""}>场景跳转箭头</option>
          </select>
        </div>
        <div class="field">
          <label class="fl">名称 / 标题</label>
          <input type="text" id="hsTitle" value="${esc(hs.title)}" required>
        </div>
        <div class="field" id="hsAtaWrap" style="${hs.type === "scene" ? "display:none;" : ""}">
          <label class="fl">ATA 章节号（可选，如 29-11）</label>
          <input type="text" id="hsAta" value="${esc(hs.ata_chapter || "")}" placeholder="29-11">
        </div>
        <div class="field" id="hsTargetWrap" style="${hs.type === "scene" ? "" : "display:none;"}">
          <label class="fl">跳转目标场景</label>
          <select id="hsTarget"><option value="">-- 选择场景 --</option>${sceneOpts}</select>
        </div>
        <div class="field" id="hsDescWrap" style="${hs.type === "scene" ? "display:none;" : ""}">
          <label class="fl">部件说明 / 检查要点</label>
          <textarea id="hsDesc" rows="5">${esc(hs.description || "")}</textarea>
        </div>
        <div class="field" id="hsImgWrap" style="${hs.type === "scene" ? "display:none;" : ""}">
          <label class="fl">部件特写图片 / 手册截图</label>
          <input type="file" id="hsImgFile" accept="image/jpeg,image/png,image/gif,image/webp">
          <input type="hidden" id="hsImgPath" value="${esc(hs.image_path || "")}">
          <div id="hsImgPreviewWrap">
            ${hs.image_path ? `<img class="hs-img-preview" src="${esc(hs.image_path)}"><button type="button" class="btn btn-xs btn-danger" id="clearHsImg" style="margin-top:6px;">移除图片</button>` : ""}
          </div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:12px;">
          <div>
            <label class="fl">标记颜色</label>
            <input type="color" id="hsColor" value="${esc(hs.style_color || (hs.type === "scene" ? "#fbbf24" : "#38bdf8"))}" style="width:100%;height:34px;border:1px solid var(--border);background:var(--bg-input);border-radius:7px;padding:2px;">
          </div>
          <div style="display:flex;align-items:flex-end;padding-bottom:6px;">
            <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;cursor:pointer;">
              <input type="checkbox" id="hsShowLabel" ${hs.show_label ? "checked" : ""}> 常显标签文字
            </label>
          </div>
        </div>
        <div style="font-size:11px;color:var(--muted);margin-bottom:14px;">
          坐标：Yaw <strong id="hsYaw">${rad2deg(hs.yaw)}°</strong> · Pitch <strong id="hsPitch">${rad2deg(hs.pitch)}°</strong>（在画面中直接拖拽圆点可微调）
        </div>
        <div style="display:flex;gap:8px;">
          <button type="submit" class="btn btn-primary" style="flex:1;">保存修改</button>
          <button type="button" class="btn btn-danger" id="deleteHsBtn">删除</button>
        </div>
      </form>
    `;

    const typeSel = document.getElementById("hsType");
    typeSel.addEventListener("change", () => {
      const isSc = typeSel.value === "scene";
      document.getElementById("hsAtaWrap").style.display = isSc ? "none" : "block";
      document.getElementById("hsDescWrap").style.display = isSc ? "none" : "block";
      document.getElementById("hsImgWrap").style.display = isSc ? "none" : "block";
      document.getElementById("hsTargetWrap").style.display = isSc ? "block" : "none";
    });

    const imgFile = document.getElementById("hsImgFile");
    imgFile.addEventListener("change", async () => {
      if (!imgFile.files.length) return;
      const fd = new FormData();
      fd.append("image", imgFile.files[0]);
      try {
        const res = await api("/api/upload/image", { method: "POST", body: fd });
        document.getElementById("hsImgPath").value = res.url;
        document.getElementById("hsImgPreviewWrap").innerHTML =
          `<img class="hs-img-preview" src="${esc(res.url)}"><button type="button" class="btn btn-xs btn-danger" id="clearHsImg" style="margin-top:6px;">移除图片</button>`;
        bindClearImg();
        toast("特写图片已上传，请点击保存");
      } catch (err) {
        toast("上传失败: " + err.message, true);
      }
    });

    function bindClearImg() {
      const c = document.getElementById("clearHsImg");
      if (c) c.addEventListener("click", () => {
        document.getElementById("hsImgPath").value = "";
        document.getElementById("hsImgPreviewWrap").innerHTML = "";
      });
    }
    bindClearImg();

    document.getElementById("hsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        type: document.getElementById("hsType").value,
        title: document.getElementById("hsTitle").value.trim(),
        ata_chapter: document.getElementById("hsAta").value.trim(),
        description: document.getElementById("hsDesc").value,
        image_path: document.getElementById("hsImgPath").value,
        target_scene_id: document.getElementById("hsTarget").value || null,
        style_color: document.getElementById("hsColor").value,
        show_label: document.getElementById("hsShowLabel").checked,
      };
      try {
        const res = await api(`/api/hotspots/${hs.id}`, {
          method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        Object.assign(hs, res.hotspot);
        // Update DOM marker immediately
        const entry = hotspotElements.get(hs.id);
        if (entry) {
          currentMScene.hotspotContainer().destroyHotspot(entry.hotspot);
          const newEl = createHotspotDom(hs);
          const newMh = currentMScene.hotspotContainer().createHotspot(newEl, { yaw: hs.yaw, pitch: hs.pitch });
          hotspotElements.set(hs.id, { hotspot: newMh, el: newEl, data: hs });
        }
        renderSceneList();
        toast("热点已保存");
      } catch (err) {
        toast(err.message, true);
      }
    });

    document.getElementById("deleteHsBtn").addEventListener("click", async () => {
      if (!confirm(`确认删除热点 "${hs.title}"？`)) return;
      try {
        await api(`/api/hotspots/${hs.id}`, { method: "DELETE" });
        const entry = hotspotElements.get(hs.id);
        if (entry) currentMScene.hotspotContainer().destroyHotspot(entry.hotspot);
        hotspotElements.delete(hs.id);
        currentSceneData.hotspots = currentSceneData.hotspots.filter((x) => x.id !== hs.id);
        selectedHotspotId = null;
        renderSceneList();
        renderRightPanel();
        updateHud();
        toast("热点已删除");
      } catch (err) {
        toast(err.message, true);
      }
    });
  }

  function selectHotspot(hid) {
    selectedHotspotId = hid;
    hotspotElements.forEach((entry, id) => {
      entry.el.classList.toggle("selected", id === hid);
    });
    renderRightPanel();
  }

  deselectBtn.addEventListener("click", () => selectHotspot(null));

  function openScene(sceneId) {
    const sc = project.scenes.find((s) => s.id === sceneId);
    if (!sc) return;
    // Destroy previous Marzipano scene so old hotspot DOM elements are never left behind.
    if (currentMScene) {
      try { viewer.destroyScene(currentMScene); } catch {}
      currentMScene = null;
    }
    hotspotElements.clear();
    currentSceneData = sc;
    selectedHotspotId = null;
    const built = buildMarzipanoScene(sc);
    currentMScene = built.mScene;
    currentView = built.view;
    currentMScene.switchTo({ transitionDuration: 350 });
    currentView.addEventListener("change", updateHud);
    renderHotspotsForScene(sc);
    renderSceneList();
    renderRightPanel();
    updateHud();
  }

  // Click on canvas in add-info / add-scene mode -> create hotspot at exact 3D coordinate.
  // Listen in capture phase on stageWrap so Marzipano's internal pointer handlers cannot swallow it.
  stageWrap.addEventListener("pointerdown", (e) => {
    if (mode === "browse" || e.target.closest(".vr-hs")) {
      pointerDownAt = null;
      return;
    }
    pointerDownAt = { x: e.clientX, y: e.clientY };
  }, true);

  stageWrap.addEventListener("pointerup", async (e) => {
    if (mode === "browse" || !pointerDownAt || !currentSceneData || !currentView) return;
    if (e.target.closest(".vr-hs")) return;
    const moved = Math.hypot(e.clientX - pointerDownAt.x, e.clientY - pointerDownAt.y);
    pointerDownAt = null;
    if (moved > 6) return; // user was panning, not placing a hotspot

    const rect = panoEl.getBoundingClientRect();
    const coords = currentView.screenToCoordinates({ x: e.clientX - rect.left, y: e.clientY - rect.top });
    if (!coords) return;

    const isScene = mode === "add-scene";
    try {
      const res = await api(`/api/scenes/${currentSceneData.id}/hotspots`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          type: isScene ? "scene" : "info",
          title: isScene ? "跳转到场景" : "新建部件标注",
          description: "",
          yaw: coords.yaw,
          pitch: coords.pitch,
          style_color: isScene ? "#fbbf24" : "#38bdf8",
          show_label: true,
        }),
      });
      const hs = res.hotspot;
      currentSceneData.hotspots.push(hs);
      const el = createHotspotDom(hs);
      const mh = currentMScene.hotspotContainer().createHotspot(el, { yaw: hs.yaw, pitch: hs.pitch });
      hotspotElements.set(hs.id, { hotspot: mh, el, data: hs });
      setMode("browse");
      selectHotspot(hs.id);
      renderSceneList();
      updateHud();
      toast("已创建热点，可在右侧编辑名称与详情");
    } catch (err) {
      toast(err.message, true);
    }
  }, true);

  // Save current view as scene initial view
  document.getElementById("saveViewBtn").addEventListener("click", async () => {
    if (!currentSceneData || !currentView) return;
    try {
      const res = await api(`/api/scenes/${currentSceneData.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          initial_yaw: currentView.yaw(),
          initial_pitch: currentView.pitch(),
          initial_fov: currentView.fov(),
        }),
      });
      Object.assign(currentSceneData, res.scene);
      toast("已保存当前角度为该场景的初始视角");
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Scene list actions
  document.getElementById("sceneList").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-sact]");
    if (btn) {
      e.stopPropagation();
      const sid = Number(btn.dataset.sid);
      const sc = project.scenes.find((s) => s.id === sid);
      if (!sc) return;
      try {
        if (btn.dataset.sact === "rename") {
          const name = prompt("请输入新场景名称：", sc.title);
          if (!name || !name.trim()) return;
          const res = await api(`/api/scenes/${sid}`, {
            method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title: name.trim() }),
          });
          sc.title = res.scene.title;
          renderSceneList();
          toast("场景已重命名");
        } else if (btn.dataset.sact === "default") {
          await api(`/api/scenes/${sid}`, {
            method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ set_default: true }),
          });
          project.default_scene_id = sid;
          renderSceneList();
          toast("已设为项目默认首屏场景");
        } else if (btn.dataset.sact === "del") {
          if (!confirm(`确认删除场景 "${sc.title}" 及其所有热点和瓦片？`)) return;
          await api(`/api/scenes/${sid}`, { method: "DELETE" });
          project.scenes = project.scenes.filter((s) => s.id !== sid);
          if (currentSceneData && currentSceneData.id === sid) {
            currentSceneData = null;
            if (project.scenes.length) openScene(project.scenes[0].id);
            else renderSceneList();
          } else {
            renderSceneList();
          }
          toast("场景已删除");
        }
      } catch (err) {
        toast(err.message, true);
      }
      return;
    }
    const item = e.target.closest(".scene-item");
    if (item) openScene(Number(item.dataset.sid));
  });

  // Upload equirectangular scene modal
  const upModal = document.getElementById("uploadModal");
  document.getElementById("openUploadBtn").addEventListener("click", () => upModal.classList.add("open"));
  document.getElementById("uploadClose").addEventListener("click", () => upModal.classList.remove("open"));
  document.getElementById("uploadCancel").addEventListener("click", () => upModal.classList.remove("open"));
  document.getElementById("uploadForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("uploadSubmit");
    const fileInput = document.getElementById("upSceneFile");
    if (!fileInput.files.length) return;
    const fd = new FormData();
    fd.append("title", document.getElementById("upSceneTitle").value.trim());
    fd.append("image", fileInput.files[0]);
    btn.disabled = true;
    btn.textContent = "正在切片...";
    try {
      const res = await api(`/api/projects/${project.id}/scenes/upload`, { method: "POST", body: fd });
      project.scenes.push(res.scene);
      upModal.classList.remove("open");
      e.target.reset();
      openScene(res.scene.id);
      toast(`已切片新增场景「${res.scene.title}」(${res.sliced.tile_count} 张瓦片)`);
    } catch (err) {
      toast("切片上传失败: " + err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "开始切片并添加";
    }
  });

  document.getElementById("logoutBtn").addEventListener("click", () => {
    fetch("/api/auth/logout", { method: "POST" }).finally(() => location.replace("/login"));
  });

  // Boot
  (async function init() {
    try {
      const data = await api(`/api/projects/${encodeURIComponent(SLUG)}`);
      project = data.project;
      document.getElementById("projTitle").textContent = project.title;
      if (project.scenes.length) {
        const startId = project.default_scene_id || project.scenes[0].id;
        openScene(startId);
      } else {
        renderSceneList();
        renderRightPanel();
      }
    } catch (e) {
      toast("加载项目失败: " + e.message, true);
    }
  })();
})();
