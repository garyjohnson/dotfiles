/**
 * herdr-ui-blocked — bridges pi's blocking-dialog lifecycle to herdr's
 * `blocked` agent state.
 *
 * herdr's managed pi integration (herdr-agent-state.ts, overwritten on
 * `herdr integration install pi`) already knows how to report "blocked" — but
 * only when it receives the `herdr:blocked` event on pi's shared event bus,
 * and nothing emits that event. Its other hooks are agent_start / agent_settled,
 * which only cover the "working" / "idle" ends of a run.
 *
 * pi emits `ui_prompt_start` / `ui_prompt_end` around every blocking extension
 * dialog (ctx.ui.select / confirm / input / editor / custom), coalesced to one
 * outer span. That includes tool-guard confirmations, which happen mid-turn
 * while the agent is still active — so without this bridge the herdr pane stays
 * "working" for as long as the dialog waits on you.
 *
 * Lives beside herdr-agent-state.ts rather than inside it because herdr
 * manages (and overwrites) its own file.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function herdrUiBlocked(pi: ExtensionAPI) {
  pi.on("ui_prompt_start", (event) => {
    const title = typeof event.title === "string" ? event.title.trim() : "";
    const label = title ? title.split(/\r?\n/, 1)[0] : `Waiting for input (${event.kind})`;
    pi.events.emit("herdr:blocked", { active: true, label });
  });

  pi.on("ui_prompt_end", () => {
    pi.events.emit("herdr:blocked", { active: false });
  });
}
