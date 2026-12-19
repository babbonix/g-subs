(function () {
  "use strict";

  var MIN_DURATION = 0.05;
  var SAVE_DELAY = 500;
  var STORAGE_KEY = "clipStudio.lastVideo";

  var state = {
    videos: [],
    video: null,
    duration: 0,
    viewStart: 0,
    viewEnd: 0,
    clips: [],
    selectedId: null,
    pendingStart: null,
    pendingEnd: null,
    saveTimer: null,
    revision: 0,
    drag: null,
    frameHandle: null,
    loadToken: 0,
  };

  var el = {
    app: document.querySelector(".app"),
    video: document.getElementById("video"),
    videoName: document.getElementById("video-name"),
    videoSelect: document.getElementById("video-select"),
    timeline: document.getElementById("timeline"),
    playhead: document.getElementById("timeline-playhead"),
    timelineCurrent: document.getElementById("timeline-current"),
    timelineDuration: document.getElementById("timeline-duration"),
    timelineSummary: document.getElementById("timeline-summary"),
    timelineHint: document.getElementById("timeline-hint"),
    timelineFit: document.getElementById("timeline-fit"),
    markerStart: document.getElementById("marker-start"),
    markerEnd: document.getElementById("marker-end"),
    markerAdd: document.getElementById("marker-add"),
    markerClear: document.getElementById("marker-clear"),
    markerRange: document.getElementById("marker-range"),
    clipsList: document.getElementById("clips-list"),
    clipsEmpty: document.getElementById("clips-empty"),
    clipsCount: document.getElementById("clips-count"),
    saveStatus: document.getElementById("save-status"),
    saveText: document.getElementById("save-text"),
    exportDetail: document.getElementById("export-detail"),
  };

  init();

  function init() {
    wireVideoEvents();
    wireMarkerControls();
    wireTimeline();
    wireClipList();
    wireKeyboard();
    wireLifecycle();
    renderAll();

    loadVideos().catch(function (error) {
      showFatal(error);
    });
  }

  function wireVideoEvents() {
    el.video.addEventListener("loadedmetadata", function () {
      state.duration = Number.isFinite(el.video.duration) ? el.video.duration : 0;
      setFullView();
      var changed = clampClipsToDuration();
      updateTimeLabels();
      renderAll();
      if (changed) {
        markDirty();
      }
      updatePlayhead(el.video.currentTime);
    });

    el.video.addEventListener("timeupdate", function () {
      updatePlayhead(el.video.currentTime);
    });
    el.video.addEventListener("seeking", function () {
      updatePlayhead(el.video.currentTime);
    });
    el.video.addEventListener("seeked", function () {
      updatePlayhead(el.video.currentTime);
    });
    el.video.addEventListener("play", startFrames);
    el.video.addEventListener("pause", stopFrames);
    el.video.addEventListener("ended", stopFrames);
    el.video.addEventListener("error", function () {
      if (state.video) {
        setSaveStatus("Video could not be loaded", "error");
      }
    });

    el.videoSelect.addEventListener("change", function () {
      var chosen = state.videos.filter(function (item) {
        return item.path === el.videoSelect.value;
      })[0];
      if (!chosen) {
        return;
      }
      flushSave()
        .then(function () {
          return loadVideo(chosen);
        })
        .catch(function (error) {
          showFatal(error);
        });
    });
  }

  function wireMarkerControls() {
    el.markerStart.addEventListener("click", function () {
      setPendingStart(el.video.currentTime);
    });

    el.markerEnd.addEventListener("click", function () {
      setPendingEnd(el.video.currentTime);
    });

    el.markerAdd.addEventListener("click", addClipFromPending);

    el.markerClear.addEventListener("click", function () {
      state.pendingStart = null;
      state.pendingEnd = null;
      updateMarkerUi();
      renderTimeline();
    });
  }

  function wireTimeline() {
    el.timelineFit.addEventListener("click", function () {
      state.selectedId = null;
      setFullView();
      updateSelectionClasses();
      renderTimeline();
    });

    el.timeline.addEventListener("pointerdown", function (event) {
      if (event.button !== 0 || !state.duration) {
        return;
      }

      var handle = event.target.closest(".clip-handle");
      if (handle) {
        beginResize(event, handle.dataset.clipId, handle.dataset.edge);
        return;
      }

      var time = timeFromClientX(event.clientX);
      var region = event.target.closest(".clip-region");
      if (region) {
        selectClip(region.dataset.clipId);
      } else {
        selectClip(null);
      }
      seekTo(time);
    });
  }

  function wireClipList() {
    el.clipsList.addEventListener("click", function (event) {
      var card = event.target.closest(".clip-card");
      if (!card) {
        return;
      }

      var clip = findClip(card.dataset.clipId);
      if (!clip) {
        return;
      }

      var action = event.target.closest("[data-action]");
      if (action) {
        if (action.dataset.action === "delete") {
          deleteClip(clip.id);
          return;
        }
        if (action.dataset.action === "start-here") {
          setClipStartToPlayhead(clip);
          return;
        }
        if (action.dataset.action === "end-here") {
          setClipEndToPlayhead(clip);
          return;
        }
      }

      if (!event.target.closest("input, button, label")) {
        selectClip(clip.id);
      }
    });

    el.clipsList.addEventListener("focusin", function (event) {
      var card = event.target.closest(".clip-card");
      if (card) {
        selectClip(card.dataset.clipId);
      }
    });

    el.clipsList.addEventListener("input", function (event) {
      if (!event.target.matches(".clip-label-input")) {
        return;
      }
      var card = event.target.closest(".clip-card");
      var clip = card ? findClip(card.dataset.clipId) : null;
      if (!clip) {
        return;
      }
      clip.label = event.target.value;
      updateTimelineLabel(clip);
      markDirty();
    });

    el.clipsList.addEventListener("focusout", function (event) {
      if (!event.target.matches(".clip-label-input")) {
        return;
      }
      var card = event.target.closest(".clip-card");
      var clip = card ? findClip(card.dataset.clipId) : null;
      if (!clip) {
        return;
      }
      var trimmed = event.target.value.trim();
      if (!trimmed) {
        trimmed = defaultLabelForCard(card);
      }
      clip.label = trimmed;
      event.target.value = trimmed;
      updateTimelineLabel(clip);
      markDirty();
    });

    el.clipsList.addEventListener("change", function (event) {
      if (!event.target.matches('.clip-field input[data-action]')) {
        return;
      }
      var card = event.target.closest(".clip-card");
      var clip = card ? findClip(card.dataset.clipId) : null;
      if (!clip) {
        return;
      }

      if (!event.target.value.trim()) {
        resetCardValues(clip);
        return;
      }

      var value = Number(event.target.value);
      if (!Number.isFinite(value)) {
        resetCardValues(clip);
        return;
      }

      if (event.target.dataset.action === "start") {
        setClipStart(clip, value);
      } else if (event.target.dataset.action === "end") {
        setClipEnd(clip, value);
      }
    });
  }

  function wireKeyboard() {
    document.addEventListener(
      "keydown",
      function (event) {
        if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) {
          return;
        }

        var target = event.target;
        if (
          target &&
          (target.isContentEditable ||
            target.tagName === "INPUT" ||
            target.tagName === "TEXTAREA" ||
            target.tagName === "SELECT" ||
            target.tagName === "BUTTON" ||
            target.tagName === "A")
        ) {
          return;
        }

        if (event.code === "Space" || event.key === " ") {
          event.preventDefault();
          if (!event.repeat) {
            togglePlayback();
          }
          return;
        }

        if (event.key === "ArrowLeft") {
          event.preventDefault();
          seekBy(-5);
          return;
        }

        if (event.key === "ArrowRight") {
          event.preventDefault();
          seekBy(5);
          return;
        }

        if (event.key === "[") {
          event.preventDefault();
          setPendingStart(el.video.currentTime);
          return;
        }

        if (event.key === "]") {
          event.preventDefault();
          setPendingEnd(el.video.currentTime);
        }
      },
      true
    );
  }

  function wireLifecycle() {
    window.addEventListener("pagehide", function () {
      if (!state.video || state.saveTimer === null) {
        return;
      }
      var payload = JSON.stringify({
        video: state.video.path,
        clips: serializableClips(),
      });
      var blob = new Blob([payload], { type: "application/json" });
      navigator.sendBeacon(
        "/api/clips?video=" + encodeURIComponent(state.video.path),
        blob
      );
    });
  }

  async function loadVideos() {
    setSaveStatus("Loading videos…", "saving");
    var response = await fetch("/api/videos", { cache: "no-store" });
    if (!response.ok) {
      throw new Error("Could not list the videos in this project.");
    }
    var data = await response.json();
    state.videos = Array.isArray(data.videos) ? data.videos : [];

    renderVideoOptions();

    if (!state.videos.length) {
      showNoVideos();
      return;
    }

    var remembered = null;
    try {
      remembered = window.localStorage.getItem(STORAGE_KEY);
    } catch (error) {
      remembered = null;
    }

    var chosen =
      state.videos.filter(function (item) {
        return item.path === remembered;
      })[0] || state.videos[0];

    el.videoSelect.value = chosen.path;
    await loadVideo(chosen);
  }

  function renderVideoOptions() {
    el.videoSelect.replaceChildren();
    if (!state.videos.length) {
      var emptyOption = document.createElement("option");
      emptyOption.value = "";
      emptyOption.textContent = "No videos found";
      el.videoSelect.appendChild(emptyOption);
      el.videoSelect.disabled = true;
      return;
    }

    state.videos.forEach(function (info) {
      var option = document.createElement("option");
      option.value = info.path;
      option.textContent = videoOptionLabel(info);
      option.title = info.path;
      el.videoSelect.appendChild(option);
    });
    el.videoSelect.disabled = false;
  }

  function videoOptionLabel(info) {
    if (info.clipCount > 0) {
      return info.name + " · " + info.clipCount + " clip" + (info.clipCount === 1 ? "" : "s");
    }
    return info.name;
  }

  async function loadVideo(info) {
    var token = ++state.loadToken;

    state.video = info;
    state.duration = 0;
    state.viewStart = 0;
    state.viewEnd = 0;
    state.clips = [];
    state.selectedId = null;
    state.pendingStart = null;
    state.pendingEnd = null;
    state.drag = null;

    stopFrames();
    el.video.pause();
    el.app.classList.add("is-loading");
    el.videoSelect.disabled = true;
    el.videoName.textContent = info.name;
    document.title = "Clip Marker Studio — " + info.name;
    try {
      window.localStorage.setItem(STORAGE_KEY, info.path);
    } catch (error) {
      /* localStorage is optional */
    }

    el.video.src = mediaUrl(info.path);
    el.video.load();

    renderAll();
    updateTimeLabels();
    setSaveStatus("Loading clips…", "saving");

    try {
      var response = await fetch(
        "/api/clips?video=" + encodeURIComponent(info.path),
        { cache: "no-store" }
      );
      if (!response.ok) {
        throw new Error("Could not load the clip JSON.");
      }
      var data = await response.json();
      if (token !== state.loadToken) {
        return;
      }

      state.clips = (Array.isArray(data.clips) ? data.clips : [])
        .map(function (raw, index) {
          return makeClip(raw, index);
        })
        .filter(Boolean);

      var changed = clampClipsToDuration();
      renderAll();
      updateTimeLabels();
      setSaveStatus("Ready", "saved");
      if (changed) {
        markDirty();
      }
    } catch (error) {
      if (token === state.loadToken) {
        setSaveStatus(error.message || "Could not load clips", "error");
      }
    } finally {
      if (token === state.loadToken) {
        el.app.classList.remove("is-loading");
        el.videoSelect.disabled = state.videos.length === 0;
      }
    }
  }

  function showNoVideos() {
    el.videoName.textContent = "No videos found";
    document.title = "Clip Marker Studio";
    el.clipsEmpty.hidden = false;
    el.clipsEmpty.textContent =
      "Add a video file to the movies folder, then restart the server.";
    el.clipsCount.textContent = "0 clips";
    el.timelineSummary.textContent = "No video loaded";
    el.timelineSummary.classList.add("is-empty");
    el.exportDetail.textContent = "No video selected.";
    setSaveStatus("No videos", "error");
    updateMarkerUi();
    renderTimeline();
  }

  function showFatal(error) {
    el.app.classList.remove("is-loading");
    el.clipsEmpty.hidden = false;
    el.clipsEmpty.textContent =
      "The app could not talk to its server. Run python3 server.py and open the printed URL.";
    setSaveStatus(error.message || "Server unavailable", "error");
  }

  function makeClip(raw, index) {
    if (!raw || typeof raw !== "object") {
      return null;
    }
    var start = Number(raw.start);
    var end = Number(raw.end);
    var label = String(raw.label || "").trim() || "clip_" + (index + 1);
    if (!Number.isFinite(start) || !Number.isFinite(end)) {
      return null;
    }
    return {
      id: makeId(),
      label: label,
      start: Math.max(0, start),
      end: Math.max(0, end),
    };
  }

  function clampClipsToDuration() {
    if (!state.duration) {
      return false;
    }

    var changed = false;
    state.clips.forEach(function (clip) {
      var start = clamp(clip.start, 0, state.duration);
      var end = clamp(clip.end, 0, state.duration);

      if (end <= start) {
        start = Math.max(0, state.duration - MIN_DURATION);
        end = state.duration;
        changed = true;
      }

      if (start !== clip.start || end !== clip.end) {
        changed = true;
      }
      clip.start = start;
      clip.end = end;
    });
    return changed;
  }

  function setPendingStart(value) {
    if (!state.duration) {
      return;
    }
    state.pendingStart = clamp(value, 0, state.duration);
    if (state.pendingEnd !== null && state.pendingEnd <= state.pendingStart) {
      state.pendingEnd = null;
    }
    updateMarkerUi();
    renderTimeline();
  }

  function setPendingEnd(value) {
    if (!state.duration) {
      return;
    }
    state.pendingEnd = clamp(value, 0, state.duration);
    if (state.pendingStart !== null && state.pendingStart >= state.pendingEnd) {
      state.pendingStart = null;
    }
    updateMarkerUi();
    renderTimeline();
  }

  function pendingIsValid() {
    return (
      state.pendingStart !== null &&
      state.pendingEnd !== null &&
      state.pendingEnd >= state.pendingStart + MIN_DURATION
    );
  }

  function addClipFromPending() {
    if (!pendingIsValid()) {
      return;
    }

    var clip = {
      id: makeId(),
      label: nextDefaultLabel(),
      start: round3(state.pendingStart),
      end: round3(state.pendingEnd),
    };

    state.clips.push(clip);
    state.selectedId = clip.id;
    focusViewForClip(clip);
    state.pendingStart = null;
    state.pendingEnd = null;
    renderAll();
    markDirty();
  }

  function nextDefaultLabel() {
    return "clip_" + (state.clips.length + 1);
  }

  function defaultLabelForCard(card) {
    var index = Array.prototype.indexOf.call(el.clipsList.children, card);
    return "clip_" + (index + 1);
  }

  function deleteClip(id) {
    state.clips = state.clips.filter(function (clip) {
      return clip.id !== id;
    });
    if (state.selectedId === id) {
      state.selectedId = null;
      setFullView();
    }
    renderAll();
    markDirty();
  }

  function setClipStartToPlayhead(clip) {
    setClipStart(clip, el.video.currentTime);
  }

  function setClipEndToPlayhead(clip) {
    setClipEnd(clip, el.video.currentTime);
  }

  function setClipStart(clip, value) {
    if (!state.duration) {
      return;
    }
    clip.start = clamp(value, 0, clip.end - MIN_DURATION);
    if (clip.start < 0) {
      clip.start = 0;
      clip.end = Math.max(clip.end, MIN_DURATION);
    }
    finishClipEdit();
  }

  function setClipEnd(clip, value) {
    if (!state.duration) {
      return;
    }
    clip.end = clamp(value, clip.start + MIN_DURATION, state.duration);
    finishClipEdit();
  }

  function finishClipEdit() {
    renderClipList();
    renderTimeline();
    markDirty();
  }

  function selectClip(id) {
    if (state.selectedId === id) {
      return;
    }
    state.selectedId = id;
    var clip = findClip(id);
    if (clip) {
      focusViewForClip(clip);
    }
    updateSelectionClasses();
    renderTimeline();
  }

  function updateSelectionClasses() {
    Array.prototype.forEach.call(
      el.clipsList.querySelectorAll(".clip-card"),
      function (card) {
        card.classList.toggle("is-selected", card.dataset.clipId === state.selectedId);
      }
    );
  }

  function beginResize(event, id, edge) {
    var clip = findClip(id);
    if (!clip) {
      return;
    }

    event.preventDefault();
    event.stopPropagation();
    selectClip(id);

    state.drag = { id: id, edge: edge };
    document.body.classList.add("is-resizing");
    window.addEventListener("pointermove", onResizeMove);
    window.addEventListener("pointerup", endResize);
    window.addEventListener("pointercancel", endResize);
  }

  function onResizeMove(event) {
    if (!state.drag) {
      return;
    }
    var clip = findClip(state.drag.id);
    if (!clip) {
      return;
    }

    var time = timeFromClientX(event.clientX);
    if (state.drag.edge === "start") {
      clip.start = clamp(time, 0, clip.end - MIN_DURATION);
    } else {
      clip.end = clamp(time, clip.start + MIN_DURATION, state.duration);
    }

    renderTimeline();
    updateCardValues(clip);
  }

  function endResize() {
    state.drag = null;
    document.body.classList.remove("is-resizing");
    window.removeEventListener("pointermove", onResizeMove);
    window.removeEventListener("pointerup", endResize);
    window.removeEventListener("pointercancel", endResize);
    renderClipList();
    renderTimeline();
    markDirty();
  }

  function seekTo(time) {
    if (!state.duration) {
      return;
    }
    el.video.currentTime = clamp(time, 0, state.duration);
    updatePlayhead(el.video.currentTime);
  }

  function seekBy(seconds) {
    if (!state.duration) {
      return;
    }
    seekTo(el.video.currentTime + seconds);
  }

  function timeFromClientX(clientX) {
    var rect = el.timeline.getBoundingClientRect();
    if (rect.width <= 0) {
      return state.viewStart;
    }
    var ratio = clamp((clientX - rect.left) / rect.width, 0, 1);
    return state.viewStart + ratio * viewLength();
  }

  function viewLength() {
    return Math.max(0, state.viewEnd - state.viewStart);
  }

  function isFullView() {
    return (
      !state.duration ||
      (state.viewStart <= 0.0005 &&
        state.viewEnd >= state.duration - 0.0005)
    );
  }

  function setFullView() {
    state.viewStart = 0;
    state.viewEnd = state.duration || 0;
  }

  function focusViewForClip(clip) {
    if (!state.duration) {
      return;
    }
    var context = 5;
    var start = Math.max(0, clip.start - context);
    var end = Math.min(state.duration, clip.end + context);
    if (end - start < MIN_DURATION) {
      end = Math.min(state.duration, start + context);
    }
    state.viewStart = start;
    state.viewEnd = end;
  }

  function inView(time) {
    return time >= state.viewStart && time <= state.viewEnd;
  }

  function togglePlayback() {
    if (!state.video) {
      return;
    }
    if (el.video.paused) {
      var playback = el.video.play();
      if (playback && typeof playback.catch === "function") {
        playback.catch(function () {});
      }
    } else {
      el.video.pause();
    }
  }

  function startFrames() {
    if (state.frameHandle === null) {
      state.frameHandle = window.requestAnimationFrame(frame);
    }
  }

  function stopFrames() {
    if (state.frameHandle !== null) {
      window.cancelAnimationFrame(state.frameHandle);
      state.frameHandle = null;
    }
  }

  function frame() {
    state.frameHandle = null;
    if (el.video.paused || el.video.ended) {
      return;
    }
    updatePlayhead(el.video.currentTime);
    state.frameHandle = window.requestAnimationFrame(frame);
  }

  function renderAll() {
    renderClipList();
    renderTimeline();
    updateMarkerUi();
    updateTimelineSummary();
    updateClipsCount();
  }

  function renderTimeline() {
    var fragment = document.createDocumentFragment();

    if (!state.duration) {
      var empty = document.createElement("div");
      empty.className = "timeline-empty";
      empty.textContent = state.video ? "Loading video…" : "No video loaded";
      fragment.appendChild(empty);
    } else {
      if (pendingIsValid()) {
        var pendingStart = Math.max(state.pendingStart, state.viewStart);
        var pendingEnd = Math.min(state.pendingEnd, state.viewEnd);
        if (pendingEnd > pendingStart) {
          var pending = document.createElement("div");
          pending.className = "timeline-pending";
          pending.style.left = percent(pendingStart) + "%";
          pending.style.width = percent(pendingEnd) - percent(pendingStart) + "%";
          fragment.appendChild(pending);
        }
      }

      if (state.pendingStart !== null && inView(state.pendingStart)) {
        fragment.appendChild(makeMarker(state.pendingStart));
      }
      if (state.pendingEnd !== null && inView(state.pendingEnd)) {
        fragment.appendChild(makeMarker(state.pendingEnd));
      }

      state.clips.forEach(function (clip) {
        if (clip.end <= state.viewStart || clip.start >= state.viewEnd) {
          return;
        }

        var visibleStart = Math.max(clip.start, state.viewStart);
        var visibleEnd = Math.min(clip.end, state.viewEnd);
        var left = percent(visibleStart);
        var right = percent(visibleEnd);
        var region = document.createElement("div");
        region.className =
          "clip-region" + (clip.id === state.selectedId ? " is-selected" : "");
        region.dataset.clipId = clip.id;
        region.style.left = left + "%";
        region.style.width = Math.max(right - left, 0.25) + "%";
        region.title =
          clip.label +
          " · " +
          formatTime(clip.start) +
          " → " +
          formatTime(clip.end);

        var label = document.createElement("span");
        label.className = "clip-region-label";
        label.textContent = clip.label;
        region.appendChild(label);

        region.appendChild(makeHandle(clip.id, "start"));
        region.appendChild(makeHandle(clip.id, "end"));
        fragment.appendChild(region);
      });
    }

    fragment.appendChild(el.playhead);
    el.timeline.replaceChildren(fragment);
    updatePlayhead(el.video.currentTime);
    updateTimelineViewUi();
  }

  function updateTimelineViewUi() {
    var full = isFullView();
    el.timelineFit.disabled = full || !state.duration;

    if (!state.duration) {
      el.timelineHint.textContent = "Click the timeline to seek";
    } else if (full) {
      el.timelineHint.textContent =
        "Click the timeline to seek · drag clip edges to resize";
    } else {
      el.timelineHint.textContent =
        "Zoomed " +
        formatTime(state.viewStart) +
        " → " +
        formatTime(state.viewEnd) +
        " · select a clip to focus, Fit all to zoom out";
    }
  }

  function makeMarker(time) {
    var marker = document.createElement("div");
    marker.className = "timeline-marker";
    marker.style.left = percent(time) + "%";
    return marker;
  }

  function makeHandle(id, edge) {
    var handle = document.createElement("span");
    handle.className = "clip-handle clip-handle-" + edge;
    handle.dataset.clipId = id;
    handle.dataset.edge = edge;
    return handle;
  }

  function updatePlayhead(time) {
    var duration = state.duration;
    var safeTime = duration ? clamp(time || 0, 0, duration) : 0;

    if (duration && inView(safeTime)) {
      el.playhead.style.display = "";
      el.playhead.style.left = percent(safeTime) + "%";
    } else {
      el.playhead.style.display = "none";
    }

    el.timelineCurrent.textContent = formatTime(safeTime);
    el.timeline.setAttribute("aria-valuenow", String(Math.round(safeTime)));
    el.timeline.setAttribute("aria-valuemax", String(Math.round(duration || 0)));

    if (!duration) {
      return;
    }

    Array.prototype.forEach.call(
      el.timeline.querySelectorAll(".clip-region"),
      function (region) {
        var clip = findClip(region.dataset.clipId);
        var current =
          clip && safeTime >= clip.start && safeTime < clip.end;
        region.classList.toggle("is-current", Boolean(current));
      }
    );
  }

  function updateTimeLabels() {
    el.timelineDuration.textContent = formatTime(state.duration);
    el.timelineCurrent.textContent = formatTime(el.video.currentTime || 0);
  }

  function renderClipList() {
    var fragment = document.createDocumentFragment();

    state.clips.forEach(function (clip, index) {
      fragment.appendChild(createClipCard(clip, index));
    });

    el.clipsList.replaceChildren(fragment);
    el.clipsEmpty.hidden = state.clips.length > 0 || !state.video;
    if (!state.video) {
      el.clipsEmpty.hidden = false;
    }
  }

  function createClipCard(clip, index) {
    var card = document.createElement("article");
    card.className =
      "clip-card" + (clip.id === state.selectedId ? " is-selected" : "");
    card.dataset.clipId = clip.id;

    var head = document.createElement("div");
    head.className = "clip-card-head";

    var indexLabel = document.createElement("span");
    indexLabel.className = "clip-index";
    indexLabel.textContent = String(index + 1).padStart(2, "0");

    var labelInput = document.createElement("input");
    labelInput.type = "text";
    labelInput.className = "clip-label-input";
    labelInput.value = clip.label;
    labelInput.setAttribute("aria-label", "Label for clip " + (index + 1));

    var deleteButton = document.createElement("button");
    deleteButton.type = "button";
    deleteButton.className = "clip-delete";
    deleteButton.textContent = "Delete";
    deleteButton.dataset.action = "delete";

    head.appendChild(indexLabel);
    head.appendChild(labelInput);
    head.appendChild(deleteButton);

    var timeRow = document.createElement("div");
    timeRow.className = "clip-time-row";
    timeRow.appendChild(makeNumberField("Start", "start", clip.start));
    timeRow.appendChild(makeNumberField("End", "end", clip.end));

    var duration = document.createElement("span");
    duration.className = "clip-duration";
    duration.textContent = formatTime(clip.end - clip.start);
    timeRow.appendChild(duration);

    var actions = document.createElement("div");
    actions.className = "clip-actions";
    actions.appendChild(makeCardAction("Start at playhead", "start-here"));
    actions.appendChild(makeCardAction("End at playhead", "end-here"));

    card.appendChild(head);
    card.appendChild(timeRow);
    card.appendChild(actions);
    return card;
  }

  function makeNumberField(labelText, action, value) {
    var label = document.createElement("label");
    label.className = "clip-field";

    var caption = document.createElement("span");
    caption.textContent = labelText;

    var input = document.createElement("input");
    input.type = "number";
    input.min = "0";
    input.step = "0.01";
    input.value = inputValue(value);
    input.dataset.action = action;
    input.setAttribute("aria-label", labelText + " time in seconds");

    label.appendChild(caption);
    label.appendChild(input);
    return label;
  }

  function makeCardAction(text, action) {
    var button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.dataset.action = action;
    return button;
  }

  function updateCardValues(clip) {
    var card = getClipCard(clip.id);
    if (!card) {
      return;
    }
    var start = card.querySelector('input[data-action="start"]');
    var end = card.querySelector('input[data-action="end"]');
    var duration = card.querySelector(".clip-duration");
    if (start) {
      start.value = inputValue(clip.start);
    }
    if (end) {
      end.value = inputValue(clip.end);
    }
    if (duration) {
      duration.textContent = formatTime(clip.end - clip.start);
    }
  }

  function resetCardValues(clip) {
    updateCardValues(clip);
  }

  function getClipCard(id) {
    var cards = el.clipsList.children;
    for (var index = 0; index < cards.length; index += 1) {
      if (cards[index].dataset.clipId === id) {
        return cards[index];
      }
    }
    return null;
  }

  function updateTimelineLabel(clip) {
    var region = null;
    Array.prototype.forEach.call(
      el.timeline.querySelectorAll(".clip-region"),
      function (candidate) {
        if (candidate.dataset.clipId === clip.id) {
          region = candidate;
        }
      }
    );
    if (!region) {
      return;
    }
    var label = region.querySelector(".clip-region-label");
    if (label) {
      label.textContent = clip.label;
    }
    region.title =
      clip.label +
      " · " +
      formatTime(clip.start) +
      " → " +
      formatTime(clip.end);
  }

  function updateMarkerUi() {
    var hasStart = state.pendingStart !== null;
    var hasEnd = state.pendingEnd !== null;
    var valid = pendingIsValid();

    el.markerStart.classList.toggle("is-set", hasStart);
    el.markerEnd.classList.toggle("is-set", hasEnd);
    el.markerStart.disabled = !state.duration;
    el.markerEnd.disabled = !state.duration;
    el.markerAdd.disabled = !valid;
    el.markerClear.disabled = !hasStart && !hasEnd;
    el.markerRange.classList.toggle(
      "is-invalid",
      hasStart && hasEnd && !valid
    );

    if (!hasStart && !hasEnd) {
      el.markerRange.textContent = "No markers set";
      el.markerRange.classList.add("is-empty");
    } else if (hasStart && !hasEnd) {
      el.markerRange.textContent =
        "Start " + formatTime(state.pendingStart) + " · end not set";
      el.markerRange.classList.remove("is-empty");
    } else if (!hasStart && hasEnd) {
      el.markerRange.textContent =
        "End " + formatTime(state.pendingEnd) + " · start not set";
      el.markerRange.classList.remove("is-empty");
    } else if (valid) {
      el.markerRange.textContent =
        formatTime(state.pendingStart) +
        " → " +
        formatTime(state.pendingEnd) +
        "  (" +
        formatTime(state.pendingEnd - state.pendingStart) +
        ")";
      el.markerRange.classList.remove("is-empty");
    } else {
      el.markerRange.textContent =
        "Clip must be at least " + MIN_DURATION + "s long";
      el.markerRange.classList.remove("is-empty");
    }
  }

  function updateTimelineSummary() {
    if (!state.video) {
      el.timelineSummary.textContent = "No video loaded";
      el.timelineSummary.classList.add("is-empty");
      return;
    }
    if (!state.duration) {
      el.timelineSummary.textContent = "Loading " + state.video.name + "…";
      el.timelineSummary.classList.add("is-empty");
      return;
    }
    var count = state.clips.length;
    el.timelineSummary.textContent =
      count +
      " clip" +
      (count === 1 ? "" : "s") +
      " · " +
      formatTime(state.duration);
    el.timelineSummary.classList.remove("is-empty");
  }

  function updateClipsCount() {
    var count = state.clips.length;
    el.clipsCount.textContent = count + " clip" + (count === 1 ? "" : "s");
    el.exportDetail.textContent = state.video
      ? "Clips are written to " + clipFolderForVideo(state.video.path) + "."
      : "No video selected.";
  }

  function clipFolderForVideo(path) {
    var slash = path.lastIndexOf("/");
    var folder = slash === -1 ? "" : path.slice(0, slash + 1);
    var name = slash === -1 ? path : path.slice(slash + 1);
    var dot = name.lastIndexOf(".");
    if (dot > 0) {
      name = name.slice(0, dot);
    }
    return folder + name + "/clips";
  }

  function findClip(id) {
    return (
      state.clips.filter(function (clip) {
        return clip.id === id;
      })[0] || null
    );
  }

  function markDirty() {
    state.revision += 1;
    setSaveStatus("Unsaved", "dirty");
    if (state.saveTimer !== null) {
      window.clearTimeout(state.saveTimer);
    }
    state.saveTimer = window.setTimeout(saveNow, SAVE_DELAY);
  }

  function flushSave() {
    if (state.saveTimer === null) {
      return Promise.resolve();
    }
    window.clearTimeout(state.saveTimer);
    state.saveTimer = null;
    return saveNow();
  }

  async function saveNow() {
    if (!state.video) {
      return;
    }

    if (state.saveTimer !== null) {
      window.clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }

    var videoPath = state.video.path;
    var revision = state.revision;
    var clips = serializableClips();

    setSaveStatus("Saving…", "saving");

    try {
      var response = await fetch(
        "/api/clips?video=" + encodeURIComponent(videoPath),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ video: videoPath, clips: clips }),
        }
      );

      if (!response.ok) {
        var data = await response.json().catch(function () {
          return {};
        });
        throw new Error(data.error || "Could not save the clip JSON.");
      }

      updateVideoClipCount(videoPath, clips.length);
      if (revision === state.revision) {
        setSaveStatus("Saved", "saved");
      }
    } catch (error) {
      if (state.video && state.video.path === videoPath) {
        setSaveStatus(error.message || "Could not save", "error");
      }
    }
  }

  function serializableClips() {
    return state.clips.map(function (clip, index) {
      return {
        label: clip.label || "clip_" + (index + 1),
        start: round3(clip.start),
        end: round3(clip.end),
      };
    });
  }

  function updateVideoClipCount(path, count) {
    state.videos.forEach(function (info) {
      if (info.path !== path) {
        return;
      }
      info.clipCount = count;
      Array.prototype.forEach.call(el.videoSelect.options, function (option) {
        if (option.value === path) {
          option.textContent = videoOptionLabel(info);
        }
      });
    });
  }

  function setSaveStatus(text, kind) {
    el.saveText.textContent = text;
    el.saveStatus.className =
      "save-status" + (kind ? " is-" + kind : "");
  }

  function percent(time) {
    var length = viewLength();
    if (!state.duration || !length) {
      return 0;
    }
    return clamp(((time - state.viewStart) / length) * 100, 0, 100);
  }

  function mediaUrl(path) {
    return (
      "/media/" +
      path
        .split("/")
        .map(function (segment) {
          return encodeURIComponent(segment);
        })
        .join("/")
    );
  }

  function inputValue(value) {
    return String(Math.round(value * 1000) / 1000);
  }

  function round3(value) {
    return Math.round(value * 1000) / 1000;
  }

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  function makeId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "clip_" + Date.now() + "_" + Math.random().toString(16).slice(2);
  }

  function formatTime(seconds) {
    if (!Number.isFinite(seconds)) {
      return "--:--";
    }

    var total = Math.max(0, Math.round(seconds * 10) / 10);
    var hours = Math.floor(total / 3600);
    var minutes = Math.floor((total % 3600) / 60);
    var remaining = total - hours * 3600 - minutes * 60;
    var minuteText = String(minutes).padStart(2, "0");
    var secondText = remaining.toFixed(1).padStart(4, "0");

    if (hours > 0) {
      return hours + ":" + minuteText + ":" + secondText;
    }

    return minuteText + ":" + secondText;
  }
})();
