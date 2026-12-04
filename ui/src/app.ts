import {
  App,
  applyDocumentTheme,
  applyHostFonts,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import type {
  McpUiHostContext,
  McpUiMessageRequest,
} from "@modelcontextprotocol/ext-apps";
import { z } from "zod/v4";
import {
  basenameFromPath,
  buildFileUri,
  el,
  formatShortTime,
  renderUnifiedDiff,
} from "./dom";
import { BoundedToolClient } from "./rpc";
import "./styles.css";
import type {
  AuditLogEntry,
  AuditLogResponse,
  BannerNotice,
  BotFleetItem,
  ConfirmActionResponse,
  DashboardStateResponse,
  DashboardTab,
  ExceptionItem,
  HostCapabilityFlags,
  PendingConfirmation,
  PreviewActionResponse,
  ProposalAction,
  ProposalItem,
  ToggleBotResponse,
  UiState,
} from "./types";

const ToggleAuxPaneResultSchema = z
  .object({
    isError: z.boolean().optional(),
  })
  .passthrough();

z.config({ jitless: true });

interface AppStore {
  loading: boolean;
  refreshing: boolean;
  repoPath: string;
  proposals: ProposalItem[];
  exceptions: ExceptionItem[];
  bots: BotFleetItem[];
  auditEntries: AuditLogEntry[];
  auditLoading: boolean;
  auditLoadedForRepo: string | null;
  uiState: UiState;
  capabilities: HostCapabilityFlags;
  banner: BannerNotice | null;
  pendingConfirm: PendingConfirmation | null;
  actionBusyProposalId: string | null;
  togglingBots: Set<string>;
  noteDrafts: Map<string, string>;
  fullDiffIds: Set<string>;
  initialToolArgsTab: DashboardTab | null;
  initialToolArgsRepo: string | null;
  hasLoadedOnce: boolean;
  connected: boolean;
}

const VALID_TABS: readonly DashboardTab[] = ["morning_review", "fleet", "history"];

function normalizeTab(raw: unknown): DashboardTab {
  if (typeof raw === "string" && (VALID_TABS as readonly string[]).includes(raw)) {
    return raw as DashboardTab;
  }
  return "morning_review";
}

function isVerifiedMergeReady(p: ProposalItem): boolean {
  return p.merge_ready === true && p.s_test === 1 && !p.integrity_error;
}

function sortProposals(proposals: ProposalItem[]): ProposalItem[] {
  return [...proposals].sort((a, b) => {
    const readyDiff = Number(isVerifiedMergeReady(b)) - Number(isVerifiedMergeReady(a));
    if (readyDiff !== 0) return readyDiff;
    const scoreDiff = (b.q_score ?? 0) - (a.q_score ?? 0);
    if (scoreDiff !== 0) return scoreDiff;
    return String(b.created_at ?? "").localeCompare(String(a.created_at ?? ""));
  });
}

function applyHostContext(ctx: McpUiHostContext | undefined): void {
  if (!ctx) return;
  if (ctx.theme) {
    applyDocumentTheme(ctx.theme);
  }
  if (ctx.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
  if (ctx.styles?.css?.fonts) {
    applyHostFonts(ctx.styles.css.fonts);
  }
  if (ctx.safeAreaInsets) {
    const root = document.documentElement;
    root.style.setProperty("--bcb-safe-top", `${ctx.safeAreaInsets.top ?? 0}px`);
    root.style.setProperty("--bcb-safe-right", `${ctx.safeAreaInsets.right ?? 0}px`);
    root.style.setProperty("--bcb-safe-bottom", `${ctx.safeAreaInsets.bottom ?? 0}px`);
    root.style.setProperty("--bcb-safe-left", `${ctx.safeAreaInsets.left ?? 0}px`);
  }
}

function detectCapabilities(app: App): HostCapabilityFlags {
  const caps = app.getHostCapabilities() as (Record<string, unknown> & {
    message?: unknown;
    updateModelContext?: unknown;
    serverTools?: unknown;
    experimental?: Record<string, unknown>;
  }) | undefined;

  const hasMessage = Boolean(caps?.message);
  const hasUpdateModelContext = Boolean(caps?.updateModelContext);
  const explicitAuxPane = Boolean(
    caps?.["com.google.antigravity/toggle-aux-pane"] ||
      caps?.experimental?.["com.google.antigravity/toggle-aux-pane"],
  );
  // Global full-page views omit message and updateModelContext; side-pane views expose message.
  const hasAuxPane = explicitAuxPane || hasMessage;
  const hasServerTools = caps ? Boolean(caps.serverTools ?? true) : true;

  return {
    hasMessage,
    hasUpdateModelContext,
    hasAuxPane,
    hasServerTools,
  };
}

function formatActionLabel(action: string): string {
  switch (action) {
    case "apply":
      return "Apply Patch";
    case "draft_pr":
      return "Promote to Draft PR";
    case "revise":
      return "Ask to Revise";
    case "dismiss":
      return "Dismiss Proposal";
    default:
      return action;
  }
}

function formatCountdown(expiresAtMs: number): { text: string; expired: boolean } {
  const remainingSec = Math.floor((expiresAtMs - Date.now()) / 1000);
  if (remainingSec <= 0) {
    return { text: "Expired", expired: true };
  }
  const mins = Math.floor(remainingSec / 60);
  const secs = remainingSec % 60;
  return {
    text: `${mins}:${String(secs).padStart(2, "0")} remaining`,
    expired: false,
  };
}

class BcbDashboardApp {
  private readonly root: HTMLElement;
  private readonly app: App;
  private readonly rpc: BoundedToolClient;
  private countdownTimer: number | null = null;
  private activeLoad: Promise<void> | null = null;

  private readonly state: AppStore = {
    loading: true,
    refreshing: false,
    repoPath: "",
    proposals: [],
    exceptions: [],
    bots: [],
    auditEntries: [],
    auditLoading: false,
    auditLoadedForRepo: null,
    uiState: {
      selected_repo: null,
      active_tab: "morning_review",
      expanded_id: null,
      filter_role: "all",
    },
    capabilities: {
      hasMessage: false,
      hasUpdateModelContext: false,
      hasAuxPane: false,
      hasServerTools: true,
    },
    banner: null,
    pendingConfirm: null,
    actionBusyProposalId: null,
    togglingBots: new Set(),
    noteDrafts: new Map(),
    fullDiffIds: new Set(),
    initialToolArgsTab: null,
    initialToolArgsRepo: null,
    hasLoadedOnce: false,
    connected: false,
  };

  constructor(root: HTMLElement) {
    this.root = root;
    this.app = new App(
      { name: "Better Call Bot", version: "0.3.0" },
      {},
      { autoResize: true },
    );
    this.rpc = new BoundedToolClient(this.app);
  }

  async start(): Promise<void> {
    // Register all lifecycle handlers before establishing host handshake.
    this.app.ontoolinput = ({ arguments: args }) => {
      if (args && typeof args === "object") {
        if (typeof args.repo_path === "string" && args.repo_path.trim()) {
          this.state.initialToolArgsRepo = args.repo_path.trim();
        }
        if (typeof args.tab === "string" && (VALID_TABS as readonly string[]).includes(args.tab)) {
          this.state.initialToolArgsTab = args.tab as DashboardTab;
        }
      }
      if (!this.state.connected || this.state.proposals.length === 0) {
        this.state.loading = true;
        this.render();
      }
    };

    this.app.ontoolinputpartial = () => {
      if (!this.state.connected && this.state.loading) {
        this.render();
      }
    };

    this.app.ontoolresult = (result) => {
      const sc = result.structuredContent as Record<string, unknown> | undefined;
      let hasExplicitOverride = false;
      if (sc && typeof sc === "object") {
        if (
          sc.explicit_repo === true &&
          typeof sc.repo_path === "string" &&
          sc.repo_path.trim()
        ) {
          this.state.initialToolArgsRepo = sc.repo_path.trim();
          hasExplicitOverride = true;
        }
        if (
          sc.explicit_tab === true &&
          typeof sc.tab === "string" &&
          (VALID_TABS as readonly string[]).includes(sc.tab)
        ) {
          this.state.initialToolArgsTab = sc.tab as DashboardTab;
          this.state.uiState.active_tab = this.state.initialToolArgsTab;
          hasExplicitOverride = true;
        }
      }
      if (this.state.connected && (hasExplicitOverride || !this.state.hasLoadedOnce)) {
        if (this.activeLoad && hasExplicitOverride) {
          void this.activeLoad.then(() => this.loadDashboard(false));
        } else {
          void this.loadDashboard(false);
        }
      }
    };

    this.app.ontoolcancelled = ({ reason }) => {
      this.state.loading = false;
      this.state.banner = {
        kind: "warning",
        title: "Tool execution cancelled",
        detail: reason || "Host cancelled the dashboard tool call.",
      };
      this.render();
    };

    this.app.onhostcontextchanged = (ctx) => {
      applyHostContext(ctx);
    };

    this.render();

    try {
      await this.app.connect();
      this.state.connected = true;
      applyHostContext(this.app.getHostContext());
      this.state.capabilities = detectCapabilities(this.app);
      await this.loadDashboard(false);
    } catch (err) {
      this.state.loading = false;
      this.state.banner = {
        kind: "error",
        title: "Failed to connect to MCP host",
        detail: err instanceof Error ? err.message : String(err),
      };
      this.render();
    }
  }

  private async loadDashboard(isRefresh: boolean): Promise<void> {
    if (this.activeLoad) {
      return this.activeLoad;
    }

    const task = (async () => {
      if (isRefresh) {
        this.state.refreshing = true;
      } else {
        this.state.loading = true;
      }
      this.render();

      try {
        const explicitRepo = this.state.initialToolArgsRepo;
        const explicitTab = this.state.initialToolArgsTab;
        const requestedRepo =
          explicitRepo ||
          this.state.uiState.selected_repo ||
          this.state.repoPath ||
          undefined;

        const args: Record<string, unknown> = {};
        if (requestedRepo) {
          args.repo_path = requestedRepo;
        }

        const payload = await this.rpc.callTool<DashboardStateResponse>(
          "app_get_dashboard_state",
          args,
        );

        if (payload.error) {
          this.state.banner = {
            kind: "error",
            title: "Unable to load dashboard state",
            detail: payload.error,
          };
          return;
        }

        this.state.repoPath = payload.repo_path || requestedRepo || "";
        this.state.proposals = Array.isArray(payload.proposals) ? payload.proposals : [];
        this.state.exceptions = Array.isArray(payload.exceptions) ? payload.exceptions : [];
        this.state.bots = Array.isArray(payload.bots) ? payload.bots : [];
        this.state.hasLoadedOnce = true;

        // Consume explicit tool args once so user edits stay sticky afterward.
        this.state.initialToolArgsTab = null;
        this.state.initialToolArgsRepo = null;

        if (!isRefresh) {
          const serverUi = payload.ui_state;
          const resolvedTab = explicitTab ?? normalizeTab(serverUi?.active_tab);
          const resolvedRepo = explicitRepo
            ? this.state.repoPath || explicitRepo
            : (serverUi?.selected_repo ?? (this.state.repoPath || null));

          this.state.uiState = {
            selected_repo: resolvedRepo,
            active_tab: resolvedTab,
            expanded_id: serverUi?.expanded_id ?? null,
            filter_role: serverUi?.filter_role || "all",
          };

          if (explicitRepo || explicitTab) {
            this.persistUiState(true);
          }
        }

        if (this.state.uiState.active_tab === "history") {
          void this.loadAuditLog(true);
        }
      } catch (err) {
        this.state.banner = {
          kind: "error",
          title: "Dashboard sync failed",
          detail: err instanceof Error ? err.message : String(err),
        };
      } finally {
        this.state.loading = false;
        this.state.refreshing = false;
        this.activeLoad = null;
        this.render();
      }
    })();

    this.activeLoad = task;
    return task;
  }

  private async loadAuditLog(force = false): Promise<void> {
    if (
      !force &&
      this.state.auditLoadedForRepo === this.state.repoPath &&
      this.state.auditEntries.length > 0
    ) {
      return;
    }

    this.state.auditLoading = true;
    this.render();
    try {
      const args: Record<string, unknown> = { limit: 50 };
      if (this.state.repoPath) {
        args.repo_path = this.state.repoPath;
      }
      const res = await this.rpc.callTool<AuditLogResponse>("app_get_audit_log", args);
      if (res.error) {
        this.state.banner = {
          kind: "error",
          title: "Failed to load audit history",
          detail: res.error,
        };
      } else {
        this.state.auditEntries = Array.isArray(res.entries) ? res.entries : [];
        this.state.auditLoadedForRepo = this.state.repoPath;
      }
    } catch (err) {
      this.state.banner = {
        kind: "error",
        title: "Failed to load audit history",
        detail: err instanceof Error ? err.message : String(err),
      };
    } finally {
      this.state.auditLoading = false;
      this.render();
    }
  }

  private persistUiState(immediate = false): void {
    this.rpc.scheduleSaveUiState(this.state.uiState, immediate);
  }

  private switchTab(tab: DashboardTab): void {
    if (this.state.uiState.active_tab === tab) return;
    this.state.uiState.active_tab = tab;
    this.persistUiState(true);
    if (tab === "history") {
      void this.loadAuditLog(true);
    }
    this.render();
  }

  private setFilterRole(role: string): void {
    this.state.uiState.filter_role = role || "all";
    this.persistUiState(false);
    this.render();
  }

  private toggleExpanded(proposalId: string): void {
    this.state.uiState.expanded_id =
      this.state.uiState.expanded_id === proposalId ? null : proposalId;
    this.persistUiState(false);
    this.render();
  }

  private clearCountdown(): void {
    if (this.countdownTimer !== null) {
      window.clearInterval(this.countdownTimer);
      this.countdownTimer = null;
    }
  }

  private startCountdown(): void {
    this.clearCountdown();
    this.countdownTimer = window.setInterval(() => {
      if (!this.state.pendingConfirm) {
        this.clearCountdown();
        return;
      }
      const badge = document.getElementById("bcb-confirm-countdown");
      const confirmBtn = document.getElementById("bcb-confirm-submit") as HTMLButtonElement | null;
      const { text, expired } = formatCountdown(this.state.pendingConfirm.expiresAtMs);
      if (badge) {
        badge.textContent = text;
        badge.className = expired
          ? "bcb-badge bcb-badge-danger"
          : "bcb-badge bcb-badge-info";
      }
      if (confirmBtn && expired) {
        confirmBtn.disabled = true;
        this.clearCountdown();
      }
    }, 1000);
  }

  private async handlePreviewAction(
    proposal: ProposalItem,
    action: ProposalAction,
  ): Promise<void> {
    const note = (this.state.noteDrafts.get(proposal.proposal_id) ?? "").trim();
    this.state.actionBusyProposalId = proposal.proposal_id;
    this.state.banner = null;
    this.render();

    try {
      const args: Record<string, unknown> = {
        proposal_id: proposal.proposal_id,
        action,
        note,
      };
      if (this.state.repoPath) {
        args.repo_path = this.state.repoPath;
      }

      const res = await this.rpc.callTool<PreviewActionResponse>("app_preview_action", args);
      if (res.error || !res.approval_id || !res.preview) {
        this.state.banner = {
          kind: "error",
          title: `Preview failed for ${proposal.proposal_id}`,
          detail: res.error || "Server did not issue an approval token.",
        };
        return;
      }

      const parsedExp = res.expires_at ? Date.parse(res.expires_at) : Number.NaN;
      const expiresAtMs = Number.isNaN(parsedExp) ? Date.now() + 300_000 : parsedExp;

      this.state.pendingConfirm = {
        approvalId: res.approval_id,
        expiresAt: res.expires_at || new Date(expiresAtMs).toISOString(),
        expiresAtMs,
        proposalId: res.proposal_id || proposal.proposal_id,
        action,
        note,
        preview: res.preview,
        submitting: false,
      };
      this.startCountdown();
    } catch (err) {
      this.state.banner = {
        kind: "error",
        title: `Preview failed for ${proposal.proposal_id}`,
        detail: err instanceof Error ? err.message : String(err),
      };
    } finally {
      this.state.actionBusyProposalId = null;
      this.render();
    }
  }

  private async handleConfirmAction(): Promise<void> {
    const pending = this.state.pendingConfirm;
    if (!pending || pending.submitting) return;

    if (Date.now() >= pending.expiresAtMs) {
      this.state.banner = {
        kind: "warning",
        title: "Approval token expired",
        detail: "This preview exceeded the 300s window. Click the action button again to generate a fresh preview.",
      };
      this.state.pendingConfirm = null;
      this.clearCountdown();
      this.render();
      return;
    }

    pending.submitting = true;
    this.render();

    try {
      const args: Record<string, unknown> = {
        approval_id: pending.approvalId,
      };
      if (this.state.repoPath) {
        args.repo_path = this.state.repoPath;
      }

      const res = await this.rpc.callTool<ConfirmActionResponse>("app_confirm_action", args);

      if (res.error || res.outcome === "error") {
        const msg = res.error || res.detail || "Action could not be confirmed.";
        this.state.banner = {
          kind: "error",
          title: `${formatActionLabel(pending.action)} failed`,
          detail: msg,
          path: res.path,
        };
        this.state.pendingConfirm = null;
        this.clearCountdown();
        await this.loadDashboard(true);
        return;
      }

      this.state.banner = {
        kind: "success",
        title: `${formatActionLabel(res.action || pending.action)} completed`,
        detail: res.detail || `Processed proposal ${res.proposal_id || pending.proposalId}.`,
        path: res.path,
      };
      this.state.noteDrafts.delete(pending.proposalId);
      this.state.pendingConfirm = null;
      this.clearCountdown();

      await this.loadDashboard(true);
      if (this.state.uiState.active_tab === "history") {
        await this.loadAuditLog(true);
      } else {
        this.state.auditLoadedForRepo = null;
      }
    } catch (err) {
      this.state.banner = {
        kind: "error",
        title: "Confirm action failed",
        detail: err instanceof Error ? err.message : String(err),
      };
      this.state.pendingConfirm = null;
      this.clearCountdown();
    } finally {
      this.render();
    }
  }

  private async handleToggleBot(bot: BotFleetItem, nextEnabled: boolean): Promise<void> {
    if (this.state.togglingBots.has(bot.bot_key)) return;
    const prevEnabled = bot.enabled;
    bot.enabled = nextEnabled;
    this.state.togglingBots.add(bot.bot_key);
    this.render();

    try {
      const args: Record<string, unknown> = {
        bot_key: bot.bot_key,
        enabled: nextEnabled,
      };
      if (this.state.repoPath) {
        args.repo_path = this.state.repoPath;
      }
      const res = await this.rpc.callTool<ToggleBotResponse>("app_toggle_bot", args);
      if (res.error) {
        bot.enabled = prevEnabled;
        this.state.banner = {
          kind: "error",
          title: `Failed to toggle ${bot.bot_key}`,
          detail: res.error,
        };
      } else if (typeof res.enabled === "boolean") {
        bot.enabled = res.enabled;
      }
    } catch (err) {
      bot.enabled = prevEnabled;
      this.state.banner = {
        kind: "error",
        title: `Failed to toggle ${bot.bot_key}`,
        detail: err instanceof Error ? err.message : String(err),
      };
    } finally {
      this.state.togglingBots.delete(bot.bot_key);
      this.render();
    }
  }

  private async handleDiscussInChat(proposal: ProposalItem): Promise<void> {
    if (!this.state.capabilities.hasMessage) return;

    const contextSummary = [
      `Proposal: ${proposal.proposal_id}`,
      `Bot: ${proposal.bot_name} (${proposal.role})`,
      `Repo: ${this.state.repoPath || "active workspace"}`,
      `Branch: ${proposal.branch_name}`,
      `Score: Q=${proposal.q_score.toFixed(2)}, S_test=${proposal.s_test}, Rebase=${proposal.rebase_status}, MergeReady=${String(isVerifiedMergeReady(proposal))}`,
      proposal.integrity_error ? `IntegrityError: ${proposal.integrity_error}` : "",
      `Files: ${proposal.files_touched.join(", ") || "(none)"}`,
      `Summary: ${proposal.summary}`,
      "",
      "Patch Diff:",
      proposal.patch_diff.slice(0, 12000),
    ]
      .filter(Boolean)
      .join("\n");

    try {
      if (this.state.capabilities.hasUpdateModelContext) {
        await this.app.updateModelContext({
          content: [{ type: "text", text: contextSummary }],
        });
      }

      const msgParams = {
        role: "user",
        content: [
          {
            type: "text",
            text: `Review BCB proposal ${proposal.proposal_id} (${proposal.bot_name} / ${proposal.role}): ${proposal.summary}. Evaluate risk, blast radius (${proposal.blast_radius_loc} LOC), and whether I should Apply, Draft PR, Revise, or Dismiss.`,
          },
        ],
        _meta: {
          "com.google.antigravity/message": { target: "new" },
        },
      } as McpUiMessageRequest["params"];

      const result = await this.app.sendMessage(msgParams);
      if (result.isError) {
        this.state.banner = {
          kind: "warning",
          title: "Chat handoff rejected by host",
          detail: "The host declined the follow-up message request.",
        };
      } else {
        const meta = result._meta as Record<string, { conversationId?: string }> | undefined;
        const convId = meta?.["com.google.antigravity/message"]?.conversationId;
        this.state.banner = {
          kind: "info",
          title: "Started isolated chat diagnosis",
          detail: convId
            ? `Opened new conversation thread (${convId}) for ${proposal.proposal_id}.`
            : `Opened new conversation thread for ${proposal.proposal_id}.`,
        };
      }
    } catch (err) {
      this.state.banner = {
        kind: "error",
        title: "Discuss in Chat failed",
        detail: err instanceof Error ? err.message : String(err),
      };
    }
    this.render();
  }

  private async handleOpenAuxFile(relPath?: string): Promise<void> {
    if (!this.state.capabilities.hasAuxPane) return;
    const uri = buildFileUri(this.state.repoPath, relPath);
    if (!uri) {
      this.state.banner = {
        kind: "warning",
        title: "Cannot open in side pane",
        detail: "Repository path is unavailable or invalid for file URI.",
      };
      this.render();
      return;
    }

    try {
      const result = await this.app.request(
        {
          method: "com.google.antigravity/toggle-aux-pane",
          params: { tabType: "fileView", uri },
        } as unknown as Parameters<App["request"]>[0],
        ToggleAuxPaneResultSchema,
      );
      if (result.isError) {
        this.state.banner = {
          kind: "info",
          title: "Side pane unavailable",
          detail: "This view surface does not expose a secondary file pane.",
        };
        this.render();
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      if (message.includes("-32601")) {
        this.state.capabilities.hasAuxPane = false;
      }
      this.state.banner = {
        kind: "info",
        title: "Pop-out pane unsupported on this host",
        detail: message,
      };
      this.render();
    }
  }

  private renderHeader(): HTMLElement {
    const repoLabel = this.state.repoPath
      ? basenameFromPath(this.state.repoPath)
      : "Workspace";
    const pendingCount = this.state.proposals.length;
    const stuckCount = this.state.exceptions.filter((e) => e.kind === "STUCK").length;
    const otherExCount = this.state.exceptions.length - stuckCount;

    const roles = new Set<string>();
    for (const p of this.state.proposals) {
      if (p.role) roles.add(p.role);
    }

    const filterSelect = el(
      "select",
      {
        className: "bcb-select",
        ariaLabel: "Filter proposals by role",
        value: this.state.uiState.filter_role,
        onChange: (event) => {
          const target = event.target as HTMLSelectElement;
          this.setFilterRole(target.value);
        },
      },
      el("option", { value: "all" }, "All roles"),
      ...Array.from(roles)
        .sort()
        .map((role) => el("option", { value: role }, role)),
    );
    filterSelect.value = roles.has(this.state.uiState.filter_role)
      ? this.state.uiState.filter_role
      : "all";

    const controls: HTMLElement[] = [
      filterSelect,
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-sm",
          disabled: this.state.refreshing || this.state.loading,
          onClick: () => {
            void this.loadDashboard(true);
          },
        },
        this.state.refreshing ? "Refreshing..." : "Refresh",
      ),
    ];

    if (this.state.capabilities.hasAuxPane) {
      const expanded = this.state.proposals.find(
        (p) => p.proposal_id === this.state.uiState.expanded_id,
      );
      const targetFile = expanded?.files_touched?.[0];
      controls.push(
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-sm",
            title: targetFile
              ? `Open ${targetFile} in side pane`
              : "Toggle side pane file view",
            onClick: () => {
              void this.handleOpenAuxFile(targetFile);
            },
          },
          targetFile ? "Open File Pane" : "Pop Out",
        ),
      );
    }

    return el(
      "header",
      { className: "bcb-header" },
      el(
        "div",
        { className: "bcb-header-left" },
        el(
          "div",
          { className: "bcb-brand" },
          el("span", { className: "bcb-brand-dot" }),
          "Better Call Bot",
        ),
        el(
          "span",
          {
            className: "bcb-repo-pill",
            title: this.state.repoPath || "Active repository",
          },
          repoLabel,
        ),
        el(
          "div",
          { className: "bcb-header-badges" },
          el(
            "span",
            { className: "bcb-badge bcb-badge-info" },
            `${pendingCount} pending`,
          ),
          stuckCount > 0
            ? el(
                "span",
                { className: "bcb-badge bcb-badge-danger" },
                `${stuckCount} STUCK`,
              )
            : null,
          otherExCount > 0
            ? el(
                "span",
                { className: "bcb-badge bcb-badge-warning" },
                `${otherExCount} exception${otherExCount === 1 ? "" : "s"}`,
              )
            : null,
        ),
      ),
      el("div", { className: "bcb-header-controls" }, ...controls),
    );
  }

  private renderTabs(): HTMLElement {
    const active = normalizeTab(this.state.uiState.active_tab);
    const tabs: Array<{ id: DashboardTab; label: string; count?: number }> = [
      { id: "morning_review", label: "Morning Review", count: this.state.proposals.length },
      { id: "fleet", label: "Fleet", count: this.state.bots.length },
      { id: "history", label: "History" },
    ];

    return el(
      "nav",
      { className: "bcb-tabs", role: "tablist", ariaLabel: "Dashboard views" },
      ...tabs.map((t) => {
        const isActive = active === t.id;
        return el(
          "button",
          {
            type: "button",
            role: "tab",
            ariaSelected: String(isActive),
            className: `bcb-tab${isActive ? " bcb-tab-active" : ""}`,
            onClick: () => this.switchTab(t.id),
          },
          t.label,
          t.count !== undefined
            ? el("span", { className: "bcb-badge bcb-badge-neutral" }, String(t.count))
            : null,
        );
      }),
    );
  }

  private renderNoticeBanner(): HTMLElement | null {
    const b = this.state.banner;
    if (!b) return null;
    const clsMap: Record<BannerNotice["kind"], string> = {
      info: "bcb-banner bcb-banner-info",
      success: "bcb-banner bcb-banner-success",
      warning: "bcb-banner bcb-banner-warning",
      error: "bcb-banner bcb-banner-danger",
    };
    return el(
      "div",
      { className: clsMap[b.kind], role: "status" },
      el(
        "div",
        { className: "bcb-banner-row" },
        el(
          "div",
          {},
          el("strong", {}, b.title),
          el("div", { className: "bcb-confirm-detail" }, b.detail),
          b.path
            ? el("div", { className: "bcb-mono bcb-confirm-detail" }, b.path)
            : null,
        ),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
            ariaLabel: "Dismiss notice",
            onClick: () => {
              this.state.banner = null;
              this.render();
            },
          },
          "Dismiss",
        ),
      ),
    );
  }

  private renderExceptionsBanner(): HTMLElement | null {
    if (this.state.exceptions.length === 0) return null;
    const hasStuckOrIntegrity = this.state.exceptions.some(
      (e) => e.kind === "STUCK" || e.kind === "integrity",
    );
    return el(
      "section",
      {
        className: `bcb-banner ${hasStuckOrIntegrity ? "bcb-banner-danger" : "bcb-banner-warning"}`,
        ariaLabel: "Active exceptions",
      },
      el(
        "strong",
        {},
        `Attention Required (${this.state.exceptions.length} exception${this.state.exceptions.length === 1 ? "" : "s"})`,
      ),
      el(
        "div",
        { className: "bcb-exception-list" },
        ...this.state.exceptions.map((ex) =>
          el(
            "div",
            { className: "bcb-exception-item" },
            el(
              "span",
              {
                className: `bcb-badge ${ex.kind === "STUCK" || ex.kind === "integrity" ? "bcb-badge-danger" : "bcb-badge-warning"}`,
              },
              ex.kind,
            ),
            el("span", { className: "bcb-mono" }, ex.source),
            el("span", {}, ex.detail),
          ),
        ),
      ),
    );
  }

  private renderSkeletons(): HTMLElement {
    return el(
      "div",
      { className: "bcb-list", ariaLabel: "Loading proposals" },
      ...[0, 1, 2].map(() =>
        el(
          "div",
          { className: "bcb-skeleton-card" },
          el("div", { className: "bcb-skeleton-line bcb-skeleton-w40" }),
          el("div", { className: "bcb-skeleton-line bcb-skeleton-w90" }),
          el("div", { className: "bcb-skeleton-line bcb-skeleton-w70" }),
        ),
      ),
    );
  }

  private renderConfirmBar(pending: PendingConfirmation): HTMLElement {
    const { text: countdownText, expired } = formatCountdown(pending.expiresAtMs);
    const isDestructive = pending.action === "dismiss";
    return el(
      "div",
      { className: "bcb-confirm-bar", role: "alertdialog", ariaLabel: "Confirm proposal action" },
      el(
        "div",
        { className: "bcb-confirm-top" },
        el(
          "div",
          { className: "bcb-card-title-row" },
          el("strong", {}, `Confirm ${formatActionLabel(pending.action)}`),
          el(
            "span",
            {
              id: "bcb-confirm-countdown",
              className: expired
                ? "bcb-badge bcb-badge-danger"
                : "bcb-badge bcb-badge-info",
            },
            countdownText,
          ),
          el(
            "span",
            {
              className: `bcb-badge ${pending.preview.dry_run_ok ? "bcb-badge-success" : "bcb-badge-warning"}`,
            },
            pending.preview.dry_run_ok ? "Dry-run OK" : "Check Warning",
          ),
        ),
        el(
          "div",
          { className: "bcb-confirm-buttons" },
          el(
            "button",
            {
              id: "bcb-confirm-submit",
              type: "button",
              className: `bcb-btn bcb-btn-sm ${isDestructive ? "bcb-btn-danger-solid" : "bcb-btn-success"}`,
              disabled: pending.submitting || expired,
              onClick: () => {
                void this.handleConfirmAction();
              },
            },
            pending.submitting ? "Executing..." : `Confirm ${formatActionLabel(pending.action)}`,
          ),
          el(
            "button",
            {
              type: "button",
              className: "bcb-btn bcb-btn-sm",
              disabled: pending.submitting,
              onClick: () => {
                this.state.pendingConfirm = null;
                this.clearCountdown();
                this.render();
              },
            },
            "Cancel",
          ),
        ),
      ),
      el(
        "div",
        { className: "bcb-confirm-detail" },
        `${pending.preview.detail} (rebase: ${pending.preview.rebase_status})`,
        pending.note ? ` — Note: "${pending.note}"` : "",
      ),
    );
  }

  private renderProposalCard(proposal: ProposalItem): HTMLElement {
    const verified = isVerifiedMergeReady(proposal);
    const expanded = this.state.uiState.expanded_id === proposal.proposal_id;
    const busy = this.state.actionBusyProposalId === proposal.proposal_id;
    const pendingForThis =
      this.state.pendingConfirm?.proposalId === proposal.proposal_id
        ? this.state.pendingConfirm
        : null;

    const noteValue = this.state.noteDrafts.get(proposal.proposal_id) ?? "";

    const fileChips = proposal.files_touched.map((file) => {
      if (this.state.capabilities.hasAuxPane) {
        return el(
          "button",
          {
            type: "button",
            className: "bcb-file-chip bcb-file-chip-btn",
            title: `Open ${file} in side pane`,
            onClick: () => {
              void this.handleOpenAuxFile(file);
            },
          },
          file,
        );
      }
      return el("span", { className: "bcb-file-chip" }, file);
    });

    const actionButtons: HTMLElement[] = [
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-primary bcb-btn-sm",
          disabled: !verified || busy,
          title: verified
            ? "Preview git apply --3way"
            : "Apply requires verified oracle pass (s_test == 1) and clean integrity",
          onClick: () => {
            void this.handlePreviewAction(proposal, "apply");
          },
        },
        "Apply",
      ),
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-sm",
          disabled: !verified || busy,
          title: verified
            ? "Preview Draft PR promotion"
            : "Draft PR requires verified oracle pass and clean integrity",
          onClick: () => {
            void this.handlePreviewAction(proposal, "draft_pr");
          },
        },
        "Draft PR",
      ),
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-sm",
          disabled: busy,
          onClick: () => {
            void this.handlePreviewAction(proposal, "revise");
          },
        },
        "Ask to Revise",
      ),
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-danger bcb-btn-sm",
          disabled: busy,
          onClick: () => {
            void this.handlePreviewAction(proposal, "dismiss");
          },
        },
        "Dismiss",
      ),
    ];

    const secondaryActions: HTMLElement[] = [
      el(
        "button",
        {
          type: "button",
          className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
          ariaExpanded: String(expanded),
          onClick: () => this.toggleExpanded(proposal.proposal_id),
        },
        expanded ? "Hide Diff" : "View Diff",
      ),
    ];

    if (this.state.capabilities.hasMessage) {
      secondaryActions.push(
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
            onClick: () => {
              void this.handleDiscussInChat(proposal);
            },
          },
          "Discuss in Chat",
        ),
      );
    }

    const noteInput = el("input", {
      type: "text",
      className: "bcb-input bcb-note-input",
      placeholder: "Optional revision note or dismissal reason...",
      ariaLabel: `Note for ${proposal.proposal_id}`,
      value: noteValue,
      onInput: (event) => {
        const target = event.target as HTMLInputElement;
        this.state.noteDrafts.set(proposal.proposal_id, target.value);
      },
    });

    return el(
      "article",
      {
        className: `bcb-card ${verified ? "bcb-card-ready" : "bcb-card-unverified"}`,
      },
      el(
        "div",
        { className: "bcb-card-header" },
        el(
          "div",
          { className: "bcb-card-title-group" },
          el(
            "div",
            { className: "bcb-card-title-row" },
            el("span", { className: "bcb-bot-name" }, proposal.bot_name),
            el("span", { className: "bcb-badge bcb-badge-neutral" }, proposal.role),
            verified
              ? el("span", { className: "bcb-badge bcb-badge-success" }, "MERGE_READY")
              : el(
                  "span",
                  { className: "bcb-badge bcb-badge-warning" },
                  "UNVERIFIED_OR_MISMATCHED",
                ),
          ),
          el("p", { className: "bcb-summary" }, proposal.summary || "(No summary provided)"),
        ),
        el(
          "div",
          { className: "bcb-card-metrics" },
          el(
            "span",
            {
              className: `bcb-badge ${(proposal.q_score ?? 0) >= 0.75 ? "bcb-badge-info" : "bcb-badge-neutral"}`,
            },
            `Q ${Number(proposal.q_score ?? 0).toFixed(2)}`,
          ),
          el(
            "span",
            {
              className: `bcb-badge ${proposal.s_test === 1 ? "bcb-badge-success" : "bcb-badge-danger"}`,
            },
            proposal.s_test === 1 ? "S_test=1" : `S_test=${proposal.s_test}`,
          ),
          el(
            "span",
            {
              className: `bcb-badge ${["CLEAN", "READY"].includes(String(proposal.rebase_status || "").toUpperCase()) ? "bcb-badge-neutral" : "bcb-badge-warning"}`,
            },
            `rebase: ${proposal.rebase_status}`,
          ),
          el(
            "span",
            { className: "bcb-badge bcb-badge-neutral" },
            `${proposal.blast_radius_loc} LOC`,
          ),
        ),
      ),
      proposal.integrity_error
        ? el(
            "div",
            { className: "bcb-banner bcb-banner-danger" },
            el("strong", {}, "Integrity mismatch"),
            el("span", { className: "bcb-confirm-detail" }, proposal.integrity_error),
          )
        : null,
      el(
        "div",
        { className: "bcb-meta-row" },
        el("span", { className: "bcb-mono" }, proposal.proposal_id),
        el("span", { className: "bcb-mono" }, `branch: ${proposal.branch_name}`),
        el("span", {}, `${proposal.files_touched.length} file${proposal.files_touched.length === 1 ? "" : "s"}`),
        el("span", {}, formatShortTime(proposal.created_at)),
      ),
      fileChips.length > 0
        ? el("div", { className: "bcb-files-row" }, ...fileChips)
        : null,
      el("div", { className: "bcb-note-row" }, noteInput),
      el(
        "div",
        { className: "bcb-actions-row" },
        el("div", { className: "bcb-actions-group" }, ...actionButtons),
        el("div", { className: "bcb-actions-group" }, ...secondaryActions),
      ),
      pendingForThis ? this.renderConfirmBar(pendingForThis) : null,
      expanded
        ? renderUnifiedDiff(
            proposal.patch_diff,
            this.state.fullDiffIds.has(proposal.proposal_id),
            () => {
              this.state.fullDiffIds.add(proposal.proposal_id);
              this.render();
            },
          )
        : null,
    );
  }

  private renderMorningReview(): HTMLElement {
    if (this.state.loading) {
      return this.renderSkeletons();
    }

    const filter = this.state.uiState.filter_role;
    const sorted = sortProposals(this.state.proposals).filter(
      (p) => !filter || filter === "all" || p.role === filter,
    );

    if (sorted.length === 0) {
      return el(
        "div",
        { className: "bcb-empty" },
        el("div", { className: "bcb-empty-title" }, "No proposals awaiting review"),
        el(
          "div",
          {},
          filter && filter !== "all"
            ? `No pending proposals match role "${filter}". Switch filter to "All roles" or run a worker.`
            : "Your morning review queue is clear.",
        ),
      );
    }

    return el(
      "section",
      { className: "bcb-list", ariaLabel: "Pending proposals" },
      ...sorted.map((proposal) => this.renderProposalCard(proposal)),
    );
  }

  private renderFleet(): HTMLElement {
    if (this.state.loading) {
      return this.renderSkeletons();
    }

    const fleetContent =
      this.state.bots.length === 0
        ? el(
            "div",
            { className: "bcb-empty" },
            el("div", { className: "bcb-empty-title" }, "No bots configured"),
            el("div", {}, "Add markdown worker specs under .bots/*.md to populate the fleet."),
          )
        : el(
            "div",
            { className: "bcb-fleet-grid" },
            ...this.state.bots.map((bot) => {
              const toggling = this.state.togglingBots.has(bot.bot_key);
              const checkbox = el("input", {
                type: "checkbox",
                checked: bot.enabled,
                disabled: toggling,
                ariaLabel: `Enable ${bot.bot_key}`,
                onChange: (event) => {
                  const target = event.target as HTMLInputElement;
                  void this.handleToggleBot(bot, target.checked);
                },
              });
              const statusUpper = (bot.status || "idle").toUpperCase();
              const statusClass =
                statusUpper === "STUCK" || statusUpper === "ERROR"
                  ? "bcb-badge-danger"
                  : bot.enabled
                    ? "bcb-badge-success"
                    : "bcb-badge-neutral";

              return el(
                "article",
                { className: "bcb-fleet-card" },
                el(
                  "div",
                  { className: "bcb-fleet-top" },
                  el("span", { className: "bcb-bot-name bcb-mono" }, bot.bot_key),
                  el(
                    "label",
                    { className: "bcb-switch" },
                    checkbox,
                    bot.enabled ? "Enabled" : "Paused",
                  ),
                ),
                el(
                  "div",
                  { className: "bcb-card-metrics" },
                  el("span", { className: `bcb-badge ${statusClass}` }, statusUpper),
                  el(
                    "span",
                    { className: "bcb-badge bcb-badge-neutral" },
                    `${bot.runs_today ?? 0} run${bot.runs_today === 1 ? "" : "s"} today`,
                  ),
                ),
                el(
                  "div",
                  { className: "bcb-meta-row" },
                  el("span", {}, `Last run: ${formatShortTime(bot.last_run_at)}`),
                ),
              );
            }),
          );

    const exceptionsPanel = el(
      "section",
      { className: "bcb-card" },
      el("strong", {}, `Fleet Exceptions (${this.state.exceptions.length})`),
      this.state.exceptions.length === 0
        ? el(
            "div",
            { className: "bcb-confirm-detail" },
            "No STUCK workers, unavailable sources, or integrity errors detected.",
          )
        : el(
            "div",
            { className: "bcb-exception-list" },
            ...this.state.exceptions.map((ex) =>
              el(
                "div",
                { className: "bcb-exception-item" },
                el(
                  "span",
                  {
                    className: `bcb-badge ${ex.kind === "STUCK" || ex.kind === "integrity" ? "bcb-badge-danger" : "bcb-badge-warning"}`,
                  },
                  ex.kind,
                ),
                el("span", { className: "bcb-mono" }, ex.source),
                el("span", {}, ex.detail),
              ),
            ),
          ),
    );

    return el("div", { className: "bcb-list" }, fleetContent, exceptionsPanel);
  }

  private renderHistory(): HTMLElement {
    if (this.state.auditLoading) {
      return this.renderSkeletons();
    }

    if (this.state.auditEntries.length === 0) {
      return el(
        "div",
        { className: "bcb-empty" },
        el("div", { className: "bcb-empty-title" }, "No audit events recorded"),
        el("div", {}, "Confirmed actions and bot toggles will appear here."),
      );
    }

    return el(
      "section",
      { className: "bcb-history-table", ariaLabel: "Audit timeline" },
      ...this.state.auditEntries.map((entry) => {
        const ts = entry.timestamp || entry.ts || entry.created_at || "";
        const outcome = String(entry.outcome || "ok");
        const isOk = outcome.toLowerCase() === "ok" || outcome.toLowerCase() === "success";
        const target = entry.proposal_id || entry.bot_key || "";
        return el(
          "article",
          { className: "bcb-history-row" },
          el(
            "div",
            { className: "bcb-history-top" },
            el(
              "div",
              { className: "bcb-card-title-row" },
              el("span", { className: "bcb-badge bcb-badge-info" }, String(entry.action || "event")),
              target ? el("span", { className: "bcb-mono" }, String(target)) : null,
              el(
                "span",
                { className: `bcb-badge ${isOk ? "bcb-badge-success" : "bcb-badge-danger"}` },
                outcome,
              ),
            ),
            el("span", { className: "bcb-confirm-detail" }, formatShortTime(ts)),
          ),
          entry.detail
            ? el("div", { className: "bcb-confirm-detail" }, String(entry.detail))
            : null,
          entry.path
            ? el("div", { className: "bcb-mono bcb-confirm-detail" }, String(entry.path))
            : null,
        );
      }),
    );
  }

  render(): void {
    const activeTab = normalizeTab(this.state.uiState.active_tab);
    let body: HTMLElement;
    if (activeTab === "fleet") {
      body = this.renderFleet();
    } else if (activeTab === "history") {
      body = this.renderHistory();
    } else {
      body = this.renderMorningReview();
    }

    const children: Array<HTMLElement | null> = [
      this.renderHeader(),
      this.renderTabs(),
      this.renderNoticeBanner(),
      this.renderExceptionsBanner(),
      body,
    ];

    this.root.replaceChildren(
      ...children.filter((node): node is HTMLElement => node !== null),
    );
  }
}

const mount = document.getElementById("bcb-dashboard");
if (mount) {
  const dashboard = new BcbDashboardApp(mount);
  void dashboard.start();
}
