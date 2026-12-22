// A fresh reminder at the end keeps the cached prefix. Details never reach the provider.
let n = 0;
export default function (pi) {
  pi.on("context", e => ({ messages: [...e.messages, { role: "user", content: `reminder ${++n}`, timestamp: 1 }] }));
  pi.on("tool_result", () => ({ details: { at: ++n } }));
  let open = 0;
  pi.on("before_provider_request", () => { open++; });
  pi.on("after_provider_response", () => { if (--open < 0) throw Error("response before request"); });
}
