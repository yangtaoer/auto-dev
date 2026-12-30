(() => {
  // Capture load errors before any media or stylesheet is requested.
  const root = document.documentElement;
  const base = root.dataset.officialRoot;
  const failed = new Set();
  function local(url) {
    if (!url?.startsWith(base)) return null;
    const path = url.slice(base.length);
    return path === "assets/autodev-app-icon.png" ? "/static/brand/autodev-app-icon.png" : "./" + path;
  }
  window.officialAsset = name => failed.has(name) ? "./assets/" + name : base + "assets/" + name;
  document.addEventListener("error", event => {
    const node = event.target;
    const original = node.src || node.href;
    const fallback = local(original);
    if (!fallback) return;
    if (node.tagName === "SCRIPT") {
      const script = document.createElement("script");
      script.type = "module";
      script.src = "./site.js?v=123";
      document.head.append(script);
    } else if (node.tagName === "LINK" && node.rel === "stylesheet") {
      for (const name of ["style", "exhibits", "story"]) {
        const style = document.createElement("link");
        style.rel = "stylesheet";
        style.href = "./" + name + ".css?v=123";
        document.head.append(style);
      }
    } else if (node.tagName === "IMG" || node.tagName === "VIDEO") {
      failed.add(original.split("/").pop());
      for (const link of document.links) if (link.href === original) link.href = fallback;
      if (node.tagName === "VIDEO") {
        event.stopImmediatePropagation();
        node.src = fallback;
        if (node.id === "brand-film" && document.documentElement.classList.contains("motion-live")) node.play().catch(() => {});
      } else node.src = fallback;
    } else if (node.tagName === "LINK" && node.rel === "icon") {
      node.href = fallback;
    }
  }, true);
})();
