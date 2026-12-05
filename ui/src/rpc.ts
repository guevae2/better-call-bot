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
  private saveChain: Promise<void> = Promise.resolve();
  private supportsWorkshopTheme = true;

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

  private async saveSnapshotNow(snapshot: UiState): Promise<void> {
    const runSave = async (): Promise<void> => {
      const baseArgs: Record<string, unknown> = {
        active_tab: snapshot.active_tab,
        selected_repo: snapshot.selected_repo,
        expanded_id: snapshot.expanded_id,
        filter_role: snapshot.filter_role,
      };
      const args = this.supportsWorkshopTheme
        ? { ...baseArgs, workshop_theme: snapshot.workshop_theme ?? "studio" }
        : baseArgs;
      const isThemeRejection = (msg: string): boolean =>
        /workshop_theme|unexpected keyword|additional properties|unknown parameter/i.test(msg);
      try {
        const res = await this.callTool<SaveUiStateResponse>("app_save_ui_state", args);
        if (this.supportsWorkshopTheme && typeof res.error === "string" && isThemeRejection(res.error)) {
          this.supportsWorkshopTheme = false;
          await this.callTool<SaveUiStateResponse>("app_save_ui_state", baseArgs).catch(() => {});
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        if (this.supportsWorkshopTheme && isThemeRejection(msg)) {
          this.supportsWorkshopTheme = false;
          await this.callTool<SaveUiStateResponse>("app_save_ui_state", baseArgs).catch(() => {});
        }
      }
    };
    const next = this.saveChain.then(runSave, runSave);
    this.saveChain = next.catch(() => {});
    return next;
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
      void this.saveSnapshotNow(snapshot);
    }, delay);
  }

  flushPendingUiState(): void {
    if (this.saveTimer !== null) {
      window.clearTimeout(this.saveTimer);
      this.saveTimer = null;
    }
    const snapshot = this.queuedUiState;
    this.queuedUiState = null;
    if (snapshot) {
      void this.saveSnapshotNow(snapshot);
    }
  }
}

export function extractToolPayload<T extends object>(result: CallToolResult): T {
  const isErr = result.isError === true;
  const structured = result.structuredContent;
  if (structured && typeof structured === "object" && !Array.isArray(structured)) {
    const obj = structured as Record<string, unknown>;
    if (isErr && (typeof obj.error !== "string" || !obj.error.trim())) {
      const msg =
        (typeof obj.message === "string" && obj.message) ||
        (typeof obj.detail === "string" && obj.detail) ||
        "Tool invocation returned an error.";
      return { ...obj, error: msg } as unknown as T;
    }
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
        const obj = parsed as Record<string, unknown>;
        if (isErr && (typeof obj.error !== "string" || !obj.error.trim())) {
          const msg =
            (typeof obj.message === "string" && obj.message) ||
            (typeof obj.detail === "string" && obj.detail) ||
            combined;
          return { ...obj, error: msg } as unknown as T;
        }
        return parsed as T;
      }
      if (isErr) {
        return { error: combined } as unknown as T;
      }
    } catch {
      if (isErr) {
        return { error: combined } as unknown as T;
      }
      throw new Error(combined);
    }
  }

  if (isErr) {
    return { error: "Tool invocation returned an error." } as unknown as T;
  }
  return {} as T;
}
