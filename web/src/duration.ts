const UNITS = [['day', 86400], ['hour', 3600], ['minute', 60], ['second', 1]] as const;

/** 86400 is "1 day" and 5400 is "1 hour 30 minutes". */
export function duration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return 'not set';
  let rest = Math.round(seconds);
  const parts: string[] = [];
  for (const [name, size] of UNITS) {
    const count = Math.floor(rest / size);
    rest -= count * size;
    if (count) parts.push(`${count} ${name}${count === 1 ? '' : 's'}`);
  }
  return parts.join(' ');
}
