export default function (pi) {
  // Registered late, and only in the real terminal UI.
  pi.on("session_start", (_e, ctx) => ctx.ui.setFooter(() => {
    const off = pi.on("turn_end", () => {});
    return { render: () => ["footer"], invalidate() {}, dispose: off };
  }));
}
