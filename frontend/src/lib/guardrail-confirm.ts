/**
 * Step-up header for autonomy, approval-gate, and daily-cap changes.
 *
 * The browser attaches `X-OpenJarvis-Confirm` only after `window.confirm`
 * returns true. Ordinary saves do not send it. When the server has
 * `OPENJARVIS_ADMIN_KEY` set, API clients must also send
 * `X-OpenJarvis-Admin-Key`; that secret stays on the server.
 */
export const GUARDRAIL_CONFIRM_HEADER = 'X-OpenJarvis-Confirm';
export const GUARDRAIL_CONFIRM_VALUE = 'confirm-guardrail-change';

export function confirmationHeaders(
  accepted: boolean,
): Record<string, string> | null {
  if (!accepted) return null;
  return { [GUARDRAIL_CONFIRM_HEADER]: GUARDRAIL_CONFIRM_VALUE };
}

export function askGuardrailConfirmation(
  message: string,
): Record<string, string> | null {
  if (typeof window === 'undefined' || typeof window.confirm !== 'function') {
    return null;
  }
  return confirmationHeaders(window.confirm(message));
}
