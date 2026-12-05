export type ChildNodeInput = Node | string | number | null | undefined | false;

export interface ElementOptions {
  className?: string;
  id?: string;
  title?: string;
  type?: string;
  value?: string;
  placeholder?: string;
  disabled?: boolean;
  checked?: boolean;
  attrs?: Record<string, string | number>;
  role?: string;
  ariaLabel?: string;
  ariaSelected?: string;
  ariaExpanded?: string;
  ariaChecked?: string;
  dataset?: Record<string, string>;
  onClick?: (event: MouseEvent) => void;
  onChange?: (event: Event) => void;
  onInput?: (event: Event) => void;
}

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  opts: ElementOptions = {},
  ...children: ChildNodeInput[]
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (opts.className) node.className = opts.className;
  if (opts.id) node.id = opts.id;
  if (opts.title) node.title = opts.title;
  if (opts.role) node.setAttribute("role", opts.role);
  if (opts.ariaLabel) node.setAttribute("aria-label", opts.ariaLabel);
  if (opts.ariaSelected) node.setAttribute("aria-selected", opts.ariaSelected);
  if (opts.ariaExpanded) node.setAttribute("aria-expanded", opts.ariaExpanded);
  if (opts.ariaChecked) node.setAttribute("aria-checked", opts.ariaChecked);

  if (opts.dataset) {
    for (const [k, v] of Object.entries(opts.dataset)) {
      node.dataset[k] = v;
    }
  }

  if (opts.attrs) {
    for (const [k, v] of Object.entries(opts.attrs)) {
      node.setAttribute(k, String(v));
    }
  }
  if (
    node instanceof HTMLButtonElement ||
    node instanceof HTMLInputElement ||
    node instanceof HTMLSelectElement ||
    node instanceof HTMLTextAreaElement
  ) {
    if (opts.disabled !== undefined) node.disabled = opts.disabled;
  }
  if (node instanceof HTMLButtonElement || node instanceof HTMLInputElement) {
    if (opts.type) node.type = opts.type;
  }
  if (
    node instanceof HTMLInputElement ||
    node instanceof HTMLSelectElement ||
    node instanceof HTMLOptionElement ||
    node instanceof HTMLTextAreaElement
  ) {
    if (opts.value !== undefined) node.value = opts.value;
  }
  if (node instanceof HTMLInputElement || node instanceof HTMLTextAreaElement) {
    if (opts.placeholder !== undefined) node.placeholder = opts.placeholder;
  }
  if (node instanceof HTMLInputElement && opts.checked !== undefined) {
    node.checked = opts.checked;
  }

  if (opts.onClick) {
    const handler = opts.onClick;
    node.addEventListener("click", (ev) => handler(ev as MouseEvent));
  }
  if (opts.onChange) node.addEventListener("change", opts.onChange);
  if (opts.onInput) node.addEventListener("input", opts.onInput);

  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (child instanceof Node) {
      node.appendChild(child);
    } else {
      node.appendChild(document.createTextNode(String(child)));
    }
  }
  return node;
}

