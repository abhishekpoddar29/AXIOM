import {
  ArrowUp,
  FileCode2,
  ImagePlus,
  Monitor,
  Paperclip,
  RotateCcw,
  Square,
  X,
} from "lucide-react";
import { useRef, useState } from "react";
import type { AttachmentDraft, Workspace } from "./api";

const MAX_ATTACHMENTS = 6;
const MAX_IMAGE_BYTES = 4 * 1024 * 1024;
const MAX_TEXT_BYTES = 128 * 1024;
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
const TEXT_ACCEPT =
  ".txt,.md,.markdown,.py,.ts,.tsx,.js,.jsx,.mjs,.cjs,.json,.toml,.yaml,.yml,.csv,.html,.css,.scss,.sql,.log,.sh,.ps1,.bat,.xml,.env.example,.rs,.go,.java,.c,.cpp,.h,.hpp,.rb,.php,.ini,.cfg,.dockerfile";

function formatBytes(n: number) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = typeof reader.result === "string" ? reader.result : "";
      const comma = res.indexOf(",");
      resolve(comma >= 0 ? res.slice(comma + 1) : res);
    };
    reader.onerror = () => reject(new Error(`Could not read ${file.name}.`));
    reader.readAsDataURL(file);
  });
}

type Props = {
  draft: string;
  attachments: AttachmentDraft[];
  models: Workspace["models"];
  model: string;
  sending: boolean;
  disabled: boolean;
  active: boolean;
  canResume: boolean;
  status: string;
  windowsTask?: boolean;
  onDraft: (draft: string) => void;
  onAttachments: (next: AttachmentDraft[]) => void;
  onModel: (model: string) => void;
  onWindowsTask: (enabled: boolean) => void;
  onSend: () => void;
  onStop: () => void;
  onResume: () => void;
};

