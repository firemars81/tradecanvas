import { timeframeBucketStart, type OHLCBar } from '@tradecanvas/chart';

/** The zone the sample's dates are in: each daily bar is stamped at midnight there. */
const EXCHANGE_TIME_ZONE = 'America/New_York';
/** Noon UTC is the same calendar date in New York, so its day starts that date's midnight there. */
const NOON_UTC_HOURS = 12;
const COLUMNS = 6;

/** A 'YYYY-MM-DD' date as the start of that day in New York, in ms. */
function dayStart(date: string): number {
  const [year, month, day] = date.split('-').map(Number);
  const noon = Date.UTC(year, month - 1, day, NOON_UTC_HOURS);
  return timeframeBucketStart(noon, '1d', { timeZone: EXCHANGE_TIME_ZONE });
}

/** One CSV row as a bar; `null` for a row that isn't one (a typo, a blank line). */
function parseRow(line: string): OHLCBar | null {
  const cells = line.split(',');
  if (cells.length !== COLUMNS) return null;
  const [date, ...rest] = cells;
  const [open, high, low, close, volume] = rest.map(Number);
  if (![open, high, low, close, volume].every(Number.isFinite)) return null;
  return { time: dayStart(date), open, high, low, close, volume };
}

/**
 * Daily bars from a CSV file with a `date,open,high,low,close,volume` header.
 * Lines starting with `#` are comments. The bars come back oldest first, as
 * the chart needs them.
 */
export async function loadDailyBars(url: string): Promise<OHLCBar[]> {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`Could not load ${url}: HTTP ${response.status}`);
  const text = await response.text();
  const bars = text
    .split(/\r?\n/)
    .filter((line) => line.trim() !== '' && !line.startsWith('#') && !line.startsWith('date,'))
    .map(parseRow)
    .filter((bar): bar is OHLCBar => bar !== null);
  return bars.sort((a, b) => a.time - b.time);
}
