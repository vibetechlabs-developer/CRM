const publicPaths = new Set([
  "/forms/new-business", "/forms/renewal", "/forms/changes", "/forms/urgent",
]);

export function getWaFormContext(search = window.location.search, pathname = window.location.pathname) {
  if (!publicPaths.has(pathname.replace(/\/$/, ""))) return { formattedPhone: "", payload: {} };
  const params = new URLSearchParams(search);
  const raw = params.get("phone") || "";
  const match = raw.match(/^(?:\+?1)?([0-9]{10})$/);
  const digits = match?.[1] || "";
  const ref = params.get("ref");
  return {
    formattedPhone: digits ? `(${digits.slice(0, 3)}) ${digits.slice(3, 6)}-${digits.slice(6)}` : "",
    payload: {
      ...(digits ? { wa_phone: digits } : {}),
      ...(ref && ref.length <= 255 ? { ref } : {}),
      ...(params.get("src") === "wa" ? { src: "wa" } : {}),
    },
  };
}
