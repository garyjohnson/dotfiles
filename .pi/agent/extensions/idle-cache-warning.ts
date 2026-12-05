/**
 * Context Cost Warnings Extension
 *
 * Two proactive warnings to keep DeepInfra prompt-cache costs under control:
 *
 * 1. Context-growth notice — fires once when context crosses NOTICE_TOKENS during
 *    active work, suggesting /compact before cold starts get expensive. Uses
 *    hysteresis (resets after compaction drops context below RESET_TOKENS) so it
 *    doesn't repeat every turn.
 *
 * 2. Idle cache-expiry warning — fires after IDLE_DELAY_MS of inactivity when
 *    context is above MIN_TOKENS, warning that the implicit prompt cache has
 *    likely expired and the next turn will be a full cold start.
 *
 * Only active in TUI/RPC modes (ctx.hasUI). No-ops in print/json modes.
 *
 * Configurable via environment variables:
 *   PI_CONTEXT_NOTICE_TOKENS  - growth-notice threshold (default: 250000)
 *   PI_CONTEXT_RESET_TOKENS   - hysteresis reset below this (default: 150000)
 *   PI_IDLE_WARN_DELAY_MS     - idle delay before cache warning (default: 300000 = 5 min)
 *   PI_IDLE_WARN_MIN_TOKENS   - minimum context for idle warning (default: 50000)
 */

import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

const IDLE_DELAY_MS = Number(process.env.PI_IDLE_WARN_DELAY_MS) || 5 * 60 * 1000;
const IDLE_MIN_TOKENS = Number(process.env.PI_IDLE_WARN_MIN_TOKENS) || 50_000;
const NOTICE_TOKENS = Number(process.env.PI_CONTEXT_NOTICE_TOKENS) || 250_000;
const RESET_TOKENS = Number(process.env.PI_CONTEXT_RESET_TOKENS) || 150_000;

function estColdCost(tokens: number, inputRatePerMillion: number): string {
	const cost = (tokens / 1_000_000) * inputRatePerMillion;
	return cost >= 0.01 ? `$${cost.toFixed(2)}` : "<$0.01";
}

export default function contextCostWarnings(pi: ExtensionAPI) {
	let idleTimer: ReturnType<typeof setTimeout> | null = null;
	let lastCtx: ExtensionContext | undefined;
	let growthWarned = false;

	function clearIdleTimer() {
		if (idleTimer) {
			clearTimeout(idleTimer);
			idleTimer = null;
		}
	}

	pi.on("session_start", async () => {
		clearIdleTimer();
		lastCtx = undefined;
		growthWarned = false;
	});

	pi.on("session_shutdown", async () => {
		clearIdleTimer();
	});

	// New run starting — cancel any pending idle warning
	pi.on("before_agent_start", async () => {
		clearIdleTimer();
	});

	// ── 1. Context-growth notice (fires during active work) ───────────────────

	pi.on("turn_end", async (_event, ctx) => {
		if (!ctx.hasUI || !ctx.model) return;

		const usage = ctx.getContextUsage();
		if (!usage || usage.tokens == null) return;

		// Hysteresis: reset after compaction drops context well below the notice threshold
		if (usage.tokens < RESET_TOKENS) {
			growthWarned = false;
			return;
		}

		if (!growthWarned && usage.tokens >= NOTICE_TOKENS) {
			growthWarned = true;
			const k = (usage.tokens / 1000).toFixed(0) + "k";
			const inputRate = ctx.model.cost?.input ?? 0;
			ctx.ui.notify(
				`Context at ${k} tokens — cold starts now cost ~${estColdCost(usage.tokens, inputRate)} ` +
					`at ${ctx.model.provider}/${ctx.model.id}. Consider /compact to keep costs down.`,
				"warning",
			);
		}
	});

	// ── 2. Idle cache-expiry warning (fires after inactivity) ──────────────────

	pi.on("agent_settled", async (_event, ctx) => {
		clearIdleTimer();
		lastCtx = ctx;

		if (!ctx.hasUI || !ctx.model) return;

		const usage = ctx.getContextUsage();
		if (!usage || usage.tokens == null) return;
		if (usage.tokens < IDLE_MIN_TOKENS) return;

		const tokens = usage.tokens;
		const model = ctx.model;
		const modelLabel = `${model.provider}/${model.id}`;
		const inputRate = model.cost?.input ?? 0;

		idleTimer = setTimeout(() => {
			const ctx2 = lastCtx;
			if (!ctx2 || !ctx2.hasUI) return;
			if (!ctx2.isIdle()) return;

			const k = (tokens / 1000).toFixed(0) + "k";
			ctx2.ui.notify(
				`Idle ${Math.round(IDLE_DELAY_MS / 60000)}min with ${k} context — cache likely expired. ` +
					`Next turn will be a cold start (~${estColdCost(tokens, inputRate)} at ${modelLabel} input rate). ` +
					`Run /compact to reset context cheaply.`,
				"warning",
			);
		}, IDLE_DELAY_MS);
	});
}
