// Feature flags with per-tenant overrides; REF_APP_FLAGS (JSON) overrides defaults for the whole process.
const DEFAULTS: Record<string, boolean> = { bulk_edit: false, task_comments: true };
const OVERRIDES: Record<string, Record<string, boolean>> = { acme: { bulk_edit: true } };

export function isEnabled(flag: string, tenantId?: string): boolean {
  const env = process.env.REF_APP_FLAGS ? (JSON.parse(process.env.REF_APP_FLAGS) as Record<string, boolean>) : {};
  if (flag in env) return env[flag];
  return (tenantId ? OVERRIDES[tenantId]?.[flag] : undefined) ?? DEFAULTS[flag] ?? false;
}
