import { describe, expect, it, vi } from 'vitest';

import {
  GUARDRAIL_CONFIRM_HEADER,
  GUARDRAIL_CONFIRM_VALUE,
  askGuardrailConfirmation,
  confirmationHeaders,
} from './guardrail-confirm';

describe('guardrail confirmation header', () => {
  it('stays off until the operator accepts the dialog', () => {
    expect(confirmationHeaders(false)).toBeNull();
    expect(confirmationHeaders(true)).toEqual({
      [GUARDRAIL_CONFIRM_HEADER]: GUARDRAIL_CONFIRM_VALUE,
    });
  });

  it('asks with window.confirm and only then returns the header', () => {
    const confirm = vi.fn(() => false);
    vi.stubGlobal('window', { confirm });
    expect(askGuardrailConfirmation('Turn autonomy on?')).toBeNull();
    expect(confirm).toHaveBeenCalledWith('Turn autonomy on?');

    confirm.mockReturnValue(true);
    expect(askGuardrailConfirmation('Raise the daily cap?')).toEqual({
      [GUARDRAIL_CONFIRM_HEADER]: GUARDRAIL_CONFIRM_VALUE,
    });
    vi.unstubAllGlobals();
  });
});
