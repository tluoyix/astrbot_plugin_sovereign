import { msg } from "./series-ui.js";

// Keep raw values in their owning controls. The guard only asks for a boolean.
export function watchDraft(shouldWarn, blocked) {
  let approved = false;
  const canLeave = async () => {
    if (blocked()) return false;
    if (shouldWarn() && !window.confirm(msg('有未保存的编辑，离开此页将丢弃草稿。继续吗？'))) return false;
    approved = true;
    window.setTimeout(() => { approved = false; }, 0);
    return true;
  };
  window.SovereignBeforeNavigate = window.DynamicsBeforeNavigate = canLeave;
  window.addEventListener('beforeunload', event => {
    if (approved || (!shouldWarn() && !blocked())) return;
    event.preventDefault();
    event.returnValue = '';
  });
}
