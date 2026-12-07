(() => {
  "use strict";

  function apiUrl(relativePath) {
    const clean = relativePath.replace(/^\/+/, "");
    return new URL(clean, document.baseURI).toString();
  }

  // DOM references
  const form = document.getElementById("route-form");
  const endInput = document.getElementById("end-input");
  const start1Input = document.getElementById("start1-input");
  const start2Input = document.getElementById("start2-input");
  const autoDistCheck = document.getElementById("auto-distance");
  const distValInput = document.getElementById("distance-value");
  const distUnitSelect = document.getElementById("distance-unit");
  const generateBtn = document.getElementById("generate-btn");
  const cancelBtn = document.getElementById("cancel-btn");
  const presetBtn = document.getElementById("preset-btn");

  const statusPanel = document.getElementById("status-panel");
  const statusStage = document.getElementById("status-stage");
  const statusTimer = document.getElementById("status-timer");
  const progressBar = document.getElementById("progress-bar");
  const progressPercent = document.getElementById("progress-percent");
  const liveBestPill = document.getElementById("live-best-pill");
  const statusLog = document.getElementById("status-log");

  const alternativesPanel = document.getElementById("alternatives-panel");
  const warningsPanel = document.getElementById("warnings-panel");
  const alternativesList = document.getElementById("alternatives-list");
  const sectorMeta = document.getElementById("sector-meta");

  const statsPanel = document.getElementById("stats-panel");
  const statsGrid = document.getElementById("stats-grid");
  const downloadGpxBtn = document.getElementById("download-gpx-btn");
  const chartHoverReadout = document.getElementById("chart-hover-readout");

  // Map initialization (centered on UK Peak District by default)
  const map = L.map("map", { zoomControl: true }).setView([53.355, -1.81], 12);

  const osmLayer = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  });
  const topoLayer = L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {
    maxZoom: 17,
    attribution: "&copy; OpenTopoMap &copy; OpenStreetMap",
  });
  topoLayer.addTo(map);
  L.control.layers({ "OpenTopoMap (Contours)": topoLayer, "OpenStreetMap": osmLayer }).addTo(map);

  const sectorLayer = L.layerGroup().addTo(map);
  const startsLayer = L.layerGroup().addTo(map);
  const routeLayer = L.layerGroup().addTo(map);
  const anchorLayer = L.layerGroup().addTo(map);

  let hoverMarker = null;
  let activePinTarget = "end";
  let anchorMarkers = { end: null, start1: null, start2: null };

  let currentEventSource = null;
  let timerHandle = null;
  let runStartTs = 0;

  let currentResult = null;
  let activeRouteIdx = 0;
  let elevationChart = null;

  // Pin selection mode buttons
  document.querySelectorAll(".pin-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".pin-mode-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activePinTarget = btn.dataset.target;
    });
  });

  function makePinIcon(label, color, size = 26) {
    return L.divIcon({
      className: "",
      html: `<div class="custom-pin" style="width:${size}px;height:${size}px;background:${color};">${label}</div>`,
      iconSize: [size, size],
      iconAnchor: [size / 2, size / 2],
    });
  }

  function setAnchorMarker(target, lat, lon) {
    const cfg = {
      end: { label: "E", color: "#ef4444", input: endInput },
      start1: { label: "S1", color: "#38bdf8", input: start1Input },
      start2: { label: "S2", color: "#a78bfa", input: start2Input },
    }[target];
    if (!cfg) return;

    if (anchorMarkers[target]) {
      anchorLayer.removeLayer(anchorMarkers[target]);
    }
    const marker = L.marker([lat, lon], {
      icon: makePinIcon(cfg.label, cfg.color, 26),
      draggable: true,
    }).addTo(anchorLayer);

    marker.on("dragend", () => {
      const pos = marker.getLatLng();
      cfg.input.value = `${pos.lat.toFixed(5)}, ${pos.lng.toFixed(5)}`;
    });

    anchorMarkers[target] = marker;
    cfg.input.value = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  }

  map.on("click", (e) => {
    setAnchorMarker(activePinTarget, e.latlng.lat, e.latlng.lng);
    // Advance target conveniently if next input is empty
    if (activePinTarget === "end" && !start1Input.value.trim()) {
      document.querySelector('.pin-mode-btn[data-target="start1"]').click();
    } else if (activePinTarget === "start1" && !start2Input.value.trim()) {
      document.querySelector('.pin-mode-btn[data-target="start2"]').click();
    }
  });

  // Auto vs manual distance toggle
  autoDistCheck.addEventListener("change", () => {
    const manual = !autoDistCheck.checked;
    distValInput.disabled = !manual;
    distUnitSelect.disabled = !manual;
  });

  // Sample Peak District Demo (Hope -> Mam Tor / Kinder Low wedge)
  presetBtn.addEventListener("click", () => {
    setAnchorMarker("end", 53.3474, -1.7418);     // Hope village
    setAnchorMarker("start1", 53.3585, -1.8415);   // Mam Nick / Rushup Edge
    setAnchorMarker("start2", 53.3852, -1.7875);   // Edale / Kinder flank
    autoDistCheck.checked = true;
    distValInput.disabled = true;
    distUnitSelect.disabled = true;
    map.fitBounds([
      [53.3474, -1.7418],
      [53.3585, -1.8415],
      [53.3852, -1.7875],
    ], { padding: [50, 50] });
  });

  function appendLog(text, kind = "") {
    const div = document.createElement("div");
    div.className = "log-line" + (kind ? ` ${kind}` : "");
    div.textContent = text;
    statusLog.appendChild(div);
    statusLog.scrollTop = statusLog.scrollHeight;
  }

  function startTimer() {
    runStartTs = performance.now();
    statusTimer.textContent = "0.0s";
    clearInterval(timerHandle);
    timerHandle = setInterval(() => {
      const elapsed = (performance.now() - runStartTs) / 1000;
      statusTimer.textContent = `${elapsed.toFixed(1)}s`;
    }, 100);
  }

  function stopTimer() {
    clearInterval(timerHandle);
    timerHandle = null;
  }

  function setRunningState(running) {
    generateBtn.disabled = running;
    cancelBtn.classList.toggle("hidden", !running);
  }

  cancelBtn.addEventListener("click", () => {
    if (currentEventSource) {
      currentEventSource.close();
      currentEventSource = null;
    }
    stopTimer();
    setRunningState(false);
    appendLog("Search cancelled by user.", "error");
  });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (currentEventSource) {
      currentEventSource.close();
    }

    const endVal = endInput.value.trim();
    const s1Val = start1Input.value.trim();
    const s2Val = start2Input.value.trim();
    if (!endVal || !s1Val || !s2Val) {
      return;
    }

    const distParam = autoDistCheck.checked
      ? "auto"
      : `${distValInput.value}${distUnitSelect.value}`;

    statusPanel.classList.remove("hidden");
    warningsPanel.classList.add("hidden");
    warningsPanel.innerHTML = "";
    alternativesPanel.classList.add("hidden");
    statsPanel.classList.add("hidden");
    liveBestPill.classList.add("hidden");
    statusLog.innerHTML = "";
    progressBar.style.width = "0%";
    progressPercent.textContent = "0%";
    statusStage.textContent = "Initializing...";

    setRunningState(true);
    startTimer();

    const qs = new URLSearchParams({
      end: endVal,
      start1: s1Val,
      start2: s2Val,
      distance: distParam,
    });

    const es = new EventSource(apiUrl(`api/generate-route-stream?${qs.toString()}`));
    currentEventSource = es;

    es.addEventListener("progress", (ev) => {
      const data = JSON.parse(ev.data);
      statusStage.textContent = `Stage ${data.stage}/6: ${data.stage_name}`;
      progressBar.style.width = `${data.percent}%`;
      progressPercent.textContent = `${Math.round(data.percent)}%`;
      appendLog(
        `[${data.elapsed_s.toFixed(1)}s] ${data.message}`,
        data.level === "warning" ? "warning" : ""
      );
      if (data.best_ascent_m !== null && data.best_distance_km !== null) {
        liveBestPill.textContent = `Best: ${Math.round(data.best_ascent_m)}m / ${data.best_distance_km.toFixed(1)}km`;
        liveBestPill.classList.remove("hidden");
      }
    });

    es.addEventListener("result", (ev) => {
      es.close();
      currentEventSource = null;
      stopTimer();
      setRunningState(false);
      const result = JSON.parse(ev.data);
      currentResult = result;
      activeRouteIdx = 0;
      renderResult(result);
    });

    es.addEventListener("error", (ev) => {
      let msg = "Route generation failed.";
      if (ev.data) {
        try {
          msg = JSON.parse(ev.data).detail || msg;
        } catch (_err) { /* ignore */ }
      }
      es.close();
      currentEventSource = null;
      stopTimer();
      setRunningState(false);
      appendLog(`Error: ${msg}`, "error");
    });
  });

  function tierColor(tier) {
    if (tier === 1) return "#22c55e";
    if (tier === 2) return "#f59e0b";
    return "#ef4444";
  }

  function renderResult(result) {
    const sec = result.sector;
    sectorLayer.clearLayers();
    startsLayer.clearLayers();
    anchorLayer.clearLayers();

    // Update anchor pins to resolved coordinates
    setAnchorMarker("end", sec.end_point.lat, sec.end_point.lon);
    setAnchorMarker("start1", sec.start1.lat, sec.start1.lon);
    setAnchorMarker("start2", sec.start2.lat, sec.start2.lon);

    // 1.5 km hill-hunting allowance outer boundary
    if (sec.relaxed_polygon && sec.relaxed_polygon.length > 2) {
      L.polygon(sec.relaxed_polygon, {
        color: "#64748b",
        weight: 1,
        dashArray: "2 5",
        fill: false,
        opacity: 0.7,
      })
        .bindTooltip("1.5 km outside-sector hill allowance")
        .addTo(sectorLayer);
    }

    // Buffered sector polygon (nominal 150m/250m boundary)
    if (sec.buffered_polygon && sec.buffered_polygon.length > 2) {
      L.polygon(sec.buffered_polygon, {
        color: "#38bdf8",
        weight: 1,
        dashArray: "4 4",
        fillColor: "#38bdf8",
        fillOpacity: 0.06,
      }).addTo(sectorLayer);
    }

    // Core Search Sector polygon
    if (sec.sector_polygon && sec.sector_polygon.length > 2) {
      L.polygon(sec.sector_polygon, {
        color: "#38bdf8",
        weight: 2,
        fillColor: "#38bdf8",
        fillOpacity: 0.14,
      }).addTo(sectorLayer);
    }

    // Dashed radial projection line extending from closer start point to arc intersection
    const closerPt = sec.closer_start_label === "S1" ? sec.start1 : sec.start2;
    L.polyline(
      [
        [closerPt.lat, closerPt.lon],
        [sec.arc_ray_intersection.lat, sec.arc_ray_intersection.lon],
      ],
      {
        color: "#f8fafc",
        weight: 2,
        dashArray: "6 6",
        opacity: 0.85,
      }
    )
      .bindTooltip("Radial ray projection to R_max arc")
      .addTo(sectorLayer);

    L.circleMarker([sec.arc_ray_intersection.lat, sec.arc_ray_intersection.lon], {
      radius: 5,
      color: "#fff",
      fillColor: "#38bdf8",
      fillOpacity: 1,
      weight: 2,
    })
      .bindTooltip("Arc-Ray Intersection")
      .addTo(sectorLayer);

    // Sampled start candidates along arc
    result.sampled_starts.forEach((pt) => {
      L.circleMarker([pt.lat, pt.lon], {
        radius: 5,
        color: "#0c1218",
        fillColor: "#cbd5e1",
        fillOpacity: 0.85,
        weight: 1.5,
      })
        .bindTooltip(`Sampled Start (${pt.lat.toFixed(4)}, ${pt.lon.toFixed(4)})`)
        .addTo(startsLayer);
    });

    sectorMeta.textContent = `Rmax ${(sec.r_max_m / 1000).toFixed(1)}km · ${sec.delta_theta_deg.toFixed(0)}°`;

    if (result.warnings && result.warnings.length > 0) {
      warningsPanel.innerHTML = result.warnings.map((w) => `<div>⚠ ${w}</div>`).join("");
      warningsPanel.classList.remove("hidden");
    } else {
      warningsPanel.classList.add("hidden");
      warningsPanel.innerHTML = "";
    }

    // Render alternatives list
    alternativesList.innerHTML = "";
    result.routes.forEach((route, idx) => {
      const st = route.stats;
      const item = document.createElement("div");
      item.className = "alt-item" + (idx === activeRouteIdx ? " active" : "");
      item.innerHTML = `
        <div class="alt-top">
          <span>#${route.rank} ${idx === 0 ? "★ Best Climb" : "Alternative"} · ${st.chosen_start_label}</span>
          <span>+${Math.round(st.total_ascent_m)} m</span>
        </div>
        <div class="alt-sub">
          <span>${st.total_distance_km.toFixed(2)} km · ${st.ascent_per_km.toFixed(0)} m/km</span>
          <span>${st.trail_pct.toFixed(0)}% trails · Score ${Math.round(st.score)}</span>
        </div>
      `;
      item.addEventListener("click", () => {
        activeRouteIdx = idx;
        document.querySelectorAll(".alt-item").forEach((el, i) => {
          el.classList.toggle("active", i === idx);
        });
        renderActiveRoute(result.routes[idx]);
      });
      alternativesList.appendChild(item);
    });

    alternativesPanel.classList.remove("hidden");
    statsPanel.classList.remove("hidden");

    renderActiveRoute(result.routes[activeRouteIdx]);

    const bounds = L.latLngBounds(sec.buffered_polygon);
    map.fitBounds(bounds, { padding: [30, 30] });
  }

  function renderActiveRoute(route) {
    routeLayer.clearLayers();
    if (hoverMarker) {
      map.removeLayer(hoverMarker);
      hoverMarker = null;
    }

    // Draw segments color-coded by surface tier
    route.segments.forEach((seg) => {
      L.polyline(seg.coords, {
        color: tierColor(seg.tier),
        weight: 5,
        opacity: 0.92,
        lineJoin: "round",
      })
        .bindTooltip(`${seg.tier_name} (${seg.highway}) · ${Math.round(seg.distance_m)}m`)
        .addTo(routeLayer);
    });

    // Interior ridge/peak waypoints
    route.waypoints.forEach((wp, i) => {
      L.circleMarker([wp.lat, wp.lon], {
        radius: 5,
        color: "#0c1218",
        fillColor: "#facc15",
        fillOpacity: 1,
        weight: 1.5,
      })
        .bindTooltip(`Hill Waypoint ${i + 1}`)
        .addTo(routeLayer);
    });

    // Highlighted marker for the chosen start point
    const st = route.stats;
    L.marker([st.chosen_start_lat, st.chosen_start_lon], {
      icon: makePinIcon("GO", "#22c55e", 30),
      zIndexOffset: 900,
    })
      .bindTooltip(`Chosen Start: ${st.chosen_start_label}`)
      .addTo(routeLayer);

    // Stats readout
    statsGrid.innerHTML = `
      <div class="stat-box wide">
        <div class="stat-label">Chosen Start (${st.chosen_start_label})</div>
        <div class="stat-value">${st.chosen_start_lat.toFixed(5)}, ${st.chosen_start_lon.toFixed(5)}</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Total Distance</div>
        <div class="stat-value">${st.total_distance_km.toFixed(2)} km</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Total Ascent</div>
        <div class="stat-value" style="color:#4ade80">+${st.total_ascent_m.toFixed(0)} m</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Total Descent</div>
        <div class="stat-value">-${st.total_descent_m.toFixed(0)} m</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Ascent / km</div>
        <div class="stat-value">${st.ascent_per_km.toFixed(1)} m/km</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Trail %</div>
        <div class="stat-value" style="color:#4ade80">${st.trail_pct.toFixed(1)}%</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">B / Minor Road %</div>
        <div class="stat-value" style="color:#fbbf24">${st.connector_road_pct.toFixed(1)}%</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Longest A-Road</div>
        <div class="stat-value" style="color:${st.longest_a_road_segment_m > 250 ? '#fbbf24' : (st.longest_a_road_segment_m > 0 ? '#f87171' : '#e8eef4')}">
          ${st.longest_a_road_segment_m.toFixed(0)} m (${st.longest_a_road_segment_m > 250 ? '>250m' : '≤250m'})
        </div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Max Outside Sector</div>
        <div class="stat-value">
          ${st.max_outside_sector_m.toFixed(0)} m (${st.outside_sector_pct.toFixed(0)}%)
        </div>
      </div>
    `;

    renderElevationChart(route.elevation_profile);
  }

  function renderElevationChart(profile) {
    const ctx = document.getElementById("elevation-chart").getContext("2d");
    const labels = profile.map((p) => p.distance_km.toFixed(2));
    const elevations = profile.map((p) => p.elevation_m);

    if (elevationChart) {
      elevationChart.destroy();
    }

    elevationChart = new Chart(ctx, {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: "Elevation (m)",
            data: elevations,
            borderColor: "#22c55e",
            backgroundColor: "rgba(34, 197, 94, 0.18)",
            borderWidth: 2,
            fill: true,
            pointRadius: 0,
            pointHoverRadius: 5,
            tension: 0.2,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: {
          mode: "index",
          intersect: false,
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              title: (items) => `${items[0].label} km`,
              label: (item) => `${item.parsed.y.toFixed(1)} m`,
            },
          },
        },
        scales: {
          x: {
            title: { display: false },
            ticks: { color: "#8fa3b8", maxTicksLimit: 10 },
            grid: { color: "rgba(38, 52, 66, 0.5)" },
          },
          y: {
            ticks: { color: "#8fa3b8" },
            grid: { color: "rgba(38, 52, 66, 0.5)" },
          },
        },
        onHover: (_event, elements) => {
          if (!elements || elements.length === 0) {
            if (hoverMarker) {
              map.removeLayer(hoverMarker);
              hoverMarker = null;
            }
            chartHoverReadout.textContent = "";
            return;
          }
          const idx = elements[0].index;
          const pt = profile[idx];
          if (!pt) return;
          chartHoverReadout.textContent = `— ${pt.distance_km.toFixed(2)} km · ${pt.elevation_m.toFixed(0)} m`;
          if (!hoverMarker) {
            hoverMarker = L.circleMarker([pt.lat, pt.lon], {
              radius: 7,
              color: "#fff",
              fillColor: "#38bdf8",
              fillOpacity: 1,
              weight: 2,
            }).addTo(map);
          } else {
            hoverMarker.setLatLng([pt.lat, pt.lon]);
          }
        },
      },
    });
  }

  downloadGpxBtn.addEventListener("click", async () => {
    if (!currentResult || !currentResult.routes[activeRouteIdx]) return;
    const route = currentResult.routes[activeRouteIdx];
    const resp = await fetch(apiUrl("api/export-gpx"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: `ClimbArc_${route.stats.chosen_start_label}_Route_${route.rank}`,
        track_points: route.track_points,
      }),
    });
    if (!resp.ok) {
      alert("GPX export failed.");
      return;
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `climbarc_route_${route.rank}.gpx`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  });
})();
