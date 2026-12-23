import { udfFeed, type DataFeed } from '@tradecanvas/chart';

/**
 * A feed reading a UDF server (`/config`, `/symbols`, `/search`, `/history`).
 * It waits for the server's /config, so the chart knows which timeframes the
 * server serves and builds the others (weeks and months from days).
 */
export async function createUdfFeed(url: string): Promise<DataFeed> {
  const feed = udfFeed({ url });
  await feed.ready();
  return feed;
}