export function Composer(props: Props) {
  const imageInput = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [attachError, setAttachError] = useState("");

  const selectedModel = props.models.find((m) => m.key === props.model);
  const supportsVision = selectedModel?.supports_vision !== false;
  const canSend =
    !props.disabled &&
    !props.sending &&
    (Boolean(props.draft.trim()) || props.attachments.length > 0);

  async function ingestFiles(files: FileList | File[]) {
    const list = Array.from(files);
    if (!list.length) return;
    setAttachError("");
    const current = [...props.attachments];

    for (const file of list) {
      if (current.length >= MAX_ATTACHMENTS) {
        setAttachError(`You can attach up to ${MAX_ATTACHMENTS} files per message.`);
        break;
      }
      const isImage = IMAGE_TYPES.has(file.type) || /\.(png|jpe?g|webp|gif)$/i.test(file.name);
      if (isImage) {
        if (!supportsVision) {
          setAttachError(
            `${selectedModel?.label ?? "This model"} does not support images. Switch to a Vision model.`,
          );
          continue;
        }
        if (file.size > MAX_IMAGE_BYTES) {
          setAttachError(`${file.name} exceeds the 4 MB image limit.`);
          continue;
        }
        try {
          const b64 = await fileToBase64(file);
          const mime = IMAGE_TYPES.has(file.type) ? file.type : "image/png";
          current.push({
            id: crypto.randomUUID(),
            name: file.name || "pasted-image.png",
            kind: "image",
            mime_type: mime,
            bytes: file.size,
            data_b64: b64,
            preview_url: `data:${mime};base64,${b64}`,
          });
        } catch {
          setAttachError(`Could not read image ${file.name}.`);
        }
      } else {
        if (file.size > MAX_TEXT_BYTES) {
          setAttachError(`${file.name} exceeds the 128 KB text/code file limit.`);
          continue;
        }
        try {
          const text = await file.text();
          if (text.includes("\u0000")) {
            setAttachError(`${file.name} looks like a binary file. Attach text/code files or PNG/JPG/WEBP/GIF images.`);
            continue;
          }
          current.push({
            id: crypto.randomUUID(),
            name: file.name || "attachment.txt",
            kind: "text",
            mime_type: file.type || "text/plain",
            bytes: file.size,
            content: text,
          });
        } catch {
          setAttachError(`Could not read ${file.name} as UTF-8 text.`);
        }
      }
    }
    props.onAttachments(current);
  }

  function removeAttachment(id: string) {
    setAttachError("");
    props.onAttachments(props.attachments.filter((item) => item.id !== id));
  }

  return (
    <form
      className={`composer-shell liquid-glass spotlight-card ${props.active || props.sending ? "is-active border-beam" : ""} ${dragging ? "is-dragging" : ""}`}
      onPointerMove={(event) => {
        const rect = event.currentTarget.getBoundingClientRect();
        event.currentTarget.style.setProperty("--mx", `${event.clientX - rect.left}px`);
        event.currentTarget.style.setProperty("--my", `${event.clientY - rect.top}px`);
      }}
      onDragOver={(event) => {
        event.preventDefault();
        if (!props.disabled) setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(event) => {
        event.preventDefault();
        setDragging(false);
        if (!props.disabled && event.dataTransfer.files?.length) {
          void ingestFiles(event.dataTransfer.files);
        }
      }}
      onSubmit={(event) => {
        event.preventDefault();
        if (canSend) props.onSend();
      }}
    >
      <input
        ref={imageInput}
        type="file"
        accept="image/png,image/jpeg,image/webp,image/gif"
        multiple
        hidden
        onChange={(event) => {
          if (event.target.files) void ingestFiles(event.target.files);
          event.target.value = "";
        }}
      />
      <input
        ref={fileInput}
        type="file"
        accept={TEXT_ACCEPT}
        multiple
        hidden
        onChange={(event) => {
          if (event.target.files) void ingestFiles(event.target.files);
          event.target.value = "";
        }}
      />

      {!!props.attachments.length && (
        <div className="composer-attachments" aria-label="Pending attachments">
          {props.attachments.map((att) => (
            <div key={att.id} className={`attachment-pill is-${att.kind}`}>
              {att.kind === "image" && att.preview_url ? (
                <img src={att.preview_url} alt={att.name} />
              ) : (
                <FileCode2 size={14} />
              )}
              <div className="attachment-pill-meta">
                <span title={att.name}>{att.name}</span>
                <small>{formatBytes(att.bytes)}</small>
              </div>
              <button
                type="button"
                className="attachment-remove"
                aria-label={`Remove ${att.name}`}
                onClick={() => removeAttachment(att.id)}
              >
                <X size={12} />
              </button>
            </div>
          ))}
        </div>
      )}

      {attachError && <p className="composer-error" role="alert">{attachError}</p>}

      <textarea
        id="axiom-message"
        aria-label="Message AXIOM"
        rows={Math.min(5, Math.max(1, props.draft.split("\n").length))}
        value={props.draft}
        disabled={props.disabled}
        placeholder={
          props.active
            ? "Queue a follow-up… (Paste image or drop files)"
            : "Ask AXIOM anything… (Paste image or attach code/files)"
        }
        onChange={(event) => props.onDraft(event.target.value)}
        onPaste={(event) => {
          const files = Array.from(event.clipboardData?.files ?? []);
          if (files.length && !props.disabled) {
            event.preventDefault();
            void ingestFiles(files);
          }
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }
        }}
      />

      <div className="composer-controls">
        <div className="composer-attach-group">
          <button
            type="button"
            className="icon-button composer-tool"
            aria-label="Attach image"
            title={
              supportsVision
                ? "Attach image (PNG, JPG, WEBP, GIF — or paste directly)"
                : "Current model does not support vision — switch to a Vision model"
            }
            disabled={props.disabled || props.sending || !supportsVision}
            onClick={() => imageInput.current?.click()}
          >
            <ImagePlus size={15} />
          </button>
          <button
            type="button"
            className="icon-button composer-tool"
            aria-label="Attach file"
            title="Attach text, code, JSON, Markdown, or log file (up to 128 KB)"
            disabled={props.disabled || props.sending}
            onClick={() => fileInput.current?.click()}
          >
            <Paperclip size={15} />
          </button>
        </div>

        <select
          aria-label="Model for next message"
          value={props.model}
          disabled={props.disabled}
          onChange={(event) => props.onModel(event.target.value)}
        >
          {props.models.map((model) => (
            <option key={model.key} value={model.key}>
              {model.label}{model.supports_vision ? " · Vision" : ""}
            </option>
          ))}
        </select>

        {props.windowsTask !== undefined && (
          <button
            type="button"
            className="windows-task"
            aria-pressed={props.windowsTask}
            title="Allow Windows app actions for the submitted task"
            disabled={props.disabled || props.sending}
            onClick={() => props.onWindowsTask(!props.windowsTask)}
          >
            <Monitor size={13} /> Windows task
          </button>
        )}

        <span className="composer-hint" title="Enter sends · Shift + Enter adds a line · Paste or drop files">
          {props.sending ? "Dispatching…" : props.active ? "Streaming…" : props.status}
        </span>

        {props.active && (
          <button type="button" className="stop-action" onClick={props.onStop}>
            <Square size={12} /> Stop
          </button>
        )}
        {props.canResume && (
          <button type="button" onClick={props.onResume}>
            <RotateCcw size={13} /> Resume
          </button>
        )}
        <button
          type="submit"
          className="composer-action send-action"
          aria-label={props.active ? "Queue message" : "Send message"}
          title={props.active ? "Queue message" : "Send message"}
          disabled={!canSend}
        >
          <ArrowUp size={17} />
        </button>
      </div>
    </form>
  );
}
