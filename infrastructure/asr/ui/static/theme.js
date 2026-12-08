(function () {
  try {
    var stored = localStorage.getItem("asr-theme");
    var theme = stored === "light" || stored === "dark"
      ? stored
      : (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    document.documentElement.dataset.theme = theme;
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#0a0a09" : "#f5f5f2");
  } catch (error) {
    document.documentElement.dataset.theme = "light";
  }
})();
