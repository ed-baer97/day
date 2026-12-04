export function messageOf(err: unknown, fallback = "Сервер не ответил"): string {
  if (!(err instanceof Error) || !err.message) return fallback;
  try {
    const parsed = JSON.parse(err.message) as { detail?: unknown };
    if (typeof parsed.detail === "string") return parsed.detail;
    if (Array.isArray(parsed.detail)) {
      const msgs = parsed.detail
        .map((item) =>
          item && typeof item === "object" && typeof (item as { msg?: unknown }).msg === "string"
            ? (item as { msg: string }).msg
            : ""
        )
        .filter(Boolean);
      if (msgs.length > 0) return msgs.join("; ");
    }
  } catch {
    /* ответ не JSON */
  }
  return err.message;
}
