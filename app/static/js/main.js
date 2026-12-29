/* StudyMate core frontend utilities: theme, sidebar, CSRF fetch, notifications, heartbeat */
(function () {
  "use strict";

  const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  window.smFetch = function (url, options) {
    options = options || {};
    const headers = Object.assign(
      { "X-Requested-With": "XMLHttpRequest", Accept: "application/json" },
      options.headers || {}
    );
    if (CSRF) headers["X-CSRFToken"] = CSRF;
    let body = options.body;
    if (body && !(body instanceof FormData) && typeof body === "object") {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    return fetch(url, Object.assign({}, options, { headers: headers, body: body, credentials: "same-origin" })).then(
      async function (res) {
        let data = null;
        try { data = await res.json(); } catch (e) { data = { ok: false, error: "Unexpected server response." }; }
        return { ok: res.ok, status: res.status, data: data };
      }
    );
  };

  // ---------------- Theme ----------------
  const THEME_KEY = "sm_theme";
  function systemTheme() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  function applyTheme(theme, persist) {
    if (["light", "dark", "system"].indexOf(theme) === -1) theme = "light";
    const resolved = theme === "system" ? systemTheme() : theme;
    document.documentElement.setAttribute("data-bs-theme", resolved);
    document.documentElement.setAttribute("data-theme-mode", theme);
    if (persist !== false) {
      try { localStorage.setItem(THEME_KEY, theme); } catch (e) {}
    }
    document.querySelectorAll("[data-theme-choice]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-theme-choice") === theme);
      const chk = btn.querySelector(".theme-check");
      if (chk) chk.style.visibility = btn.getAttribute("data-theme-choice") === theme ? "visible" : "hidden";
    });
    const iconEl = document.getElementById("themeToggleIcon");
    if (iconEl) {
      iconEl.className = resolved === "dark" ? "bi bi-moon-stars-fill" : "bi bi-sun-fill";
    }
    window.dispatchEvent(new CustomEvent("sm-theme-changed", { detail: { theme: resolved } }));
  }

  function persistThemeToServer(theme) {
    if (!document.body.hasAttribute("data-authenticated")) return;
    const url = document.body.getAttribute("data-theme-api");
    if (url) window.smFetch(url, { method: "POST", body: { theme: theme } }).catch(function () {});
  }

  window.smApplyTheme = applyTheme;

  document.addEventListener("DOMContentLoaded", function () {
    // Set initial active state without overriding pre-paint theme
    let saved = null;
    try { saved = localStorage.getItem(THEME_KEY); } catch (e) {}
    const serverTheme = document.documentElement.getAttribute("data-server-theme") || "light";
    applyTheme(saved || serverTheme || "light", false);

    document.querySelectorAll("[data-theme-choice]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        const t = btn.getAttribute("data-theme-choice");
        applyTheme(t, true);
        persistThemeToServer(t);
      });
    });

    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        const current = document.documentElement.getAttribute("data-bs-theme");
        const next = current === "dark" ? "light" : "dark";
        applyTheme(next, true);
        persistThemeToServer(next);
      });
    });

    if (window.matchMedia) {
      window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
        if (document.documentElement.getAttribute("data-theme-mode") === "system") applyTheme("system", false);
      });
    }

    // ---------------- Sidebar ----------------
    try {
      if (window.innerWidth >= 992 && localStorage.getItem("sm_sidebar_collapsed") === "1") {
        document.body.classList.add("sidebar-collapsed");
      }
    } catch (e) {}

    document.querySelectorAll("[data-sidebar-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (window.innerWidth >= 992) {
          document.body.classList.toggle("sidebar-collapsed");
          try {
            localStorage.setItem("sm_sidebar_collapsed", document.body.classList.contains("sidebar-collapsed") ? "1" : "0");
          } catch (e) {}
        } else {
          document.body.classList.toggle("sidebar-open");
        }
      });
    });

    document.addEventListener("click", function (e) {
      if (window.innerWidth < 992 && document.body.classList.contains("sidebar-open")) {
        const sidebar = document.querySelector(".app-sidebar");
        const toggle = e.target.closest("[data-sidebar-toggle]");
        if (sidebar && !sidebar.contains(e.target) && !toggle) {
          document.body.classList.remove("sidebar-open");
        }
      }
    });

    document.querySelectorAll(".app-sidebar .side-link").forEach(function (link) {
      link.addEventListener("click", function () {
        if (window.innerWidth < 992) document.body.classList.remove("sidebar-open");
      });
    });

    // ---------------- Confirm dialogs & flash auto-dismiss ----------------
    document.addEventListener("submit", function (e) {
      const form = e.target;
      if (form && form.dataset && form.dataset.confirm) {
        if (!window.confirm(form.dataset.confirm)) {
          e.preventDefault();
        }
      }
    });

    setTimeout(function () {
      document.querySelectorAll(".alert-auto-dismiss").forEach(function (el) {
        if (window.bootstrap && bootstrap.Alert) bootstrap.Alert.getOrCreateInstance(el).close();
      });
    }, 6500);

    // ---------------- File input filename label & dropzone ----------------
    document.querySelectorAll('input[type="file"][data-label-target]').forEach(function (inp) {
      inp.addEventListener("change", function () {
        const target = document.querySelector(inp.getAttribute("data-label-target"));
        if (!target) return;
        if (inp.files && inp.files.length) {
          const names = Array.from(inp.files).map(function (f) {
            return f.name + " (" + (f.size / 1024 / 1024).toFixed(2) + " MB)";
          });
          target.textContent = names.join(", ");
          target.classList.remove("d-none");
        } else {
          target.textContent = "";
          target.classList.add("d-none");
        }
      });
    });

    document.querySelectorAll(".dropzone[data-input]").forEach(function (dz) {
      const inp = document.querySelector(dz.getAttribute("data-input"));
      if (!inp) return;
      dz.addEventListener("click", function () { inp.click(); });
      dz.addEventListener("dragover", function (e) { e.preventDefault(); dz.classList.add("dragover"); });
      dz.addEventListener("dragleave", function () { dz.classList.remove("dragover"); });
      dz.addEventListener("drop", function (e) {
        e.preventDefault();
        dz.classList.remove("dragover");
        if (e.dataTransfer && e.dataTransfer.files.length) {
          try { inp.files = e.dataTransfer.files; } catch (err) {}
          inp.dispatchEvent(new Event("change"));
        }
      });
    });

    // ---------------- Notifications live dropdown ----------------
    const notifToggle = document.getElementById("notifDropdownToggle");
    const notifList = document.getElementById("notifDropdownList");
    const notifBadge = document.getElementById("notifUnreadBadge");

    function updateBadge(count) {
      if (!notifBadge) return;
      if (count > 0) {
        notifBadge.textContent = count > 99 ? "99+" : String(count);
        notifBadge.classList.remove("d-none");
      } else {
        notifBadge.classList.add("d-none");
      }
    }

    function iconForType(type) {
      const map = {
        info: "bi-info-circle-fill text-primary",
        reminder: "bi-alarm-fill text-warning",
        exam: "bi-mortarboard-fill text-danger",
        quiz: "bi-patch-question-fill text-success",
        system: "bi-megaphone-fill text-purple",
        success: "bi-check-circle-fill text-success",
      };
      return map[type] || "bi-bell-fill text-primary";
    }

    function loadNotifications() {
      if (!notifList) return;
      fetch("/api/notifications", { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) return;
          updateBadge(data.unread_count);
          notifList.innerHTML = "";
          if (!data.items.length) {
            const empty = document.createElement("div");
            empty.className = "p-4 text-center text-muted small";
            empty.innerHTML = '<i class="bi bi-bell-slash d-block fs-3 mb-2"></i>You have no notifications yet.';
            notifList.appendChild(empty);
            return;
          }
          data.items.forEach(function (item) {
            const wrap = document.createElement("a");
            wrap.className = "notif-item" + (item.is_read ? "" : " unread");
            wrap.href = item.link_url && item.link_url.charAt(0) === "/" ? item.link_url : "/settings/notifications";
            const ic = document.createElement("div");
            ic.className = "mt-1";
            const i = document.createElement("i");
            i.className = "bi " + iconForType(item.type) + " fs-5";
            ic.appendChild(i);
            const body = document.createElement("div");
            body.className = "flex-grow-1 overflow-hidden";
            const title = document.createElement("div");
            title.className = "fw-semibold small text-truncate";
            title.textContent = item.title;
            const msg = document.createElement("div");
            msg.className = "small text-muted";
            msg.style.whiteSpace = "normal";
            msg.textContent = item.message.length > 95 ? item.message.slice(0, 95) + "..." : item.message;
            const time = document.createElement("div");
            time.className = "text-muted mt-1";
            time.style.fontSize = "0.72rem";
            time.textContent = item.created_at || "";
            body.appendChild(title);
            body.appendChild(msg);
            body.appendChild(time);
            wrap.appendChild(ic);
            wrap.appendChild(body);
            wrap.addEventListener("click", function () {
              if (!item.is_read && CSRF) {
                fetch("/api/notifications/" + item.id + "/read", {
                  method: "POST",
                  keepalive: true,
                  headers: { "X-CSRFToken": CSRF, "X-Requested-With": "XMLHttpRequest" },
                  credentials: "same-origin",
                }).catch(function () {});
              }
            });
            notifList.appendChild(wrap);
          });
        })
        .catch(function () {});
    }

    if (notifToggle) {
      notifToggle.addEventListener("click", function () {
        setTimeout(loadNotifications, 50);
      });
      notifToggle.addEventListener("shown.bs.dropdown", loadNotifications);
      notifToggle.addEventListener("click.bs.dropdown", loadNotifications);
    }

    document.querySelectorAll("[data-mark-all-read]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
        window.smFetch("/api/notifications/read-all", { method: "POST" }).then(function (res) {
          if (res.ok) {
            updateBadge(0);
            loadNotifications();
          }
        });
      });
    });

    // ---------------- Study time heartbeat ----------------
    const hbUrl = document.body.getAttribute("data-heartbeat-url");
    if (hbUrl) {
      setInterval(function () {
        if (document.visibilityState !== "visible") return;
        const payload = {
          seconds: 60,
          activity_type: document.body.getAttribute("data-activity-type") || "reading",
          document_id: document.body.getAttribute("data-doc-id") || null,
        };
        window.smFetch(hbUrl, { method: "POST", body: payload }).catch(function () {});
      }, 60000);
    }
  });
})();
