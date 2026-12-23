// An animation that never ends.
export default function (pi) {
  let timer;
  pi.on("session_start", (_e, ctx) => {
    ctx.ui.setWidget("w", tui => { clearInterval(timer); timer = setInterval(() => tui.requestRender(), 80); return { render: () => ["w"], invalidate() {} }; });
  });
  pi.on("session_shutdown", () => clearInterval(timer));
}
