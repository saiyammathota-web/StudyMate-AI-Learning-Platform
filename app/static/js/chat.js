/* AI PDF Chatbot client: streaming-like feedback, safe DOM rendering, sources & history */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    const cfgEl = document.getElementById("chat-config");
    const form = document.getElementById("chatForm");
    const input = document.getElementById("chatMessageInput");
    const messagesBox = document.getElementById("chatMessages");
    if (!cfgEl || !form || !input || !messagesBox) return;

    let config = {};
    try { config = JSON.parse(cfgEl.textContent); } catch (e) { return; }

    let sending = false;

    function scrollBottom() {
      requestAnimationFrame(function () {
        messagesBox.scrollTop = messagesBox.scrollHeight;
      });
    }

    function hideEmptyState() {
      const empty = document.getElementById("chatEmptyState");
      if (empty) empty.remove();
      const starters = document.getElementById("starterChipsBox");
      if (starters) starters.style.display = "none";
    }

    function appendUserBubble(text) {
      const row = document.createElement("div");
      row.className = "msg-row user animate-fade-up";
      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      bubble.textContent = text;
      row.appendChild(bubble);
      messagesBox.appendChild(row);
      scrollBottom();
    }

    function appendTypingBubble() {
      const row = document.createElement("div");
      row.className = "msg-row assistant";
      row.id = "typingIndicatorRow";
      row.innerHTML =
        '<div class="avatar-circle flex-shrink-0" style="width:36px;height:36px;font-size:0.85rem"><i class="bi bi-robot"></i></div>' +
        '<div class="msg-bubble"><div class="typing-dots"><span></span><span></span><span></span></div></div>';
      messagesBox.appendChild(row);
      scrollBottom();
      return row;
    }

    function buildSourcesContainer(sources) {
      const box = document.createElement("div");
      box.className = "mt-3 pt-2 border-top";
      if (sources && sources.length) {
        const label = document.createElement("div");
        label.className = "small fw-semibold text-muted mb-2";
        label.innerHTML = '<i class="bi bi-journal-text me-1"></i>Sources from your PDF (' + sources.length + "):";
        box.appendChild(label);

        const wrap = document.createElement("div");
        wrap.className = "d-flex flex-wrap gap-2";
        sources.forEach(function (s, idx) {
          const a = document.createElement("a");
          const docId = parseInt(s.document_id, 10) || 0;
          const pageNum = parseInt(s.page_number, 10) || 1;
          a.className = "source-chip";
          a.href = (config.previewUrlTemplate || "/documents/0/preview").replace("/0/", "/" + docId + "/") + "?page=" + pageNum;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.title = (s.snippet || "") + (s.document_title ? "\nDocument: " + s.document_title : "");
          a.innerHTML = '<i class="bi bi-file-earmark-pdf"></i>';
          const txt = document.createElement("span");
          txt.textContent = (sources.length > 1 && s.document_title && config.multiDoc ? s.document_title.slice(0, 14) + " · " : "") + "Page " + pageNum + (sources.length > 1 ? " #" + (idx + 1) : "");
          a.appendChild(txt);
          wrap.appendChild(a);
        });
        box.appendChild(wrap);
      }
      return box;
    }

    function appendAssistantBubble(msgData) {
      const row = document.createElement("div");
      row.className = "msg-row assistant animate-fade-up";
      const avatar = document.createElement("div");
      avatar.className = "avatar-circle flex-shrink-0";
      avatar.style.width = "36px";
      avatar.style.height = "36px";
      avatar.style.fontSize = "0.85rem";
      avatar.innerHTML = '<i class="bi bi-robot"></i>';

      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      const md = document.createElement("div");
      md.className = "md-body";
      // content_html is sanitized server-side with bleach allowlist
      md.innerHTML = msgData.content_html || "";
      bubble.appendChild(md);

      if (msgData.sources && msgData.sources.length) {
        bubble.appendChild(buildSourcesContainer(msgData.sources));
      }

      const meta = document.createElement("div");
      meta.className = "d-flex align-items-center gap-2 mt-2 small text-muted";
      const modelSpan = document.createElement("span");
      modelSpan.style.fontSize = "0.72rem";
      if (msgData.is_fallback || (msgData.model_used || "").indexOf("local-") === 0) {
        modelSpan.innerHTML = '<i class="bi bi-cpu me-1"></i>Local Extractive Engine';
      } else if (msgData.model_used === "system") {
        modelSpan.innerHTML = '<i class="bi bi-info-circle me-1"></i>StudyMate';
      } else {
        modelSpan.innerHTML = '<i class="bi bi-stars me-1"></i>Gemini AI';
      }
      meta.appendChild(modelSpan);
      bubble.appendChild(meta);

      row.appendChild(avatar);
      row.appendChild(bubble);
      messagesBox.appendChild(row);
      scrollBottom();
    }

    function sendCurrentMessage(presetText) {
      const message = (typeof presetText === "string" ? presetText : input.value).trim();
      if (!message || sending) return;

      if (message.length > 2000) {
        window.alert("Your message is too long (maximum 2,000 characters).");
        return;
      }

      sending = true;
      hideEmptyState();
      appendUserBubble(message);
      input.value = "";
      input.style.height = "auto";
      input.disabled = true;
      const submitBtn = document.getElementById("chatSubmitBtn");
      if (submitBtn) submitBtn.disabled = true;

      const typing = appendTypingBubble();

      window.smFetch(config.sendUrl, { method: "POST", body: { message: message } })
        .then(function (res) {
          if (typing.parentNode) typing.parentNode.removeChild(typing);
          if (res.ok && res.data && res.data.ok) {
            appendAssistantBubble(res.data.assistant_message);
            if (res.data.title) {
              document.querySelectorAll("[data-chat-title-label]").forEach(function (el) {
                el.textContent = res.data.title;
              });
              document.querySelectorAll('.chat-history-item.active [data-chat-item-title]').forEach(function (el) {
                el.textContent = res.data.title;
              });
            }
          } else {
            const errMsg = (res.data && res.data.error) || "Sorry, I could not process that request right now. Please try again.";
            appendAssistantBubble({ content_html: '<p class="text-danger mb-0"><i class="bi bi-exclamation-triangle me-2"></i></p>', sources: [] });
            const last = messagesBox.querySelector(".msg-row.assistant:last-child .md-body");
            if (last) {
              last.textContent = "";
              const p = document.createElement("p");
              p.className = "text-danger mb-0";
              p.textContent = errMsg;
              last.appendChild(p);
            }
          }
        })
        .catch(function () {
          if (typing.parentNode) typing.parentNode.removeChild(typing);
          appendAssistantBubble({ content_html: '<p class="text-danger mb-0">Network error while contacting the AI server. Please check your connection and try again.</p>', sources: [] });
        })
        .finally(function () {
          sending = false;
          input.disabled = false;
          if (submitBtn) submitBtn.disabled = false;
          input.focus();
        });
    }

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      sendCurrentMessage();
    });

    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendCurrentMessage();
      }
    });

    input.addEventListener("input", function () {
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 160) + "px";
    });

    document.querySelectorAll("[data-starter]").forEach(function (chip) {
      chip.addEventListener("click", function (e) {
        e.preventDefault();
        sendCurrentMessage(chip.getAttribute("data-starter"));
      });
    });

    scrollBottom();
    input.focus();
  });
})();
