import { useEffect, useRef, useState } from "react";
import { ApiError, errorMessage, send } from "./api";
import type { FolderChoice } from "./api";

type FolderFieldProps = {
  label?: string;
  value: FolderChoice | null;
  disabled: boolean;
  onChange: (folder: FolderChoice | null) => void;
  onPickingChange: (picking: boolean) => void;
};

export function FolderField({
  label = "Folder", value, disabled, onChange, onPickingChange,
}: FolderFieldProps) {
  const [picking, setPicking] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const path = value && (value.host_path ?? value.mount_id);

  async function browse() {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setPicking(true);
    onPickingChange(true);
    setNotice("");
    setError("");
    try {
      const folder = await send<FolderChoice | null>(
        "/windows/folder-picker", {}, "POST", controller.signal,
      );
      if (controller.signal.aborted) return;
      if (folder) onChange(folder);
      else setNotice("Folder selection canceled.");
    } catch (reason) {
      if (!controller.signal.aborted) {
        setError(reason instanceof ApiError
          ? errorMessage(reason)
          : "Could not reach AXIOM. Check that the app and Windows connector are running, then try again.");
      }
    } finally {
      active.current = null;
      if (!controller.signal.aborted) {
        setPicking(false);
        onPickingChange(false);
      }
    }
  }

  return (
    <>
      <label>
        {label}
        <select
          value={value ? "selected" : ""}
          disabled={disabled || picking}
          onChange={(event) => {
            if (event.target.value === "browse") void browse();
            else if (!event.target.value) {
              setNotice("");
              setError("");
              onChange(null);
            }
          }}
        >
          <option value="">No folder</option>
          {value && <option value="selected">{path}</option>}
          <option value="browse">Browse Folder…</option>
        </select>
      </label>
      {path && <small className="muted mount-path" title={path}>{path}</small>}
      {picking && <small className="muted" role="status">Choose a folder or cancel in the Windows dialog.</small>}
      {notice && <small className="muted" role="status">{notice}</small>}
      {error && <p className="field-error" role="alert">{error}</p>}
    </>
  );
}
