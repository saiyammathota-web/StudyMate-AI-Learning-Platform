/* Quiz taking client: server-anchored timer, auto-submit, palette & local draft backup */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    const cfg = window.QUIZ_CONFIG;
    const form = document.getElementById("quizForm");
    if (!cfg || !form) return;

    let remaining = Math.max(0, parseInt(cfg.remaining_seconds, 10) || 0);
    let submitted = false;
    const storageKey = "sm_quiz_draft_" + cfg.attempt_id;
    const timerText = document.getElementById("quizTimerText");
    const timerBox = document.getElementById("quizTimerBox");

    function fmtTime(sec) {
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      return String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
    }

    function updateTimerDisplay() {
      if (timerText) timerText.textContent = fmtTime(Math.max(0, remaining));
      if (timerBox) timerBox.classList.toggle("danger", remaining <= 60);
    }

    function getAnswers() {
      const answers = {};
      form.querySelectorAll('input[type="radio"]:checked').forEach(function (radio) {
        const m = radio.name.match(/^q_(.+)$/);
        if (m) answers[m[1]] = parseInt(radio.value, 10);
      });
      return answers;
    }

    function saveDraft() {
      try { localStorage.setItem(storageKey, JSON.stringify(getAnswers())); } catch (e) {}
    }

    function refreshSelectionUI() {
      form.querySelectorAll(".quiz-question-card").forEach(function (card) {
        const qid = card.getAttribute("data-question-id");
        let checked = card.querySelector('input[type="radio"]:checked');
        card.querySelectorAll(".quiz-option").forEach(function (opt) {
          const inp = opt.querySelector('input[type="radio"]');
          opt.classList.toggle("selected", !!(inp && inp.checked));
        });
        const pal = document.querySelector('.palette-btn[data-target-question="' + qid + '"]');
        if (pal) pal.classList.toggle("answered", !!checked);
      });
      const answeredCount = Object.keys(getAnswers()).length;
      document.querySelectorAll("[data-answered-count]").forEach(function (el) {
        el.textContent = String(answeredCount);
      });
      document.querySelectorAll("[data-unanswered-count]").forEach(function (el) {
        el.textContent = String(Math.max(0, parseInt(cfg.total_questions, 10) - answeredCount));
      });
      saveDraft();
    }

    // Restore draft from accidental refresh
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) || "{}");
      Object.keys(saved).forEach(function (qid) {
        const radio = form.querySelector('input[name="q_' + qid + '"][value="' + saved[qid] + '"]');
        if (radio) radio.checked = true;
      });
    } catch (e) {}

    form.addEventListener("change", function (e) {
      if (e.target && e.target.type === "radio") refreshSelectionUI();
    });
    form.querySelectorAll(".quiz-option").forEach(function (opt) {
      opt.addEventListener("click", function () {
        const inp = opt.querySelector('input[type="radio"]');
        if (inp) { inp.checked = true; refreshSelectionUI(); }
      });
    });

    function goToQuestion(qid) {
      const card = document.getElementById("question-card-" + qid);
      if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
      document.querySelectorAll(".palette-btn").forEach(function (b) {
        b.classList.toggle("current", b.getAttribute("data-target-question") === String(qid));
      });
    }

    document.querySelectorAll("[data-target-question]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        goToQuestion(btn.getAttribute("data-target-question"));
      });
    });

    // Prev / Next navigation buttons
    const cards = Array.from(form.querySelectorAll(".quiz-question-card"));
    let currentIndex = 0;
    function updateCurrentFromScroll() {
      const top = window.scrollY || document.documentElement.scrollTop;
      let best = 0, bestDist = Infinity;
      cards.forEach(function (c, idx) {
        const rect = c.getBoundingClientRect();
        const dist = Math.abs(rect.top - 100);
        if (dist < bestDist) { bestDist = dist; best = idx; }
      });
      currentIndex = best;
      document.querySelectorAll(".palette-btn").forEach(function (b, idx) {
        b.classList.toggle("current", idx === currentIndex);
      });
    }
    window.addEventListener("scroll", updateCurrentFromScroll, { passive: true });

    const prevBtn = document.getElementById("quizPrevBtn");
    const nextBtn = document.getElementById("quizNextBtn");
    if (prevBtn) prevBtn.addEventListener("click", function () { if (currentIndex > 0) goToQuestion(cards[currentIndex - 1].getAttribute("data-question-id")); });
    if (nextBtn) nextBtn.addEventListener("click", function () { if (currentIndex < cards.length - 1) goToQuestion(cards[currentIndex + 1].getAttribute("data-question-id")); });

    window.smSubmitQuiz = function (isAuto) {
      if (submitted) return;
      const answers = getAnswers();
      const unanswered = parseInt(cfg.total_questions, 10) - Object.keys(answers).length;
      if (!isAuto && unanswered > 0) {
        if (!window.confirm("You still have " + unanswered + " unanswered question(s). Submit your quiz anyway?")) {
          return;
        }
      } else if (!isAuto) {
        if (!window.confirm("Submit your quiz now? You will see your score and explanations immediately.")) {
          return;
        }
      }
      submitted = true;
      try { localStorage.removeItem(storageKey); } catch (e) {}
      form.querySelectorAll('button[type="submit"]').forEach(function (b) { b.disabled = true; b.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Submitting...'; });
      // Native form POST: robust, CSRF-protected via hidden token, works with server-side grading
      HTMLFormElement.prototype.submit.call(form);
    };

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      window.smSubmitQuiz(false);
    });

    document.querySelectorAll("[data-auto-submit-quiz]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        window.smSubmitQuiz(false);
      });
    });

    refreshSelectionUI();
    updateTimerDisplay();
    updateCurrentFromScroll();

    setInterval(function () {
      if (submitted) return;
      remaining -= 1;
      updateTimerDisplay();
      if (remaining <= 0) {
        window.smSubmitQuiz(true);
      }
    }, 1000);
  });
})();
