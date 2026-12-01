import { registerHooks } from "node:module";

const configuredIdleMs = Number(process.env.AURORA_PERCH_IDLE_KILL_MS || 3600000);
const idleMs = Number.isFinite(configuredIdleMs) && configuredIdleMs > 0
  ? configuredIdleMs
  : 3600000;
const debug = process.env.AURORA_PERCH_PATCH_DEBUG === "1";

registerHooks({
  load(url, context, nextLoad) {
    const result = nextLoad(url, context);
    if (!url.endsWith("/perch.mjs")) return result;

    const source = Buffer.from(result.source).toString("utf8");
    const pattern = /WXt=\d+(?:\*1e3)?/;
    if (!pattern.test(source)) {
      if (debug) console.error("[aurora] Perch idle watchdog pattern not found");
      return result;
    }

    const patched = source.replace(pattern, `WXt=${idleMs}`);
    if (debug) console.error(`[aurora] Perch idle watchdog set to ${idleMs}ms`);
    return { ...result, source: patched };
  },
});
