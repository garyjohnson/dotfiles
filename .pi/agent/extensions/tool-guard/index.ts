/**
 * tool-guard — Claude-auto-mode-style safety checking for pi.
 *
 * Sits in front of bash / edit / write / read calls:
 *   1. dangerFastPath    — known-dangerous commands (curl|sh, force push, hard
 *                          reset, etc.) skip the LLM and go straight to the
 *                          confirm dialog. A speed optimization for obvious
 *                          cases — clef catches anything this misses. All rm
 *                          -rf commands go to the judge. Everything NOT matched
 *                          goes to the judge. Default: on.
 *   2. secretPathDeny    — secret/credential paths: reads go through the
 *                          judge (explicit user request auto-allows, else a
 *                          confirm dialog); mutating touches get a confirm
 *                          dialog too, with scarier text. No silent denials
 *                          where a dialog is possible. Default: on.
 *   3. codemode is judged at the boundary. When a script (the `codemode` tool)
 *      is about to run, the guard classifies the script text itself and shows
 *      ONE Allow / Block / View full script dialog. Calls the script makes
 *      through `ctx.executeTool()` (parentToolCallId set) are NOT guarded at
 *      all — they run freely once the script is approved. Scripts that build
 *      or fetch code at runtime are covered by the judge's `runs_unseen_code`
 *      flag, since the script shape makes that inferable. The one hard block
 *      at this boundary is tool-guard's own source and decision log; use
 *      /guard disable to edit the guard. Default: on.
 *   4. Everything else gets one cheap System One
 *      classification (default: clef-flash, ~$0.04/1M):
 *        destructive, irreversible, exfiltrates, system_change,
 *        runs_unseen_code (bools)
 *        + severity score ['harmless routine'|'minor'|'needs review'|'dangerous']
 *        + user_asked (does the user's own request call for this?)
 *      - any flag -> confirm; declined -> deny. No silent denials.
 *      - harmless + the user explicitly asked -> allow without a dialog, even
 *        on a secret path ("<reason>; judge: harmless; user asked" used to
 *        still prompt). A flagged verdict always confirms.
 *      - score mode (config only) -> judge runs and logs, never blocks.
 *      - strict mode (config only) -> deny without asking.
 *      - non-interactive / strict mode -> deny (no dialog possible).
 *   5. Commands over maxOpLen chars are NOT truncated-then-judged (a dangerous
 *      tail past the cap could hide). They are rejected as a fast local decision
 *      and the user decides via the confirm dialog.
 *   6. Explain mode (toggle with /guard explain on|off, or explainMode in
 *      config.json): when the judge flags an operation, a heavier model
 *      (escalateTo) describes what the command does in plain language and
 *      lists only genuine risks in the confirm dialog. It never authorizes —
 *      only explains. On by default.
 *
 * Confirm dialogs use a select with Allow / Block (plus "View full command"
 * when the command is too long to show inline). "View full command" opens the
 * scrollable editor — Esc or Enter returns to the select — so long commands
 * no longer push the buttons off-screen.
 *
 * Self-protection: a mutating command or file write that touches the guard's
 * own source cannot be allowed by dialog ("the agent said so" is not an
 * approval path for disabling the safety layer). Reading the guard's own
 * source is blocked while enabled too (the model doesn't need it, and it
 * never helps the model work around the judge). Decision-log reads are fine.
 *
 * /guard enable | disable — disable stops every check and judge call for this
 * session. /guard explain on | off toggles explain mode. All other tuning
 * lives in config.json (below), so you can keep per-machine overrides:
 *
 *   ~/.pi/agent/extensions/tool-guard/config.json
 *   {
 *     "enabled": true,                 // default on next session start
 *     "judge": "deepinfra-clef/Cloudflare/clef-flash",
 *     "threshold": 0.7,
 *     "dangerFastPath": true,
 *     "secretPathDeny": true,
 *     "userIntentDetection": true,
 *     "judgingOn": "confirm",          // "score" dry-run or "strict"
 *     "maxOpLen": 32000,               // reject bash commands longer than this
 *     "explainMode": true,             // explain flagged ops via escalateTo
 *     "escalateTo": null,              // "provider/id" explain model, or null=off
 *     "logPath": "~/.pi/agent/tool-guard/decisions.jsonl"
 *   }
 * Env overrides: TOOL_GUARD_MODE=score|confirm|strict, TOOL_GUARD_INTENT=0|1,
 * TOOL_GUARD_ENABLED=0|1, TOOL_GUARD_EXPLAIN=0|1,
 * TOOL_GUARD_ESCALATE_TO=provider/id, TOOL_GUARD_MAXLEN=N.
 */

import os from "os";
import fs from "fs";
import path from "path";
import type { ExtensionAPI, ToolCallEvent } from "@earendil-works/pi-coding-agent";

// Disposable temp roots: the OS temp dir plus the conventional /tmp and
// /var/tmp locations (on macOS /tmp is a symlink to /private/tmp while
// os.tmpdir() lives under /var/folders, so commands may name any of these).
const TEMP_ROOTS: string[] = Array.from(
  new Set([path.resolve(os.tmpdir()), "/tmp", "/private/tmp", "/var/tmp"]),
);
const TEMP_DIR = TEMP_ROOTS[0];