export function renderUnifiedDiff(
  patchDiff: string,
  showFull = false,
  onToggleFull?: () => void,
): HTMLElement {
  const wrapper = el("div", { className: "bcb-diff-viewer" });
  const raw = patchDiff ?? "";
  if (!raw.trim()) {
    wrapper.appendChild(
      el("div", { className: "bcb-diff-empty" }, "No patch diff content available."),
    );
    return wrapper;
  }

  const lines = raw.split(/\r?\n/);
  const MAX_PREVIEW_LINES = 400;
  const truncated = !showFull && lines.length > MAX_PREVIEW_LINES;
  const visibleLines = truncated ? lines.slice(0, MAX_PREVIEW_LINES) : lines;

  const pre = el("div", { className: "bcb-diff-code", role: "region", ariaLabel: "Unified patch diff" });
  const fragment = document.createDocumentFragment();

  for (let i = 0; i < visibleLines.length; i += 1) {
    const line = visibleLines[i];
    let cls = "bcb-diff-line bcb-diff-ctx";
    if (
      line.startsWith("diff --git") ||
      line.startsWith("index ") ||
      line.startsWith("--- ") ||
      line.startsWith("+++ ") ||
      line.startsWith("From ") ||
      line.startsWith("Subject:")
    ) {
      cls = "bcb-diff-line bcb-diff-meta";
    } else if (line.startsWith("@@")) {
      cls = "bcb-diff-line bcb-diff-hunk";
    } else if (line.startsWith("+")) {
      cls = "bcb-diff-line bcb-diff-add";
    } else if (line.startsWith("-")) {
      cls = "bcb-diff-line bcb-diff-del";
    }

    const row = document.createElement("div");
    row.className = cls;

    const numSpan = document.createElement("span");
    numSpan.className = "bcb-diff-ln";
    numSpan.textContent = String(i + 1);

    const textSpan = document.createElement("span");
    textSpan.className = "bcb-diff-text";
    textSpan.textContent = line.length > 0 ? line : " ";

    row.appendChild(numSpan);
    row.appendChild(textSpan);
    fragment.appendChild(row);
  }

  pre.appendChild(fragment);
  wrapper.appendChild(pre);

  if (truncated && onToggleFull) {
    wrapper.appendChild(
      el(
        "div",
        { className: "bcb-diff-truncate-bar" },
        el("span", {}, `Showing ${MAX_PREVIEW_LINES} of ${lines.length} lines.`),
        el(
          "button",
          {
            type: "button",
            className: "bcb-btn bcb-btn-ghost bcb-btn-sm",
            onClick: onToggleFull,
          },
          `Show all ${lines.length} lines`,
        ),
      ),
    );
  }

  return wrapper;
}

export function formatShortTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return iso;
  try {
    return new Date(parsed).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

export function basenameFromPath(repoPath: string): string {
  const cleaned = repoPath.replace(/\/+$/, "");
  if (!cleaned) return "Repository";
  const parts = cleaned.split("/");
  return parts[parts.length - 1] || cleaned;
}

function encodeAbsPosixPath(absPath: string): string | null {
  if (!absPath || !absPath.startsWith("/") || absPath.includes("\\") || absPath.includes("\0")) {
    return null;
  }
  const parts = absPath.split("/").filter((seg) => seg.length > 0);
  if (parts.some((seg) => seg === "." || seg === "..")) {
    return null;
  }
  return `/${parts.map((seg) => encodeURIComponent(seg)).join("/")}`;
}

export function buildFileUri(repoPath: string, relPath?: string): string | null {
  const encodedBase = encodeAbsPosixPath(repoPath.replace(/\/+$/, ""));
  if (!encodedBase) return null;
  if (!relPath) {
    return `file://${encodedBase}`;
  }
  if (relPath.includes("\\") || relPath.includes("\0")) {
    return null;
  }
  const relParts = relPath.replace(/^\/+/, "").split("/").filter((seg) => seg.length > 0);
  if (relParts.some((seg) => seg === "." || seg === "..")) {
    return null;
  }
  if (relParts.length === 0) {
    return `file://${encodedBase}`;
  }
  const encodedRel = relParts.map((seg) => encodeURIComponent(seg)).join("/");
  return `file://${encodedBase}/${encodedRel}`;
}

export function parseCmd(raw: string): string[] {
  const s = raw.trim();
  if (!s) return [];
  if (s.startsWith("[")) {
    try {
      const p: unknown = JSON.parse(s);
      if (Array.isArray(p) && p.every((x) => typeof x === "string")) {
        return p.map((x) => x.trim()).filter(Boolean);
      }
    } catch {
      /* fallback */
    }
  }
  const out: string[] = [];
  let cur = "";
  let quote: '"' | "'" | null = null;
  let hasToken = false;
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (quote !== null) {
      if (ch === "\\" && quote === '"' && i + 1 < s.length) {
        cur += s[++i];
      } else if (ch === quote) {
        quote = null;
      } else {
        cur += ch;
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      hasToken = true;
    } else if (/\s/.test(ch)) {
      if (hasToken || cur.length > 0) {
        out.push(cur);
        cur = "";
        hasToken = false;
      }
    } else {
      cur += ch;
      hasToken = true;
    }
  }
  if (hasToken || cur.length > 0) {
    out.push(cur);
  }
  return out.filter(Boolean);
}
