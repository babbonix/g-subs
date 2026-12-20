(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var me = null;
  var jobs = [];
  var editing = null;
  var TONES = { done: "ok", failed: "danger", canceled: "", queued: "", uploading: "live", uploaded: "",
    extracting: "live", transcribing: "live" };
  var LABELS = {
    uploading: "in caricamento", uploaded: "caricato", extracting: "estraggo l'audio", queued: "in coda",
    transcribing: "trascrivo", done: "pronto", failed: "errore", canceled: "annullato"
  };

  function api(path, options) {
    options = options || {};
    var headers = Object.assign({ "x-gsubs": "1" }, options.headers || {});
    if (options.json !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(options.json);
    }
    return fetch(path, Object.assign({}, options, { headers: headers, credentials: "same-origin" })).then(function (res) {
      var type = res.headers.get("content-type") || "";
      var body = type.indexOf("json") >= 0 ? res.json() : res.text();
      return body.then(function (data) {
        if (!res.ok) {
          var err = new Error((data && data.error) || ("Errore " + res.status));
          err.status = res.status;
          throw err;
        }
        return data;
      });
    });
  }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") node.textContent = attrs[k];
      else if (k === "class") node.className = attrs[k];
      else if (k === "style") node.style.cssText = attrs[k];
      else if (k.slice(0, 2) === "on") node.addEventListener(k.slice(2), attrs[k]);
      else node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { if (c) node.appendChild(c); });
    return node;
  }

  function bytes(n) {
    if (n == null) return "–";
    var u = ["B", "KB", "MB", "GB", "TB"], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return n.toFixed(n < 10 && i ? 1 : 0).replace(".", ",") + " " + u[i];
  }

  function dur(s) {
    if (s == null || !isFinite(s)) return "";
    s = Math.round(s);
    if (s < 60) return s + " s";
    if (s < 3600) return Math.round(s / 60) + " min";
    return Math.floor(s / 3600) + " h " + Math.round((s % 3600) / 60) + " min";
  }

  function clock(t) {
    var m = Math.floor(t / 60), s = Math.floor(t % 60);
    return m + ":" + String(s).padStart(2, "0") + "," + String(Math.round((t % 1) * 10)).slice(0, 1);
  }

  // --- sign in -------------------------------------------------------------------

  function boot() {
    api("/api/me").then(function (data) {
      me = data;
      $("who").textContent = data.email;
      $("avatar").textContent = data.email.split(/[@._-]+/).filter(Boolean).slice(0, 2)
        .map(function (w) { return w[0].toUpperCase(); }).join("") || "•";
      $("app").hidden = false;
      $("origin").textContent = location.origin;
      $("all-wrap").hidden = !data.admin;
      fill($("language"), data.languages, "el");
      var presets = {};
      data.presets.forEach(function (p) { presets[p.id] = p.label; });
      fill($("preset"), presets, data.default_preset);
      try { $("glossary").value = localStorage.getItem("gsubs-glossary") || ""; } catch (e) {}
      refreshJobs();
      refreshStatus();
      loadTokens();
    }).catch(function (err) {
      $("signin").hidden = false;
      if (err.status === 403) {
        $("signin-msg").textContent = err.message;
        $("signin-link").hidden = true;
      }
      $("signin-link").href = "https://accounts.davideghiotto.it/login?next=" + encodeURIComponent(location.href);
    });
  }

  function fill(select, options, chosen) {
    select.textContent = "";
    Object.keys(options).forEach(function (k) {
      var o = el("option", { value: k, text: options[k] });
      if (k === chosen) o.selected = true;
      select.appendChild(o);
    });
  }

  // --- status --------------------------------------------------------------------

  function refreshStatus() {
    api("/api/status").then(function (s) {
      var c = s.sensors.cpu_c, g = s.sensors.gpu_c;
      $("s-temp").textContent = c != null ? Math.round(c) + " °C" : "–";
      $("s-temp").className = c != null && c >= s.pause_c - 5 ? "hot" : "";
      $("s-gpu").textContent = (g != null ? "GPU " + Math.round(g) + " °C" : "") + (s.paused ? " · in pausa per il caldo" : "");
      $("s-power").textContent = s.sensors.power_w != null ? Math.round(s.sensors.power_w) + " W" : "–";
      $("s-queue").textContent = s.queue ? s.queue + (s.queue === 1 ? " lavoro" : " lavori") : "libera";
      $("s-eta").textContent = s.queue ? dur(s.queue_audio) + " di audio, circa " + dur(s.queue_eta) : "";
      var d = s.disk;
      $("s-disk").textContent = bytes(d.used);
      $("s-disk-of").textContent = "di " + bytes(d.quota) + " · " + bytes(d.host_free) + " liberi sul disco";
      $("s-disk-bar").style.width = Math.min(100, (d.used / d.quota) * 100).toFixed(1) + "%";
    }).catch(function () {});
  }

  // --- uploads -------------------------------------------------------------------

  var queue = [];
  var uploading = false;

  function fileKey(f) { return [f.name, f.size, f.lastModified].join("|"); }
  function remembered(f) { try { return JSON.parse(localStorage.getItem("gsubs-up") || "{}")[fileKey(f)]; } catch (e) { return null; } }
  function remember(f, id) {
    try {
      var all = JSON.parse(localStorage.getItem("gsubs-up") || "{}");
      if (id) all[fileKey(f)] = id; else delete all[fileKey(f)];
      localStorage.setItem("gsubs-up", JSON.stringify(all));
    } catch (e) {}
  }

  function addFiles(list) {
    try { localStorage.setItem("gsubs-glossary", $("glossary").value); } catch (e) {}
    Array.prototype.forEach.call(list, function (file) {
      var bar = el("i");
      var note = el("span", { class: "muted small", text: "in attesa" });
      var item = el("li", {}, [
        el("div", { class: "line" }, [el("span", { class: "name", text: file.name }), note]),
        el("div", { class: "progress" }, [bar])
      ]);
      $("uploads").appendChild(item);
      queue.push({ file: file, bar: bar, note: note, item: item,
        language: $("language").value, preset: $("preset").value, glossary: $("glossary").value });
    });
    pump();
  }

  function pump() {
    if (uploading || !queue.length) return;
    uploading = true;
    var task = queue.shift();
    upload(task).then(function () {
      task.note.textContent = "caricato";
      setTimeout(function () { task.item.remove(); }, 4000);
    }).catch(function (err) {
      task.note.textContent = err.message;
      task.note.className = "err";
    }).then(function () {
      uploading = false;
      refreshJobs();
      pump();
    });
  }

  function upload(task) {
    var f = task.file;
    var previous = remembered(f);
    var start = previous
      ? api("/api/jobs/" + previous).then(function (j) { return j.status === "uploading" ? j : null; }).catch(function () { return null; })
      : Promise.resolve(null);
    return start.then(function (job) {
      if (job) { task.note.textContent = "riprendo il caricamento"; return job; }
      return api("/api/jobs", { method: "POST", json: {
        name: f.name, size: f.size, language: task.language, preset: task.preset, glossary: task.glossary } });
    }).then(function (job) {
      remember(f, job.id);
      refreshJobs();
      return sendFrom(task, job, job.received || 0, 0);
    }).then(function (job) {
      return api("/api/jobs/" + job.id + "/complete", { method: "POST" }).then(function () { remember(f, null); });
    });
  }

  function sendFrom(task, job, offset, failures) {
    var f = task.file;
    var size = me.chunk_bytes;
    if (offset >= f.size) return Promise.resolve(job);
    var piece = f.slice(offset, Math.min(offset + size, f.size));
    task.note.textContent = bytes(offset) + " di " + bytes(f.size);
    task.bar.style.width = ((offset / f.size) * 100).toFixed(1) + "%";
    return api("/api/jobs/" + job.id + "/upload?offset=" + offset, { method: "PUT", body: piece,
      headers: { "Content-Type": "application/octet-stream" } }).then(function (r) {
      task.bar.style.width = ((r.received / f.size) * 100).toFixed(1) + "%";
      return sendFrom(task, job, r.received, 0);
    }).catch(function (err) {
      if (err.status && err.status !== 409 && err.status < 500) throw err;
      if (failures >= 6) throw new Error("Connessione persa: riseleziona il file per riprendere.");
      task.note.textContent = "connessione persa, riprovo…";
      return new Promise(function (r) { setTimeout(r, 2000 * Math.pow(2, failures)); }).then(function () {
        return api("/api/jobs/" + job.id);
      }).then(function (fresh) { return sendFrom(task, job, fresh.received, failures + 1); });
    });
  }

  var drop = $("drop");
  $("files").addEventListener("change", function (e) { addFiles(e.target.files); e.target.value = ""; });
  ["dragenter", "dragover"].forEach(function (t) {
    drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.add("over"); });
  });
  ["dragleave", "drop"].forEach(function (t) {
    drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.remove("over"); });
  });
  drop.addEventListener("drop", function (e) { if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files); });

  // --- jobs ----------------------------------------------------------------------

  var jobsTimer = null;
  function refreshJobs() {
    clearTimeout(jobsTimer);
    api("/api/jobs" + ($("all").checked ? "?all=true" : "")).then(function (list) {
      jobs = list;
      renderJobs();
      var active = list.some(function (j) { return ["done", "failed", "canceled"].indexOf(j.status) < 0; });
      jobsTimer = setTimeout(refreshJobs, active ? 3000 : 20000);
    }).catch(function () { jobsTimer = setTimeout(refreshJobs, 10000); });
  }

  function renderJobs() {
    var ul = $("jobs");
    ul.textContent = "";
    $("empty").hidden = jobs.length > 0;
    jobs.forEach(function (j) {
      var info = [];
      if (j.duration) info.push(dur(j.duration) + " di audio");
      if (j.status === "transcribing") {
        info.push(Math.round(j.progress * 100) + "%");
        if (j.eta != null) info.push("ancora circa " + dur(j.eta));
      }
      if (j.status === "uploading") info.push(bytes(j.received) + " di " + bytes(j.size));
      if (j.status === "done" && j.stats && j.stats.wall) info.push("fatto in " + dur(j.stats.wall));
      if (me.admin && j.owner !== me.email) info.push(j.owner);
      var actions = el("div", { class: "actions" });
      if (j.status === "done") {
        actions.appendChild(el("a", { class: "btn sm primary", href: "/api/jobs/" + j.id + "/subtitles?format=srt", text: "Scarica .srt" }));
        actions.appendChild(el("a", { class: "btn sm ghost", href: "/api/jobs/" + j.id + "/subtitles?format=vtt", text: ".vtt" }));
        actions.appendChild(el("button", { class: "btn sm ghost", text: "Rivedi", onclick: function () { openEditor(j); } }));
      }
      if (["failed", "canceled", "done"].indexOf(j.status) >= 0 && !j.audio_deleted) {
        actions.appendChild(el("button", { class: "btn sm quiet", text: "Rifai", onclick: function () {
          act(j, "retry", "Trascrivere di nuovo? I sottotitoli attuali verranno sostituiti.");
        } }));
      }
      if (["uploaded", "extracting", "queued", "transcribing", "uploading"].indexOf(j.status) >= 0) {
        actions.appendChild(el("button", { class: "btn sm quiet", text: "Annulla", onclick: function () { act(j, "cancel"); } }));
      }
      actions.appendChild(el("button", { class: "btn sm quiet danger", text: "Elimina", onclick: function () { removeJob(j); } }));
      var progress = null;
      if (j.status === "transcribing" || j.status === "uploading") {
        var pct = j.status === "uploading" ? j.received / j.size : j.progress;
        progress = el("div", { class: "progress" }, [el("i", { style: "width:" + (pct * 100).toFixed(1) + "%" })]);
      }
      ul.appendChild(el("li", {}, [
        el("div", { class: "line" }, [
          el("span", { class: "name", text: j.name }),
          el("span", { class: "pill " + (TONES[j.status] || ""), text: LABELS[j.status] || j.status })
        ]),
        progress,
        el("div", { class: "muted small", text: info.join(" · ") + (j.note && j.status !== "done" ? (info.length ? " · " : "") + j.note : "") }),
        j.error ? el("div", { class: "err", text: j.error }) : null,
        actions
      ]));
    });
  }

  var confirming = null;
  function act(j, what, question) {
    if (question && confirming !== j.id + what) {
      confirming = j.id + what;
      flash(question + " Premi di nuovo per confermare.");
      return;
    }
    confirming = null;
    api("/api/jobs/" + j.id + "/" + what, { method: "POST" }).then(refreshJobs).catch(function (e) { flash(e.message); });
  }

  function removeJob(j) {
    if (confirming !== j.id + "del") {
      confirming = j.id + "del";
      flash("Eliminare «" + j.name + "» e i suoi sottotitoli? Premi di nuovo Elimina per confermare.");
      return;
    }
    confirming = null;
    api("/api/jobs/" + j.id, { method: "DELETE" }).then(function () {
      if (editing && editing.id === j.id) closeEditor();
      refreshJobs();
    }).catch(function (e) { flash(e.message); });
  }

  var flashTimer = null;
  function flash(text) {
    var bar = $("flash") || document.body.appendChild(el("div", { id: "flash", role: "status", class: "toast" }));
    bar.textContent = text;
    bar.hidden = false;
    clearTimeout(flashTimer);
    flashTimer = setTimeout(function () { bar.hidden = true; confirming = null; }, 5000);
  }

  $("all").addEventListener("change", refreshJobs);

  // --- review --------------------------------------------------------------------

  function openEditor(j) {
    api("/api/jobs/" + j.id + "/subtitles?format=json").then(function (cues) {
      editing = { id: j.id, cues: cues };
      $("ed-title").textContent = "Revisione · " + j.name;
      var flagged = cues.filter(function (c) { return c.problems.length; }).length;
      $("ed-count").textContent = cues.length + " righe, " + flagged + " da controllare";
      var ol = $("cues");
      ol.textContent = "";
      cues.forEach(function (c, i) {
        var area = el("textarea", { "aria-label": "Riga " + (i + 1) });
        area.value = c.text;
        area.addEventListener("input", function () { c.text = area.value; });
        ol.appendChild(el("li", { class: c.problems.length ? "flag" : "" }, [
          el("div", { class: "t" }, [
            document.createTextNode(clock(c.start)),
            el("br"),
            document.createTextNode(clock(c.end)),
            c.problems.length ? el("span", { class: "w", text: c.problems.join(", ") }) : null
          ]),
          area
        ]));
      });
      $("editor").hidden = false;
      $("editor").scrollIntoView({ behavior: "smooth" });
    }).catch(function (e) { flash(e.message); });
  }

  function closeEditor() { editing = null; $("editor").hidden = true; }

  $("ed-close").addEventListener("click", closeEditor);
  $("ed-save").addEventListener("click", function () {
    if (!editing) return;
    var body = editing.cues.map(function (c) { return { start: c.start, end: c.end, text: c.text }; });
    api("/api/jobs/" + editing.id + "/subtitles", { method: "PUT", json: body }).then(function (r) {
      flash("Salvato: " + r.count + " righe.");
    }).catch(function (e) { flash(e.message); });
  });

  // --- tokens --------------------------------------------------------------------

  function loadTokens() {
    api("/api/tokens").then(function (list) {
      var ul = $("tokens");
      ul.textContent = "";
      list.forEach(function (t) {
        var when = t.last_used ? "usato " + new Date(t.last_used * 1000).toLocaleDateString("it-IT") : "mai usato";
        ul.appendChild(el("li", {}, [
          el("span", { text: (t.label || "token") + " · " + when }),
          el("button", { class: "btn sm quiet danger", text: "Revoca", onclick: function () {
            api("/api/tokens/" + t.id, { method: "DELETE" }).then(loadTokens);
          } })
        ]));
      });
    }).catch(function () {});
  }

  $("token-new").addEventListener("click", function () {
    api("/api/tokens", { method: "POST", json: { label: $("token-label").value } }).then(function (t) {
      $("token-out").hidden = false;
      $("token-out").textContent = "Copialo adesso, non verrà più mostrato:\n" + t.token;
      $("token-label").value = "";
      loadTokens();
    }).catch(function (e) { flash(e.message); });
  });

  setInterval(function () { if (me && !document.hidden) refreshStatus(); }, 5000);
  boot();
})();
