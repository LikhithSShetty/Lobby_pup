/**
 * Parse an "HH:MM" hotel clock string into total minutes since midnight.
 * Returns null if the timestamp cannot be parsed safely.
 */
export function parseHotelMinutes(hotelTime: string): number | null {
  const parts = hotelTime.split(":");
  if (parts.length !== 2) return null;
  const hours = Number(parts[0]);
  const minutes = Number(parts[1]);
  if (!Number.isFinite(hours) || !Number.isFinite(minutes)) return null;
  return hours * 60 + minutes;
}

/**
 * Format a hotel-minute delta into a manager-friendly countdown label
 * (e.g., "12m", "1h 05m", or "OVERDUE 4m").
 */
export function formatHotelMinutesLeft(
  deadlineHotelTime: string,
  currentHotelTime: string,
): string {
  const deadlineMin = parseHotelMinutes(deadlineHotelTime);
  const currentMin = parseHotelMinutes(currentHotelTime);
  if (deadlineMin === null || currentMin === null) {
    return "--";
  }
  const diff = Math.round(deadlineMin - currentMin);
  if (diff <= 0) {
    const overdue = Math.abs(diff);
    return overdue === 0 ? "DUE NOW" : `OVERDUE ${overdue}m`;
  }
  if (diff < 60) {
    return `${diff}m`;
  }
  const hours = Math.floor(diff / 60);
  const mins = diff % 60;
  return `${hours}h ${String(mins).padStart(2, "0")}m`;
}

/**
 * Format elapsed wall-clock seconds into a readable shift duration (e.g. "4m 12s" or "1h 05m").
 */
export function formatShiftElapsed(totalSeconds: number): string {
  const clamped = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(clamped / 3600);
  const minutes = Math.floor((clamped % 3600) / 60);
  const seconds = clamped % 60;
  if (hours > 0) {
    return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  }
  if (minutes > 0) {
    return `${minutes}m ${String(seconds).padStart(2, "0")}s`;
  }
  return `${seconds}s`;
}
