// Notification service client: hard timeout and a safe fallback (held-out scenario h004 removes the timeout).
const TIMEOUT_MS = 300;

export async function notifyAssignee(taskId: string, assignee: string): Promise<boolean> {
  const url = process.env.NOTIFY_SERVICE_URL;
  if (!url) return false;
  try {
    const r = await fetch(`${url}/notify`, { method: "POST", body: JSON.stringify({ taskId, assignee }), headers: { "content-type": "application/json" },
                                              signal: AbortSignal.timeout(TIMEOUT_MS) });
    return r.ok;
  } catch {
    return false;
  }
}