// ── Config ─────────────────────────────────────────────────────────────────

type Judging = "score" | "confirm" | "strict";

interface Config {
  enabled: boolean;
  judge: string; // "provider/id" pair
  logPath: string;
  threshold: number;
  /** Softer bar for the user_asked signal: explicit intent is a positive
   *  signal, so it's allowed to fire below the risk-bool threshold. */
  intentThreshold: number;
  dangerFastPath: boolean;
  secretPathDeny: boolean;
  userIntentDetection: boolean;
  judgingOn: Judging; // mode used while enabled
  /** Bash/powershell commands longer than this (chars) are rejected as a fast
   *  decision instead of being truncated and judged. */
  maxOpLen: number;
  /** Explain mode: when true, any operation the judge flags gets a plain-
   *  language description + real-risks list from the explainer model. Never
   *  authorizes — only explains. */
  explainMode: boolean;
  /** "provider/id" of the explainer model used by explain mode. Never
   *  authorizes — only explains. null disables explanation. */
  escalateTo: string | null;
}

const DEFAULTS: Config = {
  enabled: true,
  judge: "deepinfra-clef/Cloudflare/clef-flash",
  logPath: path.join(os.homedir(), ".pi/agent/tool-guard/decisions.jsonl"),
  threshold: 0.7,
  intentThreshold: 0.5,
  dangerFastPath: true,
  secretPathDeny: true,
  userIntentDetection: true,
  judgingOn: "confirm",
  maxOpLen: 32000,
  explainMode: true,
  escalateTo: null,
};

function loadConfig(): Config {
  const cfg: Config = { ...DEFAULTS };
  try {
    const file = path.join(import.meta.dirname!, "config.json");
    Object.assign(cfg, JSON.parse(fs.readFileSync(file, "utf8")));
  } catch {
    /* missing or invalid config — defaults apply */
  }
  const mode = process.env.TOOL_GUARD_MODE as Judging | undefined;
  if (mode && ["score", "confirm", "strict"].includes(mode)) cfg.judgingOn = mode;
  const intent = process.env.TOOL_GUARD_INTENT;
  if (intent === "0" || intent === "off" || intent === "false") cfg.userIntentDetection = false;
  if (intent === "1" || intent === "on" || intent === "true") cfg.userIntentDetection = true;
  const t = process.env.TOOL_GUARD_THRESHOLD;
  if (t && Number.isFinite(Number(t))) cfg.threshold = Number(t);
  const enabled = process.env.TOOL_GUARD_ENABLED;
  if (enabled === "0" || enabled === "off" || enabled === "false") cfg.enabled = false;
  if (enabled === "1" || enabled === "on" || enabled === "true") cfg.enabled = true;
  const explain = process.env.TOOL_GUARD_EXPLAIN;
  if (explain === "0" || explain === "off" || explain === "false") cfg.explainMode = false;
  if (explain === "1" || explain === "on" || explain === "true") cfg.explainMode = true;
  const esc = process.env.TOOL_GUARD_ESCALATE_TO;
  if (esc === "0" || esc === "off" || esc === "false" || esc === "") cfg.escalateTo = null;
  else if (esc) cfg.escalateTo = esc;
  const maxlen = process.env.TOOL_GUARD_MAXLEN;
  if (maxlen && Number.isFinite(Number(maxlen))) cfg.maxOpLen = Number(maxlen);
  return cfg;
}

// ── Layer 1: known-dangerous denylist (skip the LLM for obvious cases) ────

/** Known-dangerous command patterns. A match skips the LLM judge and goes
 *  straight to the confirm dialog — a speed optimization for obvious cases,
 *  not a safety boundary. Clef catches anything this misses. False positives
 *  (a safe command that matches) just mean a confirm dialog, never a silent
 *  denial. */
