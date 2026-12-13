(function () {
  var presets = {
    classic: ["#0b0f14", "#e7eef6", "dark"],
    "executive-glass": ["#07080c", "#f6f1e6", "dark"],
    "tactical-hud": ["#06080b", "#e7fff4", "dark"],
    "daylight-editorial": ["#f7f5f0", "#141413", "light"],
    "nordic-minimal": ["#e7edf2", "#1c2833", "light"],
    "midnight-neon": ["#0c0618", "#f6efff", "dark"]
  };
  var accents = { gold: "#d4af6a", emerald: "#1f9d6a", cyan: "#22d3ee", violet: "#8b5cf6", cobalt: "#2f5fbe", amber: "#e09a2b" };
  var density = { compact: 1, comfortable: 1, spacious: 1 };
  var radius = { sharp: 1, balanced: 1, rounded: 1 };
  var nav = { sidebar: 1, "floating-rail": 1, "top-bar": 1 };
  var font = { system: 1, geometric: 1, editorial: 1, "mono-hud": 1 };
  try {
    var raw = localStorage.getItem("openjarvis-ui-theme");
    var cfg = raw ? JSON.parse(raw) : null;
    var id = cfg && presets[cfg.preset] ? cfg.preset : "classic";
    var meta = presets[id];
    var root = document.documentElement;
    root.setAttribute("data-oj-preset", id);
    root.setAttribute("data-oj-scheme", meta[2]);
    root.setAttribute("data-oj-density", cfg && density[cfg.density] ? cfg.density : "comfortable");
    root.setAttribute("data-oj-radius", cfg && radius[cfg.radius] ? cfg.radius : "balanced");
    root.setAttribute("data-oj-nav", cfg && nav[cfg.navStyle] ? cfg.navStyle : "sidebar");
    root.setAttribute("data-oj-font", cfg && font[cfg.fontPairing] ? cfg.fontPairing : "system");
    root.classList.add(meta[2] === "light" ? "light" : "dark");
    root.style.backgroundColor = meta[0];
    root.style.color = meta[1];
    var theme = document.querySelector('meta[name="theme-color"]');
    if (theme) theme.setAttribute("content", meta[0]);
    if (cfg && typeof cfg.accent === "string" && /^#[0-9a-fA-F]{6}$/.test(cfg.accent)) {
      root.style.setProperty("--oj-accent", cfg.accent);
    } else if (cfg && accents[cfg.accent]) {
      root.style.setProperty("--oj-accent", accents[cfg.accent]);
    }
  } catch (e) {}
})();
