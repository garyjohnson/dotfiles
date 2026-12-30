/**
 * Checklist extension — interactive multi-select prompt as a tool.
 *
 * Exposes a `checklist` tool that shows a checkbox list in the TUI:
 *   ↑/↓ (or j/k) move   space toggle   a all   n none   enter confirm   esc cancel
 *
 * Falls back with an error result when the session is not in TUI mode, so
 * callers can degrade to a markdown list.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Key, matchesKey, Text, visibleWidth, wrapTextWithAnsi } from "@earendil-works/pi-tui";
import { Type } from "typebox";

const ItemSchema = Type.Object({
  id: Type.String({ description: "Stable identifier returned when selected" }),
  label: Type.String({ description: "One-line label shown in the list" }),
  detail: Type.Optional(Type.String({ description: "Optional secondary line under the label" })),
  checked: Type.Optional(Type.Boolean({ description: "Initially checked (default true)" })),
});

const ChecklistParams = Type.Object({
  title: Type.String({ description: "Heading shown above the list" }),
  items: Type.Array(ItemSchema, { description: "Rows to show; all checked by default" }),
  allowEmpty: Type.Optional(Type.Boolean({ description: "Allow confirming with nothing checked (default true)" })),
});

interface ChecklistDetails {
  title: string;
  selected: string[];
  cancelled: boolean;
  total: number;
}

export default function checklistExtension(pi: ExtensionAPI) {
  pi.registerTool({
    name: "checklist",
    label: "Checklist",
    description:
      "Show an interactive multi-select checklist and return the chosen item ids. " +
      "Use instead of asking the user to type numbers in chat. All items start checked " +
      "unless `checked: false`. Returns cancelled=true if the user pressed Esc.",
    promptSnippet: "Interactive multi-select checklist (space toggles, enter confirms)",
    promptGuidelines: [
      "When you need the user to pick a subset of items, call `checklist` instead of printing a markdown list and asking for numbers.",
      "If `checklist` reports that the UI is unavailable (non-TUI), fall back to a compact markdown list.",
    ],
    parameters: ChecklistParams,
    executionMode: "sequential",

    async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
      if (ctx.mode !== "tui") {
        return {
          content: [
            {
              type: "text",
              text: "Error: interactive UI not available (non-TUI session). Present the list as markdown instead.",
            },
          ],
          details: { title: params.title, selected: [], cancelled: true, total: params.items.length } as ChecklistDetails,
        };
      }
      if (params.items.length === 0) {
        return {
          content: [{ type: "text", text: "Error: no items provided" }],
          details: { title: params.title, selected: [], cancelled: true, total: 0 } as ChecklistDetails,
        };
      }

      const state = params.items.map((it) => ({ ...it, checked: it.checked !== false }));
      const allowEmpty = params.allowEmpty !== false;

      const result = await ctx.ui.custom<{ selected: string[]; cancelled: boolean } | null>(
        (tui, theme, _kb, done) => {
          let cursor = 0;
          let cached: string[] | undefined;

          const refresh = () => {
            cached = undefined;
            tui.requestRender();
          };

          function handleInput(data: string) {
            if (matchesKey(data, Key.up) || data === "k") {
              cursor = Math.max(0, cursor - 1);
              refresh();
              return;
            }
            if (matchesKey(data, Key.down) || data === "j") {
              cursor = Math.min(state.length - 1, cursor + 1);
              refresh();
              return;
            }
            if (matchesKey(data, Key.space) || data === " ") {
              state[cursor].checked = !state[cursor].checked;
              refresh();
              return;
            }
            if (data === "a") {
              const allOn = state.every((s) => s.checked);
              for (const s of state) s.checked = !allOn;
              refresh();
              return;
            }
            if (data === "n") {
              for (const s of state) s.checked = false;
              refresh();
              return;
            }
            if (matchesKey(data, Key.enter)) {
              const selected = state.filter((s) => s.checked).map((s) => s.id);
              if (!selected.length && !allowEmpty) return;
              done({ selected, cancelled: false });
              return;
            }
            if (matchesKey(data, Key.escape)) {
              done({ selected: [], cancelled: true });
            }
          }

          function render(width: number): string[] {
            if (cached) return cached;
            const w = Math.max(1, width);
            const lines: string[] = [];
            const add = (text: string) => lines.push(...wrapTextWithAnsi(text, w));

            lines.push(theme.fg("accent", "─".repeat(w)));
            add(theme.fg("text", params.title));
            lines.push("");

            for (let i = 0; i < state.length; i++) {
              const it = state[i];
              const active = i === cursor;
              const box = it.checked ? theme.fg("success", "[x]") : theme.fg("dim", "[ ]");
              const cursorMark = active ? theme.fg("accent", "› ") : "  ";
              const label = `${cursorMark}${box} ${it.label}`;
              add(active ? theme.fg("accent", label) : label);
              if (it.detail) {
                const prefix = "     ";
                const detailWidth = Math.max(1, w - visibleWidth(prefix));
                const wrapped = wrapTextWithAnsi(theme.fg("muted", it.detail), detailWidth);
                for (const line of wrapped) lines.push(`${prefix}${line}`);
              }
            }

            lines.push("");
            add(
              theme.fg(
                "dim",
                "↑↓ move · space toggle · a all · n none · enter confirm · esc cancel",
              ),
            );
            lines.push(theme.fg("accent", "─".repeat(w)));
            cached = lines;
            return lines;
          }

          return {
            render,
            invalidate: () => {
              cached = undefined;
            },
            handleInput,
          };
        },
      );

      const total = params.items.length;
      if (!result || result.cancelled) {
        return {
          content: [{ type: "text", text: "User cancelled the checklist." }],
          details: { title: params.title, selected: [], cancelled: true, total } as ChecklistDetails,
        };
      }
      const selected = result.selected;
      return {
        content: [
          {
            type: "text",
            text:
              selected.length === 0
                ? "User selected nothing (all items unchecked)."
                : `Selected (${selected.length}/${total}): ${selected.join(", ")}`,
          },
        ],
        details: { title: params.title, selected, cancelled: false, total } as ChecklistDetails,
      };
    },

    renderCall(args, theme) {
      const items = Array.isArray(args.items) ? args.items : [];
      return new Text(
        theme.fg("toolTitle", theme.bold("checklist ")) +
          theme.fg("muted", `${args.title} (${items.length} items)`),
        0,
        0,
      );
    },

    renderResult(result, _options, theme) {
      const d = result.details as ChecklistDetails | undefined;
      if (!d) {
        const c = result.content[0];
        return new Text(c?.type === "text" ? c.text : "", 0, 0);
      }
      if (d.cancelled) return new Text(theme.fg("warning", "cancelled"), 0, 0);
      const list = d.selected.length ? d.selected.join(", ") : "(none)";
      return new Text(theme.fg("success", "✓ ") + theme.fg("accent", list), 0, 0);
    },
  });
}
