import type { App } from "@modelcontextprotocol/ext-apps";
import type { CallToolResult } from "@modelcontextprotocol/sdk/types.js";
import type { SaveUiStateResponse, UiState } from "./types";

const MAX_CONCURRENT_TOOL_CALLS = 4;

export class BoundedToolClient {
  private readonly app: App;
  private inFlight = 0;
  private readonly queue: Array<() => void> = [];
  private saveTimer: number | null = null;
  private queuedUiState: UiState | null = null;

  constructor(app: App) {
    this.app = app;
  }

  private acquireSlot(): Promise<void> {
    if (this.inFlight < MAX_CONCURRENT_TOOL_CALLS) {
      this.inFlight += 1;
      return Promise.resolve();
    }
    return new Promise<void>((resolve) => {
      this.queue.push(() => {
        this.inFlight += 1;
        resolve();
      });
    });
  }

  private releaseSlot(): void {
    this.inFlight = Math.max(0, this.inFlight - 1);
    const next = this.queue.shift();
    if (next) {
      next();
    }
  }

  async callTool<T extends object>(
    name: string,
    args: Record<string, unknown> = {},
  ): Promise<T> {
    await this.acquireSlot();
    try {
      const result = await this.app.callServerTool({
        name,
        arguments: args,
      });
      return extractToolPayload<T>(result);
    } finally {
      this.releaseSlot();
    }
  }

  scheduleSaveUiState(state: UiState, immediate = false): void {
    this.queuedUiState = { ...state };
    if (this.saveTimer !== null) {
      window.clearTimeout(this.saveTimer);
      this.saveTimer = null;
    }
    const delay = immediate ? 0 : 250;
    this.saveTimer = window.setTimeout(() => {
      this.saveTimer = null;
      const snapshot = this.queuedUiState;
      this.queuedUiState = null;
      if (!snapshot) return;
      void this.callTool<SaveUiStateResponse>("app_save_ui_state", {
        active_tab: snapshot.active_tab,
        selected_repo: snapshot.selected_repo,
        expanded_id: snapshot.expanded_id,
        filter_role: snapshot.filter_role,
        workshop_theme: snapshot.workshop_theme ?? "studio",
      }).catch(() => {
        // Non-fatal: UI state persistence should never block interactive controls.
      });
    }, delay);
  }
}

export function extractToolPayload<T extends object>(result: CallToolResult): T {
  const structured = result.structuredContent;
  if (structured && typeof structured === "object" && !Array.isArray(structured)) {
    return structured as T;
  }

  const textParts: string[] = [];
  for (const block of result.content ?? []) {
    if (block.type === "text" && typeof block.text === "string") {
      textParts.push(block.text);
    }
  }
  const combined = textParts.join("\n").trim();

  if (combined.length > 0) {
    try {
      const parsed: unknown = JSON.parse(combined);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as T;
      }
    } catch {
      if (result.isError) {
        return { error: combined } as unknown as T;
      }
      throw new Error(combined);
    }
  }

  if (result.isError) {
    return { error: "Tool invocation returned an error." } as unknown as T;
  }
  return {} as T;
}
