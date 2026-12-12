// Runs before the page draws, so a saved light theme doesn't flash dark first.
// A file of its own (not inline) so the page can forbid inline scripts.
try { const t = localStorage.getItem("aim-theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) {}
