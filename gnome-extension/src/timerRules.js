// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 zickrian

import {tr} from './i18n.js';
/** The numbers the Timer page sets, in the order of its rows (isled's config keys), with their limits. */
export const LENGTHS = [
    {key: 'focus_minutes', label: tr('Work'), min: 1, max: 180, held: true,
        field: tr('Set work minutes'), less: tr('Shorter work'), more: tr('Longer work')},
    {key: 'short_break_minutes', label: tr('Break'), min: 1, max: 60, held: true,
        field: tr('Set break minutes'), less: tr('Shorter break'), more: tr('Longer break')},
    {key: 'long_break_minutes', label: tr('Long break'), min: 1, max: 120, held: true,
        field: tr('Set long break minutes'), less: tr('Shorter long break'), more: tr('Longer long break')},
    {key: 'sessions_before_long_break', label: tr('Sessions'), min: 1, max: 12, held: false,
        field: tr('Set sessions before a long break'), less: tr('Fewer sessions'), more: tr('More sessions')},
];

/** What starts on its own once the phase before it ends, as the page's switches say it (`Auto` on Windows). */
export const SWITCHES = [
    {key: 'auto_start_breaks', label: tr('Auto-start breaks')},
    {key: 'auto_start_focus', label: tr('Auto-start focus')},
];

/** The minutes typed in `text`, kept to `min`..`max`; null when it holds no number. */
export function typedMinutes(text, min, max) {
    const trimmed = String(text).trim();
    if (!/^\d+$/.test(trimmed))
        return null;
    return Math.min(max, Math.max(min, Number.parseInt(trimmed, 10)));
}

/** `length`'s value one `step` (-1 or 1) from `value`, kept within its limits; from its least when unknown. */
export function stepped(length, value, step) {
    return Math.min(length.max, Math.max(length.min, (value ?? length.min) + step));
}

/** Whether `length` holds still now: a phase's length, while a session is under way (`phase` not idle). */
export function heldNow(length, phase) {
    return length.held && Boolean(phase) && phase !== 'idle';
}

/** The share of the phase still to run at `nowMs`, 0..1, counted from its end while it runs (isled's State). */
export function leftOf(state, nowMs) {
    if (!state || !(state.duration_ms > 0))
        return 0;
    const remaining = state.running ? state.ends_at_ms - nowMs : state.remaining_ms;
    return Math.min(1, Math.max(0, remaining / state.duration_ms));
}

/** Whether a step of `step` from `value` changes it: no − at the least, no + at the most. */
export function canStep(length, value, step) {
    return value === undefined || value === null ? false : stepped(length, value, step) !== value;
}
