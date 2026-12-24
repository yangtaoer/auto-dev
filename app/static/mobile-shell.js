/* Shared by all /mobile/ documents, including the standalone editors. */
(() => {
  "use strict";
  const main = document.body.classList.contains("phone");
  const user = window.__USER__;
  // WKWebView may not provide a native JavaScript confirmation delegate.
  window.mobileConfirm = (message, label = "确认") =>
    new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      dialog.className = "mobile-confirm";
      dialog.setAttribute("aria-label", label);
      dialog.innerHTML =
        '<p></p><form method="dialog"><button value="cancel" autofocus>取消</button><button value="confirm"></button></form>';
      dialog.querySelector("p").textContent = message;
      dialog.querySelector('[value="confirm"]').textContent = label;
      document.body.append(dialog);
      dialog.addEventListener(
        "close",
        () => {
          dialog.remove();
          resolve(dialog.returnValue === "confirm");
        },
        { once: true },
      );
      dialog.showModal();
    });
  const key = "autodev:mobile:origin";
  const returnTo = () => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(key));
      if (
        saved?.target === location.pathname + location.search &&
        saved.from?.startsWith("/mobile/#") &&
        (!user || user.id === saved.user)
      )
        return saved.from;
    } catch {
      /* Storage can be disabled in embedded browsers. */
    }
    return "/mobile/#home";
  };
  document.addEventListener(
    "click",
    (event) => {
      const link = event.target.closest("a");
      if (!link || event.defaultPrevented) return;
      if (link.hasAttribute("data-workspace-back")) {
        event.preventDefault();
        const origin = returnTo();
        if (
          history.length > 1 &&
          origin !== "/mobile/#home" &&
          new URLSearchParams(location.search).get("view") === "task"
        ) {
          history.back();
        } else location.replace(origin);
        return;
      }
      if (link.origin === location.origin && link.pathname === "/mobile/") {
        if (main && link.search) {
          try {
            const from = "/mobile/" + (location.hash || "#home");
            sessionStorage.setItem(
              key,
              JSON.stringify({ target: link.pathname + link.search, from, user: user.id }),
            );
          } catch {
            /* A deep link always has a fallback home button. */
          }
        }
        link.target = "_self";
      } else if (
        link.origin === location.origin &&
        /^\/api\/artifacts\/\d+$/.test(link.pathname) &&
        !link.search
      ) {
        link.target = "_self";
        link.setAttribute("download", "");
      } else if (!["https:", "http:"].includes(link.protocol) && link.protocol !== "blob:") {
        event.preventDefault();
      }
    },
    true,
  );

  // Do not reveal an old role's page when returning from the WebView's page cache.
  window.addEventListener("pagehide", (event) => {
    if (event.persisted) document.body.hidden = true;
  });
  window.addEventListener("pageshow", async (event) => {
    if (!event.persisted) return;
    try {
      const response = await fetch("/api/mobile/session", { cache: "no-store" });
      const current = response.ok && (await response.json()).user;
      if (user && current && user.id === current.id && user.role === current.role) {
        document.body.hidden = false;
        return;
      }
    } catch {
      /* Let the workspace surface its connection error. */
    }
    location.reload();
  });
  if (!window.switchView)
    window.switchView = (view) => {
      if (view === "workshop") location.assign("/mobile/?view=workshop");
    };
})();
