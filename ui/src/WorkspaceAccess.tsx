import { ChevronDown, FolderCog } from "lucide-react";
import { useEffect, useState } from "react";
import { errorMessage, projectWorkspacePath, request, send } from "./api";
import type { Binding, FolderChoice, Mode, Mount } from "./api";
import { FolderField } from "./FolderField";

const modes: { key: Mode; label: string }[] = [
  { key: "discussion", label: "Discussion only" },
  { key: "readonly", label: "Read files" },
  { key: "edit", label: "Edit files" },
  { key: "review", label: "Review writes" },
];

export function WorkspaceAccess({
  projectId,
  mounts,
  snapshotBinding,
}: {
  projectId: string;
  mounts: Mount[];
  snapshotBinding?: Binding | null;
}) {
  const [binding, setBinding] = useState<Binding | null | undefined>(snapshotBinding);
  const [error, setError] = useState("");
  useEffect(() => {
    if (snapshotBinding !== undefined) {
      setBinding((current) =>
        (snapshotBinding?.revision ?? 0) >= (current?.revision ?? 0) ? snapshotBinding : current,
      );
      return;
    }
    const controller = new AbortController();
    void request<Binding | null>(projectWorkspacePath(projectId), { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) {
          setBinding((current) => (value?.revision ?? 0) >= (current?.revision ?? 0) ? value : current);
        }
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(reason));
      });
    return () => controller.abort();
  }, [projectId, snapshotBinding]);

  return (
    <details className="workspace-access">
      <summary><FolderCog size={15} /> Project access <ChevronDown size={13} /></summary>
      {error && <p className="field-error" role="alert">{error}</p>}
      {binding === undefined ? (
        <p className="muted">Loading access settings…</p>
      ) : (
        <AccessForm
          key={binding?.revision ?? 0}
          projectId={projectId}
          binding={binding}
          mounts={mounts}
          onSaved={setBinding}
        />
      )}
    </details>
  );
}

function AccessForm({
  projectId,
  binding,
  mounts,
  onSaved,
}: {
  projectId: string;
  binding: Binding | null;
  mounts: Mount[];
  onSaved: (binding: Binding | null) => void;
}) {
  const savedFolder: FolderChoice | null = binding?.mount_id && !binding.revoked
    ? { mount_id: binding.mount_id, folder: binding.folder ?? "", host_path: binding.host_path }
    : null;
  const [folder, setFolder] = useState(savedFolder);
  const [mode, setMode] = useState<Mode>(binding?.mode ?? "discussion");
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mountAvailable = !folder || folder.mount_id.startsWith("windows:") ||
    mounts.some((item) => item.id === folder.mount_id);
  const changed = folder?.mount_id !== savedFolder?.mount_id ||
    folder?.folder !== savedFolder?.folder || mode !== (binding?.mode ?? "discussion");

  async function save() {
    if (busy || picking || !mountAvailable) return;
    setBusy(true);
    setError("");
    try {
      onSaved(await send<Binding | null>(projectWorkspacePath(projectId), {
        mount_id: folder?.mount_id ?? null,
        folder: folder?.folder ?? "",
        mode,
        expected_revision: binding?.revision ?? 0,
      }, "PATCH"));
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="access-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <FolderField
        value={folder}
        disabled={busy}
        onPickingChange={setPicking}
        onChange={(selection) => {
          setFolder(selection);
          if (!selection) setMode("discussion");
        }}
      />
      <label>
        Access mode
        <select value={mode} disabled={busy || picking} onChange={(event) => setMode(event.target.value as Mode)}>
          {modes.map((item) => (
            <option key={item.key} value={item.key} disabled={!folder && item.key !== "discussion"}>
              {item.label}
            </option>
          ))}
        </select>
      </label>
      <button type="submit" disabled={busy || picking || (!changed && !binding?.error) || !mountAvailable}>
        {busy ? "Applying…" : "Apply project access"}
      </button>
      {(error || binding?.error) && <p className="field-error" role="alert">{error || binding?.error}</p>}
    </form>
  );
}
