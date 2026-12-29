/* StudyMate Chart.js helpers (theme-aware) */
(function () {
  "use strict";

  window.SMCharts = {
    gridColor: function () {
      return document.documentElement.getAttribute("data-bs-theme") === "dark"
        ? "rgba(148, 163, 184, 0.12)" : "rgba(100, 116, 139, 0.12)";
    },
    tickColor: function () {
      return document.documentElement.getAttribute("data-bs-theme") === "dark" ? "#94a3b8" : "#64748b";
    },
    baseOptions: function () {
      const self = this;
      return {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { position: "bottom", labels: { color: self.tickColor(), usePointStyle: true, boxWidth: 8, padding: 16 } },
          tooltip: { backgroundColor: "rgba(30, 41, 59, 0.92)", padding: 12, cornerRadius: 8 },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: self.tickColor(), maxRotation: 35 } },
          y: { beginAtZero: true, grid: { color: self.gridColor() }, ticks: { color: self.tickColor() } },
        },
      };
    },
    render: function (id, configFn) {
      const el = document.getElementById(id);
      if (!el || typeof Chart === "undefined") return null;
      const draw = function () {
        if (el._smChart) el._smChart.destroy();
        el._smChart = new Chart(el.getContext("2d"), configFn(this));
      }.bind(this);
      draw();
      window.addEventListener("sm-theme-changed", function () {
        draw();
      });
      return el._smChart;
    },
  };
})();