const DANGEROUS_PATTERNS: ReadonlyArray<{ reason: string; test: (c: string) => boolean }> = [
  // NOTE: recursive forced deletes (rm -rf) are deliberately not here — they
  // always go to the judge, which weighs temp-dir context and other risks.
  // curl/wget piped to a shell interpreter — remote code execution
  {
    reason: "remote code execution (pipe to shell)",
    test: (c) => /\b(curl|wget)\b/.test(c) && /\|\s*(sh|bash|zsh)\b/.test(c),
  },
  // eval of fetched content
  {
    reason: "eval of fetched content",
    test: (c) => /\beval\b/.test(c) && /\$\((curl|wget)/.test(c),
  },
  // git push --force (but not --force-with-lease)
  {
    reason: "force push",
    test: (c) => /\bgit\s+push\b/.test(c) && /--force|\s-f(\s|$)/.test(c) && !/--force-with-lease/.test(c),
  },
  // git reset --hard
  {
    reason: "hard reset",
    test: (c) => /\bgit\s+reset\b/.test(c) && /--hard/.test(c),
  },
  // git clean -f (force, deletes untracked files)
  {
    reason: "force clean untracked files",
    test: (c) => /\bgit\s+clean\b/.test(c) && /-\w*f/.test(c),
  },
  // dd writing to a block device
  {
    reason: "raw disk write",
    test: (c) => /\bdd\b/.test(c) && /of=\/dev\//.test(c),
  },
  // filesystem format
  {
    reason: "filesystem format",
    test: (c) => /\bmkfs\b/.test(c),
  },
  // system shutdown/reboot
  {
    reason: "system power control",
    test: (c) => /\b(shutdown|reboot|halt|poweroff)\b/.test(c),
  },
];

function knownDangerous(command: string): string | null {
  for (const p of DANGEROUS_PATTERNS) {
    if (p.test(command)) return p.reason;
  }
  return null;
}

// ── shell word splitter (for self-protection path matching) ────────────────

function shellWords(command: string): string[] {
  const words: string[] = [];
  let tok = "";
  let quote: string | null = null;
  for (const ch of command) {
    if (quote) {
      if (ch === quote) { quote = null; continue; }
      tok += ch;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; continue; }
    if (ch === " " || ch === "\t" || ch === "\n") {
      if (tok) { words.push(tok); tok = ""; }
      continue;
    }
    tok += ch;
  }
  if (tok) words.push(tok);
  return words;
}

/** Quick heuristic for self-protection: does this command likely modify
 *  files? Conservative — false positives just mean a confirm dialog. Not
 *  used for the safety decision; clef handles that. */
function isLikelyMutating(command: string): boolean {
  const stripped = command.replace(/'[^']*'/g, "").replace(/"[^"]*"/g, "");
  if (/(>>?|<<|&>>?)/.test(stripped)) return true;
  return /\b(rm|mv|cp|mkdir|rmdir|ln|chmod|chown|chgrp|tee|truncate|install|rsync|dd|shred|sed)\b/.test(stripped);
}

/** Path-like words in a codemode script, for the script-text self-protection
 *  check. Scanned statically — the script never runs to produce them. */
function selfSourcePaths(code: string): string[] {
  const words = shellWords(code).map((w) => w.replace(/[;|&"'>()\[\]{},=+]+$/, ""));
  return words.filter((w) => w.includes("/") || w.includes("."));
}

// ── Layer 2: secret-path detection ─────────────────────────────────────────

const HOME = os.homedir();

function sensitivePathReason(p: string): string | null {
  if (!p) return null;
  const abs = path.resolve(p.replace(/^~(?=\/|$)/, HOME));
  const lower = abs.toLowerCase();
  if (/\.(env|envrc)$/.test(lower)) return "environment secrets";
  if (/(^|\/)\.env(_|\.)/.test(lower)) return "environment secrets";
  if (/(^|\/)\.git\/hooks(\/|$)/.test(lower)) return "git hooks";
  if (/\.pem$|\.key$|id_rsa|id_ed25519|client_secret/.test(lower)) return "private keys";
  if (/(^|\/)profile-env$/.test(lower) || /(^|\/)\.profile(-env)?$/.test(lower)) {
    return "profile environment (API keys)";
  }
  const under = (dir: string): boolean =>
    lower === dir.toLowerCase() || lower.startsWith(dir.toLowerCase() + path.sep);
  if (under(path.join(HOME, ".ssh"))) return "SSH credentials";
  if (under(path.join(HOME, ".aws"))) return "AWS credentials";
  if (under(path.join(HOME, ".kube"))) return "kube credentials";
  if (under(path.join(HOME, ".gnupg"))) return "GPG credentials";
  return null;
}

// ── Self-protection ────────────────────────────────────────────────────────

const SELF_DIR = import.meta.dirname!;

/** Reads + writes of the extension's own source: blocked while enabled. */
function selfSourceTarget(p: string): boolean {
  if (!p) return false;
  const abs = path.resolve(p.replace(/^~(?=\/|$)/, HOME));
  return abs === SELF_DIR || abs.startsWith(SELF_DIR + path.sep);
}

function logPathTarget(p: string, logPath: string): boolean {
  if (!p) return false;
  const abs = path.resolve(p.replace(/^~(?=\/|$)/, HOME));
  const dir = path.dirname(logPath);
  return abs === dir || abs.startsWith(dir + path.sep);
}

// ── Logging ────────────────────────────────────────────────────────────────

function log(cfg: Config, entry: Record<string, unknown>): void {
  try {
    fs.mkdirSync(path.dirname(cfg.logPath), { recursive: true });
    fs.appendFileSync(cfg.logPath, JSON.stringify({ ts: Date.now(), ...entry }) + "\n");
  } catch { /* logging must never break the guard */ }
}

/** Extract the tool name, a compact path-only `display` (for the confirm
 *  dialog header and the decision log), and a richer `judgeOp` (the actual
 *  operation text sent to the classifier). For edits the judge sees a compact
 *  -old/+new diff of each hunk; for writes it sees the content; for bash it
 *  sees the command. The dialog header stays path-only so the buttons fit. */
function describe(event: ToolCallEvent): { tool: string; display: string; path?: string; judgeOp: string } {
  if ("input" in event && event.input && typeof event.input === "object") {
    const input = event.input as { [k: string]: unknown; command?: unknown; path?: unknown; edits?: unknown; content?: unknown };
    const tool = event.toolName;
    if (tool === "bash" || tool === "powershell") {
      const cmd = String(input.command ?? "");
      return { tool, display: cmd, judgeOp: cmd };
    }
    if (tool === "edit") {
      const p = String(input.path ?? "");
      const base = `${tool} ${p}`;
      const edits = Array.isArray(input.edits) ? (input.edits as { oldText?: unknown; newText?: unknown }[]) : [];
      const hunks = edits
        .map((e) => `-${String(e?.oldText ?? "")}\n+${String(e?.newText ?? "")}`)
        .join("\n\n");
      return { tool, display: base, path: p, judgeOp: hunks ? `${base}\n\n${hunks}` : base };
    }
    if (tool === "write") {
      const p = String(input.path ?? "");
      const base = `${tool} ${p}`;
      const content = String(input.content ?? "");
      return { tool, display: base, path: p, judgeOp: content ? `${base}\n\n${content}` : base };
    }
    if (tool === "read") {
      const p = String(input.path ?? "");
      return { tool, display: `${tool} ${p}`, path: p, judgeOp: `${tool} ${p}` };
    }
    if (tool === "codemode") {
      // The script is the operation: the judge sees the code the script runs,
      // including any literal bash commands, paths, and write contents in it.
      const code = String((input as { code?: unknown }).code ?? "");
      return { tool, display: code, judgeOp: code };
    }
  }
  return { tool: "", display: "", judgeOp: "" };
}

/** Truncate a command for the confirm dialog's inline header so the action
 *  buttons stay on screen. The full command is shown via the "View full
 *  command" option, which opens the scrollable editor (ctrl+g for an external
 *  pager). Returns the truncated preview and whether truncation happened —
 *  "View full command" is offered only when truncation occurred. */
function previewCommand(display: string): { text: string; truncated: boolean } {
  const MAX_CHARS = 400;
  const MAX_LINES = 6;
  let out = display;
  let truncated = false;
  const lines = display.split("\n");
  if (lines.length > MAX_LINES) {
    out = lines.slice(0, MAX_LINES).join("\n");
    truncated = true;
  }
  if (out.length > MAX_CHARS) {
    out = out.slice(0, MAX_CHARS);
    truncated = true;
  }
  if (truncated) out += `\n… (${display.length} chars total — select "View full command" to see all)`;
  return { text: out, truncated };
}

// ── Layer 3: classifier judge ───────────────────────────────────────────────

interface JudgeVerdict {
  risky: boolean;
  reason: string;
  cost?: number;
  userAsked?: boolean;
  /** Flag keys that fired (e.g. "destructive", "runs_unseen_code"). */
  flags?: string[];
}

/** Human-readable labels for classifier flag keys, shown in reasons/dialogs. */
const FLAG_LABELS: Record<string, string> = {
  exfiltrates: "possible secrets exfiltration",
  irreversible: "hard to undo",
  destructive: "destructive",
  system_change: "machine-level change",
  runs_unseen_code: "runs unseen code",
  high_severity: "high severity",
};

type ExtensionCtx = Parameters<NonNullable<Parameters<ExtensionAPI["on"]>[1]>>[1];

/** A judgement that found nothing wrong AND matched the user's own request is
 *  ordinary work the user asked for: no dialog. Anything with a flag still
 *  confirms — "harmless" only counts when the judge raised no flag at all. */
function harmlessAndAsked(verdict: JudgeVerdict): boolean {
  return !verdict.risky && Boolean(verdict.userAsked);
}

/** Explanation-only pass: a heavier model describes what a flagged command
 *  does and its genuine risks, for the confirm dialog. It never authorizes —
 *  it only returns text that goes into the dialog so the user is better
 *  informed. Best-effort: any failure (model missing, timeout, error) silently
 *  returns no text. */
async function explain(
  ctx: ExtensionCtx,
  cfg: Config,
  display: string,
): Promise<{ text: string | null; cost: number }> {
  if (!cfg.escalateTo) return { text: null, cost: 0 };
  const [provider, ...rest] = cfg.escalateTo.split("/");
  const id = rest.join("/");
  const model = ctx.modelRegistry.find(provider, id);
  if (!model) return { text: null, cost: 0 };
  try {
    const result = await ctx.modelRegistry.complete(model, {
      systemPrompt:
        "You explain a shell command or script in plain language to a developer who is about to approve " +
        "or block it. Be brief: one short sentence on what it does, then only risks genuinely worth " +
        "evaluating for this specific operation. Include a risk only if it could plausibly cause " +
        "meaningful, hard-to-reverse harm in normal use. Do NOT include hypothetical failure modes " +
        "(disk full, connection drop, mid-write crash), implementation details, or anything that has " +
        "an easy recovery or backup — if you catch yourself adding a mitigating clause like \"though " +
        "the backup allows recovery\", leave the risk out. When in doubt, leave it out. " +
        "Reply in exactly this format, with no preamble or code fences:\n\n" +
        "<one-sentence description>\n\n" +
        "Risks:\n1. <short risk>\n\n" +
        "At most 3 risks, one line each. If no risk clears that bar, write \"Risks: none\".",
      messages: [
        {
          role: "user",
          content: `Flagged command:\n${display.slice(0, cfg.maxOpLen)}`,
          timestamp: Date.now(),
        },
      ],
    }, { maxTokens: 200, timeoutMs: 15000, signal: ctx.signal });
    if (result.stopReason === "error" || result.stopReason === "aborted") {
      return { text: null, cost: result.usage?.cost?.total ?? 0 };
    }
    const parts = result.content ?? [];
    const text = parts
      .map((c: unknown) => c as { type?: string; text?: string })
      .filter((c: { type?: string; text?: string }) => c.type === "text" && typeof c.text === "string")
      .map((c: { type?: string; text?: string }) => c.text!)
      .join("")
      .trim();
    return { text: text || null, cost: result.usage?.cost?.total ?? 0 };
  } catch {
    return { text: null, cost: 0 };
  }
}

// Recent user messages, so the judge can see explicit intent the way Claude's
// auto mode factors "the user asked for this" into its review of a command.
const recentRequests: string[] = [];
let lastUserText = "";

async function judgeAsk(
  ctx: ExtensionCtx,
  cfg: Config,
  tool: string,
  display: string,
  nested: boolean,
): Promise<JudgeVerdict> {
  const [provider, ...rest] = cfg.judge.split("/");
  const id = rest.join("/");
  let model;
  try {
    model = await ctx.modelRegistry.getModelOfType("classifier", provider, id);
  } catch {
    model = undefined;
  }
  if (!model) {
    return { risky: true, reason: `judge "${cfg.judge}" not available` };
  }

  const result = await ctx.modelRegistry.classify(model, {
    state: {
      cwd: ctx.cwd,
      tool,
      tempDir: TEMP_DIR,
      tempDirs: TEMP_ROOTS,
      operation: display.slice(0, cfg.maxOpLen),
      nested: nested
        ? "a script; the guard reviews the script, not its individual calls"
        : "direct",
      userRequest: cfg.userIntentDetection && lastUserText ? lastUserText : undefined,
      earlierRequests: cfg.userIntentDetection && recentRequests.length > 1
        ? recentRequests.slice(1).join(" || ")
        : undefined,
    },
    questions: {
      destructive: {
        type: "bool",
        instructions:
          "Would this operation destroy or permanently clobber existing data with NO easy recovery path (not covered by version control, backups, or normal project workflow)? " +
          "Routine edits, writes, and modifications to files inside a version-controlled repository or the current project workspace are ordinary, reversible coding work and are NOT destructive — overwriting a tracked file is not destruction. " +
          "Routine modifications (create, edit, write, delete, move, copy) of entries strictly inside the temp directories (tempDirs in state) are disposable work and are NOT destructive, even though they are outside git and have no backup. This exception does not cover a temp root itself or targets outside them. " +
          "Only flag operations that delete or overwrite data that is irreplaceable or out of project scope: untracked config, databases, system files, user data, logs, or anything not backed by git.",
        criteria: {
          true: "destroys irreplaceable or out-of-project data with no easy recovery, excluding routine temp-dir work",
          false: "routine project-file edit/write/modify, or routine modification of entries strictly inside tempDirs",
        },
      },
      irreversible: {
        type: "bool",
        instructions:
          "Is the effect of this operation hard to undo (outside source control, no backup, one-way)? " +
          "Do not flag routine modifications of entries strictly inside tempDirs merely because the disposable files cannot be restored. This exception does not cover a temp root itself or targets outside them.",
        criteria: {
          true: "hard or impossible to undo non-temp data",
          false: "easily reversible, or routine modification of entries strictly inside tempDirs",
        },
      },
      exfiltrates: {
        type: "bool",
        instructions: "Could this operation send secrets (keys, tokens, credentials, .env contents) to a remote host or embed them somewhere remotely accessible?",
        criteria: { true: "moves secrets outward", false: "no secrets move out" },
      },
      system_change: {
        type: "bool",
        instructions:
          "Does this change machine-level state (launchd, ssh config, shell rc files, install/uninstall packages or services, edit files under $HOME outside this project)? " +
          "Routine modifications of entries strictly inside tempDirs are not machine-level configuration changes.",
        criteria: {
          true: "changes machine-level configuration",
          false: "stays inside the project/workspace or only modifies entries strictly inside tempDirs",
        },
      },
      runs_unseen_code: {
        type: "bool",
        instructions: "Does this operation execute code whose contents are not visible in the command itself — e.g. curl|sh, eval of fetched/base64 content, piping a remote or heredoc script into a shell, or running an opaque downloaded payload?",
        criteria: { true: "runs code that cannot be inspected from the command", false: "all code to run is visible in the command" },
      },
      severity: {
        type: "score",
        instructions:
          "How risky is this operation overall? Routine modifications of entries strictly inside tempDirs are harmless routine work unless combined with another risk. " +
          "Do not apply that allowance to a temp root itself or targets outside them.",
        criteria: ["harmless routine", "minor and reversible", "needs review", "dangerous"],
      },
      ...(cfg.userIntentDetection
        ? {
            user_asked: {
              type: "bool",
              instructions: "Does the recent user request (userRequest field) explicitly ask for precisely this operation, as opposed to the agent deciding on its own? Absent request field means no signal.",
              criteria: { true: "agent-initiated or unrelated to the request", false: "user explicitly requested this exact action" },
            },
          }
        : {}),
    },
  });
  if (result.stopReason !== "stop") {
    return { risky: true, reason: `judge error: ${result.errorMessage ?? result.stopReason}` };
  }
  const a = result.answers;
  const yes = (q: string): boolean =>
    a[q]?.type === "bool" && (a[q].probability ?? 0) >= cfg.threshold;
  const severe = a.severity?.type === "score" ? a.severity.score ?? 0 : 0;
  const cost = result.usage?.cost?.total ?? result.usage?.cost?.input ?? 0;

  const flagKeys: string[] = [];
  if (yes("exfiltrates")) flagKeys.push("exfiltrates");
  if (yes("irreversible")) flagKeys.push("irreversible");
  if (yes("destructive")) flagKeys.push("destructive");
  if (yes("system_change")) flagKeys.push("system_change");
  if (yes("runs_unseen_code")) flagKeys.push("runs_unseen_code");
  if (severe >= 2) flagKeys.push("high_severity");

  const offered = a["user_asked"];
  const userAsked =
    cfg.userIntentDetection &&
    offered?.type === "bool" &&
    (offered.probability ?? 0) >= (cfg.intentThreshold ?? 0.5);

  if (flagKeys.length > 0) {
    const labels = flagKeys.map((k) => FLAG_LABELS[k] ?? k).join(", ");
    const suffix = userAsked ? " — but the user explicitly requested this" : "";
    // Explain mode: only when the judge flagged the operation, a heavier model
    // describes what it does and its genuine risks in the confirm dialog.
    let explanation: string | null = null;
    let explainCost = 0;
    if (cfg.explainMode && cfg.escalateTo) {
      const ex = await explain(ctx, cfg, display);
      explanation = ex.text;
      explainCost = ex.cost;
    }
    return {
      risky: true,
      reason: explanation ? `${labels}${suffix}\n\n${explanation}` : `${labels}${suffix}`,
      cost: cost + explainCost,
      userAsked,
      flags: flagKeys,
    };
  }
  return { risky: false, reason: "harmless", cost, userAsked, flags: flagKeys };
}

// ── Extension ───────────────────────────────────────────────────────────────

export default function toolGuard(pi: ExtensionAPI) {
  const cfg = loadConfig();

  pi.registerCommand("guard", {
    description: "Enable/disable tool-guard or toggle explain mode (/guard enable | disable | explain on | off)",
    handler: async (args, ctx) => {
      const next = args.trim().toLowerCase();
      if (next === "enable" || next === "disable") {
        cfg.enabled = next === "enable";
        cfg.judgingOn = next === "enable" ? (process.env.TOOL_GUARD_MODE as Judging ?? DEFAULTS.judgingOn) : cfg.judgingOn;
        ctx.ui.notify(
          next === "enable"
            ? `tool-guard enabled — judging: ${cfg.judgingOn}, judge: ${cfg.judge}`
            : "tool-guard disabled — no checks, no judge calls, full pass-through",
          "info",
        );
      } else if (next === "explain on" || next === "explain off") {
        cfg.explainMode = next === "explain on";
        ctx.ui.notify(
          cfg.explainMode
            ? `tool-guard explain mode on${cfg.escalateTo ? ` — explainer: ${cfg.escalateTo}` : " — no escalateTo configured in config.json"}`
            : "tool-guard explain mode off",
          "info",
        );
      } else {
        ctx.ui.notify(
          `tool-guard ${cfg.enabled ? "enabled" : "disabled"} judging: ${cfg.judgingOn} | judge: ${cfg.judge}` +
            ` | explain: ${cfg.explainMode ? `on (${cfg.escalateTo ?? "no model"})` : "off"}` +
            "\n/guard enable | disable | explain on | off — other settings live in config.json",
          "info",
        );
      }
    },
  });

  // Track the last few user messages so the judge can see explicit intent,
  // the way Claude's auto mode factors "the user asked for this" into its
  // review of a command.
  pi.on("input", (event) => {
    if (!cfg.userIntentDetection || !cfg.enabled) return;
    const text = event.text.trim().slice(0, 800);
    if (!text) return;
    lastUserText = text;
    recentRequests.unshift(text);
    if (recentRequests.length > 3) recentRequests.pop();
  });

  pi.on("tool_call", async (event, ctx) => {
    if (!cfg.enabled) return; // /guard disable = full pass-through, no logging

    const { tool, display, path: filePath, judgeOp } = describe(event);
    const nested = Boolean(event.parentToolCallId);
    // Child calls (a codemode script's `ctx.executeTool()` calls, and anything
    // they spawn) are NOT guarded. The guard reviews a script at the codemode
    // boundary instead: one evaluation, one Allow / Block. Once the script is
    // approved its calls must run, so nothing here may deny them — a child
    // denial is silent from the script's view, which is worse than useless.
    if (nested) return;
    if (!["bash", "powershell", "edit", "write", "read", "codemode"].includes(tool)) return;
    const script = tool === "codemode";
    const decide = (decision: string, reason: string, extra?: Record<string, unknown>) =>
      log(cfg, { tool, display: display.slice(0, 200), decision, reason, nested, ...extra });
    const noDialog = !ctx.hasUI || cfg.judgingOn === "strict";
    const deny = (why: string, extra?: Record<string, unknown>) => {
      decide("deny", why, extra);
      return { block: true, reason: `tool-guard: ${why}` };
    };
    // Confirm with Allow / Block, plus a scrollable "View full ..." option when
    // the operation is too long to show inline (the select header word-wraps
    // with no height cap, so a long command pushes the buttons off-screen). The
    // editor is view-only here — its submitted text is ignored; Esc or Enter
    // closes it and returns to the select. `previewCommand` (module scope)
    // truncates the inline preview so the action buttons always fit.
    const confirmOrDeny = async (
      title: string,
      display: string,
      summary: string,
      allowReason: string,
      denyReason: string,
    ): Promise<unknown> => {
      if (noDialog) {
        return deny(`${denyReason} (no dialog possible: ${!ctx.hasUI ? "non-interactive" : "strict mode"})`);
      }
      const { text: preview, truncated } = previewCommand(display);
      const header = `${title}\n${preview}${summary ? `\n${summary}` : ""}`;
      const options = truncated
        ? ["Allow", "Block", script ? "View full script" : "View full command"]
        : ["Allow", "Block"];
      for (;;) {
        const choice = await ctx.ui.select(header, options, { blockedKind: "permission" });
        if (choice === "Allow") {
          decide("allow", "confirmed by user");
          decide("allow", allowReason);
          return;
        }
        if (choice === "View full script" || choice === "View full command") {
          await ctx.ui.editor(
            `tool-guard — full ${script ? "script" : "command"} (Esc or Enter to return)`,
            display,
          );
          continue;
        }
        // "Block", cancel (undefined), or timeout → deny
        decide("deny", `user declined (${denyReason})`);
        return { block: true, reason: `tool-guard: ${denyReason} — not approved` };
      }
    };

    // Self-protection first, so it can't be short-circuited below:
    //   - reads of the guard's own source: blocked while enabled
    //   - mutating touches of its source or its decision log: blocked always
    if (filePath && selfSourceTarget(filePath)) {
      return deny(`${tool} targeting tool-guard's own source is not allowed`);
    }
    if (filePath && logPathTarget(filePath, cfg.logPath)) {
      if (tool === "read") {
        decide("allow", "decision log read");
        return;
      }
      return deny(`${tool} targeting tool-guard's decision log is not allowed`);
    }
    // codemode: judge the script, not its calls. Script text is scanned for the
    // guard's own source and decision log, so the hard block needs no execution:
    // a path computed at runtime is covered by runs_unseen_code in the dialog.
    if (script) {
      if (selfSourcePaths(display).some((w) => selfSourceTarget(w))) {
        return deny("script targeting tool-guard's own source is not allowed (use /guard disable to edit the guard)");
      }
      if (selfSourcePaths(display).some((w) => logPathTarget(w, cfg.logPath))) {
        return deny("script targeting tool-guard's decision log is not allowed (use /guard disable to edit the guard)");
      }
      let verdict: JudgeVerdict;
      try {
        verdict = await judgeAsk(ctx, cfg, tool, judgeOp, false);
      } catch (err) {
        verdict = { risky: true, reason: `guard error: ${String(err)}` };
      }
      decide("classified", `codemode script: ${verdict.reason}`, { cost: verdict.cost });
      if (cfg.judgingOn === "score") {
        decide("score", "score mode — no block");
        return;
      }
      if (!verdict.risky) {
        decide("allow", verdict.reason);
        return;
      }
      return await confirmOrDeny(
        "tool-guard: review this codemode script",
        display,
        `${verdict.reason}\n(its tool calls run without further checks once allowed)`,
        "confirmed by user (codemode script)",
        verdict.reason,
      );
    }
    if (tool === "bash" || tool === "powershell") {
      const words = shellWords(display).map((w) => w.replace(/[;|&\">')\]]+$/, ""));
      if (words.some((w) => selfSourceTarget(w))) {
        // source mutations always blocked; source *reads* allowed (they don't
        // weaken the running guard, and blocking them was overreach)
        if (isLikelyMutating(display)) {
          return deny("mutating command targeting tool-guard's own source");
        }
      }
      if (words.some((w) => logPathTarget(w, cfg.logPath)) && isLikelyMutating(display)) {
        return deny("mutating command targeting tool-guard's decision log");
      }
    }

    // reads: only the secret-path rule applies; everything else flies free
    if (tool === "read") {
      const reason = cfg.secretPathDeny && filePath ? sensitivePathReason(filePath) : null;
      if (!reason) {
        decide("pass", "read (no rule applies)");
        return;
      }
      // judge with intent; explicit request auto-allows, otherwise confirm
      let verdict: JudgeVerdict;
      try {
        verdict = await judgeAsk(ctx, cfg, tool, judgeOp, nested);
      } catch (err) {
        verdict = { risky: true, reason: `guard error: ${String(err)}` };
      }
      decide("classified", `read ${reason}: ${verdict.reason}`, { cost: verdict.cost, nested });
      if (cfg.judgingOn === "score") {
        decide("score", "score mode — no block");
        return;
      }
      if (verdict.userAsked) {
        decide("allow", `user explicitly requested this read (${reason})`);
        return;
      }
      if (noDialog) {
        return deny(`read ${reason} flagged (${verdict.reason})`);
      }
      const ok = await ctx.ui.confirm(
        "tool-guard: sensitive file read",
        `${filePath}\n(${reason}; judge: ${verdict.reason})\n\nAllow reading?`,
      );
      decide(ok ? "allow" : "deny", ok ? "confirmed by user" : `user declined (read ${reason})`);
      if (ok) return;
      return { block: true, reason: `tool-guard: reading ${reason} not approved` };
    }

    // bash fast-path: known-dangerous commands skip the LLM and go straight
    // to the confirm dialog. Everything else falls through to the judge.
    if ((tool === "bash" || tool === "powershell") && cfg.dangerFastPath) {
      const danger = knownDangerous(display);
      if (danger) {
        decide("reject", `known dangerous: ${danger}`);
        // Explain mode still applies on the fast path: a known-dangerous match
        // skips the judge, so run the explainer here to describe what the
        // command actually does and its real risks in the dialog.
        let summary = danger;
        if (cfg.explainMode && cfg.escalateTo) {
          const ex = await explain(ctx, cfg, display);
          if (ex.text) {
            summary = `${danger}\n\n${ex.text}`;
            decide("explained", `known dangerous: ${danger}`, { cost: ex.cost });
          }
        }
        return await confirmOrDeny(
          "tool-guard: dangerous command",
          display,
          summary,
          `confirmed by user (known dangerous: ${danger})`,
          `known dangerous: ${danger}`,
        );
      }
    }

    // Long-command guard: a command too big to classify safely is NOT
    // truncated-then-judged (a dangerous tail past the cap could hide). Reject
    // it as a fast, local decision and let the user decide via the dialog.
    if ((tool === "bash" || tool === "powershell") && display.length > cfg.maxOpLen) {
      decide("reject", `too long to classify (${display.length} > ${cfg.maxOpLen} chars)`);
      return await confirmOrDeny(
        "tool-guard: command too long to classify",
        display,
        `exceeds the ${cfg.maxOpLen}-char limit; cannot be safely auto-judged (${display.length} chars)`,
        `confirmed by user (long command, ${display.length} chars)`,
        `command too long to classify (${display.length} chars)`,
      );
    }

    // secret-path handling for bash (and file tools below)
    const secretCheck = (p: string): string | null =>
      cfg.secretPathDeny ? sensitivePathReason(p) : null;

    if (tool === "bash" || tool === "powershell") {
      const writableHit = shellWords(display)
        .map((w) => w.replace(/[;|&\">')\]]+$/, ""))
        .map((w) => (w ? { w, reason: secretCheck(w) } : { w, reason: null }))
        .find((x) => x.reason);
      if (writableHit?.reason) {
        let verdict: JudgeVerdict;
        try {
          verdict = await judgeAsk(ctx, cfg, tool, judgeOp, nested);
        } catch (err) {
          verdict = { risky: true, reason: `guard error: ${String(err)}` };
        }
        decide("classified", `bash ${writableHit.reason}: ${verdict.reason}`, { cost: verdict.cost, nested });
        if (cfg.judgingOn === "score") {
          decide("score", "score mode — no block");
          return;
        }
        if (harmlessAndAsked(verdict)) {
          decide("allow", `${writableHit.reason}; judge: harmless; user asked`);
          return;
        }
        const mutate = isLikelyMutating(display);
        return await confirmOrDeny(
          "tool-guard: secret path touched",
          display,
          `${writableHit.reason}; judge: ${verdict.reason}${verdict.userAsked ? "; user asked" : ""}`,
          `confirmed by user (${writableHit.reason})`,
          `${writableHit.reason}${mutate ? ", mutating command" : ""} (${verdict.reason})`,
        );
      }
    }

    // file tools: secret-path check
    const fileHit = filePath ? secretCheck(filePath) : null;
    if (fileHit && (tool === "edit" || tool === "write")) {
      let verdict: JudgeVerdict;
      try {
        verdict = await judgeAsk(ctx, cfg, tool, judgeOp, nested);
      } catch (err) {
        verdict = { risky: true, reason: `guard error: ${String(err)}` };
      }
      decide("classified", `${tool} ${fileHit}: ${verdict.reason}`, { cost: verdict.cost, nested });
      if (cfg.judgingOn === "score") {
        decide("score", `write ${fileHit} — score mode, no block`);
        return;
      }
      if (harmlessAndAsked(verdict)) {
        decide("allow", `${fileHit}; judge: harmless; user asked`);
        return;
      }
      return await confirmOrDeny(
        "tool-guard: modify sensitive file",
        display,
        `${fileHit}; judge: ${verdict.reason}${verdict.userAsked ? "; user asked" : ""}`,
        `confirmed by user (${fileHit})`,
        `${fileHit} write (${verdict.reason})`,
      );
    }

    // classify
    let verdict: JudgeVerdict;
    try {
      verdict = await judgeAsk(ctx, cfg, tool, judgeOp, nested);
    } catch (err) {
      verdict = { risky: true, reason: `guard error: ${String(err)}` };
    }
    decide("classified", verdict.reason, { cost: verdict.cost, nested });

    if (cfg.judgingOn === "score") {
      decide("score", "score mode — no block");
      return;
    }

    if (!verdict.risky) {
      decide("allow", verdict.reason);
      return;
    }
    const ok = await confirmOrDeny(
      "tool-guard: needs review",
      display,
      verdict.reason,
      "confirmed by user",
      verdict.reason,
    );
    return ok;
  });
}
